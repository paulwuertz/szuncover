import unittest

from szuncover.calltree import (
    add_fn_calls_to_entries,
    build_call_graph,
    get_all_edges_from_vcg_graphs,
    get_total_missings,
    map_vcg_nodes_to_call_entries,
    normalize_fn_name,
    split_file_and_symbol,
)
from szuncover.config import DynamicCallResolutions, SZuncoverConfig, ThreadConfig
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

    def test_cycle_safe_memoization_does_not_poison_other_entries(self):
        # Cycle: fn_a <-> fn_b, where fn_a -> heavy (500) and fn_b -> small (100).
        # Entry root calls fn_a first (blocking fn_a while visiting fn_b) and then entry_x -> fn_b.
        # entry_x -> fn_b MUST still be able to traverse fn_b -> fn_a -> heavy!
        cycle_graph = """graph: { title: "cycle.c"
node: { title: "root" label: "root\\n/app/cycle.c:1:1\\n10 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "entry_x" label: "entry_x\\n/app/cycle.c:2:1\\n20 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "fn_a" label: "fn_a\\n/app/cycle.c:10:1\\n30 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "fn_b" label: "fn_b\\n/app/cycle.c:20:1\\n40 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "heavy" label: "heavy\\n/app/cycle.c:30:1\\n500 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "small" label: "small\\n/app/cycle.c:40:1\\n100 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "root" targetname: "fn_a" label: "/app/cycle.c:3:5" }
edge: { sourcename: "root" targetname: "entry_x" label: "/app/cycle.c:4:5" }
edge: { sourcename: "entry_x" targetname: "fn_b" label: "/app/cycle.c:5:5" }
edge: { sourcename: "fn_a" targetname: "fn_b" label: "/app/cycle.c:12:5" }
edge: { sourcename: "fn_a" targetname: "heavy" label: "/app/cycle.c:13:5" }
edge: { sourcename: "fn_b" targetname: "fn_a" label: "/app/cycle.c:22:5" }
edge: { sourcename: "fn_b" targetname: "small" label: "/app/cycle.c:23:5" }
}
"""
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="root", stack_size=1024),
                ThreadConfig(thread_entry_name="entry_x", stack_size=1024),
            ],
            dynamic_calls=None,
        )
        fn_map = _build_map(cycle_graph)
        report = get_report(fn_map, config)

        t_root, t_x = report.threads
        # root -> entry_x (20) -> fn_b (40) -> fn_a (30) -> heavy (500) + root (10) = 600
        self.assertEqual(t_root.worst_stack_use, 10 + 20 + 40 + 30 + 500)
        self.assertEqual(
            [e.title for e in t_root.max_stack_call_path],
            ["root", "entry_x", "fn_b", "fn_a", "heavy"],
        )
        # entry_x -> fn_b (40) -> fn_a (30) -> heavy (500) + entry_x (20) = 590
        self.assertEqual(t_x.worst_stack_use, 20 + 40 + 30 + 500)
        self.assertEqual(
            [e.title for e in t_x.max_stack_call_path],
            ["entry_x", "fn_b", "fn_a", "heavy"],
        )

    def test_per_thread_reachable_missing_stats_across_shared_subtrees_and_diamonds(self):
        shared_missing_graph = """graph: { title: "shared.c"
node: { title: "t1" label: "t1\\n/app/shared.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "t2" label: "t2\\n/app/shared.c:2:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "left" label: "left\\n/app/shared.c:10:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "right" label: "right\\n/app/shared.c:20:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "shared" label: "shared\\n/app/shared.c:30:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "ext_no_su" label: "ext_no_su" }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "t1" targetname: "left" label: "/app/shared.c:3:5" }
edge: { sourcename: "t1" targetname: "right" label: "/app/shared.c:4:5" }
edge: { sourcename: "left" targetname: "shared" label: "/app/shared.c:12:5" }
edge: { sourcename: "right" targetname: "shared" label: "/app/shared.c:22:5" }
edge: { sourcename: "t2" targetname: "shared" label: "/app/shared.c:5:5" }
edge: { sourcename: "shared" targetname: "__indirect_call" label: "/app/shared.c:31:5" }
edge: { sourcename: "shared" targetname: "ext_no_su" label: "/app/shared.c:32:5" }
edge: { sourcename: "shared" targetname: "unmatched_sym" label: "/app/shared.c:33:5" }
}
"""
        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="t1", stack_size=256),
                ThreadConfig(thread_entry_name="t2", stack_size=256),
            ],
            dynamic_calls=None,
        )
        fn_map = _build_map(shared_missing_graph)
        report = get_report(fn_map, config)

        for thread in report.threads:
            # Diamond in t1 must NOT double-count shared's indirect/missing calls,
            # and t2 must still report full diagnostics for shared!
            self.assertEqual(thread.errors.unresolved_calls, {"shared": 1})
            self.assertEqual(thread.errors.missing_stack_sizes, {"ext_no_su"})
            self.assertEqual(thread.errors.missing_calls, [("shared", "unmatched_sym")])

    def test_build_call_graph_preserves_tu_provenance(self):
        tu_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_a.c"
