import io
import unittest
from contextlib import redirect_stdout

from szuncover.calltree import (
    add_fn_calls_to_entries,
    get_all_edges_from_vcg_graphs,
    map_vcg_nodes_to_call_entries,
)
from szuncover.config import SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.report import (
    abbreviate_middle,
    format_framed_table,
    format_progressbar,
    get_report,
    print_markdown_stack_size_report,
    print_stack_size_report,
)

SAMPLE_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_a" label: "thread_a\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "helper" label: "helper\\n/app/main.c:20:1\\n80 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "thread_a" targetname: "helper" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_a" targetname: "__indirect_call" label: "/app/main.c:13:5" }
}
"""


def _build_report(vcg_str: str, config: SZuncoverConfig):
    graph = VCG_Parser.parse_vcg_graph(vcg_str)
    edges = get_all_edges_from_vcg_graphs([graph])
    entries = map_vcg_nodes_to_call_entries([graph])
    fn_callee_map = add_fn_calls_to_entries(entries, edges)
    return get_report(fn_callee_map, config), edges


class TestReport(unittest.TestCase):
    def test_abbreviate_middle(self):
        self.assertEqual(abbreviate_middle("short", 10), "short")
        self.assertEqual(abbreviate_middle("exact_len!", 10), "exact_len!")
        self.assertEqual(
            abbreviate_middle("very_long_thread_entry_function_name", 28),
            "very_long_thr...unction_name",
        )
        self.assertEqual(len(abbreviate_middle("very_long_thread_entry_function_name", 28)), 28)
        self.assertEqual(abbreviate_middle("abcdef", 4), "a...")
        self.assertEqual(abbreviate_middle("abcdef", 3), "...")
        self.assertEqual(abbreviate_middle("abcdef", 0), "")

    def test_format_progressbar_clamping(self):
        self.assertEqual(format_progressbar(-10.0), 20 * "-")
        self.assertEqual(format_progressbar(50.0), 10 * "█" + 10 * "-")
        self.assertEqual(format_progressbar(150.0), 20 * "█")

    def test_format_framed_table(self):
        cols = [("Name", 8, "<"), ("Val", 5, ">")]
        rows = [["abcdefghij", "42"]]
        lines = format_framed_table(cols, rows)
        self.assertEqual(len({len(line) for line in lines}), 1)
        self.assertIn("abc...ij", lines[3])

    def test_print_stack_size_report_framed_table(self):
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_a", stack_size=256),
                ThreadConfig(thread_entry_name="very_long_thread_entry_function_name", stack_size=128),
            ],
            dynamic_calls=None,
        )
        report, edges = _build_report(SAMPLE_GRAPH, config)

        with self.assertLogs(level="INFO") as logs:
            print_stack_size_report(report, edges)

        info_lines = [line.removeprefix("INFO:root:") for line in logs.output if line.startswith("INFO:root:")]
        table_lines = [line for line in info_lines if line.startswith(("┌", "├", "│", "└"))]
        self.assertEqual(len({len(line) for line in table_lines}), 1)
        self.assertIn("Thread", table_lines[1])
        self.assertIn("Max Use", table_lines[1])
        self.assertIn("Size", table_lines[1])
        self.assertIn("Use %", table_lines[1])
        self.assertIn("Usage", table_lines[1])
        self.assertTrue(table_lines[2].startswith("├"))

        output = "\n".join(info_lines)
        self.assertIn("│ thread_a                     │     112 │     256 │   43.8% │", output)
        self.assertIn("│ very_long_thr...unction_name │ missing │     128 │     N/A │", output)

    def test_print_markdown_and_overflow_exit(self):
        config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_a", stack_size=100)],
            dynamic_calls=None,
        )
        report, edges = _build_report(SAMPLE_GRAPH, config)
        self.assertTrue(report.has_overflows)

        with self.assertLogs(level="INFO"), self.assertRaises(SystemExit) as cm:
            print_stack_size_report(report, edges)
        self.assertEqual(cm.exception.code, 1)

        with redirect_stdout(io.StringIO()), self.assertLogs(level="INFO") as md_logs, self.assertRaises(SystemExit):
            print_markdown_stack_size_report(report)
        md_out = "\n".join(md_logs.output)
        self.assertIn("## Stack check", md_out)
        self.assertIn("* helper StackSize: 80 bytes (Sum: 112)", md_out)

    def test_unbounded_dynamic_stack_frames_tracked_and_reported(self):
        vla_graph = """graph: { title: "/app/vla.c"
node: { title: "thread_vla" label: "thread_vla\\n/app/vla.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "alloca_fn" label: "alloca_fn\\n/app/vla.c:20:1\\n48 bytes (dynamic)\\n1 dynamic objects" shape: box }
node: { title: "bounded_fn" label: "bounded_fn\\n/app/vla.c:30:1\\n64 bytes (dynamic,bounded)\\n1 dynamic objects" shape: box }
edge: { sourcename: "thread_vla" targetname: "alloca_fn" label: "/app/vla.c:12:5" }
edge: { sourcename: "thread_vla" targetname: "bounded_fn" label: "/app/vla.c:13:5" }
}
"""
        config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_vla", stack_size=256)],
            dynamic_calls=None,
        )
        report, edges = _build_report(vla_graph, config)
        # Only exact "dynamic" is flagged as unbounded; "dynamic,bounded" is NOT
        self.assertEqual(report.threads[0].errors.unbounded_dynamic_stack, {"alloca_fn"})

        with self.assertLogs(level="INFO") as cli_logs:
            print_stack_size_report(report, edges)
        cli_out = "\n".join(cli_logs.output)
        self.assertIn("1 functions with unbounded dynamic stack", cli_out)
        self.assertIn("alloca_fn", cli_out)

        stdout_buf = io.StringIO()
        with redirect_stdout(stdout_buf), self.assertLogs(level="INFO") as md_logs:
            print_markdown_stack_size_report(report)
        md_out = stdout_buf.getvalue() + "\n" + "\n".join(md_logs.output)
        self.assertIn("Unbounded dynamic stack frames", md_out)
        self.assertIn("alloca_fn", md_out)
