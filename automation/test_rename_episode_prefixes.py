import gzip
import json
from pathlib import Path
import tempfile
import unittest

import rename_episode_prefixes as R

WORK_PATH = "动漫/2025年-冬季番/中文作品 (2025)"
ROMAN = "Roman Title"
TITLE = "中文作品"


class RenameEpisodePrefixesTest(unittest.TestCase):
    def make_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "manifest.json").write_text(json.dumps({
            "schema": 1, "years": {"2024": {}, "2025": {}}}), encoding="utf-8")
        self.write_catalog(root, "2025", [
            {"id": "w1", "title": TITLE, "path": WORK_PATH,
             "seasons": [{"season": 1, "episodes": [
                 {"ep": 1, "thumb": f"Season 01/{ROMAN} - S01E01-thumb.webp"},
                 {"ep": 2, "thumb": f"Season 01/{ROMAN} - S01E02-thumb.webp"},
             ]}]},
            {"id": "w2", "title": "已有中文", "path": "动漫/2025年-冬季番/已有中文 (2025)",
             "seasons": [{"season": 1, "episodes": [
                 {"ep": 1, "thumb": "Season 01/已有中文 - S01E01-thumb.webp"}]}]},
            {"id": "w3", "title": "English Title", "path": "动漫/2025年-冬季番/English Title (2025)",
             "seasons": [{"season": 1, "episodes": []}]},
        ])
        self.write_catalog(root, "2024", [
            {"id": "w4", "title": "旧年作品", "path": "动漫/2024年-冬季番/旧年作品 (2024)",
             "seasons": [{"season": 1, "episodes": []}]},
        ])
        season = root / "meta" / "2025" / WORK_PATH / "Season 01"
        season.mkdir(parents=True)
        (season / f"{ROMAN} - S01E01.nfo").write_text("<episodedetails/>", encoding="utf-8")
        (season / f"{ROMAN} - S01E01.strm").write_text("strm\n", encoding="utf-8")
        (season / f"{ROMAN} - S01E01.sources.json").write_text('{"episode":1}', encoding="utf-8")
        (season / f"{ROMAN} - S01E01.danmaku.json").write_text('{"episode":1}', encoding="utf-8")
        (season / f"{ROMAN} - S01E01-thumb.webp.anifin-stat").write_text(json.dumps({
            "app": "anifin", "kind": "stat", "path": f"{WORK_PATH}/Season 01/{ROMAN} - S01E01-thumb.webp",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        (season / f"{ROMAN} - S01E02-thumb.webp").write_bytes(b"RIFFxxxxWEBP")
        other = root / "meta" / "2025" / "动漫" / "2025年-冬季番" / "已有中文 (2025)" / "Season 01"
        other.mkdir(parents=True)
        (other / "已有中文 - S01E01.strm").write_text("keep\n", encoding="utf-8")
        english = root / "meta" / "2025" / "动漫" / "2025年-冬季番" / "English Title (2025)" / "Season 01"
        english.mkdir(parents=True)
        (english / "English Title - S01E01.strm").write_text("keep\n", encoding="utf-8")
        old2024 = root / "meta" / "2024" / "动漫" / "2024年-冬季番" / "旧年作品 (2024)" / "Season 01"
        old2024.mkdir(parents=True)
        (old2024 / "Old Title - S01E01.strm").write_text("old\n", encoding="utf-8")
        prov = root / "provenance"
        prov.mkdir()
        (prov / "episode_sources.json").write_text(json.dumps({"entries": [
            {"path": f"{WORK_PATH}/Season 01/{ROMAN} - S01E01.sources.json"},
        ]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (prov / "danmaku_bilibili.json").write_text(json.dumps({"entries": [
            {"path": f"{WORK_PATH}/Season 01/{ROMAN} - S01E01.danmaku.json"},
        ]}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return root

    @staticmethod
    def write_catalog(root, year, works):
        year_dir = root / "meta" / year
        year_dir.mkdir(parents=True, exist_ok=True)
        (year_dir / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(
            {"count": len(works), "works": works}, ensure_ascii=False,
            separators=(",", ":")).encode(), mtime=0))

    def test_dry_run_then_apply_single_year(self):
        root = self.make_root()
        season = root / "meta" / "2025" / WORK_PATH / "Season 01"
        R.main(["--root", str(root), "--year", "2025"])
        self.assertTrue((season / f"{ROMAN} - S01E01.nfo").exists())
        self.assertFalse((season / f"{TITLE} - S01E01.nfo").exists())
        R.main(["--root", str(root), "--year", "2025", "--apply"])
        for name in (".nfo", ".strm", ".sources.json", ".danmaku.json"):
            self.assertFalse((season / f"{ROMAN} - S01E01{name}").exists())
            self.assertTrue((season / f"{TITLE} - S01E01{name}").exists())
        self.assertFalse((season / f"{ROMAN} - S01E01-thumb.webp.anifin-stat").exists())
        self.assertTrue((season / f"{TITLE} - S01E01-thumb.webp.anifin-stat").exists())
        self.assertTrue((season / f"{TITLE} - S01E02-thumb.webp").exists())
        stat = json.loads((season / f"{TITLE} - S01E01-thumb.webp.anifin-stat").read_text(encoding="utf-8"))
        self.assertEqual(stat["path"], f"{WORK_PATH}/Season 01/{TITLE} - S01E01-thumb.webp")
        catalog = json.loads(gzip.decompress((root / "meta" / "2025" / "catalog.json.gz").read_bytes()))
        thumbs = [ep["thumb"] for ep in catalog["works"][0]["seasons"][0]["episodes"]]
        self.assertEqual(thumbs, [f"Season 01/{TITLE} - S01E01-thumb.webp",
                                  f"Season 01/{TITLE} - S01E02-thumb.webp"])
        prov = json.loads((root / "provenance" / "episode_sources.json").read_text(encoding="utf-8"))
        self.assertEqual(prov["entries"][0]["path"],
                         f"{WORK_PATH}/Season 01/{TITLE} - S01E01.sources.json")
        danmaku = json.loads((root / "provenance" / "danmaku_bilibili.json").read_text(encoding="utf-8"))
        self.assertEqual(danmaku["entries"][0]["path"],
                         f"{WORK_PATH}/Season 01/{TITLE} - S01E01.danmaku.json")
        other = root / "meta" / "2025" / "动漫" / "2025年-冬季番" / "已有中文 (2025)" / "Season 01"
        self.assertTrue((other / "已有中文 - S01E01.strm").exists())
        english = root / "meta" / "2025" / "动漫" / "2025年-冬季番" / "English Title (2025)" / "Season 01"
        self.assertTrue((english / "English Title - S01E01.strm").exists())
        old2024 = root / "meta" / "2024" / "动漫" / "2024年-冬季番" / "旧年作品 (2024)" / "Season 01"
        self.assertTrue((old2024 / "Old Title - S01E01.strm").exists())

    def test_media_root_renames_thumb_binary_and_prefixed_stat_path(self):
        root = self.make_root()
        media = root / "media-2025"
        media_season = media / WORK_PATH / "Season 01"
        media_season.mkdir(parents=True)
        (media_season / f"{ROMAN} - S01E01-thumb.webp").write_bytes(b"RIFFxxxxWEBP")
        season = root / "meta" / "2025" / WORK_PATH / "Season 01"
        stat_path = season / f"{ROMAN} - S01E01-thumb.webp.anifin-stat"
        stat_path.write_text(json.dumps({
            "path": f"anifin-media-2025/{WORK_PATH}/Season 01/{ROMAN} - S01E01-thumb.webp",
        }, ensure_ascii=False, sort_keys=True, separators=(",", ":")), encoding="utf-8")
        R.main(["--root", str(root), "--year", "2025",
                "--media-root", str(media), "--apply"])
        self.assertFalse((media_season / f"{ROMAN} - S01E01-thumb.webp").exists())
        self.assertTrue((media_season / f"{TITLE} - S01E01-thumb.webp").exists())
        stat = json.loads((season / f"{TITLE} - S01E01-thumb.webp.anifin-stat").read_text(encoding="utf-8"))
        self.assertEqual(stat["path"],
                         f"anifin-media-2025/{WORK_PATH}/Season 01/{TITLE} - S01E01-thumb.webp")

    def test_collision_is_rejected(self):
        root = self.make_root()
        season = root / "meta" / "2025" / WORK_PATH / "Season 01"
        (season / f"{TITLE} - S01E01.nfo").write_text("existing", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "rename collision"):
            R.plan_year(root, "2025")


if __name__ == "__main__":
    unittest.main()
