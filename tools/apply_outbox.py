#!/usr/bin/env python3
"""Apply the pending outbox bundle for this repository (fast-forward only).

Runs inside an annual metadata or media repository workflow with that
repository's own GITHUB_TOKEN.  The root repository publishes fast-forward
bundles on its ``sync-outbox`` branch; nothing here requires a personal token.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


def run(cmd, cwd=None, check=True):
    return subprocess.run(cmd, cwd=cwd, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout


def git(*args: str, check: bool = True) -> str:
    return run(["git", *args], check=check)


def ensure_full_history(branch: str) -> None:
    """Deepen a shallow Actions checkout so bundle prerequisites exist."""
    if git("rev-parse", "--is-shallow-repository").strip() != "true":
        return
    print("shallow repository detected; fetching full history", flush=True)
    run(["git", "fetch", "--unshallow", "--no-tags", "origin",
         f"refs/heads/{branch}:refs/remotes/origin/{branch}"])


def download_bundle(owner: str, repo: str, branch: str) -> Path | None:
    url = (f"https://raw.githubusercontent.com/{owner}/anifin-meta/{branch}"
           f"/outbox/{repo}.bundle")
    try:
        with urllib.request.urlopen(url, timeout=60) as response:
            data = response.read()
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    fd, name = tempfile.mkstemp(prefix="anifin-outbox-", suffix=".bundle")
    with os.fdopen(fd, "wb") as handle:
        handle.write(data)
    return Path(name)


def apply_bundle(bundle: Path, branch: str = "main") -> int:
    heads = git("bundle", "list-heads", str(bundle))
    target = None
    for line in heads.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1] == f"refs/heads/{branch}":
            target = parts[0]
            break
    if target is None:
        print(f"::error::bundle has no refs/heads/{branch}", file=sys.stderr)
        return 1
    remote = git("ls-remote", "origin", f"refs/heads/{branch}").strip()
    remote_sha = remote.split()[0] if remote else ""
    if remote_sha == target:
        print(f"{branch} already at {target}; nothing to apply")
        return 0
    if remote_sha:
        ensure_full_history(branch)
        remote_ref = f"refs/remotes/origin/{branch}"
        run(["git", "fetch", "--no-tags", "origin",
             f"refs/heads/{branch}:{remote_ref}"])
        current = git("rev-parse", remote_ref).strip()
    else:
        current = git("rev-parse", "HEAD").strip()
    run(["git", "fetch", "--no-tags", str(bundle), f"refs/heads/{branch}"])
    target = git("rev-parse", "FETCH_HEAD").strip()
    if target == current:
        print(f"{branch} already at {target}; nothing to apply")
        return 0
    contained = subprocess.run(
        ["git", "merge-base", "--is-ancestor", target, current],
        text=True, capture_output=True)
    if contained.returncode == 0:
        print(f"{branch} already contains {target}; nothing to apply")
        return 0
    ancestor = subprocess.run(["git", "merge-base", "--is-ancestor", current, target],
                              text=True, capture_output=True)
    if ancestor.returncode != 0:
        print(f"::error::outbox bundle {target} is not a fast-forward of {branch} {current}",
              file=sys.stderr)
        return 1
    run(["git", "push", "origin", f"{target}:refs/heads/{branch}"])
    print(f"applied outbox bundle: {branch} {current} -> {target}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default="")
    ap.add_argument("--owner", default="")
    ap.add_argument("--branch", default="sync-outbox")
    ap.add_argument("--bundle", type=Path, default=None,
                    help="pre-downloaded bundle path")
    ap.add_argument("--target-branch", default="main")
    args = ap.parse_args(argv)
    repo = args.repo or os.environ.get("GITHUB_REPOSITORY", "").split("/")[-1]
    owner = args.owner or os.environ.get("GITHUB_REPOSITORY_OWNER", "zccrs")
    bundle = args.bundle
    temp_bundle = False
    if bundle is None:
        if not repo:
            raise SystemExit("--repo or GITHUB_REPOSITORY is required")
        bundle = download_bundle(owner, repo, args.branch)
        temp_bundle = bundle is not None
    try:
        if bundle is None or not bundle.is_file():
            print(f"no pending outbox bundle for {repo}")
            return 0
        try:
            return apply_bundle(bundle, args.target_branch)
        except subprocess.CalledProcessError as exc:
            detail = str(exc.output or "").strip()
            command = " ".join(str(part) for part in exc.cmd)
            print(f"::error::git {command} failed: {detail}", file=sys.stderr)
            return 1
    finally:
        if temp_bundle and bundle is not None:
            bundle.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
