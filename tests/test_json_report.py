import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from szuncover import boardreport, diff, szuncover
from szuncover.calltree import (
    add_fn_calls_to_entries,
    get_all_edges_from_vcg_graphs,
    map_vcg_nodes_to_call_entries,
)
from szuncover.config import DynamicCallResolutions, SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.report import get_json_stack_size_report, get_report, print_json_stack_size_report

try:
    from pydantic import MISSING, BaseModel, Field, TypeAdapter

    HAS_PYDANTIC = True
except ImportError:  # pragma: no cover
    HAS_PYDANTIC = False


if HAS_PYDANTIC:

    class CallFrameModel(BaseModel):
        function: str
        name: str
        stack_size: int | str

    class FunctionCallModel(BaseModel):
        from_addr: int = Field(serialization_alias="from", alias="from", validation_alias="from")
        to: int | MISSING = MISSING
        dynamic: bool

    class FunctionStackReportModel(BaseModel):
        max_static_stack_size: int
        call_stack: list[CallFrameModel]
        max_stack_size: int | MISSING = MISSING

    class FunctionSymbolModel(BaseModel):
        name: str
        file: str | MISSING = MISSING
        line: int | MISSING = MISSING
        address: int
        section_index: int | MISSING = MISSING
        size: int
        callers: list[FunctionCallModel] | MISSING = MISSING
        callees: list[FunctionCallModel] | MISSING = MISSING
        called_from_other_file: bool | MISSING = MISSING
        calls_float_function: bool | MISSING = MISSING
        performs_indirect_call: bool | MISSING = MISSING
        stack_size: int | MISSING = MISSING
        stack_qualifiers: str | MISSING = MISSING
        disasm: list[str] | MISSING = MISSING
        asm: str | MISSING = MISSING

    class TagEntryModel(BaseModel):
        timestamp: str
        stack_report: dict[str, FunctionStackReportModel] | MISSING = MISSING
        functions: list[FunctionSymbolModel] | MISSING = MISSING


