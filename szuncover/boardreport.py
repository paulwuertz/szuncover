import glob
import logging
import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath

from szuncover.calltree import (
    build_call_graph,
    get_all_edges_from_vcg_graphs,
    get_total_missings,
    get_vcg_graphs_from_build_dir,
)
from szuncover.config import SZuncoverConfig
from szuncover.gcc_vcg_parser import VCG_Edge
from szuncover.report import (
    FirmwareReport,
    build_json_tag_entry,
    format_calltree_markdown,
    format_framed_table,
    format_progressbar,
    get_report,
    md_collapsible,
    write_or_print_json_report,
)

logger = logging.getLogger()

BOARD_TABLE_COLUMNS: list[tuple[str, int, str]] = [
    ("Board", 28, "<"),
    ("Max Use", 7, ">"),
    ("Size", 7, ">"),
    ("Use %", 7, ">"),
    ("Unres.", 6, ">"),
    ("No SU", 6, ">"),
    ("Usage", 20, "<"),
]


@dataclass
class BoardBuildReport:
    board_name: str
    build_dir: str
    report: FirmwareReport
    edges: list[VCG_Edge]


@dataclass
class MultiBoardReport:
    boards: list[BoardBuildReport]
    config: SZuncoverConfig
    has_overflows: bool = False


def discover_board_builds(wildcard_path: str) -> list[tuple[str, str]]:
    if wildcard_path.count("*") != 1:
        raise ValueError(f"--boardreport path must contain exactly one '*', got: {wildcard_path!r}")

    norm_pattern = os.path.normpath(wildcard_path)
    pattern_parts = PurePath(norm_pattern).parts
    wildcard_indices = [idx for idx, part in enumerate(pattern_parts) if "*" in part]
    if len(wildcard_indices) != 1:
        raise ValueError(f"Could not locate wildcard folder segment in path: {wildcard_path!r}")
    wildcard_idx = wildcard_indices[0]

    board_builds: list[tuple[str, str]] = []
    for match in glob.glob(norm_pattern):
        if not os.path.isdir(match):
            continue
        match_norm = os.path.normpath(match)
        match_parts = PurePath(match_norm).parts
        if len(match_parts) != len(pattern_parts):
            continue
        board_name = match_parts[wildcard_idx]
        board_builds.append((board_name, match_norm))

    board_builds.sort(key=lambda item: (item[0], item[1]))
    if not board_builds:
        raise ValueError(f"No board build directories matched pattern: {wildcard_path!r}")

    return board_builds


def get_board_report(wildcard_path: str, config: SZuncoverConfig) -> MultiBoardReport:
    board_dirs = discover_board_builds(wildcard_path)
    boards: list[BoardBuildReport] = []

    for board_name, build_dir in board_dirs:
        vcg_graphs = get_vcg_graphs_from_build_dir(build_dir)
        fn_callee_map = build_call_graph(vcg_graphs, config.dynamic_calls)
        edges = get_all_edges_from_vcg_graphs(vcg_graphs)
        report = get_report(fn_callee_map, config)
        boards.append(
            BoardBuildReport(
                board_name=board_name,
                build_dir=build_dir,
                report=report,
                edges=edges,
            )
        )

    has_overflows = any(board.report.has_overflows for board in boards)
    return MultiBoardReport(boards=boards, config=config, has_overflows=has_overflows)


def _load_board_report_or_exit(wildcard_path: str, config: SZuncoverConfig) -> MultiBoardReport:
    try:
        return get_board_report(wildcard_path, config)
    except ValueError as exc:
        logger.error(str(exc))
        sys.exit(1)


