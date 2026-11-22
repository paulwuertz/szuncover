import logging
import sys
from dataclasses import dataclass

from szuncover.calltree import (
    NO_WORST_STACK_SIZE_YET,
    ThreadStats,
    get_total_missings,
)
from szuncover.config import SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import GCC_INDIRECT_CALL_LABEL, VCG_Edge
from szuncover.report import FirmwareReport, md_collapsible

logger = logging.getLogger()

DIFF_TABLE_COLUMNS: list[tuple[str, int, str]] = [
    ("Thread", 28, "<"),
    ("Ref", 7, ">"),
    ("Current", 7, ">"),
    ("Diff", 7, ">"),
    ("Size", 7, ">"),
    ("Use %", 7, ">"),
    ("Diff %", 7, ">"),
    ("Usage", 20, "<"),
]


@dataclass
class ThreadDiffStats:
    config: ThreadConfig
    current: ThreadStats
    ref: ThreadStats
    stack_use_diff: int | None = None
    stack_use_percent_diff: float | None = None
    unresolved_calls_diff: int = 0
    missing_stack_sizes_diff: int = 0
    has_overflows: bool = False
    is_new_overflow: bool = False
    is_resolved_overflow: bool = False


@dataclass
class FunctionStackDiff:
    name: str
    current_stack_size: int | None
    ref_stack_size: int | None
    stack_size_diff: int | None
    current_worst_stack_use: int | None
    ref_worst_stack_use: int | None
    worst_stack_use_diff: int | None


@dataclass
class CallGraphDiffReport:
    threads: list[ThreadDiffStats]
    current_report: FirmwareReport
    ref_report: FirmwareReport
    changed_functions: list[FunctionStackDiff]
    added_functions: list[str]
    removed_functions: list[str]
    has_overflows: bool = False


def _format_signed_int(value: int) -> str:
    if value == 0:
        return "0"
    return f"{value:+d}"


def _format_signed_float(value: float) -> str:
    if abs(value) < 0.05:
        return "0.0"
    return f"{value:+.1f}"


def _format_progressbar(stack_use_percent: float) -> str:
    filled = min(20, max(0, int(stack_use_percent / 100.0 * 20)))
    empty = 20 - filled
    return f"{filled * '█'}{empty * '-'}"


def _abbreviate_middle(text: str, max_len: int) -> str:
    if max_len <= 0:
        return ""
    if len(text) <= max_len:
        return text
    if max_len <= 3:
        return "." * max_len
    keep = max_len - 3
    left = (keep + 1) // 2
    right = keep - left
    if right == 0:
        return f"{text[:left]}..."
    return f"{text[:left]}...{text[-right:]}"


def _format_cell(text: str, width: int, align: str) -> str:
    abbreviated = _abbreviate_middle(text, width)
    if align == ">":
        return f"{abbreviated:>{width}}"
    return f"{abbreviated:<{width}}"


def _format_framed_table(
    columns: list[tuple[str, int, str]],
    rows: list[list[str]],
) -> list[str]:
    top_border = "┌" + "┬".join("─" * (width + 2) for _, width, _ in columns) + "┐"
    header_separator = "├" + "┼".join("─" * (width + 2) for _, width, _ in columns) + "┤"
    bottom_border = "└" + "┴".join("─" * (width + 2) for _, width, _ in columns) + "┘"

    header_cells = [_format_cell(title, width, align) for title, width, align in columns]
    header_line = "│" + "│".join(f" {cell} " for cell in header_cells) + "│"

    lines = [top_border, header_line, header_separator]
    for row in rows:
        formatted_cells = [_format_cell(value, width, align) for value, (_, width, align) in zip(row, columns)]
        lines.append("│" + "│".join(f" {cell} " for cell in formatted_cells) + "│")
    lines.append(bottom_border)
    return lines


def _abbreviate_middle(text: str, max_len: int) -> str:
    if len(text) <= max_len:
        return text
    keep = max_len - 3
    left = (keep + 1) // 2
    right = keep - left
    if right <= 0:
        return f"{text[:left]}..."
    return f"{text[:left]}...{text[-right:]}"


def _format_cell(text: str, width: int, align: str) -> str:
    abbreviated = _abbreviate_middle(text, width)
    if align == ">":
        return f"{abbreviated:>{width}}"
    return f"{abbreviated:<{width}}"


