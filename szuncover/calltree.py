import fnmatch
import logging
import os
from dataclasses import dataclass, field

from szuncover.config import DynamicCallResolutions, ThreadConfig
from szuncover.gcc_vcg_parser import (
    GCC_INDIRECT_CALL_LABEL,
    FunctionCalleeEntry,
    VCG_Edge,
    VCG_Graph,
    VCG_Parser,
)

NO_WORST_STACK_SIZE_YET = -1

logger = logging.getLogger()


@dataclass
class MissingStats:
    unresolved_calls: dict[str, int]
    missing_calls: list[tuple[str, str]] = field(default_factory=list)
    missing_stack_sizes: set[str] = field(default_factory=set)
    missing_dynamic_callers: set[str] = field(default_factory=set)
    unbounded_dynamic_stack: set[str] = field(default_factory=set)
    duplicate_global_definitions: dict[str, list[str]] = field(default_factory=dict)


@dataclass
class ThreadStats:
    config: ThreadConfig
    errors: MissingStats
    max_stack_call_path: list[FunctionCalleeEntry] | None = None
    root: FunctionCalleeEntry | None = None
    worst_stack_use: int = NO_WORST_STACK_SIZE_YET
    has_overflows: bool = False
    stack_use_percent: float = 0.0


def split_file_and_symbol(raw_name: str) -> tuple[str | None, str]:
    r"""Split a GCC file-scoped symbol '<file>:<symbol>' into (file, symbol).

    Preserves C++ '::' qualifiers (e.g. 'Foo::bar', '/app/a.cpp:Foo::bar')
    and Windows drive-letter prefixes (e.g. 'C:\proj\a.c:helper').
    """
    if not raw_name:
        return (None, raw_name)

    idx = len(raw_name) - 1
    while idx >= 0:
        if raw_name[idx] == ":":
            prev_is_colon = idx > 0 and raw_name[idx - 1] == ":"
            next_is_colon = idx + 1 < len(raw_name) and raw_name[idx + 1] == ":"
            if prev_is_colon or next_is_colon:
                idx -= 1
                continue
            if idx == 1 and raw_name[0].isalpha() and idx + 1 < len(raw_name) and raw_name[idx + 1] in ("\\", "/"):
                idx -= 1
                continue
            file_part = raw_name[:idx]
            sym_part = raw_name[idx + 1 :]
            if file_part and sym_part:
                return (file_part, sym_part)
        idx -= 1
    return (None, raw_name)


def normalize_fn_name(fn_name: str, fn_callee_map: dict[str, FunctionCalleeEntry]) -> str:
    if fn_name in fn_callee_map:
        return fn_name
    _file_part, sym_part = split_file_and_symbol(fn_name)
    if sym_part in fn_callee_map:
        return sym_part
    if "." in sym_part:  # removes .constprop.0, .isra, ...
        return sym_part.split(".")[0]
    return sym_part


def _entry_file_candidates(symbol_key: str, entry: FunctionCalleeEntry) -> list[str]:
    files: list[str] = []
    if entry.node.label and entry.node.label.file_name:
        files.append(entry.node.label.file_name)
    key_file, _ = split_file_and_symbol(symbol_key)
    if key_file and key_file not in files:
        files.append(key_file)
    if entry.tu_title and entry.tu_title not in files:
        files.append(entry.tu_title)
    return files


def _path_matches_qualifier(full_path: str, qualifier: str) -> bool:
    norm_full = full_path.replace("\\", "/")
    norm_qual = qualifier.replace("\\", "/")
    return norm_full == norm_qual or norm_full.endswith(f"/{norm_qual}")


def build_symbol_name_index(fn_callee_map: dict[str, FunctionCalleeEntry]) -> dict[str, list[str]]:
    index: dict[str, list[str]] = {}
    for symbol_key in sorted(fn_callee_map):
        entry = fn_callee_map[symbol_key]
        if entry.node.title == GCC_INDIRECT_CALL_LABEL:
            continue
        _, sym_part = split_file_and_symbol(symbol_key)
        names = {entry.title, sym_part}
        if "." in sym_part:
            names.add(sym_part.split(".")[0])
        if "." in entry.title:
            names.add(entry.title.split(".")[0])
        for name in names:
            if name:
                index.setdefault(name, []).append(symbol_key)
    return index


