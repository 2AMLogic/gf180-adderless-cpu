"""A missing wire or cell in a routed SDF must fail before simulation."""
from collections import Counter
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "flow"))
import routed_sim

SDF = """(DELAYFILE
 (CELL
  (CELLTYPE "adderless_core")
  (INSTANCE)
  (DELAY
   (ABSOLUTE
    (INTERCONNECT data_i[0] u/I (0.011::0.014) (0.008::0.012))
    (INTERCONNECT u/Z data_o[0] (0.0::0.0))
   )
  )
 )
 (CELL
  (CELLTYPE "buf")
  (INSTANCE u)
  (DELAY
   (ABSOLUTE
    (IOPATH I Z (1.00::1.00) (2.00::2.00))
   )
  )
 )
)
"""


def prepare(raw):
    return routed_sim.routed_sdf(
        raw, {"u": ("buf", Counter({("I", "Z", ""): 1}))},
        {"data_i[0]": "data_i_0", "data_o[0]": "data_o_0"},
        {("data_i_0", "u/I"), ("u/Z", "data_o_0")})


class RoutedSdfTests(unittest.TestCase):
    def test_spef_covers_every_loaded_driver(self):
        report = "Found 1 unannotated drivers.\n unused/Z\nFound 0 partially unannotated drivers.\n"
        ports = {"d[0]": "d_0"}
        wires = {("d_0", "u/I")}
        self.assertEqual(routed_sim.check_parasitics(report, ports, wires), 1)
        with self.assertRaisesRegex(ValueError, "connected driver"):
            routed_sim.check_parasitics(report.replace("unused/Z", "d[0]"), ports, wires)
        with self.assertRaisesRegex(ValueError, "partial SPEF"):
            routed_sim.check_parasitics(report.replace("0 partially", "1 partially"), ports, wires)

    def test_split_ports_keep_both_delays(self):
        sdf, _, wires = prepare(SDF)
        self.assertIn("(INTERCONNECT data_i_0 u/I (0.011::0.014) (0.008::0.012))", sdf)
        self.assertEqual(wires, {"total": 2, "non_zero": 1, "unclassified": 0})

    def test_incomplete_or_mismatched_annotation(self):
        missing = SDF.replace("    (INTERCONNECT u/Z data_o[0] (0.0::0.0))\n", "")
        for bad, message in [
            (missing, "missing routed wire"),
            (SDF.replace("u/I ", "u/B "), "unexpected or duplicate routed wire"),
            (SDF.replace("  (INSTANCE u)", "  (INSTANCE v)"), "unexpected or repeated SDF instance"),
            (SDF.replace("0.011::0.014", "0::0").replace("0.008::0.012", "0::0"),
             "no extracted nonzero"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                prepare(bad)


if __name__ == "__main__":
    unittest.main()
