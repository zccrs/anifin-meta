import gzip
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

import video_sources as vs


class SourcesTests(unittest.TestCase):
    def test_rss_and_selection(self):
        rss = b'<rss><channel><item><title>Example Show - 01 [1080p]</title><enclosure url="magnet:?xt=urn:btih:0123456789012345678901234567890123456789" length="123"/></item></channel></rss>'
        item = vs.rss_items(rss)[0]
        self.assertEqual(vs.episode_number(item["title"]), 1)
        self.assertEqual(vs.episode_number("Show - EP02 [1080p]"), 2)
        self.assertEqual(vs.episode_number("Show E12 (WEB-DL)"), 12)
        self.assertEqual(item["size"], 123)
        with self.assertRaises(ValueError):
            vs.rss_items(b"<html/>")

    def test_missing_only_and_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2026年-冬季番/Example Show"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            for n in (1, 2):
                (folder / f"Example Show - S01E{n:02}.strm").write_text("placeholder")
            curated = folder / "Example Show - S01E01.sources.json"
            curated.write_text('{"manual":true}')
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "abc", "title": "Example Show", "path": path, "year": "2026",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1}, {"ep": 2}]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": [work]}).encode()))
            item = {"title": "Example Show - 02 [1080p]", "torrent": "magnet:?xt=urn:btih:1234"}
            writes = vs.plan(root, [], 100, 10, lambda site, title: [item])
            sources = [p for p in writes if p.endswith(".sources.json")]
            self.assertEqual(len(sources), 1)
            self.assertTrue(sources[0].endswith("S01E02.sources.json"))
            self.assertEqual(json.loads(writes[sources[0]])["episode"], 2)
            self.assertEqual(curated.read_text(), '{"manual":true}')
            def fail(site, title):
                raise TimeoutError()
            failed = vs.plan(root, [], 100, 10, fail)
            state = root / vs.STATE
            state.parent.mkdir(exist_ok=True)
            state.write_bytes(failed[vs.STATE])
            self.assertEqual(vs.plan(root, [], 101, 10, fail), {})
            self.assertIn(vs.STATE, vs.plan(root, [], 100 + 6 * 3600, 10, fail))

    def test_season_title_searches_base_alias(self):
        work = {"title": "独步万古 第二季", "path": "动漫/x/独步万古 第二季 (2026)"}
        aliases = vs.aliases_for(Path("/nonexistent"), work)
        self.assertIn("独步万古", aliases)

    def test_sequel_title_maps_release_season_to_internal_season(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2026年-冬季番/Example Show 第二季"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (folder / "Example Show - S01E01.strm").write_text("placeholder")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "abc", "title": "Example Show 第二季", "path": path, "year": "2026",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": [work]}).encode()))
            item = {"title": "Example Show S02E01 [1080p]", "torrent": "magnet:?xt=urn:btih:abc"}
            writes = vs.plan(root, [], 100, 10, lambda site, title: [item])
            sources = [p for p in writes if p.endswith(".sources.json")]
            self.assertEqual(len(sources), 1)
            self.assertEqual(json.loads(writes[sources[0]])["season"], 1)

    def test_search_falls_back_to_next_mirror(self):
        urls = vs.search_urls("mikan_cn", "测试")
        self.assertEqual(len(urls), 2)
        self.assertIn("mikanani.me", urls[1])
        calls = []

        class Resp:
            data = b'<rss><channel><item><title>Show - 01 [1080p]</title></item></channel></rss>'

            def read(self, n):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_urlopen(req, timeout=0):
            calls.append(req.full_url)
            if len(calls) == 1:
                raise TimeoutError("mirror down")
            return Resp()

        with mock.patch.object(vs.urllib.request, "urlopen", fake_urlopen):
            items = vs.search("mikan_cn", "Show")
        self.assertEqual(len(calls), 2)
        self.assertEqual(items[0]["title"], "Show - 01 [1080p]")

        def always_fail(req, timeout=0):
            calls.append(req.full_url)
            raise TimeoutError("mirror down")

        calls.clear()
        with mock.patch.object(vs.urllib.request, "urlopen", always_fail):
            with self.assertRaises(TimeoutError):
                vs.search("mikan_cn", "Show")
        self.assertEqual(len(calls), 2)

    def test_new_episode_bypasses_retry(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/Example Show"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            stream = folder / "Example Show - S01E02.strm"
            stream.write_text("placeholder")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "abc", "title": "Example Show", "path": path,
                    "seasons": [{"season": 1, "episodes": [{"ep": 2}]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": [work]}).encode()))
            state = root / vs.STATE
            state.parent.mkdir()
            state.write_text(json.dumps({"works": {"abc": {"missing": [[1, 1]], "retry_after": 9999}}}))
            self.assertIn(vs.STATE, vs.plan(root, [], 100, 10, lambda *_: []))


if __name__ == "__main__":
    unittest.main()