def resolve_config_symbol_keys(
    query: str,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    name_index: dict[str, list[str]] | None = None,
    warn_ambiguous: bool = True,
    context: str = "config",
) -> list[str]:
    if not query:
        return []
    if query in fn_callee_map:
        return [query]
    if name_index is None:
        name_index = build_symbol_name_index(fn_callee_map)

    query_file, query_sym = split_file_and_symbol(query)
    if query_file is not None:
        candidates = name_index.get(query_sym, [])
        if not candidates and "." in query_sym:
            candidates = name_index.get(query_sym.split(".")[0], [])
        matches = [
            key
            for key in candidates
            if any(
                _path_matches_qualifier(path, query_file) for path in _entry_file_candidates(key, fn_callee_map[key])
            )
        ]
    else:
        matches = list(name_index.get(query, []))
        if not matches and "." in query:
            matches = list(name_index.get(query.split(".", maxsplit=1)[0], []))

    if len(matches) > 1 and warn_ambiguous:
        logger.warning(
            f"Ambiguous {context} symbol '{query}' matched {len(matches)} functions "
            f"({', '.join(matches)}); qualify with '<file>:{query_sym}' to disambiguate."
        )
    return matches


def find_files_with_extension(extension: str, top: str):
    for path, _dirlist, filelist in os.walk(top):
        for name in fnmatch.filter(filelist, extension):
            yield os.path.join(path, name)


def get_vcg_graphs_from_build_dir(build_dir: str) -> list[VCG_Graph]:
    vcg_graphs = []
    call_files = find_files_with_extension("*.ci", build_dir)

    for ci_file in call_files:
        with open(ci_file, encoding="utf-8") as file:
            ci_file_content = file.read()
            vcg_graph = VCG_Parser.parse_vcg_graph(ci_file_content)
            vcg_graphs += [vcg_graph]

    return vcg_graphs


def get_all_edges_from_vcg_graphs(vcg_graphs: list[VCG_Graph]) -> list[VCG_Edge]:
    all_edges: list[VCG_Edge] = []
    for vcg_graph in vcg_graphs:
        tu_title = vcg_graph.title or None
        for edge in vcg_graph.edges:
            if edge.tu_title is None and tu_title is not None:
                edge.tu_title = tu_title
            all_edges.append(edge)
    return all_edges


def map_vcg_nodes_to_call_entries(vcg_graphs: list[VCG_Graph]) -> dict[str, FunctionCalleeEntry]:
    fn_callee_map: dict[str, FunctionCalleeEntry] = {}
    for vcg_graph in vcg_graphs:
        tu_title = vcg_graph.title or None
        for n in vcg_graph.nodes:
            symbol_key = n.title
            has_function_name = bool(n.label and n.label.function_name)
            file_part, sym_part = split_file_and_symbol(symbol_key)
            display_name = n.label.function_name if has_function_name else sym_part
            if not symbol_key:
                symbol_key = display_name
                file_part, _ = split_file_and_symbol(symbol_key)
            is_local = file_part is not None
            has_definition = bool(n.label and isinstance(n.label.stack_size, int))
            source_location = (n.label.file_name if n.label and n.label.file_name else None) or tu_title or n.title
            is_symbol_mapped = symbol_key in fn_callee_map
            if not is_symbol_mapped:
                fn_callee_map[symbol_key] = FunctionCalleeEntry(
                    title=display_name,
                    node=n,
                    edges=[],
                    symbol_key=symbol_key,
                    is_local=is_local,
                    node_declaration=None if has_definition else source_location,
                    node_definition=source_location if has_definition else None,
                    tu_title=tu_title,
                )
            else:
                existing = fn_callee_map[symbol_key]
                is_stack_size_defined = bool(existing.node.label and isinstance(existing.node.label.stack_size, int))
                if not is_stack_size_defined and has_definition:
                    if existing.node_declaration is None:
                        existing.node_declaration = (
                            (
                                existing.node.label.file_name
                                if existing.node.label and existing.node.label.file_name
                                else None
                            )
                            or existing.tu_title
                            or existing.node.title
                        )
                    existing.node = n
                    if has_function_name:
                        existing.title = display_name
                    existing.tu_title = tu_title
                    existing.node_definition = source_location
                elif existing.is_local and is_stack_size_defined and has_definition:
                    if n.label.stack_size > existing.node.label.stack_size:
                        existing.node = n
                        existing.tu_title = tu_title
                        existing.node_definition = source_location
                elif not existing.is_local and is_stack_size_defined and has_definition:
                    first_def = existing.node_definition or existing.tu_title or existing.node.title
                    dup_loc = source_location or tu_title or n.title
                    if dup_loc != first_def or tu_title != existing.tu_title:
                        if first_def and first_def not in existing.duplicate_definitions:
                            existing.duplicate_definitions.append(first_def)
                        if dup_loc and dup_loc not in existing.duplicate_definitions:
                            existing.duplicate_definitions.append(dup_loc)
                        logger.warning(
                            f"Duplicate global definition for '{symbol_key}' found in {dup_loc} "
                            f"(already defined in {first_def}); may indicate __weak override, "
                            f"stale .ci files, or multi-image build."
                        )
                elif is_stack_size_defined and not has_definition and existing.node_declaration is None:
                    existing.node_declaration = source_location

    return fn_callee_map


