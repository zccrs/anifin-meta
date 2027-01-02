import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
TEMPLATES = ROOT / "tools" / "templates"


class WorkflowTests(unittest.TestCase):
    def test_split_layout_workflows_use_submodules_and_sync_tool(self):
        for name in ("airing-refresh.yml", "collaboration.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn("submodules: recursive", text, name)
            self.assertNotIn("META_SYNC_TOKEN", text, name)
            self.assertIn("tools/run_metadata_sync.py", text, name)
            self.assertNotIn("allow-cross-repo-skip", text, name)

    def test_no_workflow_or_template_uses_personal_tokens(self):
        targets = list(WORKFLOWS.glob("*.yml")) + list(TEMPLATES.glob("*.yml"))
        for path in targets:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("META_SYNC_TOKEN", text, str(path))
            self.assertNotIn("report_ci_failure", text, str(path))

    def test_yearly_metadata_ci_checks_out_full_history(self):
        template = (TEMPLATES / "yearly-metadata-ci.yml").read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 0", template)

    def test_yearly_apply_outbox_checks_out_full_history(self):
        template = (TEMPLATES / "yearly-apply-outbox.yml").read_text(encoding="utf-8")
        self.assertIn("fetch-depth: 0", template)
        self.assertNotIn("fetch-depth: 1", template)
        rollout = (ROOT / "tools" / "rollout_apply_outbox.py").read_text(encoding="utf-8")
        self.assertIn("yearly-apply-outbox.yml", rollout)
        self.assertIn("--dry-run", rollout)

    def test_ci_workflows_do_not_create_issues(self):
        for path in [WORKFLOWS / "metadata-ci.yml", TEMPLATES / "yearly-metadata-ci.yml"]:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("issues: write", text, str(path))
            self.assertNotIn("report:", text, str(path))

    def test_metadata_ci_runs_health_check_tests_and_reports(self):
        ci = (WORKFLOWS / "metadata-ci.yml").read_text(encoding="utf-8")
        self.assertIn("python -m unittest tests/test_ci_checks.py tests/test_audit_metadata.py automation/test_workflows.py", ci)
        self.assertIn("--health-report", ci)
        self.assertIn("metadata health:", ci)
        self.assertIn("GITHUB_STEP_SUMMARY", ci)
        self.assertIn("grep '^metadata health:' \"$CI_LOG_FILE\" | head -n 120", ci)
        self.assertIn("grep '^metadata health top:' \"$CI_LOG_FILE\" | head -n 20", ci)
        for path in (
            ".github/workflows/**",
            "tools/**",
            "meta/**",
            "provenance/metadata-health-baseline.json",
            "provenance/metadata-health-allowlist.json",
            "airing.json",
            "tests/**",
            "automation/test_workflows.py",
            "动漫/**",
            "电影/**",
            "电视剧/**",
        ):
            self.assertIn(f"'{path}'", ci)

    def test_outbox_workflows_exist(self):
        root_align = (WORKFLOWS / "align-gitlinks.yml").read_text(encoding="utf-8")
        self.assertIn("tools/align_year_gitlinks.py", root_align)
        self.assertIn("contents: write", root_align)
        apply = (TEMPLATES / "yearly-apply-outbox.yml").read_text(encoding="utf-8")
        self.assertIn("contents: write", apply)
        self.assertIn("apply_outbox.py", apply)
        self.assertIn("sync-outbox", apply)
        collaboration = (WORKFLOWS / "collaboration.yml").read_text(encoding="utf-8")
        self.assertIn("tools/outbox.py publish", collaboration)
        self.assertNotIn("advance_year_gitlink.py", collaboration)

    def test_metadata_image_workflow_exists(self):
        text = (WORKFLOWS / "meta-image.yml").read_text(encoding="utf-8")
        self.assertIn("prepare_meta_layers.py", text)
        self.assertIn("${{ github.repository_owner }}", text)
        self.assertIn("ghcr.io/${{ github.repository_owner }}/anifin-meta:latest", text)

    def test_stale_year_gitlinks_fail_ci(self):
        ci = (WORKFLOWS / "metadata-ci.yml").read_text(encoding="utf-8")
        self.assertIn('echo "::error::meta/$year gitlink', ci)

    def test_source_backfill_workflow_is_small_batch_and_outbox_based(self):
        text = (WORKFLOWS / "source-backfill.yml").read_text(encoding="utf-8")
        self.assertIn("submodules: recursive", text)
        self.assertIn("tools/run_source_backfill.py", text)
        self.assertIn("test_backfill_images", text)
        self.assertIn("test_source_backfill", text)
        self.assertNotIn("META_SYNC_TOKEN", text)
        self.assertNotIn("issues: write", text)
        self.assertIn("metadata-collaboration-${{ github.ref }}", text)
        self.assertIn("timeout-minutes: 120", text)
        self.assertIn("default: true", text)          # dry_run
        self.assertIn("default: '10'", text)          # small manual batch
        self.assertIn("--apply --limit 100 --max-minutes 90", text)
        self.assertIn("METADATA_BACKFILL_ENABLED", text)
        self.assertIn("args+=(--image-limit 5 --translation-limit 2)", text)
        runner = (WORKFLOWS.parent.parent / "tools" / "run_source_backfill.py").read_text(encoding="utf-8")
        self.assertIn("image_years &= {str(y) for y in args.only_year}", runner)
        self.assertIn("only_years=args.only_year", runner)
        self.assertIn("def run_translation", runner)
        self.assertIn("allow_nfo", runner)
        self.assertIn("secrets.TMDB_API_KEY", text)
        self.assertIn("translated_by_fallback", text)
        self.assertIn("AI_FALLBACK_MODELS", text)
        self.assertIn("secrets.AI_FALLBACK_API_KEY", text)
        self.assertIn("translation remaining", text)
        self.assertIn("retry_after", text)
        self.assertIn("tools/run_local_translation.py", text)
        self.assertIn("tools/run_source_backfill.py", text)
        local_runner = WORKFLOWS.parent.parent / "tools" / "run_local_translation.py"
        self.assertIn("--translation-backend", local_runner.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
