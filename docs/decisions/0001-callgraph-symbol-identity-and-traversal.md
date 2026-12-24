# DDR-0001: Callgraph Symbol Identity, Data Model, and Traversal Accuracy

- **Status:** Implemented
- **Date:** 2026-12-24
- **Affected modules:** `szuncover/gcc_vcg_parser.py`, `szuncover/calltree.py`, `szuncover/report.py`, `szuncover/diff.py`, `szuncover/boardreport.py`

## Context

`szuncover` reconstructs worst-case RTOS thread stack usage from GCC VCG callgraph files (`.ci`) generated with `-fcallgraph-info=su,da`. Each `.ci` file represents a single translation unit (TU) and encodes:

- **File-local (`static`) functions** with a file-scoped node title (e.g., `"/app/driver_a.c:init"`) and an unqualified label name (`"init"`).
- **Global functions** with an assembler/mangled node title (e.g., `"k_sem_give"` or `"_ZN3Foo3barEi"`).
- **Compiler clones and split bodies** with dotted suffixes (e.g., `"foo.part.0"`, `"foo.constprop.0"`, `"foo.isra.0"`).
- **Edges** referencing source and target nodes by their exact `node.title` within that TU.

Currently, `szuncover` stores all parsed functions in a single flat dictionary `fn_callee_map: dict[str, FunctionCalleeEntry]` keyed by the stripped, unqualified function name (`label.function_name` with everything after the first `.` removed), flattens all edges across all `.ci` files into one list (discarding TU provenance), and mutates traversal results (`worst_stack_use`) directly on the shared `FunctionCalleeEntry` instances.

An audit of `szuncover/gcc_vcg_parser.py`, `szuncover/calltree.py`, `szuncover/report.py`, and `szuncover/diff.py` identified multiple edge cases and structural bugs where this model produces wrong call trees, inaccurate stack bounds, or missing diagnostics.

## Identified Issues

### 1. Name-Based Symbol Mapping & Collision Edge Cases

1. **Duplicate `static` functions across translation units**
   - `map_vcg_nodes_to_call_entries` (`szuncover/calltree.py`) keys `fn_callee_map` by `n.label.function_name`, discarding GCC's `<file>:<fn>` scoping in `n.title`.
   - When multiple `.c` files define a file-local function with the same name (e.g., `driver_a.c:init` and `driver_b.c:init`), whichever `.ci` file `os.walk` visits first wins `stack_size` and file/line metadata (non-deterministic), while later definitions are silently ignored (`else: pass`).
   - `add_fn_calls_to_entries` then strips `<file>:` via `normalize_fn_name` and appends outgoing edges from *all* colliding functions into the same `FunctionCalleeEntry.edges` list, creating phantom cross-module call paths, false stack overflows, fake recursion cycles, and cross-wired JSON `callers`/`callees` and diffs.

2. **Local (`static`) function colliding with a global function**
   - A file-local `static void reset(void)` (`title: "/app/foo.c:reset"`) and a global `void reset(void)` (`title: "reset"`) both normalize to `"reset"`, cross-wiring callers of the global symbol into the file-local function's callees and vice versa.

3. **Out-of-line copies of `static inline` header functions**
   - When GCC emits non-inlined copies of a header function (e.g., Zephyr `kernel.h` / `device.h` / `sys_slist_*` helpers) across multiple translation units, each TU produces `<tu_i.c>:fn` with the same header `label.file_name` but potentially different stack sizes and callees depending on per-TU optimization.
   - Collapsing them into one node drops differing stack sizes and appends duplicate outgoing edges once per TU, inflating edge counts and `unresolved_calls`.