node: { title: "entry_a" label: "entry_a\\n/app/tu_a.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "callee_b" label: "callee_b" }
edge: { sourcename: "entry_a" targetname: "callee_b" label: "/app/tu_a.c:2:5" }
}
"""
        )
        tu_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_b.c"
node: { title: "callee_b" label: "callee_b\\n/app/tu_b.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        fn_map = build_call_graph([tu_a, tu_b])
        self.assertEqual(fn_map["entry_a"].tu_title, "/app/tu_a.c")
        self.assertEqual(fn_map["callee_b"].tu_title, "/app/tu_b.c")
        self.assertEqual(len(fn_map["entry_a"].edges), 1)
        self.assertEqual(fn_map["entry_a"].edges[0].tu_title, "/app/tu_a.c")

    def test_canonical_keys_separate_static_duplicates_globals_clones_and_cpp_overloads(self):
        tu_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_a.c"
node: { title: "thread_a" label: "thread_a\\n/app/driver_a.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/driver_a.c:init" label: "init\\n/app/driver_a.c:10:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/driver_a.c:reset" label: "reset\\n/app/driver_a.c:20:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "foo" label: "foo\\n/app/driver_a.c:30:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "foo.part.0" label: "foo.part.0\\n/app/driver_a.c:30:1\\n128 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "thread_a" targetname: "/app/driver_a.c:init" label: "/app/driver_a.c:2:5" }
edge: { sourcename: "/app/driver_a.c:init" targetname: "/app/driver_a.c:reset" label: "/app/driver_a.c:11:5" }
edge: { sourcename: "foo" targetname: "foo.part.0" label: "/app/driver_a.c:35:5" }
}
"""
        )
        tu_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_b.c"
