#!/usr/bin/env python3
"""Translate a bounded annual metadata batch through the local agy CLI."""
from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

import backfill_untranslated as BU

AgyTranslator = BU.AgyTranslator


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--year", required=True)
    parser.add_argument("--root", type=Path, default=BU.ROOT)
    parser.add_argument("--limit-works", type=int, default=5)
    parser.add_argument("--model", default="gemini-4-carbon-low")
    parser.add_argument("--timeout", type=int, default=180)
    parser.add_argument("--no-episodes", action="store_true",
                        help="only backfill work title/plot, skip episode fields")
    parser.add_argument("--apply", action="store_true", help="write translated catalog and NFO files")
    args = parser.parse_args(argv)
    repo = args.root.resolve() / "meta" / args.year
    if not (repo / "catalog.json.gz").is_file():
        raise SystemExit(f"missing annual metadata repository: {repo}")
    if args.apply:
        status = subprocess.run(["git", "-C", str(repo), "status", "--porcelain"],
                                check=True, text=True, stdout=subprocess.PIPE).stdout.strip()
        if status:
            raise SystemExit(f"meta/{args.year} has existing local changes; refusing to mix translations")
    stats = BU.backfill_year(repo, AgyTranslator(args.model, args.timeout),
                             apply=args.apply, include_episodes=not args.no_episodes,
                             limit_works=max(0, args.limit_works))
    print(f"agy model={args.model} year={args.year} apply={args.apply}: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