def _format_framed_table(
    columns: list[tuple[str, int, str]],
    rows: list[list[str]],
) -> list[str]:
    top_border = "┌" + "┬".join("─" * (width + 2) for _, width, _ in columns) + "┐"
    header_separator = "├" + "┼".join("─" * (width + 2) for _, width, _ in columns) + "┤"
    bottom_border = "└" + "┴".join("─" * (width + 2) for _, width, _ in columns) + "┘"

    header_cells = [_format_cell(title, width, align) for title, width, align in columns]
    header_line = "│" + "│".join(f" {cell} " for cell in header_cells) + "│"

    lines = [top_border, header_line, header_separator]
    for row in rows:
        formatted_cells = [_format_cell(value, width, align) for value, (_, width, align) in zip(row, columns)]
        lines.append("│" + "│".join(f" {cell} " for cell in formatted_cells) + "│")
    lines.append(bottom_border)
    return lines


def _format_calltree_markdown(thread: ThreadStats, heading: str) -> str:
    if not thread.root or not thread.max_stack_call_path:
        return f"**{heading}**: not available\n"
    stack_sum = 0
    lines = [
        f"**{heading}** ({len(thread.max_stack_call_path)} calls deep, total {thread.root.worst_stack_use} bytes):\n"
    ]
    for entry in thread.max_stack_call_path:
        stack_size = (
            entry.node.label.stack_size if entry.node.label and isinstance(entry.node.label.stack_size, int) else 0
        )
        stack_sum += stack_size
        lines.append(f"* {entry.title} StackSize: {stack_size} bytes (Sum: {stack_sum})")
    return "\n".join(lines) + "\n"


def get_diff_report(
    report: FirmwareReport,
    ref_report: FirmwareReport,
    config: SZuncoverConfig,
) -> CallGraphDiffReport:
    thread_diffs: list[ThreadDiffStats] = []
    for current_thread, ref_thread in zip(report.threads, ref_report.threads):
        stack_use_diff: int | None = None
        stack_use_percent_diff: float | None = None

        if current_thread.root and ref_thread.root:
            stack_use_diff = current_thread.root.worst_stack_use - ref_thread.root.worst_stack_use
            stack_use_percent_diff = current_thread.stack_use_percent - ref_thread.stack_use_percent

        unresolved_calls_diff = len(current_thread.errors.unresolved_calls) - len(ref_thread.errors.unresolved_calls)
        missing_stack_sizes_diff = len(current_thread.errors.missing_stack_sizes) - len(
            ref_thread.errors.missing_stack_sizes
        )

        thread_diff = ThreadDiffStats(
            config=current_thread.config,
            current=current_thread,
            ref=ref_thread,
            stack_use_diff=stack_use_diff,
            stack_use_percent_diff=stack_use_percent_diff,
            unresolved_calls_diff=unresolved_calls_diff,
            missing_stack_sizes_diff=missing_stack_sizes_diff,
            has_overflows=current_thread.has_overflows,
            is_new_overflow=current_thread.has_overflows and not ref_thread.has_overflows,
            is_resolved_overflow=not current_thread.has_overflows and ref_thread.has_overflows,
        )
        thread_diffs.append(thread_diff)

    current_fn_names = {name for name, e in report.fn_callee_map.items() if e.node.title != GCC_INDIRECT_CALL_LABEL}
    ref_fn_names = {name for name, e in ref_report.fn_callee_map.items() if e.node.title != GCC_INDIRECT_CALL_LABEL}
    added_functions = sorted(current_fn_names - ref_fn_names)
    removed_functions = sorted(ref_fn_names - current_fn_names)

    changed_functions: list[FunctionStackDiff] = []
    for fn_name in sorted(current_fn_names & ref_fn_names):
        curr_fn = report.fn_callee_map[fn_name]
        ref_fn = ref_report.fn_callee_map[fn_name]

        curr_sz = curr_fn.node.label.stack_size if curr_fn.node.label else None
        ref_sz = ref_fn.node.label.stack_size if ref_fn.node.label else None

        if curr_sz == ref_sz:
            continue

        sz_diff = curr_sz - ref_sz if isinstance(curr_sz, int) and isinstance(ref_sz, int) else None
        curr_worst = curr_fn.worst_stack_use if curr_fn.worst_stack_use != NO_WORST_STACK_SIZE_YET else None
        ref_worst = ref_fn.worst_stack_use if ref_fn.worst_stack_use != NO_WORST_STACK_SIZE_YET else None
        worst_diff = curr_worst - ref_worst if curr_worst is not None and ref_worst is not None else None

        fn_stack_diff = FunctionStackDiff(
            name=fn_name,
            current_stack_size=curr_sz,
            ref_stack_size=ref_sz,
            stack_size_diff=sz_diff,
            current_worst_stack_use=curr_worst,
            ref_worst_stack_use=ref_worst,
            worst_stack_use_diff=worst_diff,
        )
        changed_functions.append(fn_stack_diff)

    changed_functions.sort(
        key=lambda item: (
            -(abs(item.stack_size_diff) if item.stack_size_diff is not None else -1),
            item.name,
        )
    )

    return CallGraphDiffReport(
        threads=thread_diffs,
        current_report=report,
        ref_report=ref_report,
        changed_functions=changed_functions,
        added_functions=added_functions,
        removed_functions=removed_functions,
        has_overflows=report.has_overflows,
    )


