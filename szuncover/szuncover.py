#!/usr/bin/env python

import argparse
import importlib.metadata
import logging
import os
import sys

from szuncover import boardreport, diff
from szuncover.calltree import (
    build_call_graph,
    get_all_edges_from_vcg_graphs,
    get_vcg_graphs_from_build_dir,
)
from szuncover.config import load_config
from szuncover.linker_filter import (
    LinkedSymbolInfo,
    filter_vcg_graphs_by_linked_symbols,
    parse_elf_function_symbols,
    parse_map_function_symbols,
)
from szuncover.report import (
    get_report,
    print_json_stack_size_report,
    print_markdown_stack_size_report,
    print_stack_size_report,
)

logger = logging.getLogger()
version = importlib.metadata.version("szuncover")


def parse_args():
    """Parse command line arguments"""
    argparser = argparse.ArgumentParser(
        description="Analyses C/C++ build output for code size, static variables, and stack usage.",
        allow_abbrev=False,
        formatter_class=argparse.RawTextHelpFormatter,
    )

    build_target_group = argparser.add_mutually_exclusive_group(required=True)
    build_target_group.add_argument(
        "--build_dir",
        help="Directory where the firmware is build and .ci files containing call and stack size information are searched",
    )
    build_target_group.add_argument(
        "--boardreport",
        help="Wildcard path with one '*' matching multiple board build directories (e.g. 'twister-out/*')",
    )
    argparser.add_argument(
        "--config_file",
        required=True,
        help="""Config file containing a list of threads and a list to resolve dynamic function calls.
    Example:
        {
            "threads": [
                { "thread_entry_name": "a", "stack_size": 128 },
                { "thread_entry_name": "b", "stack_size": 256 },
                { "thread_entry_name": "c", "stack_size": 1024 }
            ],
            "dynamic_calls": [
                { "caller": "a", "callees": [ "c" ] },
                { "caller": "b", "callees": [ null ] }
            ]
        }

    * if a functions dynamic callee is set to null it means i.e. a callback is set to a nullpointer so no call will be executed
    * if a a thread or dynamic call entry is not found in the functions a warning will be logged
    """,
    )
    argparser.add_argument("--debug", action="store_true", help="Print extra debugging information")
    argparser.add_argument(
        "--diff",
        "--ref",
        help="Directory to generate a second report to compare to the report from the current build_dir",
    )
    argparser.add_argument(
        "--markdown_output",
        "--md",
        action="store_true",
        help="Print info in gitlab flavor markdown",
    )
    argparser.add_argument(
        "--json_output",
        "--json",
        nargs="?",
        const="-",
        metavar="FILE",
        help="Export report as JSON matching schema.json with one tagged entry per build (writes to FILE if given, else stdout)",
    )
    argparser.add_argument(
        "--json_tag",
        help="Tag key (or prefix for --boardreport) in exported JSON report (defaults to build folder name / board name)",
    )
    argparser.add_argument(
        "--elf_file",
        help="Optional linked ELF binary used to filter out unlinked / --gc-sections dead functions and weak overrides",
    )
    argparser.add_argument(
        "--map_file",
        help="Optional GNU ld .map file used to filter out unlinked / --gc-sections dead functions and weak overrides",
    )
    argparser.add_argument("--version", action="version", version="%(prog)s " + version)

    return argparser.parse_args()


def _load_linked_symbol_info(elf_file: str | None = None, map_file: str | None = None) -> LinkedSymbolInfo | None:
    if not elf_file and not map_file:
        return None
    linked_info = LinkedSymbolInfo()
    if map_file:
        linked_info.merge(parse_map_function_symbols(map_file))
    if elf_file:
        linked_info.merge(parse_elf_function_symbols(elf_file))
    return linked_info


def get_report_and_fnmap_from_build_dir(
    build_dir,
    config,
    elf_file: str | None = None,
    map_file: str | None = None,
):
    vcg_graphs = get_vcg_graphs_from_build_dir(build_dir)
    linked_info = _load_linked_symbol_info(elf_file=elf_file, map_file=map_file)
    if linked_info is not None:
        vcg_graphs = filter_vcg_graphs_by_linked_symbols(vcg_graphs, linked_info)
    fn_callee_map = build_call_graph(vcg_graphs, config.dynamic_calls)
    edges = get_all_edges_from_vcg_graphs(vcg_graphs)
    report = get_report(fn_callee_map, config)
    return report, edges


def main():
    """Main function of log parser"""
    args = parse_args()

    if args.debug:
        logger.setLevel(logging.DEBUG)
    else:
        logger.setLevel(logging.INFO)
    logging.basicConfig(format="%(message)s")

    conf = load_config(args.config_file)
    if not conf:
        print("Config file exception, exiting...")
        sys.exit(1)

    if args.boardreport:
        if args.diff:
            logger.error("--diff cannot be combined with --boardreport")
            sys.exit(1)
        if args.json_output:
            output_path = None if args.json_output == "-" else args.json_output
            boardreport.print_json_stack_size_report(
                args.boardreport,
                conf,
                output_path=output_path,
                tag_prefix=args.json_tag,
            )
        elif args.markdown_output:
            boardreport.print_markdown_stack_size_report(args.boardreport, conf)
        else:
            boardreport.print_stack_size_report(args.boardreport, conf)
        return

    report, edges = get_report_and_fnmap_from_build_dir(
        args.build_dir, conf, elf_file=args.elf_file, map_file=args.map_file
    )
    if args.diff:
        ref_report, ref_edges = get_report_and_fnmap_from_build_dir(args.diff, conf)
        if args.json_output:
            tag = args.json_tag or os.path.basename(os.path.normpath(args.build_dir)) or "current"
            ref_tag = os.path.basename(os.path.normpath(args.diff)) or "ref"
            output_path = None if args.json_output == "-" else args.json_output
            diff.print_json_stack_size_report(
                report,
                ref_report,
                output_path=output_path,
                tag=tag,
                ref_tag=ref_tag,
            )
        elif args.markdown_output:
            diff.print_markdown_stack_size_report(report, ref_report, conf)
        else:
            diff.print_stack_size_report(report, ref_report, conf, edges, ref_edges)
    else:
        if args.json_output:
            tag = args.json_tag or os.path.basename(os.path.normpath(args.build_dir)) or "default"
            output_path = None if args.json_output == "-" else args.json_output
            print_json_stack_size_report(report, output_path=output_path, tag=tag)
        elif args.markdown_output:
            print_markdown_stack_size_report(report)
        else:
            print_stack_size_report(report, edges)


if __name__ == "__main__":
    main()
