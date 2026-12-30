#!/usr/bin/env python3
"""Advance one root metadata gitlink to the current annual main, retrying races."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path


MAX_ATTEMPTS = 5


def run(root: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(root), *args],
        check=check,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )


def output(root: Path, *args: str) -> str:
    return run(root, *args).stdout.strip()


def advance(root: Path, year: str, attempts: int = MAX_ATTEMPTS) -> str:
    if not (year.isdigit() and len(year) == 4):
        raise ValueError(f"invalid year: {year!r}")

    relative = f"meta/{year}"
    annual = root / relative
    if not (annual / ".git").exists():
        raise RuntimeError(f"missing initialized annual submodule: {relative}")

    status = output(root, "status", "--porcelain", "--untracked-files=no")
    unrelated = [
        line for line in status.splitlines()
        if line[3:] != relative
    ]
    if unrelated:
        raise RuntimeError("refusing to update root gitlink with unrelated changes: "
                           + "; ".join(unrelated))

    for attempt in range(1, attempts + 1):
        run(root, "fetch", "--no-tags", "origin", "master")
        run(annual, "fetch", "--no-tags", "origin", "main")
        annual_sha = output(annual, "rev-parse", "FETCH_HEAD")

        # Start each attempt from the newest root master so concurrent sync pushes
        # are preserved. The checkout job has no root edits at this point.
        run(root, "reset", "--hard", "origin/master")
        run(root, "update-index", "--cacheinfo", f"160000,{annual_sha},{relative}")
        if run(root, "diff", "--cached", "--quiet", "--", relative, check=False).returncode == 0:
            print(f"{relative} already matches annual main at {annual_sha}")
        else:
            run(root, "-c", "user.name=anifin-sync", "-c",
                "user.email=anifin-sync@users.noreply.github.com", "commit", "-m",
                f"chore: advance meta/{year} gitlink")

        pushed = run(root, "push", "origin", "HEAD:refs/heads/master", check=False)
        if pushed.returncode != 0:
            print(f"root push attempt {attempt}/{attempts} failed: {pushed.stdout.strip()}",
                  file=sys.stderr)
            continue

        run(root, "fetch", "--no-tags", "origin", "master")
        run(annual, "fetch", "--no-tags", "origin", "main")
        root_sha = output(root, "ls-tree", "origin/master", relative).split()[2]
        annual_sha = output(annual, "rev-parse", "FETCH_HEAD")
        if root_sha == annual_sha:
            return root_sha
        print(f"annual main advanced during root push ({root_sha} != {annual_sha}); retrying",
              file=sys.stderr)

    raise RuntimeError(
        f"could not make {relative} match annual origin/main after {attempts} attempts; "
        "check concurrent pushes and rerun the workflow"
    )


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(f"usage: {Path(argv[0]).name} YEAR", file=sys.stderr)
        return 2
    root = Path(__file__).resolve().parents[1]
    try:
        sha = advance(root, argv[1])
    except (RuntimeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"root meta/{argv[1]} now matches annual main at {sha}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
