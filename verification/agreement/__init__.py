"""The DR-0005 agreement suite (issue #68).

Every program in ``suite.json`` is assembled once, run in the simulator
(``sim/``) and on the RTL (``verification/test_agreement.py`` through
``rtl_bench.TraceBench``) with the same image, reset, IRQ schedule and bus
drivers, and the two traces are compared cycle by cycle (``compare.py``).
``traces.py`` reads and writes the committed trace files.
"""
