from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from tools.advance_year_gitlink import advance


def git(path: Path, *args: str, env=None) -> str:
    result = subprocess.run(
        ["git", "-C", str(path), *args], check=True, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
    )
    return result.stdout.strip()


class AdvanceYearGitlinkTests(unittest.TestCase):
    def test_advances_and_pushes_gitlink_to_annual_main(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            annual_bare = base / "annual.git"
            annual_seed = base / "annual-seed"
            root_bare = base / "root.git"
            root = base / "root"

            git(base, "init", "--bare", str(annual_bare))
            git(base, "init", "-b", "main", str(annual_seed))
            git(annual_seed, "config", "user.name", "test")
            git(annual_seed, "config", "user.email", "test@example.invalid")
            (annual_seed / "catalog.json.gz").write_bytes(b"initial")
            git(annual_seed, "add", "catalog.json.gz")
            git(annual_seed, "commit", "-m", "initial annual data")
            git(annual_seed, "remote", "add", "origin", str(annual_bare))
            git(annual_seed, "push", "-u", "origin", "main")
            git(annual_bare, "symbolic-ref", "HEAD", "refs/heads/main")

            git(base, "init", "--bare", str(root_bare))
            git(base, "init", "-b", "master", str(root))
            git(root, "config", "user.name", "test")
            git(root, "config", "user.email", "test@example.invalid")
            git(root, "-c", "protocol.file.allow=always", "submodule", "add",
                str(annual_bare), "meta/2024")
            git(root, "commit", "-m", "add annual repo")
            git(root, "remote", "add", "origin", str(root_bare))
            git(root, "push", "-u", "origin", "master")

            (annual_seed / "catalog.json.gz").write_bytes(b"updated")
            git(annual_seed, "add", "catalog.json.gz")
            git(annual_seed, "commit", "-m", "annual data update")
            git(annual_seed, "push", "origin", "main")

            result = advance(root, "2024")
            expected = git(annual_seed, "rev-parse", "HEAD")
            self.assertEqual(result, expected)
            self.assertEqual(git(root, "ls-tree", "origin/master", "meta/2024").split()[2],
                             expected)

    def test_rejects_non_year_argument(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                advance(Path(tmp), "latest")


if __name__ == "__main__":
    unittest.main()