def print_stack_size_report(wildcard_path: str, config: SZuncoverConfig) -> MultiBoardReport:
    multi_report = _load_board_report_or_exit(wildcard_path, config)

    for thread_idx, conf_thread in enumerate(config.threads):
        logger.info(f"Thread: {conf_thread.thread_entry_name} (Stack Size: {conf_thread.stack_size} bytes)")
        limit_str = str(conf_thread.stack_size)
        rows: list[list[str]] = []
        for board in multi_report.boards:
            thread = board.report.threads[thread_idx]
            if thread.root:
                used_str = str(thread.worst_stack_use)
                pct_str = f"{thread.stack_use_percent:.1f}%"
                unresolved_str = str(len(thread.errors.unresolved_calls))
                missing_su_str = str(len(thread.errors.missing_stack_sizes))
                bar = format_progressbar(thread.stack_use_percent)
                rows.append([board.board_name, used_str, limit_str, pct_str, unresolved_str, missing_su_str, bar])
            else:
                bar = format_progressbar(0.0)
                rows.append([board.board_name, "missing", limit_str, "N/A", "N/A", "N/A", bar])

        for line in format_framed_table(BOARD_TABLE_COLUMNS, rows):
            logger.info(line)

    logger.warning("WARNING: Given calltree info may limit this analysis: ")
    for board in multi_report.boards:
        stats = get_total_missings(board.report.fn_callee_map, config.dynamic_calls)
        logger.warning(
            f"* {board.board_name}: {len(board.report.fn_callee_map)} functions, {len(board.edges)} edges, "
            f"{len(stats.missing_stack_sizes)} missing stack sizes, "
            f"{len(stats.missing_calls)} missing call matches, "
            f"{len(stats.unresolved_calls)} unresolved dynamic calls"
        )
        if stats.unbounded_dynamic_stack:
            nr_unbounded = len(stats.unbounded_dynamic_stack)
            logger.warning(f"\t* {nr_unbounded} functions with unbounded dynamic stack (e.g. alloca/VLA):")
            for fn_name in sorted(stats.unbounded_dynamic_stack):
                logger.warning(f"\t\t* {fn_name}")
        if stats.duplicate_global_definitions:
            nr_dups = len(stats.duplicate_global_definitions)
            logger.warning(f"\t* {nr_dups} duplicate global definitions across .ci files:")
            for fn_name, locs in sorted(stats.duplicate_global_definitions.items()):
                logger.warning(f"\t\t* {fn_name}: {', '.join(locs)}")
        if stats.missing_dynamic_callers:
            nr_unmatched = len(stats.missing_dynamic_callers)
            logger.warning(f"\t* {nr_unmatched} configured dynamic calls not found in any .ci file: ")
            logger.warning("\n\t*".join(sorted(stats.missing_dynamic_callers)))

    if multi_report.has_overflows:
        sys.exit(1)

    return multi_report


