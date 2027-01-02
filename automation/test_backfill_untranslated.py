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

    def test_legacy_backfill_year_writes_movie_nfo(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "m2", "year": "2027", "path": "movie2",
                 "title": "partial name", "plot": "still pending",
                 "untranslated": ["title", "plot"]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            movie_dir = root / "movie2"
            movie_dir.mkdir()
            (movie_dir / "movie.nfo").write_text(
                "<movie><title>partial name</title><plot>still pending</plot></movie>",
                encoding="utf-8")
            api = Translator()
            stats = BU.backfill_year(root, api, apply=True, include_episodes=False)
            self.assertEqual(stats["title_translated"], 1)
            self.assertEqual(stats["plot_remaining"], 1)
            self.assertEqual(stats["nfo_updated"], 1)
            nfo_text = (movie_dir / "movie.nfo").read_text(encoding="utf-8")
            self.assertIn("<title>中文名</title>", nfo_text)
            self.assertIn("<plot>still pending</plot>", nfo_text)

    def test_batched_episode_key_maps_name_to_title_and_no_episodes_remaining(self):
        class EpisodeBatchTranslator:
            def __init__(self):
                self.notes = []
                self.disabled = False

            def translate_batch(self, items):
                return {k: ("第一集标题" if k.endswith(":name") else "第一集简介") for k, _ in items}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w1", "year": "2022", "path": "w1",
                 "title": "Work Title", "untranslated": ["title"],
                 "seasons": [{"season": 1, "episodes": [
                     {"ep": 1, "name": "Ep 1", "plot": "Ep 1 Plot",
                      "untranslated": ["name", "plot"]},
                 ]}]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            ep_dir = root / "w1" / "Season 01"
            ep_dir.mkdir(parents=True)
            (root / "w1" / "tvshow.nfo").write_text(
                "<tv><title>Work Title</title></tv>", encoding="utf-8")
            ep_nfo = ep_dir / "W - S01E01.nfo"
            ep_nfo.write_text(
                "<episodedetails><title>Ep 1</title><plot>Ep 1 Plot</plot></episodedetails>",
                encoding="utf-8")

            # --no-episodes must exclude episode fields from total_remaining
            stats_no_ep = BUA.backfill_year_batched(
                root, EpisodeBatchTranslator(), apply=False, include_episodes=False,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(stats_no_ep["title_translated"], 1)
            self.assertEqual(stats_no_ep["ep_remaining"], 0)
            self.assertEqual(stats_no_ep["total_remaining"], 0)
            self.assertEqual(stats_no_ep["works_pending"], 0)

            # With episodes enabled, e: keys update name->title and plot->plot
            stats_ep = BUA.backfill_year_batched(
                root, EpisodeBatchTranslator(), apply=True, include_episodes=True,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(stats_ep["ep_name_translated"], 1)
            self.assertEqual(stats_ep["ep_plot_translated"], 1)
            self.assertEqual(stats_ep["ep_translated"], 2)
            self.assertEqual(stats_ep["total_remaining"], 0)
            ep_text = ep_nfo.read_text(encoding="utf-8")
            self.assertIn("<title>第一集标题</title>", ep_text)
            self.assertIn("<plot>第一集简介</plot>", ep_text)

    def test_batched_invalid_json_and_missing_key_fall_back_per_field(self):
        class FlakyTranslator:
            def __init__(self, batch_return):
                self.batch_return = batch_return
                self.notes = []
                self.disabled = False
                self.single_calls = []

            def translate_batch(self, items):
                return self.batch_return

            def translate_field(self, text):
                self.single_calls.append(text)
                return f"回退：{text}", False

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w1", "year": "2022", "path": "w1",
                 "title": "Title A", "plot": "Plot A",
                 "untranslated": ["title", "plot"]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            (root / "w1").mkdir()
            (root / "w1" / "tvshow.nfo").write_text(
                "<tv><title>Title A</title><plot>Plot A</plot></tv>", encoding="utf-8")

            # Case 1: invalid JSON (None) -> falls back to translate_field for every item
            tr_invalid = FlakyTranslator(None)
            stats_invalid = BUA.backfill_year_batched(
                root, tr_invalid, apply=False, include_episodes=False,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(tr_invalid.single_calls, ["Title A", "Plot A"])
            self.assertEqual(stats_invalid["batches_failed"], 1)
            self.assertEqual(stats_invalid["fallback_fields"], 2)
            self.assertEqual(stats_invalid["failed"], 0)
            self.assertEqual(stats_invalid["total_remaining"], 0)

            # Case 2: missing key -> keeps batch hit, falls back only for missing key
            tr_partial = FlakyTranslator({"w:0:title": "批次标题"})
            stats_partial = BUA.backfill_year_batched(
                root, tr_partial, apply=True, include_episodes=False,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(tr_partial.single_calls, ["Plot A"])
            self.assertEqual(stats_partial["fallback_fields"], 1)
            self.assertEqual(stats_partial["failed"], 0)
            self.assertEqual(stats_partial["total_remaining"], 0)
            nfo_text = (root / "w1" / "tvshow.nfo").read_text(encoding="utf-8")
            self.assertIn("<title>批次标题</title>", nfo_text)
            self.assertIn("<plot>回退：Plot A</plot>", nfo_text)

    def test_batched_cli_timeout_disables_and_records_note(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w1", "year": "2022", "path": "w1", "title": "First", "untranslated": ["title"]},
                {"id": "w2", "year": "2022", "path": "w2", "title": "Second", "untranslated": ["title"]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            with patch("backfill_untranslated_agy.subprocess.run",
                       side_effect=BUA.subprocess.TimeoutExpired("agy", 1)) as run:
                translator = BUA.AgyTranslator("cheap-model", 1)
                stats = BUA.backfill_year_batched(
                    root, translator, apply=True, include_episodes=False,
                    limit_works=0, batch_size=1, batch_chars=2000, max_batches=0)
                self.assertTrue(translator.disabled)
                self.assertEqual(run.call_count, 1)
                self.assertEqual(stats["works_total"], 2)
                self.assertEqual(stats["batches_done"], 1)
                self.assertEqual(stats["batches_failed"], 1)
                self.assertEqual(stats["failed"], 1)
                self.assertEqual(stats["total_remaining"], 2)
                self.assertTrue(any("TimeoutExpired" in note for note in stats["notes"]))

    def test_translate_batch_invalid_json_returns_none_writes_note_and_caches_valid(self):
        bad = SimpleNamespace(stdout="not json at all")
        with patch("backfill_untranslated_agy.subprocess.run", return_value=bad):
            tr = BUA.AgyTranslator("cheap-model", 5)
            self.assertIsNone(tr.translate_batch([("w:0:title", "Hello")]))
            self.assertFalse(tr.disabled)
            self.assertTrue(any("invalid JSON" in note for note in tr.notes))

        good = SimpleNamespace(stdout='{"w:0:title": "你好"}')
        with patch("backfill_untranslated_agy.subprocess.run", return_value=good) as run:
            tr = BUA.AgyTranslator("cheap-model", 5)
            self.assertEqual(tr.translate_batch([("w:0:title", "Hello")]), {"w:0:title": "你好"})
            self.assertEqual(tr._cache.get("Hello"), "你好")
            self.assertEqual(tr.translate_field("Hello"), ("你好", False))
            self.assertEqual(run.call_count, 1)

    def test_batched_non_chinese_output_falls_back_per_field(self):
        class NonChineseBatchTranslator:
            def __init__(self, batch_return):
                self.batch_return = batch_return
                self.notes = []
                self.disabled = False
                self.single_calls = []

            def translate_batch(self, items):
                return self.batch_return

            def translate_field(self, text):
                self.single_calls.append(text)
                return f"单条：{text}", False

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w1", "year": "2022", "path": "w1",
                 "title": "Title A", "plot": "Plot A",
                 "untranslated": ["title", "plot"]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            tr = NonChineseBatchTranslator({"w:0:title": "中文标题", "w:0:plot": "still English"})
            stats = BUA.backfill_year_batched(
                root, tr, apply=False, include_episodes=False,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(stats["works_total"], 1)
            self.assertEqual(tr.single_calls, ["Plot A"])
            self.assertEqual(stats["fallback_fields"], 1)
            self.assertEqual(stats["failed"], 0)
            self.assertEqual(stats["total_remaining"], 0)

    def test_ep_remaining_counts_fields_consistently_in_legacy_and_batched(self):
        class AlwaysPending:
            notes = []
            disabled = False

            def translate_field(self, text):
                return text, True

            def translate_batch(self, items):
                return {}

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            catalog = {"works": [
                {"id": "w1", "year": "2022", "path": "w1",
                 "seasons": [{"season": 1, "episodes": [
                     {"ep": 1, "name": "Ep 1", "plot": "Ep 1 Plot",
                      "untranslated": ["name", "plot"]},
                 ]}]},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog).encode(), mtime=0))
            legacy = BU.backfill_year(root, AlwaysPending(), apply=False, include_episodes=True)
            batched = BUA.backfill_year_batched(
                root, AlwaysPending(), apply=False, include_episodes=True,
                limit_works=0, batch_size=10, batch_chars=2000, max_batches=0)
            self.assertEqual(legacy["ep_remaining"], 2)
            self.assertEqual(batched["ep_remaining"], 2)
            self.assertEqual(batched["ep_name_remaining"], 1)
            self.assertEqual(batched["ep_plot_remaining"], 1)
            self.assertEqual(batched["total_remaining"], 2)

    def test_legacy_batch_size_rejects_max_batches_and_non_positive_batch_size(self):
        for bad_args in (
            ["--year", "2022", "--batch-size", "1", "--max-batches", "2"],
            ["--year", "2022", "--batch-size", "0"],
            ["--year", "2022", "--batch-size", "-1"],
            ["--year", "2022", "--batch-chars", "0"],
        ):
            with self.assertRaises(SystemExit) as ctx:
                BUA.main(bad_args)
            self.assertEqual(ctx.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
