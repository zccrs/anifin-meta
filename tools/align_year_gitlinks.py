#!/usr/bin/env python3
"""Advance root metadata gitlinks to every annual repository's remote main tip.

Runs from the root ``Align metadata gitlinks`` workflow with the root
repository's GITHUB_TOKEN.  Annual repositories are public, so their main tips
are read with ``git ls-remote`` without any personal token.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

MAX_ATTEMPTS = 5


def run(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout


def git(repo: Path, *args: str, check: bool = True) -> str:
    return run(["git", "-C", str(repo), *args], check=check)


def annual_keys(root: Path) -> list[str]:
    keys = []
    meta = root / "meta"
    if not meta.is_dir():
        return keys
    for entry in meta.iterdir():
        if not entry.is_dir() or not (entry / ".git").exists():
            continue
        if entry.name == "common" or (entry.name.isdigit() and len(entry.name) == 4):
            keys.append(entry.name)
    return sorted(keys, key=lambda k: (0, int(k)) if k.isdigit() else (1, k))


def remote_main(repo: Path) -> str | None:
    out = git(repo, "ls-remote", "origin", "refs/heads/main", check=False).strip()
    if not out:
        return None
    return out.split()[0]


def align_once(root: Path) -> dict[str, str]:
    updated = {}
    for key in annual_keys(root):
        annual = root / "meta" / key
        sha = remote_main(annual)
        if not sha:
            print(f"::warning::cannot read remote main for meta/{key}; skipping")
            continue
        rel = f"meta/{key}"
        current = git(root, "ls-tree", "HEAD", rel).split()
        if len(current) >= 3 and current[2] == sha:
            continue
        git(root, "update-index", "--cacheinfo", f"160000,{sha},{rel}")
        updated[key] = sha
    return updated


def align(root: Path, attempts: int = MAX_ATTEMPTS) -> dict[str, str]:
    status = git(root, "status", "--porcelain", "--untracked-files=no")
    if status.strip():
        raise RuntimeError("refusing to align gitlinks in a dirty worktree: "
                           + status.strip().splitlines()[0])
    last: dict[str, str] = {}
    for attempt in range(1, attempts + 1):
        git(root, "fetch", "--no-tags", "origin", "master")
        git(root, "reset", "--hard", "origin/master")
        last = align_once(root)
        if not last:
            print("all metadata gitlinks already match remote main")
            return {}
        git(root, "-c", "user.name=anifin-sync", "-c",
            "user.email=anifin-sync@users.noreply.github.com", "commit",
            "-q", "-m", "chore: advance metadata gitlinks")
        pushed = subprocess.run(["git", "-C", str(root), "push", "origin",
                                 "HEAD:refs/heads/master"], text=True,
                                capture_output=True)
        if pushed.returncode != 0:
            print(f"root push attempt {attempt}/{attempts} failed: {pushed.stderr.strip()}",
                  file=sys.stderr)
            continue
        # Verify the pushed tip still matches the annual tips.
        git(root, "fetch", "--no-tags", "origin", "master")
        mismatched = {}
        for key in annual_keys(root):
            annual = root / "meta" / key
            sha = remote_main(annual)
            if not sha:
                continue
            tree = git(root, "ls-tree", "origin/master", f"meta/{key}").split()
            if len(tree) < 3 or tree[2] != sha:
                mismatched[key] = sha
        if not mismatched:
            return last
        print(f"annual main advanced during root push: {sorted(mismatched)}; retrying",
              file=sys.stderr)
        last = mismatched
    raise RuntimeError(f"could not align metadata gitlinks after {attempts} attempts: "
                       + ", ".join(sorted(last)))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    ap.add_argument("--attempts", type=int, default=MAX_ATTEMPTS)
    args = ap.parse_args(argv)
    try:
        updated = align(args.root.resolve(), args.attempts)
    except (RuntimeError, subprocess.CalledProcessError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    if updated:
        print("updated gitlinks: " + ", ".join(f"meta/{k}={v[:8]}" for k, v in sorted(updated.items())))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
