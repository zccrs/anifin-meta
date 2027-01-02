import base64
import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import bootstrap_year  # noqa: E402
import rollout_apply_outbox  # noqa: E402


class RolloutApplyOutboxTests(unittest.TestCase):
    def test_configured_years_reads_gitmodules(self):
        tmp = Path(tempfile.mkdtemp(prefix="rollout-test-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / ".gitmodules").write_text(
            '[submodule "meta/2024"]\n\tpath = meta/2024\n'
            '[submodule "meta/2021"]\n\tpath = meta/2021\n'
            '[submodule "meta/common"]\n\tpath = meta/common\n',
            encoding="utf-8")
        self.assertEqual(rollout_apply_outbox.configured_years(tmp),
                         ["2021", "2024"])

    def run_main(self, *extra, remote=("sha1", "old"), exists=True,
                 pending=()):
        template = (ROOT / "tools" / "templates" /
                    "yearly-apply-outbox.yml").read_text(encoding="utf-8")
        out = io.StringIO()
        with patch.object(rollout_apply_outbox, "pending_outbox_bundles",
                          return_value=set(pending)), \
                patch.object(rollout_apply_outbox, "remote_file",
                             return_value=remote), \
                patch.object(rollout_apply_outbox, "repo_exists",
                             return_value=exists), \
                patch.object(rollout_apply_outbox, "update_remote_file",
                             return_value="commit-sha") as update:
            with contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(out):
                rc = rollout_apply_outbox.main(
                    ["--owner", "owner", "--years", "2024",
                     "--kinds", "meta", *extra])
        return rc, out.getvalue(), update, template

    def test_unchanged_workflow_skips_update(self):
        template = (ROOT / "tools" / "templates" /
                    "yearly-apply-outbox.yml").read_text(encoding="utf-8")
        rc, output, update, _ = self.run_main(remote=("sha1", template))
        self.assertEqual(rc, 0)
        self.assertNotIn("updated=", output.replace("updated=0", ""))
        update.assert_not_called()

    def test_dry_run_does_not_update(self):
        rc, output, update, _ = self.run_main("--dry-run")
        self.assertEqual(rc, 0)
        self.assertIn("updated=1", output)
        update.assert_not_called()

    def test_update_passes_template_and_sha(self):
        rc, _, update, template = self.run_main()
        self.assertEqual(rc, 0)
        update.assert_called_once_with(
            "owner", "anifin-meta-2024", "main", template, "sha1",
            rollout_apply_outbox.DEFAULT_MESSAGE)

    def test_create_missing_workflow_in_existing_repo(self):
        rc, _, update, template = self.run_main(remote=(None, None))
        self.assertEqual(rc, 0)
        update.assert_called_once_with(
            "owner", "anifin-meta-2024", "main", template, None,
            rollout_apply_outbox.DEFAULT_MESSAGE)

    def test_missing_repository_is_skipped(self):
        rc, output, update, _ = self.run_main(remote=(None, None), exists=False)
        self.assertEqual(rc, 0)
        self.assertIn("skipped=1", output)
        update.assert_not_called()

    def test_pending_outbox_bundle_skips_without_force(self):
        rc, output, update, _ = self.run_main(
            pending={"anifin-meta-2024.bundle"})
        self.assertEqual(rc, 0)
        self.assertIn("skipped=1", output)
        self.assertIn("pending outbox bundle", output)
        update.assert_not_called()

    def test_force_updates_despite_pending_bundle(self):
        rc, output, update, _ = self.run_main(
            "--force", pending={"anifin-meta-2024.bundle"})
        self.assertEqual(rc, 0)
        self.assertIn("updated=1", output)
        update.assert_called_once()

    def test_update_payload_contains_base64_content_and_sha(self):
        response = SimpleNamespace(
            returncode=0, stderr="",
            stdout=json.dumps({"commit": {"sha": "deadbeef"}}))
        with patch.object(rollout_apply_outbox, "api_json",
                          return_value=response) as api:
            sha = rollout_apply_outbox.update_remote_file(
                "owner", "repo", "main", "hello\n", "oldsha", "msg")
        self.assertEqual(sha, "deadbeef")
        args, payload = api.call_args.args[0], api.call_args.args[1]
        self.assertEqual(args[:2], ["--method", "PUT"])
        self.assertEqual(payload["sha"], "oldsha")
        self.assertEqual(payload["branch"], "main")
        self.assertEqual(payload["message"], "msg")
        self.assertEqual(base64.b64decode(payload["content"]).decode(),
                         "hello\n")

    def test_bootstrap_seeds_apply_outbox_into_meta_and_media(self):
        template = (ROOT / "tools" / "templates" /
                    "yearly-apply-outbox.yml").read_text(encoding="utf-8")
        media, meta = bootstrap_year.seed_files(2099)
        self.assertEqual(media[".github/workflows/apply-outbox.yml"], template)
        self.assertEqual(meta[".github/workflows/apply-outbox.yml"], template)


if __name__ == "__main__":
    unittest.main()
