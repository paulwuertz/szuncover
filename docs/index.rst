szuncover Documentation
=======================

``szuncover`` estimates worst-case thread stack usage for C/C++ RTOS firmware compiled with GCC.
It parses the VCG callgraph files (``.ci``) emitted by GCC's ``-fcallgraph-info=su,da`` flags,
reconstructs per-thread call trees, and checks worst-case stack consumption against configured
thread stack budgets.

Key Features
------------

* **Static Thread Stack Analysis**: Traverses GCC ``.ci`` callgraphs from each configured RTOS thread
  entry point to find the deepest stack path and utilization percentage.
* **Firmware Build Diffs**: Compare stack usage across two firmware build directories (``--diff`` / ``--ref``)
  to spot stack regressions, resolved overflows, and per-function frame size changes.
* **Terminal & GitLab Markdown Reports**: Render framed Unicode CLI tables for local inspection or
  collapsible GitLab-flavored Markdown reports (``--md``) for merge request comments.
* **CI Overflow Gate**: Automatically exits with status code ``1`` when any configured thread's worst-case
  stack usage meets or exceeds its allocated stack size.
* **Missing Callgraph Diagnostics**: Highlights indirect function pointer calls, external library functions
  missing stack-usage metadata, and unmatched call edges.

Contents
--------

.. toctree::
   :maxdepth: 2
   :caption: User Guide

   usage
   configuration
   api

.. toctree::
   :maxdepth: 2
   :caption: Design Decision Records

   decisions/index