def _resolve_edge_endpoint(
    raw_name: str,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    tu_node_keys: set[str] | None = None,
    tu_title: str | None = None,
) -> str | None:
    # 1. Translation-unit local symbols and clones first
    if tu_node_keys is not None:
        if raw_name in tu_node_keys and raw_name in fn_callee_map:
            return raw_name
        if tu_title:
            scoped = f"{tu_title}:{raw_name}"
            if scoped in tu_node_keys and scoped in fn_callee_map:
                return scoped
    elif tu_title:
        scoped = f"{tu_title}:{raw_name}"
        if scoped in fn_callee_map:
            return scoped

    # 2. Exact canonical symbol key match in global map
    if raw_name in fn_callee_map:
        entry = fn_callee_map[raw_name]
        if not entry.is_local or tu_title is None or entry.tu_title == tu_title or raw_name == entry.symbol_key:
            return raw_name

    # 3. Normalized fallback (only non-local global symbols or same-TU local symbols)
    normalized = normalize_fn_name(raw_name, fn_callee_map)
    if normalized in fn_callee_map:
        entry = fn_callee_map[normalized]
        if not entry.is_local or tu_title is None or entry.tu_title == tu_title:
            return normalized
    return None


def resolve_edge_target(
    call_edge: VCG_Edge,
    fn_callee_map: dict[str, FunctionCalleeEntry],
) -> str | None:
    if call_edge.targetname == GCC_INDIRECT_CALL_LABEL:
        return None
    if call_edge.resolved_target and call_edge.resolved_target in fn_callee_map:
        return call_edge.resolved_target
    return _resolve_edge_endpoint(call_edge.targetname, fn_callee_map, tu_title=call_edge.tu_title)


def _append_edge_dedup(caller_entry: FunctionCalleeEntry, edge: VCG_Edge) -> bool:
    edge_target = edge.resolved_target or edge.targetname
    for existing in caller_entry.edges:
        existing_target = existing.resolved_target or existing.targetname
        if existing_target != edge_target or existing.dynamic != edge.dynamic:
            continue
        if edge.label is not None and existing.label == edge.label:
            return False
        if edge.label is None and existing.label is None and edge.tu_title != existing.tu_title:
            return False
    caller_entry.edges.append(edge)
    return True


def _append_configured_dynamic_callees(
    caller_entry: FunctionCalleeEntry,
    callees: list[str | None],
    edge_label: str | None = None,
    fn_callee_map: dict[str, FunctionCalleeEntry] | None = None,
    name_index: dict[str, list[str]] | None = None,
) -> None:
    caller_entry.performs_indirect_call = True
    existing_targets: set[str] = set()
    for edge in caller_entry.edges:
        if edge.resolved_target:
            existing_targets.add(edge.resolved_target)
        elif fn_callee_map is not None:
            existing_targets.add(normalize_fn_name(edge.targetname, fn_callee_map))
        else:
            existing_targets.add(edge.targetname)

    for callee in callees:
        if callee is None:
            continue
        resolved_keys: list[str] = []
        if fn_callee_map is not None:
            resolved_keys = resolve_config_symbol_keys(
                callee,
                fn_callee_map,
                name_index=name_index,
                warn_ambiguous=True,
                context="dynamic callee",
            )
            if not resolved_keys:
                fallback = _resolve_edge_endpoint(callee, fn_callee_map, tu_title=caller_entry.tu_title)
                if fallback is not None:
                    resolved_keys = [fallback]

        if resolved_keys:
            for target_key in resolved_keys:
                if target_key in existing_targets:
                    continue
                caller_entry.edges.append(
                    VCG_Edge(
                        sourcename=caller_entry.symbol_key or caller_entry.title,
                        targetname=target_key,
                        label=edge_label,
                        dynamic=True,
                        tu_title=caller_entry.tu_title,
                        resolved_target=target_key,
                    )
                )
                existing_targets.add(target_key)
        else:
            normalized_callee = normalize_fn_name(callee, fn_callee_map) if fn_callee_map is not None else callee
            if normalized_callee in existing_targets:
                continue
            caller_entry.edges.append(
                VCG_Edge(
                    sourcename=caller_entry.symbol_key or caller_entry.title,
                    targetname=callee,
                    label=edge_label,
                    dynamic=True,
                    tu_title=caller_entry.tu_title,
                    resolved_target=None,
                )
            )
            existing_targets.add(normalized_callee)


