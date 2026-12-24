import json
import logging
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime

from szuncover.calltree import (
    MissingStats,
    ThreadStats,
    build_symbol_name_index,
    deepest_call_tree,
    get_total_missings,
    normalize_fn_name,
    resolve_config_symbol_keys,
    resolve_edge_target,
    split_file_and_symbol,
)
from szuncover.config import SZuncoverConfig
from szuncover.gcc_vcg_parser import GCC_INDIRECT_CALL_LABEL, FunctionCalleeEntry, VCG_Edge

logger = logging.getLogger()

REPORT_TABLE_COLUMNS: list[tuple[str, int, str]] = [
    ("Thread", 28, "<"),
    ("Max Use", 7, ">"),
    ("Size", 7, ">"),
    ("Use %", 7, ">"),
    ("Usage", 20, "<"),
]


@dataclass
class FirmwareReport:
    config: SZuncoverConfig
    threads: list[ThreadStats]
    has_overflows: bool = False
    fn_callee_map: dict[str, FunctionCalleeEntry] = field(default_factory=dict)
    fn_worst_stack_use: dict[str, int] = field(default_factory=dict)


def format_progressbar(stack_use_percent: float) -> str:
    filled = min(20, max(0, int(stack_use_percent / 100.0 * 20)))
    empty = 20 - filled
    return f"{filled * '█'}{empty * '-'}"


def abbreviate_middle(text: str, max_len: int) -> str:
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


def format_cell(text: str, width: int, align: str) -> str:
    abbreviated = abbreviate_middle(text, width)
    if align == ">":
        return f"{abbreviated:>{width}}"
    return f"{abbreviated:<{width}}"


def format_framed_table(
    columns: list[tuple[str, int, str]],
    rows: list[list[str]],
) -> list[str]:
    top_border = "┌" + "┬".join("─" * (width + 2) for _, width, _ in columns) + "┐"
    header_separator = "├" + "┼".join("─" * (width + 2) for _, width, _ in columns) + "┤"
    bottom_border = "└" + "┴".join("─" * (width + 2) for _, width, _ in columns) + "┘"

    header_cells = [format_cell(title, width, align) for title, width, align in columns]
    header_line = "│" + "│".join(f" {cell} " for cell in header_cells) + "│"

    lines = [top_border, header_line, header_separator]
    for row in rows:
        formatted_cells = [format_cell(value, width, align) for value, (_, width, align) in zip(row, columns)]
        lines.append("│" + "│".join(f" {cell} " for cell in formatted_cells) + "│")
    lines.append(bottom_border)
    return lines


def format_calltree_markdown(thread: ThreadStats, heading: str = "Calltree") -> str:
    if not thread.root or not thread.max_stack_call_path:
        return f"**{heading}**: not available\n"
    stack_sum = 0
    lines = [f"**{heading}** ({len(thread.max_stack_call_path)} calls deep, total {thread.worst_stack_use} bytes):\n"]
    for entry in thread.max_stack_call_path:
        stack_size = (
            entry.node.label.stack_size if entry.node.label and isinstance(entry.node.label.stack_size, int) else 0
        )
        stack_sum += stack_size
        lines.append(f"* {entry.title} StackSize: {stack_size} bytes (Sum: {stack_sum})")
    return "\n".join(lines) + "\n"