def print_markdown_stack_size_report(wildcard_path: str, config: SZuncoverConfig) -> MultiBoardReport:
    multi_report = _load_board_report_or_exit(wildcard_path, config)

    logger.info("## Board stack check\n\n")
    logger.info("### Stack usage summary\n\n")
    for thread_idx, conf_thread in enumerate(config.threads):
        thread_fn_name = conf_thread.thread_entry_name
        stack_size = conf_thread.stack_size
        logger.info(f"#### `{thread_fn_name}` (Stack Size: {stack_size} bytes)\n")
        logger.info("| Board | Max Stack Use | Stack Size | Usage % | Unresolved calls | Missing stacksizes |")
        logger.info("| ----------- | ----------- | ----------- | ----------- | ----------- | ----------- |")
        for board in multi_report.boards:
            thread = board.report.threads[thread_idx]
            if thread.root:
                logger.info(
                    f"| {board.board_name} | {thread.worst_stack_use} | {stack_size} | "
                    f"{thread.stack_use_percent:3.1f}% | {len(thread.errors.unresolved_calls)} | "
                    f"{len(thread.errors.missing_stack_sizes)} |"
                )
            else:
                logger.info(
                    f"| {board.board_name} | (function not found in build artifacts) | {stack_size} | - | - | - |"
                )
        logger.info("")

    logger.info("### Stack usage details - worst cases found\n")
    for thread_idx, conf_thread in enumerate(config.threads):
        found_entries = [
            (board, board.report.threads[thread_idx])
            for board in multi_report.boards
            if board.report.threads[thread_idx].root is not None
        ]
        if not found_entries:
            continue

        has_thread_overflow = any(thread.has_overflows for _, thread in found_entries)
        note_type = "caution" if has_thread_overflow else "warning"
        worst_board, worst_thread = max(found_entries, key=lambda pair: pair[1].worst_stack_use)

        body_parts = [
            format_calltree_markdown(thread, f"{board.board_name} Calltree") for board, thread in found_entries
        ]
        header = f"Worst Calltrees for {conf_thread.thread_entry_name}"
        summary = (
            f"Peak stack use: {worst_thread.worst_stack_use} / {conf_thread.stack_size} bytes "
            f"({worst_thread.stack_use_percent:.1f}%) on {worst_board.board_name}, "
            f"expand for {len(found_entries)} board calltrees."
        )
        logger.info(md_collapsible(note_type, header, summary, "\n".join(body_parts)))

    logger.info("### Missing information\n\n")
    logger.info("| Board | Functions | Calls | Dynamic calls (Functions) | Missing stacksizes | Unmatched calls |")
    logger.info("| ----------- | ----------- | ----------- | ----------- | ----------- | ----------- |")
    for board in multi_report.boards:
        stats = get_total_missings(board.report.fn_callee_map, config.dynamic_calls)
        nr_calls = sum(len(f.edges) for f in board.report.fn_callee_map.values())
        total_dyn_calls = sum(stats.unresolved_calls.values())
        logger.info(
            f"| {board.board_name} | {len(board.report.fn_callee_map)} | {nr_calls} | "
            f"{total_dyn_calls} ({len(stats.unresolved_calls)}) | {len(stats.missing_stack_sizes)} | "
            f"{len(stats.missing_calls)} |"
        )

    for board in multi_report.boards:
        stats = get_total_missings(board.report.fn_callee_map, config.dynamic_calls)
        if not (
            stats.missing_stack_sizes
            or stats.missing_calls
            or stats.unresolved_calls
            or stats.unbounded_dynamic_stack
            or stats.duplicate_global_definitions
        ):
            continue
        detail_sections: list[str] = []
        if stats.missing_stack_sizes:
            missing_su = "\n* ".join(sorted(stats.missing_stack_sizes))
            detail_sections.append(f"**Missing stacksizes**\n\n* {missing_su}\n")
        if stats.missing_calls:
            unmatched = "\n* ".join(f"{caller} -> {callee}" for caller, callee in stats.missing_calls)
            detail_sections.append(f"**Unmatched calls**\n\n* {unmatched}\n")
        if stats.unresolved_calls:
            unresolved = "\n* ".join(
                f"{fn} has {count} dynamic calls" for fn, count in sorted(stats.unresolved_calls.items())
            )
            detail_sections.append(f"**Dynamic calls**\n\n* {unresolved}\n")
        if stats.unbounded_dynamic_stack:
            unbounded = "\n* ".join(sorted(stats.unbounded_dynamic_stack))
            detail_sections.append(f"**Unbounded dynamic stack frames**\n\n* {unbounded}\n")
        if stats.duplicate_global_definitions:
            dups = "\n* ".join(
                f"{fn}: {', '.join(locs)}" for fn, locs in sorted(stats.duplicate_global_definitions.items())
            )
            detail_sections.append(f"**Duplicate global definitions**\n\n* {dups}\n")
        logger.info(
            md_collapsible(
                "warning",
                f"Missing information details for {board.board_name}",
                "Expand to see all functions in detail",
                "\n".join(detail_sections),
            )
        )

    if multi_report.has_overflows:
        sys.exit(1)

    return multi_report


def build_json_board_report(
    multi_report: MultiBoardReport,
    tag_prefix: str | None = None,
    timestamp: str | None = None,
) -> dict[str, dict[str, object]]:
    report_timestamp = timestamp or datetime.now(UTC).isoformat()
    payload: dict[str, dict[str, object]] = {}
    for board in multi_report.boards:
        board_tag = f"{tag_prefix}_{board.board_name}" if tag_prefix else board.board_name
        payload[board_tag] = build_json_tag_entry(board.report, timestamp=report_timestamp)
    return payload


def get_json_stack_size_report(
    wildcard_path: str,
    config: SZuncoverConfig,
    tag_prefix: str | None = None,
    timestamp: str | None = None,
) -> dict[str, dict[str, object]]:
    multi_report = get_board_report(wildcard_path, config)
    return build_json_board_report(multi_report, tag_prefix=tag_prefix, timestamp=timestamp)


def print_json_stack_size_report(
    wildcard_path: str,
    config: SZuncoverConfig,
    output_path: str | None = None,
    tag_prefix: str | None = None,
    timestamp: str | None = None,
) -> str:
    multi_report = _load_board_report_or_exit(wildcard_path, config)
    payload = build_json_board_report(multi_report, tag_prefix=tag_prefix, timestamp=timestamp)
    json_str = write_or_print_json_report(payload, output_path=output_path)

    if multi_report.has_overflows:
        sys.exit(1)

    return json_str