def _call_site_matches(edge_label: str | None, call_site: str) -> bool:
    if not edge_label:
        return False
    norm_label = edge_label.replace("\\", "/")
    norm_site = call_site.replace("\\", "/")
    if norm_label == norm_site or norm_label.endswith(f"/{norm_site}"):
        return True
    # Allow matching '<file>:<line>' against '<file>:<line>:<col>'
    if norm_label.startswith(f"{norm_site}:"):
        return True
    return f"/{norm_site}:" in norm_label


def _build_dynamic_caller_map(
    fn_callee_map: dict[str, FunctionCalleeEntry],
    dynamic_calls: list[DynamicCallResolutions] | None,
    name_index: dict[str, list[str]],
) -> dict[str, list[DynamicCallResolutions]]:
    dynamic_caller_map: dict[str, list[DynamicCallResolutions]] = {}
    if not dynamic_calls:
        return dynamic_caller_map
    for dyn_entry in dynamic_calls:
        if not dyn_entry.caller:
            continue
        matched_callers = resolve_config_symbol_keys(
            dyn_entry.caller,
            fn_callee_map,
            name_index=name_index,
            warn_ambiguous=True,
            context="dynamic caller",
        )
        for caller_key in matched_callers:
            dynamic_caller_map.setdefault(caller_key, []).append(dyn_entry)
    return dynamic_caller_map


def _apply_dynamic_call_resolutions(
    fn_callee_map: dict[str, FunctionCalleeEntry],
    dynamic_caller_map: dict[str, list[DynamicCallResolutions]],
    name_index: dict[str, list[str]],
) -> None:
    for caller_key, dyn_entries in dynamic_caller_map.items():
        if caller_key not in fn_callee_map:
            continue
        caller_entry = fn_callee_map[caller_key]
        indirect_indices = [
            idx for idx, edge in enumerate(caller_entry.edges) if edge.targetname == GCC_INDIRECT_CALL_LABEL
        ]
        consumed_indices: set[int] = set()
        resolved_callees: list[tuple[list[str | None], str | None]] = []

        # 1. Process call_site-qualified entries first so they claim their exact indirect call site(s)
        for dyn_entry in dyn_entries:
            if not dyn_entry.call_site:
                continue
            matched_idx: int | None = None
            for idx in indirect_indices:
                if idx in consumed_indices:
                    continue
                if _call_site_matches(caller_entry.edges[idx].label, dyn_entry.call_site):
                    matched_idx = idx
                    consumed_indices.add(idx)
                    break
            matched_label = caller_entry.edges[matched_idx].label if matched_idx is not None else dyn_entry.call_site
            resolved_callees.append((dyn_entry.callees or [], matched_label))

        # 2. Process unlabelled entries, each consuming at most one remaining __indirect_call site
        for dyn_entry in dyn_entries:
            if dyn_entry.call_site:
                continue
            matched_idx = None
            for idx in indirect_indices:
                if idx not in consumed_indices:
                    matched_idx = idx
                    consumed_indices.add(idx)
                    break
            matched_label = caller_entry.edges[matched_idx].label if matched_idx is not None else None
            resolved_callees.append((dyn_entry.callees or [], matched_label))

        if consumed_indices:
            caller_entry.edges = [edge for idx, edge in enumerate(caller_entry.edges) if idx not in consumed_indices]

        for callees, edge_label in resolved_callees:
            _append_configured_dynamic_callees(caller_entry, callees, edge_label, fn_callee_map, name_index)


