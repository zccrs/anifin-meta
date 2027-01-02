import datetime as dt
import gzip
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import sync_bangumi as S


class FakeAPI:
    def subjects(self, year, index):
        return [{"id": 12, "name": "Test", "name_cn": "测试番剧", "platform": "TV",
                 "date": "2026-10-01", "summary": "简介", "tags": [], "rating": {},
                 "images": {}, "nsfw": False}]

    def episodes(self, subject):
        return [{"id": 1, "ep": 1, "airdate": "2026-10-01", "name": "第一集", "desc": "内容"},
                {"id": 2, "ep": 2, "airdate": "2026-10-20", "name": "第二集", "desc": ""},
                {"id": 3, "ep": 3, "airdate": "2027-01-01", "name": "未来", "desc": ""}]

    def translate(self, value):
        return value

    def poster(self, url):
        raise AssertionError("unexpected poster")


class SyncTest(unittest.TestCase):
    def test_quarter_boundary(self):
        self.assertEqual(S.quarter_dates(2026, 3), ("2026-10-01", "2027-01-01"))
        self.assertEqual(S.quarters(dt.date(2027, 1, 1)), [(2026, 3), (2027, 0), (2027, 1)])

    def test_december_preview_uses_next_winter_season_tag(self):
        date = dt.date(2026, 12, 27)
        self.assertEqual(S.quarter(date), "2026年-秋季番")
        self.assertEqual(S.quarter(date, [{"name": "2027年1月"}]), "2027年-冬季番")
        self.assertEqual(S.quarter(date, ["2027年1月"]), "2027年-冬季番")
        self.assertEqual(S.quarter(date, [{"name": "2026年12月"}]), "2026年-秋季番")
        self.assertEqual(S.quarter(dt.date(2027, 1, 5), [{"name": "2027年1月"}]),
                         "2027年-冬季番")

    def test_new_december_preview_work_is_filed_under_next_winter_quarter(self):
        class PreviewAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 718694, "name": "スピリットサークル", "name_cn": "魂环",
                         "platform": "TV", "date": "2026-12-27", "summary": "简介",
                         "tags": [{"name": "2027年1月"}], "rating": {},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "2026-12-27",
                         "name": "第一集", "desc": ""}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, notes = S.sync(root, PreviewAPI(), dt.date(2026, 12, 28),
                                   tracked=set(), periods=[(2026, 3)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            work = cat["works"][0]
            path = "动漫/2027年-冬季番/魂环 (2027)"
            self.assertEqual(work["path"], path)
            self.assertEqual(work["year"], "2027")
            self.assertEqual(work["quarters"], ["2027年-冬季番"])
            self.assertIn(path + "/tvshow.nfo", writes)
            self.assertIn("<year>2027</year>", writes[path + "/tvshow.nfo"].decode())
            self.assertIn(path + "/Season 01/魂环 - S01E01.strm", writes)
            self.assertFalse(any("cross-quarter" in note for note in notes))

    def test_existing_next_winter_work_updates_during_december_quarter(self):
        class PreviewAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 718694, "name": "スピリットサークル", "name_cn": "魂环",
                         "platform": "TV", "date": "2026-12-27", "summary": "简介",
                         "tags": [{"name": "2027年1月"}], "rating": {},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "2026-12-27",
                         "name": "第一集", "desc": ""}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2027年-冬季番/魂环 (2027)"
            work = {"id": "abc123", "title": "魂环", "year": "2027", "episodes": 0,
                    "path": path, "seasons": [{"season": 1, "episodes": []}]}
            (root / S.CAT).write_bytes(gzip.compress(
                json.dumps({"count": 1, "works": [work]}, ensure_ascii=False).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text(
                "<tv><bangumiid>718694</bangumiid></tv>", encoding="utf-8")
            writes, notes = S.sync(root, PreviewAPI(), dt.date(2026, 12, 28),
                                   tracked=set(), periods=[(2026, 3)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            eps = cat["works"][0]["seasons"][0]["episodes"]
            self.assertEqual([e["ep"] for e in eps], [1])
            self.assertIn(path + "/Season 01/魂环 - S01E01.strm", writes)
            self.assertFalse(any("cross-quarter" in note for note in notes))

    def test_chinese_compound_season_number(self):
        self.assertEqual(S.season_num("辛普森一家 第三十三季"), 33)
        self.assertEqual(S.season_num("恶搞之家 第二十三季"), 23)
        self.assertEqual(S.season_num("作品 第十二季"), 12)

    def test_standalone_special_does_not_claim_series_metadata(self):
        class SpecialAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 592718, "name": "The Simpsons The Past and the Furious",
                         "name_cn": "辛普森一家：过去与狂暴", "platform": "WEB",
                         "date": "2025-02-12", "summary": "", "tags": [{"name": "欧美"}],
                         "rating": {}, "images": {}, "nsfw": False}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "592718": {"targets": [{"type": "tv", "id": 456, "season": 1}]},
            }))
            writes, _ = S.sync(root, SpecialAPI(), dt.date(2026, 12, 30),
                               tracked=set(), periods=[(2025, 0)])
            work = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertNotIn("series_id", work)
            self.assertNotIn("series_title", work)
            self.assertNotIn("season_number", work)
            self.assertEqual(work["tmdb"], "456")
            self.assertEqual([s["season"] for s in work["seasons"]], [1])

    def test_new_work_keeps_declared_season_number(self):
        class SeasonAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 465871, "name": "Harley Quinn Season 5",
                         "name_cn": "哈莉·奎茵 第五季", "platform": "WEB",
                         "date": "2025-01-16", "summary": "简介",
                         "tags": [{"name": "欧美"}], "rating": {},
                         "images": {}, "nsfw": False}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, notes = S.sync(root, SeasonAPI(), dt.date(2026, 12, 30),
                                   tracked=set(), periods=[(2025, 0)])
            work = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertEqual(work["title"], "哈莉·奎茵 第五季")
            self.assertEqual(work["season_number"], 5)
            self.assertEqual(work["season_label"], "第五季")
            self.assertEqual(work["series_title"], "哈莉·奎茵")
            self.assertEqual([s["season"] for s in work["seasons"]], [5])
            self.assertEqual([e["ep"] for e in work["seasons"][0]["episodes"]], [1, 2])
            self.assertIn("动漫/2025年-冬季番/哈莉·奎茵 第五季 (2025)/Season 05/哈莉·奎茵 第五季 - S05E02.strm",
                          writes)
            self.assertFalse(any("skip season-number mismatch" in note for note in notes))

    def test_s1_subject_is_not_merged_into_existing_s2_alias(self):
        class S1API(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 533466, "name": "Common Side Effects",
                         "name_cn": "常见副作用", "platform": "TV",
                         "date": "2025-02-02", "summary": "简介",
                         "tags": [{"name": "欧美"}], "rating": {},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": i, "ep": i, "airdate": f"2025-02-{i + 1:02d}",
                         "name": f"第{i}集", "desc": ""} for i in range(1, 11)]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            s2_path = "动漫/2027年-冬季番/常见副作用 第二季 (2027)"
            s2 = {"id": "04b968bf2be4", "title": "常见副作用 第二季", "year": "2027",
                  "path": s2_path, "episodes": 0, "tmdb": "228878",
                  "series_id": "tmdb:228878", "series_title": "常见副作用",
                  "season_number": 2, "season_label": "第二季",
                  "genres": ["欧美"], "seasons": [{"season": 2, "episodes": []}]}
            (root / S.CAT).write_bytes(gzip.compress(
                json.dumps({"count": 1, "works": [s2]}).encode()))
            (root / s2_path).mkdir(parents=True)
            (root / s2_path / "tvshow.nfo").write_text(
                "<tv><title>常见副作用 第二季</title><originaltitle>常见副作用</originaltitle>"
                "<season_number>2</season_number><series_id>tmdb:228878</series_id>"
                "<series_title>常见副作用</series_title><bangumiid>548866</bangumiid></tv>")
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "533466": {"targets": [{"type": "tv", "id": 228878, "season": 1}]},
                "548866": {"targets": [{"type": "tv", "id": 228878, "season": 2}]},
            }))
            writes, notes = S.sync(root, S1API(), dt.date(2026, 12, 30),
                                   tracked=set(), periods=[(2025, 0)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            added = next(w for w in cat["works"] if w["id"] != s2["id"])
            path = "动漫/2025年-冬季番/常见副作用 第一季 (2025)"
            self.assertEqual(added["path"], path)
            self.assertEqual(added["title"], "常见副作用 第一季")
            self.assertEqual(added["season_number"], 1)
            self.assertEqual(added["season_label"], "第一季")
            self.assertEqual(added["series_title"], "常见副作用")
            self.assertEqual(added["series_id"], "tmdb:228878")
            self.assertEqual(added["tmdb"], "228878")
            self.assertEqual([s["season"] for s in added["seasons"]], [1])
            self.assertEqual(len(added["seasons"][0]["episodes"]), 10)
            nfo = writes[path + "/tvshow.nfo"].decode()
            self.assertIn("<series_id>tmdb:228878</series_id>", nfo)
            self.assertIn("<series_title>常见副作用</series_title>", nfo)
            self.assertIn("<season_number>1</season_number>", nfo)
            self.assertIn("<season_label>第一季</season_label>", nfo)
            self.assertIn("<tmdbid>228878</tmdbid>", nfo)
            self.assertIn(path + "/Season 01/常见副作用 - S01E10.strm", writes)
            self.assertFalse(any("cross-quarter" in note for note in notes))

    def test_require_tag_and_platform_filter(self):
        class TagAPI(FakeAPI):
            def subjects(self, year, index):
                return [
                    {"id": 1, "name": "JP", "name_cn": "日本番", "platform": "TV",
                     "date": "2025-01-01", "summary": "", "tags": [{"name": "日本"}],
                     "rating": {}, "images": {}, "nsfw": False},
                    {"id": 2, "name": "US", "name_cn": "欧美番", "platform": "TV",
                     "date": "2025-01-02", "summary": "", "tags": [{"name": "欧美"}],
                     "rating": {}, "images": {}, "nsfw": False},
                    {"id": 3, "name": "Movie", "name_cn": "欧美电影", "platform": "剧场版",
                     "date": "2025-01-03", "summary": "", "tags": [{"name": "欧美"}],
                     "rating": {}, "images": {}, "nsfw": False},
                ]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, TagAPI(), dt.date(2026, 12, 30), tracked=set(),
                               periods=[(2025, 0)], required_tags={"欧美"},
                               platforms={"TV"})
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            self.assertEqual([w["title"] for w in cat["works"]], ["欧美番"])

    def test_new_work_and_idempotence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            opts = dict(tracked=set(), periods=[(2026, 3)])
            writes, _ = S.sync(root, FakeAPI(), dt.date(2026, 12, 1), **opts)
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            self.assertEqual(len(cat["works"]), 1)
            self.assertEqual(len(cat["works"][0]["seasons"][0]["episodes"]), 2)
            self.assertEqual(sum(x.endswith(".strm") for x in writes), 2)
            self.assertEqual(sum(x.endswith(".nfo") for x in writes), 3)
            for name, data in writes.items():
                dest = root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            opts["tracked"] = set(writes)
            again, _ = S.sync(root, FakeAPI(), dt.date(2026, 12, 1), **opts)
            self.assertEqual(again, {})

    def test_historical_subject_includes_undated_episodes(self):
        class UndatedAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 549976, "name": "Family Guy Season 23",
                         "name_cn": "恶搞之家 第二十三季", "platform": "TV",
                         "date": "2025-02-16", "summary": "简介",
                         "tags": [{"name": "欧美"}], "rating": {},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "", "name": "第一集", "desc": ""},
                        {"id": 2, "ep": 2, "airdate": "", "name": "第二集", "desc": ""}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, UndatedAPI(), dt.date(2026, 12, 30),
                               tracked=set(), periods=[(2025, 3)])
            work = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertEqual(work["episodes"], 2)
            self.assertEqual([e["aired"] for e in work["seasons"][0]["episodes"]], ["", ""])

    def test_current_year_subject_skips_undated_episodes(self):
        class UndatedAPI(FakeAPI):
            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "", "name": "第一集", "desc": ""}]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, UndatedAPI(), dt.date(2026, 12, 30),
                               tracked=set(), periods=[(2026, 3)])
            work = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertEqual(work["episodes"], 0)
            self.assertEqual(work["seasons"][0]["episodes"], [])

    def test_episode_number_prefers_season_ep_over_cumulative_sort(self):
        raw = {"ep": 12, "sort": 37, "airdate": "2026-12-27", "name": "私の彼氏は"}
        episodes = [{"ep": i, "sort": 25 + i} for i in range(1, 13)]
        self.assertEqual(S.episode_number(raw, episodes), 12)
        self.assertEqual(
            S.source_episode(FakeAPI(), raw, dt.date(2026, 12, 28), episodes)["ep"], 12)

    def test_episode_number_converts_cumulative_sort_without_ep(self):
        episodes = [{"ep": i, "sort": 25 + i} for i in range(1, 12)]
        episodes.append({"sort": 37, "airdate": "2026-12-27", "name": "私の彼氏は"})
        self.assertEqual(S.episode_number(episodes[-1], episodes), 12)

    def test_episode_number_keeps_sort_without_offset_evidence(self):
        self.assertEqual(S.episode_number({"sort": 2}), 2)

    def test_cumulative_sort_does_not_add_wrong_episode_number(self):
        class CumulativeAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 12, "name": "Test S2", "name_cn": "测试番剧 第二季",
                         "platform": "TV", "date": "2026-10-01", "summary": "简介",
                         "tags": [], "rating": {}, "images": {}, "nsfw": False}]

            def episodes(self, subject):
                rows = [{"id": i, "ep": i, "sort": 25 + i, "airdate": f"2026-10-{i:02d}",
                         "name": f"第{i}集", "desc": ""} for i in range(1, 12)]
                rows.append({"id": 12, "sort": 37, "airdate": "2026-12-27",
                             "name": "第十二集", "desc": ""})
                return rows

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/测试番剧 第二季 (2026)"
            work = {"id": "abc123", "title": "测试番剧 第二季", "year": "2026",
                    "episodes": 11, "path": path,
                    "seasons": [{"season": 2, "episodes": [
                        {"ep": i, "name": f"第{i}集", "aired": f"2026-10-{i:02d}"}
                        for i in range(1, 12)]}]}
            (root / S.CAT).write_bytes(gzip.compress(
                json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            writes, _ = S.sync(root, CumulativeAPI(), dt.date(2026, 12, 28),
                               tracked=set(), periods=[(2026, 3)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            eps = cat["works"][0]["seasons"][0]["episodes"]
            self.assertEqual([e["ep"] for e in eps], list(range(1, 13)))
            self.assertIn(path + "/Season 02/测试番剧 第二季 - S02E12.strm", writes)
            self.assertFalse(any("E37" in name for name in writes))

    def test_skips_upstream_duplicate_episode_identity(self):
        class DupAPI(FakeAPI):
            def episodes(self, subject):
                return [
                    {"id": 1, "ep": 1, "airdate": "2026-10-01", "name": "第一集", "desc": ""},
                    {"id": 2, "ep": 2, "airdate": "2026-10-08", "name": "第二集", "desc": ""},
                    {"id": 3, "ep": 3, "airdate": "2026-10-01", "name": "第一集", "desc": ""},
                    {"id": 4, "ep": 4, "airdate": "2026-10-15", "name": "第四集", "desc": "另一集"},
                ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, DupAPI(), dt.date(2026, 12, 1),
                               tracked=set(), periods=[(2026, 3)])
            eps = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]["seasons"][0]["episodes"]
            self.assertEqual([e["ep"] for e in eps], [1, 2, 4])
            self.assertFalse(any("S01E03" in name for name in writes))

    def test_preserves_curated_episodes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            work = {"id": "abc123", "title": "测试番剧", "year": "2026", "episodes": 1,
                    "path": "动漫/2026年-秋季番/测试番剧 (2026)",
                    "seasons": [{"season": 1, "episodes": [{"ep": 1, "name": "人工修正"}]}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            writes, _ = S.sync(root, FakeAPI(), dt.date(2026, 12, 1), tracked=set(), periods=[(2026, 3)])
            new = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertEqual(new["seasons"][0]["episodes"][0]["name"], "人工修正")
            self.assertEqual(new["seasons"][0]["episodes"][1]["name"], "第二集")

    def test_updates_second_season_of_multi_season_work(self):
        class MultiAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 12, "name": "Test S2", "name_cn": "测试番剧 第二季",
                         "platform": "TV", "date": "2026-10-01", "summary": "简介",
                         "tags": [], "rating": {}, "images": {}, "nsfw": False}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/测试番剧 (2026)"
            work = {"id": "abc123", "title": "测试番剧", "year": "2026", "episodes": 1,
                    "path": path,
                    "seasons": [{"season": 1, "episodes": [{"ep": 1, "name": "第一季第一集"}]},
                                {"season": 2, "episodes": []}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            tracked = {
                path + "/Season 01/测试番剧 - S01E01.strm",
                path + "/Season 02/测试番剧 - S02E01.strm",
            }
            writes, notes = S.sync(root, MultiAPI(), dt.date(2026, 12, 1),
                                   tracked=set(), periods=[(2026, 3)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            s2 = next(s for s in cat["works"][0]["seasons"] if s["season"] == 2)
            self.assertEqual([e["ep"] for e in s2["episodes"]], [1, 2])
            self.assertIn(path + "/Season 02/测试番剧 第二季 - S02E02.strm", writes)
            self.assertIn(b"/S02E02", writes[path + "/Season 02/测试番剧 第二季 - S02E02.strm"])
            self.assertFalse(any("skip multi-season" in n for n in notes))

    def test_new_episode_prefix_uses_chinese_subject_name_not_known_romanized(self):
        class RomanPrefixAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 12, "name": "Fanren Xiu Xian Zhuan Chu Ru Xing Hai",
                         "name_cn": "凡人修仙传 初入星海", "platform": "TV",
                         "date": "2026-10-01", "summary": "简介", "tags": [],
                         "rating": {}, "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [
                    {"id": 1, "ep": 1, "airdate": "2026-10-01", "name": "第一集", "desc": ""},
                    {"id": 2, "ep": 2, "airdate": "2026-10-08", "name": "第二集", "desc": ""},
                ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/凡人修仙传 初入星海 (2026)"
            work = {"id": "abc123", "title": "凡人修仙传 初入星海", "year": "2026",
                    "episodes": 1, "path": path,
                    "seasons": [{"season": 1, "episodes": [{"ep": 1, "name": "第一集"}]}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            tracked = {path + "/Season 01/Fanren Xiu Xian Zhuan Chu Ru Xing Hai - S01E01.strm"}
            writes, _ = S.sync(root, RomanPrefixAPI(), dt.date(2026, 12, 1),
                               tracked=tracked, periods=[(2026, 3)])
            self.assertIn(path + "/Season 01/凡人修仙传 初入星海 - S01E02.strm", writes)
            self.assertNotIn(path + "/Season 01/凡人修仙传 初入星海 - S01E01.strm", writes)
            self.assertFalse(any("Fanren" in name and "E02" in name for name in writes))

    def test_new_episode_prefix_falls_back_to_original_name_without_name_cn(self):
        class NoChineseNameAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 12, "name": "Roman Title", "name_cn": "",
                         "platform": "TV", "date": "2026-10-01", "summary": "简介",
                         "tags": [], "rating": {}, "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "2026-10-01",
                         "name": "第一集", "desc": ""}]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/中文展示名 (2026)"
            work = {"id": "abc123", "title": "中文展示名", "year": "2026",
                    "episodes": 0, "path": path,
                    "seasons": [{"season": 1, "episodes": []}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            writes, _ = S.sync(root, NoChineseNameAPI(), dt.date(2026, 12, 1),
                               tracked=set(), periods=[(2026, 3)])
            self.assertIn(path + "/Season 01/Roman Title - S01E01.strm", writes)

    def test_new_episode_prefix_preserves_existing_chinese_prefix(self):
        class PreserveAPI(FakeAPI):
            def episodes(self, subject):
                return [
                    {"id": 1, "ep": 1, "airdate": "2026-10-01", "name": "第一集", "desc": ""},
                    {"id": 2, "ep": 2, "airdate": "2026-10-08", "name": "第二集", "desc": ""},
                ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/测试番剧 (2026)"
            work = {"id": "abc123", "title": "测试番剧 第二季", "year": "2026",
                    "episodes": 1, "path": path,
                    "seasons": [{"season": 1, "episodes": [{"ep": 1, "name": "第一集"}]}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            tracked = {path + "/Season 01/测试番剧 - S01E01.strm"}
            writes, _ = S.sync(root, PreserveAPI(), dt.date(2026, 12, 1),
                               tracked=tracked, periods=[(2026, 3)])
            self.assertIn(path + "/Season 01/测试番剧 - S01E02.strm", writes)

    def test_pagination_rejects_missing_and_duplicate_data(self):
        api = S.API()
        with patch.object(api, "request", side_effect=[b'{"total":2,"data":[{"id":1}]}',
                                                       b'{"total":2,"data":[]}']):
            with self.assertRaises(ValueError):
                api.pages("https://example.test")
        with patch.object(api, "request", side_effect=[b'{"total":2,"data":[{"id":1}]}',
                                                       b'{"total":2,"data":[{"id":1}]}']):
            with self.assertRaises(ValueError):
                api.pages("https://example.test")

    def test_source_id_prevents_duplicate_alias_mapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = "动漫/2026年-秋季番/旧译名 (2026)"
            work = {"id": "abc123", "title": "旧译名", "year": "2026", "episodes": 0,
                    "path": path, "seasons": [{"season": 1, "episodes": []}]}
            (root / S.CAT).write_bytes(gzip.compress(json.dumps({"count": 1, "works": [work]}).encode()))
            folder = root / path
            folder.mkdir(parents=True)
            (folder / "tvshow.nfo").write_text("<tv><bangumiid>12</bangumiid></tv>")
            writes, _ = S.sync(root, FakeAPI(), dt.date(2026, 12, 1),
                               tracked=set(), periods=[(2026, 3)])
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            self.assertEqual(len(cat["works"]), 1)
            self.assertEqual(cat["works"][0]["title"], "旧译名")

    def test_timeout_retries(self):
        api = S.API()
        with patch("urllib.request.urlopen", side_effect=TimeoutError()) as urlopen, patch("time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "network failure"):
                api.request("https://example.test")
            self.assertEqual(urlopen.call_count, 4)

    def test_timeout_retries_respect_attempts(self):
        api = S.API()
        with patch("urllib.request.urlopen", side_effect=TimeoutError()) as urlopen, patch("time.sleep"):
            with self.assertRaisesRegex(RuntimeError, "network failure"):
                api.request("https://example.test", attempts=2)
            self.assertEqual(urlopen.call_count, 2)

    def test_translation_degrades_when_upstream_unavailable(self):
        with patch.dict("os.environ", {"AI_API_KEY": "key", "AI_MODEL": "model",
                                       "AI_API_BASE": "https://ai.example/v1"}):
            api = S.API()
            with patch.object(api, "request", side_effect=RuntimeError("upstream HTTP 429")) as req:
                self.assertEqual(api.translate("Hello"), "Hello")
                self.assertEqual(api.translate("World"), "World")
                self.assertEqual(req.call_count, 1)
            self.assertTrue(api.translation_disabled)
            self.assertTrue(any("HTTP 429" in n for n in api.notes))

    def test_request_retries_network_and_5xx_with_5_15_45_backoff(self):
        api = S.API()
        sleeps = []
        err_502 = S.urllib.error.HTTPError("https://api.bgm.tv/x", 502, "Bad Gateway", {}, None)
        with patch.object(S.urllib.request, "urlopen",
                          side_effect=[TimeoutError("t1"), S.urllib.error.URLError("u2"), err_502, TimeoutError("t4")]), \
             patch.object(S.time, "sleep", side_effect=sleeps.append):
            with self.assertRaises(RuntimeError) as ctx:
                api.request("https://api.bgm.tv/x")
        self.assertIn("TimeoutError", str(ctx.exception))
        self.assertEqual(sleeps, [5, 15, 45])

    def test_request_retries_non_bangumi_429_with_backoff(self):
        api = S.API()
        sleeps = []
        err_429 = S.urllib.error.HTTPError("https://ai.example/v1", 429, "Too Many Requests", {}, None)
        with patch.object(S.urllib.request, "urlopen", side_effect=err_429) as urlopen, \
             patch.object(S.time, "sleep", side_effect=sleeps.append):
            with self.assertRaises(RuntimeError) as ctx:
                api.request("https://ai.example/v1", bangumi=False,
                            attempts=4, min_retry_delay=10)
        self.assertEqual(str(ctx.exception), "upstream HTTP 429")
        self.assertEqual(urlopen.call_count, 4)
        self.assertEqual(sleeps, [10, 20, 30])

    def test_request_fails_fast_on_long_retry_after(self):
        api = S.API()
        sleeps = []
        body = io.BytesIO(json.dumps({"error": {
            "type": "FreeUsageLimitError", "message": "Free usage limit reached"}}).encode())
        err_429 = S.urllib.error.HTTPError(
            "https://opencode.ai/inference/openai/v1/chat/completions",
            429, "Too Many Requests", {"Retry-After": "3661"}, body)
        with patch.object(S.urllib.request, "urlopen", side_effect=err_429) as urlopen, \
             patch.object(S.time, "sleep", side_effect=sleeps.append):
            with self.assertRaises(S.UpstreamError) as ctx:
                api.request("https://opencode.ai/inference/openai/v1/chat/completions",
                            attempts=4, min_retry_delay=10, max_retry_wait=30)
        self.assertEqual(str(ctx.exception), "upstream HTTP 429")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(ctx.exception.retry_after, 3661)
        self.assertEqual(ctx.exception.error_type, "FreeUsageLimitError")
        self.assertEqual(urlopen.call_count, 1)
        self.assertEqual(sleeps, [])

    def test_request_retries_moderate_retry_after(self):
        api = S.API()
        sleeps = []
        body = io.BytesIO(b'{"error":{"type":"RateLimitError"}}')
        err_429 = S.urllib.error.HTTPError(
            "https://ai.example/v1/chat/completions", 429, "Too Many Requests",
            {"Retry-After": "60"}, body)
        with patch.object(S.urllib.request, "urlopen",
                          side_effect=[err_429, io.BytesIO(b'{"ok": true}')]) as urlopen, \
             patch.object(S.time, "sleep", side_effect=sleeps.append):
            result = api.request("https://ai.example/v1/chat/completions",
                                 attempts=2, min_retry_delay=10)
        self.assertEqual(result, b'{"ok": true}')
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(sleeps, [60])

    def test_translation_records_retry_after_and_provider_error(self):
        with patch.dict("os.environ", {
                "AI_API_KEY": "key", "AI_MODEL": "hy4-flash-free",
                "AI_API_BASE": "https://ai.example/v1"}):
            api = S.API()
            err = S.UpstreamError("upstream HTTP 429", status=429, retry_after=3661,
                                  error_type="FreeUsageLimitError")
            with patch.object(api, "request", side_effect=err) as request:
                self.assertEqual(api.translate("Hello"), "Hello")
        self.assertEqual(request.call_count, 1)
        self.assertEqual(api.last_translation_status, 429)
        self.assertEqual(api.last_translation_retry_after, 3661)
        self.assertEqual(api.last_translation_error_type, "FreeUsageLimitError")
        note = api.notes[-1]
        self.assertIn("upstream HTTP 429", note)
        self.assertIn("FreeUsageLimitError", note)
        self.assertIn("retry_after=3661s", note)

    def test_constructor_accepts_endpoint_overrides(self):
        with patch.dict("os.environ", {
                "AI_API_KEY": "env-key", "AI_MODEL": "env-model",
                "AI_API_BASE": "https://env.example/v1"}):
            api = S.API(ai_base="https://alt.example/v1/", ai_key="alt-key",
                        ai_model="alt-model")
        self.assertEqual(api.ai_base, "https://alt.example/v1")
        self.assertEqual(api.ai_key, "alt-key")
        self.assertEqual(api.ai_model, "alt-model")

    def test_theatrical_movie_uses_movie_library_and_root_strm(self):
        class MovieAPI(FakeAPI):
            def subjects(self, year, index):
                return [{
                    "id": 999001, "platform": "剧场版", "date": "2011-08-27",
                    "name": "劇場版テスト", "name_cn": "测试剧场版",
                    "summary": "一部测试剧场版动画简介。",
                    "rating": {"score": 8.2}, "tags": [{"name": "剧场版"}],
                    "images": {"large": "https://bgm.example/poster.jpg"},
                }]

            def poster(self, url):
                return "poster.jpg", b"\xff\xd8\xff\xe0"

            def episodes(self, subject):
                raise AssertionError("movies should not fetch episodes")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, MovieAPI(), dt.date(2026, 12, 28), tracked=set(), periods=[(2011, 2)])
            base = "电影/测试剧场版 (2011)"
            self.assertIn(base + "/movie.nfo", writes)
            self.assertIn(base + "/测试剧场版 (2011).strm", writes)
            self.assertIn(base + "/poster.jpg", writes)
            self.assertNotIn(base + "/tvshow.nfo", writes)
            self.assertIn(b"<movie>", writes[base + "/movie.nfo"])
            cat = json.loads(gzip.decompress(writes["catalog.json.gz"]))
            self.assertEqual(len(cat["works"]), 1)
            w = cat["works"][0]
            self.assertEqual(w["library"], "电影")
            self.assertEqual(w["path"], base)
            self.assertEqual(w["episodes"], 1)
            self.assertEqual(len(w["seasons"][0]["episodes"]), 1)

    def test_translation_requires_configuration(self):
        with patch.dict("os.environ", {"AI_API_KEY": "key", "AI_MODEL": ""}):
            with self.assertRaises(ValueError):
                S.API()

    def test_translation_uses_configured_endpoint(self):
        with patch.dict("os.environ", {"AI_API_KEY": "key", "AI_MODEL": "model", "AI_API_BASE": "https://ai.example/v1"}):
            api = S.API()
            with patch.object(api, "request", return_value=b'{"choices":[{"message":{"content":"\\u4f60\\u597d"}}]}') as req:
                self.assertEqual(api.translate("Hello"), "你好")
                self.assertEqual(api.translate("Hello"), "你好")
                req.assert_called_once()
                self.assertEqual(req.call_args.args[0], "https://ai.example/v1/chat/completions")

    def test_translate_field_marks_pending_when_upstream_fails(self):
        with patch.dict("os.environ", {"AI_API_KEY": "key", "AI_MODEL": "model",
                                       "AI_API_BASE": "https://ai.example/v1"}):
            api = S.API()
            with patch.object(api, "request", side_effect=RuntimeError("upstream HTTP 429")):
                value, pending = api.translate_field("こんにちは世界")
            self.assertEqual(value, "こんにちは世界")
            self.assertTrue(pending)
            self.assertEqual(api.translate_field("中文简介"), ("中文简介", False))

    def test_untranslated_marker_on_new_work_and_episode(self):
        class FailingTranslateAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 12, "name": "Test", "name_cn": "测试番剧", "platform": "TV",
                         "date": "2026-10-01", "summary": "日本語のあらすじ", "tags": [], "rating": {},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": 1, "ep": 1, "airdate": "2026-10-01",
                         "name": "第一話タイトル", "desc": "日本語の説明"}]

            def translate_field(self, value):
                text = str(value or "").strip()
                return text, bool(text) and not S.chinese(text)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / S.CAT).write_bytes(gzip.compress(b'{"count":0,"works":[]}'))
            writes, _ = S.sync(root, FailingTranslateAPI(), dt.date(2026, 12, 1),
                               tracked=set(), periods=[(2026, 3)])
            work = json.loads(gzip.decompress(writes[S.CAT]))["works"][0]
            self.assertEqual(work.get("untranslated"), ["plot"])
            ep = work["seasons"][0]["episodes"][0]
            self.assertEqual(ep.get("untranslated"), ["name", "plot"])


    def test_chinese_detection_allows_minor_kana_and_rejects_japanese(self):
        # Pure Chinese & Chinese with minor kana/Japanese proper nouns
        self.assertTrue(S.chinese("在盛夏等待"))
        self.assertTrue(S.chinese("角色原案由羽音たらく负责，讲述了夏日里的青春故事。"))
        self.assertTrue(S.chinese("脚本：花田十辉 分镜：おざわかずひろ 演出：阿部雅司 作画监督：中田正彦"))
        # Boundary: short Japanese phrase with few kana must still be rejected
        self.assertFalse(S.chinese("日本語の説明"))  # 5 cjk (< 8), 1 kana
        self.assertFalse(S.chinese("神之雷（いかずち）"))  # 3 cjk, 4 kana
        # Genuine Japanese sentences & kanji-heavy Japanese titles
        self.assertFalse(S.chinese("ある日、少女は不思議な世界へ旅立つ。"))
        self.assertFalse(S.chinese("魔法少女まどか☆マギカ"))
        self.assertFalse(S.chinese("劇場版 魔法少女まどか☆マギカ 新編 叛逆の物語"))
        # Pure kana, English, empty
        self.assertFalse(S.chinese("あいうえお"))
        self.assertFalse(S.chinese("Fate/Zero Remix I"))
        self.assertFalse(S.chinese(""))


    def test_part_subject_is_same_season_part_not_new_season(self):
        self.assertEqual(S.season_num("无职转生～到了异世界就拿出真本事～ 第2部分"), 0)
        self.assertEqual(S.season_num("无职转生 第二季 ～到了异世界就拿出真本事～ 第2部分"), 2)

        class PartAPI(FakeAPI):
            def subjects(self, year, index):
                return [{"id": 325585,
                         "name": "無職転生 ～異世界行ったら本気だす～ 第2クール",
                         "name_cn": "无职转生～到了异世界就拿出真本事～ 第2部分",
                         "platform": "TV", "date": "2021-10-03", "summary": "简介",
                         "tags": [{"name": "异世界"}], "rating": {"score": 8.3},
                         "images": {}, "nsfw": False}]

            def episodes(self, subject):
                return [{"id": e, "ep": e, "sort": e + 11,
                         "airdate": f"2021-10-{e * 2:02d}",
                         "name": f"第{e}话", "desc": ""} for e in range(1, 13)]

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = {"id": "212bcb8bcc2f", "title": "无职转生～到了异世界就拿出真本事～",
                   "year": "2021", "path": "动漫/2021年-冬季番/无职转生～到了异世界就拿出真本事～ (2021)",
                   "tmdb": "94664", "series_id": "tmdb:94664",
                   "series_title": "无职转生", "season_number": 1,
                   "season_label": "第一季", "episodes": 11,
                   "seasons": [{"season": 1, "episodes": [{"ep": e} for e in range(1, 12)]}]}
            (root / S.CAT).write_bytes(gzip.compress(
                json.dumps({"count": 1, "works": [old]}, ensure_ascii=False).encode()))
            (root / "bangumi_tmdb.json").write_text(json.dumps({
                "325585": {"bangumiId": 325585,
                           "targets": [{"type": "tv", "id": 94664, "season": 1}]},
            }))
            writes, notes = S.sync(root, PartAPI(), dt.date(2026, 12, 30),
                                   tracked=set(), periods=[(2021, 3)])
            self.assertFalse(any("duplicate season work" in n for n in notes), notes)
            cat = json.loads(gzip.decompress(writes[S.CAT]))
            work = next(w for w in cat["works"] if w["id"] != old["id"])
            self.assertEqual(work["title"], "无职转生～到了异世界就拿出真本事～ 第2部分")
            self.assertEqual(work["path"],
                             "动漫/2021年-秋季番/无职转生～到了异世界就拿出真本事～ 第2部分 (2021)")
            self.assertNotIn("第一季 ", work["title"])
            self.assertEqual(work["season_number"], 1)
            self.assertEqual(work["season_label"], "第一季")
            self.assertEqual(work["series_title"], "无职转生")
            self.assertEqual(work["series_id"], "tmdb:94664")
            self.assertEqual(work["tmdb"], "94664")
            self.assertEqual([s["season"] for s in work["seasons"]], [1])
            self.assertEqual([e["ep"] for e in work["seasons"][0]["episodes"]],
                             list(range(1, 13)))
            prefix = work["path"] + "/Season 01/无职转生～到了异世界就拿出真本事～ 第2部分"
            self.assertIn(prefix + " - S01E01.strm", writes)
            self.assertIn(prefix + " - S01E12.strm", writes)
            nfo = writes[work["path"] + "/tvshow.nfo"].decode()
            self.assertIn("<season_number>1</season_number>", nfo)
            self.assertIn("<series_title>无职转生</series_title>", nfo)


if __name__ == "__main__":
    unittest.main()
