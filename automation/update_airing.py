# SPDX-FileCopyrightText: 2026 zccrs
# SPDX-License-Identifier: CC-BY-NC-SA-4.0
#!/usr/bin/env python3
"""维护 airing.json：记录仍在更新/未完结的番剧，完结后自动移除标记。"""
import argparse
import datetime as dt
import json
from pathlib import Path

import meta_core as MC

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "airing.json"
WINDOW_DAYS = 45


def collect(catalog, today):
    cutoff = (today - dt.timedelta(days=WINDOW_DAYS)).isoformat()
    out = []
    for work in catalog.get("works") or []:
        dates = set()
        seasons = set()
        future = False
        for season in work.get("seasons") or []:
            for ep in season.get("episodes") or []:
                a = str(ep.get("aired") or "")[:10]
                if not a:
                    continue
                dates.add(a)
                seasons.add(str(season.get("season") or 1))
                if a > today.isoformat():
                    future = True
        if not dates:
            continue
        latest = max(dates)
        if future or latest >= cutoff:
            out.append({"id": str(work.get("id")), "title": str(work.get("title") or ""),
                        "path": str(work.get("path") or ""), "year": str(work.get("year") or ""),
                        "seasons": sorted(seasons, key=lambda x: int(x) if x.isdigit() else 99),
                        "latest_aired": latest})
    out.sort(key=lambda x: (x["year"], x["latest_aired"], x["title"]), reverse=True)
    return {"schema": 1, "updated": today.isoformat(), "window_days": WINDOW_DAYS,
            "source": "catalog.json.gz",
            "license": "CC-BY-NC-SA-4.0 AND LicenseRef-ThirdParty-Content-AllRightsReserved",
            "works": out}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--airing-file", type=Path)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--today")
    args = ap.parse_args()
    today = dt.date.fromisoformat(args.today) if args.today else dt.date.today()
    catalog = MC.load_catalog(args.root)
    out = args.airing_file or (args.root / MC.AIRING)
    data = collect(catalog, today)
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    if args.apply:
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(out)
    print(f"airing works: {len(data['works'])} (window {WINDOW_DAYS}d, today {today})")


if __name__ == "__main__":
    main()
