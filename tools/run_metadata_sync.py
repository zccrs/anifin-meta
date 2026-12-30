#!/usr/bin/env python3
"""Run metadata sync scripts against the split year repositories.

The legacy automation scripts expect one metadata root with catalog.json.gz,
动漫/, cast/ etc.  This wrapper:

1. assembles a temporary legacy-style work tree from meta/<year> submodules;
2. runs the existing sync scripts in that work tree;
3. maps changed files back to meta/<year>, meta/common, or the media repos;
4. commits and pushes year metadata repos and updates media repos via GitHub API;
5. commits root global files and submodule pointers.

Only paths are inspected for image/.anifin-stat handling; image bytes are sent to
the media repo and the corresponding .anifin-stat is written into meta.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IMG_EXT = {".webp": "image/webp", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png"}


def github_owner():
    raw = os.environ.get("ANIFIN_GITHUB_OWNER", "").strip()
    if raw:
        return raw.split("/", 1)[0]
    raw = os.environ.get("GITHUB_REPOSITORY_OWNER", "").strip()
    if raw:
        return raw
    raw = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if "/" in raw:
        return raw.split("/", 1)[0]
    return "anifin"
ROOT_SKIP = {"meta", ".git", "build_meta", "tools", "tests", ".github"}
ROOT_SAFE_ONLY_FILES = {"airing.json", "platforms.json"}
GLOBAL_FILES = [
    "platforms.json", "airing.json", "tmdb_ids.json",
    "bangumi_tmdb.json", "tmdb_pages.jsonl", "translation_cache.json",
    "bili_matches.json", "xiaoya_matches.json", "fribb_map.json",
    "external_sources.json", "download_sources_format.md", "NOTICE.md",
    "README.md", "REUSE.toml",
]


def run(cmd, cwd=None, env=None, check=True):
    return subprocess.run(cmd, cwd=cwd, env=env, check=check, text=True,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT).stdout


def git(repo, *args):
    return run(["git", "-C", str(repo), *args])


def root_submodule_years(root: Path):
    """Year keys from root meta/* gitlinks."""
    years = []
    try:
        out = git(root, "ls-tree", "HEAD", "meta/")
    except Exception:  # noqa: BLE001
        out = ""
    for line in out.splitlines():
        parts = line.split(None, 3)
        if len(parts) != 4:
            continue
        mode, _typ, _sha, path = parts
        if mode != "160000" or not path.startswith("meta/"):
            continue
        key = path[len("meta/"):]
        if key and "/" not in key and key != "common":
            years.append(key)
    return sorted(set(years), key=lambda x: int(x) if x.isdigit() else str(x))


def write_bytes(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def copy_global(root: Path, work: Path):
    for name in GLOBAL_FILES:
        p = root / name
        if p.is_file():
            shutil.copy2(p, work / name)
    for name in ("automation", "provenance", "LICENSES"):
        p = root / name
        if p.is_dir():
            shutil.copytree(p, work / name, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))


def merge_catalogs(root: Path, years):
    works = []
    for y in years:
        p = root / "meta" / y / "catalog.json.gz"
        if p.is_file():
            works.extend(json.loads(gzip.decompress(p.read_bytes())).get("works") or [])
    return {"count": len(works), "works": works}


def refresh_year_submodules(root: Path, years):
    """Use each annual repo's current origin/main before building a sync tree."""
    for year in years:
        src = root / "meta" / year
        if not (src / ".git").exists():
            # Static fixture trees and incomplete local checkouts have no remote ref.
            continue
        dirty = git(src, "status", "--porcelain").strip()
        if dirty:
            raise RuntimeError(f"meta/{year} has local changes; refusing to replace its checkout before sync")
        git(src, "fetch", "--no-tags", "origin", "main")
        current = git(src, "rev-parse", "HEAD").strip()
        latest = git(src, "rev-parse", "FETCH_HEAD").strip()
        if current != latest:
            git(src, "checkout", "--detach", latest)


def assemble_work(root: Path, work: Path):
    years = root_submodule_years(root)
    refresh_year_submodules(root, years)
    work.mkdir(parents=True, exist_ok=True)
    copy_global(root, work)
    for y in years:
        src = root / "meta" / y
        if not src.is_dir():
            raise SystemExit(f"missing meta/{y}; run git submodule update --init --recursive")
        for f in src.rglob("*"):
            if not f.is_file():
                continue
            rel = f.relative_to(src)
            if (rel.as_posix() in ("catalog.json.gz", ".gitmodules") or
                    rel.parts[:1] in ((".git",), ("media",))):
                continue
            dest = work / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dest)
    merged = merge_catalogs(root, years)
    (work / "catalog.json.gz").write_bytes(gzip.compress(
        json.dumps(merged, ensure_ascii=False, separators=(",", ":")).encode(), mtime=0))
    # Make legacy scripts' git ls-files based tracked checks work.
    git(work, "init", "-q", "-b", "main")
    git(work, "config", "user.name", "anifin-sync")
    git(work, "config", "user.email", "anifin-sync@users.noreply.github.com")
    git(work, "add", "-A")
    git(work, "commit", "-q", "-m", "work tree baseline")
    return years


def changed_paths(work: Path):
    raw = subprocess.check_output(["git", "-C", str(work), "diff", "--cached", "--name-status", "-z", "HEAD"])
    parts = raw.split(b"\0")
    out = []
    i = 0
    while i < len(parts) and parts[i]:
        status = parts[i].decode()
        path = parts[i + 1].decode() if i + 1 < len(parts) else ""
        out.append((status, path))
        i += 2
    return out


def path_year(path: str, catalog):
    best = None
    for w in catalog.get("works") or []:
        rel = str(w.get("path") or "").strip("/")
        if rel and (path == rel or path.startswith(rel + "/")):
            if best is None or len(rel) > len(best[0]):
                best = (rel, str(w.get("year") or ""))
    if best and best[1].isdigit():
        return best[1]
    m = re.match(r"^(?:动漫|电视剧|电影)/(\d{4})年-", path)
    if m:
        return m.group(1)
    raise ValueError(f"cannot map changed path to a year: {path}")


def sha256(data: bytes):
    return hashlib.sha256(data).hexdigest()


def stat_doc(rel: str, data: bytes, mtime: int):
    return {
        "app": "anifin", "kind": "stat", "schema": 1,
        "path": rel, "size": len(data), "mtime": int(mtime),
        "mode": 420, "sha256": sha256(data),
        "content_type": IMG_EXT.get(Path(rel).suffix.lower(), "application/octet-stream"),
    }


def classify_changes(root: Path, work: Path):
    """Return (meta_changes, media_changes, root_changes, new_catalog_by_year)."""
    meta = {}
    media = {}
    root_changes = {}
    catalog = json.loads(gzip.decompress((work / "catalog.json.gz").read_bytes()))
    new_catalogs = {}
    # rebuild per-year catalog files only when the merged catalog changed
    cat_dirty = any(path == "catalog.json.gz" for _, path in changed_paths(work))
    if cat_dirty:
        groups = {}
        for w in catalog.get("works") or []:
            groups.setdefault(str(w.get("year") or ""), []).append(w)
        for y in root_submodule_years(root):
            works = groups.get(str(y), [])
            data = gzip.compress(json.dumps({"count": len(works), "works": works},
                                            ensure_ascii=False, separators=(",", ":")).encode(), mtime=0)
            old = root / "meta" / y / "catalog.json.gz"
            if not old.is_file() or old.read_bytes() != data:
                new_catalogs[y] = data

    for status, path in changed_paths(work):
        if path == "catalog.json.gz":
            continue
        deleted = status.startswith("D")
        data = None if deleted else (work / path).read_bytes()
        if path.startswith("cast/") and Path(path).suffix.lower() in IMG_EXT:
            media.setdefault("common", {})[path] = data
            meta.setdefault("common", {})[path + ".anifin-stat"] = (
                None if deleted else
                json.dumps(stat_doc("anifin-media-common/" + path, data,
                                    (work / path).stat().st_mtime),
                           ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
            )
        elif path.startswith(("动漫/", "电视剧/", "电影/")):
            y = path_year(path, catalog)
            if Path(path).suffix.lower() in IMG_EXT:
                media.setdefault(y, {})[path] = data
                meta.setdefault(y, {})[path + ".anifin-stat"] = (
                    None if deleted else
                    json.dumps(stat_doc(f"anifin-media-{y}/" + path, data,
                                        (work / path).stat().st_mtime),
                               ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
                )
            else:
                meta.setdefault(y, {})[path] = data
        else:
            root_changes[path] = data
    for y, data in new_catalogs.items():
        meta.setdefault(y, {})["catalog.json.gz"] = data
    return meta, media, root_changes, new_catalogs


def update_meta_repo(root: Path, repo_rel: str, changes: dict, token: str, message: str,
                     media_commit=None):
    d = root / repo_rel
    if not (d / ".git").exists():
        raise SystemExit(f"missing submodule checkout: {repo_rel}")
    branch = "main"
    # submodule checkout is detached; attach to the freshly fetched tip.
    # A shallow actions/checkout submodule only maps its default branch in
    # remote.origin.fetch (e.g. master), so fetching another branch updates
    # FETCH_HEAD without creating refs/remotes/origin/<branch>.
    git(d, "fetch", "-q", "origin", "refs/heads/" + branch)
    git(d, "checkout", "-q", "-B", branch, "FETCH_HEAD")
    # Airing refresh does not set global identity like collaboration.yml.
    # Configure the submodule explicitly so commits work in clean Actions jobs.
    git(d, "config", "user.name", "anifin-sync")
    git(d, "config", "user.email", "anifin-sync@users.noreply.github.com")
    for path, data in changes.items():
        target = d / path
        if data is None:
            if target.exists():
                target.unlink()
        else:
            write_bytes(target, data)
    if media_commit:
        media_repo = ("anifin-media-common" if d.name == "common"
                      else f"anifin-media-{d.name}")
        (d / "media").mkdir(exist_ok=True)
        (d / ".gitmodules").write_text(
            f'[submodule "media"]\n\tpath = media\n\turl = ../{media_repo}.git\n\tupdate = none\n',
            encoding="utf-8")
        git(d, "update-index", "--add", "--cacheinfo", f"160000,{media_commit},media")
    git(d, "add", "-A")
    status = git(d, "status", "--porcelain")
    if not status.strip():
        return git(d, "rev-parse", "HEAD").strip()
    git(d, "commit", "-q", "-m", message)
    sha = git(d, "rev-parse", "HEAD").strip()
    name = f"anifin-meta-{d.name}"
    url = f"https://x-access-token:{token}@github.com/{github_owner()}/{name}.git"
    run(["git", "-C", str(d), "-c", "http.version=HTTP/1.1", "push", url, f"HEAD:{branch}"])
    return sha


def api_request(url, token, method="GET", body=None, raw=False):
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
               "User-Agent": "anifin-meta-sync"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=60) as r:
        out = r.read()
    return out if raw else (json.loads(out) if out else None)


def can_push_repo(repo: str, token: str) -> bool:
    if not token:
        return False
    try:
        data = api_request(f"https://api.github.com/repos/{github_owner()}/{repo}", token)
    except Exception:  # noqa: BLE001
        return False
    return bool((data or {}).get("permissions", {}).get("push"))


def commit_media_via_api(repo: str, files: dict, token: str, message: str):
    if not files:
        return None
    base = f"https://api.github.com/repos/{github_owner()}/{repo}"
    ref = api_request(base + "/git/ref/heads/main", token)
    parent = ref["object"]["sha"]
    commit = api_request(base + "/git/commits/" + parent, token)
    entries = []
    for path, data in files.items():
        if data is None:
            entries.append({"path": path, "mode": "100644", "type": "blob", "sha": None})
            continue
        blob = api_request(base + "/git/blobs", token, "POST", {
            "content": base64.b64encode(data).decode(), "encoding": "base64"})
        entries.append({"path": path, "mode": "100644", "type": "blob", "sha": blob["sha"]})
    tree = api_request(base + "/git/trees", token, "POST", {
        "base_tree": commit["tree"]["sha"], "tree": entries})
    new_commit = api_request(base + "/git/commits", token, "POST", {
        "message": message, "tree": tree["sha"], "parents": [parent]})
    api_request(base + "/git/refs/heads/main", token, "PATCH", {"sha": new_commit["sha"]})
    return new_commit["sha"]


def parse_paths_file(path):
    if not path or not Path(path).is_file():
        return []
    return [x for x in Path(path).read_text().split("\0") if x]


def run_sync(work: Path, mode: str, apply: bool, bangumi_periods=None,
             bangumi_tags=None, bangumi_platforms=None, bangumi_only=False):
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    py = sys.executable
    def call(script, *args):
        print("+", Path(script).name, *args, flush=True)
        subprocess.run([py, str(ROOT / "automation" / script), *args], cwd=str(work),
                       env=env, check=True)
    if mode == "collaboration":
        bangumi_args = [arg for period in (bangumi_periods or [])
                        for arg in ("--period", period)]
        for tag in bangumi_tags or []:
            bangumi_args += ["--require-tag", tag]
        for platform in bangumi_platforms or []:
            bangumi_args += ["--platform", platform]
        if apply:
            call("sync_bangumi.py", "--root", str(work), "--apply", *bangumi_args)
            if bangumi_only:
                return
            call("video_sources.py", "--root", str(work), "--apply")
            call("sync_danmaku.py", "--root", str(work), "--apply")
            call("sync_platforms.py", "--meta-root", str(work), "--apply")
            call("sync_cast.py", "--root", str(work), "--apply")
        else:
            call("sync_bangumi.py", "--root", str(work), *bangumi_args)
            if bangumi_only:
                return
            call("video_sources.py", "--root", str(work))
            call("sync_danmaku.py", "--root", str(work))
            call("sync_platforms.py", "--meta-root", str(work))
            call("sync_cast.py", "--root", str(work))
    elif mode == "airing":
        if apply:
            call("update_airing.py", "--root", str(work), "--apply")
            call("sync_airing_episodes.py", "--root", str(work), "--apply")
            call("video_sources.py", "--root", str(work), "--apply", "--limit", "8")
            call("sync_danmaku.py", "--root", str(work), "--apply", "--limit", "3")
        else:
            call("update_airing.py", "--root", str(work))
            call("sync_airing_episodes.py", "--root", str(work))
            call("video_sources.py", "--root", str(work), "--limit", "8")
            call("sync_danmaku.py", "--root", str(work), "--limit", "3")
    else:
        raise SystemExit("unknown mode: " + mode)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("collaboration", "airing"), required=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--no-push-root", action="store_true",
                    help="commit root changes locally without pushing HEAD:master")
    ap.add_argument("--allow-cross-repo-skip", action="store_true",
                    help="skip cross-repo meta/media pushes when token only has root repo access")
    ap.add_argument("--only-year", action="append", metavar="YEAR",
                    help="limit meta/media repo updates to specific year(s)")
    ap.add_argument("--bangumi-period", action="append", metavar="YEAR:QUARTER",
                    help="limit Bangumi sync to explicit quarter(s), e.g. 2015:1")
    ap.add_argument("--bangumi-tag", action="append", metavar="TAG",
                    help="only import Bangumi subjects carrying this tag, e.g. 欧美")
    ap.add_argument("--bangumi-platform", action="append", metavar="PLATFORM",
                    help="only import the given Bangumi platform, e.g. TV or WEB")
    ap.add_argument("--bangumi-only", action="store_true",
                    help="only run Bangumi sync (skip other metadata scripts)")
    ap.add_argument("--root", type=Path, default=ROOT)
    args = ap.parse_args()
    root = args.root.resolve()
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
    if args.apply and not token:
        raise SystemExit("GH_TOKEN or GITHUB_TOKEN is required for --apply")
    work = Path(tempfile.mkdtemp(prefix="anifin-meta-work-"))
    try:
        years = assemble_work(root, work)
        run_sync(work, args.mode, args.apply, args.bangumi_period,
                 args.bangumi_tag, args.bangumi_platform, args.bangumi_only)
        if not args.apply:
            print("dry-run complete; work tree kept at", work)
            return 0
        git(work, "add", "-A")
        meta, media, root_changes, _ = classify_changes(root, work)
        if args.only_year:
            allowed = set(args.only_year)
            meta = {k: v for k, v in meta.items() if k in allowed}
            media = {k: v for k, v in media.items() if k in allowed}
        message = "data: sync metadata via split repositories"
        changed_meta = {}
        changed_media = {}
        skipped_cross_repo = {}
        push_access_cache: dict[str, bool] = {}

        def has_push_access(repo_name: str) -> bool:
            if repo_name not in push_access_cache:
                push_access_cache[repo_name] = can_push_repo(repo_name, token)
            return push_access_cache[repo_name]

        for key in sorted(set(meta) | set(media)):
            # Order per year: media commit first, then its meta gitlink, then root.
            media_files = media.get(key) or {}
            meta_changes = meta.get(key) or {}
            media_repo = "anifin-media-common" if key == "common" else f"anifin-media-{key}"
            meta_repo = "anifin-meta-common" if key == "common" else f"anifin-meta-{key}"
            if args.allow_cross_repo_skip:
                missing_access = []
                if media_files and not has_push_access(media_repo):
                    missing_access.append((media_repo, len(media_files)))
                if (meta_changes or media_files) and not has_push_access(meta_repo):
                    missing_access.append((meta_repo, len(meta_changes)))
                if missing_access:
                    for repo_name, count in missing_access:
                        skipped_cross_repo[repo_name] = count
                    continue
            media_sha = None
            if media_files:
                media_sha = commit_media_via_api(media_repo, media_files, token, message)
                if media_sha:
                    changed_media[key] = media_sha
            if meta_changes or media_sha:
                rel = "meta/common" if key == "common" else f"meta/{key}"
                sha = update_meta_repo(root, rel, meta_changes, token, message,
                                       media_commit=media_sha)
                changed_meta[key] = sha
        if skipped_cross_repo:
            summary = ", ".join(f"{repo} ({count} files)" for repo, count in sorted(skipped_cross_repo.items()))
            print(
                "::warning::Skipped cross-repo push without push permission for: "
                f"{summary}. Repo-scoped GITHUB_TOKEN only writes to anifin-meta; "
                "run tools/run_metadata_sync.py locally with gh auth to push annual/media updates."
            )
            root_changes = {k: v for k, v in root_changes.items() if k in ROOT_SAFE_ONLY_FILES}
        for path, data in root_changes.items():
            if data is None:
                p = root / path
                if p.exists():
                    p.unlink()
            else:
                write_bytes(root / path, data)
        # staging root, including updated submodule gitlinks
        git(root, "add", "-A")
        status = git(root, "status", "--porcelain")
        if status.strip():
            git(root, "config", "user.name", "anifin-sync")
            git(root, "config", "user.email", "anifin-sync@users.noreply.github.com")
            git(root, "commit", "-q", "-m", message)
            root_sha = git(root, "rev-parse", "HEAD").strip()
            if args.no_push_root:
                print("root committed (not pushed)", root_sha)
            else:
                url = f"https://x-access-token:{token}@github.com/{github_owner()}/anifin-meta.git"
                run(["git", "-C", str(root), "-c", "http.version=HTTP/1.1", "push", url, "HEAD:master"])
                print("root pushed", root_sha)
        else:
            print("no root changes")
        if changed_meta:
            print("meta repos updated:", json.dumps(changed_meta, ensure_ascii=False))
        if changed_media:
            print("media repos updated:", json.dumps(changed_media, ensure_ascii=False))
        return 0
    finally:
        # keep work tree only when dry-run (needed for inspection); otherwise clean up
        if args.apply:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
