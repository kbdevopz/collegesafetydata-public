"""Unit tests for etl/rates.py math and methodology test vectors."""

from __future__ import annotations

import json
import sys
import unittest
from fractions import Fraction
from pathlib import Path

ETL_DIR = Path(__file__).resolve().parent.parent
if str(ETL_DIR) not in sys.path:
    sys.path.insert(0, str(ETL_DIR))

import rates  # noqa: E402

METADATA_PATH = ETL_DIR.parent / "frontend" / "public" / "data" / "metadata.json"


class TestRateMath(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.meta = json.loads(METADATA_PATH.read_text(encoding="utf-8"))
        cls.tv = cls.meta["rateRules"]["testVectors"]

    def test_ramp(self) -> None:
        self.assertEqual(rates.ramp(0), 1.0)
        self.assertEqual(rates.ramp(5), 1.0)
        self.assertEqual(rates.ramp(10), 1.0)
        self.assertAlmostEqual(rates.ramp(15), 1.5, places=12)
        self.assertEqual(rates.ramp(20), 2.0)
        self.assertEqual(rates.ramp(100), 2.0)

    def test_count_vectors(self) -> None:
        for vec in self.tv["counts"]:
            got_phi = round(rates.phi(vec["n"], vec["years"], vec["c"]), 6)
            self.assertEqual(got_phi, vec["phi"], msg=f"phi mismatch for {vec}")
            lo, hi = rates.count_interval(vec["n"], vec["years"], vec["c"])
            self.assertEqual(
                [rates.round4(lo), rates.round4(hi)],
                vec["interval"],
                msg=f"interval mismatch for {vec}",
            )

    def test_count_spread_vectors(self) -> None:
        for vec in self.tv["countsSpread"]:
            s2 = rates.sample_variance(vec["byYear"])
            self.assertAlmostEqual(float(s2), vec["s2"], places=5)
            got_phi, from_years = rates.window_phi(
                vec["n"], vec["years"], vec["c"], spread=s2
            )
            self.assertEqual(round(got_phi, 6), vec["phi"], msg=f"spread phi {vec}")
            self.assertEqual(
                "years" if from_years else "model",
                vec["phiFrom"],
                msg=f"phiFrom {vec}",
            )
            lo, hi = rates.count_interval(vec["n"], vec["years"], vec["c"], spread=s2)
            self.assertEqual(
                [rates.round4(lo), rates.round4(hi)],
                vec["interval"],
                msg=f"spread interval {vec}",
            )

    def test_rate_vectors(self) -> None:
        for vec in self.tv["rates"]:
            got_rate = rates.rate_value(vec["n"], vec["fteYears"])
            self.assertEqual(got_rate, vec["rate"], msg=f"rate mismatch for {vec}")
            lo_c, hi_c = rates.count_interval(vec["n"], 3, vec["c"])
            got_lo = rates.round2(lo_c / vec["fteYears"] * 10000)
            got_hi = rates.round2(hi_c / vec["fteYears"] * 10000)
            self.assertEqual(got_lo, vec["lo"], msg=f"lo mismatch for {vec}")
            self.assertEqual(got_hi, vec["hi"], msg=f"hi mismatch for {vec}")

    def test_critical_z_vectors(self) -> None:
        for k, expected in self.tv["criticalZ"].items():
            got = rates.round4(rates.critical_z(int(k)))
            self.assertEqual(got, expected, msg=f"critical_z({k})")

    def test_list_rank_ranges_without_spread(self) -> None:
        lv = self.tv["list"]
        self.assertEqual(round(rates.critical_z(len(lv["members"])), 6), lv["zc"])
        members = [(m["n"], m["fteYears"], m["position"]) for m in lv["members"]]
        got = rates.rank_ranges(members, lv["years"], lv["c"])
        expected = [(m["rankLo"], m["rankHi"]) for m in lv["members"]]
        self.assertEqual(got, expected)

    def test_list_rank_ranges_with_spread(self) -> None:
        lv = self.tv["listSpread"]
        members = [
            (m["n"], m["fteYears"], m["position"], rates.sample_variance(m["byYear"]))
            for m in lv["members"]
        ]
        got = rates.rank_ranges(members, lv["years"], lv["c"])
        expected = [(m["rankLo"], m["rankHi"]) for m in lv["members"]]
        self.assertEqual(got, expected)

    def test_half_up_and_verdict(self) -> None:
        self.assertEqual(rates.half_up(Fraction(1, 200), 2), 0.01)
        self.assertEqual(rates.half_up(Fraction(5, 1000), 2), 0.01)
        self.assertEqual(rates.half_up(Fraction(15, 1000), 2), 0.02)
        self.assertEqual(
            rates.verdict(139, 44830, 3, 0.354, Fraction(6, 10000)), "above"
        )
        self.assertEqual(
            rates.verdict(0, 50000, 3, 0.354, Fraction(10, 10000)), "below"
        )
        self.assertEqual(
            rates.verdict(20, 30000, 3, 0.354, Fraction(6, 10000)), "nd"
        )

    def test_percentile_linear_and_median(self) -> None:
        vals = [Fraction(1), Fraction(2), Fraction(3), Fraction(4)]
        self.assertEqual(rates.median([1, 3, 2]), 2.0)
        self.assertEqual(rates.median([1, 2, 3, 4]), 2.5)
        self.assertEqual(rates.percentile_linear(vals, 50), Fraction(5, 2))
        self.assertEqual(rates.percentile_linear(vals, 0), Fraction(1))
        self.assertEqual(rates.percentile_linear(vals, 100), Fraction(4))


if __name__ == "__main__":
    unittest.main()
