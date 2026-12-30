import importlib.util
import gzip
import json
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET


MODULE_PATH = Path(__file__).parents[1] / "tools" / "ci_checks.py"
spec = importlib.util.spec_from_file_location("ci_checks", MODULE_PATH)
ci_checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_checks)


class WesternChecksTest(unittest.TestCase):
    def test_western_year_mismatch_is_error(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_western_anime({"works": [{
            "path": "动漫/2024年-秋季番/作品 (2024)", "year": "2025",
            "genres": ["欧美"], "episodes": 10,
            "seasons": [{"season": 1, "episodes": [{"ep": i} for i in range(1, 11)]}],
        }]})
        self.assertTrue(any("year 2025 与目录年份 2024 不一致" in e for e in checks.errors))

    def test_western_episode_overflow_is_error(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_western_anime({"works": [{
            "path": "动漫/2024年-秋季番/作品 (2024)", "year": "2024",
            "genres": ["欧美"], "episodes": 10,
            "seasons": [{"season": 1, "episodes": [{"ep": i} for i in range(1, 12)]}],
        }]})
        self.assertTrue(any("分集编号 11 超过 episodes=10" in e for e in checks.errors))

    def test_western_past_year_zero_episodes_warns(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_western_anime({"works": [{
            "path": "动漫/2024年-秋季番/作品 (2024)", "year": "2024",
            "genres": ["欧美"], "episodes": 0, "seasons": [{"season": 1, "episodes": []}],
        }]})
        self.assertFalse(checks.errors)
        self.assertTrue(any("episodes=0" in w for w in checks.warnings))

    def test_western_bangumi_zero_episodes_requires_allowlist(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_western_anime({"works": [{
            "path": "动漫/2025年-春季番/新作品 (2025)", "year": "2025",
            "genres": ["欧美"], "source": "bangumi", "episodes": 0,
            "seasons": [{"season": 1, "episodes": []}],
        }]})
        self.assertTrue(any("未在 zero-episode allowlist" in e for e in checks.errors))

    def test_western_allowlisted_zero_episodes_warns_only(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_western_anime({"works": [{
            "path": "动漫/2024年-秋季番/狗桥 (2024)", "year": "2024",
            "genres": ["欧美"], "source": "bangumi", "episodes": 0,
            "seasons": [{"season": 1, "episodes": []}],
        }]})
        self.assertFalse(checks.errors)
        self.assertTrue(any("episodes=0" in w for w in checks.warnings))

    def test_western_year_gap_warning(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for year, western in (("2021", 2), ("2022", 0), ("2023", 1)):
                p = root / "meta" / year
                p.mkdir(parents=True)
                works = [{"path": "x", "year": year, "genres": ["欧美"] if i < western else ["剧情"]}
                         for i in range(60)]
                (p / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({"works": works}).encode()))
            warnings = ci_checks.western_year_gap_warnings(root)
            self.assertTrue(any("meta/2022" in w and "genre=欧美 为 0" in w for w in warnings))


class SeriesChecksTest(unittest.TestCase):
    def test_title_season_marker_with_no_series_fields_errors(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([{"path": "a/tvshow.nfo", "series_id": "", "series_title": "",
                               "season_number": "", "season_label": "", "title": "辛普森一家 第二十九季"}])
        self.assertTrue(any("title contains season marker" in error and "<series_id>" in error
                            and "<series_title>" in error and "<season_number>" in error
                            for error in checks.errors))
        self.assertFalse(checks.warnings)

    def test_changed_only_skips_unchanged_missing_title_fields(self):
        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = set()
        checks._check_series([{"path": "old/tvshow.nfo", "series_id": "", "series_title": "",
                               "season_number": "", "season_label": "", "title": "Unknown 第二季"}])
        self.assertFalse(checks.errors)

    def test_allowlisted_missing_title_season_fields_warns_with_reason(self):
        path = "legacy/tvshow.nfo"
        ci_checks.SERIES_ID_MISSING_ALLOWLIST["path:" + path] = "No verified TMDB TV mapping."
        try:
            checks = ci_checks.Checks(Path("."))
            checks._check_series([{"path": path, "series_id": "", "series_title": "",
                                   "season_number": "", "season_label": "", "title": "Unknown 第二季"}])
            self.assertFalse(checks.errors)
            self.assertTrue(any("allowlisted unresolved" in warning and "No verified TMDB TV mapping" in warning
                                for warning in checks.warnings))
        finally:
            del ci_checks.SERIES_ID_MISSING_ALLOWLIST["path:" + path]

    def test_chinese_title_season_mismatch_is_error_even_without_series_fields(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([{"path": "a/tvshow.nfo", "series_id": "", "series_title": "",
                               "season_number": "2", "season_label": "", "title": "作品 第三季"}])
        self.assertTrue(any("season_number 2 does not match title" in error for error in checks.errors))

    def test_title_siblings_require_one_non_work_series_id(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "", "series_title": "Series", "season_number": "1", "season_label": "第一季"},
            {"path": "b/tvshow.nfo", "series_id": "0123456789ab", "series_title": "Series", "season_number": "2", "season_label": "第二季"},
        ])
        self.assertTrue(any("missing series_id" in e for e in checks.errors))
        self.assertTrue(any("looks like work id" in e for e in checks.errors))

    def test_unmapped_series_id_requires_allowlist_or_errors(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "", "series_title": "Unknown", "season_number": "1", "season_label": "第一季", "title": "Unknown 第一季"},
            {"path": "b/tvshow.nfo", "series_id": "", "series_title": "Unknown", "season_number": "2", "season_label": "第二季", "title": "Unknown 第二季"},
        ])
        self.assertTrue(any("missing series_id" in error for error in checks.errors))

    def test_policy_allowlisted_unmapped_series_is_warned_with_reason(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "", "series_title": "我爱我", "season_number": "1", "season_label": "第一季", "title": "我爱我 第一季"},
            {"path": "b/tvshow.nfo", "series_id": "", "series_title": "我爱我", "season_number": "2", "season_label": "第二季", "title": "我爱我 第二季"},
        ])
        self.assertFalse(checks.errors)
        self.assertTrue(any("series_id allowlisted as unresolved" in warning and "16941" in warning for warning in checks.warnings))

    def test_missing_series_id_is_error_when_siblings_exist(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "", "series_title": "Series", "season_number": "1", "season_label": "第一季", "title": "Series 第一季", "dir": Path("Series 第一季")},
            {"path": "b/tvshow.nfo", "series_id": "", "series_title": "Series", "season_number": "2", "season_label": "第二季", "title": "Series 第二季", "dir": Path("Series 第二季")},
        ])
        self.assertTrue(any("missing series_id" in error for error in checks.errors))

    def test_duplicate_season_number_is_error(self):
        checks = ci_checks.Checks(Path("."))
        base = {"series_id": "tmdb:123", "series_title": "Series", "season_label": "第二季"}
        checks._check_series([
            {**base, "path": "a/tvshow.nfo", "season_number": "2"},
            {**base, "path": "b/tvshow.nfo", "season_number": "2"},
        ])
        self.assertTrue(any("duplicate season_number 2" in e for e in checks.errors))

    def test_split_part_with_same_season_number_is_not_duplicate(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series", "season_number": "2", "season_label": "第二季", "title": "Series 第二季"},
            {"path": "b/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series", "season_number": "2", "season_label": "第二季", "title": "Series 第二季 第2部分"},
        ])
        self.assertFalse(any("duplicate season_number" in e for e in checks.errors))

    def test_season_label_must_match_number(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series", "season_number": "2", "season_label": "第三季", "title": "Series"},
            {"path": "b/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series", "season_number": "3", "season_label": "第三季", "title": "Series 第三季"},
        ])
        self.assertTrue(any("does not match season_label" in e for e in checks.errors))

    def test_season_number_must_match_title(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "dir": Path("Series 第二季 (2024)"), "series_id": "tmdb:123", "series_title": "Series", "season_number": "1", "season_label": "第一季", "title": "Series 第二季"},
            {"path": "b/tvshow.nfo", "dir": Path("Series 第2季 (2025)"), "series_id": "tmdb:123", "series_title": "Series", "season_number": "2", "season_label": "第二季", "title": "Series 第二季"},
        ])
        self.assertTrue(any("does not match title" in error for error in checks.errors))

    def test_episode_season_must_match_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            season = root / "Show" / "Season 04"
            season.mkdir(parents=True)
            (season / "Show - S01E01.nfo").write_text("<episodedetails><title>x</title></episodedetails>")
            checks = ci_checks.Checks(root)
            self.assertEqual(checks.run("meta", False), 1)
            self.assertTrue(any("matches neither directory nor tvshow season (04)" in e for e in checks.errors))

    def test_single_season_directory_uses_tvshow_series_season(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            show = root / "Show"
            season = show / "Season 01"
            season.mkdir(parents=True)
            (show / "tvshow.nfo").write_text(
                "<tv><title>Show Season 4</title><year>2026</year><plot>plot</plot>"
                "<series_id>tmdb:123</series_id><series_title>Show</series_title>"
                "<season_number>4</season_number><season_label>第四季</season_label></tv>"
            )
            (season / "Show - S04E01.nfo").write_text("<episodedetails><title>x</title><season>4</season></episodedetails>")
            checks = ci_checks.Checks(root)
            self.assertEqual(checks.run("meta", False), 0)
            self.assertFalse(any("filename season" in e for e in checks.errors))

    def test_is_chinese_text_matches_sync_bangumi_rule(self):
        self.assertTrue(ci_checks.is_chinese_text("角色原案由羽音たらく负责，讲述了夏日里的青春故事。"))
        self.assertFalse(ci_checks.is_chinese_text("日本語の説明"))
        self.assertFalse(ci_checks.is_chinese_text("ある日、少女は不思議な世界へ旅立つ。"))
        self.assertFalse(ci_checks.is_chinese_text("劇場版 魔法少女まどか☆マギカ 新編 叛逆の物語"))
        self.assertFalse(ci_checks.is_chinese_text("English Only Title"))

    def test_catalog_season_number_must_match_tvshow_nfo(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            show = root / "Show"
            show.mkdir()
            (show / "tvshow.nfo").write_text(
                "<tv><title>Show Second Season</title><year>2026</year><plot>plot</plot>"
                "<series_id>tmdb:123</series_id><season_number>2</season_number>"
                "<season_label>第二季</season_label></tv>"
            )
            catalog = {"works": [{"id": "abc", "path": "Show", "title": "Show", "year": "2026",
                                  "series_id": "tmdb:123", "season_number": 1, "season_label": "第一季"}]}
            (root / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog).encode()))
            checks = ci_checks.Checks(root)
            self.assertEqual(checks.run("meta", False), 1)
            self.assertTrue(any("<season_number> '2' does not match catalog value 1" in e for e in checks.errors))

    def test_corrected_real_series_and_single_directory_metadata(self):
        root = Path(__file__).parents[1] / "meta"
        cases = [
            ("2026", "动漫/2026年-冬季番/狂王 (2026)", "狂王 第二季", 2, "Season 02"),
            ("2026", "动漫/2026年-秋季番/狂王 第2季 (2026)", "狂王 第一季", 1, "Season 01"),
            ("2026", "动漫/2026年-冬季番/佐佐木与文鸟小哔 (2026)", "佐佐木与文鸟小哔 第二季", 2, "Season 02"),
            ("2026", "动漫/2026年-秋季番/佐佐木与文鸟小哔 第二季 (2026)", "佐佐木与文鸟小哔 第一季", 1, "Season 01"),
            ("2026", "动漫/2026年-冬季番/黑色五叶草 (2026)", "黑色五叶草 第二季", 2, "Season 02"),
            ("2026", "动漫/2026年-秋季番/黑色五叶草 第二季 (2026)", "黑色五叶草 第一季", 1, "Season 01"),
            ("2023", "动漫/2023年-夏季番/银砂糖师与黑妖精 第2部分 (2023)", "银砂糖师与黑妖精 第2部分", 2, "Season 02"),
            ("2023", "动漫/2023年-春季番/鬼灭之刃 刀匠村篇 (2023)", "鬼灭之刃 刀匠村篇", 4, "Season 01"),
            ("2024", "动漫/2024年-春季番/鬼灭之刃 柱训练篇 (2024)", "鬼灭之刃 柱训练篇", 5, "Season 01"),
            ("2026", "动漫/2026年-秋季番/猫猫的呢喃 第三季 (2026)", "猫猫的呢喃 第三季", 3, "Season 03"),
        ]
        for year, rel, title, number, directory in cases:
            with self.subTest(work=rel):
                work = root / year / rel
                nfo = {e.tag.lower(): (e.text or "").strip() for e in ET.parse(work / "tvshow.nfo").getroot().iter()}
                self.assertEqual(nfo["title"], title)
                self.assertEqual(nfo["season_number"], str(number))
                self.assertEqual(nfo["season_label"], {1: "第一季", 2: "第二季", 3: "第三季", 4: "第四季", 5: "第五季"}[number])
                self.assertTrue((work / directory).is_dir())
                catalog = json.loads(gzip.decompress((root / year / "catalog.json.gz").read_bytes()))
                item = next(w for w in catalog["works"] if w.get("path", "").strip("/") == rel)
                self.assertEqual(item["title"], title)
                self.assertEqual(int(item["season_number"]), number)
                self.assertEqual(item["season_label"], nfo["season_label"])
                episode = next((work / directory).glob("*.nfo"))
                match = ci_checks.EPISODE_SEASON.search(episode.name)
                self.assertIsNotNone(match)
                self.assertEqual(int(match.group(1)), number)
                episode_fields = {e.tag.lower(): (e.text or "").strip() for e in ET.parse(episode).getroot().iter()}
                self.assertEqual(episode_fields["season"], str(number))


