from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPOSITORY_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPOSITORY_ROOT / ".github" / "scripts" / "release_version.py"
WORKFLOW = REPOSITORY_ROOT / ".github" / "workflows" / "release-ctl.yml"
VIEWER_WORKFLOW = WORKFLOW.with_name("release.yml")

_SPEC = importlib.util.spec_from_file_location("release_version", HELPER)
assert _SPEC is not None and _SPEC.loader is not None
release_version = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = release_version
_SPEC.loader.exec_module(release_version)


class ReleaseVersionTests(unittest.TestCase):
    def test_stable_version_is_unchanged(self) -> None:
        parsed = release_version.parse_release_tag("2.0.0")

        self.assertEqual(parsed.version, "2.0.0")
        self.assertEqual(parsed.python_version, "2.0.0")
        self.assertFalse(parsed.prerelease)
        self.assertEqual(
            parsed.github_outputs(),
            {
                "version": "2.0.0",
                "python_version": "2.0.0",
                "prerelease": "false",
            },
        )

    def test_prereleases_map_from_semver_to_pep440(self) -> None:
        cases = {
            "2.0.0-alpha1": "2.0.0a1",
            "2.0.0-beta1": "2.0.0b1",
            "2.0.0-beta0": "2.0.0b0",
            "2.0.0-beta12": "2.0.0b12",
            "2.0.0-rc3": "2.0.0rc3",
        }

        for tag, python_version in cases.items():
            with self.subTest(tag=tag):
                parsed = release_version.parse_release_tag(tag)
                self.assertEqual(parsed.version, tag)
                self.assertEqual(parsed.python_version, python_version)
                self.assertTrue(parsed.prerelease)
                self.assertEqual(parsed.github_outputs()["prerelease"], "true")

    def test_noncanonical_tags_are_rejected(self) -> None:
        invalid = (
            "v2.0.0",
            "2.0.0-beta",
            "2.0.0-alpha",
            "2.0.0-rc",
            "2.0.0-preview1",
            "2.0.0-beta01",
            "02.0.0",
            "2.0",
            "2.0.0+build.1",
            "2.0.0-beta1+build.1",
        )

        for tag in invalid:
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                release_version.parse_release_tag(tag)

    def test_cli_writes_github_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory) / "github-output"
            result = subprocess.run(
                [
                    sys.executable,
                    str(HELPER),
                    "2.0.0-beta1",
                    "--github-output",
                    str(output),
                ],
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertEqual(
                output.read_text(encoding="utf-8"),
                "version=2.0.0-beta1\n"
                "python_version=2.0.0b1\n"
                "prerelease=true\n",
            )

    def test_cli_rejects_leading_v(self) -> None:
        result = subprocess.run(
            [sys.executable, str(HELPER), "v2.0.0"],
            text=True,
            capture_output=True,
            check=False,
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("release tag must be x.y.z", result.stderr)


class ReleaseWorkflowPrereleaseContractTests(unittest.TestCase):
    def test_workflow_uses_split_versions_and_rolling_pre_channel(self) -> None:
        workflow = WORKFLOW.read_text(encoding="utf-8")

        self.assertIn("python .github/scripts/release_version.py", workflow)
        self.assertIn("steps.version.outputs.python_version", workflow)
        self.assertIn("taplctl-${PYTHON_VERSION}-py3-none-any.whl", workflow)
        self.assertNotIn(".vsix", workflow)
        self.assertIn("taplctl-mcp-runtime-${TAG_VERSION}-${target}.tar.gz", workflow)
        self.assertIn('"prerelease": "true" if self.prerelease else "false"', HELPER.read_text())
        self.assertNotIn("marketplace:", workflow)
        self.assertIn("- name: Require Homebrew tap token\n        if: success() && !startsWith(steps.version.outputs.version, '3.')", workflow)
        self.assertIn("- name: Checkout Homebrew tap\n        uses:", workflow)
        self.assertIn("- name: Update taplctl Homebrew package\n        env:", workflow)
        self.assertIn("--pre-formula homebrew-tap/Formula/taplctl-pre.rb", workflow)
        self.assertIn("--pre-alias homebrew-tap/Aliases/taplctl@pre", workflow)

        stable_branch = '''if [[ "${RELEASE_PRERELEASE}" == "false" ]]; then'''
        branch_start = workflow.index(stable_branch)
        branch_end = workflow.index("\n\n          ruby -c", branch_start)
        stable_body = workflow[branch_start:branch_end]
        self.assertIn('stable_brew_files+=("${PRE_FORMULA_TEMPLATE}")', stable_body)
        self.assertIn('stable_options+=(--retire-semantic homebrew-tap)', stable_body)
        self.assertNotIn('stable_brew_files+=("${PRE_FORMULA_TEMPLATE}")', workflow[branch_end:])
        self.assertNotIn('--retire-semantic', workflow[branch_end:])
        self.assertIn("create_args+=(--prerelease)", workflow)
        self.assertIn("edit_args+=(--prerelease=false)", workflow)

    def test_viewer_only_tags_publish_vsix_and_stable_marketplace_with_trusted_publishing(self) -> None:
        workflow = VIEWER_WORKFLOW.read_text(encoding="utf-8")
        self.assertIn("viewer_release.py", workflow)
        self.assertIn("--verify-tag", workflow)
        self.assertIn("--oidc", workflow)
        self.assertIn("--skip-duplicate", workflow)
        self.assertIn("--packagePath", workflow)
        self.assertIn("tapl-workflow-viewer-${TAG_VERSION}.vsix", workflow)
        for other_product in ("homebrew", ".whl", "taplctl-install-manifest", "windows-runtime"):
            self.assertNotIn(other_product, workflow)
        for obsolete_authentication in ("azure/login@", "AZURE_", "az rest", "--azure-credential", "VSCE_PAT"):
            with self.subTest(obsolete_authentication=obsolete_authentication):
                self.assertNotIn(obsolete_authentication, workflow)

        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")

        parsed = yaml.safe_load(workflow)
        event = parsed.get("on", parsed.get(True))
        self.assertEqual(event["push"]["tags"], ["viewer-*.*.*"])
        jobs = parsed["jobs"]
        self.assertEqual(set(jobs), {"plan", "build", "release", "marketplace"})
        planning = next(step["run"] for step in jobs["plan"]["steps"]
                        if step.get("id") == "plan")
        fetch_tag = 'git fetch --no-tags origin "+${release_ref}:${release_ref}"'
        self.assertIn('release_ref="refs/tags/${GITHUB_REF_NAME}"', planning)
        self.assertLess(planning.index(fetch_tag), planning.index("python .github/scripts/viewer_release.py"))
        self.assertIn("needs.plan.outputs.publish == 'true'", jobs["build"]["if"])
        self.assertIn("needs.plan.outputs.publish == 'true'", jobs["release"]["if"])
        self.assertEqual(jobs["release"]["needs"], ["plan", "build"])
        release_command = next(step["run"] for step in jobs["release"]["steps"]
                       if step["name"] == "Verify existing tag and publish GitHub Release")
        self.assertEqual(release_command.count("--latest=false"), 3)
        marketplace = jobs["marketplace"]
        self.assertEqual(marketplace["needs"], ["plan", "release"])
        self.assertEqual(marketplace["if"], "needs.plan.outputs.prerelease == 'false'")
        self.assertEqual(marketplace["environment"], "vscode-marketplace")
        self.assertEqual(marketplace["permissions"], {"contents": "read", "id-token": "write"})
        ctl = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        ctl_event = ctl.get("on", ctl.get(True))
        self.assertEqual(ctl_event["push"]["tags"], ["[0-9]*.*.*"])

        steps = {step["name"]: step for step in marketplace["steps"]}
        self.assertEqual(steps["Set up Node.js"]["with"]["node-version"], "22")
        publish = steps["Publish VS Code extension to Marketplace"]
        self.assertEqual(publish["working-directory"], "vscode-extension")
        self.assertIn("npm exec -- vsce publish", publish["run"])
        self.assertNotIn("--pat", publish["run"].split())
        self.assertIn("--oidc", publish["run"])
        self.assertIn("--skip-duplicate", publish["run"])

    def test_workflow_is_valid_yaml_when_pyyaml_is_available(self) -> None:
        try:
            import yaml
        except ImportError:
            self.skipTest("PyYAML is not installed")

        parsed = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
        self.assertIn("release", parsed["jobs"])


if __name__ == "__main__":
    unittest.main()
