#!/usr/bin/env python3
"""Drain pending metadata translations locally with the agy cheap model.

Run this from a clean checkout of anifin-meta (with year submodules) on a
schedule when GitHub Actions cannot translate: either ``AI_API_KEY`` is not
configured or the upstream endpoint is rate limited (HTTP 429).  Pending
``untranslated`` markers stay in the annual catalogs, so this script is
idempotent and safe to run repeatedly.  Commits are published through the same
``sync-outbox`` path as the Actions workflows.
"""
from __future__ import annotations

import argparse
import fcntl
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT,
                        help="clean anifin-meta root checkout (with submodules)")
    parser.add_argument("--limit-works", type=int,
                        default=int(os.environ.get("ANIFIN_LOCAL_TRANSLATION_LIMIT", "2")),
                        help="maximum pending works to translate in this run")
    parser.add_argument("--model",
                        default=os.environ.get("AGY_TRANSLATION_MODEL")
                        or os.environ.get("AGY_MODEL") or "gemini-4-carbon-low",
                        help="local agy model")
    parser.add_argument("--timeout", type=int, default=180,
                        help="seconds allowed for one local agy call")
    parser.add_argument("--only-year", action="append", default=[],
                        help="restrict the batch to a year; may be repeated")
    parser.add_argument("--report", default="",
                        help="optional path for the JSON translation report")
    parser.add_argument("--apply", action="store_true",
                        help="write translations and publish them via sync-outbox")
    args = parser.parse_args(argv)

    lock_path = Path(os.environ.get("ANIFIN_LOCAL_TRANSLATION_LOCK",
                                    "/tmp/anifin-local-translation.lock"))
    with open(lock_path, "w", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("another local translation run is already active", file=sys.stderr)
            return 0
        command = [
            sys.executable, str(Path(__file__).resolve().parent / "run_source_backfill.py"),
            "--root", str(args.root.resolve()), "--skip-sources",
            "--image-limit", "0",
            "--translation-limit", str(max(0, args.limit_works)),
            "--translation-backend", "agy",
            "--agy-model", args.model,
            "--agy-timeout", str(max(1, args.timeout)),
        ]
        if args.report:
            command += ["--translation-artifact-report", args.report]
        for year in args.only_year:
            command += ["--only-year", str(year)]
        if args.apply:
            command.append("--apply")
        return subprocess.call(command)


if __name__ == "__main__":
    raise SystemExit(main())
