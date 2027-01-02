import gzip
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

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
        (root / "meta" / "2024" / "catalog.json.gz").write_bytes(gzip.compress(json.dumps(
            {"count": 1, "works": [{"id": "w1", "year": 2024,
                                    "path": "动漫/2024年-夏季番/作品 (2024)"}]}).encode()))
        (root / "meta" / "2024" / "动漫" / "2024年-夏季番" / "作品 (2024)" / "tvshow.nfo").write_text("<tvshow/>")
        (root / "automation").mkdir()
        (root / "automation" / "bangumi-state.json").write_text("{}")
        subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "master"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
        subprocess.run(["git", "-C", str(root), "update-index", "--add", "--cacheinfo",
                        "160000," + "a" * 40 + ",meta/2024"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "gitlinks"], check=True)
        return root

    def test_assemble_work_refreshes_annual_main_before_merging_catalogs(self):
        mod = load_tool()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = Path(tmp.name)
        remote = base / "annual.git"
        subprocess.run(["git", "init", "--bare", "-q", "-b", "main", str(remote)], check=True)
        seed = base / "seed"
        subprocess.run(["git", "init", "-q", "-b", "main", str(seed)], check=True)
        git_seed = lambda *args: subprocess.run(
            ["git", "-C", str(seed), *args], check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
        git_seed("config", "user.email", "t@example.com")
        git_seed("config", "user.name", "t")
        old_path = "动漫/2026年-冬季番/猫猫的呢喃 (2026)"
        (seed / old_path).mkdir(parents=True)
        (seed / old_path / "tvshow.nfo").write_text("<tv/>")
        (seed / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({
            "count": 2,
            "works": [
                {"id": "deleted-placeholder", "year": 2026, "path": old_path},
                {"id": "kept-work", "year": 2026, "path": "动漫/2026年-秋季番/保留作品 (2026)"},
            ],
        }, ensure_ascii=False).encode()))
        git_seed("add", "-A")
        git_seed("commit", "-qm", "catalog with placeholder")
        git_seed("remote", "add", "origin", str(remote))
        git_seed("push", "-q", "-u", "origin", "main")

        root = base / "root"
        annual = root / "meta" / "2026"
        annual.parent.mkdir(parents=True)
        subprocess.run(["git", "clone", "-q", str(remote), str(annual)], check=True)

        # The latest annual main removes the placeholder work and its directory.
        git_seed("rm", "-qr", old_path)
        (seed / "catalog.json.gz").write_bytes(gzip.compress(json.dumps({
            "count": 1,
            "works": [{"id": "kept-work", "year": 2026,
                       "path": "动漫/2026年-秋季番/保留作品 (2026)"}],
        }, ensure_ascii=False).encode()))
        git_seed("add", "catalog.json.gz")
        git_seed("commit", "-qm", "remove placeholder from catalog")
        git_seed("push", "-q", "origin", "main")

        work = base / "work"
        with patch.object(mod, "root_submodule_years", return_value=["2026"]):
            mod.assemble_work(root, work)
        merged = json.loads(gzip.decompress((work / "catalog.json.gz").read_bytes()))
        self.assertEqual(merged["count"], 1)
        self.assertEqual([item["id"] for item in merged["works"]], ["kept-work"])
        self.assertFalse((work / old_path).exists())
        self.assertEqual(git_seed("rev-parse", "HEAD").strip(),
                         subprocess.run(["git", "-C", str(annual), "rev-parse", "HEAD"],
                                        check=True, text=True, stdout=subprocess.PIPE).stdout.strip())

    def test_classify_routes_image_to_media_and_stat_to_meta(self):
        mod = load_tool()
        root = self.make_root()
        work = root / "work"
        years = mod.assemble_work(root, work)
        wdir = work / "动漫" / "2024年-夏季番" / "作品 (2024)"
        (wdir / "poster.webp").write_bytes(b"RIFFxxxxWEBP")
        (wdir / "Season 01").mkdir()
        (wdir / "Season 01" / "作品 - S01E01.sources.json").write_text("[]")
        (work / "automation" / "bangumi-state.json").write_text('{"x": 1}')
        mod.git(work, "add", "-A")
        meta, media, root_changes, _ = mod.classify_changes(root, work)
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
        mod.assemble_work(root, work)
        avatar = work / "cast" / "voice.webp"
        avatar.parent.mkdir(parents=True)
        avatar.write_bytes(b"RIFFxxxxWEBP")
        mod.git(work, "add", "-A")
        meta, media, _, _ = mod.classify_changes(root, work)
        self.assertIn("cast/voice.webp", media["common"])
        stat = json.loads(meta["common"]["cast/voice.webp.anifin-stat"])
        self.assertEqual(stat["path"], "anifin-media-common/cast/voice.webp")

    def test_bangumi_only_passes_region_filters(self):
        mod = load_tool()
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            calls = []
            orig = mod.subprocess.run

            def fake_run(cmd, cwd=None, env=None, check=True, text=True, stdout=None, stderr=None):
                calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "", "")

            mod.subprocess.run = fake_run
            try:
                mod.run_sync(work, "collaboration", False, ["2025:1"], ["欧美"], ["TV"], True)
            finally:
                mod.subprocess.run = orig
        self.assertEqual(len(calls), 1)
        cmd = calls[0]
        self.assertEqual(cmd[1], str(ROOT / "automation" / "sync_bangumi.py"))
        self.assertIn("--period", cmd)
        self.assertIn("2025:1", cmd)
        self.assertIn("--require-tag", cmd)
        self.assertIn("欧美", cmd)
        self.assertIn("--platform", cmd)
        self.assertIn("TV", cmd)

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

        outbox_dir = base / "outbox"
        mod.run = fake_run
        media_sha = "b" * 40
        try:
            base_sha, sha = mod.update_meta_repo(
                root, "meta/2023", {"keep.txt": b"changed"}, "sync",
                outbox_dir, media_commit=media_sha)
        finally:
            mod.run = orig_run
        self.assertEqual(sha, git(sub, "rev-parse", "HEAD").strip())
        self.assertEqual(base_sha, expected)
        self.assertEqual(git(sub, "rev-parse", "--abbrev-ref", "HEAD").strip(), "main")
        self.assertEqual((sub / "keep.txt").read_bytes(), b"changed")
        self.assertEqual(git(sub, "rev-parse", "HEAD^").strip(), expected)
        self.assertFalse(calls)
        bundle = outbox_dir / "anifin-meta-2023.bundle"
        self.assertTrue(bundle.is_file())
        heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)],
                               check=True, text=True, stdout=subprocess.PIPE).stdout
        self.assertIn(sha, heads)
        self.assertEqual((sub / ".gitmodules").read_text(), (
            '[submodule "media"]\n\tpath = media\n\turl = ../anifin-media-2023.git\n'
            '\tupdate = none\n'))
        self.assertIn(f"160000 commit {media_sha}\tmedia", git(sub, "ls-tree", "HEAD"))
        self.assertEqual(git(sub, "status", "--porcelain").strip(), "")

    def test_root_submodule_years_prefers_gitlinks_without_manifest(self):
        mod = load_tool()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "root"
        root.mkdir()
        git = lambda d, *a: subprocess.run(
            ["git", "-C", str(d), *a], check=True, text=True,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout
        git(root, "init", "-q", "-b", "master")
        git(root, "config", "user.email", "t@example.com")
        git(root, "config", "user.name", "t")
        (root / "meta" / "2024").mkdir(parents=True)
        (root / "meta" / "common").mkdir(parents=True)
        git(root, "update-index", "--add", "--cacheinfo",
            "160000," + "a" * 40 + ",meta/2024")
        git(root, "update-index", "--add", "--cacheinfo",
            "160000," + "b" * 40 + ",meta/common")
        git(root, "config", "user.email", "t@example.com")
        git(root, "commit", "-qm", "gitlinks")
        self.assertEqual(mod.root_submodule_years(root), ["2024"])
        self.assertFalse((root / "manifest.json").exists())

    def test_root_submodule_years_without_gitlinks_is_empty(self):
        mod = load_tool()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        subprocess.run(["git", "-C", str(root), "init", "-q", "-b", "master"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.email", "t@example.com"], check=True)
        subprocess.run(["git", "-C", str(root), "config", "user.name", "t"], check=True)
        (root / "x").write_text("x")
        subprocess.run(["git", "-C", str(root), "add", "x"], check=True)
        subprocess.run(["git", "-C", str(root), "commit", "-qm", "plain"], check=True)
        self.assertEqual(mod.root_submodule_years(root), [])

    def test_apply_stages_media_bundle_before_meta_bundle(self):
        mod = load_tool()
        root = self.make_root()
        events = []

        def fake_media(repo, files, message, outbox_dir):
            events.append(("media", repo))
            return "c" * 40

        def fake_meta(root_, rel, changes, message, outbox_dir, media_commit=None):
            events.append(("meta", rel, media_commit))
            return "b" * 40, "d" * 40

        def fake_classify(root_, work):
            return ({"2024": {"x": b"1"}}, {"2024": {"y": b"2"}}, {}, {})

        def fake_assemble(root_, work):
            return ["2024"]

        with patch.object(sys, "argv",
                          ["run_metadata_sync.py", "--mode", "collaboration",
                           "--apply", "--no-publish-outbox", "--root", str(root)]), \
             patch.object(mod, "assemble_work", side_effect=fake_assemble), \
             patch.object(mod, "run_sync"), \
             patch.object(mod, "classify_changes", side_effect=fake_classify), \
             patch.object(mod, "stage_media_repo", side_effect=fake_media), \
             patch.object(mod, "update_meta_repo", side_effect=fake_meta), \
             patch.object(mod, "git", return_value=""):
            self.assertEqual(mod.main(), 0)
        self.assertEqual(events, [
            ("media", "anifin-media-2024"),
            ("meta", "meta/2024", "c" * 40),
        ])
        self.assertFalse((root / "manifest.json").exists())

    def test_apply_writes_root_changes_and_publishes_outbox(self):
        mod = load_tool()
        root = self.make_root()
        published = []

        def fake_classify(root_, work):
            return (
                {"2024": {"catalog.json.gz": b"gz"}},
                {"2024": {"poster.webp": b"img"}},
                {
                    "airing.json": b'{"ok":true}',
                    "automation/video-source-state.json": b'{"dirty":true}',
                },
                {},
            )

        def fake_assemble(root_, work):
            mod.git(work, "init", "-q", "-b", "main")
            return ["2024"]

        with patch.object(sys, "argv",
                          ["run_metadata_sync.py", "--mode", "airing",
                           "--apply", "--no-push-root", "--root", str(root)]), \
             patch.object(mod, "assemble_work", side_effect=fake_assemble), \
             patch.object(mod, "run_sync"), \
             patch.object(mod, "classify_changes", side_effect=fake_classify), \
             patch.object(mod, "stage_media_repo", return_value="c" * 40), \
             patch.object(mod, "update_meta_repo", return_value=("b" * 40, "d" * 40)), \
             patch.object(mod, "git", return_value=""), \
             patch.object(mod.outbox, "publish_outbox",
                          side_effect=lambda root_, outbox_dir, message: published.append(True)):
            self.assertEqual(mod.main(), 0)
        self.assertEqual((root / "airing.json").read_bytes(), b'{"ok":true}')
        self.assertEqual((root / "automation" / "video-source-state.json").read_bytes(),
                         b'{"dirty":true}')
        self.assertTrue(published)


if __name__ == "__main__":
    unittest.main()
