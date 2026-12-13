import logging
import sys
from dataclasses import dataclass, field

from szuncover.calltree import (
    MissingStats,
    ThreadStats,
    deepest_call_tree,
    get_total_missings,
    normalize_fn_name,
    reset_node_visits,
)
from szuncover.config import SZuncoverConfig
from szuncover.gcc_vcg_parser import FunctionCalleeEntry, VCG_Edge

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


def get_report(fn_callee_map: dict[str, FunctionCalleeEntry], config: SZuncoverConfig):
    report = FirmwareReport(threads=[], config=config, fn_callee_map=fn_callee_map)
    for conf_thread_entry in config.threads:
        thread_name = conf_thread_entry.thread_entry_name
        thread_stack_size = conf_thread_entry.stack_size
        stats = MissingStats(unresolved_calls={}, missing_stack_sizes=set(), missing_calls=[])
        threadstats = ThreadStats(config=conf_thread_entry, errors=stats)
        # reset to get correct stats for each thread
        reset_node_visits(fn_callee_map)

        if thread_name in fn_callee_map:
            threadstats.root = fn_callee_map[thread_name]
            worst_stack_size, threadstats.max_stack_call_path = deepest_call_tree(
                threadstats.root, fn_callee_map, stats
            )
            if worst_stack_size >= thread_stack_size:
                threadstats.has_overflows = report.has_overflows = True
            threadstats.stack_use_percent = worst_stack_size / thread_stack_size * 100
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
            used_str = str(thread.root.worst_stack_use)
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
                f"| {thread_fn_name} | {thread.root.worst_stack_use} | {thread.stack_use_percent:3.1f}% | "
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

    if report.has_overflows:
        sys.exit(1)