def get_report(fn_callee_map: dict[str, FunctionCalleeEntry], config: SZuncoverConfig):
    report = FirmwareReport(threads=[], config=config, fn_callee_map=fn_callee_map)
    name_index = build_symbol_name_index(fn_callee_map)
    for conf_thread_entry in config.threads:
        thread_name = conf_thread_entry.thread_entry_name
        thread_stack_size = conf_thread_entry.stack_size
        stats = MissingStats(unresolved_calls={}, missing_stack_sizes=set(), missing_calls=[])
        threadstats = ThreadStats(config=conf_thread_entry, errors=stats)

        matched_keys = resolve_config_symbol_keys(
            thread_name,
            fn_callee_map,
            name_index=name_index,
            warn_ambiguous=True,
            context="thread",
        )
        if matched_keys:
            best_root: FunctionCalleeEntry | None = None
            best_worst = -1
            best_path: list[FunctionCalleeEntry] = []
            best_stats = stats
            for candidate_key in matched_keys:
                candidate_root = fn_callee_map[candidate_key]
                candidate_stats = MissingStats(unresolved_calls={}, missing_stack_sizes=set(), missing_calls=[])
                thread_memo: dict[str, tuple[int, list[FunctionCalleeEntry]]] = {}
                worst_stack_size, max_path = deepest_call_tree(
                    candidate_root, fn_callee_map, candidate_stats, memo=thread_memo
                )
                for fn_key, (fn_worst, _) in thread_memo.items():
                    prev = report.fn_worst_stack_use.get(fn_key)
                    if prev is None or fn_worst > prev:
                        report.fn_worst_stack_use[fn_key] = fn_worst
                if best_root is None or worst_stack_size > best_worst:
                    best_root = candidate_root
                    best_worst = worst_stack_size
                    best_path = max_path
                    best_stats = candidate_stats

            threadstats.root = best_root
            threadstats.worst_stack_use = best_worst
            threadstats.max_stack_call_path = best_path
            threadstats.errors = best_stats
            if best_worst >= thread_stack_size:
                threadstats.has_overflows = report.has_overflows = True
            threadstats.stack_use_percent = best_worst / thread_stack_size * 100
        report.threads += [threadstats]
    return report


def md_collapsible(msgType, summaryHeader, summaryMsg, msgBody: str):
    return f"""

>>> [!{msgType}] {summaryHeader}

<details>
<summary>

{summaryMsg}

</summary>

{msgBody}

</details>

>>>

"""


def print_stack_size_report(report: FirmwareReport, edges: list[VCG_Edge]):
    rows: list[list[str]] = []
    for thread in report.threads:
        thread_fn_name = thread.config.thread_entry_name
        limit_str = str(thread.config.stack_size)
        if thread.root:
            used_str = str(thread.worst_stack_use)
            pct_str = f"{thread.stack_use_percent:.1f}%"
            bar = format_progressbar(thread.stack_use_percent)
            rows.append([thread_fn_name, used_str, limit_str, pct_str, bar])
        else:
            rows.append([thread_fn_name, "missing", limit_str, "N/A", format_progressbar(0.0)])

    for line in format_framed_table(REPORT_TABLE_COLUMNS, rows):
        logger.info(line)

    logger.warning("WARNING: Given calltree info may limit this analysis: ")
    logger.warning("* number of functions with unresolved calls in thread:")
    for thread in report.threads:
        total_calls_to_unresolved_all_calls = sum(thread.errors.unresolved_calls.values())
        logger.warning(
            f"\t* {thread.config.thread_entry_name}: {len(thread.errors.unresolved_calls)} resulting in "
            f"{total_calls_to_unresolved_all_calls} missing calls in the calltree"
        )
    logger.warning("* number of functions with missing stacksize in calltree:")
    for thread in report.threads:
        logger.warning(f"\t* {thread.config.thread_entry_name}: {len(thread.errors.missing_stack_sizes)}")

    stats = get_total_missings(report.fn_callee_map, report.config.dynamic_calls)
    nr_mapped_edges = sum(
        1 for e in edges if normalize_fn_name(e.sourcename, report.fn_callee_map) in report.fn_callee_map
    )
    edge_count = len(edges) if edges is not None else nr_mapped_edges
    logger.warning(f"* in {len(report.fn_callee_map)} functions with {edge_count} edges:")
    if edges is not None and nr_mapped_edges != len(edges):
        logger.warning(f"\t* of {len(edges)} function call only {nr_mapped_edges} could be mapped")
    logger.warning(f"\t* {len(stats.missing_stack_sizes)} functions with missing stack sizes")
    logger.warning(f"\t* {len(stats.missing_calls)} functions with missing call matches")
    logger.warning(f"\t* {len(stats.unresolved_calls)} unresolved dynamic calls")
    if stats.unbounded_dynamic_stack:
        logger.warning(
            f"\t* {len(stats.unbounded_dynamic_stack)} functions with unbounded dynamic stack (e.g. alloca/VLA):"
        )
        for fn_name in sorted(stats.unbounded_dynamic_stack):
            logger.warning(f"\t\t* {fn_name}")
    if stats.duplicate_global_definitions:
        logger.warning(f"\t* {len(stats.duplicate_global_definitions)} duplicate global definitions across .ci files:")
        for fn_name, locs in sorted(stats.duplicate_global_definitions.items()):
            logger.warning(f"\t\t* {fn_name}: {', '.join(locs)}")
    if stats.missing_dynamic_callers:
        nr_unfound_dyn_calls = len(stats.missing_dynamic_callers)
        logger.warning(f"\t* {nr_unfound_dyn_calls} configured dynamic call callers not found in any .ci file:")
        for caller in sorted(stats.missing_dynamic_callers):
            logger.warning(f"\t\t* {caller}")

    if report.has_overflows:
        sys.exit(1)


