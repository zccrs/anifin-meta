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


if __name__ == "__main__":
    unittest.main()
