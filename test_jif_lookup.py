"""Offline tests: python3 -m unittest code/test_jif_lookup.py"""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import jif_lookup as jl  # noqa: E402


class TestDoi(unittest.TestCase):
    def test_variants(self):
        want = "10.1038/s41593-019-0510-4"
        for s in [want, "https://doi.org/10.1038/S41593-019-0510-4",
                  "http://dx.doi.org/10.1038/s41593-019-0510-4", "doi:10.1038/s41593-019-0510-4.",
                  "https://doi.org/10.1038%2Fs41593-019-0510-4", " 10.1038/s41593-019-0510-4) "]:
            self.assertEqual(jl.extract_doi(s), want, s)
        self.assertIsNone(jl.extract_doi("not a doi"))

    def test_links(self):
        want = "10.1093/braincomms/fcag344"
        for s in ["https://doi.org/10.1093/braincomms/fcag344",
                  "https://doi.org/10.1093/braincomms/fcag344?utm_source=x#sec1",
                  "doi.org/10.1093/braincomms/fcag344",
                  "<https://doi.org/10.1093/braincomms/fcag344>",
                  "https://academic.oup.com/braincomms/article/doi/10.1093/braincomms/fcag344/full"]:
            self.assertEqual(jl.extract_doi(s), want, s)
        self.assertEqual(jl.extract_doi("https://onlinelibrary.wiley.com/doi/10.1002/hbm.26000/abstract"),
                         "10.1002/hbm.26000")

    def test_bib_fields(self):
        msg = {"DOI": "10.1234/X", "author": [{"given": "Jan A.", "family": "Novak"},
                                              {"name": "Some Consortium"}],
               "volume": "8", "issue": "5", "article-number": "fcag344",
               "published-online": {"date-parts": [[2026, 3, 7]]}, "type": "journal-article"}
        meta = {"title": "A title.", "journal": "Brain Communications", "year": 2026}
        b = jl.bib_fields(msg, meta)
        self.assertEqual(b["authors"], "Novak, Jan A.; Some Consortium")
        self.assertEqual((b["n_authors"], b["published_date"]), (2, "2026-03-07"))
        self.assertEqual(b["citation"], "Novak J.A., Some Consortium. A title. Brain Communications. "
                                        "2026;8(5):fcag344. doi:10.1234/x")

    def test_input_csv(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "in.csv"
            p.write_text("Title;DOI link\nA;https://doi.org/10.1234/x\nB;10.5678/y\n")
            self.assertEqual(jl.read_input_csv(p, None), ["https://doi.org/10.1234/x", "10.5678/y"])
            p.write_text("10.1234/x\n10.5678/y\n")
            self.assertEqual(jl.read_input_csv(p, None), ["10.1234/x", "10.5678/y"])


class TestData(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = []
        for year, f in jl.export_files(jl.DEFAULT_DATA):
            cls.rows += jl.parse_export(f, year)
        cls.mismatches = jl.compute_ranks(cls.rows)

    def test_parsed(self):
        self.assertGreater(len(self.rows), 1000)
        self.assertFalse(any("Copyright" in r["journal"] for r in self.rows))

    def test_quartiles_reproduced(self):
        self.assertEqual(self.mismatches, 0)

    def test_percentile_decile(self):
        top = next(r for r in self.rows if r["category"] == "BIOLOGY" and r["rank"] == 1)
        self.assertEqual(top["decile"], "D1")
        self.assertAlmostEqual(top["percentile"], (top["n_in_category"] - 0.5)
                               / top["n_in_category"] * 100, places=2)

    def test_jif_parse(self):
        self.assertEqual(jl.parse_jif("<0.1"), 0.05)
        self.assertIsNone(jl.parse_jif("N/A"))


class TestLookup(unittest.TestCase):
    def setUp(self):
        rows = [{"jcr_year": 2024, "journal": "NEUROIMAGE", "abbreviation": "NEUROIMAGE",
                 "issn": "1053-8119", "eissn": "1095-9572", "category": "NEUROIMAGING",
                 "edition": "SCIE", "jif_raw": "5", "rank": "2", "n_in_category": "18",
                 "percentile": "91.67", "quartile": "Q1", "decile": "D2"},
                {"jcr_year": 2025, "journal": "NEUROIMAGE", "abbreviation": "NEUROIMAGE",
                 "issn": "1053-8119", "eissn": "1095-9572", "category": "NEUROIMAGING",
                 "edition": "SCIE", "jif_raw": "5.3", "rank": "2", "n_in_category": "18",
                 "percentile": "91.67", "quartile": "Q1", "decile": "D2"}]
        self.index = jl.JcrIndex(rows)

    def _run(self, msg):
        with mock.patch.object(jl, "fetch_crossref", return_value=msg), \
             mock.patch.object(jl.time, "sleep"):
            return jl.lookup_one("10.1234/x", self.index, {})

    def test_year_selection(self):
        self.assertEqual(self.index.pick_year(2024), (2024, "exact"))
        self.assertEqual(self.index.pick_year(2019), (2025, "latest_available"))
        self.assertEqual(self.index.pick_year(None), (2025, "latest_available"))

    def test_match_issn(self):
        out = self._run({"ISSN": ["1095-9572"], "container-title": ["x"],
                         "issued": {"date-parts": [[2024, 3]]}})
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["jif"], out[0]["jcr_year_used"], out[0]["status"]),
                         ("5", 2024, "ok"))

    def test_match_title_fallback(self):
        out = self._run({"container-title": ["NeuroImage"], "issued": {"date-parts": [[2026]]}})
        self.assertEqual((out[0]["jif"], out[0]["year_note"]), ("5.3", "latest_available"))

    def test_not_found(self):
        self.assertEqual(self._run(None)[0]["status"], "doi_not_found")
        self.assertEqual(self._run({"ISSN": ["0000-0000"]})[0]["status"], "journal_not_in_data")


    def test_best_row(self):
        rows = [{"status": "ok", "percentile": "81.36", "category": "NEUROSCIENCES"},
                {"status": "ok", "percentile": "91.67", "category": "NEUROIMAGING"}]
        best = jl.best_row(rows)
        self.assertEqual((best["category"], best["n_categories_matched"]), ("NEUROIMAGING", 2))
        miss = jl.best_row([{"status": "doi_not_found", "percentile": ""}])
        self.assertEqual((miss["status"], miss["n_categories_matched"]), ("doi_not_found", 0))

    def test_default_command(self):
        with mock.patch.object(jl, "lookup_one", return_value=[{**{k: "" for k in jl.OUTPUT_FIELDS},
                                                                "status": "ok"}]) as lo, \
             mock.patch.object(jl, "load_pooled", return_value=[]), \
             mock.patch("builtins.print"):
            jl.main(["10.1234/x"])
            jl.main(["--best", "10.1234/x"])
        self.assertEqual(lo.call_count, 2)


if __name__ == "__main__":
    unittest.main()
