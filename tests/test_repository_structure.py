"""Repository-wide structure, manifest, and marketplace consistency tests."""

import json
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOKS_DIR = REPO_ROOT / "hooks"
SKILLS_DIR = REPO_ROOT / "skills"
MARKETPLACE_PATH = REPO_ROOT / ".claude-plugin" / "marketplace.json"

ALLOWED_PLUGIN_JSON_KEYS = {
    "name",
    "displayName",
    "version",
    "description",
    "logo",
    "suggestedPrompts",
    "author",
    "homepage",
    "repository",
    "disabled",
}


class TestRepositoryStructure(unittest.TestCase):
    def test_legacy_packages_directory_removed(self) -> None:
        self.assertFalse((REPO_ROOT / "packages").exists())
        self.assertTrue(HOOKS_DIR.is_dir())
        self.assertTrue(SKILLS_DIR.is_dir())

    def test_all_packages_follow_antigravity_plugin_conventions(self) -> None:
        hook_dirs = sorted(p for p in HOOKS_DIR.iterdir() if p.is_dir())
        skill_dirs = sorted(p for p in SKILLS_DIR.iterdir() if p.is_dir())
        self.assertGreater(len(hook_dirs), 0)
        self.assertGreater(len(skill_dirs), 0)

        for kind, pkg_dir in [("hook", d) for d in hook_dirs] + [
            ("skill", d) for d in skill_dirs
        ]:
            manifest_path = pkg_dir / ".antigravity-plugin" / "plugin.json"
            self.assertTrue(
                manifest_path.is_file(), f"Missing manifest: {manifest_path}"
            )
            self.assertFalse(
                (pkg_dir / "plugin.json").exists(),
                f"Root plugin.json must not exist in {pkg_dir}",
            )
            self.assertFalse(
                (pkg_dir / "apm.yml").exists(),
                f"apm.yml must not exist in {pkg_dir}",
            )
            self.assertFalse(
                (pkg_dir / ".apm").exists(),
                f".apm/ must not exist in {pkg_dir}",
            )
            self.assertTrue(
                (pkg_dir / "README.md").is_file(), f"Missing README in {pkg_dir}"
            )

            data = json.loads(manifest_path.read_text(encoding="utf-8"))
            self.assertEqual(data.get("name"), pkg_dir.name)
            self.assertTrue(data.get("version"))
            self.assertTrue(data.get("description"))
            unknown_keys = set(data.keys()) - ALLOWED_PLUGIN_JSON_KEYS
            self.assertEqual(
                unknown_keys,
                set(),
                f"Unknown keys in {manifest_path}: {unknown_keys}",
            )

            if kind == "hook":
                self.assertTrue(
                    (pkg_dir / "hooks.json").is_file(),
                    f"Hook package missing hooks.json: {pkg_dir}",
                )
            else:
                self.assertTrue(
                    (pkg_dir / "skills" / pkg_dir.name / "SKILL.md").is_file(),
                    f"Skill package missing skills/{pkg_dir.name}/SKILL.md: {pkg_dir}",
                )

    def test_claude_marketplace_matches_generic_packages(self) -> None:
        self.assertTrue(MARKETPLACE_PATH.is_file())
        marketplace = json.loads(MARKETPLACE_PATH.read_text(encoding="utf-8"))
        self.assertEqual(marketplace.get("name"), "agent-toolkit")
        self.assertTrue(marketplace.get("owner", {}).get("name"))

        plugins = marketplace.get("plugins")
        self.assertIsInstance(plugins, list)
        expected_generic = sorted(
            d.name
            for root in (HOOKS_DIR, SKILLS_DIR)
            for d in root.iterdir()
            if d.is_dir() and not d.name.startswith("agy-")
        )
        listed_names = sorted(entry["name"] for entry in plugins)
        self.assertEqual(listed_names, expected_generic)

        for entry in plugins:
            self.assertFalse(
                entry["name"].startswith("agy-"),
                f"Antigravity-only package must not be in Claude marketplace: {entry['name']}",
            )
            source_dir = (REPO_ROOT / entry["source"]).resolve()
            self.assertTrue(
                source_dir.is_dir(),
                f"Marketplace source directory not found: {entry['source']}",
            )
            manifest = json.loads(
                (source_dir / ".antigravity-plugin" / "plugin.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(entry["name"], manifest["name"])
            self.assertEqual(entry["version"], manifest["version"])
            self.assertEqual(entry["description"], manifest["description"])

    def test_no_stale_packages_paths_in_docs_and_clone_consolidated(self) -> None:
        root_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("packages/", root_readme)
        self.assertIn("git clone", root_readme)

        for root in (HOOKS_DIR, SKILLS_DIR):
            for pkg_dir in sorted(p for p in root.iterdir() if p.is_dir()):
                pkg_readme = (pkg_dir / "README.md").read_text(encoding="utf-8")
                self.assertNotIn(
                    "packages/",
                    pkg_readme,
                    f"Stale packages/ reference in {pkg_dir / 'README.md'}",
                )
                self.assertNotIn(
                    "git clone",
                    pkg_readme,
                    f"Duplicate git clone instructions in {pkg_dir / 'README.md'}",
                )
                self.assertIn(
                    "../../README.md#",
                    pkg_readme,
                    f"Missing root README link in {pkg_dir / 'README.md'}",
                )


if __name__ == "__main__":
    unittest.main()
