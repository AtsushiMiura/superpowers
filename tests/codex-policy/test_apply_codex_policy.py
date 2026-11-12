from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "apply-codex-policy.py"


class ApplyCodexPolicyTests(unittest.TestCase):
    def make_manifest(self, root: Path) -> None:
        manifest = root / ".codex-plugin" / "plugin.json"
        if manifest.exists():
            return
        manifest.parent.mkdir(parents=True)
        manifest.write_text(
            '{\n  "name": "superpowers",\n  "interface": {\n'
            '    "displayName": "Superpowers"\n  }\n}\n',
            encoding="utf-8",
        )


        marketplace_path = root / ".agents" / "plugins" / "marketplace.json"
        marketplace_path.parent.mkdir(parents=True, exist_ok=True)
        marketplace_path.write_text(
            json.dumps(
                {
                    "name": "superpowers-dev",
                    "interface": {"displayName": "Superpowers Dev"},
                    "plugins": [
                        {
                            "name": "superpowers",
                            "source": {"source": "url", "url": "./"},
                            "category": "Developer Tools",
                        }
                    ],
                },
                indent=2,
            ) + "\n",
            encoding="utf-8",
        )

    def make_skill(
        self, root: Path, name: str, metadata: str | None = None
    ) -> Path:
        self.make_manifest(root)
        skill = root / "skills" / name
        skill.mkdir(parents=True)
        (skill / "SKILL.md").write_text(
            f"---\nname: {name}\n---\n", encoding="utf-8"
        )
        if metadata is not None:
            agents = skill / "agents"
            agents.mkdir()
            (agents / "openai.yaml").write_text(metadata, encoding="utf-8")
        return skill

    def make_complete_fixture(self, root: Path) -> None:
        self.make_skill(root, "systematic-debugging")
        self.make_skill(root, "verification-before-completion")
        self.make_skill(root, "brainstorming")

    def run_script(self, root: Path, *, check: bool = False) -> subprocess.CompletedProcess[str]:
        command = [sys.executable, str(SCRIPT), "--root", str(root)]
        if check:
            command.append("--check")
        return subprocess.run(command, capture_output=True, text=True, check=False)

    def metadata(self, root: Path, skill: str) -> str:
        return (root / "skills" / skill / "agents" / "openai.yaml").read_text(
            encoding="utf-8"
        )

    def display_name(self, root: Path) -> str:
        manifest = root / ".codex-plugin" / "plugin.json"
        return json.loads(manifest.read_text(encoding="utf-8"))["interface"][
            "displayName"
        ]


    def read_marketplace(self, root: Path) -> dict:
        path = root / ".agents" / "plugins" / "marketplace.json"
        return json.loads(path.read_text(encoding="utf-8"))

    def test_apply_creates_allowlisted_and_explicit_only_sidecars(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)

            result = self.run_script(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn(
                "allow_implicit_invocation: true",
                self.metadata(root, "systematic-debugging"),
            )
            self.assertIn(
                "allow_implicit_invocation: true",
                self.metadata(root, "verification-before-completion"),
            )
            self.assertIn(
                "allow_implicit_invocation: false",
                self.metadata(root, "brainstorming"),
            )
            self.assertEqual(self.display_name(root), "Superpowers (Policy-Modified)")


    def test_apply_updates_marketplace_and_preserves_other_fields(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            marketplace_path = root / ".agents" / "plugins" / "marketplace.json"
            before = self.read_marketplace(root)

            result = self.run_script(root)
            after = self.read_marketplace(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(after["interface"]["displayName"], "Superpowers (Policy-Modified)")
            self.assertEqual(
                after["plugins"][0]["source"], {"source": "local", "path": "./"}
            )
            self.assertEqual(after["name"], before["name"])
            self.assertEqual(after["plugins"][0]["category"], before["plugins"][0]["category"])

            generated = marketplace_path.read_bytes()
            self.assertEqual(self.run_script(root).returncode, 0)
            self.assertEqual(marketplace_path.read_bytes(), generated)
            self.assertEqual(self.run_script(root, check=True).returncode, 0)

    def test_check_reports_marketplace_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            self.assertEqual(self.run_script(root).returncode, 0)
            marketplace_path = root / ".agents" / "plugins" / "marketplace.json"
            manifest = self.read_marketplace(root)
            manifest["interface"]["displayName"] = "Superpowers Dev"
            marketplace_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = self.run_script(root, check=True)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("marketplace configuration drift", result.stderr)

    def test_unexpected_marketplace_source_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            marketplace_path = root / ".agents" / "plugins" / "marketplace.json"
            manifest = self.read_marketplace(root)
            manifest["plugins"][0]["source"] = {
                "source": "url", "url": "https://github.com/another/repo"
            }
            marketplace_path.write_text(json.dumps(manifest), encoding="utf-8")

            result = self.run_script(root)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported superpowers marketplace source", result.stderr)

    def test_apply_preserves_unrelated_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            self.make_skill(
                root,
                "brainstorming",
                "interface:\n"
                "  display_name: Brainstorming\n"
                "policy:\n"
                "  another_flag: keep\n"
                "  allow_implicit_invocation: true\n",
            )

            result = self.run_script(root)
            metadata = self.metadata(root, "brainstorming")

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("display_name: Brainstorming", metadata)
            self.assertIn("another_flag: keep", metadata)
            self.assertIn("allow_implicit_invocation: false", metadata)

    def test_apply_is_idempotent(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)

            first = self.run_script(root)
            before = {
                path: path.read_bytes()
                for path in sorted(root.glob("skills/*/agents/openai.yaml"))
            }
            second = self.run_script(root)
            after = {path: path.read_bytes() for path in before}

            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(before, after)
            self.assertEqual(self.display_name(root), "Superpowers (Policy-Modified)")

    def test_check_reports_plugin_display_name_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            applied = self.run_script(root)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            manifest = root / ".codex-plugin" / "plugin.json"
            manifest.write_text(
                manifest.read_text(encoding="utf-8").replace(
                    "Superpowers (Policy-Modified)", "Superpowers"
                ),
                encoding="utf-8",
            )

            result = self.run_script(root, check=True)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("plugin display name drift", result.stderr)

    def test_check_reports_policy_drift(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            applied = self.run_script(root)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            metadata_path = root / "skills" / "brainstorming" / "agents" / "openai.yaml"
            metadata_path.write_text(
                metadata_path.read_text(encoding="utf-8").replace("false", "true"),
                encoding="utf-8",
            )

            result = self.run_script(root, check=True)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("brainstorming", result.stderr)

    def test_missing_allowlisted_skill_fails(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")

            apply_result = self.run_script(root)
            check_result = self.run_script(root, check=True)

            self.assertNotEqual(apply_result.returncode, 0)
            self.assertNotEqual(check_result.returncode, 0)
            self.assertIn("verification-before-completion", apply_result.stderr)
            self.assertIn("verification-before-completion", check_result.stderr)

    def test_unsupported_invocation_value_fails_without_modifying_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            skill = self.make_skill(
                root,
                "brainstorming",
                "policy:\n  allow_implicit_invocation: null\n",
            )
            metadata_path = skill / "agents" / "openai.yaml"
            before = metadata_path.read_bytes()

            result = self.run_script(root)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported allow_implicit_invocation", result.stderr)
            self.assertEqual(metadata_path.read_bytes(), before)

    def test_duplicate_invocation_keys_fail(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            self.make_skill(
                root,
                "brainstorming",
                "policy:\n"
                "  allow_implicit_invocation: true\n"
                "  allow_implicit_invocation: null\n",
            )

            result = self.run_script(root)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("duplicate allow_implicit_invocation", result.stderr)

    def test_spaced_policy_key_fails_without_appending_policy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            skill = self.make_skill(
                root,
                "brainstorming",
                "policy :\n  allow_implicit_invocation: true\n",
            )
            metadata_path = skill / "agents" / "openai.yaml"
            before = metadata_path.read_bytes()

            result = self.run_script(root)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported policy key", result.stderr)
            self.assertEqual(metadata_path.read_bytes(), before)

    def test_apply_preserves_crlf_in_unrelated_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            skill = self.make_skill(
                root,
                "brainstorming",
                "interface:\r\n"
                "  display_name: Brainstorming\r\n"
                "policy:\r\n"
                "  allow_implicit_invocation: true\r\n",
            )
            metadata_path = skill / "agents" / "openai.yaml"

            result = self.run_script(root)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                metadata_path.read_bytes(),
                b"interface:\r\n"
                b"  display_name: Brainstorming\r\n"
                b"policy:\r\n"
                b"  allow_implicit_invocation: false\r\n",
            )

    def test_check_reports_number_of_discovered_skills(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_complete_fixture(root)
            applied = self.run_script(root)
            self.assertEqual(applied.returncode, 0, applied.stderr)

            result = self.run_script(root, check=True)

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("checked 3 skill policies; no drift", result.stdout)

    def test_noncanonical_invocation_keys_fail_without_modifying_metadata(self) -> None:
        metadata_values = (
            "policy:\n    allow_implicit_invocation: null\n",
            'policy:\n  "allow_implicit_invocation": null\n',
        )
        for metadata in metadata_values:
            with self.subTest(metadata=metadata), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                self.make_skill(root, "systematic-debugging")
                self.make_skill(root, "verification-before-completion")
                skill = self.make_skill(root, "brainstorming", metadata)
                metadata_path = skill / "agents" / "openai.yaml"
                before = metadata_path.read_bytes()

                result = self.run_script(root)

                self.assertNotEqual(result.returncode, 0)
                self.assertIn("unsupported allow_implicit_invocation", result.stderr)
                self.assertEqual(metadata_path.read_bytes(), before)

    def test_quoted_policy_key_fails_without_appending_policy(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            self.make_skill(root, "systematic-debugging")
            self.make_skill(root, "verification-before-completion")
            skill = self.make_skill(
                root,
                "brainstorming",
                '"policy":\n  allow_implicit_invocation: true\n',
            )
            metadata_path = skill / "agents" / "openai.yaml"
            before = metadata_path.read_bytes()

            result = self.run_script(root)

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("unsupported policy key", result.stderr)
            self.assertEqual(metadata_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