def print_stack_size_report(
    report: FirmwareReport,
    ref_report: FirmwareReport,
    config: SZuncoverConfig,
    edges: list[VCG_Edge] | None = None,
    ref_edges: list[VCG_Edge] | None = None,
) -> CallGraphDiffReport:
    diff_report = get_diff_report(report, ref_report, config)

    rows: list[list[str]] = []
    for thread in diff_report.threads:
        thread_fn_name = thread.config.thread_entry_name
        limit_str = str(thread.config.stack_size)
        if thread.current.root and thread.ref.root:
            curr_use = str(thread.current.root.worst_stack_use)
            ref_use = str(thread.ref.root.worst_stack_use)
            diff_bytes_str = _format_signed_int(thread.stack_use_diff or 0)
            curr_pct_str = f"{thread.current.stack_use_percent:.1f}%"
            diff_pct_str = f"{_format_signed_float(thread.stack_use_percent_diff or 0.0)}%"
            bar = _format_progressbar(thread.current.stack_use_percent)
            rows.append([thread_fn_name, ref_use, curr_use, diff_bytes_str, limit_str, curr_pct_str, diff_pct_str, bar])
        elif thread.current.root:
            curr_use = str(thread.current.root.worst_stack_use)
            curr_pct_str = f"{thread.current.stack_use_percent:.1f}%"
            bar = _format_progressbar(thread.current.stack_use_percent)
            rows.append([thread_fn_name, "N/A", curr_use, "new", limit_str, curr_pct_str, "new", bar])
        elif thread.ref.root:
            ref_use = str(thread.ref.root.worst_stack_use)
            bar = _format_progressbar(0.0)
            rows.append([thread_fn_name, ref_use, "N/A", "removed", limit_str, "N/A", "removed", bar])
        else:
            bar = _format_progressbar(0.0)
            rows.append([thread_fn_name, "N/A", "N/A", "missing", limit_str, "N/A", "N/A", bar])

    for line in _format_framed_table(DIFF_TABLE_COLUMNS, rows):
        logger.info(line)

    if diff_report.changed_functions:
        logger.info("Changed function stack sizes (ref -> current):")
        for fn_diff in diff_report.changed_functions:
            ref_str = str(fn_diff.ref_stack_size) if fn_diff.ref_stack_size is not None else "N/A"
            curr_str = str(fn_diff.current_stack_size) if fn_diff.current_stack_size is not None else "N/A"
            diff_str = (
                f" ({_format_signed_int(fn_diff.stack_size_diff)})" if fn_diff.stack_size_diff is not None else ""
            )
            logger.info(f"\t* {fn_diff.name}: {ref_str} -> {curr_str} bytes{diff_str}")
    if diff_report.added_functions or diff_report.removed_functions:
        logger.info(
            f"Functions added: {len(diff_report.added_functions)}, removed: {len(diff_report.removed_functions)}"
        )

    logger.warning("WARNING: Given calltree info may limit this analysis: ")
    logger.warning("* number of functions with unresolved calls in thread (ref -> current):")
    for thread in diff_report.threads:
        curr_unresolved_fns = len(thread.current.errors.unresolved_calls)
        ref_unresolved_fns = len(thread.ref.errors.unresolved_calls)
        curr_unresolved_calls = sum(thread.current.errors.unresolved_calls.values())
        ref_unresolved_calls = sum(thread.ref.errors.unresolved_calls.values())
        logger.warning(
            f"\t* {thread.config.thread_entry_name}: {ref_unresolved_fns} -> {curr_unresolved_fns} "
            f"({_format_signed_int(thread.unresolved_calls_diff)}) resulting in "
            f"{ref_unresolved_calls} -> {curr_unresolved_calls} missing calls in the calltree"
        )
    logger.warning("* number of functions with missing stacksize in calltree (ref -> current):")
    for thread in diff_report.threads:
        curr_missing = len(thread.current.errors.missing_stack_sizes)
        ref_missing = len(thread.ref.errors.missing_stack_sizes)
        logger.warning(
            f"\t* {thread.config.thread_entry_name}: {ref_missing} -> {curr_missing} "
            f"({_format_signed_int(thread.missing_stack_sizes_diff)})"
        )

    curr_stats = get_total_missings(report.fn_callee_map)
    ref_stats = get_total_missings(ref_report.fn_callee_map)
    curr_edge_count = len(edges) if edges is not None else sum(len(f.edges) for f in report.fn_callee_map.values())
    ref_edge_count = (
        len(ref_edges) if ref_edges is not None else sum(len(f.edges) for f in ref_report.fn_callee_map.values())
    )
    curr_mapped_edges = sum(len(f.edges) for f in report.fn_callee_map.values())

    logger.warning(
        f"* in {len(ref_report.fn_callee_map)} -> {len(report.fn_callee_map)} functions with "
        f"{ref_edge_count} -> {curr_edge_count} edges:"
    )
    if edges is not None and curr_mapped_edges != len(edges):
        logger.warning(f"\t* of {len(edges)} function calls only {curr_mapped_edges} could be mapped")
    logger.warning(
        f"\t* {len(ref_stats.missing_stack_sizes)} -> {len(curr_stats.missing_stack_sizes)} "
        f"functions with missing stack sizes\n"
        f"\t* {len(ref_stats.missing_calls)} -> {len(curr_stats.missing_calls)} functions with missing call matches\n"
        f"\t* {len(ref_stats.unresolved_calls)} -> {len(curr_stats.unresolved_calls)} unresolved dynamic calls\n"
    )

    if diff_report.has_overflows:
        sys.exit(1)

    return diff_report


