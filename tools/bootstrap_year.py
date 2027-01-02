#!/usr/bin/env python3
"""Create next year's metadata/media repositories and register the meta gitlink.

Requires gh authenticated with repository-creation permissions (run locally with
`gh auth` when new annual repositories need to be created) and a clean root
worktree. In GitHub Actions with repo-scoped GITHUB_TOKEN, this verifies existing
repositories and warns instead of failing if new repositories must be created.
"""
from __future__ import annotations

import gzip
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path


def run(*args, check=True, capture=False):
    return subprocess.run(args, check=check, text=True,
                          stdout=subprocess.PIPE if capture else None)


def repo_exists(name: str) -> bool:
    return run("gh", "api", f"repos/{OWNER}/{name}", check=False,
               capture=True).returncode == 0


def main_exists(name: str) -> bool:
    return run("gh", "api", f"repos/{OWNER}/{name}/git/ref/heads/main",
               check=False, capture=True).returncode == 0


def create_repo(name: str) -> None:
    if not repo_exists(name):
        run("gh", "repo", "create", f"{OWNER}/{name}", "--public",
            "--description", "Anifin metadata repository")


def push_seed(name: str, files: dict[str, str | bytes],
              submodules: tuple[tuple[str, str], ...] = ()) -> bool:
    if main_exists(name):
        return True
    if os.environ.get("GITHUB_ACTIONS") == "true":
        print(
            f"::warning::Repository {OWNER}/{name} does not exist yet; "
            "repo-scoped GITHUB_TOKEN cannot create or push cross-repo annual repositories. "
            "Run tools/bootstrap_year.py locally with gh auth."
        )
        return False
    create_repo(name)
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp)
        for rel, content in files.items():
            dest = path / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                dest.write_bytes(content)
            else:
                dest.write_text(content, encoding="utf-8")
        run("git", "-C", tmp, "init", "-b", "main")
        run("git", "-C", tmp, "config", "user.name", "anifin-sync")
        run("git", "-C", tmp, "config", "user.email", "anifin-sync@users.noreply.github.com")
        run("git", "-C", tmp, "remote", "add", "origin", f"https://github.com/{OWNER}/{name}.git")
        for module_name, module_path in submodules:
            run("git", "-C", tmp, "submodule", "add", f"../{module_name}.git", module_path)
            run("git", "-C", tmp, "config", "-f", ".gitmodules",
                f"submodule.{module_path}.update", "none")
        run("git", "-C", tmp, "add", ".")
        run("git", "-C", tmp, "commit", "-m", "Initialize annual metadata repository")
        run("git", "-C", tmp, "push", "origin", "main")
    return True


def seed_files(year: int) -> tuple[dict[str, str | bytes], dict[str, str | bytes]]:
    root = Path(__file__).resolve().parents[1]
    apply_outbox = (root / "tools" / "templates" / "yearly-apply-outbox.yml").read_text(encoding="utf-8")
    media = {
        "README.md": f"# anifin-media-{year}\n\nMedia assets for {year}.\n",
        ".github/workflows/apply-outbox.yml": apply_outbox,
    }
    meta = {
        ".gitignore": ".DS_Store\n",
        "catalog.json.gz": gzip.compress(b'{"count":0,"works":[]}', mtime=0),
        "README.md": f"# anifin-meta-{year}\n\nAnnual metadata repository.\n",
        ".github/workflows/metadata-ci.yml": (root / "tools" / "templates" / "yearly-metadata-ci.yml").read_text(encoding="utf-8"),
        ".github/workflows/apply-outbox.yml": apply_outbox,
    }
    return media, meta


def main() -> int:
    global OWNER
    url = run("git", "remote", "get-url", "origin", capture=True).stdout.strip()
    match = re.search(r"github\.com[:/]([^/]+)/anifin-meta(?:\.git)?$", url)
    if not match:
        raise SystemExit(f"cannot infer GitHub owner from origin: {url}")
    OWNER = match.group(1)
    run("gh", "auth", "setup-git")
    year = int(os.environ.get("BOOTSTRAP_YEAR", "0"))
    if not year:
        from datetime import datetime, timezone
        year = datetime.now(timezone.utc).year + 1
    meta_name, media_name = f"anifin-meta-{year}", f"anifin-media-{year}"
    # Seed only newly created repos. Existing yearly worktrees remain untouched.
    media_files, meta_files = seed_files(year)
    media_ready = push_seed(media_name, media_files)
    meta_ready = push_seed(meta_name, meta_files,
                           submodules=((media_name, "media"),))
    if not (media_ready and meta_ready):
        print(f"Year {year} repositories require local bootstrap; skipped in Actions")
        return 0
    if not (Path("meta") / str(year)).exists():
        run("git", "submodule", "add", f"../{meta_name}.git", f"meta/{year}")
        run("git", "config", "-f", ".gitmodules", f"submodule.meta/{year}.branch", "main")
        run("git", "add", ".gitmodules", f"meta/{year}")
        run("git", "commit", "-m", f"Add metadata repository for {year}")
        run("git", "push", "origin", "HEAD")
    print(f"Year {year} repositories are ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
