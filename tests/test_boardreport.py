import os
import tempfile
import unittest
from unittest.mock import patch

from szuncover import boardreport, szuncover
from szuncover.config import SZuncoverConfig, ThreadConfig

BOARD_ALPHA_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_a" label: "thread_a\\n/app/main.c:10:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "helper" label: "helper\\n/app/main.c:20:1\\n48 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "thread_b" label: "thread_b\\n/app/main.c:30:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "__indirect_call" label: "Indirect Call Placeholder" shape: ellipse }
edge: { sourcename: "thread_a" targetname: "helper" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_b" targetname: "__indirect_call" label: "/app/main.c:33:5" }
}
"""

BOARD_BETA_GRAPH = """graph: { title: "callgraph"
node: { title: "thread_a" label: "thread_a\\n/app/main.c:10:1\\n40 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "helper" label: "helper\\n/app/main.c:20:1\\n80 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "lib_no_su" label: "lib_no_su" }
edge: { sourcename: "thread_a" targetname: "helper" label: "/app/main.c:12:5" }
edge: { sourcename: "thread_a" targetname: "lib_no_su" label: "/app/main.c:13:5" }
}
"""


class TestBoardReport(unittest.TestCase):
    def setUp(self):
        self.tmpdir_obj = tempfile.TemporaryDirectory()
        self.tmpdir = self.tmpdir_obj.name

        # Create twister-style board folders + a non-directory log file that must be ignored
        alpha_dir = os.path.join(self.tmpdir, "twister-out", "board_alpha")
        beta_dir = os.path.join(self.tmpdir, "twister-out", "board_beta")
        os.makedirs(alpha_dir)
        os.makedirs(beta_dir)

        with open(os.path.join(self.tmpdir, "twister-out", "twister.log"), "w", encoding="utf-8") as f:
            f.write("log")
        with open(os.path.join(alpha_dir, "app.ci"), "w", encoding="utf-8") as f:
            f.write(BOARD_ALPHA_GRAPH)
        with open(os.path.join(beta_dir, "app.ci"), "w", encoding="utf-8") as f:
            f.write(BOARD_BETA_GRAPH)

        self.pattern = os.path.join(self.tmpdir, "twister-out", "*")
        self.config = SZuncoverConfig(
            threads=[
                ThreadConfig(thread_entry_name="thread_a", stack_size=256),
                ThreadConfig(thread_entry_name="thread_b", stack_size=128),
            ],
            dynamic_calls=None,
        )

    def tearDown(self):
        self.tmpdir_obj.cleanup()

    def test_discover_board_builds_validation_and_midpath_wildcard(self):
        with self.assertRaises(ValueError):
            boardreport.discover_board_builds(os.path.join(self.tmpdir, "no_wildcard"))
        with self.assertRaises(ValueError):
            boardreport.discover_board_builds(os.path.join(self.tmpdir, "*", "*"))
        with self.assertRaises(ValueError):
            boardreport.discover_board_builds(os.path.join(self.tmpdir, "nonexistent", "*"))

        # Mid-path wildcard: builds/*/zephyr -> board name must be the wildcarded folder name
        nested_dir = os.path.join(self.tmpdir, "builds", "nucleo_g0b1re", "zephyr")
        os.makedirs(nested_dir)
        found = boardreport.discover_board_builds(os.path.join(self.tmpdir, "builds", "*", "zephyr"))
        self.assertEqual(found, [("nucleo_g0b1re", nested_dir)])

    def test_get_board_report(self):
        multi = boardreport.get_board_report(self.pattern, self.config)
        self.assertFalse(multi.has_overflows)
        self.assertEqual([b.board_name for b in multi.boards], ["board_alpha", "board_beta"])

        # board_alpha: thread_a = 80, thread_b = 64 (1 unresolved)
        alpha = multi.boards[0].report
        self.assertEqual(alpha.threads[0].root.worst_stack_use, 80)
        self.assertEqual(alpha.threads[1].root.worst_stack_use, 64)
        self.assertEqual(len(alpha.threads[1].errors.unresolved_calls), 1)

        # board_beta: thread_a = 120 (1 missing su), thread_b = None
        beta = multi.boards[1].report
        self.assertEqual(beta.threads[0].root.worst_stack_use, 120)
        self.assertEqual(len(beta.threads[0].errors.missing_stack_sizes), 1)
        self.assertIsNone(beta.threads[1].root)

    def test_print_markdown_stack_size_report_per_thread_tables(self):
        with self.assertLogs(level="INFO") as logs:
            boardreport.print_markdown_stack_size_report(self.pattern, self.config)

        output = "\n".join(logs.output)
        self.assertIn("## Board stack check", output)
        # Separate table per thread
        self.assertIn("#### `thread_a` (Stack Size: 256 bytes)", output)
        self.assertIn("| board_alpha | 80 | 256 | 31.2% | 0 | 0 |", output)
        self.assertIn("| board_beta | 120 | 256 | 46.9% | 0 | 1 |", output)

        self.assertIn("#### `thread_b` (Stack Size: 128 bytes)", output)
        self.assertIn("| board_alpha | 64 | 128 | 50.0% | 1 | 0 |", output)
        self.assertIn("| board_beta | (function not found in build artifacts) | 128 | - | - | - |", output)

        # Collapsible calltrees & missing info
        self.assertIn("Worst Calltrees for thread_a", output)
        self.assertIn("Peak stack use: 120 / 256 bytes (46.9%) on board_beta", output)
        self.assertIn("Missing information details for board_alpha", output)
        self.assertIn("Missing information details for board_beta", output)

    def test_print_stack_size_report_cli_and_overflow_exit(self):
        with self.assertLogs(level="INFO") as logs:
            boardreport.print_stack_size_report(self.pattern, self.config)
        output = "\n".join(logs.output)
        self.assertIn("Thread: thread_a (Stack Size: 256 bytes)", output)
        self.assertIn("board_alpha", output)
        self.assertIn("board_beta", output)

        tight_config = SZuncoverConfig(
            threads=[ThreadConfig(thread_entry_name="thread_a", stack_size=100)],
            dynamic_calls=None,
        )
        with self.assertLogs(level="INFO"), self.assertRaises(SystemExit) as cm:
            boardreport.print_markdown_stack_size_report(self.pattern, tight_config)
        self.assertEqual(cm.exception.code, 1)

        with self.assertLogs(level="INFO"), self.assertRaises(SystemExit) as cm_cli:
            boardreport.print_stack_size_report(self.pattern, tight_config)
        self.assertEqual(cm_cli.exception.code, 1)

    def test_cli_boardreport_end_to_end(self):
        config_path = os.path.join(self.tmpdir, "config.json")
        with open(config_path, "w", encoding="utf-8") as f:
            f.write('{"threads": [{"thread_entry_name": "thread_a", "stack_size": 256}]}')

        with (
            patch("sys.argv", ["szuncover", "--boardreport", self.pattern, "--config_file", config_path, "--md"]),
            self.assertLogs(level="INFO") as md_logs,
        ):
            szuncover.main()
        self.assertIn("| board_beta | 120 | 256 | 46.9% | 0 | 1 |", "\n".join(md_logs.output))

        with (
            patch("sys.argv", ["szuncover", "--boardreport", self.pattern, "--config_file", config_path]),
            self.assertLogs(level="INFO") as cli_logs,
        ):
            szuncover.main()
        self.assertIn("Thread: thread_a (Stack Size: 256 bytes)", "\n".join(cli_logs.output))

        # Invalid wildcard exits with 1
        with (
            patch("sys.argv", ["szuncover", "--boardreport", self.tmpdir, "--config_file", config_path, "--md"]),
            self.assertLogs(level="ERROR"),
            self.assertRaises(SystemExit) as bad_wc,
        ):
            szuncover.main()
        self.assertEqual(bad_wc.exception.code, 1)
