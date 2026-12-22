import gzip
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

import sync_danmaku as dm


class DanmakuTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        subprocess.run(["git", "init", "-q", self.temp.name], check=True)
        self.path = "动漫/Example"
        folder = self.root / self.path / "Season 01"
        folder.mkdir(parents=True)
        (folder / "Example - S01E01.strm").write_text("stream")
        self.output = f"{self.path}/Season 01/Example - S01E01.danmaku.json"
        (self.root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({"works": [
            {"id": "work", "path": self.path, "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}
        ]}).encode()))
        state = self.root / "automation"
        state.mkdir()
        (state / "bangumi-state.json").write_text('{"subjects":{"123":{"work_id":"work"}}}')
        subprocess.run(["git", "-C", self.temp.name, "add", "."], check=True)
        self.feed = {"bangumi_id": 123, "source": {"name": "Test", "url": "https://example.org",
                     "license": "test permission"}, "episodes": [{"season": 1, "episode": 1,
                     "format": "json", "data": {"comments": [{"p": "1.2,1,16777215,42",
                     "m": "hello", "extra": {"weight": 5}}]}, "revision": "1"}]}

    def tearDown(self):
        self.temp.cleanup()

    def plan(self, now=100):
        return dm.plan(self.root, [], "https://example.org/{bangumi_id}", "", now,
                       fetch_fn=lambda *_: self.feed)

    def test_full_payload_and_manual_preservation(self):
        writes = self.plan()
        obj = json.loads(writes[self.output])
        self.assertEqual(obj["episode"], self.feed["episodes"][0])
        self.assertEqual(obj["source"], self.feed["source"])
        output = self.root / self.output
        output.write_text("manual")
        subprocess.run(["git", "-C", self.temp.name, "add", "."], check=True)
        self.assertNotIn(self.output, self.plan())

    def test_managed_update_and_retry(self):
        writes = self.plan()
        output = self.root / self.output
        output.write_bytes(writes[self.output])
        (self.root / dm.STATE).write_bytes(writes[dm.STATE])
        subprocess.run(["git", "-C", self.temp.name, "add", "."], check=True)
        self.assertEqual(self.plan(now=101), {})
        self.feed["episodes"][0]["revision"] = "2"
        self.assertEqual(json.loads(self.plan(now=100 + 7 * 86400)[self.output])["episode"]["revision"], "2")

    def test_invalid_feed_and_disabled(self):
        self.assertEqual(dm.plan(self.root, [], "", "", 100), {})
        self.feed["bangumi_id"] = 999
        self.assertNotIn(self.output, self.plan())
        self.feed["bangumi_id"] = 123
        self.feed["episodes"][0]["format"] = "xml"
        with self.assertRaises(ValueError):
            dm.validate_feed(self.feed, "123")

    def test_bilibili_auto_matching_and_sidecar(self):
        rows = [{"season_id": 111, "title": "冰之城墙"},
                {"season_id": 222, "title": "冰之城墙 第二季"}]
        work = {"title": "冰之城墙"}
        seasons = [{"season": 1, "episodes": [{"ep": 1}]},
                   {"season": 2, "episodes": [{"ep": 1}]}]
        self.assertEqual(dm._match_bili_season(work, seasons, rows), {1: 111, 2: 222})
        self.assertEqual(dm._bili_ep_no({"title": "第 3 话"}, 9), 3)
        # 单季但标题带季号：必须匹配第二季，不能拿到第一季
        rows2 = [{"season_id": 1, "title": "转生就是剑"}, {"season_id": 2, "title": "转生就是剑 第二季"}]
        self.assertEqual(dm._match_bili_season({"title": "转生就是剑 第二季"},
                                               [{"season": 2}], rows2), {2: 2})
        self.assertEqual(dm._match_bili_season({"title": "转生就是剑 第二季"},
                                               [{"season": 2}], list(reversed(rows2))), {2: 2})
        # 不能靠子串把外传当成正作
        self.assertEqual(dm._match_bili_season({"title": "冰之城墙"},
                                               [{"season": 1}],
                                               [{"season_id": 9, "title": "某冰之城墙外传"}]), {})
        self.assertEqual(dm._match_bili_season({"title": "冰之城墙"},
                                               [{"season": 1}],
                                               [{"season_id": 222, "title": "冰之城墙 第二季"}]), {})

    def test_bilibili_auto_plan_writes_xml_sidecar(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init", "-q", td], check=True)
            path = "动漫/Example"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (folder / "Example - S01E01.strm").write_text("stream")
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({"works": [
                {"id": "work", "title": "Example", "path": path,
                 "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}]}).encode()))
            (root / "automation").mkdir()
            (root / "automation" / "bangumi-state.json").write_text('{"subjects":{}}')
            subprocess.run(["git", "-C", td, "add", "."], check=True)
            writes = dm.plan_bilibili(
                root, [], 1000, limit=5,
                index_fn=lambda: [{"season_id": 9, "title": "Example"}],
                season_fn=lambda sid: {"episodes": [{"cid": 77, "title": "第1话"}]},
                xml_fn=lambda cid: '<i><d p="1,1,25,1,0,0,0,0">hi</d></i>')
            out = [v for k, v in writes.items() if k.endswith(".danmaku.json")]
            self.assertEqual(len(out), 1)
            obj = json.loads(out[0])
            self.assertEqual(obj["season"], 1)
            self.assertEqual(obj["episode"], 1)
            self.assertEqual(obj["source"]["name"], "哔哩哔哩")
            self.assertIn("<i>", obj["data"])

    def test_bilibili_platform_fallback_strict(self):
        seasons = [{"season": 1, "episodes": [{"ep": 1}, {"ep": 2}]}]
        season_fn = lambda sid: {"episodes": [{"cid": 1, "title": "第1话"}, {"cid": 2, "title": "第2话"}]}
        self.assertEqual(dm._match_platform_season(seasons, [("md", 99)], season_fn, lambda n: 555), {1: 555})
        short = lambda sid: {"episodes": [{"cid": 1, "title": "第1话"}]}
        self.assertEqual(dm._match_platform_season(seasons, [("md", 99)], short, lambda n: 555), {})
        multi = seasons + [{"season": 2, "episodes": [{"ep": 1}]}]
        self.assertEqual(dm._match_platform_season(multi, [("md", 99)], season_fn, lambda n: 555), {})
        self.assertEqual(dm._match_platform_season(seasons, [("ss", 1), ("md", 99)], season_fn, lambda n: 555), {})

    def test_bilibili_plan_uses_platform_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            subprocess.run(["git", "init", "-q", td], check=True)
            path = "动漫/Example"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (folder / "Example - S01E01.strm").write_text("stream")
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({"works": [{
                "id": "work", "title": "Unmatched title", "path": path,
                "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}]}).encode()))
            (root / "automation").mkdir()
            (root / "automation" / "bangumi-state.json").write_text('{"subjects":{}}')
            (root / "platforms.json").write_text(json.dumps({"work": {"platforms": [
                {"site": "bilibili", "url": "https://www.bilibili.com/bangumi/media/md123/"}]}}))
            subprocess.run(["git", "-C", td, "add", "."], check=True)
            writes = dm.plan_bilibili(
                root, [], 1000, limit=5,
                index_fn=lambda: [],
                season_fn=lambda sid: {"episodes": [{"cid": 77, "title": "第1话"}]},
                xml_fn=lambda cid: '<i><d p="1,1,25,1,0,0,0,0">hi</d></i>',
                media_fn=lambda md: 333)
            out = [v for k, v in writes.items() if k.endswith(".danmaku.json")]
            self.assertEqual(len(out), 1)
            self.assertEqual(json.loads(out[0])["source"]["url"],
                             "https://www.bilibili.com/bangumi/play/ss333")

class ConservativeMatchingTest(unittest.TestCase):
    def test_ambiguous_and_unnumbered(self):
        rows = [{"season_id": 1, "title": "Example"}, {"season_id": 2, "title": "Example"}]
        self.assertEqual(dm._match_bili_season({"title": "Example"}, [{"season": 1}], rows), {})
        self.assertIsNone(dm._bili_ep_no({"title": "A story from 2024"}, 1))
        self.assertEqual(dm._bili_ep_no({"title": "第 12 话"}), 12)


if __name__ == "__main__":
    unittest.main()

class BilibiliXMLTests(unittest.TestCase):
    def test_complete_compressed_xml_only(self):
        import gzip
        from unittest.mock import patch
        import sync_danmaku as sd
        raw = gzip.compress(b"<i><d p='1'>hello</d></i>")
        with patch.object(sd, "_http", return_value=raw):
            self.assertIn("hello", sd._bili_xml(1))
        with patch.object(sd, "_http", return_value=raw[:-3]):
            with self.assertRaises(ValueError):
                sd._bili_xml(1)
        with patch.object(sd, "_http", return_value=raw), patch.object(sd, "MAX_RESPONSE", 12):
            with self.assertRaises(ValueError):
                sd._bili_xml(1)

    def test_index_can_exceed_old_page_limit(self):
        from unittest.mock import patch
        import sync_danmaku as sd
        def page(url):
            import re
            n = int(re.search(r"page=(\d+)", url)[1])
            return {"code": 0, "data": {"list": [{"season_id": n}], "has_next": n < 86}}
        with patch.object(sd, "_json", side_effect=page), patch.object(sd.time, "sleep"):
            self.assertEqual(len(sd._bili_index()), 86)
