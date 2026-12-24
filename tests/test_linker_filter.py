import os
import struct
import tempfile
import unittest
from unittest.mock import patch

from szuncover import szuncover
from szuncover.calltree import build_call_graph, get_total_missings
from szuncover.config import SZuncoverConfig, ThreadConfig
from szuncover.gcc_vcg_parser import VCG_Parser
from szuncover.linker_filter import (
    ELF_MAGIC,
    ELFCLASS32,
    ELFDATA2LSB,
    SHN_UNDEF,
    SHT_SYMTAB,
    STT_FILE,
    STT_FUNC,
    filter_vcg_graphs_by_linked_symbols,
    parse_elf_function_symbols,
    parse_map_function_symbols,
)
from szuncover.report import get_report


def _build_minimal_elf32(symbols: list[tuple[str, int, int]]) -> bytes:
    """Build a minimal valid little-endian ELF32 binary with .text, .strtab, and .symtab."""
    strtab = bytearray(b"\x00")
    symtab = bytearray(struct.pack("<IIIBBH", 0, 0, 0, 0, 0, 0))  # STN_UNDEF
    for name, st_type, shndx in symbols:
        name_off = len(strtab)
        strtab.extend(name.encode("utf-8") + b"\x00")
        st_info = (1 << 4) | (st_type & 0x0F)
        symtab.extend(struct.pack("<IIIBBH", name_off, 0x08000000, 16, st_info, 0, shndx))

    # Layout: [52B ehdr][strtab][symtab][4 * 40B shdrs]
    strtab_off = 52
    symtab_off = strtab_off + len(strtab)
    shoff = symtab_off + len(symtab)

    ehdr = bytearray(52)
    ehdr[0:4] = ELF_MAGIC
    ehdr[4] = ELFCLASS32
    ehdr[5] = ELFDATA2LSB
    ehdr[6] = 1  # EV_CURRENT
    struct.pack_into("<HHI", ehdr, 16, 2, 40, 1)  # ET_EXEC, EM_ARM, EV_CURRENT
    struct.pack_into("<IIHHHH", ehdr, 32, shoff, 0, 52, 0, 40, 4)

    sh_null = struct.pack("<IIIIIIIIII", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    sh_text = struct.pack("<IIIIIIIIII", 0, 1, 6, 0x08000000, 0, 64, 0, 0, 4, 0)
    sh_strtab = struct.pack("<IIIIIIIIII", 0, 3, 0, 0, strtab_off, len(strtab), 0, 0, 1, 0)
    sh_symtab = struct.pack("<IIIIIIIIII", 0, SHT_SYMTAB, 0, 0, symtab_off, len(symtab), 2, 1, 4, 16)

    return bytes(ehdr) + bytes(strtab) + bytes(symtab) + sh_null + sh_text + sh_strtab + sh_symtab


class TestLinkerFilter(unittest.TestCase):
    def test_parse_elf32_and_filter_dead_and_overridden_symbols(self):
        tu_app = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/app/app_hook.c"
node: { title: "main" label: "main\\n/app/app_hook.c:1:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "fault_hook" label: "fault_hook\\n/app/app_hook.c:10:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "dead_fn" label: "dead_fn\\n/app/app_hook.c:20:1\\n128 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "main" targetname: "fault_hook" label: "/app/app_hook.c:2:5" }
}
"""
        )
        tu_weak = VCG_Parser.parse_vcg_graph(
            """graph: { title: "/hal/weak_hook.c"
node: { title: "fault_hook" label: "fault_hook\\n/hal/weak_hook.c:5:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
        )

        elf_bytes = _build_minimal_elf32([
            ("app_hook.c", STT_FILE, 0xFFF1),
            ("main", STT_FUNC, 1),
            ("fault_hook", STT_FUNC, 1),
            ("extern_undef", STT_FUNC, SHN_UNDEF),
        ])
        with tempfile.TemporaryDirectory() as tmpdir:
            elf_path = os.path.join(tmpdir, "zephyr.elf")
            with open(elf_path, "wb") as f:
                f.write(elf_bytes)

            linked = parse_elf_function_symbols(elf_path)
            self.assertEqual(linked.function_symbols, {"main", "fault_hook"})
            self.assertEqual(linked.symbol_to_object["fault_hook"], "app_hook.c")

            filtered = filter_vcg_graphs_by_linked_symbols([tu_weak, tu_app], linked)
            fn_map = build_call_graph(filtered)
            self.assertEqual(set(fn_map.keys()), {"main", "fault_hook"})
            # Winning strong definition (64 B) kept; weak override (8 B) & dead_fn dropped
            self.assertEqual(fn_map["fault_hook"].node.label.stack_size, 64)
            self.assertEqual(get_total_missings(fn_map).duplicate_global_definitions, {})

    def test_parse_gnu_ld_map_and_cli_integration(self):
        map_content = """
Discarded input sections

 .text.dead_fn  0x00000000       0x40 app/CMakeFiles/app.dir/src/app_hook.c.obj
 .text.fault_hook
                0x00000000       0x10 hal/CMakeFiles/hal.dir/weak_hook.c.obj

Linker script and memory map

 .text.main     0x08000100       0x20 app/CMakeFiles/app.dir/src/app_hook.c.obj
                0x08000100                main
 .text.fault_hook
                0x08000120       0x40 app/CMakeFiles/app.dir/src/app_hook.c.obj
                0x08000120                fault_hook
 .text.k_yield  0x08000160       0x18 zephyr/kernel/libkernel.a(sched.c.obj)
                0x08000160                k_yield

OUTPUT(zephyr.elf elf32-littlearm)
"""
        with tempfile.TemporaryDirectory() as tmpdir:
            build_dir = os.path.join(tmpdir, "build")
            os.makedirs(build_dir)
            map_path = os.path.join(tmpdir, "zephyr.map")
            with open(map_path, "w", encoding="utf-8") as f:
                f.write(map_content)

            linked = parse_map_function_symbols(map_path)
            self.assertEqual(linked.function_symbols, {"main", "fault_hook", "k_yield"})
            self.assertEqual(linked.symbol_to_object["fault_hook"], "app/CMakeFiles/app.dir/src/app_hook.c.obj")
            self.assertEqual(linked.symbol_to_object["k_yield"], "sched.c.obj")

            with open(os.path.join(build_dir, "weak_hook.ci"), "w", encoding="utf-8") as f:
                f.write(
                    """graph: { title: "/hal/weak_hook.c"
node: { title: "fault_hook" label: "fault_hook\\n/hal/weak_hook.c:5:1\\n8 bytes (static)\\n0 dynamic objects" shape: box }
}
"""
                )
            with open(os.path.join(build_dir, "app_hook.ci"), "w", encoding="utf-8") as f:
                f.write(
                    """graph: { title: "/app/app_hook.c"
node: { title: "main" label: "main\\n/app/app_hook.c:1:1\\n32 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "fault_hook" label: "fault_hook\\n/app/app_hook.c:10:1\\n64 bytes (static)\\n0 dynamic objects" shape: box }
node: { title: "dead_fn" label: "dead_fn\\n/app/app_hook.c:20:1\\n128 bytes (static)\\n0 dynamic objects" shape: box }
edge: { sourcename: "main" targetname: "fault_hook" label: "/app/app_hook.c:2:5" }
}
"""
                )
            cfg_path = os.path.join(tmpdir, "config.json")
            with open(cfg_path, "w", encoding="utf-8") as f:
                f.write('{"threads": [{"thread_entry_name": "main", "stack_size": 256}]}')

            with (
                patch(
                    "sys.argv",
                    ["szuncover", "--build_dir", build_dir, "--config_file", cfg_path, "--map_file", map_path],
                ),
                self.assertLogs(level="INFO") as logs,
            ):
                szuncover.main()
            output = "\n".join(logs.output)
            self.assertIn("│ main                         │      96 │     256 │", output)
            self.assertNotIn("duplicate global definitions", output)
            # Also verify report helper directly
            cfg = SZuncoverConfig(threads=[ThreadConfig(thread_entry_name="main", stack_size=256)], dynamic_calls=None)
            rep, _ = szuncover.get_report_and_fnmap_from_build_dir(build_dir, cfg, map_file=map_path)
            self.assertEqual(rep.threads[0].worst_stack_use, 96)
            self.assertNotIn("dead_fn", rep.fn_callee_map)
            self.assertEqual(get_report(rep.fn_callee_map, cfg).threads[0].worst_stack_use, 96)
