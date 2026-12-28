import gzip
import importlib.util
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "prepare_meta_layers.py"


def load_tool():
    spec = importlib.util.spec_from_file_location("prepare_meta_layers", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class PrepareMetaLayersTest(unittest.TestCase):
    def make_tree(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        (root / "meta" / "2024" / "动漫" / "2024年-夏季番" / "作品 (2024)" / "Season 01").mkdir(parents=True)
        (root / "meta" / "common" / "cast").mkdir(parents=True)
        subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "master"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
        subprocess.run(["git", "-C", str(root), "update-index", "--add", "--cacheinfo",
                        "160000," + "a" * 40 + ",meta/2024"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "gitlinks"], check=True)
        (root / "tmdb_ids.json").write_text("{}", encoding="utf-8")
        w = root / "meta" / "2024" / "动漫" / "2024年-夏季番" / "作品 (2024)"
        (w / "tvshow.nfo").write_text("<tvshow/>", encoding="utf-8")
        # deliberately invalid JSON: build must not parse .anifin-stat content
        (w / "poster.webp.anifin-stat").write_text("not-json", encoding="utf-8")
        (w / "Season 01" / "S01E01-thumb.webp.anifin-stat").write_text("not-json", encoding="utf-8")
        (w / "Season 01" / "作品 - S01E01.sources.json").write_text("[]", encoding="utf-8")
        (w / "Season 01" / "作品 - S01E01.danmaku.json").write_text("{}", encoding="utf-8")
        (root / "meta" / "2024" / "catalog.json.gz").write_bytes(gzip.compress(
            json.dumps({"count": 1, "works": [{"id": "w1", "year": 2024}]}).encode()))
        (root / "meta" / "common" / "cast" / "a.webp.anifin-stat").write_text("{}", encoding="utf-8")
        return root

    def test_splits_by_year_and_type_and_ignores_stat_content(self):
        mod = load_tool()
        root = self.make_tree()
        out = root / "build_meta"
        counts = mod.build_layers(root, out)
        self.assertEqual(counts["sources"], 1)
        self.assertEqual(counts["danmaku"], 1)
        rel = Path("动漫") / "2024年-夏季番" / "作品 (2024)"
        self.assertTrue((out / "2024" / "static" / rel / "poster.webp.anifin-stat").is_file())
        self.assertTrue((out / "2024" / "static" / rel / "Season 01" / "S01E01-thumb.webp.anifin-stat").is_file())
        self.assertTrue((out / "2024" / "sources" / rel / "Season 01" / "作品 - S01E01.sources.json").is_file())
        self.assertTrue((out / "2024" / "danmaku" / rel / "Season 01" / "作品 - S01E01.danmaku.json").is_file())
        self.assertFalse((out / "2024" / "static" / rel / "Season 01" / "作品 - S01E01.sources.json").exists())
        self.assertTrue((out / "base" / "cast" / "a.webp.anifin-stat").is_file())
        cat = json.loads(gzip.decompress((out / "base" / "catalog.json.gz").read_bytes()))
        self.assertEqual(cat["count"], 1)
        self.assertEqual(cat["works"][0]["id"], "w1")

    def test_dotfiles_are_excluded_from_all_layers(self):
        mod = load_tool()
        root = self.make_tree()
        common = root / "meta" / "common"
        year = root / "meta" / "2024"
        for name in (".git", ".gitignore", ".gitmodules", ".DS_Store"):
            (common / name).write_text("ignored", encoding="utf-8")
            (year / name).write_text("ignored", encoding="utf-8")
        (common / "cast" / ".DS_Store").write_text("ignored", encoding="utf-8")
        (common / "cast" / ".hidden-info").write_text("ignored", encoding="utf-8")
        (year / "动漫" / "2024年-夏季番" / "作品 (2024)" / ".DS_Store").write_text("ignored", encoding="utf-8")
        (root / "LICENSES").mkdir()
        (root / "LICENSES" / ".hidden").write_text("ignored", encoding="utf-8")
        out = root / "build_meta"
        mod.build_layers(root, out)
        for name in (".git", ".gitignore", ".gitmodules", ".DS_Store"):
            self.assertFalse((out / "base" / name).exists(), name)
            self.assertFalse((out / "2024" / "static" / name).exists(), name)
        self.assertFalse((out / "base" / "cast" / ".DS_Store").exists())
        self.assertFalse((out / "base" / "cast" / ".hidden-info").exists())
        self.assertFalse((out / "2024" / "static" / "动漫" / "2024年-夏季番" / "作品 (2024)" / ".DS_Store").exists())
        self.assertFalse((out / "base" / "LICENSES" / ".hidden").exists())
        self.assertTrue((out / "base" / "cast" / "a.webp.anifin-stat").is_file())

    def test_rebuild_removes_stale(self):
        mod = load_tool()
        root = self.make_tree()
        out = root / "build_meta"
        mod.build_layers(root, out)
        stale = out / "2024" / "static" / "stale.x"
        stale.write_text("x")
        mod.build_layers(root, out)
        self.assertFalse(stale.exists())


if __name__ == "__main__":
    unittest.main()
