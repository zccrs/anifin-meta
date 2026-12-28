import gzip
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "run_metadata_sync.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("run_metadata_sync", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class RunMetadataSyncTest(unittest.TestCase):
    def make_root(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "meta" / "2024" / "动漫" / "2024年-夏季番" / "作品 (2024)").mkdir(parents=True)
        (root / "manifest.json").write_text(json.dumps({"schema": 1, "years": {
            "2024": {"meta_repo": "anifin-meta-2024", "media_repo": "anifin-media-2024"}}}))
        (root / "meta" / "2024" / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(
            {"count": 1, "works": [{"id": "w1", "year": 2024,
                                    "path": "动漫/2024年-夏季番/作品 (2024)"}]}).encode()))
        (root / "meta" / "2024" / "动漫" / "2024年-夏季番" / "作品 (2024)" / "tvshow.nfo").write_text("<tvshow/>")
        (root / "automation").mkdir()
        (root / "automation" / "bangumi-state.json").write_text("{}")
        return root

    def test_classify_routes_image_to_media_and_stat_to_meta(self):
        mod = load_tool()
        root = self.make_root()
        work = root / "work"
        manifest, years = mod.assemble_work(root, work)
        wdir = work / "动漫" / "2024年-夏季番" / "作品 (2024)"
        (wdir / "poster.webp").write_bytes(b"RIFFxxxxWEBP")
        (wdir / "Season 01").mkdir()
        (wdir / "Season 01" / "作品 - S01E01.sources.json").write_text("[]")
        (work / "automation" / "bangumi-state.json").write_text('{"x": 1}')
        mod.git(work, "add", "-A")
        meta, media, root_changes, _ = mod.classify_changes(root, work, manifest)
        rel = "动漫/2024年-夏季番/作品 (2024)"
        self.assertIn(rel + "/poster.webp", media["2024"])
        self.assertIn(rel + "/poster.webp.anifin-stat", meta["2024"])
        self.assertNotIn(rel + "/poster.webp", meta["2024"])
        stat = json.loads(meta["2024"][rel + "/poster.webp.anifin-stat"])
        self.assertEqual(stat["path"], "anifin-media-2024/" + rel + "/poster.webp")
        self.assertIn(rel + "/Season 01/作品 - S01E01.sources.json", meta["2024"])
        self.assertIn("automation/bangumi-state.json", root_changes)

    def test_common_stat_path_has_media_repo_prefix(self):
        mod = load_tool()
        root = self.make_root()
        work = root / "work"
        manifest, _ = mod.assemble_work(root, work)
        avatar = work / "cast" / "voice.webp"
        avatar.parent.mkdir(parents=True)
        avatar.write_bytes(b"RIFFxxxxWEBP")
        mod.git(work, "add", "-A")
        meta, media, _, _ = mod.classify_changes(root, work, manifest)
        self.assertIn("cast/voice.webp", media["common"])
        stat = json.loads(meta["common"]["cast/voice.webp.anifin-stat"])
        self.assertEqual(stat["path"], "anifin-media-common/cast/voice.webp")

    def test_path_year_from_catalog(self):
        mod = load_tool()
        cat = {"works": [{"year": 2024, "path": "动漫/2024年-夏季番/作品 (2024)"}]}
        self.assertEqual(mod.path_year("动漫/2024年-夏季番/作品 (2024)/poster.webp", cat), "2024")


if __name__ == "__main__":
    unittest.main()
