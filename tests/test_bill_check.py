#!/usr/bin/env python
"""
Tests for tools/bill_check.py. They use the official XML kept in
tools/bill_check_data (no network).

Run:
    python -m unittest tests.test_bill_check -v
"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import tools.bill_check as bc  # noqa: E402
from tools.bill_check import Applier, Code, Instruction  # noqa: E402

BASE = bc.load_title35()
RESULTS = {k: bc.check_bill(k, BASE) for k in bc.BILLS}


def run_one(text, quotes=(), ctx="Section 315 of title 35, United States Code, is amended—", blocks=()):
    code = Code(BASE)
    ap = Applier(code, "t")
    ap.apply(Instruction("t", "x", ctx, text, list(quotes), list(blocks)))
    return code, ap.findings


class TestTitle35(unittest.TestCase):
    def test_loads_sections(self):
        self.assertIn("101", BASE)
        self.assertEqual([c.num for c in BASE["6"].children], ["a", "b", "c", "d"])
        self.assertEqual(BASE["315"].child("e").heading.rstrip(".— "), "Estoppel")

    def test_sentences_skip_usc_abbreviation(self):
        spans = bc.sentence_spans("See 35 U.S.C. 101. Then this. And that.")
        self.assertEqual(len(spans), 3)


class TestBillsApply(unittest.TestCase):
    def test_every_instruction_applies(self):
        for key, res in RESULTS.items():
            hard = [f for f in res.findings if f.status == "fail" and f.check in ("target", "strike", "redesignate", "parse")]
            self.assertEqual(hard, [], key)
            self.assertFalse([f for f in res.findings if f.check == "parse"], key)

    def test_pera_rewrites_101_and_adds_100k(self):
        code = RESULTS["pera-s"].code
        self.assertEqual(code.sections["101"].heading, "Patent eligibility")
        self.assertIsNotNone(code.resolve("101", ["b", "1", "B"]))
        self.assertTrue(code.resolve("100", ["k"]).text.startswith("The term useful means"))
        self.assertIn("a use, application, or method of manufacture", code.resolve("100", ["b"]).text)

    def test_prevail_redesignates_315(self):
        code = RESULTS["prevail-s"].code
        self.assertEqual([c.num for c in code.sections["315"].children], list("abcdefg"))
        self.assertEqual(code.resolve("315", ["f"]).heading, "Estoppel")
        self.assertIn("section 315(d)", code.resolve("316", ["a", "12"]).text)

    def test_prevail_strikes_317a_second_sentence(self):
        text = RESULTS["prevail-s"].code.resolve("317", ["a"]).text
        self.assertNotIn("315(e)", text)

    def test_prevail_42_headings(self):
        kids = RESULTS["prevail-s"].code.sections["42"].children
        self.assertEqual([(c.num, c.heading) for c in kids][:2],
                         [("a", "Fees for service by PTO"), ("b", "Innovation Promotion Fund")])
        self.assertEqual(kids[-1].heading, "Report")

    def test_restore_designates_283(self):
        sec = RESULTS["restore-s"].code.sections["283"]
        self.assertEqual([c.num for c in sec.children], ["a", "b"])
        self.assertTrue(sec.children[0].text.startswith("The several courts"))


class TestFindings(unittest.TestCase):
    def msgs(self, key, check=None):
        return [f.message for f in RESULTS[key].findings if check is None or f.check == check]

    def test_misnamed_board(self):
        names = " ".join(self.msgs("prevail-s", "name"))
        self.assertIn("318(e)", names)
        self.assertIn("328(e)", names)

    def test_pgr_copy_paste_caught(self):
        par = " ".join(self.msgs("prevail-s", "parallel"))
        self.assertIn("325(f)(1)(B)", par)
        self.assertIn("325(e)(1)(A)(ii)", par)

    def test_house_prevail_differences(self):
        diffs = " ".join(bc.companion_diff("prevail-s", "prevail-h"))
        self.assertIn("312(a)(5)", diffs)
        self.assertIn("328(f)(2)(B)", diffs)

    def test_bills_do_not_collide(self):
        self.assertFalse([f for f in bc.check_together(["pera-s", "prevail-s", "restore-s"]) if f.status == "fail"])

    def test_reading_file_loads_and_triages(self):
        reading = bc.load_reading()
        self.assertTrue(reading["findings"])
        tri = bc.triage(RESULTS["prevail-s"].findings, reading)
        self.assertTrue(any(f.status == "intended" for f in tri))
        still = [f.message for f in tri if f.status == "warn"]
        self.assertTrue(any("325(f)(1)(B)" in m for m in still))

    def test_report_renders(self):
        out = {"results": {k: RESULTS[k] for k in ("prevail-s",)}, "together_s": [], "together_h": [],
               "companions": {"prevail": []}}
        md = bc.report_markdown(out)
        self.assertIn("Findings from reading", md)
        self.assertIn("37 CFR 1.510", md)


class TestCatchesBrokenInstructions(unittest.TestCase):
    """Deliberately wrong instructions must be reported, not silently applied."""

    def statuses(self, findings):
        return [(f.status, f.check) for f in findings]

    def test_missing_words(self):
        _, fs = run_one("in subsection (b), by striking «no such words» and inserting «x»", ["no such words", "x"])
        self.assertIn(("fail", "strike"), self.statuses(fs))

    def test_missing_subsection(self):
        _, fs = run_one("in subsection (z), by striking «a» and inserting «x»", ["a", "x"])
        self.assertIn(("fail", "target"), self.statuses(fs))

    def test_redesignation_collision(self):
        _, fs = run_one("by redesignating subsections (b) and (c) as subsections (c) and (d), respectively;")
        self.assertIn(("fail", "redesignate"), self.statuses(fs))

    def test_ambiguous_words(self):
        _, fs = run_one("in subsection (a), by striking «the» and inserting «a»", ["the", "a"])
        self.assertIn(("warn", "strike"), self.statuses(fs))

    def test_missing_sentence(self):
        _, fs = run_one("by striking the sixth sentence.", ctx="Section 317(a) of title 35, United States Code, is amended—")
        self.assertIn(("fail", "target"), self.statuses(fs))

    def test_stale_reference_after_redesignation(self):
        """Renumbering 315(c)-(e) without fixing 316(a)(11) must be caught."""
        code = Code(BASE)
        before = bc._snapshot_refs(code)
        ap = Applier(code, "t")
        ap.apply(Instruction("t", "x", "Section 315 of title 35, United States Code, is amended—",
                             "by redesignating subsections (c), (d), and (e) as subsections (d), (e), and (f), respectively;", [], []))
        stale = bc.check_moved_targets(code, before, "t")
        cites = " ".join(f.message for f in stale)
        self.assertIn("316(a)(11)", cites)
        self.assertIn("317(a)", cites)


if __name__ == "__main__":
    unittest.main()