class XiaoyaMatchRuleTest(unittest.TestCase):
    def test_rule_accepts_only_anime_library_paths(self):
        anime_candidates = [
            "/media/每日更新/动漫/日本/2026/胆大党 (2024)",
            "/media/115/动漫/国漫/狐妖小红娘 黄风岭 (2026)",
        ]
        non_anime_candidates = [
            "/media/cat/动漫/旧镜像 (2026)",
            "/media/115/电视剧/国产剧/大山的女儿 (2022)",
            "/media/每日更新/电视剧/115/狐妖小红娘月红篇 (2024)",
            "/media/电视剧/日本/相棒 (2002)",
            "/media/PikPak/电视剧/高清剧集B/合集36/奇异镇 (2019)",
            "/media/纪录片（已刮削）/长命百岁 (2023)",
            "",
        ]
        for path in anime_candidates:
            self.assertTrue(ci_checks.is_anime_series_path(path), path)
        for path in non_anime_candidates:
            self.assertFalse(ci_checks.is_anime_series_path(path), path)

    def test_mock_matches_reject_live_action_and_keep_anime(self):
        mock = {
            "good-work": {
                "series_path": "/media/每日更新/动漫/国漫/狐妖小红娘 黄风岭 (2026)",
                "match": {"1:1": {"id": "a1"}},
            },
            "live-action-match": {
                "series_path": "/media/每日更新/电视剧/115/狐妖小红娘月红篇 (2024)",
                "match": {"1:1": {"id": "l1"}},
            },
            "unmatched-live-action": {
                "series_path": "/media/115/电视剧/国产剧/大山的女儿 (2022)",
                "match": {},
            },
        }
        errors = ci_checks.xiaoya_match_errors(mock)
        self.assertEqual(len(errors), 1)
        self.assertIn("live-action-match", errors[0])
        self.assertIn("non-anime path", errors[0])
        self.assertNotIn("good-work", "\n".join(errors))


if __name__ == "__main__":
    unittest.main()
