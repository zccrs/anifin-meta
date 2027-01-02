import datetime as dt
import importlib.util
import gzip
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import xml.etree.ElementTree as ET


MODULE_PATH = Path(__file__).parents[1] / "tools" / "ci_checks.py"
spec = importlib.util.spec_from_file_location("ci_checks", MODULE_PATH)
ci_checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_checks)


class RootLayoutChecksTest(unittest.TestCase):
    def test_stat_sidecar_checks_fields_and_available_media_bytes(self):
        import hashlib
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            media = root / "media" / "anifin-media-2024" / "动漫" / "poster.jpg"
            media.parent.mkdir(parents=True)
            payload = b"image bytes"
            media.write_bytes(payload)
            media.chmod(0o644)
            sidecar = root / "动漫" / "poster.jpg.anifin-stat"
            sidecar.parent.mkdir(parents=True)
            doc = {"path": "anifin-media-2024/动漫/poster.jpg", "size": len(payload),
                   "mtime": int(media.stat().st_mtime), "mode": 420,
                   "sha256": hashlib.sha256(payload).hexdigest()}
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertFalse(any("invalid stat JSON" in item for item in checks.errors))

            doc["mtime"] += 10
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertTrue(any("mtime does not match" in item for item in checks.errors))

            doc["mtime"] = int(media.stat().st_mtime)
            doc["sha256"] = "0" * 64
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertTrue(any("sha256 does not match" in item for item in checks.errors))

            doc["sha256"] = hashlib.sha256(payload).hexdigest()
            doc["size"] += 1
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertTrue(any("size does not match" in item for item in checks.errors))

            doc["size"] = len(payload)
            doc["mode"] = 493
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertTrue(any("mode does not match" in item for item in checks.errors))

            doc["mode"] = 420
            doc["mtime"] = "invalid"
            sidecar.write_text(json.dumps(doc), encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks.run("media", changed_only=False)
            self.assertTrue(any("size/mtime/mode/sha256" in item for item in checks.errors))

    def test_legacy_root_library_dirs_are_errors(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "动漫" / "2023年-夏季番" / "民勇 (2023)").mkdir(parents=True)
            (root / "电影").mkdir()
            errors = ci_checks.legacy_root_layout_errors(root)
            self.assertEqual(len(errors), 2)
            self.assertTrue(any("动漫/" in e for e in errors))
            self.assertTrue(any("电影/" in e for e in errors))

    def test_split_root_with_meta_submodules_is_clean(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "meta" / "2020").mkdir(parents=True)
            self.assertEqual([], ci_checks.legacy_root_layout_errors(root))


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
    def test_root_series_collection_checks_across_years_and_tmdb_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rows = []
            for year, season, airdates in (("2022", 4, ["2022 年 10 月 03 日", "2022 年 10 月 10 日"]),
                                           ("2026", 4, ["2026 年 01 月 05 日", "2026 年 01 月 12 日"])):
                rel = f"动漫/{year}年-冬季番/黄金神威 ({year})"
                work_dir = root / "meta" / year / rel
                work_dir.mkdir(parents=True)
                (work_dir / "tvshow.nfo").write_text(
                    f"<tv><title>黄金神威</title><series_id>tmdb:76757</series_id>"
                    f"<series_title>黄金神威</series_title><season_number>{season}</season_number>"
                    f"<season_label>第四季</season_label></tv>", encoding="utf-8")
                catalog = {"works": [{"id": year * 3, "title": "黄金神威", "year": year,
                                      "path": rel, "tmdb": "76757", "season_number": season,
                                      "seasons": [{"season": season,
                                                   "episodes": [{"ep": i, "aired": aired}
                                                                for i, aired in enumerate(airdates, 1)]}]}]}
                (root / "meta" / year / "catalog.json.gz").write_bytes(
                    gzip.compress(json.dumps(catalog, ensure_ascii=False).encode()))
                if year == "2022":
                    rows.append({"key": "76757|4", "tid": "76757", "sn": 4,
                                 "eps": [{"ep": i, "date": aired}
                                         for i, aired in enumerate(airdates, 1)]})
            # TMDB Season 5's 2026 air date is deliberately attached to a local
            # Season 4 label to prove the root-level cross-year guard catches it.
            rows.append({"key": "76757|5", "tid": "76757", "sn": 5,
                         "eps": [{"ep": 1, "date": "2026 年 01 月 05 日"},
                                 {"ep": 2, "date": "2026 年 01 月 12 日"}]})
            (root / "tmdb_pages.jsonl").write_text(
                "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows), encoding="utf-8")
            records, _ = ci_checks._root_series_records(root)
            self.assertEqual(len(records), 2)
            checks = ci_checks.Checks(root)
            checks._changed_only = True
            checks._changed_files = {"meta/2026/动漫/2026年-冬季番/黄金神威 (2026)/tvshow.nfo"}
            checks._check_series(records)
            checks._check_tmdb_seasons(records)
            self.assertTrue(any("duplicate season_number 4" in error for error in checks.errors))
            self.assertTrue(any("TMDB season 5 inferred from episode air dates" in error
                                for error in checks.errors))

    def test_same_series_id_requires_consistent_series_title(self):
        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = {"a/tvshow.nfo", "b/tvshow.nfo"}
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "tmdb:123", "series_title": "作品",
             "season_number": "1", "season_label": "第一季", "title": "作品"},
            {"path": "b/tvshow.nfo", "series_id": "tmdb:123", "series_title": "作品 最终章",
             "season_number": "2", "season_label": "第二季", "title": "作品 最终章"},
        ])
        self.assertTrue(any("inconsistent series_title" in error for error in checks.errors))

    def test_same_series_id_cannot_repeat_numbered_season(self):
        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = {"a/tvshow.nfo", "b/tvshow.nfo"}
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "tmdb:123", "series_title": "作品",
             "season_number": "2", "season_label": "第二季", "title": "作品 第二季"},
            {"path": "b/tvshow.nfo", "series_id": "tmdb:123", "series_title": "作品",
             "season_number": "2", "season_label": "第二季", "title": "作品 第二季 OVA"},
        ])
        self.assertTrue(any("duplicate season_number 2" in error for error in checks.errors))

    def test_tmdb_partial_snapshot_absent_season_warns_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "tmdb_pages.jsonl").write_text(
                '{"key":"76757|1","tid":"76757","sn":1,"eps":[]}\n'
                '{"key":"76757|4","tid":"76757","sn":4,"eps":[]}\n'
                '{"key":"76757|5","tid":"76757","sn":5,"eps":[]}\n', encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks._changed_only = True
            path = "动漫/2018年-秋季番/黄金神威 小剧场 第二季 (2018)/tvshow.nfo"
            checks._changed_files = {path}
            checks._check_tmdb_seasons([{"path": path, "tmdb_id": "76757",
                                         "catalog_season": 2, "season_number": "2"}])
            self.assertFalse(checks.errors)
            self.assertTrue(any("absent from TMDB seasons [1, 4, 5]" in warning
                                for warning in checks.warnings))

    def test_tmdb_season_conflict_parses_catalog_iso_and_tmdb_chinese_dates(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            row = {"key": "123|5", "tid": "123", "sn": 5, "eps": [
                {"ep": 1, "date": "2026 年 01 月 05 日"},
                {"ep": 2, "date": "2026 年 01 月 12 日"},
            ]}
            (root / "tmdb_pages.jsonl").write_text(
                json.dumps(row, ensure_ascii=False) + "\n", encoding="utf-8")
            checks = ci_checks.Checks(root)
            checks._changed_only = True
            path = "动漫/2026年-冬季番/作品 (2026)/tvshow.nfo"
            checks._changed_files = {path}
            checks._check_tmdb_seasons([{
                "path": path, "tmdb_id": "123", "catalog_season": 4,
                "season_number": "4",
                "catalog_episode_dates": ["2026-01-05", "2026-01-12"],
            }])
            self.assertTrue(any("TMDB season 5 inferred from episode air dates" in error
                                for error in checks.errors))
            self.assertFalse(checks.warnings)

    def test_title_season_marker_with_no_series_fields_errors(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([{"path": "a/tvshow.nfo", "series_id": "", "series_title": "",
                               "season_number": "", "season_label": "", "title": "辛普森一家 第二十九季"}])
        self.assertTrue(any("title contains season marker" in error and "<series_id>" in error
                            and "<series_title>" in error and "<season_number>" in error
                            for error in checks.errors))
        self.assertFalse(checks.warnings)

    def test_changed_only_ignores_unchanged_duplicate_series_season(self):
        records = [
            {"path": "a/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series",
             "season_number": "2", "season_label": "第二季", "title": "Series 第二季"},
            {"path": "b/tvshow.nfo", "series_id": "tmdb:123", "series_title": "Series",
             "season_number": "2", "season_label": "第二季", "title": "Series 第二季"},
        ]
        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = set()
        checks._check_series(records)
        self.assertFalse(any("duplicate season_number" in error for error in checks.errors))

        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = {"b/tvshow.nfo"}
        checks._check_series(records)
        self.assertTrue(any("duplicate season_number" in error for error in checks.errors))


    def test_changed_only_skips_unchanged_missing_title_fields(self):
        checks = ci_checks.Checks(Path("."))
        checks._changed_only = True
        checks._changed_files = set()
        checks._check_series([{"path": "old/tvshow.nfo", "series_id": "", "series_title": "",
                               "season_number": "", "season_label": "", "title": "Unknown 第二季"}])
        self.assertFalse(checks.errors)

    def test_changed_only_handles_chinese_paths_from_git(self):
        rel = "动漫/2018年-秋季番/作品 第二季 (2018)/tvshow.nfo"
        for commits in (1, 2):
            with self.subTest(commits=commits), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                target = root / rel
                target.parent.mkdir(parents=True)
                target.write_text(
                    "<tv><title>作品 第二季</title><year>2018</year><plot>plot</plot></tv>",
                    encoding="utf-8")
                def git(*args):
                    subprocess.run(
                        ["git", "-C", str(root), "-c", "core.quotepath=true",
                         "-c", "user.name=test", "-c", "user.email=test@example.invalid",
                         *args], check=True, capture_output=True, text=True)
                git("init", "-q")
                git("add", rel)
                git("commit", "-q", "-m", "add")
                if commits == 2:
                    target.write_text(
                        "<tv><title>作品 第二季</title><year>2018</year><plot>updated</plot></tv>",
                        encoding="utf-8")
                    git("add", rel)
                    git("commit", "-q", "-m", "change")
                checks = ci_checks.Checks(root)
                self.assertFalse(checks._changed(
                    "动漫/2018年-秋季番/未变更 (2018)/tvshow.nfo"))
                self.assertTrue(checks._changed(rel))
                checks = ci_checks.Checks(root)
                checks._changed_only = True
                checks._check_series([{"path": rel, "series_id": "", "series_title": "",
                                       "season_number": "", "season_label": "",
                                       "title": "作品 第二季"}])
                self.assertTrue(any("title contains season marker" in error
                                    for error in checks.errors))

    def test_special_season_zero_allows_runaway_train_arc(self):
        base = {"series_id": "tmdb:76757", "series_title": "黄金神威"}
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {**base, "path": "meta/2026/动漫/2026年-冬季番/黄金神威 最终章 (2026)/tvshow.nfo",
             "season_number": "5", "season_label": "第五季", "title": "黄金神威 最终章"},
            {**base, "path": "meta/2027/动漫/2027年-夏季番/黄金神威 最终章 暴走列車編 (2027)/tvshow.nfo",
             "season_number": "0", "season_label": "暴走列車編",
             "title": "黄金神威 最终章 暴走列車編"},
        ])
        self.assertFalse(checks.errors)

        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {**base, "path": "a/tvshow.nfo", "season_number": "5",
             "season_label": "第五季", "title": "黄金神威 最终章"},
            {**base, "path": "b/tvshow.nfo", "season_number": "0",
             "season_label": "最终章", "title": "黄金神威 最终章"},
        ])
        self.assertTrue(any("missing/invalid season_number" in error
                            for error in checks.errors))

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


