import os
import tempfile
import unittest
from unittest.mock import patch

from szuncover import diff, szuncover
from szuncover.calltree import (
    add_fn_calls_to_entries,
    build_call_graph,
    get_all_edges_from_vcg_graphs,
    map_vcg_nodes_to_call_entries,
)
from szuncover.config import SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.report import get_report


def _build_report(vcg_str: str, config: SZuncoverConfig):
    graph = VCG_Parser.parse_vcg_graph(vcg_str)
    edges = get_all_edges_from_vcg_graphs([graph])
    entries = map_vcg_nodes_to_call_entries([graph])
    fn_callee_map = add_fn_calls_to_entries(entries, edges)
    return get_report(fn_callee_map, config), edges


REF_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_a" label: "thread_a\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "helper" label: "helper\\n/app/main.c:20:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "thread_b" label: "thread_b\\n/app/main.c:30:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "removed_fn" label: "removed_fn\\n/app/main.c:40:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "thread_a" targetname: "helper" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_b" targetname: "removed_fn" label: "/app/main.c:32:5" }
edge: { sourcename: "thread_b" targetname: "__indirect_call" label: "/app/main.c:33:5" }
}
"""

CURR_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_a" label: "thread_a\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "helper" label: "helper\\n/app/main.c:20:1\\n80 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "thread_b" label: "thread_b\\n/app/main.c:30:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "added_fn" label: "added_fn\\n/app/main.c:50:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "lib_no_su" label: "lib_no_su" }
edge: { sourcename: "thread_a" targetname: "helper" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_a" targetname: "added_fn" label: "/app/main.c:13:5" }
edge: { sourcename: "thread_b" targetname: "lib_no_su" label: "/app/main.c:32:5" }
}
"""


