#!/usr/bin/env python3
"""Roll out the annual ``apply-outbox`` workflow template to existing repos.

Root Actions tokens cannot write other repositories, so run this locally with
an authenticated ``gh`` CLI (requires ``repo`` and ``workflow`` scopes).  The
script updates ``.github/workflows/apply-outbox.yml`` on each annual metadata
and media repository's default branch and skips repositories whose workflow
already matches ``tools/templates/yearly-apply-outbox.yml``.

Repositories with a bundle still present on the root ``sync-outbox`` branch are
skipped by default: committing the workflow change onto annual ``main`` would
make an unapplied bundle non-fast-forward.  Apply/drain pending bundles first,
or pass ``--force`` after confirming the outbox entries are obsolete.
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "tools" / "templates" / "yearly-apply-outbox.yml"
WORKFLOW_PATH = ".github/workflows/apply-outbox.yml"
DEFAULT_MESSAGE = "ci: check out full history before applying outbox bundles"



def command(args: list[str], input_text: str | None = None):
    return subprocess.run(args, input=input_text, text=True, capture_output=True)


def infer_owner() -> str:
    proc = command(["git", "-C", str(ROOT), "remote", "get-url", "origin"])
    if proc.returncode == 0:
        match = re.search(r"github\.com[:/]([^/]+)/anifin-meta(?:\.git)?$",
                          proc.stdout.strip())
        if match:
            return match.group(1)
    proc = command(["gh", "api", "user", "--jq", ".login"])
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout.strip()
    raise SystemExit("cannot infer GitHub owner; pass --owner")


def configured_years(root: Path = ROOT) -> list[str]:
    gitmodules = root / ".gitmodules"
    if gitmodules.is_file():
        years = re.findall(r"path\s*=\s*meta/(\d{4})\b",
                           gitmodules.read_text(encoding="utf-8"))
        if years:
            return sorted(set(years))
    proc = command(["git", "-C", str(root), "ls-tree", "--name-only", "HEAD", "meta/"])
    if proc.returncode == 0:
        found = []
        for line in proc.stdout.splitlines():
            name = line.rsplit("/", 1)[-1]
            if len(name) == 4 and name.isdigit():
                found.append(name)
        if found:
            return sorted(set(found))
    return []


def api_json(args: list[str], payload: dict | None = None):
    cmd = ["gh", "api", *args]
    if payload is not None:
        cmd.extend(["--input", "-"])
    return command(cmd, json.dumps(payload) if payload is not None else None)


def remote_file(owner: str, repo: str, branch: str):
    proc = api_json([f"repos/{owner}/{repo}/contents/{WORKFLOW_PATH}?ref={branch}"])
    if proc.returncode != 0:
        detail = (proc.stderr or "") + (proc.stdout or "")
        if "404" in detail or "Not Found" in detail:
            return None, None
        raise RuntimeError(f"gh api get failed: {detail.strip()}")
    doc = json.loads(proc.stdout)
    content = base64.b64decode(doc.get("content") or "").decode("utf-8")
    return doc.get("sha"), content


def repo_exists(owner: str, repo: str) -> bool:
    return api_json([f"repos/{owner}/{repo}"]).returncode == 0


def pending_outbox_bundles(owner: str, root_repo: str = "anifin-meta") -> set[str]:
    proc = api_json([f"repos/{owner}/{root_repo}/contents/outbox?ref=sync-outbox"])
    if proc.returncode != 0:
        detail = (proc.stderr or "") + (proc.stdout or "")
        if "404" in detail or "Not Found" in detail:
            return set()
        raise RuntimeError(f"gh api outbox list failed: {detail.strip()}")
    try:
        items = json.loads(proc.stdout)
    except ValueError:
        return set()
    if not isinstance(items, list):
        return set()
    return {str(item.get("name") or "") for item in items if isinstance(item, dict)}


def update_remote_file(owner: str, repo: str, branch: str, content: str,
                       sha: str | None, message: str) -> str:
    payload = {
        "message": message,
        "content": base64.b64encode(content.encode("utf-8")).decode("ascii"),
        "branch": branch,
    }
    if sha:
        payload["sha"] = sha
    proc = api_json(
        ["--method", "PUT", f"repos/{owner}/{repo}/contents/{WORKFLOW_PATH}"],
        payload)
    if proc.returncode != 0:
        detail = ((proc.stderr or "") + (proc.stdout or "")).strip()
        raise RuntimeError(f"gh api put failed: {detail}")
    commit = json.loads(proc.stdout).get("commit") or {}
    return str(commit.get("sha") or "")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--owner", default="")
    parser.add_argument("--years", default="",
                        help="comma-separated years (default: meta/* from .gitmodules)")
    parser.add_argument("--kinds", default="meta,media",
                        help="comma-separated repository kinds (default: meta,media)")
    parser.add_argument("--branch", default="main")
    parser.add_argument("--message", default=DEFAULT_MESSAGE)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force", action="store_true",
                        help="update even when a pending outbox bundle exists")
    args = parser.parse_args(argv)

    owner = args.owner or infer_owner()
    years = ([year.strip() for year in args.years.split(",") if year.strip()]
             if args.years else configured_years())
    if not years:
        raise SystemExit("no annual years found; pass --years")
    kinds = [kind.strip() for kind in args.kinds.split(",") if kind.strip()]
    template = TEMPLATE.read_text(encoding="utf-8")
    pending = set()
    if not args.force:
        try:
            pending = pending_outbox_bundles(owner)
        except Exception as exc:  # noqa: BLE001
            print(f"::error::cannot list sync-outbox bundles: {exc}", file=sys.stderr)
            return 1

    updated = unchanged = skipped = failed = 0
    for kind in kinds:
        for year in years:
            repo = f"anifin-{kind}-{year}"
            try:
                if f"{repo}.bundle" in pending:
                    print(f"skip {repo}: pending outbox bundle exists "
                          "(apply it first or pass --force)")
                    skipped += 1
                    continue
                sha, current = remote_file(owner, repo, args.branch)
                if sha is None and current is None:
                    if not repo_exists(owner, repo):
                        print(f"skip {repo}: repository not found")
                        skipped += 1
                        continue
                    print(f"create {repo} {WORKFLOW_PATH}")
                elif current == template:
                    print(f"ok {repo} {WORKFLOW_PATH} already up to date")
                    unchanged += 1
                    continue
                else:
                    print(f"update {repo} {WORKFLOW_PATH} (sha {sha[:12]})")
                if not args.dry_run:
                    commit = update_remote_file(
                        owner, repo, args.branch, template, sha, args.message)
                    print(f"  committed {commit}")
                updated += 1
            except Exception as exc:  # noqa: BLE001
                print(f"::error::{repo}: {exc}", file=sys.stderr)
                failed += 1
    print(f"done: updated={updated} unchanged={unchanged} "
          f"skipped={skipped} failed={failed} dry_run={args.dry_run}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