JSON_TEST_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_main" label: "thread_main\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "worker" label: "worker\\n/app/worker.c:20:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "cb_target" label: "cb_target\\n/app/cb.c:30:1\\n64 bytes (dynamic,bounded)\\n0 dynamic objects" shape: box }
node: { title: "unres_fn" label: "unres_fn\\n/app/main.c:40:1\\n16 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "ext_lib" label: "ext_lib" }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "thread_main" targetname: "worker" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_main" targetname: "unres_fn" label: "/app/main.c:13:5" }
edge: { sourcename: "worker" targetname: "__indirect_call" label: "/app/worker.c:22:5" }
edge: { sourcename: "unres_fn" targetname: "__indirect_call" label: "/app/main.c:42:5" }
edge: { sourcename: "unres_fn" targetname: "ext_lib" label: "/app/main.c:43:5" }
edge: { sourcename: "unres_fn" targetname: "missing_ext" label: "/app/main.c:44:5" }
}
"""


class TestJsonReport(unittest.TestCase):
    def setUp(self):
        self.config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_main", stack_size=256),
                ThreadConfig(thread_entry_name="missing_thread", stack_size=128),
            ],
            dynamic_calls=[
                DynamicCallResolutions(caller="worker", callees=["cb_target"]),
            ],
        )
        graph = VCG_Parser.parse_vcg_graph(JSON_TEST_GRAPH)
        edges = get_all_edges_from_vcg_graphs([graph])
        entries = map_vcg_nodes_to_call_entries([graph])
        fn_callee_map = add_fn_calls_to_entries(entries, edges, self.config.dynamic_calls)
        self.report = get_report(fn_callee_map, self.config)

    def test_json_report_structure_and_function_symbols(self):
        data = get_json_stack_size_report(self.report, tag="v0.1", timestamp="2026-12-16T11:00:00+00:00")
        self.assertIn("v0.1", data)
        entry = data["v0.1"]
        self.assertEqual(entry["timestamp"], "2026-12-16T11:00:00+00:00")

        # Verify stack_report
        stack_rep = entry["stack_report"]
        self.assertIn("thread_main", stack_rep)
        self.assertNotIn("missing_thread", stack_rep)
        self.assertEqual(stack_rep["thread_main"]["max_static_stack_size"], 32 + 48 + 64)
        self.assertEqual(stack_rep["thread_main"]["max_stack_size"], 256)
        self.assertEqual(
            [f["name"] for f in stack_rep["thread_main"]["call_stack"]],
            ["thread_main", "worker", "cb_target"],
        )

        # Verify FunctionSymbol entries (excluding __indirect_call placeholder)
        fns_by_name = {f["name"]: f for f in entry["functions"]}
        self.assertEqual(
            set(fns_by_name.keys()),
            {"cb_target", "ext_lib", "thread_main", "unres_fn", "worker"},
        )

        # worker: resolved dynamic call to cb_target, called from thread_main (other file)
        worker = fns_by_name["worker"]
        cb_target = fns_by_name["cb_target"]
        thread_main = fns_by_name["thread_main"]
        self.assertEqual(worker["file"], "/app/worker.c")
        self.assertEqual(worker["line"], 20)
        self.assertEqual(worker["stack_size"], 48)
        self.assertEqual(worker["stack_qualifiers"], "static")
        self.assertTrue(worker["called_from_other_file"])
        self.assertTrue(worker["performs_indirect_call"])
        self.assertEqual(
            worker["callees"],
            [{"from": worker["address"], "to": cb_target["address"], "dynamic": True}],
        )
        self.assertEqual(
            cb_target["callers"],
            [{"from": worker["address"], "to": cb_target["address"], "dynamic": True}],
        )
        self.assertEqual(cb_target["stack_qualifiers"], "dynamic,bounded")

        # unres_fn: called from thread_main (same file /app/main.c), has unresolved indirect call & missing external call
        unres = fns_by_name["unres_fn"]
        self.assertFalse(unres["called_from_other_file"])
        self.assertTrue(unres["performs_indirect_call"])
        # Unresolved indirect call omits "to" and sets dynamic=True; missing_ext omits "to" and sets dynamic=False
        self.assertIn({"from": unres["address"], "dynamic": True}, unres["callees"])
        self.assertIn({"from": unres["address"], "dynamic": False}, unres["callees"])

        # ext_lib: no file/line/stack_size -> those keys must be omitted (MISSING), never None
        ext_lib = fns_by_name["ext_lib"]
        self.assertNotIn("file", ext_lib)
        self.assertNotIn("line", ext_lib)
        self.assertNotIn("stack_size", ext_lib)
        self.assertNotIn("stack_qualifiers", ext_lib)
        self.assertEqual(
            thread_main["callees"],
            [
                {"from": thread_main["address"], "to": worker["address"], "dynamic": False},
                {"from": thread_main["address"], "to": unres["address"], "dynamic": False},
            ],
        )

    @unittest.skipUnless(HAS_PYDANTIC, "pydantic not installed")
    def test_validates_against_pydantic_schema_models(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            json_str = print_json_stack_size_report(self.report, output_path=None, tag="test_run")
        self.assertEqual(buf.getvalue().strip(), json_str.strip())

        adapter = TypeAdapter(dict[str, TagEntryModel])
        validated = adapter.validate_json(json_str)
        self.assertIn("test_run", validated)
        self.assertEqual(len(validated["test_run"].functions), 5)

    def test_cli_json_stdout_and_file_export_and_overflow_exit(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            build_dir = os.path.join(tmpdir, "my_board_build")
            os.makedirs(build_dir)
            with open(os.path.join(build_dir, "app.ci"), "w", encoding="utf-8") as ci_file:
                ci_file.write(JSON_TEST_GRAPH)

            config_path = os.path.join(tmpdir, "config.json")
            with open(config_path, "w", encoding="utf-8") as cfg_file:
                cfg_file.write(
                    json.dumps({
                        "threads": [{"thread_entry_name": "thread_main", "stack_size": 256}],
                        "dynamic_calls": [{"caller": "worker", "callees": ["cb_target"]}],
                    })
                )

            # 1. --json to stdout (default tag = build_dir folder name)
            stdout_buf = io.StringIO()
            with (
                patch("sys.argv", ["szuncover", "--build_dir", build_dir, "--config_file", config_path, "--json"]),
                redirect_stdout(stdout_buf),
            ):
                szuncover.main()
            parsed_stdout = json.loads(stdout_buf.getvalue())
            self.assertIn("my_board_build", parsed_stdout)

            # 2. --json <FILE> with --json_tag
            out_json_path = os.path.join(tmpdir, "report.json")
            with patch(
                "sys.argv",
                [
                    "szuncover",
                    "--build_dir",
                    build_dir,
                    "--config_file",
                    config_path,
                    "--json",
                    out_json_path,
                    "--json_tag",
                    "release_v1",
                ],
            ):
                szuncover.main()
            with open(out_json_path, encoding="utf-8") as f:
                parsed_file = json.load(f)
            self.assertIn("release_v1", parsed_file)

            # 3. Overflow still writes valid JSON before exiting with code 1
            tight_cfg_path = os.path.join(tmpdir, "tight.json")
            with open(tight_cfg_path, "w", encoding="utf-8") as cfg_file:
                cfg_file.write('{"threads": [{"thread_entry_name": "thread_main", "stack_size": 32}]}')
            overflow_json_path = os.path.join(tmpdir, "overflow.json")
            with (
                patch(
                    "sys.argv",
                    [
                        "szuncover",
                        "--build_dir",
                        build_dir,
                        "--config_file",
                        tight_cfg_path,
                        "--json",
                        overflow_json_path,
                    ],
                ),
                self.assertRaises(SystemExit) as cm,
            ):
                szuncover.main()
            self.assertEqual(cm.exception.code, 1)
            with open(overflow_json_path, encoding="utf-8") as f:
                self.assertIn("my_board_build", json.load(f))

    def test_diff_and_board_json_reports_with_pydantic_and_cli(self):
        second_graph = JSON_TEST_GRAPH.replace("48 bytes", "96 bytes")
        with tempfile.TemporaryDirectory() as tmpdir:
            board_a_dir = os.path.join(tmpdir, "twister-out", "board_alpha")
            board_b_dir = os.path.join(tmpdir, "twister-out", "board_beta")
            os.makedirs(board_a_dir)
            os.makedirs(board_b_dir)
            with open(os.path.join(board_a_dir, "app.ci"), "w", encoding="utf-8") as f:
                f.write(JSON_TEST_GRAPH)
            with open(os.path.join(board_b_dir, "app.ci"), "w", encoding="utf-8") as f:
                f.write(second_graph)

            config_path = os.path.join(tmpdir, "config.json")
            with open(config_path, "w", encoding="utf-8") as f:
                f.write(
                    json.dumps({
                        "threads": [{"thread_entry_name": "thread_main", "stack_size": 256}],
                        "dynamic_calls": [{"caller": "worker", "callees": ["cb_target"]}],
                    })
                )

            # 1. Diff JSON report via CLI (distinct folder tags: board_alpha vs board_beta)
            diff_json_path = os.path.join(tmpdir, "diff_report.json")
            with patch(
                "sys.argv",
                [
                    "szuncover",
                    "--build_dir",
                    board_b_dir,
                    "--ref",
                    board_a_dir,
                    "--config_file",
                    config_path,
                    "--json",
                    diff_json_path,
                ],
            ):
                szuncover.main()

            with open(diff_json_path, encoding="utf-8") as f:
                diff_raw = f.read()
            diff_data = json.loads(diff_raw)
            self.assertEqual(set(diff_data.keys()), {"board_alpha", "board_beta"})
            self.assertEqual(
                diff_data["board_alpha"]["stack_report"]["thread_main"]["max_static_stack_size"],
                32 + 48 + 64,
            )
            self.assertEqual(
                diff_data["board_beta"]["stack_report"]["thread_main"]["max_static_stack_size"],
                32 + 96 + 64,
            )

            # Same tag collision in diff is automatically disambiguated with _ref
            collided = diff.get_json_stack_size_report(self.report, self.report, tag="build", ref_tag="build")
            self.assertEqual(set(collided.keys()), {"build", "build_ref"})

            # 2. Board JSON report via CLI (each board under its own board_name tag, plus optional --json_tag prefix)
            pattern = os.path.join(tmpdir, "twister-out", "*")
            board_stdout = io.StringIO()
            with (
                patch(
                    "sys.argv",
                    ["szuncover", "--boardreport", pattern, "--config_file", config_path, "--json"],
                ),
                redirect_stdout(board_stdout),
            ):
                szuncover.main()
            board_raw = board_stdout.getvalue()
            board_data = json.loads(board_raw)
            self.assertEqual(set(board_data.keys()), {"board_alpha", "board_beta"})

            prefixed = boardreport.get_json_stack_size_report(pattern, self.config, tag_prefix="nightly")
            self.assertEqual(set(prefixed.keys()), {"nightly_board_alpha", "nightly_board_beta"})

            if HAS_PYDANTIC:
                adapter = TypeAdapter(dict[str, TagEntryModel])
                adapter.validate_json(diff_raw)
                adapter.validate_json(board_raw)