def print_markdown_stack_size_report(report: FirmwareReport):
    logger.info("## Stack check\n\n")
    logger.info("### Stack usage summary\n\n")
    logger.info("| Thread name | Max Stack Use | Usage % | Unresolved calls | Missing stacksizes |")
    logger.info("| ----------- | ----------- | ----------- | ----------- | ----------- |")
    for thread in report.threads:
        thread_fn_name = thread.config.thread_entry_name
        if thread.root:
            logger.info(
                f"| {thread_fn_name} | {thread.worst_stack_use} | {thread.stack_use_percent:3.1f}% | "
                f"{len(thread.errors.unresolved_calls)} | {len(thread.errors.missing_stack_sizes)} |"
            )
        else:
            logger.info(f"| {thread_fn_name:<30} | (function not | found in | build artifacts)   |")

    logger.info("\n### Stack usage details - worst cases found\n")
    for thread in report.threads:
        if not thread.root:
            continue
        note_type = "caution" if thread.has_overflows else "warning"
        stackliststr = format_calltree_markdown(thread, "Calltree")
        threadWarningHeader = f"Worst Calltree for {thread.config.thread_entry_name}"
        threadWarningSummary = f"Is {len(thread.max_stack_call_path)} calls deep, expand for details."
        warningDetails = md_collapsible(note_type, threadWarningHeader, threadWarningSummary, stackliststr)
        logger.info(warningDetails)

    logger.info("### Missing information\n\n")
    for thread in report.threads:
        logger.info(
            f"* {thread.config.thread_entry_name} at least {sum(thread.errors.unresolved_calls.values())} dynamic calls in "
            f"{len(thread.errors.unresolved_calls.keys())} functions left to resolve. {len(thread.errors.missing_stack_sizes)} functions with missing stack sizes."
        )

    stats = get_total_missings(report.fn_callee_map, report.config.dynamic_calls)
    totalNrDynamicCalls = sum(stats.unresolved_calls.values())
    nrFunctionsWithDynamicCalls = len(stats.unresolved_calls)
    nrFunctionsWithoutStackSize = len(stats.missing_stack_sizes)
    nrFunctionsWithMissingCalls = len(stats.missing_calls)  # TODO zero...
    nrMissingDynamicCallers = len(stats.missing_dynamic_callers)
    nrCalls = sum(len(f.edges) for f in report.fn_callee_map.values())

    # totalNrResolvedCalls TODO not just count configured but successfully mapped calls
    print("\n**Consider adding or extending a config and add unresolved calls for better results**")
    print(f"\nThere are in {len(report.fn_callee_map)} functions and {nrCalls} calls at least:\n")
    print(f"* {totalNrDynamicCalls} dynamic calls in {nrFunctionsWithDynamicCalls} functions")
    print(f"* {nrFunctionsWithoutStackSize} functions without stacksize (often from linked libraries)")
    print(f"* {nrFunctionsWithMissingCalls} function calls which could not be found")
    if nrMissingDynamicCallers:
        print(f"* {nrMissingDynamicCallers} configured dynamic call callers not found in any .ci file")
    if stats.unbounded_dynamic_stack:
        print(f"* {len(stats.unbounded_dynamic_stack)} functions with unbounded dynamic stack (e.g. alloca/VLA)")
    if stats.duplicate_global_definitions:
        print(f"* {len(stats.duplicate_global_definitions)} duplicate global definitions across .ci files")
    # TODO %d dynamic calls are already resolved.\n"
    print("\n**Note**: The number of dynamic calls might be higher then the number of dynamic branch instructions.")
    print("      Like in a workqueue a single dynamic branch can execute more then on work tasks.")

    missingWarnSummary = "Expand to see all functions in detail"
    fnStackMissingWarnBody = "\n* " + "\n* ".join(stats.missing_stack_sizes)
    fnStackMissingWarning = md_collapsible("warning", "Missing stacksizes", missingWarnSummary, fnStackMissingWarnBody)
    logger.info(fnStackMissingWarning)

    missingCallsWarnBody = "\n* " + "\n* ".join(call[0] + " -> " + call[1] for call in stats.missing_calls)
    missingCallsWarning = md_collapsible("warning", "Unmatched calls", missingWarnSummary, missingCallsWarnBody)
    logger.info(missingCallsWarning)

    fnUnresolvedWarn = [f + " has " + str(x) + " dynamic calls" for f, x in stats.unresolved_calls.items()]
    fnUnresolvedWarnBody = "\n* " + "\n* ".join(fnUnresolvedWarn)
    fnStackMissingWarning = md_collapsible("warning", "Dynamic calls", missingWarnSummary, fnUnresolvedWarnBody)
    logger.info(fnStackMissingWarning)

    if stats.missing_dynamic_callers:
        missingDynBody = "\n* " + "\n* ".join(sorted(stats.missing_dynamic_callers))
        missingDynWarning = md_collapsible(
            "warning", "Configured dynamic callers not found", missingWarnSummary, missingDynBody
        )
        logger.info(missingDynWarning)

    if stats.unbounded_dynamic_stack:
        unboundedBody = "\n* " + "\n* ".join(sorted(stats.unbounded_dynamic_stack))
        unboundedWarning = md_collapsible(
            "warning", "Unbounded dynamic stack frames", missingWarnSummary, unboundedBody
        )
        logger.info(unboundedWarning)

    if stats.duplicate_global_definitions:
        dupBody = "\n* " + "\n* ".join(
            f"{fn_name}: {', '.join(locs)}" for fn_name, locs in sorted(stats.duplicate_global_definitions.items())
        )
        dupWarning = md_collapsible("warning", "Duplicate global definitions", missingWarnSummary, dupBody)
        logger.info(dupWarning)

    if report.has_overflows:
        sys.exit(1)


