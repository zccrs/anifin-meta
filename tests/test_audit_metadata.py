import gzip
import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

from tools.audit_metadata import audit


class MetadataAuditTests(unittest.TestCase):
    def test_reports_missing_images_translation_sources_and_catalog_episode(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            year = root / "meta" / "2025"
            work_rel = "动漫/2025年-秋季番/作品 (2025)"
            work = year / work_rel
            season = work / "Season 01"
            season.mkdir(parents=True)
            catalog = {
                "works": [{
                    "id": "0123456789ab", "title": "作品", "year": "2025",
                    "path": work_rel, "library": "动漫", "episodes": 3,
                    "plot": "中文简介", "seasons": [{"season": 1, "episodes": [
                        {"ep": 1}, {"ep": 2}, {"ep": 3},
                    ]}],
                }]
            }
            (year / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps(catalog, ensure_ascii=False).encode()))
            show = ET.Element("tv")
            ET.SubElement(show, "title").text = "作品"
            ET.SubElement(show, "plot").text = "中文简介"
            ET.ElementTree(show).write(work / "tvshow.nfo", encoding="utf-8")
            for ep, title, plot in ((1, "第一集", "中文简介"), (2, "Episode Two", "日本語のあらすじ")):
                node = ET.Element("episodedetails")
                ET.SubElement(node, "title").text = title
                ET.SubElement(node, "plot").text = plot
                path = season / f"作品 - S01E{ep:02d}.nfo"
                ET.ElementTree(node).write(path, encoding="utf-8")
                (season / f"作品 - S01E{ep:02d}.strm").write_text("placeholder")
            (season / "作品 - S01E01.sources.json").write_text('{"sources":[]}')
            (season / "作品 - S01E02.sources.json").write_text('{"sources":[{}]}')
            (season / "作品 - S01E02-thumb.webp.anifin-stat").write_text("{}")

            rows, totals = audit(root)
            kinds = {row["issue"]: row for row in rows}
            self.assertEqual(totals["works"], 1)
            self.assertEqual(kinds["缺海报"]["count"], 1)
            self.assertEqual(kinds["缺分集图"]["files"], "meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E01-thumb.(jpg|jpeg|png|webp) | meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E03-thumb.(jpg|jpeg|png|webp)")
            self.assertEqual(kinds["缺视频来源"]["files"], "meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E01.sources.json | meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E03.sources.json")
            self.assertEqual(kinds["缺翻译（标题/简介）"]["files"], "meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E02.nfo [title] | meta/2025/动漫/2025年-秋季番/作品 (2025)/Season 01/作品 - S01E02.nfo [plot]")
            self.assertEqual(kinds["缺分集元数据/疑似缺集"]["count"], 1)
            self.assertEqual(kinds["来源集数不全（仅1个来源）"]["count"], 1)

    def test_movie_source_translation_extra_nfo_invalid_xml_and_field_diffs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            year = root / "meta" / "2024"
            work = year / "电影" / "片名"
            work.mkdir(parents=True)
            catalog = {"works": [{"path": "电影/片名", "title": "目录标题", "plot": "目录简介", "library": "电影"}]}
            (year / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog, ensure_ascii=False).encode()))
            (work / "movie.nfo").write_text("<movie><title>English Name</title><plot>English synopsis</plot></movie>")
            (work / "movie.sources.json").write_text('{"sources":[]}')
            season = work / "Season 01"
            season.mkdir()
            (season / "Film - S01E09.nfo").write_text("<episodedetails><title>broken")
            rows, _ = audit(root)
            kinds = {r["issue"]: r for r in rows}
            self.assertEqual(kinds["缺视频来源"]["files"], "meta/2024/电影/片名/Season 01/Film - S01E09.sources.json | meta/2024/电影/片名/movie.sources.json")
            self.assertIn("movie.nfo [title]", kinds["缺翻译（标题/简介）"]["files"])
            self.assertIn("movie.nfo [plot]", kinds["缺翻译（标题/简介）"]["files"])
            self.assertEqual(kinds["多余分集NFO"]["files"], "meta/2024/电影/片名/Season 01/Film - S01E09.nfo")
            self.assertIn("S01E09.nfo", kinds["无效NFO XML"]["files"])
            self.assertIn("title: differs", kinds["NFO字段与catalog不一致/缺失"]["files"])

    def test_missing_nfo_episode_still_checks_source_and_thumb(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            year = root / "meta" / "2025"
            work = year / "动漫" / "作品"
            season = work / "Season 01"
            season.mkdir(parents=True)
            catalog = {"works": [{"path": "动漫/作品", "title": "作品", "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}]}
            (year / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(catalog, ensure_ascii=False).encode()))
            rows, _ = audit(root)
            kinds = {r["issue"]: r for r in rows}
            self.assertEqual(kinds["缺视频来源"]["files"], "meta/2025/动漫/作品/Season 01/S01E01.sources.json")
            self.assertEqual(kinds["缺分集图"]["count"], 1)
            self.assertEqual(kinds["缺分集元数据/疑似缺集"]["count"], 1)

    def test_translation_heuristic(self):
        from tools.audit_metadata import translated_text
        self.assertTrue(translated_text("中文标题"))
        self.assertFalse(translated_text("English title"))
        self.assertFalse(translated_text("日本語のタイトル"))


if __name__ == "__main__":
    unittest.main()
