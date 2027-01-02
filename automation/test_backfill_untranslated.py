import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import backfill_untranslated as BU
import backfill_untranslated_agy as BUA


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

    def test_movie_nfo_and_batched_mode(self):
        class FakeBatchTranslator:
            def __init__(self):
                self.batches = []

            def translate_batch(self, items):
                self.batches.append(items)
                return {k: f"中文：{v}\r\n第二行" for k, v in items}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "m1", "year": "2027", "path": "movie",
                 "title": "Movie Title", "plot": "Movie Plot",
                 "untranslated": ["title", "plot"]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            movie_dir = root / "movie"
            movie_dir.mkdir()
            (movie_dir / "movie.nfo").write_text(
                "<movie><title>Movie Title</title><plot>Movie Plot</plot></movie>",
                encoding="utf-8")
            tr = FakeBatchTranslator()
            stats = BUA.backfill_year_batched(
                root, tr, apply=True, include_episodes=False,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(stats["title_translated"], 1)
            self.assertEqual(stats["plot_translated"], 1)
            self.assertEqual(stats["nfo_updated"], 2)
            self.assertEqual(stats["total_remaining"], 0)
            nfo_text = (movie_dir / "movie.nfo").read_text(encoding="utf-8")
            self.assertIn("<title>中文：Movie Title\n第二行</title>", nfo_text)
            self.assertNotIn("\r", nfo_text)
            self.assertEqual(
                BUA.extract_json_object('```json\n{"a": "你好"}\n```'),
                {"a": "你好"})


class FakeAgy:
    def __init__(self, fail=()):
        self.calls = []
        self.notes = []
        self.disabled = False
        self.fail = set(fail)

    def translate_field(self, value):
        raw = str(value or "")
        self.calls.append(raw)
        if raw in self.fail:
            return raw, True
        return "中文：" + raw, False


class AgyAndFallbackTests(unittest.TestCase):
    def test_agy_translator_caches_and_disables_after_cli_failure(self):
        ok = SimpleNamespace(stdout="中文译文")
        with patch("backfill_untranslated.subprocess.run", return_value=ok) as run:
            translator = BU.AgyTranslator("cheap-model", 5)
            self.assertEqual(translator.translate_field("Hello"), ("中文译文", False))
            self.assertEqual(translator.translate_field("Hello"), ("中文译文", False))
            self.assertEqual(run.call_count, 1)
        with patch("backfill_untranslated.subprocess.run",
                   side_effect=OSError("agy missing")) as run:
            translator = BU.AgyTranslator("cheap-model", 5)
            self.assertEqual(translator.translate_field("Hello"), ("Hello", True))
            self.assertTrue(translator.disabled)
            self.assertEqual(translator.translate_field("World"), ("World", True))
            self.assertEqual(run.call_count, 1)
            self.assertTrue(any("agy" in note for note in translator.notes))

    def test_agy_translator_rejects_non_chinese_output(self):
        bad = SimpleNamespace(stdout="still English")
        with patch("backfill_untranslated.subprocess.run", return_value=bad):
            translator = BU.AgyTranslator("cheap-model", 5)
            self.assertEqual(translator.translate_field("Hello"), ("Hello", True))
            self.assertTrue(translator.notes)

    def test_upstream_429_disables_primary_then_uses_agy_and_protects_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [{
                "id": "w1", "year": "2024", "path": "w1",
                "title": "English title", "plot": "English plot",
                "untranslated": ["title", "plot"],
                "seasons": [{"season": 1, "episodes": [{
                    "ep": 1, "name": "Episode name", "plot": "bad",
                    "untranslated": ["name", "plot"]}]}],
            }]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog, ensure_ascii=False).encode(), mtime=0))
            work = root / "w1"
            (work / "Season 01").mkdir(parents=True)
            (work / "tvshow.nfo").write_text(
                "<tvshow><title>English title</title><plot>English plot</plot></tvshow>",
                encoding="utf-8")
            (work / "Season 01" / "W - S01E01.nfo").write_text(
                "<episodedetails><title>Episode name</title><plot>bad</plot></episodedetails>",
                encoding="utf-8")
            with patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "model",
                    "AI_API_BASE": "https://ai.example/v1"}):
                api = BU.SB.API()
                agy = FakeAgy(fail=("bad",))
                translator = BU.FallbackTranslator(primary=api, fallback=agy)
                with patch.object(api, "request",
                                  side_effect=RuntimeError("upstream HTTP 429")) as request:
                    stats = BU.backfill_year(root, translator, apply=True,
                                             include_episodes=True, merged=True)
            self.assertEqual(request.call_count, 1)
            self.assertTrue(translator.primary_disabled)
            self.assertEqual(translator.fallback_used, 3)
            self.assertEqual(agy.calls, ["English title", "English plot",
                                         "Episode name", "bad"])
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            work_data = updated["works"][0]
            self.assertEqual(work_data["title"], "中文：English title")
            self.assertEqual(work_data["plot"], "中文：English plot")
            self.assertNotIn("untranslated", work_data)
            episode = work_data["seasons"][0]["episodes"][0]
            self.assertEqual(episode["name"], "中文：Episode name")
            self.assertEqual(episode["plot"], "bad")
            self.assertEqual(episode["untranslated"], ["plot"])
            self.assertEqual(stats["title_translated"], 1)
            self.assertEqual(stats["plot_translated"], 1)
            self.assertEqual(stats["ep_translated"], 1)
            self.assertTrue(any("429" in note for note in translator.notes))
            self.assertIn("中文：English title", (work / "tvshow.nfo").read_text(encoding="utf-8"))
            ep_nfo = (work / "Season 01" / "W - S01E01.nfo").read_text(encoding="utf-8")
            self.assertIn("中文：Episode name", ep_nfo)
            self.assertIn("<plot>bad</plot>", ep_nfo)
            # Retry the remaining pending field once the fallback works again.
            retry = BU.FallbackTranslator(primary=None, fallback=FakeAgy())
            BU.backfill_year(root, retry, apply=True, include_episodes=True, merged=True)
            fixed = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            episode = fixed["works"][0]["seasons"][0]["episodes"][0]
            self.assertEqual(episode["plot"], "中文：bad")
            self.assertNotIn("untranslated", episode)
            idle = BU.FallbackTranslator(primary=None, fallback=FakeAgy())
            self.assertEqual(BU.backfill_year(root, idle, apply=True,
                                              include_episodes=True,
                                              merged=True)["selected_works"], [])


if __name__ == "__main__":
    unittest.main()
