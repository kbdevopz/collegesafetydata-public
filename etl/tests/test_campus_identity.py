"""Unit tests for etl/campus_identity.py normalization and matching rules."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ETL_DIR = Path(__file__).resolve().parent.parent
if str(ETL_DIR) not in sys.path:
    sys.path.insert(0, str(ETL_DIR))

import campus_identity as ci  # noqa: E402


class TestCampusIdentity(unittest.TestCase):
    def test_clean_text_collapses_whitespace_and_handles_none(self) -> None:
        self.assertEqual(ci.clean_text(None), "")
        self.assertEqual(ci.clean_text(float("nan")), "")
        self.assertEqual(ci.clean_text("  Main\u00a0  Campus \t "), "Main Campus")

    def test_clean_text_repairs_utf8_mojibake(self) -> None:
        mojibake = "Universidad Interamericana de Puerto Rico-San Germán".encode("utf-8").decode("cp1252")
        self.assertGreater(ci.text_problems(mojibake), 0)
        fixed = ci.clean_text(mojibake)
        self.assertEqual(fixed, "Universidad Interamericana de Puerto Rico-San Germán")
        self.assertEqual(ci.text_problems(fixed), 0)

    def test_norm_and_tokens(self) -> None:
        self.assertEqual(ci.norm("Texas A&M University–College Station"), "texas a and m university college station")
        self.assertEqual(ci.norm("San José State"), "san jose state")
        self.assertEqual(ci.name_tokens("The University of Michigan - Main Campus"), {"michigan"})
        self.assertEqual(ci.distinctive_tokens("Coastal Alabama Community College"), {"coastal", "alabama"})

    def test_norm_address_and_same_address(self) -> None:
        self.assertEqual(ci.norm_address("100 North Main Street, Suite 200"), "100 n main st ste 200")
        self.assertEqual(ci.norm_address("P.O. Box 1234"), "")
        self.assertEqual(ci.norm_address("PO Box 55"), "")
        self.assertTrue(ci.same_address(
            ci.norm_address("1975 Avenue C"),
            ci.norm_address("1975 Ave C"),
        ))
        self.assertFalse(ci.same_address(
            ci.norm_address("1975 Avenue C"),
            ci.norm_address("1976 Avenue C"),
        ))
        self.assertFalse(ci.same_address("", "100 main st"))

    def test_campus_label(self) -> None:
        self.assertIsNone(ci.campus_label("University of Example", "Main Campus"))
        self.assertIsNone(ci.campus_label("University of Example", "University of Example"))
        self.assertEqual(
            ci.campus_label("Pennsylvania State University", "University Park"),
            "University Park",
        )

    def test_split_alias(self) -> None:
        self.assertEqual(ci.split_alias("UCLA | Univ of Calif Los Angeles"), ["UCLA", "Univ of Calif Los Angeles"])
        self.assertEqual(ci.split_alias(""), [])


if __name__ == "__main__":
    unittest.main()