def _get_entry_file(entry: FunctionCalleeEntry) -> str | None:
    if entry.node.label and entry.node.label.file_name:
        return entry.node.label.file_name
    file_part, _ = split_file_and_symbol(entry.node.title)
    return file_part


def _build_fn_ref(name: str, file_name: str | None = None) -> dict[str, str]:
    if file_name:
        return {"name": name, "file": file_name}
    return {"name": name}


def build_json_tag_entry(
    report: FirmwareReport,
    timestamp: str | None = None,
) -> dict[str, object]:
    real_fn_names = sorted(
        name for name, entry in report.fn_callee_map.items() if entry.node.title != GCC_INDIRECT_CALL_LABEL
    )
    file_by_name = {name: _get_entry_file(report.fn_callee_map[name]) for name in real_fn_names}
    ref_by_name = {name: _build_fn_ref(report.fn_callee_map[name].title, file_by_name[name]) for name in real_fn_names}

    callees_by_name: dict[str, list[dict[str, object]]] = {name: [] for name in real_fn_names}
    callers_by_name: dict[str, list[dict[str, object]]] = {name: [] for name in real_fn_names}
    caller_files_by_name: dict[str, list[str]] = {name: [] for name in real_fn_names}

    for caller_name in real_fn_names:
        caller_entry = report.fn_callee_map[caller_name]
        caller_ref = ref_by_name[caller_name]
        caller_file = file_by_name[caller_name]

        for edge in caller_entry.edges:
            if edge.targetname == GCC_INDIRECT_CALL_LABEL:
                callees_by_name[caller_name].append({"from": dict(caller_ref), "dynamic": True})
                continue

            target_key = resolve_edge_target(edge, report.fn_callee_map)
            is_dynamic = bool(edge.dynamic)
            if target_key is not None and target_key in ref_by_name:
                callee_ref = ref_by_name[target_key]
                callees_by_name[caller_name].append({
                    "from": dict(caller_ref),
                    "to": dict(callee_ref),
                    "dynamic": is_dynamic,
                })
                callers_by_name[target_key].append({
                    "from": dict(caller_ref),
                    "to": dict(callee_ref),
                    "dynamic": is_dynamic,
                })
                if caller_file:
                    caller_files_by_name[target_key].append(caller_file)
            else:
                target_name = normalize_fn_name(edge.targetname, report.fn_callee_map)
                unmatched_file, _ = split_file_and_symbol(edge.targetname)
                callees_by_name[caller_name].append({
                    "from": dict(caller_ref),
                    "to": _build_fn_ref(target_name, unmatched_file),
                    "dynamic": is_dynamic,
                })

    functions: list[dict[str, object]] = []
    for fn_name in real_fn_names:
        entry = report.fn_callee_map[fn_name]
        label = entry.node.label
        entry_file = file_by_name[fn_name]
        fn_symbol: dict[str, object] = {
            "name": entry.title,
        }
        if entry_file:
            fn_symbol["file"] = entry_file
        if label and isinstance(label.line, int):
            fn_symbol["line"] = label.line
        fn_symbol["callers"] = callers_by_name[fn_name]
        fn_symbol["callees"] = callees_by_name[fn_name]
        if entry_file:
            fn_symbol["called_from_other_file"] = any(c_file != entry_file for c_file in caller_files_by_name[fn_name])
        fn_symbol["performs_indirect_call"] = bool(
            entry.performs_indirect_call
            or any(e.targetname == GCC_INDIRECT_CALL_LABEL or e.dynamic for e in entry.edges)
        )
        if label and isinstance(label.stack_size, int):
            fn_symbol["stack_size"] = label.stack_size
        if label and label.stack_qualifier:
            fn_symbol["stack_qualifiers"] = label.stack_qualifier
        functions.append(fn_symbol)

    stack_report: dict[str, dict[str, object]] = {}
    for thread in report.threads:
        if not thread.root:
            continue
        call_stack: list[dict[str, object]] = []
        for frame_entry in thread.max_stack_call_path or []:
            frame_label = frame_entry.node.label
            frame_stack_size: int | str = (
                frame_label.stack_size if frame_label and isinstance(frame_label.stack_size, int) else "unknown"
            )
            call_stack.append({
                "function": frame_entry.node.title,
                "name": frame_entry.title,
                "stack_size": frame_stack_size,
            })
        stack_report[thread.config.thread_entry_name] = {
            "max_static_stack_size": thread.worst_stack_use,
            "max_stack_size": thread.config.stack_size,
            "call_stack": call_stack,
        }

    report_timestamp = timestamp or datetime.now(UTC).isoformat()
    return {
        "timestamp": report_timestamp,
        "stack_report": stack_report,
        "functions": functions,
    }


def write_or_print_json_report(
    payload: dict[str, dict[str, object]],
    output_path: str | None = None,
) -> str:
    json_str = json.dumps(payload, indent=4)
    if output_path:
        with open(output_path, "w", encoding="utf-8") as json_file:
            json_file.write(json_str + "\n")
    else:
        print(json_str)
    return json_str


def get_json_stack_size_report(
    report: FirmwareReport,
    tag: str = "default",
    timestamp: str | None = None,
) -> dict[str, dict[str, object]]:
    return {tag: build_json_tag_entry(report, timestamp=timestamp)}


def print_json_stack_size_report(
    report: FirmwareReport,
    output_path: str | None = None,
    tag: str = "default",
    timestamp: str | None = None,
) -> str:
    payload = get_json_stack_size_report(report, tag=tag, timestamp=timestamp)
    json_str = write_or_print_json_report(payload, output_path=output_path)

    if report.has_overflows:
        sys.exit(1)

    return json_str