def add_fn_calls_to_entries(
    fn_callee_map: dict[str, FunctionCalleeEntry],
    edges: list[VCG_Edge],
    dynamic_calls: list[DynamicCallResolutions] | None = None,
) -> dict[str, FunctionCalleeEntry]:
    name_index = build_symbol_name_index(fn_callee_map)
    dynamic_caller_map = _build_dynamic_caller_map(fn_callee_map, dynamic_calls, name_index)

    err_unmatched_edges: set[str] = set()

    for e in edges:
        caller_key = _resolve_edge_endpoint(e.sourcename, fn_callee_map, tu_title=e.tu_title)
        if caller_key is not None and caller_key in fn_callee_map:
            caller_entry = fn_callee_map[caller_key]
            if e.targetname == GCC_INDIRECT_CALL_LABEL:
                caller_entry.performs_indirect_call = True
            else:
                e.resolved_target = _resolve_edge_endpoint(e.targetname, fn_callee_map, tu_title=e.tu_title)
            _append_edge_dedup(caller_entry, e)
        else:
            err_unmatched_edges.add(e.sourcename)
            logger.debug(f"err #{len(err_unmatched_edges)} no node matches call edge: {e}")

    _apply_dynamic_call_resolutions(fn_callee_map, dynamic_caller_map, name_index)
    return fn_callee_map


def add_vcg_graphs_edges_to_entries(
    fn_callee_map: dict[str, FunctionCalleeEntry],
    vcg_graphs: list[VCG_Graph],
    dynamic_calls: list[DynamicCallResolutions] | None = None,
) -> dict[str, FunctionCalleeEntry]:
    name_index = build_symbol_name_index(fn_callee_map)
    dynamic_caller_map = _build_dynamic_caller_map(fn_callee_map, dynamic_calls, name_index)

    err_unmatched_edges: set[str] = set()

    for vcg_graph in vcg_graphs:
        tu_title = vcg_graph.title or None
        tu_node_keys = {n.title for n in vcg_graph.nodes if n.title}
        for e in vcg_graph.edges:
            if e.tu_title is None and tu_title is not None:
                e.tu_title = tu_title
            caller_key = _resolve_edge_endpoint(e.sourcename, fn_callee_map, tu_node_keys, tu_title)
            if caller_key is not None and caller_key in fn_callee_map:
                caller_entry = fn_callee_map[caller_key]
                if e.targetname == GCC_INDIRECT_CALL_LABEL:
                    caller_entry.performs_indirect_call = True
                else:
                    e.resolved_target = _resolve_edge_endpoint(e.targetname, fn_callee_map, tu_node_keys, tu_title)
                _append_edge_dedup(caller_entry, e)
            else:
                err_unmatched_edges.add(e.sourcename)
                logger.debug(f"err #{len(err_unmatched_edges)} no node matches call edge: {e}")

    _apply_dynamic_call_resolutions(fn_callee_map, dynamic_caller_map, name_index)
    return fn_callee_map


def build_call_graph(
    vcg_graphs: list[VCG_Graph],
    dynamic_calls: list[DynamicCallResolutions] | None = None,
) -> dict[str, FunctionCalleeEntry]:
    call_entries = map_vcg_nodes_to_call_entries(vcg_graphs)
    return add_vcg_graphs_edges_to_entries(call_entries, vcg_graphs, dynamic_calls)


def get_missings_fn_stats(
    fn: FunctionCalleeEntry,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    stats: MissingStats | None,
) -> MissingStats:
    # if a stats is given amends, else start with an empty one
    stats = stats or MissingStats(unresolved_calls={})
    if not isinstance(fn.node.label.stack_size, int):
        stats.missing_stack_sizes.add(fn.title)
    elif fn.node.label.stack_qualifier and fn.node.label.stack_qualifier.strip() == "dynamic":
        stats.unbounded_dynamic_stack.add(fn.symbol_key or fn.title)
    if fn.duplicate_definitions:
        stats.duplicate_global_definitions[fn.symbol_key or fn.title] = list(fn.duplicate_definitions)
    for call_edge in fn.edges:
        # log indirect calls
        if call_edge.targetname == GCC_INDIRECT_CALL_LABEL:
            if fn.title in stats.unresolved_calls:
                stats.unresolved_calls[fn.title] += 1
            else:
                stats.unresolved_calls[fn.title] = 1
            continue
        # log missing calls
        callee_key = resolve_edge_target(call_edge, fn_callee_map)
        if callee_key is None:
            stats.missing_calls += [(fn.title, normalize_fn_name(call_edge.targetname, fn_callee_map))]
    return stats