4. **GCC compiler clones and split function bodies (`.part.N`, `.constprop.N`, `.isra.N`, `.cold`, `.lto_priv.N`)**
   - Stripping everything after the first `.` collapses distinct clones onto one node.
   - **Undercounted split functions (`foo -> foo.part.0`):** When GCC splits a body at `-Os`/`-O2`, `foo` calls `foo.part.0` so both frames coexist on the stack. Stripping `.part.0` turns that call into a self-loop `foo -> foo`, which `deepest_call_tree` skips (`if callee_node not in visited:`), dropping `foo.part.0`'s stack frame completely.
   - **Mismatched clone frame sizes:** If a smaller clone (`foo.constprop.0`) is parsed before a larger clone (`foo.isra.0`), the larger stack size is silently discarded while its callees are still merged in.

5. **Mismatch between `node.title` and `label.function_name` (C++ mangling/overloads, `__asm__` renames, aliases)**
   - Nodes are keyed by `label.function_name`, while GCC edges (`sourcename`/`targetname`) reference `node.title` (the assembler/mangled symbol name). Whenever the two diverge (C++ mangled symbols, `__asm__("...")`, `__attribute__((alias(...)))`), edges become unmatched.
   - C++ overloads share the same base name, and `fn_name.split(":", 1)` in `normalize_fn_name` corrupts C++ namespaces (`Foo::bar` becomes `":bar"`) as well as Windows drive-letter paths (`C:\src\a.c:fn` splits on `C:`).

6. **Weak symbols (`__weak`), unlinked archive objects, and multi-image build directories**
   - `find_files_with_extension("*.ci", build_dir)` ingests every `.ci` file recursively under `build_dir`.
   - Weak default stubs (e.g., CMSIS/HAL weak hooks) collide with strong overrides, merging dead edges and potentially keeping the weak stub's stack size.
   - Unlinked `.a` members, stale `.ci` files from non-pristine builds, and Zephyr sysbuild multi-image trees (e.g., `mcuboot/` + `app/`, `cpuapp` + `cpunet`) merge unrelated firmware images into a single symbol map.

### 2. Data Model, Parser, and Traversal Bugs

7. **0-byte stack frame functions silently dropped by `VCG_Parser` (falsy `0`)**
   - In `VCG_Parser.parse_vcg_label_attributes` (`szuncover/gcc_vcg_parser.py`), checking `if ... and line and column and file_name and stack_size and stack_qualifier:` treats `stack_size == 0` (common on ARM Cortex-M leaf/wrapper functions emitting `0 bytes (static)`) as falsy and returns an empty `VCG_Label()`.
   - This wipes out `function_name`, `file_name`, `line`, `column`, `stack_size`, and `stack_qualifier`, falsely marks the function as missing stack size, and causes `map_vcg_nodes_to_call_entries` to fall back to `n.title` (which for static `"/path/foo.c:leaf"` gets truncated by `.split(".")[0]` to `"/path/foo"`), severing call edges.
   - The same falsy trap affects `line == 0` and `column == 0` on compiler-generated artificial functions.
   - Additionally, `parse_vcg_graph` runs `line.replace("^node: { ", "")` using a regex anchor `^` in `str.replace`, leaving `"node: { "` unstripped.

8. **Shared mutable `worst_stack_use` cache on `FunctionCalleeEntry` corrupts call paths, stats, and cycles**
   - `deepest_call_tree` (`szuncover/calltree.py`) writes `f.worst_stack_use` onto the shared graph node and returns `(f.worst_stack_use, [])` on subsequent visits.
   - `reset_node_visits` only resets the unused `fn.visited` field and never clears `worst_stack_use`.
   - **Truncated call paths:** Any shared function in a DAG diamond or called by a second thread returns `[]` as its call path, cutting off `max_stack_call_path` (and JSON `call_stack`) so the listed frames no longer sum to `max_static_stack_size`.
   - **Missing per-thread stats:** Subsequent threads return before calling `get_missings_fn_stats`, silently reporting `0` unresolved calls and `0` missing stack sizes for shared Zephyr/library subtrees already traversed by an earlier thread.
   - **Cycle-polluted cache:** If a node `B` is first evaluated while an ancestor `A` is blocked in `visited` (`A -> B -> A`), `B.worst_stack_use` permanently caches a cycle-constrained lower bound; a later thread reaching `X -> B` (with `A` not in `visited`) reuses that stale value instead of traversing `B -> A -> ...`.

