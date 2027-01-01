import datetime as dt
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

    def test_title_season_parses_digit_qi(self):
        self.assertEqual(vs.title_season({"title": "某作品 2期"}), 2)
        self.assertEqual(vs.season_mapping({"title": "某作品 2期"}, {1}), {2: 1})
        self.assertIsNone(vs.title_season({"title": "某作品 2期联动特别企划"}))

    def test_spinoff_subtitle_does_not_use_parent_title_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2025年-春季番/葬送的芙莉莲 ～●●的魔法～2期 (2025)"
            folder = root / path / "Season 02"
            folder.mkdir(parents=True)
            (folder / "葬送的芙莉莲 ～●●的魔法～2期 - S02E01.strm").write_text("p")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "mini", "title": "葬送的芙莉莲 ～●●的魔法～2期",
                    "path": path, "year": "2025",
                    "seasons": [{"season": 2, "episodes": [{"ep": 1}]}]}
            aliases = vs.aliases_for(root, work)
            self.assertNotIn("葬送的芙莉莲", aliases)
            self.assertFalse(vs.matches_title(
                "葬送的芙莉莲 第二季 - 01 [1080p]", aliases))
            (root / vs.CATALOG).write_bytes(
                gzip.compress(json.dumps({"works": [work]}).encode()))
            item = {"title": "葬送的芙莉莲 第二季 - 01 [1080p]",
                    "torrent": "magnet:?xt=urn:btih:bad"}
            writes = vs.plan(root, [], 100, 10, lambda *_: [item], all_works=True)
            self.assertEqual([p for p in writes if p.endswith(".sources.json")], [])

    def test_subtitle_stripping_keeps_season_qualified_alias(self):
        work = {"title": "葬送的芙莉莲 ～●●的魔法～2期",
                "path": "动漫/2025年-春季番/Frieren"}
        aliases = vs.aliases_for(Path("/nonexistent"), work)
        self.assertIn("葬送的芙莉莲 2期", aliases)
        self.assertNotIn("葬送的芙莉莲", aliases)

    def test_plan_maps_files_when_catalog_season_differs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2022年-冬季番/示例短片 (2022)"
            folder = root / path / "Season 00"
            folder.mkdir(parents=True)
            (folder / "示例短片 - S00E01.strm").write_text("p")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "short", "title": "示例短片", "path": path, "year": "2022",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}
            (root / vs.CATALOG).write_bytes(
                gzip.compress(json.dumps({"works": [work]}).encode()))
            item = {"title": "示例短片 - 01 [1080p]",
                    "torrent": "magnet:?xt=urn:btih:abc"}
            writes = vs.plan(root, [], 100, 10, lambda *_: [item])
            sources = [p for p in writes if p.endswith(".sources.json")]
            self.assertEqual(len(sources), 1)
            self.assertTrue(sources[0].endswith(
                "Season 00/示例短片 - S00E01.sources.json"))
            doc = json.loads(writes[sources[0]])
            self.assertEqual((doc["season"], doc["episode"]), (0, 1))

    def test_plain_directory_episode_files_includes_existing_sidecars(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            folder = root / "动漫/Show/Season 01"
            folder.mkdir(parents=True)
            (folder / "Show - S01E01.strm").write_text("p")
            sidecar = folder / "Show - S01E01.sources.json"
            sidecar.write_text("{}")
            _files, existing = vs.episode_files(root)
            self.assertIn(
                "动漫/Show/Season 01/Show - S01E01.sources.json", existing)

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

    def test_release_season_parses_chinese_numerals(self):
        self.assertEqual(vs.release_season("星辰变 第一季 第8话 1080P"), 1)
        self.assertEqual(vs.release_season("星辰变 第6季 [07][1080p]"), 6)
        self.assertEqual(vs.release_season("Show S02E03 [1080p]"), 2)
        self.assertEqual(vs.release_season("[Group][Show][2018][07][1080p]"), None)
        self.assertEqual(vs.release_year("[Group][Show][2018][07][1080p]"), 2018)
        self.assertEqual(vs.release_year("Show 1920x1080 2025"), 2025)

    def test_seasonless_release_is_kept_without_time_filter(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2025年-冬季番/Example Show 第六季"
            folder = root / path / "Season 06"
            folder.mkdir(parents=True)
            (folder / "Example Show - S06E07.strm").write_text("placeholder")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            work = {"id": "abc", "title": "Example Show 第六季", "path": path, "year": "2025",
                    "seasons": [{"season": 6, "episodes": [{"ep": 7}]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": [work]}).encode()))
            old = {"title": "[Group][Example Show][2018][07][1080p][GB]",
                   "torrent": "magnet:?xt=urn:btih:old"}
            new = {"title": "[Group][Example Show 第6季][2025][07][1080p][GB]",
                   "torrent": "magnet:?xt=urn:btih:new"}
            writes = vs.plan(root, [], 100, 10, lambda site, title: [old, new])
            sources = [p for p in writes if p.endswith(".sources.json")]
            self.assertEqual(len(sources), 1)
            picked = json.loads(writes[sources[0]])["sources"]
            self.assertEqual({c["release_title"] for c in picked}, {old["title"], new["title"]})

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


    def test_filename_aliases_keep_original_title(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = "动漫/2024年-春季番/某中文名 (2024)"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (folder / "Code Geass  Dakkan no Rozé - S01E01.nfo").write_text("<episode/>")
            (folder / "tvshow.nfo").write_text(
                "<tv><title>某中文名</title><originaltitle>某中文名</originaltitle></tv>")
            work = {"title": "某中文名", "path": path}
            aliases = vs.aliases_for(root, work)
            self.assertIn("Code Geass Dakkan no Rozé", aliases)


    def test_sequel_part_one_not_confused_with_part_two_releases(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = "动漫/2023年-夏季番/无职转生 第二季 (2023)"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (root / path / "tvshow.nfo").write_text(
                "<tv><title>无职转生 第二季</title><sorttitle>Mushoku Tensei II</sorttitle></tv>")
            work = {"id": "c7b03755ca45", "title": "无职转生 第二季", "path": path, "year": "2023",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1}, {"ep": 2}]}]}
            def fake_search(site, query):
                # 中文标题只会返回第二季后半（按总集号 13-24）的发布；罗马字标题才返回前半 1-13。
                if "Mushoku Tensei II" in query:
                    return [{"title": "无职转生 第二季 - 01 [1080p]", "torrent": "magnet:?xt=urn:btih:aa"},
                            {"title": "无职转生 第二季 - 02 [1080p]", "torrent": "magnet:?xt=urn:btih:bb"}]
                return [{"title": "无职转生 第二季 - 13 [1080p]", "torrent": "magnet:?xt=urn:btih:cc"},
                        {"title": "无职转生 第二季 - 14 [1080p]", "torrent": "magnet:?xt=urn:btih:dd"}]
            found, errors = vs.collect_work(root, work, {(1, 1): "a", (1, 2): "b"}, fake_search)
            self.assertEqual(sorted(found), [(1, 1), (1, 2)])
            self.assertEqual(errors, [])

    def test_wrong_season_hit_does_not_stop_alias_search(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = "动漫/2023年-夏季番/无职转生 第二季 (2023)"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (root / path / "tvshow.nfo").write_text(
                "<tv><title>无职转生 第二季</title><sorttitle>Mushoku Tensei II</sorttitle></tv>")
            work = {"id": "c7b03755ca45", "title": "无职转生 第二季", "path": path, "year": "2023",
                    "seasons": [{"season": 1, "episodes": [{"ep": i} for i in range(1, 14)]}]}
            def fake_search(site, query):
                if "无职转生 第二季" in query and "～" in query:
                    return []
                if "Mushoku Tensei II" in query:
                    return [{"title": "Mushoku Tensei Jobless Reincarnation S03E13 1080p",
                             "torrent": "magnet:?xt=urn:btih:aa"}]
                if "无职转生 第二季" in query:
                    return [{"title": "无职转生 第二季 - 07 [1080p]",
                             "torrent": "magnet:?xt=urn:btih:bb"}]
                return []
            missing = {(1, i): f"e{i}" for i in range(1, 14)}
            found, errors = vs.collect_work(root, work, missing, fake_search)
            self.assertEqual(sorted(found), [(1, 7)])
            self.assertEqual(errors, [])

    def test_dead_site_is_not_retried_for_every_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = "动漫/2024年-春季番/Example Show 第二季 (2024)"
            folder = root / path / "Season 01"
            folder.mkdir(parents=True)
            (folder / "Example Show - S01E01.nfo").write_text("<episode/>")
            work = {"id": "abc", "title": "Example Show 第二季", "path": path, "year": "2024",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}
            aliases = vs.aliases_for(root, work)
            self.assertGreater(len(aliases), 1)
            calls = []
            def dead(site, title):
                calls.append(site)
                raise TimeoutError()
            found, errors = vs.collect_work(root, work, {(1, 1)}, dead)
            self.assertEqual(found, {})
            self.assertEqual(len(calls), len(vs.SITES) + len(vs.EXTRA_SITES))
            self.assertTrue(all("TimeoutError" in e for e in errors))


    def _mini_root(self, temp):
        root = Path(temp)
        path = "动漫/2024年-春季番/Example Show 第二季 (2024)"
        folder = root / path / "Season 01"
        folder.mkdir(parents=True)
        (folder / "Example Show - S01E01.nfo").write_text("<episode/>")
        return root, {"id": "abc", "title": "Example Show 第二季", "path": path,
                      "year": "2024", "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}

    def test_site_health_skips_dead_hosts_after_threshold(self):
        with tempfile.TemporaryDirectory() as temp:
            root, work = self._mini_root(temp)
            health = vs.SiteHealth(threshold=2)
            calls = []
            def dead(site, title):
                calls.append(site)
                raise TimeoutError()
            per_round = len(vs.SITES) + len(vs.EXTRA_SITES)
            _found, errors = vs.collect_work(root, work, {(1, 1)}, dead, site_health=health)
            self.assertEqual(len(calls), per_round)
            self.assertEqual(health.dead, set())
            # 第二轮每个站点第二次宿主级失败 → 本轮标记为 dead
            vs.collect_work(root, work, {(1, 1)}, dead, site_health=health)
            self.assertEqual(len(calls), per_round * 2)
            self.assertEqual(health.dead, set(vs.SITES) | set(vs.EXTRA_SITES))
            # 第三轮不再等任何站点的超时，但错误里保留 skipped 印记（不退避 7 天）
            calls[:] = []
            found, errors = vs.collect_work(root, work, {(1, 1)}, dead, site_health=health)
            self.assertEqual(calls, [])
            self.assertEqual(found, {})
            self.assertEqual(len(errors), per_round)
            self.assertTrue(all("skipped_dead_host" in e for e in errors))

    def test_site_health_ok_resets_fatal_streak(self):
        health = vs.SiteHealth(threshold=2)
        health.record_fatal("nyaa")
        health.record_fatal("nyaa")
        self.assertTrue(health.is_dead("nyaa"))
        health2 = vs.SiteHealth(threshold=2)
        health2.record_fatal("nyaa")
        health2.record_ok("nyaa")
        health2.record_fatal("nyaa")
        self.assertFalse(health2.is_dead("nyaa"))

    def test_plan_shares_circuit_breaker_across_works(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            works = []
            for i in range(5):
                path = f"动漫/2024年-春季番/Example Show {i}"
                folder = root / path / "Season 01"
                folder.mkdir(parents=True)
                (folder / "Example Show - S01E01.nfo").write_text("<episode/>")
                (folder / f"Example Show - S01E01.strm").write_text("placeholder")
                works.append({"id": f"w{i}", "title": "Example Show", "path": path,
                              "year": "2024",
                              "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]})
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": works}).encode()))
            calls = []
            def dead(site, title):
                calls.append(site)
                raise TimeoutError()
            with mock.patch.dict("os.environ", {"ANIFIN_SOURCES_WORKERS": "1"}):
                writes = vs.plan(root, [], 100, 10, dead)
            per_round = len(vs.SITES) + len(vs.EXTRA_SITES)
            # 5 部作品里只有前 3 部真的探测站点，后 2 部直接跳过
            self.assertEqual(len(calls), per_round * vs.DEAD_AFTER)
            self.assertEqual(len([p for p in writes if p.endswith(".sources.json")]), 0)
            state = json.loads(writes[vs.STATE])
            self.assertTrue(all("skipped_dead_host" in e
                                for e in state["works"]["w4"]["errors"]))

if __name__ == "__main__":
    unittest.main()


class SourceHttpRegressionTests(unittest.TestCase):
    def test_anime_garden_uses_get_with_subject(self):
        class _Resp:
            def read(self):
                return json.dumps({"resources": [
                    {"title": "Example - 01 [1080p]", "magnet": "magnet:?xt=urn:btih:abc",
                     "size": 123, "createdAt": "2023-07-02T00:00:00Z", "fansub": {"name": "G"}}
                ]}).encode()
        with mock.patch("urllib.request.urlopen", return_value=_Resp()) as op:
            items = vs._anime_garden_items("373247")
        req = op.call_args[0][0]
        self.assertEqual(req.get_method(), "GET")
        self.assertIn("subject=373247", req.full_url)
        self.assertIn("pageSize=200", req.full_url)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["subgroup"], "G")

    def test_mikan_bangumi_supplements_missing_episode_via_search(self):
        def search_html(base, query):
            if query == "无职转生 第二季":
                return '<a href="/Home/Bangumi/3060">无职转生 第二季 ～到了异世界就拿出真本事～</a>'
            return ('<table><tr><td><a class="magnet-link-wrap">'
                    '[喵萌奶茶屋&LoliHouse] 无职转生 第二季 - 11 [1080p]</a>'
                    '<a href="/Home/Episode/def">链接</a>'
                    '<span>2023/09/24</span>'
                    '<button data-clipboard-text="magnet:?xt=urn:btih:bbb"></button>'
                    '</td></tr></table>')
        page = ('<a class="subgroup-name" data-anchor="#370">喵萌奶茶屋&LoliHouse</a>'
                '<h2 id="370"></h2><tbody><tr>'
                '<a class="magnet-link-wrap">[喵萌奶茶屋&LoliHouse] 无职转生 第二季 - 01 [1080p]</a>'
                '<a href="/Home/Episode/abc">链接</a><span>2023/07/16</span>'
                '<button data-clipboard-text="magnet:?xt=urn:btih:aaa"></button>'
                '</tr></tbody>')
        class _Resp:
            def __init__(self, body): self.body = body
            def read(self): return self.body.encode()
        with mock.patch.object(vs, "_mikan_html_items", side_effect=search_html), \
             mock.patch.object(vs, "_pick_mikan_entry", return_value={
                 "id": "3060", "title": "无职转生 第二季", "href": "/Home/Bangumi/3060"}), \
             mock.patch("urllib.request.urlopen", return_value=_Resp(page)):
            items = vs._mikan_bangumi_items(["无职转生 第二季 ～到了异世界就拿出真本事～", "无职转生 第二季"], "2023")
        titles = [x["title"] for x in items]
        self.assertEqual(len(titles), 2)
        self.assertTrue(any(" - 11 " in t for t in titles))

    def test_mikan_picks_plain_title_entry(self):
        entries = [{"id": "4098", "title": "冰之城墙 第二季", "href": "/Home/Bangumi/4098"},
                   {"id": "3898", "title": "冰之城墙", "href": "/Home/Bangumi/3898"}]
        self.assertEqual(vs._pick_mikan_entry(entries, ["冰之城墙"])["id"], "3898")
        self.assertEqual(vs._pick_mikan_entry(entries, ["冰之城墙 第二季", "冰之城墙"])["id"], "4098")

    def test_traditional_release_title_matches_simplified_alias(self):
        self.assertTrue(vs.matches_title(
            "冰之城牆「氷の城壁」The Ramparts of Ice S02E02 1080p 日英雙語-多國字幕",
            ["冰之城墙 第二季", "冰之城墙"]))
        self.assertTrue(vs.matches_title("七葉樹王國的七名騎士 S01E02 1080p", ["七叶树王国的七名骑士"]))

    def test_nyaa_searches_all_anime_categories(self):
        self.assertIn("c=1_0", vs.search_urls("nyaa", "冰之城墙")[0])

    def test_sequel_absolute_episode_numbers_map_by_offset_and_date(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            subprocess.run(["git", "init", "-q", temp], check=True)
            path = "动漫/2026年-秋季番/Example Show 第二季 (2026)"
            folder = root / path / "Season 02"
            folder.mkdir(parents=True)
            for n in range(1, 14):
                (folder / f"Example Show - S02E{n:02d}.strm").write_text("placeholder")
            subprocess.run(["git", "-C", temp, "add", "."], check=True)
            base = dt.date(2026, 10, 1)
            work = {"id": "s2", "title": "冰之城墙 第二季", "path": path, "year": "2026",
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": n, "aired": (base + dt.timedelta(days=7 * (n - 1))).isoformat()}
                        for n in range(1, 14)]}]}
            s1 = {"id": "s1", "title": "冰之城墙 第一季",
                  "path": "动漫/2026年-春季番/Example Show (2026)", "year": "2026",
                  "seasons": [{"season": 1, "episodes": [{"ep": n} for n in range(1, 15)]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(json.dumps({"works": [s1, work]}).encode()))
            items = []
            for n in range(1, 14):
                absolute = n + 14
                pub = (base + dt.timedelta(days=7 * (n - 1) + 2)).isoformat()
                items.append({"title": f"[SweetSub][冰之城墙][{absolute}][WebRip][1080P]",
                              "torrent": f"magnet:?xt=urn:btih:{n:040x}", "pub": pub})
            items.append({"title": "[桜都字幕组] 冰之城墙 [02][1080P]",
                          "torrent": "magnet:?xt=urn:btih:" + "9" * 40, "pub": "2026-04-13"})
            explicit = {"title": "冰之城牆「氷の城壁」S02E02 1080p",
                        "torrent": "magnet:?xt=urn:btih:" + "8" * 40, "pub": "2026-10-08"}
            items.append(explicit)
            def fake_search(site, title):
                # 第二季查询只命中第 2 集，不能阻止继续查询基础标题别名。
                return [explicit] if title == "冰之城墙 第二季" else list(items)
            missing = {(2, n): f"e{n}" for n in range(1, 14)}
            found, errors = vs.collect_work(root, work, missing, fake_search)
            self.assertEqual(errors, [])
            self.assertEqual(sorted(found), [(2, n) for n in range(1, 14)])
            self.assertEqual({c["source"] for c in found[(2, 2)]},
                             set(vs.SITES) | set(vs.EXTRA_SITES))
            # 不做质量/时效/数量截断：旧季无季号发布、同资源跨站副本全部保留。
            titles = [c["release_title"] for c in found[(2, 2)]]
            self.assertIn("[桜都字幕组] 冰之城墙 [02][1080P]", titles)
            self.assertGreater(len(found[(2, 2)]), 3)

    def test_split_year_root_maps_cumulative_episode_via_parent_bgm_index(self):
        with tempfile.TemporaryDirectory() as temp:
            repo = Path(temp)
            root = repo / "meta" / "2026"
            path = "动漫/2026年-秋季番/青之箱 第二季 (2026) {tmdb-207347}"
            folder = root / path
            (folder / "Season 02").mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>548156</bangumiid></tv>")
            work = {"id": "w", "title": "青之箱 第二季", "path": path, "year": "2026",
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": n, "aired": f"2026-12-{(n + 15):02d}"}
                        for n in range(1, 13)]}]}
            (root / vs.CATALOG).write_bytes(gzip.compress(
                json.dumps({"works": [work]}).encode()))
            (repo / "bangumi_tmdb.json").write_text(json.dumps({
                "548156": {"targets": [{"type": "tv", "id": 207347, "season": 2}],
                           "rules": [{"season": 2, "start": 26, "end": 26,
                                      "episodeStart": 1}]},
            }))
            self.assertEqual(vs.episode_offset(root, work), 25)
            self.assertEqual(vs.resolve_release(
                work, "[SweetSub][青之箱][37][1080P]", {2}, "2026-12-28", 25), (2, 12))
            missing = {(2, n): f"e{n}" for n in range(1, 13)}
            item = {"title": "[SweetSub][青之箱][37][1080P]",
                    "torrent": "magnet:?xt=urn:btih:" + "7" * 40,
                    "pub": "2026-12-28"}
            found, errors = vs.collect_work(
                root, work, missing, lambda site, title: [item])
            self.assertEqual(errors, [])
            self.assertEqual(sorted(found), [(2, 12)])
            self.assertNotIn((2, 37), found)

    def test_missing_nfo_bangumi_id_uses_tmdb_mapping(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            path = "动漫/2026年-秋季番/Example Show 第二季 (2026)"
            (root / path).mkdir(parents=True)
            (root / path / "tvshow.nfo").write_text("<tv><title>Example Show 第二季</title></tv>")
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "535669": {"targets": [{"type": "tv", "id": 283428, "season": 1}]},
                "665390": {"targets": [{"type": "tv", "id": 283428, "season": 2}]},
            }))
            work = {"id": "w", "title": "Example Show 第二季", "tmdb": "283428",
                    "path": path, "seasons": [{"season": 2, "episodes": [{"ep": 1}]}]}
            self.assertEqual(vs._work_bgm_id(root, work), "665390")
