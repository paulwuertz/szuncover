"""Optional linker-artifact cross-checking (.elf / GNU ld .map) for filtering VCG callgraphs."""

import os
import re
import struct
from dataclasses import dataclass, field

from szuncover.calltree import split_file_and_symbol
from szuncover.gcc_vcg_parser import GCC_INDIRECT_CALL_LABEL, VCG_Graph, VCG_Node

ELF_MAGIC = b"\x7fELF"
ELFCLASS32 = 1
ELFCLASS64 = 2
ELFDATA2LSB = 1
ELFDATA2MSB = 2
SHT_SYMTAB = 2
SHN_UNDEF = 0
STT_FUNC = 2
STT_FILE = 4
STT_GNU_IFUNC = 10

_MAP_OBJ_LINE_RE = re.compile(r"^\s*(?:(?:\.[A-Za-z0-9_.$-]+)\s+)?0x[0-9a-fA-F]+\s+0x[0-9a-fA-F]+\s+(\S+.*)$")
_MAP_SYM_LINE_RE = re.compile(r"^\s+0x[0-9a-fA-F]+\s+([A-Za-z_][A-Za-z0-9_.$]*)\s*$")


@dataclass
class LinkedSymbolInfo:
    function_symbols: set[str] = field(default_factory=set)
    linked_objects: set[str] = field(default_factory=set)
    symbol_to_object: dict[str, str] = field(default_factory=dict)

    def merge(self, other: "LinkedSymbolInfo") -> "LinkedSymbolInfo":
        self.function_symbols.update(other.function_symbols)
        self.linked_objects.update(other.linked_objects)
        for sym, obj in other.symbol_to_object.items():
            self.symbol_to_object.setdefault(sym, obj)
        return self


def _read_c_string(buf: bytes, offset: int) -> str:
    if offset < 0 or offset >= len(buf):
        return ""
    end = buf.find(b"\x00", offset)
    if end == -1:
        end = len(buf)
    return buf[offset:end].decode("utf-8", errors="replace")


def parse_elf_function_symbols(elf_path: str) -> LinkedSymbolInfo:
    """Parse defined function symbols from an ELF32 or ELF64 binary's .symtab."""
    with open(elf_path, "rb") as elf_file:
        data = elf_file.read()

    if len(data) < 52 or data[:4] != ELF_MAGIC:
        raise ValueError(f"Not a valid ELF binary: {elf_path}")

    ei_class = data[4]
    ei_data = data[5]
    if ei_data == ELFDATA2LSB:
        endian = "<"
    elif ei_data == ELFDATA2MSB:
        endian = ">"
    else:
        raise ValueError(f"Unsupported ELF endianness ({ei_data}): {elf_path}")

    if ei_class == ELFCLASS32:
        e_shoff, _, _, _, e_shentsize, e_shnum = struct.unpack_from(f"{endian}IIHHHH", data, 32)
        sh_fmt = f"{endian}IIIIIIIIII"
        sym_fmt = f"{endian}IIIBBH"
    elif ei_class == ELFCLASS64:
        e_shoff, _, _, _, e_shentsize, e_shnum = struct.unpack_from(f"{endian}QIHHHH", data, 40)
        sh_fmt = f"{endian}IIQQQQIIQQ"
        sym_fmt = f"{endian}IBBHQQ"
    else:
        raise ValueError(f"Unsupported ELF class ({ei_class}): {elf_path}")

    sections: list[tuple[int, int, int, int, int]] = []
    for idx in range(e_shnum):
        sh_off = e_shoff + idx * e_shentsize
        fields = struct.unpack_from(sh_fmt, data, sh_off)
        sh_type = fields[1]
        sh_offset = fields[4]
        sh_size = fields[5]
        sh_link = fields[6]
        sh_entsize = fields[9]
        sections.append((sh_type, sh_offset, sh_size, sh_link, sh_entsize))

    info = LinkedSymbolInfo()
    sym_struct_size = struct.calcsize(sym_fmt)

    for sh_type, sh_offset, sh_size, sh_link, sh_entsize in sections:
        if sh_type != SHT_SYMTAB or sh_link >= len(sections):
            continue
        _, str_offset, str_size, _, _ = sections[sh_link]
        strtab = data[str_offset : str_offset + str_size]
        step = sh_entsize or sym_struct_size
        count = sh_size // step
        current_file: str | None = None

        for i in range(count):
            entry_off = sh_offset + i * step
            if ei_class == ELFCLASS32:
                st_name, _st_value, _st_size, st_info, _st_other, st_shndx = struct.unpack_from(
                    sym_fmt, data, entry_off
                )
            else:
                st_name, st_info, _st_other, st_shndx, _st_value, _st_size = struct.unpack_from(
                    sym_fmt, data, entry_off
                )

            sym_name = _read_c_string(strtab, st_name)
            st_type = st_info & 0x0F
            if st_type == STT_FILE:
                current_file = sym_name or None
                continue
            if st_shndx == SHN_UNDEF or not sym_name:
                continue
            if st_type in (STT_FUNC, STT_GNU_IFUNC):
                info.function_symbols.add(sym_name)
                if current_file and sym_name not in info.symbol_to_object:
                    info.symbol_to_object[sym_name] = current_file

    return info


