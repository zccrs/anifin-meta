import gzip
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import backfill_images as BI


class ImageBackfillTests(unittest.TestCase):
    def test_bangumi_poster_and_tmdb_still_are_written_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "动漫/2024年-冬季番/示例作品 (2024)"
            work = root / rel
            season = work / "Season 01"
            season.mkdir(parents=True)
            (work / "tvshow.nfo").write_text("<tvshow><bangumiid>8</bangumiid></tvshow>", encoding="utf-8")
            (season / "示例作品 - S01E01.nfo").write_text("<episodedetails/>", encoding="utf-8")
            other = root / "动漫/2023年-冬季番/其他作品 (2023)"
            other.mkdir(parents=True)
            (other / "tvshow.nfo").write_text("<tvshow><bangumiid>10</bangumiid></tvshow>", encoding="utf-8")
            catalog = {"works": [{"id": "w1", "year": "2024", "path": rel,
                                  "tmdb": "77", "seasons": [{"season": 1,
                                  "episodes": [{"ep": 1}]}]},
                                 {"id": "w2", "year": "2023", "path": "动漫/2023年-冬季番/其他作品 (2023)",
                                  "seasons": []}]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            (root / "bangumi_tmdb.json").write_text(json.dumps({"9": {"targets": [
                {"type": "tv", "id": "77", "season": 1}]}}), encoding="utf-8")
            jpeg = b"\xff\xd8\xff\xe0fixture"
            requested = []

            def fake_get(url, headers=None, timeout=20):
                requested.append(url)
                if "/v0/subjects/9" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url or "image.tmdb.org" in url:
                    return jpeg
                if "/tv/77/season/1/episode/1" in url:
                    return json.dumps({"still_path": "/still.jpg"}).encode()
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=5, tmdb_key="test", request_delay=0,
                                only_years={"2024"}, now=1000)
                again = BI.run(root, limit=5, tmdb_key="test", request_delay=0,
                               only_years={"2024"}, now=1001)
            self.assertEqual(report["selected"], 1)
            self.assertFalse(any("/v0/subjects/10" in url for url in requested))
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["stills_written"], 1)
            self.assertEqual(again["selected"], 0)
            self.assertEqual((work / "poster.jpg").read_bytes(), jpeg)
            self.assertEqual((season / "示例作品 - S01E01-thumb.jpg").read_bytes(), jpeg)

    def test_no_tmdb_key_still_allows_bangumi_poster(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "电影/2020年/示例电影 (2020)"
            work = root / rel
            work.mkdir(parents=True)
            (work / "movie.nfo").write_text("<movie><bangumiid>8</bangumiid></movie>", encoding="utf-8")
            catalog = {"works": [{"id": "m1", "year": "2020", "path": rel, "seasons": []}]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            jpeg = b"\xff\xd8\xff\xe0fixture"
            with patch.object(BI, "_get", side_effect=[
                    json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode(), jpeg]):
                report = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1000)
            self.assertEqual(report["poster_written"], 1)
            self.assertFalse(report["tmdb_enabled"])
            self.assertTrue((work / "poster.jpg").is_file())

    def test_existing_stat_sidecar_is_not_treated_as_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            existing = "动漫/2024年-夏季番/已有海报 (2024)"
            work = root / existing
            work.mkdir(parents=True)
            (work / "tvshow.nfo").write_text("<tvshow><bangumiid>8</bangumiid></tvshow>", encoding="utf-8")
            (work / "poster.webp.anifin-stat").write_text("{}", encoding="utf-8")
            missing = "动漫/2024年-夏季番/缺海报 (2024)"
            work2 = root / missing
            work2.mkdir(parents=True)
            (work2 / "tvshow.nfo").write_text("<tvshow><bangumiid>9</bangumiid></tvshow>", encoding="utf-8")
            catalog = {"works": [
                {"id": "w1", "year": "2024", "path": existing, "seasons": []},
                {"id": "w2", "year": "2024", "path": missing, "seasons": []},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            jpeg = b"\xff\xd8\xff\xe0fixture"

            def fake_get(url, headers=None, timeout=20):
                if "/v0/subjects/8" in url:
                    raise AssertionError("work with a poster sidecar must not be refetched")
                if "/v0/subjects/9" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=5, tmdb_key="", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["works"][0]["id"], "w2")
            self.assertEqual(report["works"][0]["bangumi_id"], "9")
            self.assertTrue((work2 / "poster.jpg").is_file())
            self.assertFalse((work / "poster.jpg").exists())

    def test_works_without_bangumi_id_skip_quota_without_failed_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            unmapped = "动漫/2024年-冬季番/无映射 (2024)"
            work = root / unmapped
            work.mkdir(parents=True)
            (work / "tvshow.nfo").write_text("<tvshow><tmdbid>555</tmdbid></tvshow>", encoding="utf-8")
            mapped = "动漫/2024年-冬季番/有ID (2024)"
            work2 = root / mapped
            work2.mkdir(parents=True)
            (work2 / "tvshow.nfo").write_text("<tvshow><bangumiid>9</bangumiid></tvshow>", encoding="utf-8")
            other = "动漫/2024年-冬季番/另一部 (2024)"
            work3 = root / other
            work3.mkdir(parents=True)
            (work3 / "tvshow.nfo").write_text("<tvshow><bangumiid>10</bangumiid></tvshow>", encoding="utf-8")
            catalog = {"works": [
                {"id": "w_unmapped", "year": "2024", "path": unmapped, "seasons": []},
                {"id": "w_ok", "year": "2024", "path": mapped, "seasons": []},
                {"id": "w_other", "year": "2024", "path": other, "seasons": []},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "500": {"targets": [{"type": "tv", "id": "555", "season": 1}]},
                "501": {"targets": [{"type": "tv", "id": "555", "season": 2}]},
            }), encoding="utf-8")
            jpeg = b"\xff\xd8\xff\xe0fixture"

            def fake_get(url, headers=None, timeout=20):
                if "/v0/subjects/9" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["failed"], 0)
            self.assertEqual(report["skipped"], 1)
            self.assertEqual(report["works"][0]["id"], "w_ok")
            self.assertEqual(report["works"][0]["bangumi_id"], "9")
            self.assertTrue(all(row.get("bangumi_id") for row in report["works"]))
            state = json.loads((root / BI.STATE).read_text(encoding="utf-8"))
            self.assertNotIn("w_unmapped", state["works"])
            self.assertNotIn("w_other", state["works"])
            self.assertEqual(state["works"]["w_ok"]["status"], "ok")

    def test_nfo_tmdb_reverse_lookup_resolves_bangumi_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "动漫/2024年-秋季番/反查 (2024)"
            work = root / rel
            work.mkdir(parents=True)
            (work / "tvshow.nfo").write_text(
                '<tvshow><uniqueid type="tmdb">777</uniqueid></tvshow>', encoding="utf-8")
            catalog = {"works": [{"id": "w1", "year": "2024", "path": rel,
                                  "seasons": [{"season": 1, "episodes": []}]}]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "401": {"targets": [{"type": "tv", "id": "777", "season": 1}]},
            }), encoding="utf-8")
            jpeg = b"\xff\xd8\xff\xe0fixture"

            def fake_get(url, headers=None, timeout=20):
                if "/v0/subjects/401" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["works"][0]["bangumi_id"], "401")
            self.assertTrue((work / "poster.jpg").is_file())

    def test_nfo_tmdb_reverse_lookup_rejects_multi_season_work(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "动漫/2024年-秋季番/多季 (2024)"
            work = root / rel
            work.mkdir(parents=True)
            (work / "tvshow.nfo").write_text(
                '<tvshow><uniqueid type="tmdb">777</uniqueid></tvshow>', encoding="utf-8")
            catalog = {"works": [{"id": "w1", "year": "2024", "path": rel,
                                  "seasons": [{"season": 1, "episodes": []},
                                              {"season": 2, "episodes": []}]}]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "401": {"targets": [{"type": "tv", "id": "777", "season": 1}]},
            }), encoding="utf-8")
            with patch.object(BI, "_get", side_effect=AssertionError("must not fetch")):
                report = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 0)
            self.assertEqual(report["skipped"], 1)
            state = json.loads((root / BI.STATE).read_text(encoding="utf-8"))
            self.assertNotIn("w1", state["works"])

    def test_works_without_bangumi_cover_do_not_consume_limit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            no_cover = "动漫/2024年-夏季番/无封面 (2024)"
            work = root / no_cover
            work.mkdir(parents=True)
            (work / "tvshow.nfo").write_text("<tvshow><bangumiid>8</bangumiid></tvshow>", encoding="utf-8")
            cover = "动漫/2024年-夏季番/有封面 (2024)"
            work2 = root / cover
            work2.mkdir(parents=True)
            (work2 / "tvshow.nfo").write_text("<tvshow><bangumiid>9</bangumiid></tvshow>", encoding="utf-8")
            catalog = {"works": [
                {"id": "w_no_cover", "year": "2024", "path": no_cover, "seasons": []},
                {"id": "w_cover", "year": "2024", "path": cover, "seasons": []},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            jpeg = b"\xff\xd8\xff\xe0fixture"

            def fake_get(url, headers=None, timeout=20):
                if "/v0/subjects/8" in url:
                    return json.dumps({"images": {"large": "", "common": ""}}).encode()
                if "/v0/subjects/9" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1000)
                blocked = BI.run(root, limit=1, tmdb_key="", request_delay=0, now=1001)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["failed"], 0)
            self.assertEqual(report["skipped_no_cover"], 1)
            self.assertEqual(report["works"][0]["id"], "w_cover")
            state = json.loads((root / BI.STATE).read_text(encoding="utf-8"))
            self.assertEqual(state["works"]["w_no_cover"]["status"], "skipped_no_cover")
            self.assertEqual(state["works"]["w_no_cover"]["retry_after"], 1000 + 7 * 86400)
            self.assertEqual(blocked["selected"], 0)
            self.assertEqual(blocked["failed"], 0)
            self.assertTrue((work2 / "poster.jpg").is_file())

    def test_missing_poster_candidates_are_preferred_over_stills_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            stills_rel = "动漫/2024年-冬季番/有海报缺剧照 (2024)"
            stills_work = root / stills_rel
            season = stills_work / "Season 01"
            season.mkdir(parents=True)
            (stills_work / "tvshow.nfo").write_text(
                "<tvshow><bangumiid>8</bangumiid></tvshow>", encoding="utf-8")
            (stills_work / "poster.webp.anifin-stat").write_text("{}", encoding="utf-8")
            (season / "有海报缺剧照 - S01E01.nfo").write_text("<episodedetails/>", encoding="utf-8")
            poster_rel = "动漫/2024年-冬季番/缺海报 (2024)"
            poster_work = root / poster_rel
            poster_work.mkdir(parents=True)
            (poster_work / "tvshow.nfo").write_text(
                "<tvshow><bangumiid>9</bangumiid></tvshow>", encoding="utf-8")
            catalog = {"works": [
                {"id": "w_stills", "year": "2024", "path": stills_rel, "tmdb": "77",
                 "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]},
                {"id": "w_poster", "year": "2024", "path": poster_rel, "seasons": []},
            ]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode(), mtime=0))
            jpeg = b"\xff\xd8\xff\xe0fixture"

            def fake_get(url, headers=None, timeout=20):
                if "/v0/subjects/9" in url:
                    return json.dumps({"images": {"large": "https://img.example/poster.jpg"}}).encode()
                if "img.example" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=1, tmdb_key="test", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 1)
            self.assertEqual(report["works"][0]["id"], "w_poster")
            self.assertEqual(report["works"][0]["bangumi_id"], "9")

    def test_stills_only_without_bangumi_id_are_backfilled(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = "动漫/2024年-冬季番/无番剧ID仅缺剧照 (2024)"
            work = root / rel
            season = work / "Season 01"
            season.mkdir(parents=True)
            (work / "tvshow.nfo").write_text(
                "<tvshow><tmdbid>555</tmdbid></tvshow>", encoding="utf-8")
            (work / "poster.webp.anifin-stat").write_text("{}", encoding="utf-8")
            (season / "无番剧ID仅缺剧照 - S01E01.nfo").write_text(
                "<episodedetails/>", encoding="utf-8")
            catalog = {"works": [
                {"id": "w_stills", "year": "2024", "path": rel, "tmdb": "77",
                 "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]},
            ]}
            (root / "catalog.json.gz").write_bytes(
                gzip.compress(json.dumps(catalog).encode(), mtime=0))
            jpeg = b"\xff\xd8\xff\xe0fixture"
            requested = []

            def fake_get(url, headers=None, timeout=20):
                requested.append(url)
                if "/v0/subjects/" in url:
                    raise AssertionError("still-only work must not fetch a Bangumi subject")
                if "/tv/77/season/1/episode/1" in url:
                    return json.dumps({"still_path": "/still.jpg"}).encode()
                if "image.tmdb.org" in url:
                    return jpeg
                raise AssertionError(url)

            with patch.object(BI, "_get", side_effect=fake_get):
                report = BI.run(root, limit=1, tmdb_key="test", request_delay=0, now=1000)
            self.assertEqual(report["selected"], 1)
            self.assertEqual(report["poster_written"], 0)
            self.assertEqual(report["stills_written"], 1)
            self.assertEqual(report["skipped_no_bangumi_id"], 0)
            self.assertEqual(report["works"][0]["id"], "w_stills")
            self.assertFalse(any("/v0/subjects/" in url for url in requested))
            self.assertTrue((season / "无番剧ID仅缺剧照 - S01E01-thumb.jpg").is_file())


if __name__ == "__main__":
    unittest.main()
