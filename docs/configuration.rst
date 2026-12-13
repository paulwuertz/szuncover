Configuration
=============

``szuncover`` uses a JSON configuration file passed via ``--config_file`` to know which functions
act as RTOS thread entry points, their allocated stack sizes in bytes, and optional dynamic call targets.

Configuration Schema
--------------------

.. code-block:: json

   {
     "threads": [
       {
         "thread_entry_name": "bg_thread_main",
         "stack_size": 1024
       },
       {
         "thread_entry_name": "gs_usb_tx_thread",
         "stack_size": 1024
       },
       {
         "thread_entry_name": "log_process_thread_func",
         "stack_size": 768
       }
     ],
     "dynamic_calls": [
       {
         "caller": "work_queue_main",
         "callees": ["sensor_work_handler", "ble_notify_work_handler"]
       },
       {
         "caller": "unused_callback_dispatcher",
         "callees": [null]
       }
     ]
   }

``threads``
~~~~~~~~~~~

A list of thread objects to analyze:

* ``thread_entry_name`` (*string*): C/C++ symbol name of the thread entry function as emitted in GCC ``.ci``
  files (compiler suffixes such as ``.constprop.0`` or ``.isra.0`` are stripped automatically).
* ``stack_size`` (*integer*): Allocated stack size for the thread in bytes. If worst-case stack usage is
  ``>= stack_size``, the thread is marked as overflowing and ``szuncover`` exits with status ``1``.

``dynamic_calls``
~~~~~~~~~~~~~~~~~

Optional list mapping functions that perform indirect calls (function pointers, virtual dispatch, workqueue
handlers) to their possible runtime targets:

* ``caller`` (*string*): Name of the function performing an indirect call.
* ``callees`` (*list of string or null*): Candidate target function names. Setting an entry to ``null``
  documents that a callback pointer is intentionally unassigned (null pointer) and executes no callee.

Understanding Analysis Warnings
-------------------------------

Static callgraphs generated from individual translation units have inherent boundaries that ``szuncover``
reports explicitly at the end of every run:

* **Unresolved calls**: Indirect calls (``__indirect_call`` in GCC VCG output) whose runtime targets cannot
  be determined purely from compile-time direct call edges.
* **Missing stack sizes**: Functions referenced in call edges whose ``.ci`` definition was not part of the
  scanned build directory (for example precompiled C runtime, libc, or vendor SDK archives). Their own frame
  contribution defaults to ``0`` bytes while still being flagged in warnings.
* **Missing call matches**: Outgoing call edges targeting symbols that do not appear in any parsed ``.ci`` node.
* **Configured dynamic callers not found**: Functions listed as a ``caller`` in ``dynamic_calls`` that could
  not be found in any parsed ``.ci`` file.
