import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


class WorkflowTests(unittest.TestCase):
    def test_split_layout_workflows_use_submodules_and_sync_tool(self):
        for name in ("airing-refresh.yml", "collaboration.yml"):
            text = (WORKFLOWS / name).read_text(encoding="utf-8")
            self.assertIn("submodules: recursive", text, name)
            self.assertNotIn("META_SYNC_TOKEN", text, name)
            self.assertIn("github.token", text, name)
            self.assertIn("tools/run_metadata_sync.py", text, name)

    def test_no_workflow_or_template_uses_personal_meta_sync_token(self):
        targets = list(WORKFLOWS.glob("*.yml")) + [
            ROOT / "tools" / "templates" / "yearly-metadata-ci.yml",
        ]
        for path in targets:
            text = path.read_text(encoding="utf-8")
            self.assertNotIn("META_SYNC_TOKEN", text, str(path))

    def test_metadata_image_workflow_exists(self):
        text = (WORKFLOWS / "meta-image.yml").read_text(encoding="utf-8")
        self.assertIn("prepare_meta_layers.py", text)
        self.assertIn("${{ github.repository_owner }}", text)
        self.assertIn("ghcr.io/${{ github.repository_owner }}/anifin-meta:latest", text)

    def test_stale_year_gitlinks_fail_ci_and_backfills_advance_root(self):
        ci = (WORKFLOWS / "metadata-ci.yml").read_text(encoding="utf-8")
        collaboration = (WORKFLOWS / "collaboration.yml").read_text(encoding="utf-8")
        self.assertIn('echo "::error::meta/$year gitlink', ci)
        self.assertEqual(collaboration.count('python3 tools/advance_year_gitlink.py'), 2)


if __name__ == "__main__":
    unittest.main()
