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
import re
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


def _fetch_outbox_branch(root: Path):
    fetched = subprocess.run(
        ["git", "-C", str(root), "fetch", "-q", "--no-tags", "origin",
         f"refs/heads/{OUTBOX_BRANCH}"],
        text=True, capture_output=True)
    if fetched.returncode != 0:
        return None
    return git(root, "rev-parse", "FETCH_HEAD").strip()


def _outbox_files(root: Path, commit: str):
    if not commit:
        return []
    try:
        raw = git(root, "ls-tree", "-r", "--name-only", commit)
    except Exception:                                      # noqa: BLE001
        return []
    return [line for line in raw.splitlines() if line.startswith("outbox/")]


def pending_meta_years(root: Path):
    """Return years whose ``anifin-meta-YYYY.bundle`` is still on sync-outbox."""
    commit = _fetch_outbox_branch(root)
    years = set()
    for path in _outbox_files(root, commit):
        name = Path(path).name
        m = re.fullmatch(r"anifin-meta-(\d{4})\.bundle", name)
        if m:
            years.add(m.group(1))
    return years


def publish_outbox_merged(root: Path, outbox_dir: Path,
                          message: str = "chore: publish sync outbox",
                          protect_existing: bool = True,
                          attempts: int = 3) -> dict:
    """Publish bundles without discarding other workflows' pending bundles.

    Existing bundles on ``sync-outbox`` are preserved.  When
    ``protect_existing`` is true, a new bundle whose target repository already
    has a pending bundle is skipped and reported in ``skipped_conflicts`` so
    the caller can keep those works unfinished (never mark them ok).
    Returns ``{"published": bool, "published_repos": [...],
    "skipped_conflicts": [...]}``.
    """
    new_bundles = sorted(p for p in outbox_dir.glob("*.bundle") if p.is_file()) \
        if outbox_dir.is_dir() else []
    result = {"published": False, "published_repos": [], "skipped_conflicts": []}
    if not new_bundles:
        return result
    for _attempt in range(max(1, int(attempts))):
        remote = _fetch_outbox_branch(root)
        existing = {Path(p).name for p in _outbox_files(root, remote)}
        to_publish = []
        skipped = []
        for bundle in new_bundles:
            if protect_existing and remote and bundle.name in existing:
                skipped.append(bundle.name[:-len(".bundle")])
            else:
                to_publish.append(bundle)
        result["skipped_conflicts"] = sorted(set(skipped))
        if not to_publish:
            return result
        tmp = Path(tempfile.mkdtemp(prefix="anifin-outbox-"))
        worktree = tmp / "worktree"
        try:
            base = remote if remote else "HEAD"
            git(root, "worktree", "add", "--detach", str(worktree), base)
            target = worktree / "outbox"
            target.mkdir(parents=True, exist_ok=True)
            for bundle in to_publish:
                shutil.copy2(bundle, target / bundle.name)
            git(worktree, "add", "-f", "outbox")
            tree = git(worktree, "write-tree").strip()
            args = [root, "-c", "user.name=anifin-sync", "-c",
                    "user.email=anifin-sync@users.noreply.github.com",
                    "commit-tree", tree]
            if remote:
                args += ["-p", remote]
            args += ["-m", message]
            commit = git(*args).strip()
            push = subprocess.run(
                ["git", "-C", str(worktree), "push", "origin",
                 f"{commit}:refs/heads/{OUTBOX_BRANCH}"],
                text=True, capture_output=True)
            if push.returncode != 0:
                if not remote:
                    # Branch appeared concurrently: retry with the new parent.
                    continue
                continue
            result["published"] = True
            result["published_repos"] = sorted(
                b.name[:-len(".bundle")] for b in to_publish)
            return result
        finally:
            git(root, "worktree", "remove", "--force", str(worktree), check=False)
            shutil.rmtree(tmp, ignore_errors=True)
    return result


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
    publish.add_argument("--merge", action="store_true",
                         help="preserve other workflows' pending bundles")

    args = ap.parse_args(argv)
    if args.command == "stage":
        path = create_bundle(args.dir, args.base, args.outbox / f"{args.repo}.bundle")
        print(f"staged {path}")
        return 0
    if args.command == "publish":
        if args.merge:
            res = publish_outbox_merged(args.root, args.outbox, args.message)
            print("outbox merged: published=%s repos=%s conflicts=%s" % (
                res["published"], ",".join(res["published_repos"]) or "-",
                ",".join(res["skipped_conflicts"]) or "-"))
            return 0
        published = publish_outbox(args.root, args.outbox, args.message)
        print("outbox published" if published else "no outbox bundles to publish")
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