node: { title: "thread_b" label: "thread_b\\n/app/driver_b.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/driver_b.c:init" label: "init\\n/app/driver_b.c:10:1\\n256 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "reset" label: "reset\\n/app/driver_b.c:20:1\\n512 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "_ZN3Foo3barEi" label: "Foo::bar\\n/app/driver_b.cpp:30:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "_ZN3Foo3barEPKc" label: "Foo::bar\\n/app/driver_b.cpp:40:1\\n96 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "thread_b" targetname: "/app/driver_b.c:init" label: "/app/driver_b.c:2:5" }
edge: { sourcename: "/app/driver_b.c:init" targetname: "reset" label: "/app/driver_b.c:11:5" }
edge: { sourcename: "_ZN3Foo3barEi" targetname: "_ZN3Foo3barEPKc" label: "/app/driver_b.cpp:32:5" }
}
"""
        )
        fn_map = build_call_graph([tu_a, tu_b])
        self.assertIn("/app/driver_a.c:init", fn_map)
        self.assertIn("/app/driver_b.c:init", fn_map)
        self.assertIn("/app/driver_a.c:reset", fn_map)
        self.assertIn("reset", fn_map)
        self.assertIn("foo", fn_map)
        self.assertIn("foo.part.0", fn_map)
        self.assertIn("_ZN3Foo3barEi", fn_map)
        self.assertIn("_ZN3Foo3barEPKc", fn_map)
        self.assertTrue(fn_map["/app/driver_a.c:init"].is_local)
        self.assertFalse(fn_map["reset"].is_local)

        config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_a", stack_size=512),
                ThreadConfig(thread_entry_name="thread_b", stack_size=1024),
                ThreadConfig(thread_entry_name="foo", stack_size=512),
                ThreadConfig(thread_entry_name="_ZN3Foo3barEi", stack_size=512),
            ],
            dynamic_calls=None,
        )
        report = get_report(fn_map, config)

        # thread_a must NOT pick up driver_b.c:init (256) or global reset (512)!
        self.assertEqual(report.threads[0].worst_stack_use, 16 + 24 + 8)
        # thread_b uses driver_b.c:init (256) + global reset (512)
        self.assertEqual(report.threads[1].worst_stack_use, 16 + 256 + 512)
        # foo -> foo.part.0 counts BOTH stack frames (64 + 128 = 192)
        self.assertEqual(report.threads[2].worst_stack_use, 64 + 128)
        self.assertEqual([e.title for e in report.threads[2].max_stack_call_path], ["foo", "foo.part.0"])
        # C++ overloads stay distinct and accumulate (32 + 96 = 128)
        self.assertEqual(report.threads[3].worst_stack_use, 32 + 96)

    def test_per_tu_edge_resolution_prefers_local_then_falls_back_to_global(self):
        tu_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_a.c"
node: { title: "entry_a" label: "entry_a\\n/app/tu_a.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/tu_a.c:helper" label: "helper\\n/app/tu_a.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "global_fn" label: "global_fn" }
edge: { sourcename: "entry_a" targetname: "helper" label: "/app/tu_a.c:2:5" }
edge: { sourcename: "entry_a" targetname: "global_fn" label: "/app/tu_a.c:3:5" }
}
"""
        )
        tu_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_b.c"
node: { title: "entry_b" label: "entry_b\\n/app/tu_b.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "global_fn" label: "global_fn\\n/app/tu_b.c:20:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "entry_b" targetname: "helper" label: "/app/tu_b.c:2:5" }
}
"""
        )
        fn_map = build_call_graph([tu_a, tu_b])
        # entry_a's edge "helper" resolves to TU-local /app/tu_a.c:helper, while "global_fn" falls back globally
        entry_a_targets = [e.resolved_target for e in fn_map["entry_a"].edges]
        self.assertEqual(entry_a_targets, ["/app/tu_a.c:helper", "global_fn"])
        # entry_b's unqualified edge "helper" must NOT bind to tu_a.c's static helper
        self.assertIsNone(fn_map["entry_b"].edges[0].resolved_target)

    def test_stub_to_definition_upgrade_keeps_node_consistent_and_records_decl_and_def(self):
        tu_decl = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/caller.c"
node: { title: "api_fn" label: "api_fn\\n/inc/api.h:12:1" }
}
"""
        )
        tu_def = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/api.c"
