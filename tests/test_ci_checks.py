import importlib.util
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "tools" / "ci_checks.py"
spec = importlib.util.spec_from_file_location("ci_checks", MODULE_PATH)
ci_checks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ci_checks)


class SeriesChecksTest(unittest.TestCase):
    def test_title_siblings_require_one_non_work_series_id(self):
        checks = ci_checks.Checks(Path("."))
        checks._check_series([
            {"path": "a/tvshow.nfo", "series_id": "", "series_title": "Series", "season_number": "1", "season_label": "第一季"},
            {"path": "b/tvshow.nfo", "series_id": "0123456789ab", "series_title": "Series", "season_number": "2", "season_label": "第二季"},
        ])
        self.assertTrue(any("missing series_id" in e for e in checks.warnings))
        self.assertTrue(any("looks like work id" in e for e in checks.errors))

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

    def test_episode_season_must_match_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            season = root / "Show" / "Season 04"
            season.mkdir(parents=True)
            (season / "Show - S01E01.nfo").write_text("<episodedetails><title>x</title></episodedetails>")
            checks = ci_checks.Checks(root)
            self.assertEqual(checks.run("meta", False), 1)
            self.assertTrue(any("does not match directory Season 04" in e for e in checks.errors))


if __name__ == "__main__":
    unittest.main()
