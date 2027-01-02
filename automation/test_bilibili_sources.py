import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import bilibili_sources as BS
import video_sources as VS


class BilibiliSourcesTests(unittest.TestCase):
    def _work(self):
        return {
            "id": "w1", "title": "测试作品 第二季", "year": "2026",
            "path": "动漫/2026年-冬季番/测试作品 第二季 (2026)",
            "seasons": [{"season": 2, "episodes": [{"ep": n} for n in (1, 2, 3)]}],
        }

    def _fake_bangumi(self, cookies, keyword):
        return [{"season_id": 42, "title": "测试作品 第二季", "index_show": "全3话"}]

    def _fake_episodes(self, cookies, season_id):
        return [{"ep": n, "ep_id": 100 + n, "cid": 200 + n, "bvid": f"BV{n}",
                 "title": str(n), "long_title": f"标题{n}", "duration_ms": 1400000,
                 "pub_time": 1790000000} for n in (1, 2, 3)]

    def _fake_videos(self, cookies, keyword, page=1):
        if page != 1:
            return []
        return [
            {"bvid": "BVup", "title": "测试作品 第二季 4K修复 第2话",
             "duration": 1400, "author": "UP", "play": 99},
            {"bvid": "BVclip", "title": "测试作品 第二季 第2话 片段",
             "duration": 1400, "author": "UP", "play": 999},
            {"bvid": "BVfull", "title": "测试作品 第二季 全3话 4K",
             "duration": 50000, "author": "UP", "play": 999},
        ]

    def test_official_and_up_candidates_with_remaster_filtering(self):
        work = self._work()
        with mock.patch.object(BS, "search_bangumi", side_effect=self._fake_bangumi), \
             mock.patch.object(BS, "search_videos", side_effect=self._fake_videos), \
             mock.patch.object(BS, "season_episodes", side_effect=self._fake_episodes):
            found, errors = BS.collect_for_work(
                work, aliases=["测试作品 第二季", "测试作品"],
                wanted={(2, 1), (2, 2), (2, 3)}, cookies="",
                quality_fn=VS.quality_info)
        self.assertEqual(errors, [])
        self.assertEqual(sorted(found), [(2, 1), (2, 2), (2, 3)])
        first = found[(2, 1)][0]
        self.assertEqual(first["source"], "bilibili")
        self.assertTrue(first["direct"])
        self.assertEqual(first["episode"], 1)
        self.assertEqual(first["season"], 2)
        self.assertEqual(first["torrent_url"], "")
        self.assertEqual(first["bili_ep"]["ep_id"], 101)
        self.assertEqual(first["page_url"], "https://www.bilibili.com/bangumi/play/ep101")
        self.assertEqual(first["quality"]["platform"], "bilibili")
        ep2 = found[(2, 2)]
        titles = [c["release_title"] for c in ep2]
        self.assertIn("测试作品 第二季 4K修复 第2话", titles)
        self.assertNotIn("测试作品 第二季 第2话 片段", titles)
        self.assertNotIn("测试作品 第二季 全3话 4K", titles)
        self.assertTrue(any(c.get("remaster") and c["score"] == 20000 for c in ep2))

    def test_collect_work_sites_filter_runs_only_bilibili(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            wd = root / self._work()["path"]
            wd.mkdir(parents=True)
            (wd / "tvshow.nfo").write_text(
                "<tv><title>测试作品 第二季</title><originaltitle>Test Show S2</originaltitle></tv>",
                encoding="utf-8")
            missing = {(2, 1): "e1", (2, 2): "e2", (2, 3): "e3"}
            with mock.patch.object(VS, "search",
                                   side_effect=AssertionError("RSS must be skipped")) as patched, \
                 mock.patch.object(BS, "search_bangumi", side_effect=self._fake_bangumi), \
                 mock.patch.object(BS, "search_videos", side_effect=self._fake_videos), \
                 mock.patch.object(BS, "season_episodes", side_effect=self._fake_episodes):
                found, errors = VS.collect_work(
                    root, self._work(), missing, search_fn=patched,
                    sites=["bilibili"], bili_cookies="")
        self.assertEqual(errors, [])
        self.assertEqual(sorted(found), [(2, 1), (2, 2), (2, 3)])
        self.assertTrue(all(c["source"] == "bilibili"
                            for cands in found.values() for c in cands))

    def test_search_uses_search_page_referer(self):
        seen = {}

        class Resp:
            def read(self):
                return b'{"code":0,"data":{"result":[]}}'

        def fake_open(req, timeout=0):
            seen.update({k.lower(): v for k, v in req.header_items()})
            return Resp()

        with mock.patch.object(BS.urllib.request, "urlopen", fake_open):
            BS._get_json(BS.SEARCH + "?x=1", "ck")
        self.assertEqual(seen.get("referer"), "https://search.bilibili.com/")

    def test_anonymous_search_uses_buvid_and_retries_voucher(self):
        calls = []
        search_count = [0]

        def fake_get(url, cookies=None, timeout=20):
            calls.append((url, cookies))
            if url == BS.SPI:
                return {"code": 0, "data": {"b_3": "b3value", "b_4": "b4value"}}
            if BS.SEARCH in url:
                search_count[0] += 1
                if search_count[0] == 1:
                    return {"code": 0, "data": {"v_voucher": "voucher"}}
                return {"code": 0, "data": {"result": [
                    {"season_id": 7, "title": "<em>作品</em>"}]}}
            raise AssertionError(url)

        old = dict(BS._BUVID)
        BS._BUVID.update(at=0, cookies="")
        try:
            with mock.patch.object(BS, "_wbi_key", return_value="k"), \
                    mock.patch.object(BS, "_get_json", side_effect=fake_get), \
                    mock.patch.object(BS.time, "sleep", lambda *_: None):
                rows = BS.search_bangumi("", "作品")
        finally:
            BS._BUVID.update(old)
        self.assertEqual(rows[0]["season_id"], 7)
        search_calls = [c for c in calls if BS.SEARCH in c[0]]
        self.assertGreaterEqual(len(search_calls), 2)
        self.assertTrue(all("buvid3=b3value" in str(c[1]) for c in search_calls))

    def test_cookie_config_env_and_explicit_override(self):
        with mock.patch.dict(os.environ, {"ANIFIN_BILI_COOKIES": "env-ck",
                                          "BILIBILI_COOKIES": ""}, clear=False):
            self.assertEqual(BS.configured_cookies(), "env-ck")
            self.assertEqual(BS.configured_cookies("explicit-ck"), "explicit-ck")
            self.assertEqual(BS.configured_cookies(""), "")

    def test_nfo_season_matching_rejects_spinoff_and_keeps_correct_season(self):
        import datetime as dt
        work = {
            "title": "全职法师", "season_number": 7, "season_label": "第七季",
            "seasons": [{"season": 7, "episodes": [
                {"ep": i, "aired": (dt.date(2026, 5, 13) + dt.timedelta(days=7 * (i - 1))).isoformat()}
                for i in range(1, 13)]}],
        }
        fetched = []

        def fake_search(cookies, keyword):
            if "全职法师" in keyword:
                return [{"season_id": 5864, "title": "全职法师Q版小剧场"},
                        {"season_id": 9999, "title": "全职法师 第七季"}]
            return []

        def fake_eps(cookies, sid):
            fetched.append(sid)
            base = dt.datetime(2026, 5, 13, tzinfo=dt.timezone.utc)
            return [{"ep": i, "ep_id": 500 + i, "cid": 800 + i, "bvid": f"BV{i}",
                     "title": i, "long_title": "", "duration_ms": 1400000,
                     "pub_time": int((base + dt.timedelta(days=7 * (i - 1))).timestamp())}
                    for i in range(1, 13)]

        with mock.patch.object(BS, "search_bangumi", side_effect=fake_search), \
             mock.patch.object(BS, "search_videos", return_value=[]), \
             mock.patch.object(BS, "season_episodes", side_effect=fake_eps):
            found, errors = BS.collect_for_work(work, cookies="")
        self.assertEqual(errors, [])
        self.assertEqual(fetched, [9999])
        self.assertEqual(sorted(found), [(7, i) for i in range(1, 13)])
        cand = found[(7, 1)][0]
        self.assertEqual(cand["bili_ep"]["season_id"], 9999)
        self.assertEqual(cand["quality"]["group"], "B站")

    def test_up_talk_and_radio_candidates_are_rejected(self):
        import datetime as dt
        work = {
            "title": "测试旧番 第二季", "season_number": 2, "season_label": "第二季",
            "seasons": [{"season": 2, "episodes": [
                {"ep": 1, "aired": "2022-04-01"},
                {"ep": 2, "aired": "2022-04-08"},
            ]}],
        }
        base = dt.datetime(2026, 1, 1, 12, tzinfo=dt.timezone.utc)

        def fake_eps(cookies, sid):
            return [{"ep": i, "ep_id": 700 + i, "cid": 800 + i, "bvid": f"BV{i}",
                     "title": i, "long_title": "", "duration_ms": 1400000,
                     "pub_time": int(base.timestamp())}
                    for i in (1, 2)]

        def fake_videos(cookies, keyword, page=1):
            if page != 1:
                return []
            return [
                {"bvid": "BVgood", "title": "测试旧番 第二季 第2话",
                 "duration": 1400, "author": "UP", "play": 100},
                {"bvid": "BVtalk", "title": "测试旧番 第二季 第2话 配音后谈",
                 "duration": 1400, "author": "UP", "play": 999},
                {"bvid": "BVradio", "title": "测试旧番 第二季 广播第2回",
                 "duration": 1400, "author": "UP", "play": 999},
                {"bvid": "BVinterview", "title": "测试旧番 第二季 主创访谈 第2集",
                 "duration": 1400, "author": "UP", "play": 999},
            ]

        with mock.patch.object(BS, "search_bangumi",
                               return_value=[{"season_id": 777, "title": "测试旧番 第二季"}]), \
             mock.patch.object(BS, "season_episodes", side_effect=fake_eps), \
             mock.patch.object(BS, "search_videos", side_effect=fake_videos):
            found, errors = BS.collect_for_work(work, cookies="")
        self.assertEqual(errors, [])
        titles = [c["release_title"] for c in found[(2, 2)]]
        self.assertIn("测试旧番 第二季 第2话", titles)
        self.assertNotIn("测试旧番 第二季 第2话 配音后谈", titles)
        self.assertNotIn("测试旧番 第二季 广播第2回", titles)
        self.assertNotIn("测试旧番 第二季 主创访谈 第2集", titles)

    def test_seasonless_wrong_season_dates_are_rejected(self):
        import datetime as dt
        work = {
            "title": "一人之下", "season_number": 6, "season_label": "第六季",
            "seasons": [{"season": 6, "episodes": [
                {"ep": i, "aired": (dt.date(2026, 1, 2) + dt.timedelta(days=7 * (i - 1))).isoformat()}
                for i in range(1, 27)]}],
        }

        def eps_for(year):
            base = dt.datetime(year, 1, 2, 10, tzinfo=dt.timezone.utc)
            if year == 2016:
                base = dt.datetime(2016, 7, 8, 10, tzinfo=dt.timezone.utc)
            return [{"ep": i, "ep_id": i, "cid": i, "bvid": f"BV{year}{i}",
                     "title": i, "long_title": "", "duration_ms": 1400000,
                     "pub_time": int((base + dt.timedelta(days=7 * (i - 1))).timestamp())}
                    for i in range(1, 27)]

        def fake_search(cookies, keyword):
            return [{"season_id": 5050, "title": "一人之下"},
                    {"season_id": 6060, "title": "一人之下"}]

        with mock.patch.object(BS, "search_bangumi", side_effect=fake_search), \
             mock.patch.object(BS, "search_videos", return_value=[]), \
             mock.patch.object(BS, "season_episodes",
                               side_effect=lambda c, sid: eps_for(2016 if sid == 5050 else 2026)):
            found, errors = BS.collect_for_work(work, cookies="")
        self.assertEqual(errors, [])
        self.assertEqual(sorted(found), [(6, i) for i in range(1, 27)])
        self.assertTrue(all(cands[0]["bili_ep"]["season_id"] == 6060
                            for cands in found.values()))

    def test_validate_episodes_late_allowed_early_rejected(self):
        import datetime as dt
        expected = {
            i: (dt.date(2022, 4, 1) + dt.timedelta(days=7 * (i - 1))).isoformat()
            for i in range(1, 4)
        }
        base = dt.datetime(2025, 1, 15, 12, tzinfo=dt.timezone.utc)
        late = [{"ep": i, "pub_time": int((base + dt.timedelta(days=7 * (i - 1))).timestamp())}
                for i in range(1, 4)]
        self.assertIsNotNone(BS._validate_bili_episodes(late, expected))
        early_base = dt.datetime(2021, 12, 1, 12, tzinfo=dt.timezone.utc)
        early = [{"ep": i, "pub_time": int((early_base + dt.timedelta(days=7 * (i - 1))).timestamp())}
                 for i in range(1, 4)]
        self.assertIsNone(BS._validate_bili_episodes(early, expected))
        tolerance = [{"ep": i, "pub_time": int((dt.datetime(2022, 3, 27, 12, tzinfo=dt.timezone.utc)
                                                + dt.timedelta(days=7 * (i - 1))).timestamp())}
                     for i in range(1, 4)]
        self.assertIsNotNone(BS._validate_bili_episodes(tolerance, expected))
        expected10 = {i: "2022-04-01" for i in range(1, 11)}
        self.assertIsNone(BS._validate_bili_episodes(
            [{"ep": i, "pub_time": int(base.timestamp())} for i in range(1, 14)], expected10))

    def test_merge_preserves_existing_order_and_appends_bilibili(self):
        import backfill_bilibili_sources as BB
        old = [{"source": "nyaa", "release_title": "old-high", "score": 1025},
               {"source": "dmhy", "release_title": "old-low", "score": 500}]
        new = [
            {"source": "bilibili", "release_title": "up", "score": 0,
             "bili_ep": {"bvid": "BV2", "play": 10}, "page_url": "https://x/BV2"},
            {"source": "bilibili", "release_title": "remaster", "score": 20000,
             "bili_ep": {"bvid": "BV1", "play": 100}, "page_url": "https://x/BV1"},
        ]
        merged = BB.merge_sources(old, new)
        self.assertEqual([c["release_title"] for c in merged],
                         ["old-high", "old-low", "remaster", "up"])
        self.assertEqual(BB.merge_sources(merged, new), merged)


if __name__ == "__main__":
    unittest.main()
