#!/usr/bin/env python3
"""Negative controls for tools/check_rtl.py (issue #66).

Each case runs the checker on a scratch copy of rtl/: the unchanged copy
passes; a copy with one forbidden construct injected into the core fails;
a copy with only permitted look-alikes passes.  Stdlib only.
"""

import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CHECK = REPO / "tools" / "check_rtl.py"


class CheckRtl(unittest.TestCase):
    def run_on(self, inject="", top_edit=None):
        with tempfile.TemporaryDirectory() as tmp:
            rtl = Path(tmp) / "rtl"
            shutil.copytree(REPO / "rtl", rtl)
            core = rtl / "adderless_core.v"
            text = core.read_text()
            head, sep, tail = text.rpartition("endmodule")
            core.write_text(head + inject + "\n" + sep + tail)
            if top_edit:
                top = rtl / "adderless_cpu.v"
                old = top.read_text()
                new = old.replace(*top_edit)
                self.assertNotEqual(old, new, "top edit did not apply")
                top.write_text(new)
            p = subprocess.run(
                [sys.executable, "-I", str(CHECK), "--rtl", str(rtl)],
                capture_output=True, text=True)
            return p.returncode, p.stdout

    def test_tree_passes(self):
        rc, out = self.run_on()
        self.assertEqual(rc, 0, out)

    def test_forbidden_constructs_fail(self):
        for snippet in (
                "wire [10:0] bad = pc + 11'd1;",
                "wire [7:0] bad = a - r0;",
                "wire bad = a < r0;",
                "wire bad = a > r0;",
                "wire bad = a <= r0;",
                "wire bad = a >= r0;",
                "always @* if (a <= r0) we = 1'b1;",
                "always @* we = (a <= r0);",
                "always @(posedge clk) z <= a <= r0;",
                "always @* we = z ? c : a <= r0;",
                "wire [3:0] bad = a[sp +: 4];",
                "wire [7:0] bad = a * r0;",
                "`define BAD(x, y) x + y"):
            with self.subTest(snippet=snippet):
                rc, out = self.run_on(snippet)
                self.assertEqual(rc, 1, out)
                self.assertIn("word-level operator", out)

    def test_permitted_constructs_pass(self):
        rc, out = self.run_on("""
            // a + b - c < d is only a comment
            reg [7:0] ok_q;
            wire [7:0] ok_w = (a << 1) | (a >> 2);
            always @(posedge clk) ok_q <= ok_w[7:0];
            always @(posedge clk) if (z) ok_q[3:0] <= a[7:4];
            always @(posedge clk) case (sp) 3'd0: ok_q <= a;
                default: {ok_q[7], ok_q[0]} <= 2'b00; endcase
        """)
        self.assertEqual(rc, 0, out)

    def test_extra_or_missing_port_fails(self):
        for edit in ((("output wire        halt",
                       "output wire        halt,\n    output wire dbg")),
                     ("    input  wire        irq,\n", ""),
                     ("output wire [10:0] prog_addr",
                      "output wire [11:0] prog_addr")):
            with self.subTest(edit=edit):
                rc, out = self.run_on(top_edit=edit)
                self.assertEqual(rc, 1, out)
                self.assertIn("port ", out)


if __name__ == "__main__":
    unittest.main()
