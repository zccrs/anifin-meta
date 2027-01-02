import base64
import gzip
import json
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

import bilibili_sources as BS
import source_backfill as SB
import source_limits as SL
import video_sources as VS

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import outbox  # noqa: E402
import run_source_backfill as RSB  # noqa: E402


def _work(wid, year, path, episodes=1):
    return {
        "id": wid, "title": f"作品{wid}", "year": str(year), "path": path,
        "seasons": [{"season": 1, "episodes": [{"ep": n} for n in range(1, episodes + 1)]}],
    }


def _make_root(temp, works, files=None):
    root = Path(temp)
    for rel, content in (files or {}).items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    (root / VS.CATALOG).write_bytes(
        gzip.compress(json.dumps({"count": len(works), "works": works}).encode()))
    return root


def _strm(path, season=1, ep=1):
    return f"{path}/Season {season:02d}/Show - S{season:02d}E{ep:02d}.strm"


def _sidecar(path, season=1, ep=1):
    return f"{path}/Season {season:02d}/Show - S{season:02d}E{ep:02d}.sources.json"


def _cand(source="nyaa", title="Show - 01 [1080p]", magnet="magnet:?xt=urn:btih:"
          + "a" * 40, score=500, **extra):
    out = {"source": source, "season": 1, "episode": 1, "release_title": title,
           "magnet": magnet, "infohash": "", "torrent_url": "", "size": 100,
           "score": score, "quality": {}}
    out.update(extra)
    return out


