import unittest

from szuncover.gcc_vcg_parser import VCG_Edge, VCG_Graph, VCG_Label, VCG_Node, VCG_Parser


class Test_VCG_Parser(unittest.TestCase):
    def test_parse_empty_vcg_label(self):
        test_label = ""
        ref = VCG_Label()

        test = VCG_Parser.parse_vcg_label_attributes(test_label)
        self.assertEqual(ref, test, "test empty vcg label")

    def test_parse_vcg_label_indirect_call(self):
        test_label = "Indirect Call Placeholder"
        ref = VCG_Label(
            function_name="Indirect Call Placeholder",
        )

        test = VCG_Parser.parse_vcg_label_attributes(test_label)
        self.assertEqual(ref, test, "test vcg label - indirect call node parse matches")

    def test_parse_vcg_label_stack_and_da(self):
        # TODO add tests with dynamic allocation parsing, what can we us it for :?...
        test_label = "led_off_dt\\n/zephyr/drivers/led.h:432:19\\n15 bytes (static)\\n0 dynamic objects"
        ref = VCG_Label(
            file_name="/zephyr/drivers/led.h",
            function_name="led_off_dt",
            line=432,
            column=19,
            stack_size=15,
            stack_qualifier="static",
        )

        test = VCG_Parser.parse_vcg_label_attributes(test_label)
        self.assertEqual(ref, test, "test vcg label with stack use marker parse matches")

    def test_parse_node_indirect_call(self):
        test_node = 'title: "__indirect_call" label: "Indirect Call Placeholder" shape : ellipse'
        ref = VCG_Node(
            title="__indirect_call",
            label=VCG_Label(
                function_name="Indirect Call Placeholder",
            ),
        )
        test = VCG_Parser.parse_node(test_node)
        self.assertEqual(ref, test, "test vcg indirect call node parse matches")

    def test_parse_node_with_stackuse_marker(self):
        test_node = 'title: "/zephyr/drivers/led.c:led_off_dt" label: "led_off_dt\\n/zephyr/include/drivers/led.h:432:19\\n15 bytes (static)\\n0 dynamic objects"'
        ref = VCG_Node(
            title="/zephyr/drivers/led.c:led_off_dt",
            label=VCG_Label(
                file_name="/zephyr/include/drivers/led.h",
                function_name="led_off_dt",
                line=432,
                column=19,
                stack_size=15,
                stack_qualifier="static",
            ),
        )
        test = VCG_Parser.parse_node(test_node)
        self.assertEqual(ref, test, "test vcg node with stack use marker parse matches")

    def test_parse_edge(self):
        test_edge = 'sourcename: "/app/src/led.c:led_state_normal_run" targetname: "smf_set_state" label: "/app/src/led.c:219:3"'
        ref = VCG_Edge(
            sourcename="/app/src/led.c:led_state_normal_run",
            targetname="smf_set_state",
            label="/app/src/led.c:219:3",
        )
        test = VCG_Parser.parse_edge(test_edge)
        self.assertEqual(ref, test, "test vcg edge parse matches")

    def test_parse_graph_minimal(self):
        test_graph = """graph: { title: "callgraph"
node: { title: "n0" label: "led_off_dt\\n/zephyr/drivers/led.h:432:19\\n15 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "n1" label: "helper" }
edge: { sourcename: "n0" targetname: "n1" label: "/app/src/led.c:219:3" }
}
        """
        ref = VCG_Graph(
            title="callgraph",
            nodes=[
                VCG_Node(
                    title="n0",
                    label=VCG_Label(
                        file_name="/zephyr/drivers/led.h",
                        function_name="led_off_dt",
                        line=432,
                        column=19,
                        stack_size=15,
                        stack_qualifier="static",
                    ),
                ),
                VCG_Node(
                    title="n1",
                    label=VCG_Label(
                        function_name="helper",
                    ),
                ),
            ],
            edges=[
                VCG_Edge(
                    sourcename="n0",
                    targetname="n1",
                    label="/app/src/led.c:219:3",
                )
            ],
        )
        test = VCG_Parser.parse_vcg_graph(test_graph)
        self.assertEqual(test, ref, "test minimal vcg graph parse matches")

    def test_parse_zero_byte_stack_and_zero_location(self):
        zero_stack_label = "leaf_fn\\n/app/src/leaf.c:12:1\\n0 bytes (static)\\n0 dynamic objects"
        self.assertEqual(
            VCG_Parser.parse_vcg_label_attributes(zero_stack_label),
            VCG_Label(
                file_name="/app/src/leaf.c",
                function_name="leaf_fn",
                line=12,
                column=1,
                stack_size=0,
                stack_qualifier="static",
            ),
        )

        artificial_decl_label = "__static_init\\n/app/src/init.cpp:0:0"
        self.assertEqual(
            VCG_Parser.parse_vcg_label_attributes(artificial_decl_label),
            VCG_Label(
                file_name="/app/src/init.cpp",
                function_name="__static_init",
                line=0,
                column=0,
            ),
        )

        artificial_su_label = "__static_init\\n/app/src/init.cpp:0:0\\n0 bytes (static)"
        self.assertEqual(
            VCG_Parser.parse_vcg_label_attributes(artificial_su_label),
            VCG_Label(
                file_name="/app/src/init.cpp",
                function_name="__static_init",
                line=0,
                column=0,
                stack_size=0,
                stack_qualifier="static",
            ),
        )

    def test_parse_cpp_mangled_and_windows_drive_paths(self):
        graph_str = """graph: { title: "C:\\\\proj\\\\src\\\\sensor.cpp"
node: { title: "_ZN6Sensor4readEi" label: "Sensor::read\\nC:\\\\proj\\\\src\\\\sensor.cpp:42:5\\n24 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "C:\\\\proj\\\\src\\\\sensor.cpp:helper" label: "helper\\nC:\\\\proj\\\\src\\\\sensor.cpp:10:1\\n0 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "_ZN6Sensor4readEi" targetname: "C:\\\\proj\\\\src\\\\sensor.cpp:helper" label: "C:\\\\proj\\\\src\\\\sensor.cpp:45:9" }
}
"""
        graph = VCG_Parser.parse_vcg_graph(graph_str)
        self.assertEqual(graph.title, "C:\\\\proj\\\\src\\\\sensor.cpp")
        self.assertEqual(len(graph.nodes), 2)
        self.assertEqual(graph.nodes[0].title, "_ZN6Sensor4readEi")
        self.assertEqual(
            graph.nodes[0].label,
            VCG_Label(
                file_name="C:\\\\proj\\\\src\\\\sensor.cpp",
                function_name="Sensor::read",
                line=42,
                column=5,
                stack_size=24,
                stack_qualifier="static",
            ),
        )
        self.assertEqual(graph.nodes[1].title, "C:\\\\proj\\\\src\\\\sensor.cpp:helper")
        self.assertEqual(graph.nodes[1].label.stack_size, 0)
        self.assertEqual(graph.nodes[1].label.file_name, "C:\\\\proj\\\\src\\\\sensor.cpp")
        self.assertEqual(len(graph.edges), 1)
        self.assertEqual(graph.edges[0].sourcename, "_ZN6Sensor4readEi")
        self.assertEqual(graph.edges[0].targetname, "C:\\\\proj\\\\src\\\\sensor.cpp:helper")
