import unittest

from szuncover.calltree import (
    add_fn_calls_to_entries,
    get_all_edges_from_vcg_graphs,
    map_vcg_nodes_to_call_entries,
)
from szuncover.config import SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.report import get_json_stack_size_report, get_report


def _build_map(vcg_str: str):
    graph = VCG_Parser.parse_vcg_graph(vcg_str)
    edges = get_all_edges_from_vcg_graphs([graph])
    entries = map_vcg_nodes_to_call_entries([graph])
    return add_fn_calls_to_entries(entries, edges)


class TestCalltree(unittest.TestCase):
    def test_dag_diamond_and_multi_thread_preserve_full_call_path(self):
        diamond_graph = """graph: { title: "app.c"
node: { title: "thread_1" label: "thread_1\\n/app/app.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "thread_2" label: "thread_2\\n/app/app.c:2:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "branch_small" label: "branch_small\\n/app/app.c:10:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "branch_large" label: "branch_large\\n/app/app.c:20:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "shared" label: "shared\\n/app/app.c:30:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "leaf" label: "leaf\\n/app/app.c:40:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "thread_1" targetname: "branch_small" label: "/app/app.c:3:5" }
edge: { sourcename: "thread_1" targetname: "branch_large" label: "/app/app.c:4:5" }
edge: { sourcename: "branch_small" targetname: "shared" label: "/app/app.c:12:5" }
edge: { sourcename: "branch_large" targetname: "shared" label: "/app/app.c:22:5" }
edge: { sourcename: "shared" targetname: "leaf" label: "/app/app.c:32:5" }
edge: { sourcename: "thread_2" targetname: "shared" label: "/app/app.c:5:5" }
}
"""
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_1", stack_size=512),
                ThreadConfig(thread_entry_name="thread_2", stack_size=512),
            ],
            dynamic_calls=None,
        )
        fn_map = _build_map(diamond_graph)
        report = get_report(fn_map, config)

        t1, t2 = report.threads
        self.assertEqual(t1.worst_stack_use, 16 + 64 + 48 + 32)
        self.assertEqual([e.title for e in t1.max_stack_call_path], ["thread_1", "branch_large", "shared", "leaf"])

        self.assertEqual(t2.worst_stack_use, 24 + 48 + 32)
        self.assertEqual([e.title for e in t2.max_stack_call_path], ["thread_2", "shared", "leaf"])

        json_rep = get_json_stack_size_report(report, tag="test")["test"]["stack_report"]
        self.assertEqual(
            [f["name"] for f in json_rep["thread_1"]["call_stack"]],
            ["thread_1", "branch_large", "shared", "leaf"],
        )
        self.assertEqual(
            sum(f["stack_size"] for f in json_rep["thread_1"]["call_stack"]),
            json_rep["thread_1"]["max_static_stack_size"],
        )
        self.assertEqual(
            [f["name"] for f in json_rep["thread_2"]["call_stack"]],
            ["thread_2", "shared", "leaf"],
        )