class CoverageAndStateTests(unittest.TestCase):
    def _setup(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [
            _work("w1", 2024, "动漫/2024年-冬季番/A", 2),
            _work("w2", 2024, "动漫/2024年-冬季番/B", 1),
            _work("w3", 2024, "动漫/2024年-冬季番/C", 0),
            _work("w4", 2024, "动漫/2024年-冬季番/D", 1),
            _work("w5", 2024, "动漫/2024年-冬季番/E", 1),
        ]
        files = {
            _strm("动漫/2024年-冬季番/A", 1, 1): "p",
            _strm("动漫/2024年-冬季番/A", 1, 2): "p",
            _strm("动漫/2024年-冬季番/D", 1, 1): "p",
            _strm("动漫/2024年-冬季番/E", 1, 1): "p",
            _strm("动漫/2024年-冬季番/E", 1, 1).replace(".strm", " v2.strm"): "p",
        }
        root = _make_root(temp.name, works, files)
        return root, works

    def test_full_coverage_resume_retry_and_digest(self):
        root, works = self._setup()
        mode = {"w4_fail": True}
        calls = []

        def fake(root_, work, targets, active, gate):
            calls.append(work["id"])
            if work["id"] == "w4" and mode["w4_fail"]:
                return {}, ["nyaa: HTTP 429"], {}
            if work["id"] == "w1":
                return {(1, 1): [_cand(title="Show - 01")],
                        (1, 2): [_cand(title="Show - 02")]}, [], {"nyaa": 2}
            return {}, [], {"nyaa": 0}

        now = 1_800_000_000.0
        report, state = SB.run(
            root, limit=1, now=now, apply=True, collect_fn=fake,
            sources=("nyaa",), workers=1)
        self.assertEqual(report["run"]["attempted"], 1)
        self.assertEqual(report["run"]["ok"], 1)
        self.assertEqual(report["run"]["added_candidates"], 2)
        self.assertEqual(report["run"]["files_created"], 2)
        self.assertTrue((root / _sidecar("动漫/2024年-冬季番/A", 1, 1)).is_file())
        self.assertEqual(state["works"]["w1"]["status"], "ok")
        self.assertNotIn("retry_queue", state)
        cov = report["cycle_coverage"]
        self.assertEqual(cov["total"], 5)
        self.assertEqual(cov["exempt"], 3)       # no_strm, no_episodes, ambiguous_strm
        self.assertEqual(cov["covered"], 1)
        self.assertEqual(cov["pending"], 1)
        self.assertEqual(cov["ratio"], round(4 / 5, 6))
        ok, _ = SB.verify_coverage(root, now=now)
        self.assertFalse(ok)

        report2, state2 = SB.run(
            root, limit=10, now=now + 1, apply=True, collect_fn=fake,
            sources=("nyaa",), workers=1)
        self.assertEqual(report2["run"]["partial"], 1)
        self.assertEqual(state2["works"]["w4"]["status"], "partial")
        self.assertEqual(state2["works"]["w4"]["attempts"], 1)
        self.assertEqual(len(report2["retry_queue"]), 1)
        self.assertEqual(calls.count("w4"), 1)

        # catalog_digest change mid-cycle must not reset the cycle.
        cycle_before = state2["cycle"]
        works.append(_work("w6", 2024, "动漫/2024年-冬季番/F", 1))
        (root / _strm("动漫/2024年-冬季番/F", 1, 1)).parent.mkdir(parents=True, exist_ok=True)
        (root / _strm("动漫/2024年-冬季番/F", 1, 1)).write_text("p", encoding="utf-8")
        (root / VS.CATALOG).write_bytes(
            gzip.compress(json.dumps({"count": len(works), "works": works}).encode()))
        report3, state3 = SB.run(
            root, limit=10, now=now + 2, apply=True, collect_fn=fake,
            sources=("nyaa",), workers=1)
        self.assertEqual(state3["cycle"], cycle_before)
        self.assertEqual(state3["works"]["w6"]["status"], "ok")
        self.assertEqual(state3["works"]["w4"]["status"], "partial")  # retry not due yet

        # Advance past the retry window; w4 succeeds and coverage reaches 100%.
        mode["w4_fail"] = False
        report4, state4 = SB.run(
            root, limit=10, now=now + 7201, apply=True, collect_fn=fake,
            sources=("nyaa",), workers=1)
        self.assertEqual(state4["works"]["w4"]["status"], "ok")
        cov4 = report4["cycle_coverage"]
        self.assertEqual(cov4["pending"], 0)
        self.assertEqual(cov4["blocked"], 0)
        self.assertEqual(cov4["ratio"], 1.0)
        ok, cov = SB.verify_coverage(root, now=now + 7201)
        self.assertTrue(ok)
        self.assertEqual(cov["totals"]["inspected"], cov["totals"]["total"])

    def test_dry_run_does_not_write(self):
        root, _works = self._setup()

        def fake(root_, work, targets, active, gate):
            return {(1, 1): [_cand()]}, [], {"nyaa": 1}

        report, _state = SB.run(root, limit=10, now=1000, apply=False,
                                collect_fn=fake, sources=("nyaa",), workers=1)
        self.assertEqual(report["run"]["added_candidates"], 2)
        self.assertFalse((root / _sidecar("动漫/2024年-冬季番/A", 1, 1)).exists())
        self.assertFalse((root / SB.STATE).exists())

    def test_blocked_after_max_attempts_and_skip_cooldown_does_not_burn_attempts(self):
        root, _works = self._setup()

        def fake_fail(root_, work, targets, active, gate):
            return {}, ["nyaa: HTTP 429"], {}

        now = 2_000_000_000.0
        state = None
        for i in range(6):
            _r, state = SB.run(root, limit=1, only_years=("2024",), now=now + i * 100000,
                               apply=True, collect_fn=fake_fail,
                               sources=("nyaa",), workers=1)
        # w1/w4 each got 3 attempts -> blocked.
        cov = SB.compute_coverage(SB.load_catalog(root), state, root=root)
        self.assertGreaterEqual(cov["totals"]["blocked"], 1)

        def fake_skip(root_, work, targets, active, gate):
            gate.record_fatal("nyaa")
            gate.record_fatal("nyaa")
            gate.record_fatal("nyaa")
            return {}, ["nyaa: skipped_dead_host"], {}

        root2, _ = self._setup()
        _r, st = SB.run(root2, limit=1, only_years=("2024",), now=now,
                        apply=True, collect_fn=fake_skip,
                        sources=("nyaa",), workers=1)
        self.assertEqual(st["works"]["w1"]["status"], "partial")
        self.assertEqual(st["works"]["w1"]["attempts"], 0)
        self.assertGreater(st["works"]["w1"]["next_retry_at"], now)

    def test_unvisited_works_not_starved_by_skip_only_retry(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [_work("a", 2024, "动漫/2024年-冬季番/A", 1),
                 _work("b", 2024, "动漫/2024年-冬季番/B", 1)]
        files = {_strm("动漫/2024年-冬季番/A", 1, 1): "p",
                 _strm("动漫/2024年-冬季番/B", 1, 1): "p"}
        root = _make_root(temp.name, works, files)
        calls = []

        def fake(root_, work, targets, active, gate):
            calls.append(work["id"])
            if work["id"] == "a":
                return {}, ["nyaa: skipped_dead_host"], {}
            return {}, [], {"nyaa": 0}

        now = 1_800_000_000.0
        _r, state = SB.run(root, limit=1, now=now, apply=True,
                           collect_fn=fake, sources=("nyaa",), workers=1)
        self.assertEqual(calls, ["a"])
        self.assertEqual(state["works"]["a"]["attempts"], 0)
        _r2, state2 = SB.run(root, limit=1, now=now + SB.SKIP_COOLDOWN_RETRY + 1,
                             apply=True, collect_fn=fake,
                             sources=("nyaa",), workers=1)
        self.assertEqual(calls, ["a", "b"])
        self.assertEqual(state2["works"]["b"]["status"], "ok")
        _r3, state3 = SB.run(root, limit=1, now=now + SB.SKIP_COOLDOWN_RETRY + 2,
                             apply=True, collect_fn=fake,
                             sources=("nyaa",), workers=1)
        self.assertEqual(calls, ["a", "b", "a"])
        self.assertEqual(state3["works"]["a"]["status"], "partial")

    def test_gap_priority_whole_season_then_episode_then_complete(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [
            _work("complete", 2020, "动漫/2020年-冬季番/A", 1),
            _work("partial", 2021, "动漫/2021年-冬季番/B", 2),
            _work("empty", 2022, "动漫/2022年-冬季番/C", 2),
            _work("whole", 2024, "动漫/2024年-冬季番/D", 2),
        ]
        files = {
            _strm("动漫/2020年-冬季番/A", 1, 1): "p",
            _strm("动漫/2021年-冬季番/B", 1, 1): "p",
            _strm("动漫/2021年-冬季番/B", 1, 2): "p",
            _strm("动漫/2022年-冬季番/C", 1, 1): "p",
            _strm("动漫/2022年-冬季番/C", 1, 2): "p",
            _strm("动漫/2024年-冬季番/D", 1, 1): "p",
            _strm("动漫/2024年-冬季番/D", 1, 2): "p",
            _sidecar("动漫/2020年-冬季番/A", 1, 1): json.dumps(
                {"schema": 1, "sources": [_cand()]}),
            _sidecar("动漫/2021年-冬季番/B", 1, 1): json.dumps(
                {"schema": 1, "sources": [_cand()]}),
            _sidecar("动漫/2022年-冬季番/C", 1, 1): json.dumps(
                {"schema": 1, "sources": []}),
            _sidecar("动漫/2022年-冬季番/C", 1, 2): json.dumps(
                {"schema": 1, "sources": []}),
        }
        root = _make_root(temp.name, works, files)
        calls = []

        def fake(root_, work, targets, active, gate):
            calls.append(work["id"])
            return {}, [], {"nyaa": 0}

        now = 1_800_000_000.0
        report, _state = SB.run(
            root, limit=1, now=now, apply=True, collect_fn=fake,
            sources=("nyaa",), workers=1)
        # Years are interleaved inside the whole-season tier: 2022 comes before
        # 2024, and both outrank the 2021 episode gap and 2020 complete work.
        self.assertEqual(calls, ["empty"])
        self.assertEqual(report["backlog"]["pending_by_gap"],
                         {"whole_season_zero": 2, "episode_gaps": 1,
                          "complete": 1})
        self.assertEqual([row["work_id"] for row in report["backlog"]["top_gaps"]],
                         ["whole", "empty", "partial"])

        SB.run(root, limit=1, now=now + 1, apply=True, collect_fn=fake,
               sources=("nyaa",), workers=1)
        SB.run(root, limit=1, now=now + 2, apply=True, collect_fn=fake,
               sources=("nyaa",), workers=1)
        SB.run(root, limit=1, now=now + 3, apply=True, collect_fn=fake,
               sources=("nyaa",), workers=1)
        self.assertEqual(calls, ["empty", "whole", "partial", "complete"])

    def test_only_work_ids_targets_specific_work(self):
        root, _works = self._setup()
        called = []

        def fake(root_, work, targets, active, gate):
            called.append(work["id"])
            return {}, [], {"nyaa": 0}

        report, _state = SB.run(
            root, limit=10, now=1_800_000_000.0, apply=False,
            collect_fn=fake, sources=("nyaa",), workers=1,
            only_work_ids=("w4",))
        self.assertEqual(called, ["w4"])
        # Backlog inventory is full-catalog, not limited to the targeted work.
        self.assertEqual(report["backlog"]["pending_by_gap"]["whole_season_zero"], 2)
        self.assertEqual(report["backlog"]["pending_by_gap"]["complete"], 0)

    def test_fair_year_order_advances_legacy_and_recent_tiers(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [
            _work("old_a", 2011, "动漫/2011年-冬季番/A", 1),
            _work("old_b", 2011, "动漫/2011年-冬季番/B", 1),
            _work("new_c", 2024, "动漫/2024年-冬季番/C", 1),
            _work("new_d", 2024, "动漫/2024年-冬季番/D", 1),
        ]
        files = {_strm(f"动漫/{y}年-{'冬季番'}/{name}", 1, 1): "p"
                 for y, name in ((2011, "A"), (2011, "B"), (2024, "C"), (2024, "D"))}
        root = _make_root(temp.name, works, files)
        called = []

        def fake(root_, work, targets, active, gate):
            called.append(work["id"])
            return {}, [], {"nyaa": 0}

        SB.run(root, limit=2, now=1_800_000_000.0, apply=False,
               collect_fn=fake, sources=("nyaa",), workers=1)
        self.assertEqual(len(called), 2)
        self.assertIn("old_a", called)
        self.assertIn("new_c", called)

    def test_max_minutes_stops_before_next_work(self):
        root, _works = self._setup()
        called = []
        clock = {"t": 0.0}

        def fake(root_, work, targets, active, gate):
            called.append(work["id"])
            clock["t"] += 100.0
            return {}, [], {"nyaa": 0}

        report, _state = SB.run(
            root, limit=10, max_minutes=1, now=1_700_000_000,
            apply=False, collect_fn=fake, sources=("nyaa",), workers=1,
            clock=lambda: clock["t"])
        self.assertEqual(called, ["w1"])
        self.assertEqual(report["run"]["attempted"], 1)
        self.assertEqual(report["run"]["not_started"], 1)
        self.assertEqual(report["run"]["selected"], 2)

    def test_max_minutes_bounds_parallel_submission(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [_work(f"p{i}", 2024, f"动漫/2024年-冬季番/P{i}", 1) for i in range(4)]
        files = {_strm(f"动漫/2024年-冬季番/P{i}", 1, 1): "p" for i in range(4)}
        root = _make_root(temp.name, works, files)
        called = []
        clock = {"t": 0.0}

        def fake(root_, work, targets, active, gate):
            called.append(work["id"])
            clock["t"] += 100.0
            return {}, [], {"nyaa": 0}

        report, _state = SB.run(
            root, limit=10, max_minutes=1, now=1_700_000_000,
            apply=False, collect_fn=fake, sources=("nyaa",), workers=2,
            clock=lambda: clock["t"])
        self.assertLessEqual(len(called), 2)
        self.assertGreaterEqual(report["run"]["not_started"], 2)
        self.assertEqual(report["run"]["attempted"], len(called))

    def test_cooldown_persists_across_runs(self):
        root, _works = self._setup()
        now = 2_100_000_000.0

        def fake_block(root_, work, targets, active, gate):
            gate.note_blocked("bilibili", BS.BILI_BLOCKED_COOLDOWN)
            return {}, ["bilibili: v_voucher"], {}

        _r, state = SB.run(root, limit=1, only_years=("2024",), now=now,
                           apply=True, collect_fn=fake_block,
                           sources=("bilibili",), workers=1)
        until = state["sources"]["bilibili"]["cooldown_until"]
        self.assertEqual(until, now + 1800)

        seen = {}

        def fake_check(root_, work, targets, active, gate):
            seen["dead"] = gate.is_dead("bilibili")
            seen["reason"] = gate.skip_reason("bilibili")
            return {}, [], {}

        SB.run(root, limit=1, only_years=("2024",), now=now + 10,
               apply=False, collect_fn=fake_check, sources=("bilibili",),
               workers=1)
        self.assertTrue(seen["dead"])
        self.assertEqual(seen["reason"], "skipped_cooldown")


    def test_legacy_state_json_loads_and_resumes(self):
        root, _works = self._setup()
        state_path = root / SB.STATE
        state_path.parent.mkdir(parents=True, exist_ok=True)
        legacy = {
            "schema": 1,
            "cycle": "2026-12",
            "cycle_started_at": "2026-12-01T00:00:00Z",
            "catalog_digest": "sha256:legacy",
            "updated_at": "2026-12-31T00:00:00Z",
            "sources": {
                "nyaa": {"enabled": True},
                "bilibili": {"enabled": True, "cooldown_until": 1_900_000_000.0},
            },
            "works": {
                "w1": {"cycle": "2026-12", "status": "ok", "year": "2024",
                       "title": "作品w1", "path": "动漫/2024年-冬季番/A",
                       "attempts": 1, "next_retry_at": 0, "added": 2,
                       "files_written": 2, "source_errors": [],
                       "last_checked_at": "2026-12-30T00:00:00Z",
                       "legacy_note": "keep"},
                "w4": {"cycle": "2026-12", "status": "partial", "year": "2024",
                       "title": "作品w4", "path": "动漫/2024年-冬季番/D",
                       "attempts": 1, "next_retry_at": 0, "added": 0,
                       "files_written": 0, "source_errors": ["nyaa: HTTP 429"],
                       "last_checked_at": "2026-12-30T00:00:00Z"},
            },
        }
        state_path.write_text(json.dumps(legacy), encoding="utf-8")
        now = 1_800_000_000.0
        called = []

        def fake(root_, work, targets, active, gate):
            called.append(work["id"])
            return {}, [], {"nyaa": 0}

        report, state = SB.run(root, limit=1, only_years=("2024",), now=now,
                               apply=True, collect_fn=fake,
                               sources=("nyaa",), workers=1)
        self.assertEqual(called, ["w4"])
        self.assertEqual(state["works"]["w1"]["status"], "ok")
        self.assertEqual(state["works"]["w1"]["legacy_note"], "keep")
        self.assertEqual(state["works"]["w4"]["status"], "ok")
        self.assertEqual(state["cycle"], "2026-12")
        self.assertEqual(report["cycle"], "2026-12")
        self.assertEqual(state["sources"]["bilibili"]["cooldown_until"],
                         1_900_000_000.0)


class MergeTests(unittest.TestCase):
    def test_append_only_preserves_order_default_and_unknown_fields(self):
        work = _work("w1", 2024, "动漫/2024年-冬季番/A")
        old_a = _cand(source="dmhy", title="Old A", score=100,
                      magnet="magnet:?xt=urn:btih:" + "1" * 40)
        old_b = _cand(source="dmhy", title="Old B", score=50,
                      magnet="magnet:?xt=urn:btih:" + "2" * 40)
        existing = {
            "schema": 1, "work_id": "w1", "title": "作品w1", "year": "2024",
            "path": work["path"], "season": 1, "episode": 1, "default_index": 0,
            "custom": {"keep": True},
            "provenance": {"source": "public-rss", "sites": ["dmhy"]},
            "sources": [old_a, old_b],
        }
        new = [
            _cand(source="nyaa", title="New C", score=900,
                  magnet="magnet:?xt=urn:btih:" + "3" * 40),
            _cand(source="dmhy", title="New D", score=200,
                  magnet="magnet:?xt=urn:btih:" + "4" * 40),
            # Duplicate by identity (same source/title/url).
            dict(old_a),
            # Duplicate by same-source normalized infohash (base32 vs hex).
            _cand(source="dmhy", title="Old B alternate", score=999,
                  magnet="magnet:?xt=urn:btih:"
                  + base64.b32encode(bytes.fromhex("2" * 40)).decode()),
        ]
        doc, added = SB.merge_missing_sources(existing, work, 1, 1, new)
        self.assertEqual(added, 2)
        self.assertEqual([c["release_title"] for c in doc["sources"]],
                         ["Old A", "Old B", "New C", "New D"])
        self.assertEqual(doc["default_index"], 0)
        self.assertEqual(doc["custom"], {"keep": True})
        self.assertEqual(doc["provenance"]["sites"], ["dmhy", "nyaa"])
        again, added2 = SB.merge_missing_sources(doc, work, 1, 1, new)
        self.assertIsNone(again)
        self.assertEqual(added2, 0)

    def test_missing_sidecar_created_sorted_and_bili_deduped(self):
        work = _work("w1", 2024, "动漫/2024年-冬季番/A")
        b1 = _cand(source="bilibili", title="Bili 1", score=500,
                   magnet="", page_url="https://www.bilibili.com/video/BV1",
                   direct=True, bili_ep={"bvid": "BV1"})
        b2 = _cand(source="bilibili", title="Bili 1 alt", score=900,
                   magnet="", page_url="https://www.bilibili.com/video/BV1",
                   direct=True, bili_ep={"bvid": "BV1"})
        low = _cand(source="nyaa", title="Low", score=100,
                    magnet="magnet:?xt=urn:btih:" + "5" * 40)
        doc, added = SB.merge_missing_sources(None, work, 1, 1, [low, b1, b2])
        self.assertEqual(added, 2)
        self.assertEqual([c["release_title"] for c in doc["sources"]],
                         ["Bili 1 alt", "Low"])
        self.assertEqual(doc["schema"], 1)
        self.assertIn("license", doc)
        self.assertEqual(doc["provenance"]["source"], "public-rss")


class GateTests(unittest.TestCase):
    def _gate(self, **kwargs):
        clock = {"t": 0.0}
        sleeps = []

        def sleep(sec):
            sleeps.append(sec)
            clock["t"] += sec

        params = dict(
            min_intervals={"nyaa": 2.0}, jitter=0.0, max_retries=2,
            backoff=(5.0, 15.0), now_fn=lambda: 1000.0 + clock["t"],
            clock=lambda: clock["t"], sleep=sleep,
        )
        params.update(kwargs)
        return SL.RequestGate(**params), clock, sleeps

    def test_per_source_interval_and_retry_after(self):
        gate, clock, sleeps = self._gate()
        calls = []

        class Resp:
            def __init__(self, data=b"ok"):
                self.data = data

            def read(self, n=-1):
                return self.data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def fake_open(req, timeout=0):
            calls.append(req.full_url)
            return Resp()

        with mock.patch("urllib.request.urlopen", fake_open):
            gate.fetch("nyaa", "https://nyaa.si/a")
            gate.fetch("nyaa", "https://nyaa.si/b")
        self.assertAlmostEqual(sleeps[0], 2.0)
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["nyaa"]["requests"], 2)
        self.assertEqual(stats["nyaa"]["ok"], 2)

        gate2, clock2, sleeps2 = self._gate()
        attempts = {"n": 0}

        def limited(req, timeout=0):
            attempts["n"] += 1
            raise urllib.error.HTTPError(req.full_url, 429, "Too Many",
                                         {"Retry-After": "3"}, None)

        with mock.patch("urllib.request.urlopen", limited):
            with self.assertRaises(SL.SourceError) as ctx:
                gate2.fetch("nyaa", "https://nyaa.si/x")
        self.assertEqual(ctx.exception.status, 429)
        self.assertEqual(attempts["n"], 3)
        self.assertIn(3.0, sleeps2)
        self.assertTrue(gate2.is_dead("nyaa"))
        self.assertEqual(gate2.skip_reason("nyaa"), "skipped_cooldown")
        op = mock.Mock(side_effect=limited)
        with mock.patch("urllib.request.urlopen", op):
            with self.assertRaises(SL.SourceError):
                gate2.fetch("nyaa", "https://nyaa.si/y")
            op.assert_not_called()

    def test_default_bilibili_pacing_and_no_run_budget(self):
        self.assertEqual(SL.DEFAULT_MIN_INTERVALS["bilibili"], 20.0)
        self.assertEqual(SL.DEFAULT_MIN_INTERVALS["nyaa"], 2.0)
        self.assertEqual(SL.DEFAULT_MIN_INTERVALS["anime_garden"], 1.5)
        self.assertFalse(hasattr(SL, "DEFAULT_RUN_BUDGETS"))
        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0.2)
        self.assertEqual(gate.min_intervals["bilibili"], 0.0)
        # 20s interval + 20% jitter = at most 226 requests per 90-min run.
        per_run = int(90 * 60 / (20.0 * 1.2)) + 1
        self.assertGreaterEqual(per_run, 225)
        # 12 runs/day * 90-day cycle capacity covers the current 7,400 target
        # works at worst-case ~30 Bilibili requests each.
        self.assertGreaterEqual(
            per_run * 12 * (SB.CYCLE_MAX_AGE / 86400), 7400 * 30)

    def test_http_412_triggers_blocked_cooldown(self):
        gate, _clock, _sleeps = self._gate()

        def precondition_failed(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 412, "Precondition Failed", {}, None)

        with mock.patch("urllib.request.urlopen", precondition_failed):
            with self.assertRaises(SL.SourceError) as ctx:
                gate.fetch("bilibili", "https://api.bilibili.com/x")
        self.assertEqual(ctx.exception.status, 412)
        self.assertTrue(ctx.exception.blocked)
        self.assertTrue(gate.is_dead("bilibili"))
        self.assertEqual(gate.skip_reason("bilibili"), "skipped_cooldown")

    def test_blocked_and_circuit_breaker(self):
        gate, _clock, _sleeps = self._gate()

        def forbidden(req, timeout=0):
            raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

        with mock.patch("urllib.request.urlopen", forbidden):
            with self.assertRaises(SL.SourceError):
                gate.fetch("dmhy", "https://www.dmhy.org/x")
        self.assertTrue(gate.is_dead("dmhy"))
        self.assertEqual(gate.skip_reason("dmhy"), "skipped_cooldown")

        gate2, _c, _s = self._gate(dead_threshold=2)
        gate2.record_fatal("nyaa")
        self.assertFalse(gate2.is_dead("nyaa"))
        gate2.record_fatal("nyaa")
        self.assertTrue(gate2.is_dead("nyaa"))
        self.assertEqual(gate2.skip_reason("nyaa"), "skipped_dead_host")


class ErrorContractTests(unittest.TestCase):
    def test_frieren_mini_alias_and_aggregate_page_mapping(self):
        work = {"title": "葬送的芙莉莲 ～●●的魔法～2期",
                "originaltitle": "葬送のフリーレン ～●●の魔法～2期",
                "season_number": 2, "plot": "ミニアニメ", "episodes": 11}
        aliases = BS._query_aliases(work)
        self.assertTrue(any("迷你动画" in value for value in aliases))
        self.assertFalse(BS._spinoff_conflict("葬送的芙莉莲 迷你动画合集 2期", aliases))
        self.assertTrue(BS._title_base_matches(
            "葬送的芙莉莲 迷你动画合集 2期", aliases))
        self.assertEqual(BS._page_episode_number(12, 2, 11, 22), 1)
        self.assertEqual(BS._page_episode_number(22, 2, 11, 22), 11)
        self.assertIsNone(BS._page_episode_number(5, 2, 11, 22))

    def test_collect_work_expands_frieren_ugc_pages_p12_to_p22(self):
        work = {"title": "葬送的芙莉莲 ～●●的魔法～2期",
                "originaltitle": "葬送のフリーレン ～●●の魔法～2期",
                "season_number": 2, "plot": "ミニアニメ", "episodes": 11,
                "seasons": [{"season": 2,
                             "episodes": [{"ep": n} for n in range(1, 12)]}]}
        video = {"bvid": "BV1XrCjzhEfY",
                 "title": "葬送的芙莉莲 迷你动画合集 2期",
                 "duration": 300, "play": 1000, "author": "uploader"}
        pages = [{"page": n, "part": f"第{n}集", "duration": 300}
                 for n in range(1, 23)]
        with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                mock.patch.object(BS, "search_videos", return_value=[video]), \
                mock.patch.object(BS, "_video_pages", return_value=pages):
            found, errors = BS.collect_for_work(
                work, wanted={(2, n) for n in range(1, 12)})
        self.assertEqual(errors, [])
        self.assertEqual(set(found), {(2, n) for n in range(1, 12)})
        self.assertTrue(all(c["bili_ep"]["page"] == ep + 11
                            for (sn, ep), rows in found.items()
                            for c in rows if sn == 2))

    def test_bilibili_multipage_maps_frieren_special_season_zero(self):
        work = {
            "id": "4c1ad4c4b15e", "title": "葬送的芙莉莲 ～●●的魔法～",
            "plot": "オリジナルシナリオによるミニアニメ", "season_number": 0,
            "seasons": [{"season": 0,
                         "episodes": [{"ep": n} for n in range(1, 12)]}],
        }
        video = {"bvid": "BV1XrCjzhEfY",
                 "title": "《葬送的芙莉莲》迷你动画「●●の魔法」",
                 "duration": 70, "author": "u", "play": 100}
        pages = [{"page": n, "duration": 55 if n == 11 else 70,
                  "part": f"第{n}回：x"} for n in range(1, 25)]
        with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                mock.patch.object(BS, "search_videos", return_value=[video]), \
                mock.patch.object(BS, "_video_pages", return_value=pages):
            found, errors = BS.collect_for_work(
                work, wanted={(0, n) for n in range(1, 12)})
        self.assertEqual(errors, [])
        self.assertEqual(set(found), {(0, n) for n in range(1, 12)})
        cand = found[(0, 1)][0]
        self.assertEqual(cand["page_url"],
                         "https://www.bilibili.com/video/BV1XrCjzhEfY/?p=1")
        self.assertEqual(cand["bili_ep"]["page"], 1)
        self.assertEqual(found[(0, 11)][0]["bili_ep"]["page"], 11)
        self.assertTrue(any("迷你动画" in value for value in BS._query_aliases(work)))

    def test_bilibili_multipage_maps_second_season_pages(self):
        work = {
            "id": "4c030d8d3eab", "title": "葬送的芙莉莲 ～●●的魔法～2期",
            "plot": "ミニアニメ", "season_number": 2,
            "seasons": [{"season": 2,
                         "episodes": [{"ep": n} for n in range(1, 12)]}],
        }
        video = {"bvid": "BV1XrCjzhEfY",
                 "title": "《葬送的芙莉莲》迷你动画「●●の魔法」",
                 "duration": 90, "author": "u", "play": 100}
        pages = [{"page": n, "duration": 90, "part": f"第{n}回"} for n in range(1, 25)]
        with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                mock.patch.object(BS, "search_videos", return_value=[video]), \
                mock.patch.object(BS, "_video_pages", return_value=pages):
            found, errors = BS.collect_for_work(
                work, wanted={(2, n) for n in range(1, 12)})
        self.assertEqual(errors, [])
        self.assertEqual(set(found), {(2, n) for n in range(1, 12)})
        self.assertEqual(found[(2, 1)][0]["bili_ep"]["page"], 12)
        self.assertEqual(found[(2, 11)][0]["bili_ep"]["page"], 22)

    def test_bilibili_multipage_skips_non_episode_pages_without_shifting(self):
        work = {
            "id": "w", "title": "测试动画 ～迷你～", "plot": "ミニアニメ",
            "seasons": [{"season": 1,
                         "episodes": [{"ep": n} for n in range(1, 12)]}],
        }
        video = {"bvid": "BV1XrCjzhEfY",
                 "title": "测试动画 迷你动画合集",
                 "duration": 70, "author": "u", "play": 100}
        pages = [{"page": 1, "duration": 30, "part": "PV"}] + [
            {"page": n + 1, "duration": 70, "part": f"第{n}回"}
            for n in range(1, 12)]
        with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                mock.patch.object(BS, "search_videos", return_value=[video]), \
                mock.patch.object(BS, "_video_pages", return_value=pages):
            found, errors = BS.collect_for_work(
                work, wanted={(1, n) for n in range(1, 12)})
        self.assertEqual(errors, [])
        self.assertEqual(set(found), {(1, n) for n in range(1, 12)})
        for ep in range(1, 12):
            cand = found[(1, ep)][0]
            self.assertEqual(cand["episode"], ep)
            self.assertEqual(cand["bili_ep"]["page"], ep + 1)
            self.assertEqual(cand["release_title"],
                             f"测试动画 ～迷你～ 第{ep}集（合集 P{ep + 1}）")
        # A page whose part carries a non-episode marker must be rejected even
        # when it also contains an episode number.
        pages[1]["part"] = "第1回 预告"
        with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                mock.patch.object(BS, "search_videos", return_value=[video]), \
                mock.patch.object(BS, "_video_pages", return_value=pages):
            found2, _errors = BS.collect_for_work(work, wanted={(1, 1)})
        self.assertEqual(found2, {})

    def test_bilibili_rejects_filtered_ugc_titles_and_bad_page_code(self):
        work = {
            "id": "w", "title": "测试动画", "plot": "ミニアニメ",
            "seasons": [{"season": 1,
                         "episodes": [{"ep": n} for n in range(1, 13)]}],
        }
        pages = [{"page": n, "duration": 70, "part": f"第{n}话"}
                 for n in range(1, 13)]
        for bad in ("测试动画 切片合集", "测试动画 解说", "测试动画 全集",
                    "测试动画 PV合集", "测试动画 MAD"):
            video = {"bvid": "BV1XrCjzhEfY", "title": bad,
                     "duration": 70, "author": "u", "play": 1}
            with mock.patch.object(BS, "search_bangumi", return_value=[]), \
                    mock.patch.object(BS, "search_videos", return_value=[video]), \
                    mock.patch.object(BS, "_video_pages", return_value=pages):
                found, _errors = BS.collect_for_work(
                    work, wanted={(1, n) for n in range(1, 13)})
            self.assertEqual(found, {}, bad)

        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0)
        BS.set_gate(gate)
        try:
            with mock.patch.object(BS, "_get_json",
                                   return_value={"code": -412, "data": {}}):
                with self.assertRaises(RuntimeError):
                    BS._video_pages("BV1XrCjzhEfY")
            self.assertTrue(gate.is_dead("bilibili"))
        finally:
            BS.set_gate(None)

    def test_bilibili_page_mapping_uses_catalog_season_counts(self):
        work = {
            "id": "w", "title": "测试动画", "plot": "ミニアニメ",
            "seasons": [
                {"season": 1, "episodes": [{"ep": n} for n in range(1, 13)]},
                {"season": 2, "episodes": [{"ep": n} for n in range(1, 11)]},
            ],
        }
        self.assertEqual(BS._page_episode_number(13, 2, 1, 22, work=work), 1)
        self.assertEqual(BS._page_episode_number(14, 2, 1, 22, work=work), 2)
        self.assertEqual(BS._page_episode_number(22, 2, 1, 22, work=work), 10)
        self.assertIsNone(BS._page_episode_number(12, 2, 1, 22, work=work))
        # A non-mini short-anime work must not get a mini alias that defeats
        # the spin-off conflict guard.
        self.assertFalse(any("迷你动画" in value for value in BS._query_aliases({
            "title": "罗小黑战记", "plot": "日常", "genres": ["泡面番"]})))

    def _mini_work(self, root):
        path = "动漫/2024年-冬季番/Example Show 第二季 (2024)"
        folder = Path(root) / path / "Season 01"
        folder.mkdir(parents=True)
        (folder / "Example Show - S01E01.nfo").write_text("<episode/>")
        return {"id": "abc", "title": "Example Show 第二季", "path": path,
                "year": "2024", "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}

    def test_anime_garden_and_anibt_record_errors(self):
        errs = []
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            items = VS._anime_garden_items("123", errors=errs)
        self.assertEqual(items, [])
        self.assertTrue(any("anime_garden" in e and "TimeoutError" in e for e in errs))
        errs2 = []
        with mock.patch("urllib.request.urlopen", side_effect=TimeoutError()):
            items = VS._anibt_items("123", errors=errs2)
        self.assertEqual(items, [])
        self.assertTrue(any("anibt" in e and "TimeoutError" in e for e in errs2))
        errs3 = []
        not_found = urllib.error.HTTPError(
            "https://anibt.net/api/anime/groups?bgmId=123", 404, "Not Found",
            {}, None)
        with mock.patch("urllib.request.urlopen", side_effect=not_found):
            items = VS._anibt_items("123", errors=errs3)
        self.assertEqual(items, [])
        self.assertEqual(errs3, [])

    def test_mikan_records_errors_instead_of_silent_empty(self):
        errs = []
        with mock.patch.object(VS, "_mikan_html_items", side_effect=TimeoutError()):
            items = VS._mikan_bangumi_items(["测试"], "2024", errors=errs)
        self.assertEqual(items, [])
        self.assertTrue(any("mikan_cn" in e and "TimeoutError" in e for e in errs))

    def test_collect_work_keeps_http_status_and_marks_fatal(self):
        with tempfile.TemporaryDirectory() as temp:
            work = self._mini_work(temp)
            health = VS.SiteHealth(threshold=1)

            def limited(site, title):
                raise urllib.error.HTTPError("https://nyaa.si/x", 429, "Too Many",
                                             {}, None)

            found, errors = VS.collect_work(
                Path(temp), work, {(1, 1): "e"}, limited,
                site_health=health, sites=["nyaa"])
        self.assertEqual(found, {})
        self.assertEqual(errors, ["nyaa: HTTP 429"])
        self.assertIn("nyaa", health.dead)

    def test_mikan_mirror_fallback_success_is_not_partial(self):
        page = ('<a class="subgroup-name" data-anchor="#1">G</a><h2 id="1"></h2>'
                '<tbody><tr>'
                '<a class="magnet-link-wrap">[G] Show - 01 [1080p]</a>'
                '<span>2024/01/01</span>'
                '<button data-clipboard-text="magnet:?xt=urn:btih:aaa"></button>'
                '</tr></tbody>')

        class Resp:
            def read(self):
                return page.encode()

        def fake_html(base, query):
            if "mikanani.me" in base:
                raise TimeoutError()
            if query == "Show":
                return '<a href="/Home/Bangumi/1">Show</a>'
            return page

        errs = []
        with mock.patch.object(VS, "_mikan_html_items", side_effect=fake_html), \
             mock.patch.object(VS, "_pick_mikan_entry", return_value={
                 "id": "1", "title": "Show", "href": "/Home/Bangumi/1"}), \
             mock.patch("urllib.request.urlopen", return_value=Resp()):
            items = VS._mikan_bangumi_items(["Show"], "2024", errors=errs)
        self.assertTrue(items)
        self.assertEqual(errs, [])

        # And collect_work must not count the failed mirror as a fatal site error.
        with tempfile.TemporaryDirectory() as temp:
            work = self._mini_work(temp)
            work["title"] = "Show"
            health = VS.SiteHealth(threshold=1)
            with mock.patch.object(VS, "_mikan_html_items", side_effect=fake_html), \
                 mock.patch.object(VS, "_pick_mikan_entry", return_value={
                     "id": "1", "title": "Show", "href": "/Home/Bangumi/1"}), \
                 mock.patch("urllib.request.urlopen", return_value=Resp()):
                found, errors = VS.collect_work(
                    Path(temp), work, {(1, 1): "e"}, VS.search,
                    site_health=health, sites=["mikan_cn"])
        self.assertTrue(found)
        self.assertEqual(errors, [])
        self.assertEqual(health.dead, set())

    def test_bilibili_gate_restored_after_collect(self):
        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0,
                              now_fn=lambda: 1000.0)
        seen = {}

        def fake_collect(work, aliases=None, wanted=None, cookies=None,
                         quality_fn=None, log=None):
            seen["gate"] = BS.get_gate()
            return {}, []

        BS.set_gate(None)
        with mock.patch.object(BS, "_collect_for_work", side_effect=fake_collect):
            BS.collect_for_work({}, gate=gate)
        self.assertIs(seen["gate"], gate)
        self.assertIsNone(BS.get_gate())

    def test_bilibili_gate_short_circuits_voucher_and_sets_cooldown(self):
        gate = SL.RequestGate(
            min_intervals={"bilibili": 0}, jitter=0, now_fn=lambda: 1000.0)
        BS.set_gate(gate)
        try:
            with mock.patch.object(BS, "_wbi_key", return_value="k"), \
                 mock.patch.object(BS, "_get_json",
                                   return_value={"code": 0, "data": {"v_voucher": "x"}}):
                with self.assertRaises(RuntimeError):
                    BS._search_result("ck", "video", "作品", page=1)
            self.assertTrue(gate.is_dead("bilibili"))
            self.assertEqual(gate.skip_reason("bilibili"), "skipped_cooldown")
            self.assertEqual(gate.cooldown_until("bilibili"),
                             1000.0 + BS.BILI_BLOCKED_COOLDOWN)
            self.assertEqual(BS.BILI_BLOCKED_COOLDOWN, 1800)
        finally:
            BS.set_gate(None)

    def test_bilibili_skips_collect_when_cooling(self):
        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0,
                              now_fn=lambda: 1000.0)
        gate.note_blocked("bilibili", BS.BILI_BLOCKED_COOLDOWN)
        self.assertEqual(gate.skip_reason("bilibili"), "skipped_cooldown")
        found, errors = BS.collect_for_work(
            {"id": "w", "title": "作品", "seasons": [{"season": 1,
             "episodes": [{"ep": 1}]}]},
            aliases=["作品"], wanted={(1, 1)}, gate=gate)
        self.assertEqual(found, {})
        self.assertEqual(errors, ["bilibili: skipped_cooldown"])
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["bilibili"]["skipped_cooldown"], 1)

    def test_bilibili_work_over_20_requests_completes_without_budget(self):
        clock = {"t": 0.0}

        def sleep(sec):
            clock["t"] += sec

        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0,
                              clock=lambda: clock["t"], sleep=sleep,
                              now_fn=lambda: 1000.0)
        calls = []

        def fake_season(cookies, titles, declared, work_seasons=None,
                        errors=None):
            for _ in range(25):
                calls.append(gate.request("bilibili", lambda: "ok"))
            return []

        work = {"id": "w", "title": "作品",
                "seasons": [{"season": 1, "episodes": [{"ep": 1}]}]}
        with mock.patch.object(BS, "_season_candidates",
                               side_effect=fake_season), \
             mock.patch.object(BS, "search_videos", return_value=[]):
            found, errors = BS.collect_for_work(
                work, aliases=["作品"], wanted={(1, 1)}, gate=gate)
        self.assertEqual(len(calls), 25)
        self.assertEqual(found, {})
        self.assertEqual(errors, [])
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["bilibili"]["requests"], 25)
        # A second work is not blocked either: max-minutes is the only cutoff.
        with mock.patch.object(BS, "_season_candidates",
                               side_effect=fake_season), \
             mock.patch.object(BS, "search_videos", return_value=[]):
            found2, errors2 = BS.collect_for_work(
                work, aliases=["作品"], wanted={(1, 1)}, gate=gate)
        self.assertEqual(len(calls), 50)
        self.assertEqual(errors2, [])
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["bilibili"]["requests"], 50)

    def test_get_json_preserves_skip_marker(self):
        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0,
                              now_fn=lambda: 1000.0)
        BS.set_gate(gate)
        try:
            with mock.patch.object(
                    gate, "fetch",
                    side_effect=SL.SourceError(
                        "bilibili", "skipped_cooldown", fatal=False)):
                with self.assertRaises(RuntimeError) as ctx:
                    BS._get_json(BS.SEASON + "?season_id=1", "")
            self.assertEqual(str(ctx.exception), "skipped_cooldown")
        finally:
            BS.set_gate(None)

    def test_video_sources_skip_does_not_record_fatal(self):
        with tempfile.TemporaryDirectory() as temp:
            work = self._mini_work(temp)
            work["title"] = "Show"
            health = VS.SiteHealth(threshold=1)

            def skipped(site, title):
                raise SL.SourceError(site, "skipped_cooldown", fatal=False)

            found, errors = VS.collect_work(
                Path(temp), work, {(1, 1): "e"}, skipped,
                site_health=health, sites=["nyaa"])
            self.assertEqual(found, {})
            self.assertEqual(errors, ["nyaa: skipped_cooldown"])
            self.assertEqual(health._fatal, {})
            self.assertEqual(health.dead, set())

            # Special (mikan) branch: skip-only site_errors are not fatal.
            errs = []

            def fake_mikan(aliases, year, errors=None, gate=None):
                if errors is not None:
                    errors.append("mikan_cn: skipped_cooldown")
                return []

            with mock.patch.object(VS, "_mikan_bangumi_items",
                                   side_effect=fake_mikan):
                found2, errors2 = VS.collect_work(
                    Path(temp), work, {(1, 1): "e"}, VS.search,
                    site_health=health, sites=["mikan_cn"])
            self.assertEqual(found2, {})
            self.assertIn("mikan_cn: skipped_cooldown", errors2)
            self.assertEqual(health._fatal, {})
            self.assertEqual(health.dead, set())

            # Bilibili skip must not clear an existing fatal count.
            health2 = VS.SiteHealth(threshold=5)
            health2.record_fatal("bilibili")
            found3, errors3 = VS.collect_work(
                Path(temp), work, {(1, 1): "e"},
                bilibili_fn=lambda *a: ({}, ["bilibili: skipped_cooldown"]),
                site_health=health2, sites=["bilibili"])
            self.assertEqual(found3, {})
            self.assertEqual(errors3, ["bilibili: skipped_cooldown"])
            self.assertEqual(health2._fatal.get("bilibili"), 1)

    def test_top_level_skip_is_counted_in_gate_stats(self):
        gate = SL.RequestGate(min_intervals={"nyaa": 0}, jitter=0,
                              cooldowns={"nyaa": 2000.0},
                              now_fn=lambda: 1000.0)
        with tempfile.TemporaryDirectory() as temp:
            work = self._mini_work(temp)
            work["title"] = "Show"
            calls = []

            def never(site, title):
                calls.append((site, title))
                return []

            found, errors = VS.collect_work(
                Path(temp), work, {(1, 1): "e"}, never,
                site_health=gate, sites=["nyaa"])
        self.assertEqual(found, {})
        self.assertEqual(calls, [])
        self.assertEqual(errors, ["nyaa: skipped_cooldown"])
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["nyaa"]["skipped_cooldown"], 1)
        self.assertEqual(stats["nyaa"]["requests"], 0)

    def test_top_level_dead_skip_is_counted(self):
        gate = SL.RequestGate(min_intervals={"nyaa": 0}, jitter=0,
                              now_fn=lambda: 1000.0)
        gate.record_fatal("nyaa")
        gate.record_fatal("nyaa")
        gate.record_fatal("nyaa")
        self.assertEqual(gate.skip_reason("nyaa"), "skipped_dead_host")
        with tempfile.TemporaryDirectory() as temp:
            work = self._mini_work(temp)
            work["title"] = "Show"
            calls = []

            def never(site, title):
                calls.append((site, title))
                return []

            found, errors = VS.collect_work(
                Path(temp), work, {(1, 1): "e"}, never,
                site_health=gate, sites=["nyaa"])
        self.assertEqual(found, {})
        self.assertEqual(calls, [])
        self.assertEqual(errors, ["nyaa: skipped_dead_host"])
        stats, _cooldowns = gate.snapshot()
        self.assertEqual(stats["nyaa"]["skipped_dead"], 1)
        self.assertEqual(stats["nyaa"]["requests"], 0)

    def test_end_to_end_report_counts_skipped_cooldown(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        works = [
            _work("w1", 2024, "动漫/2024年-冬季番/A", 1),
            _work("w2", 2024, "动漫/2024年-冬季番/B", 1),
        ]
        files = {
            _strm("动漫/2024年-冬季番/A", 1, 1): "p",
            _strm("动漫/2024年-冬季番/B", 1, 1): "p",
        }
        root = _make_root(temp.name, works, files)
        gate = SL.RequestGate(min_intervals={"bilibili": 0}, jitter=0,
                              cooldowns={"bilibili": 1_700_001_800.0},
                              now_fn=lambda: 1_700_000_000.0)

        def fake(root_, work, targets, active, g):
            if g.is_dead("bilibili"):
                reason = g.skip_reason("bilibili") or "skipped_dead_host"
                g.note_skip("bilibili", reason)
                return {}, [f"bilibili: {reason}"], {}
            return {}, [], {"bilibili": 1}

        report, state = SB.run(
            root, limit=2, only_years=("2024",), now=1_700_000_000.0,
            apply=True, collect_fn=fake, sources=("bilibili",), workers=1,
            gate=gate)
        self.assertEqual(report["run"]["deferred_cooldown"], 2)
        self.assertEqual(report["run"]["partial"], 2)
        self.assertEqual(report["run"]["attempted"], 2)
        self.assertEqual(state["works"]["w1"]["status"], "partial")
        self.assertEqual(state["works"]["w1"]["attempts"], 0)
        bili = report["sources"]["bilibili"]
        self.assertEqual(bili["requests"], 0)
        self.assertEqual(bili["skipped_cooldown"], 2)
        self.assertEqual(bili["cooldown_until"], "2023-11-14T22:43:20Z")


class OutboxMergeTests(unittest.TestCase):
    def test_merged_publish_preserves_existing_and_reports_conflict(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            bare = base / "remote.git"
            root = base / "root"
            subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
            subprocess.run(["git", "init", "-q", "-b", "master", str(root)], check=True)
            for key, value in (("user.name", "t"), ("user.email", "t@example.com")):
                subprocess.run(["git", "-C", str(root), "config", key, value], check=True)
            (root / "README").write_text("x")
            subprocess.run(["git", "-C", str(root), "add", "README"], check=True)
            subprocess.run(["git", "-C", str(root), "commit", "-q", "-m", "init"], check=True)
            subprocess.run(["git", "-C", str(root), "remote", "add", "origin", str(bare)], check=True)
            subprocess.run(["git", "-C", str(root), "push", "-q", "origin", "master"], check=True)

            first = base / "out1"
            first.mkdir()
            (first / "anifin-meta-2021.bundle").write_bytes(b"old-2021")
            self.assertTrue(outbox.publish_outbox(root, first, "first"))

            second = base / "out2"
            second.mkdir()
            (second / "anifin-meta-2021.bundle").write_bytes(b"new-2021")
            (second / "anifin-meta-2022.bundle").write_bytes(b"new-2022")
            res = outbox.publish_outbox_merged(root, second, "second",
                                               protect_existing=True)
            self.assertEqual(res["skipped_conflicts"], ["anifin-meta-2021"])
            self.assertEqual(res["published_repos"], ["anifin-meta-2022"])
            self.assertTrue(res["published"])
            self.assertEqual(outbox.pending_meta_years(root), {"2021", "2022"})
            files = subprocess.check_output(
                ["git", "-C", str(root), "ls-tree", "-r", "--name-only",
                 "origin/sync-outbox"], text=True).splitlines()
            self.assertIn("outbox/anifin-meta-2021.bundle", files)
            self.assertIn("outbox/anifin-meta-2022.bundle", files)
            old = subprocess.check_output(
                ["git", "-C", str(root), "show",
                 "origin/sync-outbox:outbox/anifin-meta-2021.bundle"])
            self.assertEqual(old, b"old-2021")


class FakeAgyTranslator:
    def __init__(self, model="", timeout=0):
        self.model = model
        self.timeout = timeout
        self.notes = []
        self.disabled = False
        self.calls = []

    def translate_field(self, value):
        raw = str(value or "")
        self.calls.append(raw)
        return "中文：" + raw, False


class TranslationFallbackRunnerTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.dict("os.environ", {
            "AI_FALLBACK_MODELS": "",
            "AI_FALLBACK_API_BASE": "",
            "AI_FALLBACK_API_KEY": "",
            "AI_FALLBACK_MODEL": "",
        })
        patcher.start()
        self.addCleanup(patcher.stop)

    def _work_root(self, temp):
        root = Path(temp)
        catalog = {"works": [{
            "id": "w1", "year": "2024", "path": "w1", "title": "English",
            "untranslated": ["title"], "seasons": []}]}
        (root / "catalog.json.gz").write_bytes(gzip.compress(
            json.dumps(catalog, ensure_ascii=False).encode(), mtime=0))
        work = root / "w1"
        work.mkdir()
        (work / "tvshow.nfo").write_text(
            "<tvshow><title>English</title></tvshow>", encoding="utf-8")
        return root

    def test_upstream_429_uses_agy_fallback(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "model",
                    "AI_API_BASE": "https://ai.example/v1"}):
                api = RSB.BU.SB.API()
                with mock.patch.object(api, "request",
                                       side_effect=RuntimeError("upstream HTTP 429")) as request:
                    report = RSB.run_translation(
                        root, 1, backend="auto", api_factory=lambda: api,
                        agy_factory=lambda model, timeout: FakeAgyTranslator(model, timeout),
                        which=lambda _name: "/usr/bin/agy")
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["title_translated"], 1)
            self.assertEqual(report["translated_by_primary"], 0)
            self.assertEqual(report["translated_by_fallback"], 1)
            self.assertTrue(report["fallback"]["used"])
            self.assertEqual(request.call_count, 1)
            self.assertTrue(any("429" in note for note in report["notes"]))
            self.assertTrue(any("local agy fallback" in note for note in report["notes"]))
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual(updated["works"][0]["title"], "中文：English")
            self.assertNotIn("untranslated", updated["works"][0])
            nfo = (root / "w1" / "tvshow.nfo").read_text(encoding="utf-8")
            self.assertIn("中文：English", nfo)

    def test_upstream_429_without_local_agy_preserves_text(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "model",
                    "AI_API_BASE": "https://ai.example/v1"}):
                api = RSB.BU.SB.API()
                with mock.patch.object(api, "request",
                                       side_effect=RuntimeError("upstream HTTP 429")):
                    report = RSB.run_translation(
                        root, 1, backend="auto", api_factory=lambda: api,
                        which=lambda _name: None)
            self.assertEqual(report["status"], "unavailable")
            self.assertEqual(report["title_translated"], 0)
            self.assertFalse(report["fallback"]["used"])
            self.assertTrue(any("429" in note for note in report["notes"]))
            self.assertTrue(any("local agy fallback" in note for note in report["notes"]))
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual(updated["works"][0]["title"], "English")
            self.assertEqual(updated["works"][0]["untranslated"], ["title"])
            nfo = (root / "w1" / "tvshow.nfo").read_text(encoding="utf-8")
            self.assertIn("<title>English</title>", nfo)

    def test_upstream_429_mid_batch_reports_partial(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            works = []
            for wid in ("w1", "w2"):
                works.append({"id": wid, "year": "2024", "path": wid,
                              "title": f"English {wid}", "untranslated": ["title"],
                              "seasons": []})
                work_dir = root / wid
                work_dir.mkdir()
                (work_dir / "tvshow.nfo").write_text(
                    f"<tvshow><title>English {wid}</title></tvshow>", encoding="utf-8")
            (root / "catalog.json.gz").write_bytes(gzip.compress(
                json.dumps({"works": works}, ensure_ascii=False).encode(), mtime=0))
            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "model",
                    "AI_API_BASE": "https://ai.example/v1"}):
                api = RSB.BU.SB.API()
                with mock.patch.object(api, "request", side_effect=[
                        b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}',
                        RuntimeError("upstream HTTP 429")]) as request:
                    report = RSB.run_translation(
                        root, 2, backend="auto", api_factory=lambda: api,
                        which=lambda _name: None)
            self.assertEqual(request.call_count, 2)
            self.assertEqual(report["status"], "partial")
            self.assertEqual(report["title_translated"], 1)
            self.assertEqual(report["title_remaining"], 1)
            self.assertTrue(any("429" in note for note in report["notes"]))
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual(updated["works"][0]["title"], "中文")
            self.assertEqual(updated["works"][1]["title"], "English w2")
            self.assertEqual(updated["works"][1]["untranslated"], ["title"])

    def test_agy_only_backend_translates_without_api_key(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            with mock.patch.dict("os.environ", {"AI_API_KEY": ""}):
                report = RSB.run_translation(
                    root, 1, backend="agy",
                    agy_factory=lambda model, timeout: FakeAgyTranslator(model, timeout),
                    which=lambda _name: None)
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["title_translated"], 1)
            self.assertEqual(report["translated_by_fallback"], 1)

    def test_upstream_429_persists_cooldown_and_skips_later_runs(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            err = RSB.BU.SB.UpstreamError(
                "upstream HTTP 429", status=429, retry_after=3661,
                error_type="FreeUsageLimitError")
            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "hy4-flash-free",
                    "AI_API_BASE": "https://ai.example/v1"}):
                with mock.patch.object(RSB.BU.SB.API, "request",
                                       side_effect=err) as request:
                    first = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
                self.assertEqual(request.call_count, 1)
                self.assertEqual(first["status"], "unavailable")
                self.assertEqual(first["retry_after"], 3661)
                self.assertEqual(first["cooldown_until"], 4661)
                state = json.loads((root / RSB.TRANSLATION_STATE).read_text(encoding="utf-8"))
                self.assertEqual(state["upstream"]["disabled_until"], 4661)
                self.assertEqual(state["upstream"]["error_type"], "FreeUsageLimitError")
                # A later run inside the cooldown must not call the exhausted
                # upstream again, but still reports the pending count.
                with mock.patch.object(RSB.BU.SB.API, "request",
                                       side_effect=AssertionError("must not call")) as request2:
                    second = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1001)
                self.assertEqual(request2.call_count, 0)
                self.assertEqual(second["status"], "unavailable")
                self.assertEqual(second["title_remaining"], 1)
                self.assertEqual(second["retry_after"], 3661)
                self.assertTrue(any("cooldown" in note for note in second["notes"]))
                # After the cooldown expires the same pending field is retried
                # and the state is cleared.
                with mock.patch.object(
                        RSB.BU.SB.API, "request",
                        return_value=b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}') as request3:
                    third = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=5000)
                self.assertEqual(request3.call_count, 1)
                self.assertEqual(third["status"], "completed")
                self.assertEqual(third["title_translated"], 1)
                self.assertEqual(third["cooldown_until"], 0)
                state = json.loads((root / RSB.TRANSLATION_STATE).read_text(encoding="utf-8"))
                self.assertEqual(state["upstream"]["disabled_until"], 0)

    def test_alternate_model_fallback_after_primary_429(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            err = RSB.BU.SB.UpstreamError(
                "upstream HTTP 429", status=429, retry_after=3600,
                error_type="FreeUsageLimitError")
            calls = []

            def fake_request(self, url, data=None, headers=None, **kwargs):
                calls.append((self.ai_model, self.ai_base))
                if self.ai_model == "primary-model":
                    raise err
                return b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}'

            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "primary-model",
                    "AI_API_BASE": "https://ai.example/v1",
                    "AI_FALLBACK_MODELS": "backup-model"}):
                with mock.patch.object(RSB.BU.SB.API, "request", fake_request):
                    report = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
            self.assertEqual(calls, [("primary-model", "https://ai.example/v1"),
                                     ("backup-model", "https://ai.example/v1")])
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["translated_by_primary"], 0)
            self.assertEqual(report["translated_by_alternate"], 1)
            self.assertEqual(report["fallback"]["alternates"], 1)
            self.assertEqual(report["title_translated"], 1)
            self.assertTrue(any("alternate translation backend" in note
                                for note in report["notes"]))
            updated = json.loads(gzip.decompress((root / "catalog.json.gz").read_bytes()))
            self.assertEqual(updated["works"][0]["title"], "中文")

    def test_alternate_provider_fallback_after_primary_429(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            err = RSB.BU.SB.UpstreamError(
                "upstream HTTP 429", status=429, retry_after=3600,
                error_type="FreeUsageLimitError")
            calls = []

            def fake_request(self, url, data=None, headers=None, **kwargs):
                calls.append((self.ai_base, self.ai_key, self.ai_model))
                if self.ai_base == "https://ai.example/v1":
                    raise err
                return b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}'

            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "primary-model",
                    "AI_API_BASE": "https://ai.example/v1",
                    "AI_FALLBACK_API_BASE": "https://fallback.example/v1",
                    "AI_FALLBACK_API_KEY": "fallback-key",
                    "AI_FALLBACK_MODEL": "fallback-model"}):
                with mock.patch.object(RSB.BU.SB.API, "request", fake_request):
                    report = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
            self.assertEqual(calls, [
                ("https://ai.example/v1", "key", "primary-model"),
                ("https://fallback.example/v1", "fallback-key", "fallback-model")])
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["translated_by_alternate"], 1)
            self.assertEqual(report["title_translated"], 1)

    def test_cooldown_is_ignored_when_primary_model_changes(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            state_path = root / RSB.TRANSLATION_STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"upstream": {
                "disabled_until": 9999999999, "retry_after": 3600,
                "model": "old-model", "base": "https://ai.example/v1"}}),
                encoding="utf-8")
            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "new-model",
                    "AI_API_BASE": "https://ai.example/v1"}):
                with mock.patch.object(
                        RSB.BU.SB.API, "request",
                        return_value=b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}') as request:
                    report = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
            self.assertEqual(request.call_count, 1)
            self.assertEqual(report["status"], "completed")
            self.assertEqual(report["title_translated"], 1)
            self.assertEqual(report["cooldown_until"], 0)
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["upstream"]["disabled_until"], 0)

    def test_alternate_failure_notes_include_endpoint_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            err = RSB.BU.SB.UpstreamError(
                "upstream HTTP 429", status=429, retry_after=3600,
                error_type="FreeUsageLimitError", error_message="Free usage limit reached")

            def fake_request(self, url, data=None, headers=None, **kwargs):
                raise err

            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "primary-model",
                    "AI_API_BASE": "https://primary.example/v1",
                    "AI_FALLBACK_API_BASE": "https://fallback.example/v1",
                    "AI_FALLBACK_API_KEY": "fk-test-123",
                    "AI_FALLBACK_MODEL": "fallback-model"}):
                with mock.patch.object(RSB.BU.SB.API, "request", fake_request):
                    report = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
            self.assertEqual(report["status"], "unavailable")
            joined = "\n".join(report["notes"])
            self.assertIn("https://primary.example/v1", joined)
            self.assertIn("model=primary-model", joined)
            self.assertIn("https://fallback.example/v1", joined)
            self.assertIn("model=fallback-model", joined)
            self.assertIn("Free usage limit reached", joined)
            state = json.loads((root / RSB.TRANSLATION_STATE).read_text(encoding="utf-8"))
            self.assertEqual(state["upstream"]["base"], "https://primary.example/v1")
            self.assertEqual(state["upstream"]["model"], "primary-model")
            self.assertEqual(state["upstream"]["error_message"], "Free usage limit reached")

    def test_cooldown_still_uses_alternate_provider(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            state_path = root / RSB.TRANSLATION_STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"upstream": {
                "disabled_until": 9000, "retry_after": 3600,
                "error_type": "FreeUsageLimitError"}}), encoding="utf-8")
            calls = []

            def fake_request(self, url, data=None, headers=None, **kwargs):
                calls.append((self.ai_base, self.ai_key, self.ai_model))
                return b'{"choices":[{"message":{"content":"\\u4e2d\\u6587"}}]}'

            with mock.patch.dict("os.environ", {
                    "AI_API_KEY": "key", "AI_MODEL": "primary-model",
                    "AI_API_BASE": "https://ai.example/v1",
                    "AI_FALLBACK_API_BASE": "https://fallback.example/v1",
                    "AI_FALLBACK_API_KEY": "fallback-key",
                    "AI_FALLBACK_MODEL": "fallback-model"}):
                with mock.patch.object(RSB.BU.SB.API, "request", fake_request):
                    report = RSB.run_translation(
                        root, 1, backend="auto", which=lambda _name: None, now=1000)
            self.assertEqual(calls, [
                ("https://fallback.example/v1", "fallback-key", "fallback-model")])
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["translated_by_primary"], 0)
            self.assertEqual(report["translated_by_alternate"], 1)
            self.assertEqual(report["title_translated"], 1)
            self.assertTrue(any("cooldown" in note for note in report["notes"]))
            # The primary endpoint cooldown stays persisted until it expires.
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(state["upstream"]["disabled_until"], 9000)

    def test_agy_only_backend_ignores_upstream_cooldown(self):
        with tempfile.TemporaryDirectory() as temp:
            root = self._work_root(temp)
            state_path = root / RSB.TRANSLATION_STATE
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({"upstream": {
                "disabled_until": 9999999999, "retry_after": 3600}}), encoding="utf-8")
            with mock.patch.dict("os.environ", {"AI_API_KEY": "key",
                                                "AI_MODEL": "model"}):
                report = RSB.run_translation(
                    root, 1, backend="agy",
                    agy_factory=lambda model, timeout: FakeAgyTranslator(model, timeout),
                    which=lambda _name: None, now=1000)
            self.assertEqual(report["status"], "completed_with_fallback")
            self.assertEqual(report["title_translated"], 1)
            self.assertEqual(report["translated_by_fallback"], 1)