class TestDiff(unittest.TestCase):
    def setUp(self):
        self.config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_a", stack_size=256),
                ThreadConfig(thread_entry_name="thread_b", stack_size=128),
                ThreadConfig(thread_entry_name="missing_thread", stack_size=128),
            ],
            dynamic_calls=None,
        )

    def test_get_diff_report_deltas_and_function_changes(self):
        ref_report, _ = _build_report(REF_GRAPH, self.config)
        curr_report, _ = _build_report(CURR_GRAPH, self.config)

        report = diff.get_diff_report(curr_report, ref_report, self.config)

        self.assertFalse(report.has_overflows)
        self.assertEqual(len(report.threads), 3)

        t_a = report.threads[0]
        self.assertEqual(t_a.ref.worst_stack_use, 80)
        self.assertEqual(t_a.current.worst_stack_use, 112)
        self.assertEqual(t_a.stack_use_diff, 32)
        self.assertAlmostEqual(t_a.stack_use_percent_diff, 12.5)
        self.assertEqual([e.title for e in t_a.current.max_stack_call_path], ["thread_a", "helper"])

        t_b = report.threads[1]
        self.assertEqual(t_b.ref.worst_stack_use, 80)
        self.assertEqual(t_b.current.worst_stack_use, 48)
        self.assertEqual(t_b.stack_use_diff, -32)
        self.assertAlmostEqual(t_b.stack_use_percent_diff, -25.0)
        self.assertEqual(t_b.unresolved_calls_diff, -1)
        self.assertEqual(t_b.missing_stack_sizes_diff, 1)

        t_missing = report.threads[2]
        self.assertIsNone(t_missing.current.root)
        self.assertIsNone(t_missing.ref.root)
        self.assertIsNone(t_missing.stack_use_diff)
        self.assertIsNone(t_missing.stack_use_percent_diff)

        self.assertEqual(report.added_functions, ["added_fn", "lib_no_su"])
        self.assertEqual(report.removed_functions, ["removed_fn"])
        changed_by_name = {f.name: f for f in report.changed_functions}
        self.assertEqual(set(changed_by_name.keys()), {"helper", "thread_b"})
        self.assertEqual(changed_by_name["helper"].stack_size_diff, 32)
        self.assertEqual(changed_by_name["thread_b"].stack_size_diff, -16)
        self.assertEqual(report.changed_functions[0].name, "helper")
        self.assertEqual(report.changed_functions[1].name, "thread_b")

    def test_new_and_removed_threads(self):
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="added_fn", stack_size=64),
                ThreadConfig(thread_entry_name="removed_fn", stack_size=64),
            ],
            dynamic_calls=None,
        )
        ref_report, _ = _build_report(REF_GRAPH, config)
        curr_report, _ = _build_report(CURR_GRAPH, config)

        report = diff.get_diff_report(curr_report, ref_report, config)
        self.assertIsNotNone(report.threads[0].current.root)
        self.assertIsNone(report.threads[0].ref.root)
        self.assertIsNone(report.threads[0].stack_use_diff)

        self.assertIsNone(report.threads[1].current.root)
        self.assertIsNotNone(report.threads[1].ref.root)
        self.assertIsNone(report.threads[1].stack_use_diff)

        with self.assertLogs(level="INFO") as logs:
            diff.print_stack_size_report(curr_report, ref_report, config, [], [])
        output = "\n".join(logs.output)
        self.assertIn("new", output)
        self.assertIn("removed", output)

        with self.assertLogs(level="INFO") as md_logs:
            diff.print_markdown_stack_size_report(curr_report, ref_report, config)
        md_output = "\n".join(md_logs.output)
        self.assertIn("| added_fn | N/A | 24 | new |", md_output)
        self.assertIn("| removed_fn | 16 | N/A | removed |", md_output)

    def test_print_stack_size_report_framed_table_and_abbreviation(self):
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_a", stack_size=256),
                ThreadConfig(thread_entry_name="thread_b", stack_size=128),
                ThreadConfig(thread_entry_name="very_long_thread_entry_function_name", stack_size=128),
            ],
            dynamic_calls=None,
        )
        ref_report, ref_edges = _build_report(REF_GRAPH, config)
        curr_report, curr_edges = _build_report(CURR_GRAPH, config)

        with self.assertLogs(level="INFO") as logs:
            diff.print_stack_size_report(curr_report, ref_report, config, curr_edges, ref_edges)

        info_lines = [line.removeprefix("INFO:root:") for line in logs.output if line.startswith("INFO:root:")]
        table_lines = [line for line in info_lines if line.startswith(("┌", "├", "│", "└"))]
        self.assertEqual(len({len(line) for line in table_lines}), 1)
        self.assertIn("Thread", table_lines[1])
        self.assertIn("Ref", table_lines[1])
        self.assertIn("Current", table_lines[1])
        self.assertIn("Diff", table_lines[1])
        self.assertIn("Size", table_lines[1])
        self.assertIn("Use %", table_lines[1])
        self.assertIn("Diff %", table_lines[1])
        self.assertIn("Usage", table_lines[1])
        self.assertTrue(table_lines[2].startswith("├"))

        output = "\n".join(info_lines)
        self.assertIn(
            "│ thread_a                     │      80 │     112 │     +32 │     256 │   43.8% │  +12.5% │", output
        )
        self.assertIn(
            "│ thread_b                     │      80 │      48 │     -32 │     128 │   37.5% │  -25.0% │", output
        )
        self.assertIn("very_long_thr...unction_name", output)
        self.assertIn("helper: 48 -> 80 bytes (+32)", output)
        self.assertIn("Functions added: 2, removed: 1", output)

    def test_print_markdown_stack_size_report_output(self):
        ref_report, _ = _build_report(REF_GRAPH, self.config)
        curr_report, _ = _build_report(CURR_GRAPH, self.config)

        with self.assertLogs(level="INFO") as logs:
            diff.print_markdown_stack_size_report(curr_report, ref_report, self.config)

        output = "\n".join(logs.output)
        self.assertIn("## Stack check diff", output)
        self.assertIn("| thread_a | 80 | 112 | +32 |", output)
        self.assertIn("| thread_b | 80 | 48 | -32 |", output)
        self.assertIn("Worst Calltree diff for thread_a", output)
        self.assertIn("| helper | 48 | 80 | +32 |", output)
        self.assertIn("Added functions", output)
        self.assertIn("Removed functions", output)

    def test_overflow_exits_with_code_1(self):
        tight_config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_a", stack_size=100)],
            dynamic_calls=None,
        )
        ref_report, ref_edges = _build_report(REF_GRAPH, tight_config)
        curr_report, curr_edges = _build_report(CURR_GRAPH, tight_config)

        report = diff.get_diff_report(curr_report, ref_report, tight_config)
        self.assertTrue(report.has_overflows)
        self.assertTrue(report.threads[0].is_new_overflow)
        self.assertFalse(report.threads[0].is_resolved_overflow)

        with self.assertLogs(level="INFO"), self.assertRaises(SystemExit) as cm:
            diff.print_stack_size_report(curr_report, ref_report, tight_config, curr_edges, ref_edges)
        self.assertEqual(cm.exception.code, 1)

        with self.assertLogs(level="INFO"), self.assertRaises(SystemExit) as cm_md:
            diff.print_markdown_stack_size_report(curr_report, ref_report, tight_config)
        self.assertEqual(cm_md.exception.code, 1)

    def test_cli_diff_end_to_end(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            ref_dir = os.path.join(tmpdir, "ref")
            curr_dir = os.path.join(tmpdir, "curr")
            os.makedirs(ref_dir)
            os.makedirs(curr_dir)

            with open(os.path.join(ref_dir, "app.ci"), "w", encoding="utf-8") as f:
                f.write(REF_GRAPH)
            with open(os.path.join(curr_dir, "app.ci"), "w", encoding="utf-8") as f:
                f.write(CURR_GRAPH)

            config_path = os.path.join(tmpdir, "config.json")
            with open(config_path, "w", encoding="utf-8") as f:
                f.write('{"threads": [{"thread_entry_name": "thread_a", "stack_size": 256}]}')

            with (
                patch(
                    "sys.argv", ["szuncover", "--build_dir", curr_dir, "--diff", ref_dir, "--config_file", config_path]
                ),
                self.assertLogs(level="INFO") as logs,
            ):
                szuncover.main()
            self.assertIn(
                "│ thread_a                     │      80 │     112 │     +32 │     256 │", "\n".join(logs.output)
            )

            with (
                patch(
                    "sys.argv",
                    ["szuncover", "--build_dir", curr_dir, "--ref", ref_dir, "--config_file", config_path, "--md"],
                ),
                self.assertLogs(level="INFO") as md_logs,
            ):
                szuncover.main()
            self.assertIn("| thread_a | 80 | 112 | +32 |", "\n".join(md_logs.output))

    def test_diff_duplicate_static_functions_is_deterministic_across_tu_order(self):
        ref_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_a.c"
node: { title: "/app/driver_a.c:init" label: "init\\n/app/driver_a.c:10:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        ref_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_b.c"
node: { title: "/app/driver_b.c:init" label: "init\\n/app/driver_b.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        curr_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_a.c"
node: { title: "/app/driver_a.c:init" label: "init\\n/app/driver_a.c:10:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        curr_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_b.c"
node: { title: "/app/driver_b.c:init" label: "init\\n/app/driver_b.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        cfg = SZuncoverConfig(threads=[], dynamic_calls=None)
        ref_report = get_report(build_call_graph([ref_a, ref_b]), cfg)
        curr_report = get_report(build_call_graph([curr_b, curr_a]), cfg)
        diff_rep = diff.get_diff_report(curr_report, ref_report, cfg)

        self.assertEqual(len(diff_rep.changed_functions), 1)
        changed = diff_rep.changed_functions[0]
        self.assertEqual(changed.name, "/app/driver_a.c:init")
        self.assertEqual(changed.file, "/app/driver_a.c")
        self.assertEqual(changed.stack_size_diff, 32)
