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

    def test_update_meta_repo_checks_out_fetched_branch_without_origin_ref(self):
        """Shallow action checkouts only map master; main arrives as FETCH_HEAD."""
        mod = load_tool()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        upstream = base / "upstream"
        upstream.mkdir()
        git = lambda d, *a: subprocess.run(
            ["git", "-C", str(d), *a], check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
        git(upstream, "init", "-q", "-b", "main")
        git(upstream, "config", "user.email", "t@example.com")
        git(upstream, "config", "user.name", "t")
        (upstream / "keep.txt").write_text("old")
        git(upstream, "add", "-A")
        git(upstream, "commit", "-q", "-m", "initial")
        git(upstream, "branch", "master")

        root = base / "root"
        sub = root / "meta" / "2023"
        sub.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", str(upstream), str(sub)], check=True)
        # Restrict the fetch refspec to master, as actions/checkout does, then
        # detach the way submodule update leaves the checkout.
        git(sub, "remote", "set-branches", "origin", "master")
        git(sub, "config", "user.email", "t@example.com")
        git(sub, "config", "user.name", "t")
        git(sub, "checkout", "-q", "--detach", "HEAD")
        git(sub, "branch", "-D", "main")
        # A second commit on main must be reachable only through the fetch.
        other = base / "other"
        git(upstream, "checkout", "-q", "main")
        (upstream / "keep.txt").write_text("new")
        git(upstream, "commit", "-q", "-am", "update")
        expected = git(upstream, "rev-parse", "HEAD").strip()

        calls = []
        orig_run = mod.run

        def fake_run(cmd, cwd=None, env=None, check=True):
            if cmd and cmd[0] == "git" and "push" in cmd:
                calls.append(cmd)
                return ""
            return orig_run(cmd, cwd=cwd, env=env, check=check)

        mod.run = fake_run
        try:
            sha = mod.update_meta_repo(
                root, "meta/2023", {"keep.txt": b"changed"}, "tok", "sync")
        finally:
            mod.run = orig_run
        self.assertEqual(sha, git(sub, "rev-parse", "HEAD").strip())
        self.assertEqual(git(sub, "rev-parse", "--abbrev-ref", "HEAD").strip(), "main")
        self.assertEqual((sub / "keep.txt").read_bytes(), b"changed")
        self.assertEqual(git(sub, "rev-parse", "HEAD^").strip(), expected)
        self.assertTrue(calls and calls[0][-1] == "HEAD:main")


if __name__ == "__main__":
    unittest.main()
