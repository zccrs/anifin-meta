import gzip
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import urllib.parse
from types import SimpleNamespace

import sync_cast as SC


class _FakePILImage:
    def __init__(self, raw):
        self.raw = raw
        self.size = (1, 1)

    def convert(self, *args):
        return self

    def thumbnail(self, *args):
        pass

    def save(self, buf, fmt, quality=86):
        buf.write(b"WEBP" + self.raw)


class _FakeImageModule:
    @staticmethod
    def open(bio):
        return _FakePILImage(bio.read())

WORK_A_PATH = "动漫/2026年-春季番/示例番 (2026)"
WORK_B_PATH = "动漫/2026年-春季番/第二部 (2026)"


def works():
    return [
        {"id": "w1", "title": "示例番", "path": WORK_A_PATH},
        {"id": "w2", "title": "第二部", "path": WORK_B_PATH},
    ]


def char(name, actors, type_=1):
    return {"type": type_, "name": name, "actors": actors}


def actor(aid, name, url="https://img.example/small.jpg"):
    images = {"small": url} if url else {}
    return {"id": aid, "name": name, "images": images}


def image_url(aid):
    return "/api/img?path=" + urllib.parse.quote(f"cast/{aid}.webp", safe="")


class SyncCastTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self._pil_patch = patch.dict(sys.modules, {"PIL": SimpleNamespace(Image=_FakeImageModule)})
        self._pil_patch.start()
        self.addCleanup(self._pil_patch.stop)
        self.write_root(works(), {"101": {"work_id": "w1"}, "102": {"work_id": "w2"}})

    def tearDown(self):
        self.temp.cleanup()

    def write_root(self, catalog_works, subjects):
        (self.root / "automation").mkdir(parents=True, exist_ok=True)
        (self.root / "automation" / "bangumi-state.json").write_text(
            json.dumps({"subjects": subjects}, ensure_ascii=False))
        (self.root / "catalog.json.gz").write_bytes(gzip.compress(
            json.dumps({"count": len(catalog_works), "works": catalog_works},
                       ensure_ascii=False).encode()))

    def plan(self, chars, now=1000, limit=30, img=None):
        def chars_fn(sid):
            return chars(sid) if callable(chars) else chars.get(sid, [])
        img_fn = img if img is not None else (lambda url: b"W" * 500)
        return SC.plan_cast(self.root, now, limit, chars_fn=chars_fn, img_fn=img_fn)

    # --- payload, dedup and caps -------------------------------------------
    def test_dedup_actors_and_skip_non_voice_characters(self):
        chars = {"101": [
            char("主角", [actor(1, "声优A"), actor(1, "声优A"), actor(2, "声优B")]),
            char("主角", [actor(1, "声优A")]),           # duplicate (name, role) across characters
            char("旁白", [actor(1, "声优A")]),           # same actor, different role is kept
            char("制作", [actor(3, "声优C")], type_=4),  # non-voice character is skipped
        ]}
        writes = self.plan(chars)
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["source"], "bangumi")
        self.assertEqual(obj["subject_id"], 101)
        self.assertEqual(obj["actors"], [
            {"name": "声优A", "role": "主角", "image": image_url(1)},
            {"name": "声优B", "role": "主角", "image": image_url(2)},
            {"name": "声优A", "role": "旁白", "image": image_url(1)},
        ])
        self.assertNotIn("声优C", json.dumps(obj, ensure_ascii=False))
        self.assertEqual(writes["cast/1.webp"], b"WEBP" + b"W" * 500)
        self.assertEqual(writes["cast/2.webp"], b"WEBP" + b"W" * 500)
        self.assertNotIn("cast/3.webp", writes)

    def test_actor_cap_limits_to_30(self):
        actors = [actor(i, f"声优{i:02d}") for i in range(1, 36)]
        writes = self.plan({"101": [char("角色", actors)]})
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(len(obj["actors"]), 30)
        self.assertEqual(obj["actors"][-1]["name"], "声优30")
        self.assertEqual(len([k for k in writes if k.startswith("cast/")]), 30)

    def test_actor_without_id_uses_stable_hash(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        expected = "h" + hashlib.sha1("无名".encode()).hexdigest()[:12]
        writes = self.plan({"101": [char("角色", [actor("", "无名")])]})
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["actors"][0]["image"], image_url(expected))
        self.assertIn(f"cast/{expected}.webp", writes)

    def test_unsafe_actor_ids_are_hashed_so_apply_stays_inside_root(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        expected = "h" + hashlib.sha1("另一个".encode()).hexdigest()[:12]
        chars = {"101": [char("角色", [actor("../../escape", "另一个")])]}
        writes = self.plan(chars)
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["actors"][0]["image"], image_url(expected))
        self.assertTrue(all(k.startswith("cast/") and "/" not in k[len("cast/"):]
                            for k in writes if k.endswith(".webp")))
        SC.apply_writes(self.root, writes)
        self.assertTrue((self.root / "cast" / f"{expected}.webp").exists())

    def test_non_voice_only_work_is_marked_empty_without_files(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        writes = self.plan({"101": [char("制作", [actor(1, "声优A")], type_=4)]})
        self.assertEqual(sorted(writes), [SC.STATE])
        state = json.loads(writes[SC.STATE])
        self.assertEqual(state["works"]["w1"]["cast_count"], 0)
        self.assertEqual(state["works"]["w1"]["retry_after"], 1000 + 7 * 86400)

    # --- skipping, retry and limit ----------------------------------------
    def test_existing_cast_is_not_regenerated(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        cast_path = self.root / WORK_A_PATH / "cast.json"
        cast_path.parent.mkdir(parents=True)
        cast_path.write_text('{"keep":true}')
        self.assertEqual(self.plan({"101": [char("角色", [actor(1, "声优A")])]}), {})
        self.assertEqual(cast_path.read_text(), '{"keep":true}')

    def test_retry_after_blocks_then_allows_work(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        state_path = self.root / SC.STATE
        state_path.parent.mkdir(parents=True, exist_ok=True)
        state_path.write_text(json.dumps({"works": {"w1": {"last_attempt": 1000, "retry_after": 2000}}}))
        chars = {"101": [char("角色", [actor(1, "声优A")])]}
        self.assertEqual(self.plan(chars, now=1500), {})
        writes = self.plan(chars, now=2000)
        self.assertIn(WORK_A_PATH + "/cast.json", writes)
        entry = json.loads(writes[SC.STATE])["works"]["w1"]
        self.assertEqual(entry["last_attempt"], 2000)
        self.assertEqual(entry["retry_after"], 2000 + 7 * 86400)
        self.assertEqual(entry["cast_count"], 1)

    def test_limit_processes_oldest_work_first(self):
        chars = {
            "101": [char("角色", [actor(1, "声优A")])],
            "102": [char("角色", [actor(2, "声优B")])],
        }
        writes = self.plan(chars, limit=1)
        self.assertIn(WORK_A_PATH + "/cast.json", writes)
        self.assertNotIn(WORK_B_PATH + "/cast.json", writes)
        self.assertEqual(sorted(json.loads(writes[SC.STATE])["works"]), ["w1"])

    def test_limit_zero_and_negative_are_noops(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        chars = {"101": [char("角色", [actor(1, "声优A")])]}
        self.assertEqual(self.plan(chars, limit=0), {})
        self.assertEqual(self.plan(chars, limit=-5), {})
        self.assertFalse((self.root / SC.STATE).exists())

    # --- image cache behaviour --------------------------------------------
    def test_valid_cached_image_is_reused_without_download(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        cached = self.root / "cast" / "1.webp"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"R" * 200)

        def fail(url):
            raise AssertionError("cached image must not be downloaded again")

        writes = self.plan({"101": [char("角色", [actor(1, "声优A")])]}, img=fail)
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["actors"][0]["image"], image_url(1))
        self.assertNotIn("cast/1.webp", writes)
        self.assertEqual(cached.read_bytes(), b"R" * 200)

    def test_too_small_cached_image_is_refetched_and_replaced(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        cached = self.root / "cast" / "1.webp"
        cached.parent.mkdir(parents=True)
        cached.write_bytes(b"x" * 10)
        calls = []

        def fetch(url):
            calls.append(url)
            return b"N" * 400

        writes = self.plan({"101": [char("角色", [actor(1, "声优A")])]}, img=fetch)
        self.assertEqual(calls, ["https://img.example/small.jpg"])
        self.assertEqual(writes["cast/1.webp"], b"WEBP" + b"N" * 400)
        SC.apply_writes(self.root, writes)
        self.assertEqual(cached.read_bytes(), b"WEBP" + b"N" * 400)
        self.assertEqual(list((self.root / "cast").glob("*.anifin-tmp")), [])

    def test_image_fetch_failure_keeps_actor_without_image(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})

        def boom(url):
            raise TimeoutError("network down")

        writes = self.plan({"101": [char("角色", [actor(1, "声优A")])]}, img=boom)
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["actors"], [{"name": "声优A", "role": "角色", "image": ""}])
        self.assertEqual([k for k in writes if k.startswith("cast/")], [])
        writes = self.plan({"101": [char("角色", [actor(1, "声优A")])]}, img=lambda url: b"short")
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["actors"][0]["image"], "")

    # --- exception paths ---------------------------------------------------
    def test_failed_work_does_not_leak_pending_images(self):
        def chars(sid):
            if sid == "101":
                def stream():
                    yield char("角色", [actor(1, "声优A")])
                    raise RuntimeError("truncated response")
                return stream()
            return [char("角色", [actor(2, "声优B")])]

        writes = self.plan(chars)
        self.assertNotIn(WORK_A_PATH + "/cast.json", writes)
        self.assertNotIn("cast/1.webp", writes)
        self.assertIn(WORK_B_PATH + "/cast.json", writes)
        self.assertIn("cast/2.webp", writes)
        state = json.loads(writes[SC.STATE])
        self.assertEqual(state["works"]["w1"], {"last_attempt": 1000, "retry_after": 1000 + 6 * 3600})
        self.assertEqual(state["works"]["w2"]["cast_count"], 1)

    def test_character_fetch_exception_records_short_retry(self):
        def chars(sid):
            raise OSError("boom")

        writes = self.plan(chars)
        self.assertEqual(sorted(writes), [SC.STATE])
        state = json.loads(writes[SC.STATE])
        for wid in ("w1", "w2"):
            self.assertEqual(state["works"][wid],
                             {"last_attempt": 1000, "retry_after": 1000 + 6 * 3600})

    def test_missing_catalog_raises(self):
        (self.root / "catalog.json.gz").unlink()
        with self.assertRaises(FileNotFoundError):
            self.plan({})

    def test_missing_bangumi_state_raises(self):
        (self.root / "automation" / "bangumi-state.json").unlink()
        with self.assertRaises(FileNotFoundError):
            self.plan({})

    def test_subject_id_falls_back_to_tvshow_nfo(self):
        self.write_root([works()[0]], {})
        folder = self.root / WORK_A_PATH
        folder.mkdir(parents=True)
        (folder / "tvshow.nfo").write_text("<tvshow><bangumiid>555</bangumiid></tvshow>")
        writes = self.plan({"555": [char("角色", [actor(1, "声优A")])]})
        obj = json.loads(writes[WORK_A_PATH + "/cast.json"])
        self.assertEqual(obj["subject_id"], 555)

    # --- main / apply_writes ----------------------------------------------
    def test_main_dry_run_writes_nothing_and_apply_writes_paths(self):
        self.write_root([works()[0]], {"101": {"work_id": "w1"}})
        writes = {
            WORK_A_PATH + "/cast.json": b'{"source":"bangumi"}\n',
            "cast/1.webp": b"W" * 500,
            SC.STATE: b'{"works":{}}\n',
        }
        with tempfile.TemporaryDirectory() as out:
            paths_file = Path(out) / "paths"
            argv = ["sync_cast.py", "--root", str(self.root), "--paths-file", str(paths_file)]
            with patch.object(SC, "plan_cast", return_value=writes), patch.object(sys, "argv", argv):
                SC.main()
            self.assertFalse((self.root / WORK_A_PATH).exists())
            self.assertFalse((self.root / "cast").exists())
            self.assertFalse(paths_file.exists())

            argv = ["sync_cast.py", "--root", str(self.root), "--apply", "--paths-file", str(paths_file)]
            with patch.object(SC, "plan_cast", return_value=writes), patch.object(sys, "argv", argv):
                SC.main()
            self.assertEqual((self.root / WORK_A_PATH / "cast.json").read_bytes(), writes[WORK_A_PATH + "/cast.json"])
            self.assertEqual((self.root / "cast" / "1.webp").read_bytes(), b"W" * 500)
            self.assertEqual(set(paths_file.read_bytes().decode().split("\0")) - {""}, set(writes))

    def test_apply_writes_rejects_paths_outside_root(self):
        with tempfile.TemporaryDirectory() as outside:
            outside_file = Path(outside) / "escape.txt"
            rel = os.path.relpath(outside_file, self.root)
            with self.assertRaisesRegex(ValueError, "unsafe destination"):
                SC.apply_writes(self.root, {rel: b"evil"})
            with self.assertRaisesRegex(ValueError, "unsafe destination"):
                SC.apply_writes(self.root, {str(outside_file): b"evil"})
            self.assertFalse(outside_file.exists())

    def test_apply_writes_rejects_symlink_destination(self):
        target = self.root / "target.txt"
        target.write_text("safe")
        (self.root / "cast").mkdir()
        link = self.root / "cast" / "evil.webp"
        link.symlink_to(target)
        with self.assertRaisesRegex(ValueError, "unsafe destination"):
            SC.apply_writes(self.root, {"cast/evil.webp": b"evil"})
        self.assertEqual(target.read_text(), "safe")

    def test_request_timeout_default_and_env_override(self):
        seen = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b"[]"

        def fake_urlopen(req, timeout=None):
            seen.append(timeout)
            return _Resp()

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ANIFIN_CAST_TIMEOUT", None)
            with patch.object(SC.urllib.request, "urlopen", fake_urlopen):
                SC._get("https://api.bgm.tv/v0/subjects/1/characters")
        self.assertEqual(seen, [SC.DEFAULT_TIMEOUT])

        for raw, expected in (("90", 90.0), (" 12.5 ", 12.5), ("abc", SC.DEFAULT_TIMEOUT),
                              ("0", SC.DEFAULT_TIMEOUT), ("-3", SC.DEFAULT_TIMEOUT), ("", SC.DEFAULT_TIMEOUT)):
            with patch.dict(os.environ, {"ANIFIN_CAST_TIMEOUT": raw}):
                self.assertEqual(SC._timeout(), expected, raw)


    def test_get_retries_once_after_timeout(self):
        calls = []

        class _Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self, n=-1):
                return b"[]"

        def fake_urlopen(req, timeout=None):
            calls.append(timeout)
            if len(calls) == 1:
                raise TimeoutError("stalled")
            return _Resp()

        with patch.object(SC.urllib.request, "urlopen", fake_urlopen), \
                patch.object(SC.time, "sleep", lambda *_: None):
            self.assertEqual(SC._get("https://api.bgm.tv/v0/subjects/1/characters"), [])
        self.assertEqual(len(calls), 2)

    def test_get_gives_up_after_two_timeouts(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(timeout)
            raise TimeoutError("stalled")

        with patch.object(SC.urllib.request, "urlopen", fake_urlopen), \
                patch.object(SC.time, "sleep", lambda *_: None):
            with self.assertRaises(TimeoutError):
                SC._get("https://api.bgm.tv/v0/subjects/1/characters")
        self.assertEqual(len(calls), 2)

    def test_get_does_not_retry_non_timeout_url_error(self):
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(timeout)
            raise SC.urllib.error.URLError("name resolution failed")

        with patch.object(SC.urllib.request, "urlopen", fake_urlopen), \
                patch.object(SC.time, "sleep", lambda *_: None):
            with self.assertRaises(SC.urllib.error.URLError):
                SC._get("https://api.bgm.tv/v0/subjects/1/characters")
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
