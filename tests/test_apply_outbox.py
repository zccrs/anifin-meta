import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import apply_outbox  # noqa: E402


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()


def commit_file(repo: Path, name: str, content: str) -> str:
    (repo / name).write_text(content, encoding="utf-8")
    git(repo, "add", name)
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.com",
        "commit", "-q", "-m", content)
    return git(repo, "rev-parse", "HEAD")


class ApplyOutboxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="apply-outbox-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.remote = self.tmp / "remote.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main",
                        str(self.remote)], check=True)
        self.src = self.tmp / "src"
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.src)],
                       check=True)
        git(self.src, "remote", "add", "origin", str(self.remote))

    def make_history(self, *contents: str) -> list[str]:
        shas = [commit_file(self.src, "file.txt", content) for content in contents]
        git(self.src, "push", "-q", "origin", "main")
        return shas

    def clone(self, depth: int | None = None) -> Path:
        dest = self.tmp / f"work-{depth if depth is not None else 'full'}"
        args = ["git", "clone", "-q", "--branch", "main"]
        if depth is not None:
            args += ["--depth", str(depth)]
        args += [f"file://{self.remote}", str(dest)]
        subprocess.run(args, check=True)
        return dest

    def bundle(self, base: str, ref: str, name: str = "outbox.bundle") -> Path:
        path = self.tmp / name
        git(self.src, "bundle", "create", str(path), f"{base}..{ref}")
        return path

    def run_apply(self, work: Path, bundle: Path) -> int:
        old = os.getcwd()
        self.addCleanup(os.chdir, old)
        os.chdir(work)
        return apply_outbox.apply_bundle(bundle)

    def test_shallow_checkout_is_unshallowed_for_incremental_bundle(self):
        c1, c2, c3 = self.make_history("one", "two", "three")
        c4 = commit_file(self.src, "file.txt", "four")
        bundle = self.bundle(c1, "main")
        work = self.clone(depth=1)
        self.assertEqual(git(work, "rev-parse", "--is-shallow-repository"), "true")
        self.assertNotEqual(subprocess.run(
            ["git", "-C", str(work), "cat-file", "-e", c1],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode, 0)
        self.assertEqual(self.run_apply(work, bundle), 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/main"), c4)
        self.assertEqual(git(work, "rev-parse", "--is-shallow-repository"), "false")

    def test_bundle_already_contained_is_a_noop(self):
        c1, c2, c3 = self.make_history("one", "two", "three")
        bundle = self.bundle(c1, "main")
        c4 = commit_file(self.src, "file.txt", "four")
        git(self.src, "push", "-q", "origin", "main")
        work = self.clone(depth=1)
        self.assertEqual(self.run_apply(work, bundle), 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/main"), c4)

    def test_contained_bundle_uses_remote_tip_when_checkout_is_stale(self):
        c1 = commit_file(self.src, "file.txt", "one")
        commit_file(self.src, "file.txt", "two")
        c3 = commit_file(self.src, "file.txt", "three")
        commit_file(self.src, "file.txt", "four")
        bundle = self.bundle(c1, "main")
        c5 = commit_file(self.src, "file.txt", "five")
        git(self.src, "push", "-q", "origin", "main")
        work = self.clone()
        git(work, "checkout", "-q", "--detach", c3)
        self.assertEqual(git(work, "rev-parse", "HEAD"), c3)
        self.assertEqual(git(work, "rev-parse", "refs/remotes/origin/main"), c5)
        self.assertEqual(self.run_apply(work, bundle), 0)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/main"), c5)

    def test_diverged_bundle_fails_without_pushing(self):
        c1, c2, c3 = self.make_history("one", "two", "three")
        git(self.src, "checkout", "-q", "-B", "main", c1)
        commit_file(self.src, "file.txt", "side")
        bundle = self.bundle(c1, "main")
        git(self.src, "checkout", "-q", "-B", "main", c3)
        work = self.clone(depth=1)
        self.assertEqual(self.run_apply(work, bundle), 1)
        self.assertEqual(git(self.remote, "rev-parse", "refs/heads/main"), c3)


if __name__ == "__main__":
    unittest.main()