def print_markdown_stack_size_report(
    report: FirmwareReport,
    ref_report: FirmwareReport,
    config: SZuncoverConfig,
) -> CallGraphDiffReport:
    diff_report = get_diff_report(report, ref_report, config)

    logger.info("## Stack check diff\n\n")
    logger.info("### Stack usage summary\n\n")
    logger.info(
        "| Thread name | Ref Stack Use | Current Stack Use | Diff (bytes) | "
        "Usage % (Diff) | Unresolved calls (Diff) | Missing stacksizes (Diff) |"
    )
    logger.info("| ----------- | ----------- | ----------- | ----------- | ----------- | ----------- | ----------- |")
    for thread in diff_report.threads:
        thread_fn_name = thread.config.thread_entry_name
        if thread.current.root and thread.ref.root:
            diff_bytes_str = _format_signed_int(thread.stack_use_diff or 0)
            diff_pct_str = _format_signed_float(thread.stack_use_percent_diff or 0.0)
            unresolved_diff_str = _format_signed_int(thread.unresolved_calls_diff)
            missing_diff_str = _format_signed_int(thread.missing_stack_sizes_diff)
            logger.info(
                f"| {thread_fn_name} | {thread.ref.root.worst_stack_use} | {thread.current.root.worst_stack_use} | "
                f"{diff_bytes_str} | {thread.current.stack_use_percent:3.1f}%% ({diff_pct_str} %%) | "
                f"{len(thread.current.errors.unresolved_calls)} ({unresolved_diff_str}) | "
                f"{len(thread.current.errors.missing_stack_sizes)} ({missing_diff_str}) |"
            )
        elif thread.current.root:
            logger.info(
                f"| {thread_fn_name} | N/A | {thread.current.root.worst_stack_use} | new | "
                f"{thread.current.stack_use_percent:3.1f} %% | {len(thread.current.errors.unresolved_calls)} | "
                f"{len(thread.current.errors.missing_stack_sizes)} |"
            )
        elif thread.ref.root:
            logger.info(f"| {thread_fn_name} | {thread.ref.root.worst_stack_use} | N/A | removed | - | - | - |")
        else:
            logger.info(f"| {thread_fn_name} | (function not found in build artifacts) | - | - | - | - | - |")

    logger.info("\n### Stack usage details - worst cases found\n")
    for thread in diff_report.threads:
        if not thread.current.root and not thread.ref.root:
            continue
        if thread.has_overflows:
            note_type = "caution"
        elif (thread.stack_use_diff is not None and thread.stack_use_diff > 0) or not thread.current.root:
            note_type = "warning"
        else:
            note_type = "note"

        body_parts = []
        if thread.current.root:
            body_parts.append(_format_calltree_markdown(thread.current, "Current Calltree"))
        if thread.ref.root:
            body_parts.append(_format_calltree_markdown(thread.ref, "Reference Calltree"))

        header = f"Worst Calltree diff for {thread.config.thread_entry_name}"
        if thread.current.root and thread.ref.root:
            diff_bytes_str = _format_signed_int(thread.stack_use_diff or 0)
            summary = (
                f"Stack usage {thread.ref.root.worst_stack_use} -> {thread.current.root.worst_stack_use} bytes "
                f"({diff_bytes_str} bytes), expand for calltrees."
            )
        elif thread.current.root:
            summary = f"New in current build ({thread.current.root.worst_stack_use} bytes), expand for calltree."
        else:
            summary = f"Removed from current build (was {thread.ref.root.worst_stack_use} bytes), expand for calltree."
        logger.info(md_collapsible(note_type, header, summary, "\n".join(body_parts)))

    logger.info("### Function stack size changes\n\n")
    if diff_report.changed_functions:
        fn_table_lines = [
            "| Function | Ref Stack Size | Current Stack Size | Diff (bytes) |",
            "| ----------- | ----------- | ----------- | ----------- |",
        ]
        for fn_diff in diff_report.changed_functions:
            ref_str = str(fn_diff.ref_stack_size) if fn_diff.ref_stack_size is not None else "N/A"
            curr_str = str(fn_diff.current_stack_size) if fn_diff.current_stack_size is not None else "N/A"
            diff_str = _format_signed_int(fn_diff.stack_size_diff) if fn_diff.stack_size_diff is not None else "N/A"
            fn_table_lines.append(f"| {fn_diff.name} | {ref_str} | {curr_str} | {diff_str} |")
        summary_msg = f"{len(diff_report.changed_functions)} functions changed stack size, expand for details."
        info = md_collapsible("note", "Changed function stack sizes", summary_msg, "\n".join(fn_table_lines))
        logger.info(info)
    else:
        logger.info("No function stack size changes detected.\n")

    if diff_report.added_functions:
        added_body = "\n* " + "\n* ".join(diff_report.added_functions)
        summary_msg = f"{len(diff_report.added_functions)} functions added in current build, expand for details."
        info = md_collapsible("note", "Added functions", summary_msg, added_body)
        logger.info(info)

    if diff_report.removed_functions:
        removed_body = "\n* " + "\n* ".join(diff_report.removed_functions)
        summary_msg = f"{len(diff_report.removed_functions)} functions removed from current build, expand for details."
        info = md_collapsible("note", "Removed functions", summary_msg, removed_body)
        logger.info(info)

    logger.info("### Missing information\n\n")
    for thread in diff_report.threads:
        curr_dyn = sum(thread.current.errors.unresolved_calls.values())
        ref_dyn = sum(thread.ref.errors.unresolved_calls.values())
        logger.info(
            f"* {thread.config.thread_entry_name}: {ref_dyn} -> {curr_dyn} dynamic calls in "
            f"{len(thread.ref.errors.unresolved_calls)} -> {len(thread.current.errors.unresolved_calls)} functions "
            f"left to resolve. {len(thread.ref.errors.missing_stack_sizes)} -> "
            f"{len(thread.current.errors.missing_stack_sizes)} functions with missing stack sizes."
        )

    curr_stats = get_total_missings(report.fn_callee_map)
    ref_stats = get_total_missings(ref_report.fn_callee_map)
    curr_calls = sum(len(f.edges) for f in report.fn_callee_map.values())
    ref_calls = sum(len(f.edges) for f in ref_report.fn_callee_map.values())

    logger.info(
        f"\nIn {len(ref_report.fn_callee_map)} -> {len(report.fn_callee_map)} functions and "
        f"{ref_calls} -> {curr_calls} calls at least:\n"
        f"* {sum(ref_stats.unresolved_calls.values())} -> {sum(curr_stats.unresolved_calls.values())} "
        f"dynamic calls in {len(ref_stats.unresolved_calls)} -> {len(curr_stats.unresolved_calls)} functions\n"
        f"* {len(ref_stats.missing_stack_sizes)} -> {len(curr_stats.missing_stack_sizes)} "
        f"functions without stacksize (often from linked libraries)\n"
        f"* {len(ref_stats.missing_calls)} -> {len(curr_stats.missing_calls)} function calls which could not be found\n"
    )

    if diff_report.has_overflows:
        sys.exit(1)

    return diff_report