9. **Loss of Translation-Unit provenance and inconsistent node mutation**
   - `get_all_edges_from_vcg_graphs` flattens all edges and discards `VCG_Graph.title` (the TU source file), preventing C-linkage-aware local-then-global edge resolution.
   - `map_vcg_nodes_to_call_entries` mutates `fn_callee_map[fn_name].node.label = n.label` while retaining an earlier stub's `node.title`, leaving `node.title` and `node.label` out of sync. `FunctionCalleeEntry.node_declaration` and `node_definition` are never populated.

10. **Dynamic-call resolution & stack-qualifier blind spots**
    - Configuring any `dynamic_calls` entry for a caller suppresses *all* `__indirect_call` edges on that caller (`if e.targetname != GCC_INDIRECT_CALL_LABEL:`), even when the function has multiple distinct indirect call sites.
    - `existing_targets` deduplication in `_append_configured_dynamic_callees` compares raw `edge.targetname` strings (failing when one side has a `<file>:` prefix), and the `edge_label` attached to injected dynamic edges is taken from whichever edge appeared first for that caller (often a direct static call).
    - Unbounded dynamic stack frames (`stack_qualifier == "dynamic"`, e.g. `alloca`/VLAs) are parsed into `VCG_Label.stack_qualifier` but are not flagged in `MissingStats` or CLI/Markdown warnings.

## Proposed Design Direction

1. **Scoped Canonical Symbol Keys & Per-TU Edge Resolution**
   - Key `FunctionCalleeEntry` by canonical GCC identity rather than stripped `label.function_name`: preserve `<file>:<fn>` for file-local (`static`) symbols, preserve compiler clone suffixes (`.part.N`, `.constprop.N`, `.isra.N`, `.cold`) as distinct nodes, and preserve exact assembler/mangled `node.title` for global symbols.
   - Store display name (`label.function_name`), source file, line, linkage scope (`local` vs `global`), and translation unit (`VCG_Graph.title`) as explicit fields on `FunctionCalleeEntry`.
   - Resolve edges **per `VCG_Graph`**: match `sourcename` and `targetname` against nodes declared in the same TU first, then fall back to the global symbol table.
   - Maintain a secondary index (`by_name: dict[str, list[SymbolKey]]`) for user-facing lookups (`config.threads`, `config.dynamic_calls`), supporting optional `<file>:<fn>` disambiguation and warning when an unqualified config name matches multiple symbols.

2. **Immutable Callgraph Nodes & Traversal-Local State**
   - Remove mutable traversal state (`worst_stack_use`, unused `visited`) from `FunctionCalleeEntry`.
   - Compute `(worst_stack_use, worst_call_path, missing_stats)` in traversal-local state per thread: memoize `(bytes, path)` only for subtrees that did not encounter an active cycle ancestor, and run a dedicated per-thread reachability walk to compute accurate `MissingStats` without cross-thread leakage.

3. **Parser Correctness & Linker/Artifact Awareness**
   - Fix falsy checks in `VCG_Parser` (`is not None`) and strip `"node: { "` with `removeprefix`.
   - Surface unbounded `dynamic` stack qualifiers and ambiguous symbol matches in diagnostics, and consider optional ELF / `.map` cross-checking to exclude unlinked objects, weak overrides, and foreign sysbuild images.

## TODO List

### Parser Fixes (`szuncover/gcc_vcg_parser.py`)

- [x] Replace truthiness checks on `line`, `column`, and `stack_size` in `VCG_Parser.parse_vcg_label_attributes` with explicit `is not None` checks so `0 bytes (static)` and `:0:0` nodes parse cleanly instead of returning an empty `VCG_Label()`.
- [x] Replace broken `line.replace("^node: { ", "")` in `VCG_Parser.parse_vcg_graph` with `line.removeprefix("node: { ")`.
- [x] Add unit tests covering `0 bytes (static)` leaf functions, `:0:0` compiler-generated functions, C++ mangled names, and Windows drive-letter source paths.

