import gzip
import json
import tempfile
import unittest
from pathlib import Path

import local_refresh as LR
import meta_core as MC
import update_airing as UA

WORK_PATH = "动漫/2026年-秋季番/示例番 (2026)"
WORK = {"id": "w1", "title": "示例番", "year": "2026", "path": WORK_PATH,
        "seasons": [{"season": 1, "episodes": [{"ep": 1}, {"ep": 2}]}]}


class LocalRefreshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.read = self.root / "view"
        self.write = self.root / "local"
        folder = self.read / WORK_PATH / "Season 01"
        folder.mkdir(parents=True)
        (self.read / WORK_PATH / "tvshow.nfo").write_text(
            "<tvshow><title>示例番</title></tvshow>", encoding="utf-8")
        for n in (1, 2):
            (folder / f"示例番 - S01E{n:02d}.strm").write_text("placeholder", encoding="utf-8")
        self.write.mkdir()

    def tearDown(self):
        self.temp.cleanup()

    def test_refresh_sources_writes_local_layer_with_license_and_provenance(self):
        def search(site, title):
            return [{"title": "示例番 - 01 [1080p]", "torrent": "magnet:?xt=urn:btih:abc"}]
        writes, stats = LR.refresh_sources(self.write, self.read, [WORK], now=1000,
                                           limit=2, search_fn=search)
        self.assertEqual(stats["attempted"], 1)
        self.assertEqual(stats["found"], 1)
        rel = f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json"
        self.assertIn(rel, writes)
        obj = json.loads(writes[rel])
        self.assertEqual(obj["episode"], 1)
        self.assertIn("license", obj)
        self.assertEqual(obj["provenance"]["source"], "public-rss")
        self.assertIn("sites", obj["provenance"])
        prov = json.loads(writes["provenance/episode_sources.json"])
        self.assertEqual(prov["entries"][0]["path"], rel)
        self.assertEqual(prov["license"], MC.attribution("public-rss")["license"])
        # Nothing is written to the read-only merged view.
        self.assertFalse((self.read / rel).exists())

    def test_refresh_sources_skips_existing_in_read_layer(self):
        existing = self.read / WORK_PATH / "Season 01" / "示例番 - S01E01.sources.json"
        existing.parent.mkdir(parents=True, exist_ok=True)
        existing.write_text('{"manual":true}', encoding="utf-8")
        calls = []

        def search(site, title):
            calls.append((site, title))
            return [{"title": "示例番 - 02 [1080p]", "torrent": "magnet:?xt=urn:btih:def"}]

        writes, stats = LR.refresh_sources(self.write, self.read, [WORK], now=1000,
                                           limit=2, search_fn=search)
        self.assertEqual(stats["found"], 1)
        rel = f"{WORK_PATH}/Season 01/示例番 - S01E02.sources.json"
        self.assertIn(rel, writes)
        self.assertNotIn(f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json", writes)
        self.assertEqual(existing.read_text(encoding="utf-8"), '{"manual":true}')

    def test_refresh_cast_builds_from_nfo_subject_and_adds_license(self):
        nfo = self.read / WORK_PATH / "tvshow.nfo"
        nfo.write_text("<tvshow><bangumiid>123</bangumiid></tvshow>", encoding="utf-8")
        chars = {"123": [{"type": 1, "name": "角色", "actors": [
            {"id": 1, "name": "声优A", "images": {}}]}]}
        writes, stats = LR.refresh_cast(
            self.write, self.read, [WORK], now=1000, limit=2,
            chars_fn=lambda sid: chars.get(sid, []), img_fn=lambda url: b"")
        self.assertEqual(stats["found"], 1)
        rel = WORK_PATH + "/cast.json"
        obj = json.loads(writes[rel])
        self.assertEqual(obj["source"], "bangumi")
        self.assertEqual(obj["license"], "CC BY-SA 3.0")
        self.assertIn("bgm.tv", obj["source_url"])
        self.assertEqual(obj["actors"][0]["name"], "声优A")
        prov = json.loads(writes["provenance/bangumi_cast.json"])
        self.assertEqual(prov["entries"][0]["subject_id"], 123)
        self.assertFalse((self.read / rel).exists())

    def test_refresh_danmaku_uses_shared_matcher_and_skips_existing(self):
        rows = [{"season_id": 99, "title": "示例番"}]
        writes, stats = LR.refresh_danmaku(
            self.write, self.read, [WORK], now=1000, limit=2,
            index_fn=lambda: rows,
            season_fn=lambda sid: {"episodes": [
                {"cid": 11, "title": "第1话"}, {"cid": 12, "title": "第2话"}]},
            xml_fn=lambda cid: f'<i><d p="1">{cid}</d></i>',
            media_fn=lambda md: 99)
        self.assertEqual(stats["found"], 2)
        rel = f"{WORK_PATH}/Season 01/示例番 - S01E01.danmaku.json"
        obj = json.loads(writes[rel])
        self.assertEqual(obj["source"]["name"], "哔哩哔哩")
        self.assertIn("license", obj)
        self.assertEqual(obj["provenance"]["license"], "哔哩哔哩弹幕网用户使用协议")
        prov = json.loads(writes["provenance/danmaku_bilibili.json"])
        self.assertEqual(len(prov["entries"]), 2)
        self.assertFalse((self.read / rel).exists())

    def test_refresh_platforms_attribution_and_ttl(self):
        feed = {"siteMeta": {"p": {"type": "onair", "urlTemplate": "https://example.org/{{id}}"}},
                "items": [{"title": "示例番", "sites": [{"site": "p", "id": "x"}]}]}
        writes, stats = LR.refresh_platforms(
            self.write, self.read, [WORK], now=1000,
            fetch_fn=lambda: json.dumps(feed).encode(), ttl=86400)
        self.assertEqual(stats["works"], 1)
        obj = json.loads(writes["platforms.json"])
        self.assertEqual(obj["w1"]["license"], "CC BY 4.0")
        self.assertIn("bangumi-data", obj["w1"]["source_url"])
        # Fresh file in read layer short-circuits the fetch.
        calls = []
        fresh = self.read / "platforms.json"
        fresh.write_text("{}", encoding="utf-8")
        import os
        os.utime(fresh, (1000, 1000))
        _, st = LR.refresh_platforms(self.write, self.read, [WORK], now=1000,
                                     fetch_fn=lambda: calls.append(1) or b"{}", ttl=86400)
        self.assertEqual(st.get("skipped"), "fresh")
        self.assertEqual(calls, [])

    def test_refresh_local_only_writes_under_write_root(self):
        def search(site, title):
            return [{"title": "示例番 - 01 [1080p]", "torrent": "magnet:?xt=urn:btih:abc"}]
        writes, stats = LR.refresh_local(
            self.write, self.read, [WORK], now=1000,
            limits={"sources": 1, "cast": 0, "danmaku": 0},
            search_fn=search, fetch_platforms=lambda: b'{"siteMeta":{},"items":[]}')
        self.assertEqual(stats["files"], 1)
        self.assertIn(f"{WORK_PATH}/Season 01/示例番 - S01E01.sources.json", writes)
        self.assertFalse((self.read / "automation").exists())
        self.assertNotIn("platforms.json", writes)


class UpdateAiringTests(unittest.TestCase):
    def test_collect_window_and_future(self):
        import datetime as dt
        today = dt.date(2026, 12, 23)
        catalog = {"works": [
            {"id": "a", "title": "A", "year": "2026", "path": "动漫/x/A (2026)",
             "seasons": [{"season": 1, "episodes": [
                 {"ep": 1, "aired": "2026-12-10"}, {"ep": 2, "aired": "2026-12-15"}]}]},
            {"id": "b", "title": "B", "year": "2026", "path": "动漫/x/B (2026)",
             "seasons": [{"season": 1, "episodes": [{"ep": 1, "aired": "2026-01-01"}]}]},
            {"id": "c", "title": "C", "year": "2026", "path": "动漫/x/C (2026)",
             "seasons": [{"season": 1, "episodes": [{"ep": 1, "aired": "2027-01-05"}]}]},
        ]}
        data = UA.collect(catalog, today)
        ids = [w["id"] for w in data["works"]]
        self.assertIn("a", ids)
        self.assertIn("c", ids)
        self.assertNotIn("b", ids)
        self.assertEqual(data["source"], "catalog.json.gz")
        self.assertIn("license", data)


if __name__ == "__main__":
    unittest.main()