node: { title: "api_fn" label: "api_fn\\n/app/api.c:42:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        # Stub first, then definition
        map_a = map_vcg_nodes_to_call_entries([tu_decl, tu_def])
        entry_a = map_a["api_fn"]
        self.assertIs(entry_a.node, tu_def.nodes[0])
        self.assertEqual(entry_a.node_declaration, "/inc/api.h")
        self.assertEqual(entry_a.node_definition, "/app/api.c")
        self.assertEqual(entry_a.tu_title, "/app/api.c")

        # Definition first, then stub
        map_b = map_vcg_nodes_to_call_entries([tu_def, tu_decl])
        entry_b = map_b["api_fn"]
        self.assertIs(entry_b.node, tu_def.nodes[0])
        self.assertEqual(entry_b.node_declaration, "/inc/api.h")
        self.assertEqual(entry_b.node_definition, "/app/api.c")

    def test_static_inline_header_copies_deduplicate_edges_and_keep_max_stack(self):
        tu_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_a.c"
node: { title: "/inc/led.h:led_off_dt" label: "led_off_dt\\n/inc/led.h:432:19\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "gpio_pin_set" label: "gpio_pin_set\\n/drv/gpio.c:10:1\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "/inc/led.h:led_off_dt" targetname: "gpio_pin_set" label: "/inc/led.h:435:5" }
edge: { sourcename: "/inc/led.h:led_off_dt" targetname: "gpio_pin_set" label: "/inc/led.h:440:5" }
edge: { sourcename: "/inc/led.h:led_off_dt" targetname: "__indirect_call" label: "/inc/led.h:436:5" }
}
"""
        )
        tu_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/tu_b.c"
node: { title: "/inc/led.h:led_off_dt" label: "led_off_dt\\n/inc/led.h:432:19\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "gpio_pin_set" label: "gpio_pin_set" }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "/inc/led.h:led_off_dt" targetname: "gpio_pin_set" label: "/inc/led.h:435:5" }
edge: { sourcename: "/inc/led.h:led_off_dt" targetname: "__indirect_call" label: "/inc/led.h:436:5" }
}
"""
        )
        fn_map = build_call_graph([tu_a, tu_b])
        led_entry = fn_map["/inc/led.h:led_off_dt"]
        # Keeps worst-case stack frame across TUs (32 > 16)
        self.assertEqual(led_entry.node.label.stack_size, 32)
        # Deduplicates identical header call sites across TUs while preserving distinct line 435 vs 440
        self.assertEqual(len(led_entry.edges), 3)
        self.assertEqual(
            [(e.targetname, e.label) for e in led_entry.edges],
            [
                ("gpio_pin_set", "/inc/led.h:435:5"),
                ("gpio_pin_set", "/inc/led.h:440:5"),
                ("__indirect_call", "/inc/led.h:436:5"),
            ],
        )

    def test_split_file_and_symbol_and_normalize_handle_cpp_and_windows_paths(self):
        self.assertEqual(split_file_and_symbol("/app/src/led.c:led_off"), ("/app/src/led.c", "led_off"))
        self.assertEqual(split_file_and_symbol("C:\\proj\\src\\led.c:led_off"), ("C:\\proj\\src\\led.c", "led_off"))
        self.assertEqual(split_file_and_symbol("C:/proj/src/led.c:led_off"), ("C:/proj/src/led.c", "led_off"))
        self.assertEqual(split_file_and_symbol("Foo::bar"), (None, "Foo::bar"))
        self.assertEqual(split_file_and_symbol("/app/a.cpp:ns::Foo::bar"), ("/app/a.cpp", "ns::Foo::bar"))
        self.assertEqual(
            split_file_and_symbol("C:\\app\\a.cpp:ns::Foo::bar"),
            ("C:\\app\\a.cpp", "ns::Foo::bar"),
        )
        self.assertEqual(normalize_fn_name("Foo::bar", {}), "Foo::bar")
        self.assertEqual(normalize_fn_name("C:\\proj\\v1.2\\led.c:led_off.constprop.0", {}), "led_off")

        win_cpp_graph = VCG_Parser.parse_vcg_graph(
            """graph: { title: "C:\\\\app\\\\a.cpp"
node: { title: "C:\\\\app\\\\a.cpp:ns::Foo::bar" label: "ns::Foo::bar\\nC:\\\\app\\\\a.cpp:10:1\\n16 bytes (static)" shape: box }
node: { title: "ns::global_fn" label: "ns::global_fn\\nC:\\\\app\\\\a.cpp:20:1\\n32 bytes (static)" shape: box }
edge: { sourcename: "ns::global_fn" targetname: "C:\\\\app\\\\a.cpp:ns::Foo::bar" label: "C:\\\\app\\\\a.cpp:22:5" }
}
"""
        )
        fn_map = build_call_graph([win_cpp_graph])
        self.assertTrue(fn_map["C:\\\\app\\\\a.cpp:ns::Foo::bar"].is_local)
        self.assertFalse(fn_map["ns::global_fn"].is_local)
        self.assertEqual(fn_map["ns::global_fn"].edges[0].resolved_target, "C:\\\\app\\\\a.cpp:ns::Foo::bar")

    def test_config_name_index_supports_file_qualification_and_warns_on_ambiguity(self):
        tu_a = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_a.c"