### Traversal & Caching Fixes (`szuncover/calltree.py`, `szuncover/report.py`)

- [x] Remove mutable `worst_stack_use` and unused `visited` fields from `FunctionCalleeEntry` (and remove dead `reset_node_visits`), moving per-thread traversal results into traversal-local state.
- [x] Fix `deepest_call_tree` memoization to cache and return both `worst_stack_use` **and** `worst_call_path` so DAG diamonds and multi-thread shared callees never produce truncated `max_stack_call_path` / JSON `call_stack` entries.
- [x] Make memoization cycle-safe: do not permanently cache a node's worst stack use when its computation was constrained by hitting an active cycle ancestor in `visited`.
- [x] Collect per-thread `MissingStats` (`unresolved_calls`, `missing_calls`, `missing_stack_sizes`) via full per-thread reachability so Thread 2+ reports accurate missing diagnostics for shared functions.

### Symbol Identity & Callgraph Data Model Refactor (`szuncover/calltree.py`, `szuncover/report.py`, `szuncover/diff.py`, `szuncover/boardreport.py`)

- [x] Preserve `VCG_Graph.title` (translation unit) and stop flattening all edges before symbol resolution.
- [x] Key `FunctionCalleeEntry` by canonical scoped symbol identity (preserving `<file>:<fn>` for `static` symbols, exact mangled/assembler `node.title` for globals, and distinct nodes for `.part.N` / `.constprop.N` / `.isra.N` / `.cold` clones) instead of stripped bare `fn_name`.
- [x] Resolve edges per translation unit first (local symbols & clones within the same `.ci` graph), falling back to global symbol lookup across `.ci` files.
- [x] Keep `node.title` and `node.label` consistent when upgrading a declaration stub to a definition (or populate `node_declaration` / `node_definition` cleanly) instead of mutating only `node.label`.
- [x] Deduplicate identical edges emitted across out-of-line copies of `static inline` header functions while preserving per-TU stack sizes and call sites cleanly.
- [x] Fix `normalize_fn_name` / symbol parsing to avoid corrupting C++ `::` qualifiers and Windows drive-letter paths (`C:\...`), and make node/edge key normalization consistent between `map_vcg_nodes_to_call_entries` and `add_fn_calls_to_entries`.
- [x] Add a secondary name lookup index for `config.threads` and `config.dynamic_calls`, supporting `<file>:<fn>` qualification and logging warnings when an unqualified name matches multiple functions.
- [x] Update `diff.py` and JSON export (`report.py`) to match and diff functions by `(name, file)` / canonical key so duplicate `static` functions compare deterministically across builds.

### Dynamic Calls & Stack Diagnostics (`szuncover/calltree.py`, `szuncover/report.py`, `szuncover/diff.py`, `szuncover/boardreport.py`)

- [x] Avoid suppressing all `__indirect_call` edges on a caller when only a subset of its indirect call sites are resolved (or track indirect call-site counts / labels per edge).
- [x] Fix `_append_configured_dynamic_callees` duplicate detection to compare canonical/normalized targets rather than raw `edge.targetname`, and attach the actual `__indirect_call` edge label instead of the first arbitrary edge's label.
- [x] Track and report unbounded dynamic stack frames (`stack_qualifier == "dynamic"`, e.g. `alloca` / VLAs) in `MissingStats` and CLI/Markdown/JSON diagnostics.

### Build Directory & Linker Filtering (Future Enhancement)

- [x] Detect and warn on duplicate global definitions across `.ci` files (e.g., `__weak` defaults vs strong overrides, stale `.ci` files, or multi-image sysbuild directories).
- [x] Explore optional cross-checking against the linked `.elf` / `.map` file (when provided) to filter out unlinked archive objects, `--gc-sections` dead code, and overridden weak symbols.
