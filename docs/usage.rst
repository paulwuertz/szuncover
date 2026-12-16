Installation & Usage
====================

Installation
------------

Install ``szuncover`` from PyPI:

.. code-block:: bash

   pip install szuncover

Or run directly from a source checkout using ``uv``:

.. code-block:: bash

   uv sync
   uv run -- szuncover --help

Compiling Firmware with Callgraph Info
--------------------------------------

``szuncover`` requires GCC ``.ci`` (VCG callgraph) files containing stack usage (``su``) and dynamic
allocation (``da``) markers. Enable ``-fcallgraph-info=su,da`` in your firmware build:

**CMake:**

.. code-block:: cmake

   target_compile_options(app PRIVATE -fcallgraph-info=su,da)

**Zephyr RTOS (prj.conf / CMakeLists.txt):**

.. code-block:: text

   - TODO need to open PR to add `su,da` annotations
   add CONFIG_CALLGRAPH_INFO=y to your KConfig or build with -DCONFIG_CALLGRAPH_INFO=y
   zephyr_compile_options(-fcallgraph-info=su,da)

After building, GCC writes a ``.ci`` file alongside each compiled object file inside your build directory.

Single-Build Stack Analysis
---------------------------

Run ``szuncover`` against a firmware build directory and thread configuration file:

.. code-block:: bash

   szuncover --build_dir ./build --config_file config.json

Example terminal output:

.. code-block:: text

   ┌──────────────────────────────┬─────────┬─────────┬─────────┬──────────────────────┐
   │ Thread                       │ Max Use │    Size │   Use % │ Usage                │
   ├──────────────────────────────┼─────────┼─────────┼─────────┼──────────────────────┤
   │ bg_thread_main               │     696 │    1024 │   68.0% │ █████████████------- │
   │ gs_usb_tx_thread             │     704 │    1024 │   68.8% │ █████████████------- │
   │ gs_usb_rx_thread             │     616 │    1024 │   60.2% │ ████████████-------- │
   │ log_process_thread_func      │     264 │     768 │   34.4% │ ██████-------------- │
   └──────────────────────────────┴─────────┴─────────┴─────────┴──────────────────────┘

Comparing Two Firmware Builds
-----------------------------

Pass ``--diff`` (or ``--ref``) pointing to a baseline build directory to compare stack usage deltas
between the reference build and ``--build_dir``:

.. code-block:: bash

   szuncover --build_dir ./build-pr --ref ./build-main --config_file config.json

Example terminal diff output:

.. code-block:: text

   ┌──────────────────────────────┬─────────┬─────────┬─────────┬─────────┬─────────┬─────────┬──────────────────────┐
   │ Thread                       │     Ref │ Current │    Diff │    Size │   Use % │  Diff % │ Usage                │
   ├──────────────────────────────┼─────────┼─────────┼─────────┼─────────┼─────────┼─────────┼──────────────────────┤
   │ thread_a                     │      80 │     112 │     +32 │     256 │   43.8% │  +12.5% │ ████████------------ │
   │ thread_b                     │      80 │      48 │     -32 │     128 │   37.5% │  -25.0% │ ███████------------- │
   │ added_fn                     │     N/A │      24 │     new │      64 │   37.5% │     new │ ███████------------- │
   │ removed_fn                   │      16 │     N/A │ removed │      64 │     N/A │ removed │ -------------------- │
   └──────────────────────────────┴─────────┴─────────┴─────────┴─────────┴─────────┴─────────┴──────────────────────┘

Multi-Board Reports
-------------------

Pass ``--boardreport`` with a quoted path containing a single ``*`` wildcard to analyze multiple board
builds at once (for example Zephyr ``twister-out/*`` or ``builds/*/zephyr``). Each expanded folder at the
``*`` position is treated as a board build named after that folder:

.. code-block:: bash

   szuncover --boardreport "./twister-out/*" --config_file config.json --md > board_report.md

In Markdown mode, each configured thread is rendered in its own table with one row per board showing stack
usage and missing callgraph stats.

Markdown Reports for CI
-----------------------

Add ``--markdown_output`` (or ``--md``) to emit GitLab-flavored Markdown with collapsible calltrees,
changed function tables, and missing callgraph diagnostics:

.. code-block:: bash

   szuncover --build_dir ./build --config_file config.json --md > stack_report.md
   szuncover --build_dir ./build-pr --ref ./build-main --config_file config.json --md > stack_diff.md

Command-Line Options
--------------------

``--build_dir <DIR>``
   *(Required)* Firmware build directory searched recursively for ``*.ci`` callgraph files.

``--config_file <FILE>``
   *(Required)* Path to the JSON configuration file listing threads and dynamic call resolutions.

``--diff <DIR>``, ``--ref <DIR>``
   Reference firmware build directory used as the baseline when generating a stack usage diff report.

``--markdown_output``, ``--md``
   Print the report in GitLab-flavored Markdown instead of the terminal table format.

``--json_output [FILE]``, ``--json [FILE]``
   Export a simple, diff, or multi-board report as JSON conforming to ``szuncover/schema.json``, with a
   separate top-level tagged entry for each build (writes to ``FILE`` when provided, otherwise prints JSON
   to stdout).

``--json_tag <TAG>``
   Top-level tag key (or prefix when combined with ``--boardreport``) in the exported JSON report (defaults
   to the build folder name or board name).

``--debug``
   Enable verbose debug logging (such as unmatched VCG edges).

``--version``
   Print the installed ``szuncover`` version and exit.

Exit Codes
----------

* ``0``: Analysis completed and all configured threads are below their stack size limits.
* ``1``: Configuration file failed to load, or at least one thread's worst-case stack usage is greater than
  or equal to its configured ``stack_size`` in the current build.