class MetadataQualityChecksTest(unittest.TestCase):
    def _episode_fixture(self, root: Path) -> Path:
        episode = root / "meta" / "2027" / "作品 (2027)" / "Season 01" / "作品 - S01E01.nfo"
        episode.parent.mkdir(parents=True)
        episode.write_text(
            "<episodedetails><title>English Only Title</title><season>1</season>"
            "<displayseason>1</displayseason></episodedetails>",
            encoding="utf-8",
        )
        return episode

    def test_changed_only_rejects_untranslated_title_and_missing_episode(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = self._episode_fixture(root)
            checks = ci_checks.Checks(root / "meta" / "2027", {})
            checks._changed_files = {episode.relative_to(root / "meta" / "2027").as_posix()}
            checks.run("media", changed_only=True)
            self.assertTrue(any("翻译疑似未完成 (title)" in error for error in checks.errors))
            self.assertTrue(any("missing required <episode>" in error for error in checks.errors))

    def test_annual_mode_without_root_baseline_skips_quality_checks_but_keeps_episode_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = self._episode_fixture(root)
            year_root = root / "meta" / "2027"
            checks = ci_checks.Checks(year_root)
            checks._changed_files = {episode.relative_to(year_root).as_posix()}
            checks.run("media", changed_only=True)
            self.assertFalse(any("翻译疑似未完成" in error for error in checks.errors))
            self.assertTrue(any("missing required <episode>" in error for error in checks.errors))

    def test_annual_mode_resolves_meta_prefixed_quality_baseline_keys(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            year_root = root / "meta" / "2027"
            rel = "动漫/2027年-冬季番/作品 (2027)/Season 01/作品 - S01E01.nfo"
            episode = year_root / rel
            episode.parent.mkdir(parents=True)
            episode.write_text(
                "<episodedetails><title>English Only Title</title><episode>1</episode></episodedetails>",
                encoding="utf-8",
            )
            digest = ci_checks.hashlib.sha256(b"English Only Title").hexdigest()
            baseline = {f"meta/2027/{rel}::title": {"sha256": digest}}
            checks = ci_checks.Checks(year_root, baseline, "")
            checks._changed_files = {rel}
            checks.run("media", changed_only=True)
            self.assertFalse(any("翻译疑似未完成" in error for error in checks.errors))

    def test_shallow_clone_changed_only_deepens_parent_commit(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            work = base / "work"
            work.mkdir()
            rel = "动漫/2027年-冬季番/作品 (2027)"
            nfo = work / rel / "tvshow.nfo"
            nfo.parent.mkdir(parents=True)
            nfo.write_text(
                "<tv><title>作品 第一季</title><year>2027</year><plot>plot</plot></tv>",
                encoding="utf-8",
            )
            (work / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({
                "works": [{"id": "w1", "title": "作品 第一季", "year": "2027",
                           "path": rel, "seasons": []}],
            }, ensure_ascii=False).encode("utf-8")))

            def git(repo, *args):
                subprocess.run(
                    ["git", "-C", str(repo), "-c", "user.name=test",
                     "-c", "user.email=test@example.invalid", *args],
                    check=True, capture_output=True, text=True)

            git(work, "init", "-q")
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "parent with legacy gap")
            sidecar = work / rel / "Season 01" / "作品 - S01E01.sources.json"
            sidecar.parent.mkdir(parents=True)
            sidecar.write_text(json.dumps({
                "schema": 1, "season": 1, "episode": 1,
                "default_index": 0, "sources": [],
            }), encoding="utf-8")
            git(work, "add", "-A")
            git(work, "commit", "-q", "-m", "child adds sources sidecar")
            bare = base / "remote.git"
            subprocess.run(["git", "clone", "-q", "--bare", str(work), str(bare)],
                           check=True, capture_output=True, text=True)
            shallow = base / "shallow"
            subprocess.run(["git", "clone", "-q", "--depth", "1", bare.as_uri(), str(shallow)],
                           check=True, capture_output=True, text=True)
            is_shallow = subprocess.run(
                ["git", "-C", str(shallow), "rev-parse", "--is-shallow-repository"],
                capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(is_shallow, "true")
            result = subprocess.run(
                [sys.executable, str(MODULE_PATH), "meta", "--changed-only"],
                cwd=shallow, capture_output=True, text=True, check=False)
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertNotIn("::error::", result.stdout)
            self.assertNotIn("title contains season marker", result.stdout)

    def test_changed_only_warns_when_shallow_deepen_fails_or_times_out(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = ci_checks.Checks(Path(tmp))

            def fake_run(cmd, **kwargs):
                if cmd[:2] == ["git", "rev-parse"] and "--verify" in cmd:
                    return subprocess.CompletedProcess(cmd, 1, "", "")
                if cmd[:2] == ["git", "rev-parse"]:
                    return subprocess.CompletedProcess(cmd, 0, "true\n", "")
                if cmd[:2] == ["git", "fetch"]:
                    raise subprocess.TimeoutExpired(cmd, 60)
                if "show" in cmd:
                    return subprocess.CompletedProcess(cmd, 0, "a/tvshow.nfo\n", "")
                raise AssertionError(cmd)

            with mock.patch.object(ci_checks.subprocess, "run", side_effect=fake_run):
                self.assertTrue(checks._changed("a/tvshow.nfo"))
            self.assertTrue(any("deepen failed" in warning for warning in checks.warnings))

    def test_changed_only_warns_when_git_inspection_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            checks = ci_checks.Checks(Path(tmp))

            def fail(cmd, **kwargs):
                raise subprocess.TimeoutExpired(cmd, 60)

            with mock.patch.object(ci_checks.subprocess, "run", side_effect=fail):
                self.assertFalse(checks._changed("a/tvshow.nfo"))
            self.assertTrue(any("git inspection failed" in warning for warning in checks.warnings))

    def test_changed_only_honors_exact_title_baseline_and_rejects_changed_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            episode = self._episode_fixture(root)
            original = episode.read_text(encoding="utf-8").replace(
                "<displayseason>1</displayseason>", "<episode>1</episode><displayseason>1</displayseason>"
            )
            episode.write_text(original, encoding="utf-8")
            baseline = ci_checks.build_metadata_quality_baseline(root)["findings"]
            checks = ci_checks.Checks(root / "meta" / "2027", baseline, "meta/2027/")
            checks._changed_files = {episode.relative_to(root / "meta" / "2027").as_posix()}
            checks.run("media", changed_only=True)
            self.assertFalse(checks.errors)

            episode.write_text(original.replace("English Only Title", "Another English Title"), encoding="utf-8")
            checks = ci_checks.Checks(root / "meta" / "2027", baseline, "meta/2027/")
            checks._changed_files = {episode.relative_to(root / "meta" / "2027").as_posix()}
            checks.run("media", changed_only=True)
            self.assertTrue(any("翻译疑似未完成 (title)" in error for error in checks.errors))

    def test_full_scan_rejects_unregistered_fixture_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._episode_fixture(root)
            result = ci_checks.metadata_quality_checks(root, baseline={})
            self.assertEqual(len(result["errors"]), 2)
            self.assertTrue(any("untranslated_title" in error for error in result["errors"]))
            self.assertTrue(any("missing_episode" in error for error in result["errors"]))

    def test_full_scan_suppresses_exact_baselined_findings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._episode_fixture(root)
            baseline = ci_checks.build_metadata_quality_baseline(root)
            result = ci_checks.metadata_quality_checks(root, baseline=baseline["findings"])
            self.assertFalse(result["errors"])
            self.assertEqual(sum(result["known"].values()), 2)

    def test_root_changed_only_runs_full_quality_pass_against_baseline(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            self._episode_fixture(root)
            baseline = ci_checks.build_metadata_quality_baseline(root)
            target = root / ci_checks.QUALITY_BASELINE_REL
            target.parent.mkdir(parents=True)
            target.write_text(ci_checks.dump_metadata_quality_baseline(baseline), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(MODULE_PATH), "root", "--changed-only"],
                cwd=root, capture_output=True, text=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("metadata quality: 0 error(s), 2 项已知基线缺口", result.stdout)


class ImdbConsistencyChecksTest(unittest.TestCase):
    def _root(self, catalog_imdb="", nfo_imdb="", unique_imdb=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        show = root / "Show"
        show.mkdir()
        parts = ["<tv><title>Show</title><year>2026</year><plot>plot</plot>"]
        if nfo_imdb:
            parts.append(f"<imdbid>{nfo_imdb}</imdbid>")
        for value in unique_imdb if unique_imdb is not None else (
                [nfo_imdb] if nfo_imdb else []):
            parts.append(f'<uniqueid type="imdb">{value}</uniqueid>')
        parts.append("</tv>")
        (show / "tvshow.nfo").write_text("".join(parts), encoding="utf-8")
        catalog = {"works": [{"id": "abc", "path": "Show", "title": "Show",
                              "year": "2026", "imdb": catalog_imdb}]}
        (root / "catalog.json.gz").write_bytes(
            gzip.compress(json.dumps(catalog).encode()))
        return root

    def test_matching_imdb_passes(self):
        checks = ci_checks.Checks(self._root("tt1234567", "tt1234567"))
        self.assertEqual(checks.run("meta", False), 0)
        self.assertFalse(checks.errors)

    def test_nfo_imdb_must_match_catalog(self):
        checks = ci_checks.Checks(self._root("", "tt1234567"))
        self.assertEqual(checks.run("meta", False), 1)
        self.assertTrue(any("does not match catalog value" in e for e in checks.errors))

    def test_nfo_uniqueid_must_match_imdbid(self):
        checks = ci_checks.Checks(self._root("tt1234567", "tt1234567", ["tt7654321"]))
        self.assertEqual(checks.run("meta", False), 1)
        self.assertTrue(any("does not match <imdbid>" in e for e in checks.errors))

    def test_invalid_imdb_format_errors(self):
        checks = ci_checks.Checks(self._root("", "nm123", ["nm123"]))
        self.assertEqual(checks.run("meta", False), 1)
        self.assertTrue(any("must match tt<digits>" in e for e in checks.errors))

    def test_2025_three_works_have_no_stale_imdb(self):
        root = Path(__file__).parents[1] / "meta" / "2025"
        rels = [
            "动漫/2025年-春季番/そろ谷のけいばっち シーズン2 (2025)",
            "动漫/2025年-春季番/师兄啊师兄 年番2 (2025)",
            "动漫/2025年-春季番/葬送的芙莉莲 ～●●的魔法～2期 (2025)",
        ]
        catalog = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
        by_path = {str(w.get("path") or "").strip("/"): w for w in catalog["works"]}
        for rel in rels:
            with self.subTest(work=rel):
                self.assertIn(rel, by_path)
                self.assertEqual(str(by_path[rel].get("imdb") or "").strip(), "")
                tree = ET.parse(root / rel / "tvshow.nfo")
                fields = {node.tag.lower(): (node.text or "").strip()
                          for node in tree.getroot().iter()}
                self.assertEqual(fields.get("imdbid", ""), "")
                unique = [(node.text or "").strip()
                          for node in tree.getroot().iter()
                          if node.tag.lower() == "uniqueid"
                          and (node.attrib.get("type") or "").lower() == "imdb"]
                self.assertEqual(unique, [])


class SeasonCoverageWarningsTest(unittest.TestCase):
    TODAY = dt.date(2026, 12, 31)

    def _work(self, title, tmdb="", series_id="", season=1, episodes=12,
              series_title="", work_id=""):
        return {
            "id": work_id or title[:12].ljust(12, "x"),
            "title": title,
            "year": "2024",
            "tmdb": tmdb,
            "series_id": series_id,
            "series_title": series_title,
            "season_number": season,
            "episodes": episodes,
        }

    def _pages(self, rows):
        return [{"tid": tid, "sn": sn, "eps": eps} for tid, sn, eps in rows]

    def _eps(self, count, date="", name=""):
        return [{"ep": i, "name": name or f"ep{i}", "date": date}
                for i in range(1, count + 1)]

    def _root(self, works, pages, tmdb_ids=None, bangumi=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        year = root / "meta" / "2024"
        year.mkdir(parents=True)
        (year / "catalog.json.gz").write_bytes(
            gzip.compress(json.dumps({"works": works}, ensure_ascii=False).encode()))
        (root / "tmdb_pages.jsonl").write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in pages) + "\n",
            encoding="utf-8")
        if tmdb_ids is not None:
            (root / "tmdb_ids.json").write_text(json.dumps(tmdb_ids), encoding="utf-8")
        if bangumi is not None:
            (root / "bangumi_tmdb.json").write_text(json.dumps(bangumi), encoding="utf-8")
        return root

    def _warnings(self, root):
        return ci_checks.season_coverage_warnings(root, self.TODAY)

    def test_short_season_warns(self):
        root = self._root(
            [self._work("无职转生", tmdb="94664", series_id="tmdb:94664",
                        season=1, episodes=11, series_title="无职转生"),
             self._work("无职转生 第二季", tmdb="94664", series_id="tmdb:94664",
                        season=2, episodes=24, series_title="无职转生")],
            self._pages([("94664", 1, self._eps(23)), ("94664", 2, self._eps(24))]),
        )
        warnings = self._warnings(root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("series 无职转生 (tmdb 94664)", warnings[0])
        self.assertIn("Season 1 只有 11 集，TMDB 23 集", warnings[0])
        self.assertIn("总集数 35 vs TMDB 47", warnings[0])

    def test_equal_counts_do_not_warn(self):
        root = self._root(
            [self._work("作品", series_id="tmdb:123", season=1, episodes=12)],
            self._pages([("123", 1, self._eps(12))]),
        )
        self.assertEqual(self._warnings(root), [])

    def test_missing_whole_season_warns(self):
        root = self._root(
            [self._work("作品", series_id="tmdb:123", season=1, episodes=12)],
            self._pages([("123", 1, self._eps(12)), ("123", 2, self._eps(12))]),
        )
        warnings = self._warnings(root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("缺少 Season 2（TMDB 12 集）", warnings[0])
        self.assertIn("总集数 12 vs TMDB 24", warnings[0])

    def test_split_cour_and_part_splits_are_normalized_by_series_total(self):
        split_cour = self._root(
            [self._work("作品 第一季", series_id="tmdb:200", season=1, episodes=12),
             self._work("作品 第二季", series_id="tmdb:200", season=2, episodes=12)],
            self._pages([("200", 1, self._eps(24))]),
        )
        self.assertEqual(self._warnings(split_cour), [])
        part_split = self._root(
            [self._work("作品 第二季", series_id="tmdb:201", season=2, episodes=12),
             self._work("作品 第二季 第2部分", series_id="tmdb:201", season=2, episodes=12)],
            self._pages([("201", 2, self._eps(24))]),
        )
        self.assertEqual(self._warnings(part_split), [])

    def test_cumulative_season_one_uses_catalog_series_total(self):
        root = self._root(
            [self._work("东京复仇者 三天战争篇", series_id="tmdb:105009",
                        season=1, episodes=13, series_title="东京复仇者 三天战争篇"),
             self._work("东京复仇者", series_id="", season=None, episodes=24),
             self._work("东京复仇者 天竺篇", series_id="", season=None, episodes=13),
             self._work("东京复仇者 圣夜决战篇", series_id="", season=None, episodes=13)],
            self._pages([("105009", 1, self._eps(63))]),
        )
        self.assertEqual(self._warnings(root), [])

    def test_specials_and_future_episodes_are_excluded(self):
        episodes = (self._eps(12, date="2024 年 04 月 01 日")
                    + [{"ep": 13, "name": "总集篇", "date": "2024 年 06 月 01 日"}]
                    + self._eps(2, date="2027 年 01 月 01 日"))
        for index, item in enumerate(episodes[13:], 13):
            item["ep"] = index
        root = self._root(
            [self._work("作品", series_id="tmdb:123", season=1, episodes=12)],
            self._pages([("123", 1, episodes)]),
        )
        self.assertEqual(self._warnings(root), [])

    def test_long_running_series_is_exempt(self):
        root = self._root(
            [self._work("长篇", series_id="tmdb:123", season=1, episodes=1)],
            self._pages([("123", 1, self._eps(232))]),
        )
        self.assertEqual(self._warnings(root), [])

    def test_single_episode_tolerance_and_overcount_do_not_warn(self):
        short_by_one = self._root(
            [self._work("作品", series_id="tmdb:123", season=1, episodes=11)],
            self._pages([("123", 1, self._eps(12))]),
        )
        self.assertEqual(self._warnings(short_by_one), [])
        overcount = self._root(
            [self._work("作品", series_id="tmdb:123", season=1, episodes=25)],
            self._pages([("123", 1, self._eps(24))]),
        )
        self.assertEqual(self._warnings(overcount), [])

    def test_empty_tmdb_page_uses_bangumi_rules(self):
        root = self._root(
            [self._work("无职转生", series_id="tmdb:94664", season=1, episodes=11,
                        series_title="无职转生")],
            self._pages([("94664", 1, [])]),
            bangumi={"277554": {"rules": [
                {"tmdbId": 94664, "season": 1, "end": 23, "start": 1}]}},
        )
        warnings = self._warnings(root)
        self.assertEqual(len(warnings), 1)
        self.assertIn("总集数 11，TMDB 23", warnings[0])

    def test_tmdb_ids_mapping_requires_trusted_source(self):
        works = [self._work("作品", series_id="", season=1, episodes=11,
                            work_id="0123456789ab")]
        trusted = self._root(
            works,
            self._pages([("555", 1, self._eps(23))]),
            tmdb_ids={"0123456789ab": {"tmdb": "555", "source": "validated"}},
        )
        warnings = self._warnings(trusted)
        self.assertEqual(len(warnings), 1)
        self.assertIn("(tmdb 555)", warnings[0])
        untrusted = self._root(
            works,
            self._pages([("555", 1, self._eps(23))]),
            tmdb_ids={"0123456789ab": {"tmdb": "555", "source": "search"}},
        )
        self.assertEqual(self._warnings(untrusted), [])


class MetadataHealthChecksTest(unittest.TestCase):
    TODAY = dt.date(2027, 1, 1)

    def _root(self, year="2026"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "meta" / year).mkdir(parents=True)
        self._next_id = 1
        return root

    def _work_id(self, explicit=""):
        if explicit:
            return explicit
        value = f"{self._next_id:012x}"
        self._next_id += 1
        return value

    def _write_catalog(self, root, year, works):
        catalog = root / "meta" / year / "catalog.json.gz"
        catalog.parent.mkdir(parents=True, exist_ok=True)
        catalog.write_bytes(gzip.compress(
            json.dumps({"works": works}, ensure_ascii=False).encode("utf-8")))

    def _add_movie(self, root, year, rel, *, aired="2020-01-01", sources=None,
                   thumb=False, work_id="", title="电影作品"):
        work = root / "meta" / year / rel
        work.mkdir(parents=True, exist_ok=True)
        stem = Path(rel).name
        (work / f"{stem}.strm").write_text("http://placeholder.invalid\n", encoding="utf-8")
        if sources is not None:
            (work / f"{stem}.sources.json").write_text(
                json.dumps({"schema": 1, "sources": sources}), encoding="utf-8")
        if thumb:
            (work / f"{stem}-thumb.webp.anifin-stat").write_text("{}", encoding="utf-8")
        return {
            "id": self._work_id(work_id), "title": title, "year": year,
            "library": "电影", "path": rel, "episodes": 1,
            "seasons": [{"season": 1, "episodes": [{"ep": 1, "aired": aired}]}],
        }

    def _add_tv(self, root, year, rel, episodes, *, aired="2020-01-01",
                sourced=(), source_counts=None, season="Season 01", work_id="",
                title="TV作品", write_strm=True, write_nfo=False,
                create_season_dir=True):
        work_dir = root / "meta" / year / rel
        season_dir = work_dir / season
        if create_season_dir:
            season_dir.mkdir(parents=True, exist_ok=True)
        else:
            work_dir.mkdir(parents=True, exist_ok=True)
        season_number = int(season.split()[1])
        sourced_set = set(sourced)
        counts = dict(source_counts or {})
        if create_season_dir:
            for ep in episodes:
                stem = f"{title} - S{season_number:02d}E{ep:02d}"
                if write_strm:
                    (season_dir / f"{stem}.strm").write_text(
                        "http://placeholder.invalid\n", encoding="utf-8")
                if write_nfo:
                    (season_dir / f"{stem}.nfo").write_text(
                        "<episodedetails><title>x</title></episodedetails>", encoding="utf-8")
                if ep in sourced_set or ep in counts:
                    count = int(counts.get(ep, 1))
                    if count > 0:
                        (season_dir / f"{stem}.sources.json").write_text(
                            json.dumps({
                                "schema": 1,
                                "season": season_number,
                                "episode": ep,
                                "default_index": 0,
                                "sources": [
                                    {"magnet": f"magnet:?xt=urn:btih:{i:040x}"}
                                    for i in range(count)
                                ],
                            }), encoding="utf-8")
        return {
            "id": self._work_id(work_id), "title": title, "year": year,
            "library": "动漫", "path": rel, "episodes": len(episodes),
            "seasons": [{"season": season_number,
                         "episodes": [{"ep": ep, "aired": aired} for ep in episodes]}],
        }

    def _write_allowlist(self, root, works):
        path = root / "provenance" / "metadata-health-allowlist.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"schema": 1, "works": works}, ensure_ascii=False),
                        encoding="utf-8")

    def test_movie_missing_sources_and_thumb_is_error(self):
        root = self._root()
        rel = "电影/无来源电影 (2026)"
        self._write_catalog(root, "2026", [self._add_movie(root, "2026", rel)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 2)
        self.assertFalse(result["warnings"])
        text = "\n".join(result["errors"])
        self.assertIn(f"meta/2026/{rel}", text)
        self.assertIn("缺视频来源", text)
        self.assertIn("缺分集封面", text)

    def test_movie_with_sources_and_thumb_is_clean(self):
        root = self._root()
        rel = "电影/有来源电影 (2026)"
        work = self._add_movie(root, "2026", rel, thumb=True,
                               sources=[{"magnet": "magnet:?xt=urn:btih:abc"}])
        self._write_catalog(root, "2026", [work])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_movie_empty_sources_counts_as_missing(self):
        root = self._root()
        rel = "电影/空来源电影 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", rel, sources=[], thumb=True)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("缺视频来源", result["errors"][0])
        self.assertNotIn("缺分集封面", result["errors"][0])

    def test_tv_whole_season_missing_sources_is_error(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/整季无来源 (2026)"
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2, 3])])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        message = result["errors"][0]
        self.assertIn(f"meta/2026/{rel}", message)
        self.assertIn("整季无来源 Season 01", message)
        self.assertIn("3/3 集", message)

    def test_tv_partial_episode_missing_sources_is_error(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/缺一集 (2026)"
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2, 3], sourced=[1, 3])])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        message = result["errors"][0]
        self.assertIn("缺来源 Season 01", message)
        self.assertIn("S01E02", message)
        self.assertIn("1/3 集", message)

    def test_tv_with_all_sources_is_clean(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/来源齐全 (2026)"
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2], sourced=[1, 2])])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_airing_movie_missing_sources_is_warning_not_error(self):
        root = self._root()
        rel = "电影/在播新片 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", rel, aired=self.TODAY.isoformat())])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(all("在播/未完结" in item for item in result["warnings"]))

    def test_airing_json_marks_old_aired_work_as_airing(self):
        root = self._root()
        rel = "动漫/2026年-秋季番/在播番 (2026)"
        work = self._add_tv(root, "2026", rel, [1, 2])
        self._write_catalog(root, "2026", [work])
        (root / "airing.json").write_text(json.dumps({"schema": 1, "works": [
            {"id": work["id"], "title": work["title"], "year": "2026",
             "path": rel, "latest_aired": "2026-12-30"}]}, ensure_ascii=False),
            encoding="utf-8")
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("在播/未完结", result["warnings"][0])

    def test_allowlisted_work_warns_with_reason(self):
        root = self._root()
        rel = "电影/确认全网无源 (2026)"
        self._write_catalog(root, "2026", [self._add_movie(root, "2026", rel)])
        self._write_allowlist(root, {f"2026/{rel}": "确认全网无源（人工复核）"})
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(all("allowlisted: 确认全网无源" in item for item in result["warnings"]))

    def test_baseline_suppresses_known_gaps_and_new_gap_errors(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/基线番 (2026)"
        work = self._add_tv(root, "2026", rel, [1, 2, 3])
        self._write_catalog(root, "2026", [work])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        known = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertFalse(known["errors"])
        self.assertFalse(known["warnings"])
        self.assertEqual(known["known"][ci_checks.HEALTH_TV_SEASON], 1)
        # A new missing episode on a completed work is not covered by the baseline.
        self._add_tv(root, "2026", rel, [1, 2, 3, 4], work_id=work["id"], title="TV作品")
        grown = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertEqual(len(grown["errors"]), 1)
        self.assertIn("4/4 集", grown["errors"][0])

    def test_baseline_detects_swapped_missing_episode(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/换集 (2026)"
        work = self._add_tv(root, "2026", rel, [1, 2, 3], sourced=[1])
        self._write_catalog(root, "2026", [work])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        season_dir = root / "meta" / "2026" / rel / "Season 01"
        for ep in (1, 2, 3):
            sidecar = season_dir / f"TV作品 - S01E{ep:02d}.sources.json"
            if ep == 2:
                sidecar.write_text(json.dumps({"schema": 1, "sources": [
                    {"magnet": "magnet:?xt=urn:btih:def"}]}), encoding="utf-8")
            elif ep == 1 and sidecar.exists():
                sidecar.unlink()
        result = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("S01E01", result["errors"][0])
        self.assertIn("S01E03", result["errors"][0])

    def test_health_report_findings_include_baselined_gaps(self):
        root = self._root()
        rel = "电影/已知缺口 (2026)"
        self._write_catalog(root, "2026", [self._add_movie(root, "2026", rel)])
        doc = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        baseline_path = root / ci_checks.HEALTH_BASELINE_REL
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(ci_checks.dump_metadata_health_baseline(doc), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(MODULE_PATH), "root", "--health-report"],
            cwd=root, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::error::", result.stdout)
        self.assertIn("metadata health: 0 error(s), 0 warning(s)", result.stdout)
        self.assertIn("metadata health: backlog total=2 works=1 "
                      "whole_season_no_source=0 episode_gaps=0 "
                      "low_source_outliers=0 movie_no_source=1 movie_no_thumb=1",
                      result.stdout)
        self.assertIn("metadata health: backlog whole-season by year: -", result.stdout)
        self.assertIn(f"metadata health finding: meta/2026/{rel}: 缺视频来源", result.stdout)
        self.assertIn(f"metadata health finding: meta/2026/{rel}: 缺分集封面", result.stdout)

    def test_health_backlog_summary_prioritises_whole_season_gaps(self):
        root = self._root()
        tv_rel = "动漫/2026年-冬季番/整季无来源 (2026)"
        movie_rel = "电影/缺来源电影 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", movie_rel),
            self._add_tv(root, "2026", tv_rel, [1, 2, 3]),
        ])
        doc = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        baseline_path = root / ci_checks.HEALTH_BASELINE_REL
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(ci_checks.dump_metadata_health_baseline(doc), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(MODULE_PATH), "root", "--health-report"],
            cwd=root, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("metadata health: backlog total=3 works=2 "
                      "whole_season_no_source=1 episode_gaps=0 "
                      "low_source_outliers=0 movie_no_source=1 movie_no_thumb=1",
                      result.stdout)
        self.assertIn("metadata health: backlog whole-season by year: 2026=1",
                      result.stdout)
        top = [line for line in result.stdout.splitlines()
               if line.startswith("metadata health: backlog top whole-season: ")]
        self.assertEqual(len(top), 1)
        self.assertIn(f"meta/2026/{tv_rel}: 整季无来源 Season 01", top[0])
        findings = [line for line in result.stdout.splitlines()
                    if line.startswith("metadata health finding: ")]
        self.assertTrue(findings[0].endswith("整季无来源 Season 01（3/3 集无 .sources.json 或 sources 为空）"))
        self.assertIn("缺视频来源", findings[1])
        self.assertIn("缺分集封面", findings[2])

    def test_baseline_shrink_with_different_episode_errors(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/缩集换集 (2026)"
        work = self._add_tv(root, "2026", rel, [1, 2, 3], sourced=[1])
        self._write_catalog(root, "2026", [work])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        season_dir = root / "meta" / "2026" / rel / "Season 01"
        (season_dir / "TV作品 - S01E01.sources.json").unlink()
        for ep in (2, 3):
            (season_dir / f"TV作品 - S01E{ep:02d}.sources.json").write_text(
                json.dumps({"schema": 1, "sources": [
                    {"magnet": "magnet:?xt=urn:btih:def"}]}), encoding="utf-8")
        result = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("S01E01", result["errors"][0])
        self.assertEqual(sum(result["known"].values()), 0)

    def test_baseline_subset_is_suppressed(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/基线缩集 (2026)"
        work = self._add_tv(root, "2026", rel, [1, 2, 3], sourced=[1])
        self._write_catalog(root, "2026", [work])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        season_dir = root / "meta" / "2026" / rel / "Season 01"
        (season_dir / "TV作品 - S01E03.sources.json").write_text(
            json.dumps({"schema": 1, "sources": [
                {"magnet": "magnet:?xt=urn:btih:def"}]}), encoding="utf-8")
        result = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertFalse(result["errors"])
        self.assertEqual(sum(result["known"].values()), 1)

    def test_title_with_episode_digits_uses_sxxeyy_capture(self):
        root = self._root()
        title = "BRAVE10～真田十勇士～"
        rel = f"动漫/2026年-冬季番/{title} (2026)"
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 12)),
                         sourced=[1], title=title)])
        findings = ci_checks.metadata_health_findings(root, self.TODAY)
        self.assertEqual(len(findings), 1)
        self.assertEqual(findings[0]["missing_episodes"],
                         [f"S01E{ep:02d}" for ep in range(2, 12)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("S01E11", result["errors"][0])
        self.assertIn("10/11 集", result["errors"][0])

    def test_tv_without_strm_uses_catalog_and_nfo_episodes(self):
        root = self._root()
        nfo_rel = "动漫/2021年-春季番/时光代理人 第一季 (2021)"
        catalog_rel = "动漫/2026年-冬季番/超辉夜姬！ (2026)"
        self._write_catalog(root, "2021", [
            self._add_tv(root, "2021", nfo_rel, list(range(1, 12)),
                         write_strm=False, write_nfo=True),
        ])
        catalog_work = self._add_tv(root, "2026", catalog_rel, [1],
                                    create_season_dir=False)
        catalog_work["seasons"][0]["episodes"] = []
        self._write_catalog(root, "2026", [catalog_work])
        findings = {item["key"]: item for item in ci_checks.metadata_health_findings(root, self.TODAY)}
        nfo_finding = findings[f"2021/{nfo_rel}"]
        self.assertEqual(len(nfo_finding["missing_episodes"]), 11)
        self.assertIn("整季无来源 Season 01（11/11 集", nfo_finding["detail"])
        catalog_finding = findings[f"2026/{catalog_rel}"]
        self.assertEqual(catalog_finding["missing_episodes"], ["S01E01"])
        self.assertIn("整季无来源 Season 01（1/1 集", catalog_finding["detail"])

    def test_airing_45_day_boundary(self):
        root = self._root()
        inside = "电影/45天内 (2026)"
        outside = "电影/46天外 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", inside,
                            aired=(self.TODAY - dt.timedelta(days=45)).isoformat()),
            self._add_movie(root, "2026", outside,
                            aired=(self.TODAY - dt.timedelta(days=46)).isoformat()),
        ])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertTrue(any(inside in item for item in result["warnings"]))
        self.assertFalse(any(outside in item for item in result["warnings"]))
        self.assertTrue(any(outside in item for item in result["errors"]))
        self.assertFalse(any(inside in item for item in result["errors"]))

    def test_chinese_aired_date_is_airing(self):
        root = self._root()
        rel = "电影/中文日期 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", rel, aired="2026 年 12 月 30 日")])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertTrue(all("在播/未完结" in item for item in result["warnings"]))

    def test_allowlist_blank_reason_is_ignored(self):
        root = self._root()
        rel = "电影/空原因白名单 (2026)"
        self._write_catalog(root, "2026", [self._add_movie(root, "2026", rel)])
        self._write_allowlist(root, {f"2026/{rel}": "   "})
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 2)
        self.assertFalse(result["warnings"])

    def test_write_health_baseline_cli_and_airing_markers(self):
        root = self._root()
        today = dt.date.today()
        old_rel = "电影/旧片 (2026)"
        airing_rel = "电影/在播 (2026)"
        allow_rel = "电影/白名单 (2026)"
        self._write_catalog(root, "2026", [
            self._add_movie(root, "2026", old_rel),
            self._add_movie(root, "2026", airing_rel, aired=today.isoformat()),
            self._add_movie(root, "2026", allow_rel),
        ])
        self._write_allowlist(root, {f"2026/{allow_rel}": "确认全网无源"})
        result = subprocess.run(
            [sys.executable, str(MODULE_PATH), "root", "--write-health-baseline"],
            cwd=root, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::error::", result.stdout)
        doc = json.loads((root / ci_checks.HEALTH_BASELINE_REL).read_text(encoding="utf-8"))
        old_entry = doc["works"][f"2026/{old_rel}"]
        self.assertIs(old_entry["movie_sources"], True)
        self.assertIs(old_entry["movie_thumb"], True)
        airing_entry = doc["works"][f"2026/{airing_rel}"]
        self.assertEqual(airing_entry["movie_sources"], "airing")
        self.assertEqual(airing_entry["movie_thumb"], "airing")
        self.assertNotIn(f"2026/{allow_rel}", doc["works"])
        # Airing markers stop suppressing once the work leaves the airing window.
        later = today + dt.timedelta(days=100)
        expired = ci_checks.metadata_health_checks(
            root, later, baseline=doc["works"], allowlist={"2026/" + allow_rel: "确认全网无源"})
        self.assertTrue(any(airing_rel in item for item in expired["errors"]))
        self.assertFalse(any(old_rel in item for item in expired["errors"]))
        self.assertTrue(any(allow_rel in item and "allowlisted" in item
                            for item in expired["warnings"]))

    def test_tv_low_source_outlier_is_error_with_stats(self):
        root = self._root()
        rel = "动漫/2026年-夏季番/来源偏少 (2026)"
        counts = {1: 2, 2: 2, 3: 20, 4: 20, 5: 20, 6: 20, 7: 20, 8: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 9)),
                         source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        message = result["errors"][0]
        self.assertIn("来源明显偏少 Season 01", message)
        self.assertIn("S01E01(2), S01E02(2)", message)
        self.assertIn("同季 8 集有来源，中位数 20", message)
        self.assertIn("阈值 <= 4（中位数 × 20%，至少 1）", message)
        outliers = [item for item in result["findings"]
                    if item["kind"] == ci_checks.HEALTH_TV_OUTLIER]
        self.assertEqual(len(outliers), 1)
        self.assertEqual(outliers[0]["outlier_episodes"], ["S01E01", "S01E02"])
        self.assertEqual(outliers[0]["median_sources"], 20)
        self.assertEqual(outliers[0]["source_threshold"], 4)

    def test_single_source_design_season_is_not_outlier(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/单来源设计 (2026)"
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 9)),
                         sourced=range(1, 9))])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_normal_varied_season_has_no_outlier(self):
        root = self._root()
        rel = "动漫/2026年-春季番/正常分布 (2026)"
        counts = {1: 10, 2: 11, 3: 9, 4: 12, 5: 10, 6: 8}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 7)),
                         source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_airing_low_source_outlier_is_warning(self):
        root = self._root()
        rel = "动漫/2026年-冬季番/在播少源 (2026)"
        counts = {1: 1, 2: 20, 3: 20, 4: 20, 5: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 6)),
                         aired=self.TODAY.isoformat(), source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("来源明显偏少 Season 01", result["warnings"][0])
        self.assertIn("在播/未完结", result["warnings"][0])

    def test_baseline_outlier_converges_and_growth_errors(self):
        root = self._root()
        rel = "动漫/2026年-夏季番/基线少源 (2026)"
        counts = {1: 2, 2: 2, 3: 20, 4: 20, 5: 20, 6: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 7)),
                         source_counts=counts)])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        self.assertEqual(
            baseline["works"][f"2026/{rel}"]["low_source_seasons"],
            {"Season 01": {"S01E01": 2, "S01E02": 2}})
        known = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertFalse(known["errors"])
        self.assertFalse(known["warnings"])
        self.assertEqual(known["known"][ci_checks.HEALTH_TV_OUTLIER], 1)
        # Improving a low episode converges; a newly low episode errors.
        season_dir = root / "meta" / "2026" / rel / "Season 01"
        (season_dir / "TV作品 - S01E01.sources.json").write_text(
            json.dumps({"schema": 1, "sources": [
                {"magnet": f"magnet:?xt=urn:btih:{i:040x}"} for i in range(20)]}),
            encoding="utf-8")
        improved = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertFalse(improved["errors"])
        self.assertEqual(improved["known"][ci_checks.HEALTH_TV_OUTLIER], 1)
        (season_dir / "TV作品 - S01E03.sources.json").write_text(
            json.dumps({"schema": 1, "sources": [
                {"magnet": "magnet:?xt=urn:btih:abc"}]}), encoding="utf-8")
        worsened = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertEqual(len(worsened["errors"]), 1)
        self.assertIn("S01E02(2), S01E03(1)", worsened["errors"][0])

    def test_baseline_known_episode_source_count_drop_errors(self):
        root = self._root()
        rel = "动漫/2026年-夏季番/已知分集变差 (2026)"
        counts = {1: 2, 2: 2, 3: 20, 4: 20, 5: 20, 6: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 7)),
                         source_counts=counts)])
        baseline = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        season_dir = root / "meta" / "2026" / rel / "Season 01"
        # Still low but improved over baseline: converges, no error.
        (season_dir / "TV作品 - S01E01.sources.json").write_text(
            json.dumps({"schema": 1, "season": 1, "episode": 1, "default_index": 0,
                        "sources": [
                            {"magnet": f"magnet:?xt=urn:btih:{i:040x}"}
                            for i in range(3)]}), encoding="utf-8")
        improved = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertFalse(improved["errors"])
        self.assertEqual(improved["known"][ci_checks.HEALTH_TV_OUTLIER], 1)
        # Same known episode drops below its baseline count: error.
        (season_dir / "TV作品 - S01E01.sources.json").write_text(
            json.dumps({"schema": 1, "season": 1, "episode": 1, "default_index": 0,
                        "sources": [{"magnet": "magnet:?xt=urn:btih:abc"}]}),
            encoding="utf-8")
        worsened = ci_checks.metadata_health_checks(
            root, self.TODAY, baseline=baseline["works"], allowlist={})
        self.assertEqual(len(worsened["errors"]), 1)
        self.assertIn("已知分集来源数下降: S01E01(2->1)", worsened["errors"][0])
        self.assertIn("S01E01(1), S01E02(2)", worsened["errors"][0])
        self.assertEqual(worsened["known"][ci_checks.HEALTH_TV_OUTLIER], 0)
        outlier = [item for item in worsened["findings"]
                   if item["kind"] == ci_checks.HEALTH_TV_OUTLIER][0]
        self.assertEqual(outlier["status"], "error")
        self.assertEqual(outlier["worsened_episodes"],
                         {"S01E01": {"baseline": 2, "current": 1}})

    def test_three_episode_season_skips_outlier_detection(self):
        root = self._root()
        rel = "动漫/2026年-春季番/三集边界 (2026)"
        counts = {1: 1, 2: 20, 3: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2, 3], source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_median_four_season_skips_outlier_detection(self):
        root = self._root()
        rel = "动漫/2026年-春季番/中位数四边界 (2026)"
        counts = {1: 1, 2: 4, 3: 4, 4: 4}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2, 3, 4], source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertFalse(result["errors"])
        self.assertFalse(result["warnings"])
        self.assertEqual(result["findings"], [])

    def test_median_five_four_episode_season_flags_outlier(self):
        root = self._root()
        rel = "动漫/2026年-春季番/中位数五边界 (2026)"
        counts = {1: 1, 2: 5, 3: 5, 4: 5}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, [1, 2, 3, 4], source_counts=counts)])
        result = ci_checks.metadata_health_checks(root, self.TODAY)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("来源明显偏少 Season 01: S01E01(1)", result["errors"][0])
        self.assertIn("同季 4 集有来源，中位数 5", result["errors"][0])
        self.assertIn("阈值 <= 1（中位数 × 20%，至少 1）", result["errors"][0])

    def test_health_report_machine_readable_outlier_surfaces_known_gap(self):
        root = self._root()
        rel = "动漫/2026年-夏季番/报告少源 (2026)"
        counts = {1: 2, 2: 2, 3: 20, 4: 20, 5: 20, 6: 20}
        self._write_catalog(root, "2026", [
            self._add_tv(root, "2026", rel, list(range(1, 7)),
                         source_counts=counts)])
        doc = ci_checks.build_metadata_health_baseline(root, self.TODAY)
        baseline_path = root / ci_checks.HEALTH_BASELINE_REL
        baseline_path.parent.mkdir(parents=True, exist_ok=True)
        baseline_path.write_text(ci_checks.dump_metadata_health_baseline(doc),
                                 encoding="utf-8")
        result = subprocess.run(
            [sys.executable, str(MODULE_PATH), "root", "--health-report"],
            cwd=root, capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("::error::", result.stdout)
        self.assertIn(f"metadata health finding: meta/2026/{rel}: 来源明显偏少",
                      result.stdout)
        self.assertIn(f"metadata health top: [known] meta/2026/{rel}: 来源明显偏少",
                      result.stdout)
        issue_lines = [line[len("metadata health issue: "):]
                       for line in result.stdout.splitlines()
                       if line.startswith("metadata health issue: ")]
        self.assertEqual(len(issue_lines), 1)
        issue = json.loads(issue_lines[0])
        self.assertEqual(issue["status"], "known")
        self.assertEqual(issue["kind"], ci_checks.HEALTH_TV_OUTLIER)
        self.assertEqual(issue["year"], "2026")
        self.assertEqual(issue["title"], "TV作品")
        self.assertEqual(issue["season"], "Season 01")
        self.assertEqual(issue["episodes"], [
            {"episode": "S01E01", "sources": 2},
            {"episode": "S01E02", "sources": 2},
        ])
        self.assertEqual(issue["median_sources"], 20)
        self.assertEqual(issue["threshold"], 4)
        self.assertIn("中位数 × 20%", issue["threshold_basis"])

    def test_dump_baseline_roundtrips(self):
        doc = {"schema": 1, "generated": "2027-01-01", "works": {
            "2026/动漫/作品 (2026)": {
                "seasons": {"Season 01": ["S01E02", "S01E03"]},
                "airing_seasons": ["Season 01"],
            },
            "2026/电影/影片 (2026)": {"movie_sources": "airing", "movie_thumb": True},
        }}
        text = ci_checks.dump_metadata_health_baseline(doc)
        self.assertEqual(json.loads(text), doc)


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
