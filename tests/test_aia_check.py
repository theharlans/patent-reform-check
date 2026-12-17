import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import aia_check as ac  # noqa: E402
import bill_check as bc  # noqa: E402


class TestAiaCheck(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = ac.run_all()

    def _cites(self, key, status=None):
        return {i.citation for i in self.out[key] if status is None or i.status == status}

    def test_title35_stale_references(self):
        fails = self._cites("title35", "fail")
        self.assertIn("35 U.S.C. 119(g)(1)", fails)    # cites repealed § 104
        self.assertIn("35 U.S.C. 203(b)", fails)       # cites missing § 202(b)(4)

    def test_title35_unit_labels(self):
        warns = self._cites("title35", "warn")
        self.assertEqual(warns, {"35 U.S.C. 202(a)", "35 U.S.C. 210(b)"})

    def test_no_pre_aia_words_left(self):
        warned = {i.message.split("'")[1] for i in self.out["terms"] if i.status == "warn"}
        self.assertEqual(warned, {"Commissioner of Patents"})
        ok = [i for i in self.out["terms"] if i.citation == "35 U.S.C. 6(a)"]
        self.assertEqual(ok[0].status, "ok")

    def test_cfr_transition_not_errors(self):
        tr = self._cites("cfr", "transition")
        for c in ("37 CFR 1.131(e)", "37 CFR 41.202(c)", "37 CFR 1.959"):
            self.assertIn(c, tr)
        self.assertFalse(any("102(g)" in i.message for i in self.out["cfr"] if i.status == "fail"))

    def test_cfr_errors(self):
        msgs = " ".join(i.message for i in self.out["cfr"] if i.status in ("fail", "warn"))
        self.assertIn("§ 1.304", msgs)
        self.assertIn("defines 'Board' 2 times", msgs)
        self.assertIn("§ 1.179 is reserved", msgs)

    def test_cfr_table_paragraphs_count(self):
        cfr = ac.load_cfr(["1"])
        self.assertIn("d", cfr["1.18"].top)          # (d) sits in a fee table
        self.assertIn("m", cfr["1.17"].top)          # after skipped (k), (l)
        self.assertIn("v", cfr["1.17"].top)          # letter v, not roman five

    def test_top_letters_roman(self):
        self.assertEqual(ac._top_letters(["(a) x", "(1) y", "(i) z", "(ii) w", "(b) v"]), {"a", "b"})
        self.assertEqual(ac._top_letters(["(a) x", "(b)-(d) [Reserved]", "(e) y"]), {"a", "b", "c", "d", "e"})

    def test_catches_planted_stale_reference(self):
        code = bc.Code(bc.load_title35())
        node = code.sections["101"]
        node.text += " See section 104(a) and section 102(z)."
        items, _ = ac.check_title35_refs(code)
        msgs = " ".join(i.message for i in items if i.citation == "35 U.S.C. 101")
        self.assertIn("104", msgs)
        self.assertIn("102(z)", msgs)

    def test_reading_and_report(self):
        self.assertGreaterEqual(len(self.out["reading"]), 5)
        md = ac.report_markdown(self.out)
        for h in ("## 1. Title 35", "## 3. 37 CFR", "kept alive by AIA § 3(n)", "## 4. Reading"):
            self.assertIn(h, md)


if __name__ == "__main__":
    unittest.main()
