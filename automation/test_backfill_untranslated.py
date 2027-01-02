import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import backfill_untranslated as BU


class Translator:
    notes = []

    def __init__(self):
        self.calls = []

    def translate_field(self, value):
        self.calls.append(value)
        if value == "partial name":
            return "中文名", False
        return value, True


class TranslationBackfillTests(unittest.TestCase):
    def test_year_filter_and_partial_episode_translation_are_counted(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w23", "year": "2023", "path": "w23",
                 "plot": "outside-year-must-not-translate", "untranslated": ["plot"]},
                {"id": "w24", "year": "2024", "path": "w24", "seasons": [{
                    "season": 1, "episodes": [{"ep": 1, "name": "partial name",
                                                  "plot": "still pending",
                                                  "untranslated": ["name", "plot"]}]}]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            work = root / "w24"
            work.mkdir()
            (work / "Season 01").mkdir()
            (work / "Season 01" / "W - S01E01.nfo").write_text(
                "<episodedetails><title>partial name</title><plot>still pending</plot></episodedetails>",
                encoding="utf-8")
            api = Translator()
            stats = BU.backfill_year(root, api, apply=True, include_episodes=True,
                                     only_years={"2024"})
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual([w["id"] for w in updated["works"] if w.get("year") == "2024"], ["w24"])
            self.assertEqual(updated["works"][1]["seasons"][0]["episodes"][0]["name"], "中文名")
            self.assertEqual(updated["works"][1]["seasons"][0]["episodes"][0]["untranslated"], ["plot"])
            self.assertEqual(stats["ep_translated"], 1)
            self.assertEqual(stats["ep_remaining"], 1)
            self.assertEqual(stats["selected_works"][0]["year"], "2024")
            self.assertEqual(api.calls, ["partial name", "still pending"])
            self.assertNotIn("outside-year-must-not-translate", api.calls)


if __name__ == "__main__":
    unittest.main()