class RunnerConflictTests(unittest.TestCase):
    def test_validate_meta_changes_rejects_deletion_and_non_sidecar(self):
        with self.assertRaises(RuntimeError):
            RSB._validate_meta_changes({"2024": {"a.sources.json": None}}, {}, {})
        with self.assertRaises(RuntimeError):
            RSB._validate_meta_changes({"2024": {"a.nfo": b"x"}}, {}, {})
        RSB._validate_meta_changes({"2024": {"a.nfo": b"x"}}, {}, {}, allow_nfo=True)
        with self.assertRaises(RuntimeError):
            RSB._validate_meta_changes({}, {"2024": {"poster.webp": b"x"}}, {})
        import hashlib
        image = b"webp test bytes"
        stat_doc = {"app": "anifin", "kind": "stat", "schema": 1,
                    "path": "anifin-media-2024/poster.webp", "size": len(image),
                    "mtime": 123, "mode": 420,
                    "sha256": hashlib.sha256(image).hexdigest(),
                    "content_type": "image/webp"}
        RSB._validate_meta_changes(
            {"2024": {"poster.webp.anifin-stat": json.dumps(stat_doc).encode()}},
            {"2024": {"poster.webp": image}}, {})
        with self.assertRaisesRegex(RuntimeError, "mtime mismatch"):
            RSB._validate_meta_changes(
                {"2024": {"poster.webp.anifin-stat": json.dumps(stat_doc).encode()}},
                {"2024": {"poster.webp": image}}, {},
                media_mtimes={("2024", "poster.webp"): 124})
        with self.assertRaisesRegex(RuntimeError, "orphan image stat"):
            RSB._validate_meta_changes(
                {"2024": {"poster.webp.anifin-stat": json.dumps(stat_doc).encode()}},
                {}, {}, existing_media_loader=lambda _year, _path: (_ for _ in ()).throw(FileNotFoundError()))
        RSB._validate_meta_changes({"2024": {"a.sources.json": b"{}"}}, {}, {})
        with self.assertRaises(RuntimeError):
            RSB._validate_meta_changes({"2024": {"catalog.json.gz": b"x"}}, {}, {})
        RSB._validate_meta_changes({"2024": {"catalog.json.gz": b"x"}}, {},
                                   {"2024": b"x"}, allow_catalogs=True)

    def test_revert_years_restores_previous_state_and_report(self):
        with tempfile.TemporaryDirectory() as temp:
            root = _make_root(temp, [_work("w1", 2024, "动漫/2024年-冬季番/A")],
                              {_strm("动漫/2024年-冬季番/A", 1, 1): "p"})
            state_path = root / SB.STATE
            report_path = root / SB.REPORT
            state_path.parent.mkdir(parents=True, exist_ok=True)
            state_path.write_text(json.dumps({
                "schema": 1, "cycle": "2026-12", "cycle_started_at": "2026-12-01T00:00:00Z",
                "works": {"w1": {"cycle": "2026-12", "status": "ok", "year": "2024",
                                 "attempts": 0, "added": 1, "files_written": 1}},
                "sources": {},
            }), encoding="utf-8")
            report_path.write_text(json.dumps({
                "cycle": "2026-12",
                "cycle_coverage": {"total": 1, "covered": 1, "exempt": 0,
                                   "inspected": 1, "pending": 0, "blocked": 0,
                                   "ratio": 1.0, "missing_count": 0, "by_year": {}},
                "retry_queue": [], "deferred_years": [],
                "missing_for_coverage": [],
            }), encoding="utf-8")
            prov_path = root / "provenance" / "episode_sources.json"
            prov_path.parent.mkdir(parents=True, exist_ok=True)
            old_entry = {"path": "动漫/2024年-冬季番/A/old.sources.json",
                         "sites": ["nyaa"]}
            new_entry = {"path": "动漫/2024年-冬季番/A/new.sources.json",
                         "sites": ["dmhy"]}
            prov_path.write_text(json.dumps({"entries": [old_entry, new_entry],
                                             "count": 2}), encoding="utf-8")
            prev = {"works": {}}
            RSB._revert_years(root, SB.STATE, SB.REPORT, prev, {"2024"},
                              {"entries": [old_entry]})
            state = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertNotIn("w1", state["works"])
            report = json.loads(report_path.read_text(encoding="utf-8"))
            self.assertIn("2024", report["deferred_years"])
            self.assertIn("2024", report["outbox_conflicts"])
            self.assertEqual(report["cycle_coverage"]["covered"], 0)
            self.assertEqual(report["cycle_coverage"]["pending"], 1)
            restored = json.loads(prov_path.read_text(encoding="utf-8"))
            self.assertEqual(restored["entries"], [old_entry])
            self.assertEqual(restored["count"], 1)


if __name__ == "__main__":
    unittest.main()
