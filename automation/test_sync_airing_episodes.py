import datetime as dt
import gzip
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import sync_airing_episodes as SA

TODAY = "2026-12-26"
PATH = "动漫/2026年-秋季番/示例番 (2026)"


def tmdb_page(rows):
    parts = ["<html>"]
    for ep, aired, name in rows:
        parts.append(
            f'<div class="card" data-episode-number="{ep}">'
            f'<div class="episode_title"><h3><a>{name}</a></h3></div>'
            f'<div class="overview"><p>简介{ep}</p></div>'
            f'<span class="date">{aired}</span></div>')
    parts.append("</html>")
    return "".join(parts).encode("utf-8")


def make_work(episodes, season=1, **extra):
    work = {"id": "w1", "title": "示例番", "year": "2026", "path": PATH,
            "tmdb": "123", "episodes": len(episodes),
            "seasons": [{"season": season, "episodes": episodes}]}
    work.update(extra)
    return work


class AiringEpisodeTests(unittest.TestCase):
    def test_latest_empty_skips_when_no_existing_episodes(self):
        work = make_work([], tmdb="123")
        with patch.object(SA, "_http", return_value=tmdb_page([
                (1, "2020-01-01", "一"), (2, "2020-01-08", "二")])):
            self.assertEqual(SA._tmdb_new(work, TODAY), [])
            self.assertEqual(SA.sync_work(work, TODAY), 0)
        self.assertEqual(work["seasons"][0]["episodes"], [])

    def test_latest_empty_uses_episode_number_diff(self):
        # Existing episodes carry no air dates; diff by episode number only.
        work = make_work([{"ep": 1, "name": "一", "aired": ""},
                          {"ep": 2, "name": "二", "aired": ""}])
        with patch.object(SA, "_http", return_value=tmdb_page([
                (1, "2020-01-01", "一"), (2, "2020-01-08", "二"),
                (3, "2020-01-15", "三")])):
            new = SA._tmdb_new(work, TODAY)
        self.assertEqual([e["ep"] for e in new], [3])

    def test_latest_filters_by_air_date_and_episode_number(self):
        work = make_work([{"ep": 1, "name": "一", "aired": "2020-01-01"}])
        with patch.object(SA, "_http", return_value=tmdb_page([
                (1, "2020-01-01", "一"), (2, "2020-01-08", "二"),
                (3, "2030-01-01", "未来")])):
            new = SA._tmdb_new(work, TODAY)
        self.assertEqual([e["ep"] for e in new], [2])

    def test_season_prefers_first_season_over_season_number(self):
        work = make_work([{"ep": 1, "aired": "2020-01-01"}], season=7, season_number=1)
        urls = []

        def fake(url, timeout=25):
            urls.append(url)
            if "/season/7?" in url:
                return tmdb_page([(1, "2020-01-01", "一"), (2, "2020-01-08", "二")])
            return tmdb_page([(9, "2020-01-08", "错季")])

        with patch.object(SA, "_http", side_effect=fake):
            new = SA._tmdb_new(work, TODAY)
        self.assertEqual([e["ep"] for e in new], [2])
        self.assertEqual(len(urls), 1)
        self.assertIn("/season/7?", urls[0])

    def test_no_fallback_to_season_one(self):
        work = make_work([{"ep": 1, "aired": "2020-01-01"}], season=7, season_number=1)
        urls = []

        def fake(url, timeout=25):
            urls.append(url)
            if "/season/1?" in url:
                return tmdb_page([(2, "2020-01-08", "错季")])
            return tmdb_page([])

        with patch.object(SA, "_http", side_effect=fake):
            self.assertEqual(SA._tmdb_new(work, TODAY), [])
        self.assertEqual(len(urls), 1)
        self.assertIn("/season/7?", urls[0])

    def test_bangumi_reuses_state_subject_id_without_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "automation").mkdir()
            (root / "automation" / "bangumi-state.json").write_text(json.dumps({
                "subjects": {"12345": {"work_id": "w1"}}}), encoding="utf-8")
            work = {"id": "w1", "title": "示例番 第二季", "year": "2026", "path": PATH,
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": 1, "aired": "2020-01-01"}]}]}
            calls = []

            def fake(url, timeout=25):
                calls.append(url)
                if "search/subject" in url:
                    raise AssertionError("should not search when mapping exists")
                if "v0/episodes?subject_id=12345" in url:
                    return json.dumps({"data": [
                        {"sort": 1, "airdate": "2020-01-01", "name": "一"},
                        {"sort": 2, "airdate": "2020-01-08", "name": "二"}]}).encode()
                raise AssertionError(url)

            with patch.object(SA, "_http", side_effect=fake):
                new = SA._bangumi_new(work, TODAY, root=root)
            self.assertEqual([e["ep"] for e in new], [2])
            self.assertTrue(all("subject_id=12345" in u for u in calls))

    def test_bangumi_prefers_season_episode_over_cumulative_sort(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "automation").mkdir()
            (root / "automation" / "bangumi-state.json").write_text(json.dumps({
                "subjects": {"12345": {"work_id": "w1"}}}), encoding="utf-8")
            work = {"id": "w1", "title": "示例番 第二季", "year": "2026", "path": PATH,
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": i, "aired": f"2020-01-{i:02d}"} for i in range(1, 12)]}]}

            def fake(url, timeout=25):
                return json.dumps({"data": [
                    {"ep": i, "sort": 25 + i, "airdate": f"2020-01-{i:02d}", "name": f"第{i}集"}
                    for i in range(1, 12)
                ] + [{"ep": 12, "sort": 37, "airdate": "2020-01-12",
                      "name": "第十二集"}]}).encode()

            with patch.object(SA, "_http", side_effect=fake):
                new = SA._bangumi_new(work, TODAY, root=root)
            self.assertEqual([e["ep"] for e in new], [12])

    def test_bangumi_converts_missing_ep_from_cumulative_sort(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "automation").mkdir()
            (root / "automation" / "bangumi-state.json").write_text(json.dumps({
                "subjects": {"12345": {"work_id": "w1"}}}), encoding="utf-8")
            work = {"id": "w1", "title": "示例番 第二季", "year": "2026", "path": PATH,
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": i, "aired": f"2020-01-{i:02d}"} for i in range(1, 12)]}]}

            def fake(url, timeout=25):
                rows = [{"ep": i, "sort": 25 + i, "airdate": f"2020-01-{i:02d}",
                         "name": f"第{i}集"} for i in range(1, 12)]
                rows.append({"sort": 37, "airdate": "2020-01-12", "name": "第十二集"})
                return json.dumps({"data": rows}).encode()

            with patch.object(SA, "_http", side_effect=fake):
                new = SA._bangumi_new(work, TODAY, root=root)
            self.assertEqual([e["ep"] for e in new], [12])

    def test_bangumi_reuses_tvshow_nfo_bangumiid(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / PATH
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>999</bangumiid></tv>", encoding="utf-8")
            work = {"id": "w1", "title": "示例番", "year": "2026", "path": PATH,
                    "seasons": [{"season": 1, "episodes": [
                        {"ep": 1, "aired": "2020-01-01"}]}]}
            calls = []

            def fake(url, timeout=25):
                calls.append(url)
                if "search/subject" in url:
                    raise AssertionError("should not search when tvshow.nfo has bangumiid")
                return json.dumps({"data": [
                    {"sort": 2, "airdate": "2020-01-08", "name": "二"}]}).encode()

            with patch.object(SA, "_http", side_effect=fake):
                new = SA._bangumi_new(work, TODAY, root=root)
            self.assertEqual([e["ep"] for e in new], [2])
            self.assertTrue(all("subject_id=999" in u for u in calls))

    def test_bangumi_title_search_validates_season(self):
        work = {"id": "w1", "title": "示例番 第二季", "year": "2026", "path": PATH,
                "seasons": [{"season": 2, "episodes": [{"ep": 1, "aired": "2020-01-01"}]}]}
        calls = []

        def fake(url, timeout=25):
            calls.append(url)
            if "search/subject" in url:
                return json.dumps({"list": [
                    {"id": 111, "name_cn": "示例番", "name": "S1", "air_date": "2025-01-01"},
                    {"id": 222, "name_cn": "示例番 第二季", "name": "S2", "air_date": "2026-01-01"},
                ]}).encode()
            if "subject_id=222" in url:
                return json.dumps({"data": [
                    {"sort": 2, "airdate": "2020-01-08", "name": "二"}]}).encode()
            raise AssertionError(url)

        with patch.object(SA, "_http", side_effect=fake):
            new = SA._bangumi_new(work, TODAY)
        self.assertEqual([e["ep"] for e in new], [2])
        self.assertTrue(any("subject_id=222" in u for u in calls))
        self.assertFalse(any("subject_id=111" in u for u in calls))

    def test_bangumi_title_search_rejects_wrong_season_only(self):
        work = {"id": "w1", "title": "示例番 第二季", "year": "2026", "path": PATH,
                "seasons": [{"season": 2, "episodes": [{"ep": 1, "aired": "2020-01-01"}]}]}
        calls = []

        def fake(url, timeout=25):
            calls.append(url)
            if "search/subject" in url:
                return json.dumps({"list": [
                    {"id": 111, "name_cn": "示例番", "name": "S1", "air_date": "2025-01-01"},
                ]}).encode()
            raise AssertionError("should not fetch episodes for wrong season")

        with patch.object(SA, "_http", side_effect=fake):
            self.assertEqual(SA._bangumi_new(work, TODAY), [])
        self.assertEqual(len(calls), 1)

    def test_sync_work_writes_placeholder_sidecars_and_does_not_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = make_work([{"ep": 1, "name": "一", "aired": "2020-01-01"}])
            tracked = {
                PATH + "/Season 01/示例番 - S01E01.strm",
                PATH + "/Season 01/示例番 - S01E01.nfo",
            }
            writes = {}
            with patch.object(SA, "_http", return_value=tmdb_page([
                    (1, "2020-01-01", "一"), (2, "2020-01-08", "二")])):
                n = SA.sync_work(work, TODAY, root=root, writes=writes, tracked=tracked)
            self.assertEqual(n, 1)
            stem = PATH + "/Season 01/示例番 - S01E02"
            self.assertIn(stem + ".nfo", writes)
            self.assertIn(stem + ".strm", writes)
            self.assertIn(b"/S01E02", writes[stem + ".strm"])
            self.assertIn(b"<episode>2</episode>", writes[stem + ".nfo"])
            self.assertNotIn(PATH + "/Season 01/示例番 - S01E01.strm", writes)
            self.assertEqual([e["ep"] for e in work["seasons"][0]["episodes"]], [1, 2])
            # Idempotent on the next run.
            with patch.object(SA, "_http", return_value=tmdb_page([
                    (1, "2020-01-01", "一"), (2, "2020-01-08", "二")])):
                self.assertEqual(SA.sync_work(work, TODAY, root=root, writes={}, tracked=tracked), 0)

    def test_sync_work_translates_new_episode_and_preserves_existing_chinese(self):
        work = make_work([{"ep": 1, "name": "已有中文", "plot": "现有简介", "aired": "2020-01-01"}])
        api = type("API", (), {"translate_field": lambda self, text: (
            {"日本語の話": "日文集名译文", "日本語のあらすじ": "日文简介译文"}.get(text, text), False)})()
        with patch.object(SA, "_tmdb_new", return_value=[{
                "ep": 2, "name": "日本語の話", "plot": "日本語のあらすじ", "aired": "2020-01-08"}]), \
                patch.object(SA, "_bangumi_new", return_value=[]):
            self.assertEqual(SA.sync_work(work, TODAY, api=api), 1)
        eps = work["seasons"][0]["episodes"]
        self.assertEqual(eps[0]["name"], "已有中文")
        self.assertEqual(eps[0]["plot"], "现有简介")
        self.assertEqual(eps[1]["name"], "日文集名译文")
        self.assertEqual(eps[1]["plot"], "日文简介译文")
        self.assertNotIn("untranslated", eps[1])

    def test_sync_work_marks_untranslated_fields_when_translation_fails(self):
        work = make_work([{"ep": 1, "name": "已有中文", "aired": "2020-01-01"}])

        class BrokenAPI:
            def translate_field(self, text):
                if text:
                    raise RuntimeError("translation unavailable")
                return "", False

        with patch.object(SA, "_tmdb_new", return_value=[{
                "ep": 2, "name": "日本語の話", "plot": "日本語のあらすじ", "aired": "2020-01-08"}]), \
                patch.object(SA, "_bangumi_new", return_value=[]):
            self.assertEqual(SA.sync_work(work, TODAY, api=BrokenAPI()), 1)
        ep = work["seasons"][0]["episodes"][1]
        self.assertEqual(ep["name"], "日本語の話")
        self.assertEqual(ep["plot"], "日本語のあらすじ")
        self.assertEqual(ep["untranslated"], ["name", "plot"])

    def test_sync_work_skips_tracked_strm_but_adds_missing_nfo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = make_work([{"ep": 1, "name": "一", "aired": "2020-01-01"}])
            tracked = {PATH + "/Season 01/示例番 - S01E02.strm"}
            writes = {}
            with patch.object(SA, "_http", return_value=tmdb_page([
                    (1, "2020-01-01", "一"), (2, "2020-01-08", "二")])):
                n = SA.sync_work(work, TODAY, root=root, writes=writes, tracked=tracked)
            self.assertEqual(n, 1)
            self.assertNotIn(PATH + "/Season 01/示例番 - S01E02.strm", writes)
            self.assertIn(PATH + "/Season 01/示例番 - S01E02.nfo", writes)

    def test_main_writes_nul_separated_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = make_work([{"ep": 1, "name": "一", "aired": "2020-01-01"}])
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps({"count": 1, "works": [work]}, ensure_ascii=False).encode()))
            (root / "airing.json").write_text(json.dumps({"works": [{"id": "w1"}]}), encoding="utf-8")
            paths_file = root / "paths.bin"
            with patch.object(SA, "_http", return_value=tmdb_page([
                    (1, "2020-01-01", "一"), (2, "2020-01-08", "二")])), \
                    patch.object(sys, "argv", [
                        "sync_airing_episodes.py", "--root", str(root),
                        "--apply", "--paths-file", str(paths_file)]):
                SA.main()
            raw = paths_file.read_bytes()
            self.assertNotIn(b"\n", raw)
            self.assertTrue(raw.endswith(b"\0"))
            parts = [p.decode() for p in raw.split(b"\0") if p]
            self.assertIn("catalog.json.gz", parts)
            self.assertIn(PATH + "/Season 01/示例番 - S01E02.nfo", parts)
            self.assertIn(PATH + "/Season 01/示例番 - S01E02.strm", parts)
            cat = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual([e["ep"] for e in cat["works"][0]["seasons"][0]["episodes"]], [1, 2])
            self.assertTrue((root / PATH / "Season 01" / "示例番 - S01E02.strm").is_file())


if __name__ == "__main__":
    unittest.main()