def get_total_missings(
    fn_callee_map: dict[str, FunctionCalleeEntry],
    dynamic_calls: list[DynamicCallResolutions] | None = None,
) -> MissingStats:
    stats = MissingStats(unresolved_calls={})
    for fn in fn_callee_map.values():
        get_missings_fn_stats(fn, fn_callee_map, stats)
    if dynamic_calls:
        name_index = build_symbol_name_index(fn_callee_map)
        for dyn_entry in dynamic_calls:
            if not dyn_entry.caller:
                # for a dynamic call confic across many boards i.e.
                # it is intended only to warn if a caller is there
                # like including dynamic calls for 3 different MCUs
                # with different SDK/HALs with one config, warning
                # only on missing calls for functions in this MCUs build
                continue
            matched_callers = resolve_config_symbol_keys(
                dyn_entry.caller, fn_callee_map, name_index=name_index, warn_ambiguous=False
            )
            if not matched_callers:
                stats.missing_dynamic_callers.add(dyn_entry.caller)
    return stats


def collect_reachable_missing_stats(
    root: FunctionCalleeEntry,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    stats: MissingStats | None = None,
) -> MissingStats:
    stats = stats or MissingStats(unresolved_calls={})
    seen: set[int] = set()
    stack: list[FunctionCalleeEntry] = [root]
    while stack:
        current = stack.pop()
        current_id = id(current)
        if current_id in seen:
            continue
        seen.add(current_id)
        get_missings_fn_stats(current, fn_callee_map, stats)
        for call_edge in current.edges:
            if call_edge.targetname == GCC_INDIRECT_CALL_LABEL:
                continue
            callee_key = resolve_edge_target(call_edge, fn_callee_map)
            if callee_key is not None:
                callee_node = fn_callee_map[callee_key]
                if id(callee_node) not in seen:
                    stack.append(callee_node)
    return stats


def _deepest_call_tree_impl(
    f: FunctionCalleeEntry,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    active_stack: set[int],
    memo: dict[str, tuple[int, list[FunctionCalleeEntry]]],
) -> tuple[int, list[FunctionCalleeEntry], set[int]]:
    node_key = f.symbol_key or f.node.title or f.title
    if node_key in memo:
        cached_stack, cached_path = memo[node_key]
        return (cached_stack, list(cached_path), set())

    node_id = id(f)
    active_stack.add(node_id)
    best_stack = 0
    best_path: list[FunctionCalleeEntry] = []
    blocked_ancestors: set[int] = set()

    for call_edge in f.edges:
        if call_edge.targetname == GCC_INDIRECT_CALL_LABEL:
            continue
        callee_key = resolve_edge_target(call_edge, fn_callee_map)
        if callee_key is None:
            continue
        callee_node = fn_callee_map[callee_key]
        callee_id = id(callee_node)
        if callee_id in active_stack:
            blocked_ancestors.add(callee_id)
            continue
        cand_stack, cand_path, cand_blocked = _deepest_call_tree_impl(callee_node, fn_callee_map, active_stack, memo)
        blocked_ancestors.update(cand_blocked)
        if cand_stack > best_stack:
            best_stack = cand_stack
            best_path = cand_path

    active_stack.remove(node_id)
    blocked_ancestors.discard(node_id)

    stack_size = f.node.label.stack_size if isinstance(f.node.label.stack_size, int) else 0
    total_stack = best_stack + stack_size
    full_path = [f, *best_path]

    if not blocked_ancestors:
        memo[node_key] = (total_stack, list(full_path))

    return (total_stack, full_path, blocked_ancestors)


def deepest_call_tree(
    f: FunctionCalleeEntry,
    fn_callee_map: dict[str, FunctionCalleeEntry],
    stats: MissingStats | None = None,
    visited=None,
    memo: dict[str, tuple[int, list[FunctionCalleeEntry]]] | None = None,
) -> tuple[int, list[FunctionCalleeEntry]]:
    if stats is not None:
        collect_reachable_missing_stats(f, fn_callee_map, stats)
    if memo is None:
        memo = {}
    active_stack = {id(node) for node in (visited or ())}
    total_stack, full_path, _ = _deepest_call_tree_impl(f, fn_callee_map, active_stack, memo)
    return (total_stack, full_path)