def parse_map_function_symbols(map_path: str) -> LinkedSymbolInfo:
    """Parse kept symbols and their winning object files from a GNU ld .map file."""
    info = LinkedSymbolInfo()
    in_memory_map = False
    current_obj: str | None = None

    with open(map_path, encoding="utf-8", errors="replace") as map_file:
        for raw_line in map_file:
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()
            if stripped.startswith("Linker script and memory map"):
                in_memory_map = True
                current_obj = None
                continue
            if stripped.startswith("Discarded input sections"):
                in_memory_map = False
                current_obj = None
                continue
            if not in_memory_map:
                continue
            if stripped.startswith(("OUTPUT(", "Cross Reference Table")):
                break

            sym_match = _MAP_SYM_LINE_RE.match(line)
            if sym_match:
                sym_name = sym_match.group(1)
                info.function_symbols.add(sym_name)
                if current_obj:
                    info.symbol_to_object.setdefault(sym_name, current_obj)
                continue

            obj_match = _MAP_OBJ_LINE_RE.match(line)
            if obj_match:
                candidate = obj_match.group(1).strip()
                if "(" in candidate and candidate.endswith(")"):
                    # Archive member, e.g. libzephyr.a(k_sem.c.obj)
                    member = candidate.rsplit("(", 1)[1][:-1]
                    current_obj = member
                else:
                    current_obj = candidate.split()[0]
                if current_obj and not current_obj.startswith("*fill*"):
                    info.linked_objects.add(current_obj)

    return info


def _extract_source_stem(path_str: str) -> str:
    norm = path_str.replace("\\", "/")
    base = os.path.basename(norm)
    for ext in (".obj", ".o", ".ci"):
        if base.endswith(ext):
            base = base.removesuffix(ext)
    return base


def _source_matches_object(source_candidates: list[str], winning_obj: str) -> bool:
    win_stem = _extract_source_stem(winning_obj)
    win_no_ext = os.path.splitext(win_stem)[0]
    for src in source_candidates:
        if not src:
            continue
        src_base = _extract_source_stem(src)
        src_no_ext = os.path.splitext(src_base)[0]
        if src_base == win_stem or src_no_ext == win_no_ext:
            return True
    return False


def _node_is_kept(node: VCG_Node, tu_title: str, linked_info: LinkedSymbolInfo) -> bool:
    if node.title == GCC_INDIRECT_CALL_LABEL:
        return True
    _, sym_part = split_file_and_symbol(node.title)
    label_fn = node.label.function_name if node.label else None
    candidates = [c for c in (sym_part, node.title, label_fn) if c]

    matched_sym: str | None = None
    for cand in candidates:
        if cand in linked_info.function_symbols:
            matched_sym = cand
            break

    if matched_sym is None:
        return False

    winning_obj = linked_info.symbol_to_object.get(matched_sym)
    if winning_obj:
        src_candidates = [
            tu_title,
            node.label.file_name if node.label and node.label.file_name else "",
            split_file_and_symbol(node.title)[0] or "",
        ]
        # Only reject if we have at least one source path and none match the winning linked object
        if any(src_candidates) and not _source_matches_object(src_candidates, winning_obj):
            return False

    return True


def filter_vcg_graphs_by_linked_symbols(
    vcg_graphs: list[VCG_Graph],
    linked_info: LinkedSymbolInfo,
) -> list[VCG_Graph]:
    """Filter parsed VCG graphs to retain only definitions linked into the final binary."""
    filtered_graphs: list[VCG_Graph] = []

    for graph in vcg_graphs:
        kept_defined_titles: set[str] = set()
        kept_nodes: list[VCG_Node] = []
        stub_nodes: dict[str, VCG_Node] = {}

        for node in graph.nodes:
            has_definition = bool(node.label and isinstance(node.label.stack_size, int))
            if node.title == GCC_INDIRECT_CALL_LABEL:
                kept_nodes.append(node)
            elif has_definition:
                if _node_is_kept(node, graph.title, linked_info):
                    kept_nodes.append(node)
                    kept_defined_titles.add(node.title)
            else:
                stub_nodes[node.title] = node

        kept_edges = [edge for edge in graph.edges if edge.sourcename in kept_defined_titles]
        referenced_stubs = {edge.targetname for edge in kept_edges if edge.targetname in stub_nodes}
        for stub_title in referenced_stubs:
            kept_nodes.append(stub_nodes[stub_title])

        if kept_defined_titles or kept_edges:
            filtered_graphs.append(VCG_Graph(title=graph.title, nodes=kept_nodes, edges=kept_edges))

    return filtered_graphs
