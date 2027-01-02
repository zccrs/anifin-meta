import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import meta_core as MC


class MetaCoreTests(unittest.TestCase):
    def test_load_airing_explicit_env_and_root(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "airing.json").write_text(json.dumps({
                "schema": 1, "works": [{"id": "w1"}, {"id": "w2"}]}), encoding="utf-8")
            self.assertEqual(MC.airing_ids(root), {"w1", "w2"})
            other = root / "other.json"
            other.write_text(json.dumps({"works": [{"id": "w3"}]}), encoding="utf-8")
            self.assertEqual(MC.airing_ids(root, explicit=str(other)), {"w3"})
            with patch.dict(os.environ, {"ANIFIN_AIRING_FILE": str(other)}):
                self.assertEqual(MC.airing_ids(root), {"w3"})
            (root / "airing.json").unlink()
            self.assertIsNone(MC.airing_ids(root))

    def test_invalid_airing_returns_none(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "airing.json").write_text('{"schema": 1}', encoding="utf-8")
            self.assertIsNone(MC.load_airing(root))
            self.assertIsNone(MC.airing_ids(root))

    def test_attribution_and_license_fields(self):
        info = MC.attribution("bangumi")
        self.assertEqual(info["license"], "CC BY-SA 3.0")
        fields = MC.license_fields("bangumi")
        self.assertEqual(fields["license"], "CC BY-SA 3.0")
        self.assertIn("bgm.tv", fields["source_url"])
        self.assertEqual(MC.attribution("unknown"), {})

    def test_merge_provenance_dedupes_and_preserves_existing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            read_root = Path(td) / "read"
            (read_root / "provenance").mkdir(parents=True)
            (read_root / "provenance" / "episode_sources.json").write_text(json.dumps({
                "schema": 1, "entries": [
                    {"path": "a.json", "sources": 1},
                    {"path": "b.json", "sources": 2},
                ]}), encoding="utf-8")
            writes = {}
            rel = MC.merge_provenance(root, writes, "episode_sources",
                                      [{"path": "b.json", "sources": 3},
                                       {"path": "c.json", "sources": 1}],
                                      key_fields=("path",), source="public-rss",
                                      license=MC.attribution("public-rss")["license"],
                                      existing_root=read_root)
            self.assertEqual(rel, "provenance/episode_sources.json")
            doc = json.loads(writes[rel])
            self.assertEqual(doc["count"], 3)
            self.assertEqual([e["path"] for e in doc["entries"]], ["a.json", "b.json", "c.json"])
            self.assertEqual(doc["entries"][1]["sources"], 3)
            self.assertEqual(doc["source"], "public-rss")
            # Chained merge picks up the pending write and replaces by key.
            rel2 = MC.merge_provenance(root, writes, "episode_sources",
                                       [{"path": "c.json", "sources": 9}],
                                       key_fields=("path",))
            self.assertEqual(rel2, rel)
            doc2 = json.loads(writes[rel2])
            self.assertEqual(doc2["entries"][2]["sources"], 9)
            # Empty entries never create a file.
            self.assertEqual(MC.merge_provenance(root, {}, "episode_sources", []), "")

    def test_apply_writes_rejects_traversal_and_symlink(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            MC.apply_writes(root, {"a/b.txt": b"ok"})
            self.assertEqual((root / "a/b.txt").read_bytes(), b"ok")
            with self.assertRaisesRegex(ValueError, "unsafe destination"):
                MC.apply_writes(root, {"../escape.txt": b"x"})
            with self.assertRaisesRegex(ValueError, "unsafe destination"):
                MC.apply_writes(root, {"/abs.txt": b"x"})
            target = root / "target.txt"
            target.write_text("safe", encoding="utf-8")
            (root / "link").symlink_to(target)
            with self.assertRaisesRegex(ValueError, "unsafe destination"):
                MC.apply_writes(root, {"link": b"x"})
            self.assertEqual(target.read_text(encoding="utf-8"), "safe")

    def test_git_helpers_tolerate_non_git_directory(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "x.txt").write_text("x", encoding="utf-8")
            self.assertEqual(MC.git_tracked_paths(root), set())
            self.assertEqual(MC.git_index_blobs(root), {})

    def test_paths_bytes_is_nul_separated(self):
        self.assertEqual(MC.paths_bytes({"a": b"", "b": b""}), b"a\0b\0")


if __name__ == "__main__":
    unittest.main()