node: { title: "/app/driver_a.c:worker_thread" label: "worker_thread\\n/app/driver_a.c:1:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/driver_a.c:cb" label: "cb\\n/app/driver_a.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "/app/driver_a.c:worker_thread" targetname: "__indirect_call" label: "/app/driver_a.c:2:5" }
}
"""
        )
        tu_b = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/driver_b.c"
node: { title: "/app/driver_b.c:worker_thread" label: "worker_thread\\n/app/driver_b.c:1:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "/app/driver_b.c:cb" label: "cb\\n/app/driver_b.c:10:1\\n128 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "/app/driver_b.c:worker_thread" targetname: "__indirect_call" label: "/app/driver_b.c:2:5" }
}
"""
        )
        dyn_calls = [
            DynamicCallResolutions(caller="driver_a.c:worker_thread", callees=["driver_a.c:cb"]),
            DynamicCallResolutions(caller="driver_b.c:worker_thread", callees=["driver_b.c:cb"]),
        ]
        fn_map = build_call_graph([tu_a, tu_b], dynamic_calls=dyn_calls)
        qualified_cfg = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="driver_a.c:worker_thread", stack_size=256),
                ThreadConfig(thread_entry_name="driver_b.c:worker_thread", stack_size=256),
            ],
            dynamic_calls=dyn_calls,
        )
        report = get_report(fn_map, qualified_cfg)
        self.assertEqual(report.threads[0].worst_stack_use, 16 + 32)
        self.assertEqual(report.threads[1].worst_stack_use, 64 + 128)

        # Unqualified ambiguous thread name logs a warning naming both candidates
        ambiguous_cfg = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="worker_thread", stack_size=256)],
            dynamic_calls=None,
        )
        with self.assertLogs(level="WARNING") as logs:
            amb_report = get_report(fn_map, ambiguous_cfg)
        self.assertTrue(any("Ambiguous thread symbol 'worker_thread'" in msg for msg in logs.output))
        # Conservatively picks worst-case match
        self.assertEqual(amb_report.threads[0].worst_stack_use, 64 + 128)

    def test_duplicate_global_definitions_warn_and_are_tracked_in_missing_stats(self):
        tu_weak = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/hal/weak_hook.c"
node: { title: "fault_hook" label: "fault_hook\\n/hal/weak_hook.c:5:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        tu_strong = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/app_hook.c"
node: { title: "fault_hook" label: "fault_hook\\n/app/app_hook.c:12:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )
        with self.assertLogs(level="WARNING") as logs:
            fn_map = build_call_graph([tu_weak, tu_strong])
        self.assertTrue(any("Duplicate global definition for 'fault_hook'" in m for m in logs.output))
        self.assertEqual(
            fn_map["fault_hook"].duplicate_definitions,
            ["/hal/weak_hook.c", "/app/app_hook.c"],
        )
        stats = get_total_missings(fn_map)
        self.assertEqual(
            stats.duplicate_global_definitions,
            {"fault_hook": ["/hal/weak_hook.c", "/app/app_hook.c"]},
        )
