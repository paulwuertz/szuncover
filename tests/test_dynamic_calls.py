import io
import unittest
from contextlib import redirect_stdout

from szuncover.calltree import (
    add_fn_calls_to_entries,
    get_all_edges_from_vcg_graphs,
    get_total_missings,
    map_vcg_nodes_to_call_entries,
)
from szuncover.config import DynamicCallResolutions, SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.report import get_report, print_markdown_stack_size_report, print_stack_size_report

DYN_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_workq" label: "thread_workq\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "dispatch" label: "dispatch\\n/app/main.c:20:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "handler_small" label: "handler_small\\n/app/main.c:30:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "handler_large" label: "handler_large\\n/app/main.c:40:1\\n96 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "thread_null_cb" label: "thread_null_cb\\n/app/main.c:50:1\\n40 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "thread_workq" targetname: "dispatch" label: "/app/main.c:12:5" }
edge: { sourcename: "dispatch" targetname: "__indirect_call" label: "/app/main.c:22:5" }
edge: { sourcename: "thread_null_cb" targetname: "__indirect_call" label: "/app/main.c:52:5" }
}
"""


class TestDynamicCalls(unittest.TestCase):
    def _parse(self, dynamic_calls: list[DynamicCallResolutions] | None):
        graph = VCG_Parser.parse_vcg_graph(DYN_GRAPH)
        edges = get_all_edges_from_vcg_graphs([graph])
        entries = map_vcg_nodes_to_call_entries([graph])
        fn_callee_map = add_fn_calls_to_entries(entries, edges, dynamic_calls)
        return fn_callee_map, edges

    def test_dynamic_calls_resolve_worst_callee_and_null_callback(self):
        dynamic_calls = [
            DynamicCallResolutions(caller="dispatch", callees=["handler_small", "handler_large"]),
            DynamicCallResolutions(caller="thread_null_cb", callees=[None]),
        ]
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_workq", stack_size=256),
                ThreadConfig(thread_entry_name="thread_null_cb", stack_size=128),
            ],
            dynamic_calls=dynamic_calls,
        )
        fn_callee_map, _ = self._parse(dynamic_calls)
        report = get_report(fn_callee_map, config)

        # thread_workq: 32 + 16 + max(24, 96) = 144, 0 unresolved calls
        t_workq = report.threads[0]
        self.assertEqual(t_workq.worst_stack_use, 144)
        self.assertEqual(
            [e.title for e in t_workq.max_stack_call_path],
            ["thread_workq", "dispatch", "handler_large"],
        )
        self.assertEqual(t_workq.errors.unresolved_calls, {})

        # thread_null_cb: 40 + 0 = 40, 0 unresolved calls
        t_null = report.threads[1]
        self.assertEqual(t_null.worst_stack_use, 40)
        self.assertEqual(t_null.errors.unresolved_calls, {})

    def test_missing_dynamic_caller_warning_in_stats_and_reports(self):
        dynamic_calls = [
            DynamicCallResolutions(caller="dispatch", callees=["handler_small"]),
            DynamicCallResolutions(caller="nonexistent_caller", callees=["handler_large"]),
        ]
        config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_workq", stack_size=256)],
            dynamic_calls=dynamic_calls,
        )
        fn_callee_map, edges = self._parse(dynamic_calls)

        stats = get_total_missings(fn_callee_map, dynamic_calls)
        self.assertEqual(stats.missing_dynamic_callers, {"nonexistent_caller"})

        report = get_report(fn_callee_map, config)

        with self.assertLogs(level="INFO") as cli_logs:
            print_stack_size_report(report, edges)
        cli_output = "\n".join(cli_logs.output)
        self.assertIn("1 configured dynamic call callers not found in any .ci file:", cli_output)
        self.assertIn("nonexistent_caller", cli_output)

        stdout_buf = io.StringIO()
        with redirect_stdout(stdout_buf), self.assertLogs(level="INFO") as md_logs:
            print_markdown_stack_size_report(report)
        md_output = stdout_buf.getvalue() + "\n" + "\n".join(md_logs.output)
        self.assertIn("1 configured dynamic call callers not found in any .ci file", md_output)
        self.assertIn("Configured dynamic callers not found", md_output)
        self.assertIn("nonexistent_caller", md_output)

    def test_cyclic_dynamic_call_terminates(self):
        dynamic_calls = [
            DynamicCallResolutions(caller="dispatch", callees=["thread_workq"]),
        ]
        config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_workq", stack_size=256)],
            dynamic_calls=dynamic_calls,
        )
        fn_callee_map, _ = self._parse(dynamic_calls)
        report = get_report(fn_callee_map, config)
        self.assertEqual(report.threads[0].worst_stack_use, 48)

    def test_multiple_indirect_call_sites_preserve_unresolved_sites(self):
        multi_site_graph = """graph: { title: "/app/main.c"
node: { title: "dispatch" label: "dispatch\\n/app/main.c:20:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "cb_a" label: "cb_a\\n/app/main.c:30:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "cb_b" label: "cb_b\\n/app/main.c:40:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "dispatch" targetname: "__indirect_call" label: "/app/main.c:22:5" }
edge: { sourcename: "dispatch" targetname: "__indirect_call" label: "/app/main.c:28:5" }
}
"""
        graph = VCG_Parser.parse_vcg_graph(multi_site_graph)
        # 1. Resolving only one call_site leaves the second indirect site unresolved
        dyn_partial = [DynamicCallResolutions(caller="dispatch", callees=["cb_a"], call_site="main.c:22:5")]
        cfg_partial = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="dispatch", stack_size=256)],
            dynamic_calls=dyn_partial,
        )
        fn_map_partial = add_fn_calls_to_entries(
            map_vcg_nodes_to_call_entries([graph]),
            get_all_edges_from_vcg_graphs([graph]),
            dyn_partial,
        )
        rep_partial = get_report(fn_map_partial, cfg_partial)
        self.assertEqual(rep_partial.threads[0].worst_stack_use, 16 + 24)
        self.assertEqual(rep_partial.threads[0].errors.unresolved_calls, {"dispatch": 1})
        remaining_indirect = [e for e in fn_map_partial["dispatch"].edges if e.targetname == "__indirect_call"]
        self.assertEqual([e.label for e in remaining_indirect], ["/app/main.c:28:5"])

        # 2. Resolving both sites clears unresolved_calls completely
        dyn_both = [
            DynamicCallResolutions(caller="dispatch", callees=["cb_a"], call_site="main.c:22"),
            DynamicCallResolutions(caller="dispatch", callees=["cb_b"], call_site="main.c:28"),
        ]
        fn_map_both = add_fn_calls_to_entries(
            map_vcg_nodes_to_call_entries([graph]),
            get_all_edges_from_vcg_graphs([graph]),
            dyn_both,
        )
        rep_both = get_report(
            fn_map_both,
            SZuncoverConfig(
                threads=[ThreadConfig(thread_entry_name="dispatch", stack_size=256)],
                dynamic_calls=dyn_both,
            ),
        )
        self.assertEqual(rep_both.threads[0].worst_stack_use, 16 + 48)
        self.assertEqual(rep_both.threads[0].errors.unresolved_calls, {})

    def test_dynamic_callee_dedup_uses_canonical_targets_and_indirect_edge_label(self):
        graph_str = """graph: { title: "/app/main.c"
node: { title: "dispatch" label: "dispatch\\n/app/main.c:20:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "no_indirect_fn" label: "no_indirect_fn\\n/app/main.c:50:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/main.c:static_cb" label: "static_cb\\n/app/main.c:30:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "other_cb" label: "other_cb\\n/app/main.c:40:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "dispatch" targetname: "/app/main.c:static_cb" label: "/app/main.c:21:5" }
edge: { sourcename: "dispatch" targetname: "__indirect_call" label: "/app/main.c:25:9" }
edge: { sourcename: "no_indirect_fn" targetname: "/app/main.c:static_cb" label: "/app/main.c:51:5" }
}
"""
        graph = VCG_Parser.parse_vcg_graph(graph_str)
        dyn = [
            DynamicCallResolutions(caller="dispatch", callees=["static_cb", "other_cb"]),
            DynamicCallResolutions(caller="no_indirect_fn", callees=["other_cb"]),
        ]
        fn_map = add_fn_calls_to_entries(
            map_vcg_nodes_to_call_entries([graph]),
            get_all_edges_from_vcg_graphs([graph]),
            dyn,
        )
        # static_cb is NOT duplicated even though configured unqualified vs /app/main.c:static_cb
        dispatch_targets = [e.resolved_target for e in fn_map["dispatch"].edges]
        self.assertEqual(dispatch_targets, ["/app/main.c:static_cb", "other_cb"])
        # other_cb gets the actual __indirect_call label (/app/main.c:25:9), not the direct call label (21:5)
        other_edge = next(e for e in fn_map["dispatch"].edges if e.resolved_target == "other_cb")
        self.assertEqual(other_edge.label, "/app/main.c:25:9")
        # no_indirect_fn has no __indirect_call edge, so injected dynamic edge does not borrow line 51's direct label
        no_ind_edge = next(e for e in fn_map["no_indirect_fn"].edges if e.resolved_target == "other_cb")
        self.assertIsNone(no_ind_edge.label)
