#!/usr/bin/env python3
"""Run one bounded full-source-backfill batch and publish via sync-outbox.

Reuses run_metadata_sync.py's work-tree assembly, change classification,
annual-repo commits and outbox staging.  Unlike the other sync modes, this
workflow publishes the annual-repo outbox *before* committing the root state
report so a published state never claims ``ok`` for sidecars that did not reach
the annual repositories.  See docs/full-source-backfill.md.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(ROOT / "automation"))
import outbox  # noqa: E402
import run_metadata_sync as RMS  # noqa: E402
import source_backfill as SB  # noqa: E402
import backfill_images as BI  # noqa: E402
import backfill_untranslated as BU  # noqa: E402


def _revert_years(work: Path, state_rel: str, report_rel: str,
                  prev_state: dict, conflict_years: set,
                  prev_provenance: dict | None = None):
    state_path = work / state_rel
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    prev_works = prev_state.get("works") or {}
    works = state.get("works") or {}
    for wid in list(works):
        entry = works.get(wid)
        if not isinstance(entry, dict):
            continue
        if str(entry.get("year") or "") in conflict_years:
            old = prev_works.get(wid)
            if old is None:
                works.pop(wid, None)
            else:
                works[wid] = old
    state["updated_at"] = SB._iso(time.time())
    state_path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True,
                                     indent=2) + "\n", encoding="utf-8")
    # Refresh coverage in the report so it never claims conflicted works ok.
    try:
        report = json.loads((work / report_rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    catalog = SB.load_catalog(work)
    # Restore only entries for sidecars that were not published. Removing every
    # entry under a conflicting year erased provenance from earlier runs too.
    conflict_paths = []
    for w in catalog:
        if str(w.get("year") or "") in conflict_years:
            rel = str(w.get("path") or "").strip("/")
            if rel:
                conflict_paths.append(rel + "/")
    prov_path = work / "provenance" / "episode_sources.json"
    if conflict_paths and prov_path.is_file():
        try:
            prov = json.loads(prov_path.read_text(encoding="utf-8"))
            previous = ((prev_provenance or {}).get("entries") or [])
            current = prov.get("entries") or []
            affected = [e for e in current
                        if any(str(e.get("path") or "").startswith(p)
                               for p in conflict_paths)]
            affected_paths = {str(e.get("path") or "") for e in affected}
            entries = [e for e in current if e not in affected]
            entries.extend(e for e in previous
                           if str(e.get("path") or "") in affected_paths)
            # A provenance entry may have been added by this run without being
            # in the old document; it correctly stays removed on conflict.
            entries.sort(key=lambda e: str(e.get("path") or ""))
            prov["entries"] = entries
            prov["count"] = len(entries)
            prov_path.write_text(json.dumps(prov, ensure_ascii=False, sort_keys=True,
                                            indent=2) + "\n", encoding="utf-8")
        except (OSError, ValueError):
            pass
    cov = SB.compute_coverage(catalog, state, root=work)
    totals = cov["totals"]
    report["cycle_coverage"].update({
        "total": totals["total"], "covered": totals["covered"],
        "exempt": totals["exempt"], "inspected": totals["inspected"],
        "pending": totals["pending"], "blocked": totals["blocked"],
        "ratio": totals["ratio"], "missing_count": totals["missing_count"],
        "by_year": cov["by_year"],
    })
    report["retry_queue"] = SB._derive_retry_queue(state, state.get("cycle") or "",
                                                   time.time())
    report["missing_for_coverage"] = cov["missing"][:50]
    deferred = set(report.get("deferred_years") or [])
    deferred.update(str(y) for y in conflict_years)
    report["deferred_years"] = sorted(deferred)
    report["outbox_conflicts"] = sorted(str(y) for y in conflict_years)
    (work / report_rel).write_text(json.dumps(report, ensure_ascii=False,
                                              indent=2) + "\n", encoding="utf-8")


def _existing_media_bytes(year: str, path: str) -> bytes:
    owner = RMS.github_owner()
    url = (f"https://raw.githubusercontent.com/{owner}/anifin-media-{year}/main/"
           + urllib.parse.quote(path, safe="/"))
    with urllib.request.urlopen(url, timeout=20) as response:
        return response.read()


def _validate_meta_changes(meta: dict, media: dict, new_catalogs: dict,
                           allow_catalogs: bool = False, media_mtimes=None,
                           existing_media_loader=None, allow_nfo: bool = False):
    if new_catalogs and not allow_catalogs:
        raise RuntimeError(f"unexpected catalog changes: {sorted(new_catalogs)}")
    for year, changes in meta.items():
        for path, data in changes.items():
            if data is None:
                raise RuntimeError(f"refusing deletion in {year}: {path}")
            if not (str(path).endswith(".sources.json") or
                    str(path).endswith(".anifin-stat") or
                    (allow_catalogs and str(path) == "catalog.json.gz") or
                    (allow_nfo and str(path).endswith(".nfo")) or
                    Path(path).suffix.lower() in RMS.IMG_EXT):
                raise RuntimeError(f"unexpected metadata change in {year}: {path}")
    for year, changes in media.items():
        if year == "common":
            raise RuntimeError("unexpected common media changes")
        for path, data in changes.items():
            if data is None or Path(path).suffix.lower() not in RMS.IMG_EXT:
                raise RuntimeError(f"unexpected media change in {year}: {path}")
            sidecar = (meta.get(year) or {}).get(path + ".anifin-stat")
            try:
                doc = json.loads(sidecar.decode("utf-8")) if sidecar else None
            except (UnicodeDecodeError, ValueError):
                doc = None
            expected = {
                "app": "anifin", "kind": "stat", "schema": 1,
                "path": f"anifin-media-{year}/{path}", "size": len(data),
                "mode": 420,
                "sha256": hashlib.sha256(data).hexdigest(),
                "content_type": RMS.IMG_EXT[Path(path).suffix.lower()],
            }
            if not isinstance(doc, dict) or type(doc.get("mtime")) is not int or any(
                    doc.get(k) != v for k, v in expected.items()):
                raise RuntimeError(f"missing or mismatched image stat sidecar in {year}: {path}")
            actual_mtime = (media_mtimes or {}).get((str(year), str(path)))
            if actual_mtime is not None and doc["mtime"] != int(actual_mtime):
                raise RuntimeError(f"image stat mtime mismatch in {year}: {path}")
    # An image sidecar cannot be committed on its own. Existing media may be
    # unchanged, so it is valid when present in the assembled work tree; newly
    # added media must appear in this invocation's media change set.
    media_keys = {(str(year), str(path)) for year, paths in media.items() for path in paths}
    for year, changes in meta.items():
        for path, data in changes.items():
            if data is None or not str(path).endswith(".anifin-stat"):
                continue
            try:
                doc = json.loads(data.decode("utf-8"))
                prefix = f"anifin-media-{year}/"
                stat_path = doc["path"]
                if not isinstance(stat_path, str) or not stat_path.startswith(prefix):
                    raise ValueError("stat path does not match its annual media repository")
                media_path = stat_path[len(prefix):]
                if not media_path or str(path) != media_path + ".anifin-stat":
                    raise ValueError("stat filename does not match its media path")
                if (type(doc.get("size")) is not int or doc["size"] < 0
                        or type(doc.get("mtime")) is not int or doc["mtime"] < 0
                        or type(doc.get("mode")) is not int or doc["mode"] != 420
                        or not isinstance(doc.get("sha256"), str)
                        or not re.fullmatch(r"[0-9a-f]{64}", doc["sha256"])):
                    raise ValueError("invalid size/mtime/mode/sha256 fields")
            except (UnicodeDecodeError, ValueError, KeyError, AttributeError, TypeError) as exc:
                raise RuntimeError(f"invalid image stat sidecar in {year}: {path}") from exc
            if (str(year), media_path) in media_keys:
                continue
            local_media = Path(media_path)
            if local_media.is_file():
                existing_data = local_media.read_bytes()
            else:
                loader = existing_media_loader or _existing_media_bytes
                try:
                    existing_data = loader(str(year), media_path)
                except Exception as exc:
                    raise RuntimeError(f"orphan image stat sidecar in {year}: {path}") from exc
            if (len(existing_data) != doc.get("size")
                    or hashlib.sha256(existing_data).hexdigest() != doc.get("sha256")):
                raise RuntimeError(f"image stat does not match existing media in {year}: {path}")


TRANSLATION_STATE = "automation/translation-state.json"
DEFAULT_TRANSLATION_COOLDOWN = 3600


def _load_translation_state(work: Path) -> dict:
    try:
        data = json.loads((work / TRANSLATION_STATE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _save_translation_state(work: Path, state: dict):
    path = work / TRANSLATION_STATE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True,
                               indent=2) + "\n", encoding="utf-8")


def _make_api(factory, **kwargs):
    if not kwargs:
        return factory()
    try:
        return factory(**kwargs)
    except TypeError:
        return None


def run_translation(work: Path, limit_works: int, only_year: str = "",
                    exclude_years=None, only_years=None, backend: str = "auto",
                    agy_model: str = "gemini-4-carbon-low", agy_timeout: int = 180,
                    apply: bool = True, api_factory=None, agy_factory=None,
                    which=None, now=None) -> dict:
    """Translate pending fields via API backends and local agy.

    The upstream free tier can return HTTP 429 with a long ``Retry-After``.
    That failure is persisted in ``automation/translation-state.json`` so later
    scheduled runs skip the exhausted endpoint until its cooldown expires;
    alternate API backends and local agy are tried independently of that
    upstream cooldown.
    """
    api_factory = api_factory or BU.SB.API
    which = which or shutil.which
    agy_factory = agy_factory or (lambda model, timeout: BU.AgyTranslator(model, timeout))
    now = time.time() if now is None else float(now)
    state = _load_translation_state(work)
    upstream_state = state.get("upstream") if isinstance(state.get("upstream"), dict) else {}
    stored_cooldown = int(upstream_state.get("disabled_until") or 0)
    current_base = (os.environ.get("AI_API_BASE") or "https://api.openai.com/v1").rstrip("/")
    current_model = (os.environ.get("AI_MODEL") or "").strip()
    stored_base = str(upstream_state.get("base") or "").rstrip("/")
    stored_model = str(upstream_state.get("model") or "")
    cooldown_matches = ((not stored_base or stored_base == current_base)
                        and (not stored_model or stored_model == current_model))
    cooldown_active = (backend in ("auto", "api") and stored_cooldown > now
                       and cooldown_matches)
    notes = []
    if cooldown_active:
        notes.append(
            f"upstream translation cooldown active until {SB._iso(stored_cooldown)} "
            f"(retry_after={upstream_state.get('retry_after', 0)}s)")
    primary = None
    alternates = []
    if backend in ("auto", "api"):
        if not cooldown_active and (os.environ.get("AI_API_KEY") or "").strip():
            try:
                primary = api_factory()
            except Exception as exc:  # missing AI_MODEL or other configuration error
                notes.append(f"upstream translator unavailable: {type(exc).__name__}: {str(exc)[:120]}")
        primary_model = (os.environ.get("AI_MODEL") or "").strip()
        if (os.environ.get("AI_API_KEY") or "").strip():
            for model in [x.strip() for x in (os.environ.get("AI_FALLBACK_MODELS") or "").split(",")
                          if x.strip()]:
                if model == primary_model:
                    continue
                alternate = _make_api(api_factory, ai_model=model)
                if alternate is not None:
                    alternates.append(alternate)
        fallback_base = (os.environ.get("AI_FALLBACK_API_BASE") or "").strip()
        fallback_key = (os.environ.get("AI_FALLBACK_API_KEY") or "").strip()
        fallback_model = (os.environ.get("AI_FALLBACK_MODEL") or "").strip()
        if fallback_base and fallback_key and fallback_model:
            alternate = _make_api(
                api_factory, ai_base=fallback_base, ai_key=fallback_key,
                ai_model=fallback_model)
            if alternate is not None:
                alternates.append(alternate)
    fallback = None
    if backend in ("auto", "agy"):
        if backend == "agy" or which("agy"):
            fallback = agy_factory(agy_model, agy_timeout)
    if primary is None and not alternates and fallback is None and not cooldown_active:
        status = "skipped_no_api_key" if not notes else "unavailable"
        return {"status": status,
                "notes": notes or ["AI_API_KEY is not configured; local agy CLI unavailable"],
                "title_translated": 0, "plot_translated": 0, "ep_translated": 0,
                "title_remaining": 0, "plot_remaining": 0, "ep_remaining": 0,
                "translated_by_primary": 0, "translated_by_alternate": 0,
                "translated_by_fallback": 0,
                "retry_after": int(upstream_state.get("retry_after") or 0) if cooldown_active else 0,
                "cooldown_until": stored_cooldown if cooldown_active else 0,
                "cooldown_until_iso": SB._iso(stored_cooldown) if cooldown_active else "",
                "fallback": {"backend": backend, "model": "", "used": False,
                             "alternates": 0}}
    translator = BU.FallbackTranslator(primary=primary, fallback=fallback,
                                       alternates=alternates)
    report = BU.backfill_year(
        work, translator, apply=apply, include_episodes=True,
        limit_works=max(0, int(limit_works)), only_year=only_year, merged=True,
        exclude_years=exclude_years, only_years=only_years)
    translated = sum(int(report.get(key) or 0) for key in
                     ("title_translated", "plot_translated", "ep_translated"))
    remaining = sum(int(report.get(key) or 0) for key in
                    ("title_remaining", "plot_remaining", "ep_remaining"))
    non_primary = translator.alternate_used + translator.fallback_used
    retry_after = 0
    cooldown_until = stored_cooldown if cooldown_active else 0
    primary_error = str(getattr(primary, "last_translation_error", "") or "") if primary else ""
    primary_retry = int(getattr(primary, "last_translation_retry_after", 0) or 0) if primary else 0
    primary_status = int(getattr(primary, "last_translation_status", 0) or 0) if primary else 0
    primary_error_type = str(getattr(primary, "last_translation_error_type", "") or "") if primary else ""
    if primary is not None and (primary_error or getattr(primary, "translation_disabled", False)):
        retry_after = primary_retry
        if not retry_after and (primary_status in (429, 402) or "429" in primary_error):
            retry_after = DEFAULT_TRANSLATION_COOLDOWN
        if retry_after:
            cooldown_until = int(now + retry_after)
            state["upstream"] = {
                "disabled_until": cooldown_until,
                "retry_after": int(retry_after),
                "status": primary_status,
                "error": primary_error,
                "error_type": primary_error_type,
                "error_message": str(getattr(primary, "last_translation_error_message", "") or ""),
                "base": str(getattr(primary, "ai_base", "") or ""),
                "model": str(getattr(primary, "ai_model", "") or ""),
                "updated_at": SB._iso(now),
            }
            if apply:
                _save_translation_state(work, state)
    elif primary is not None and translator.primary_used > 0 and stored_cooldown:
        state["upstream"] = {"disabled_until": 0, "cleared_at": SB._iso(now)}
        if apply:
            _save_translation_state(work, state)
        cooldown_until = 0
    notes.extend(translator.notes)
    if translator.fallback_used:
        notes.append(f"local agy fallback ({agy_model}) translated "
                     f"{translator.fallback_used} fields")
    if translator.alternate_used:
        notes.append(f"alternate translation backend translated "
                     f"{translator.alternate_used} fields")
    if fallback is None and (translator.notes or report.get("selected_works")):
        notes.append("local agy fallback is unavailable on this runner; "
                     "run tools/run_local_translation.py on a machine with agy")
    report["translated_by_primary"] = translator.primary_used
    report["translated_by_alternate"] = translator.alternate_used
    report["translated_by_fallback"] = translator.fallback_used
    report["retry_after"] = int(retry_after or (upstream_state.get("retry_after") if cooldown_active else 0) or 0)
    report["cooldown_until"] = int(cooldown_until or 0)
    report["cooldown_until_iso"] = SB._iso(cooldown_until) if cooldown_until else ""
    report["fallback"] = {"backend": backend,
                          "model": agy_model if fallback is not None else "",
                          "used": bool(non_primary),
                          "alternates": len(alternates)}
    report["notes"] = list(dict.fromkeys(n for n in notes if n))
    if translated and remaining:
        report["status"] = "partial_with_fallback" if non_primary else "partial"
    elif translated:
        report["status"] = "completed_with_fallback" if non_primary else "completed"
    elif report.get("selected_works") and report["notes"]:
        report["status"] = "unavailable"
    elif report["notes"] and not report.get("selected_works"):
        report["status"] = "completed"
    elif report["notes"]:
        report["status"] = "unavailable"
    else:
        report["status"] = "completed"
    return report


def _write_artifact(path, text):
    if not path:
        return
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--max-minutes", type=float, default=90)
    ap.add_argument("--only-year", action="append", default=[])
    ap.add_argument("--only-work-id", action="append", default=[])
    ap.add_argument("--sources", default="")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--image-limit", type=int, default=5,
                    help="maximum works to backfill with missing poster/episode images")
    ap.add_argument("--image-delay", type=float, default=1.0,
                    help="minimum seconds between image API requests")
    ap.add_argument("--translation-limit", type=int, default=2,
                    help="maximum works to translate from the merged catalog")
    ap.add_argument("--translation-year", default="",
                    help="optional year filter for translation")
    ap.add_argument("--translation-backend", choices=("auto", "api", "agy"),
                    default="auto",
                    help="translation backend: API with local agy fallback, API only, or agy only")
    ap.add_argument("--agy-model",
                    default=os.environ.get("AGY_TRANSLATION_MODEL")
                    or os.environ.get("AGY_MODEL") or "gemini-4-carbon-low",
                    help="local agy model used for fallback translations")
    ap.add_argument("--agy-timeout", type=int, default=180,
                    help="seconds allowed for one local agy translation call")
    ap.add_argument("--translation-artifact-report", default="",
                    help="optional path for the translation batch JSON report")
    ap.add_argument("--image-artifact-report", default="")
    ap.add_argument("--skip-sources", action="store_true",
                    help="skip source requests while trialing image/translation batches")
    ap.add_argument("--state", default=SB.STATE)
    ap.add_argument("--report", default=SB.REPORT)
    ap.add_argument("--bilibili-cookies", default=None)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--verify-coverage", action="store_true")
    ap.add_argument("--no-push-root", action="store_true")
    ap.add_argument("--no-publish-outbox", action="store_true")
    ap.add_argument("--artifact-report", default="")
    ap.add_argument("--now", type=float, default=None)
    args = ap.parse_args(argv)
    github_ref = os.environ.get("GITHUB_REF_NAME", "").strip()
    if github_ref and github_ref not in ("master", "main"):
        args.no_push_root = True
        print(f"PR ref {github_ref}: will not push root state to default branch")
    root = args.root.resolve()
    work = Path(tempfile.mkdtemp(prefix="anifin-source-backfill-"))
    outbox_dir = Path(tempfile.mkdtemp(prefix="anifin-outbox-"))
    try:
        years = RMS.assemble_work(root, work)
        if args.verify_coverage:
            ok, cov = SB.verify_coverage(work, args.state, now=args.now)
            text = json.dumps(cov, ensure_ascii=False, indent=2)
            print(text)
            _write_artifact(args.artifact_report, text)
            return 0 if ok else 1

        pending_years = set()
        if not args.no_publish_outbox:
            pending_years = outbox.pending_meta_years(root)
            if pending_years:
                print("pending outbox bundles; deferring years:",
                      ",".join(sorted(pending_years)), flush=True)
        prev_state = SB.load_state(work, args.state)
        prev_provenance_path = work / "provenance" / "episode_sources.json"
        try:
            prev_provenance = json.loads(
                prev_provenance_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            prev_provenance = {"entries": []}
        sources = [x.strip() for x in str(args.sources or "").split(",") if x.strip()]
        if args.skip_sources:
            state = prev_state
            report = {"cycle": "images-only-trial", "run": {
                "selected": 0, "attempted": 0, "ok": 0, "partial": 0,
                "error": 0, "added_candidates": 0, "files_created": 0,
                "files_updated": 0}, "cycle_coverage": {"total": 0, "inspected": 0,
                "covered": 0, "exempt": 0, "pending": 0, "blocked": 0,
                "ratio": 0}, "backlog": {"pending_by_gap": {}, "top_gaps": []},
                "retry_queue": [], "deferred_years": sorted(pending_years), "sources": {}}
            print("source requests skipped for image/translation trial")
        else:
            report, state = SB.run(
                work, limit=args.limit, max_minutes=args.max_minutes,
                only_years=args.only_year, sources=sources or None,
                workers=args.workers, apply=args.apply, now=args.now,
                defer_years=pending_years, bili_cookies=args.bilibili_cookies,
                state_rel=args.state, report_rel=args.report,
                only_work_ids=args.only_work_id)
        image_report = None
        if args.apply and args.image_limit > 0:
            image_years = set(str(y) for y in years)
            if args.only_year:
                image_years &= {str(y) for y in args.only_year}
            image_report = BI.run(
                work, limit=args.image_limit, tmdb_key=os.environ.get("TMDB_API_KEY", ""),
                request_delay=max(0.5, args.image_delay), timeout=20,
                only_years=image_years - pending_years)
            print("image backfill:", json.dumps(image_report, ensure_ascii=False), flush=True)
        translation_report = None
        if args.apply and args.translation_limit > 0:
            try:
                translation_report = run_translation(
                    work, args.translation_limit,
                    only_year=args.translation_year,
                    exclude_years=pending_years, only_years=args.only_year,
                    backend=args.translation_backend, agy_model=args.agy_model,
                    agy_timeout=args.agy_timeout, apply=args.apply)
            except Exception as exc:  # Translation must not block source/media backfill.
                translation_report = {"status": "unavailable",
                                      "error": f"{type(exc).__name__}: {str(exc)[:180]}"}
            print("translation backfill:", json.dumps(translation_report, ensure_ascii=False), flush=True)
            if args.translation_artifact_report:
                _write_artifact(args.translation_artifact_report,
                                json.dumps(translation_report, ensure_ascii=False, indent=2))
        if image_report is not None:
            image_report["translation"] = translation_report or {"status": "not_requested"}
            _write_artifact(args.image_artifact_report,
                            json.dumps(image_report, ensure_ascii=False, indent=2))
        report_text = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
        _write_artifact(args.artifact_report, report_text)
        totals = report["cycle_coverage"]
        print(f"cycle={report['cycle']} selected={report['run']['selected']} "
              f"attempted={report['run']['attempted']} ok={report['run']['ok']} "
              f"partial={report['run']['partial']} error={report['run']['error']} "
              f"added={report['run']['added_candidates']} "
              f"coverage={totals['inspected']}/{totals['total']} "
              f"pending={totals['pending']} blocked={totals['blocked']} "
              f"apply={args.apply}", flush=True)
        if not args.apply:
            return 0

        RMS.git(work, "add", "-A")
        meta, media, root_changes, new_catalogs = RMS.classify_changes(root, work)
        translated_count = sum(int((translation_report or {}).get(k) or 0) for k in
                               ("title_translated", "plot_translated", "ep_translated"))
        media_mtimes = {}
        for year, paths in media.items():
            for path in paths:
                source = work / path
                if source.is_file():
                    media_mtimes[(str(year), str(path))] = source.stat().st_mtime
        _validate_meta_changes(meta, media, new_catalogs,
                               allow_catalogs=translated_count > 0,
                               media_mtimes=media_mtimes,
                               allow_nfo=translated_count > 0)
        message = "data: backfill metadata gaps"
        changed_meta = {}
        changed_media = {}
        for key in sorted(set(meta) | set(media)):
            meta_changes = meta.get(key) or {}
            media_sha = None
            media_changes = media.get(key) or {}
            if media_changes:
                media_repo = f"anifin-media-{key}"
                media_sha = RMS.stage_media_repo(media_repo, media_changes, message, outbox_dir)
                if media_sha:
                    changed_media[key] = media_sha
            if not meta_changes and not media_sha:
                continue
            rel = f"meta/{key}"
            base, sha = RMS.update_meta_repo(root, rel, meta_changes, message,
                                             outbox_dir, media_commit=media_sha)
            if sha:
                changed_meta[key] = sha

        conflicts = set()
        if changed_meta:
            if args.no_publish_outbox:
                raise RuntimeError("refusing to apply year changes with --no-publish-outbox")
            res = outbox.publish_outbox_merged(
                root, outbox_dir, "chore: publish source backfill outbox",
                protect_existing=True)
            conflicts = {name.rsplit("-", 1)[-1] for name in res["skipped_conflicts"]
                         if name.startswith("anifin-meta-")}
            if res["skipped_conflicts"]:
                print("outbox conflicts, deferring years:",
                      ",".join(sorted(res["skipped_conflicts"])), flush=True)
            if not res["published"] and not conflicts:
                raise RuntimeError("outbox publish failed; refusing to advance state")
            if conflicts and not args.skip_sources:
                _revert_years(work, args.state, args.report, prev_state, conflicts,
                              prev_provenance)
                RMS.git(work, "add", "-A")
                _meta2, _media2, root_changes, _nc = RMS.classify_changes(root, work)
                if (work / args.report).is_file():
                    _write_artifact(args.artifact_report,
                                    (work / args.report).read_text(encoding="utf-8"))

        for path, data in root_changes.items():
            if data is None:
                p = root / path
                if p.exists():
                    p.unlink()
            else:
                RMS.write_bytes(root / path, data)
        if root_changes:
            RMS.git(root, "add", "-A", "--", *sorted(root_changes))
            staged = subprocess.run(
                ["git", "-C", str(root), "diff", "--cached", "--quiet"]).returncode != 0
            if staged:
                RMS.git(root, "config", "user.name", "anifin-sync")
                RMS.git(root, "config", "user.email", "anifin-sync@users.noreply.github.com")
                RMS.git(root, "commit", "-q", "-m", message)
                root_sha = RMS.git(root, "rev-parse", "HEAD").strip()
                if args.no_push_root:
                    print("root committed (not pushed)", root_sha)
                else:
                    RMS.push_root_commit(root, root_changes, root_sha)
            else:
                print("no root changes")
        else:
            print("no root changes")
        if changed_meta:
            print("meta repos staged:", json.dumps(changed_meta, ensure_ascii=False))
        if changed_media:
            print("media repos staged:", json.dumps(changed_media, ensure_ascii=False))
        return 0
    finally:
        shutil.rmtree(work, ignore_errors=True)
        shutil.rmtree(outbox_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
