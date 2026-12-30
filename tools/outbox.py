#!/usr/bin/env python3
"""Publish per-repository git bundles through the root repository outbox branch.

Root workflows can only push to the root repository with GITHUB_TOKEN.  They
stage per-target fast-forward bundles on the root repository's ``sync-outbox``
branch; each annual metadata/media repository has its own workflow that fetches
its bundle and pushes it to its own ``main`` using that repository's
GITHUB_TOKEN.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTBOX_BRANCH = "sync-outbox"


def run(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout


def git(repo: Path, *args: str, check: bool = True) -> str:
    return run(["git", "-C", str(repo), *args], check=check)


def create_bundle(repo_dir: Path, base: str, out_path: Path, ref: str = "main") -> Path:
    """Create a fast-forward bundle ``base..ref`` for ``repo_dir``."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    git(repo_dir, "bundle", "create", str(out_path), f"{base}..{ref}")
    return out_path


def stage_meta_repo(repo_dir: Path, repo_name: str, base: str, outbox_dir: Path) -> Path:
    return create_bundle(repo_dir, base, outbox_dir / f"{repo_name}.bundle", ref="main")


def publish_outbox(root: Path, outbox_dir: Path, message: str = "chore: publish sync outbox") -> bool:
    """Replace the root ``sync-outbox`` branch contents with ``outbox_dir`` bundles.

    The branch is replaced (force-pushed) on every sync so stale bundles never
    outlive the annual main they were computed from.  When no bundles are
    present the branch still receives an empty outbox tree, clearing any
    previously published bundles.
    """
    bundles = sorted(p for p in outbox_dir.glob("*.bundle") if p.is_file()) if outbox_dir.is_dir() else []
    remote_exists = run(
        ["git", "-C", str(root), "ls-remote", "--heads", "origin", f"refs/heads/{OUTBOX_BRANCH}"],
        check=False,
    ).strip()
    if not bundles and not remote_exists:
        return False

    tmp = Path(tempfile.mkdtemp(prefix="anifin-outbox-"))
    worktree = tmp / "worktree"
    try:
        git(root, "worktree", "add", "--detach", str(worktree), "HEAD")
        target = worktree / "outbox"
        if target.exists():
            shutil.rmtree(target)
        target.mkdir(parents=True)
        for bundle in bundles:
            shutil.copy2(bundle, target / bundle.name)
        git(worktree, "add", "-f", "outbox")
        # Use an orphan commit so the outbox branch can be pushed even from a
        # shallow root checkout (Actions default fetch-depth: 1).
        tree = git(worktree, "write-tree").strip()
        commit = git(root, "-c", "user.name=anifin-sync", "-c",
                     "user.email=anifin-sync@users.noreply.github.com",
                     "commit-tree", tree, "-m", message).strip()
        git(worktree, "push", "--force", "origin",
            f"{commit}:refs/heads/{OUTBOX_BRANCH}")
        return True
    finally:
        git(root, "worktree", "remove", "--force", str(worktree), check=False)
        shutil.rmtree(tmp, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)

    stage = sub.add_parser("stage", help="create a bundle for a repository checkout")
    stage.add_argument("--repo", required=True, help="target repository name, e.g. anifin-meta-2026")
    stage.add_argument("--dir", type=Path, required=True, help="checkout containing the new commit")
    stage.add_argument("--base", required=True, help="commit SHA the bundle is based on")
    stage.add_argument("--outbox", type=Path, required=True)

    publish = sub.add_parser("publish", help="publish bundles to the root sync-outbox branch")
    publish.add_argument("--root", type=Path, default=ROOT)
    publish.add_argument("--outbox", type=Path, required=True)
    publish.add_argument("--message", default="chore: publish sync outbox")

    args = ap.parse_args(argv)
    if args.command == "stage":
        path = create_bundle(args.dir, args.base, args.outbox / f"{args.repo}.bundle")
        print(f"staged {path}")
        return 0
    if args.command == "publish":
        published = publish_outbox(args.root, args.outbox, args.message)
        print("outbox published" if published else "no outbox bundles to publish")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
