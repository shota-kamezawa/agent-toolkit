"""Tests for skills/agy-executor-audit/ (plugin.json, README.md, SKILL.md)."""

import json
from pathlib import Path
import re
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "skills" / "agy-executor-audit"
SKILL_DIR = PKG_DIR / "skills" / "agy-executor-audit"
SKILL_MD_PATH = SKILL_DIR / "SKILL.md"
PLUGIN_JSON_PATH = PKG_DIR / ".antigravity-plugin" / "plugin.json"
PKG_README_PATH = PKG_DIR / "README.md"
ROOT_README_PATH = REPO_ROOT / "README.md"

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


class TestAgyExecutorAuditPackage(unittest.TestCase):
    def test_required_files_exist(self) -> None:
        for path in (PLUGIN_JSON_PATH, PKG_README_PATH, SKILL_MD_PATH):
            self.assertTrue(path.is_file(), f"Missing required file: {path}")
        self.assertFalse((PKG_DIR / "plugin.json").exists())
        self.assertFalse((PKG_DIR / "apm.yml").exists())

    def test_plugin_json_is_valid_antigravity_manifest(self) -> None:
        data = json.loads(PLUGIN_JSON_PATH.read_text(encoding="utf-8"))
        self.assertIsInstance(data, dict)
        self.assertEqual(data.get("name"), "agy-executor-audit")
        self.assertTrue(data.get("displayName"))
        self.assertTrue(data.get("version"))
        self.assertTrue(data.get("description"))
        unknown_keys = set(data.keys()) - ALLOWED_PLUGIN_JSON_KEYS
        self.assertEqual(unknown_keys, set(), f"Unknown plugin.json keys: {unknown_keys}")

    def test_skill_frontmatter_and_relative_links(self) -> None:
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        self.assertIsNotNone(match, "SKILL.md must begin with YAML frontmatter")
        assert match is not None
        frontmatter = match.group(1)

        name_match = re.search(r"^name:\s*(.+)$", frontmatter, re.MULTILINE)
        self.assertIsNotNone(name_match)
        assert name_match is not None
        self.assertEqual(name_match.group(1).strip(), "agy-executor-audit")

        desc_match = re.search(r"^description:\s*(.+)$", frontmatter, re.MULTILINE)
        self.assertIsNotNone(desc_match)
        assert desc_match is not None
        self.assertTrue(len(desc_match.group(1).strip()) > 0)

        for rel in re.findall(r"\]\((\./[^)#]+)\)", text):
            target = (SKILL_DIR / rel).resolve()
            self.assertTrue(
                target.exists(), f"Broken relative link in SKILL.md: {rel}"
            )

    def test_skill_covers_all_required_audit_criteria_and_remediation_policy(self) -> None:
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        required_tokens = (
            "異種モデル",
            "同系列モデル",
            "過剰ハーネス",
            "Step 0",
            "最小設計ブリーフ",
            "局所的・自明な変更",
            "git diff",
            "スコープ逸脱",
            "ついでリファクタリング",
            "What コメント",
            "装飾バナー",
            "絵文字",
            "翻訳調",
            "肥大化",
            "過剰設計",
            "@unchecked Sendable",
            "nonisolated(unsafe)",
            "as any",
            "@ts-ignore",
            "# type: ignore",
            "# noqa",
            "unsafe",
            "#[allow(...)]",
            "テストの形骸化",
            "無断緩和",
            "AGENTS.md",
            "docs/architecture.md",
            "mise.toml",
            "package.json",
            "Makefile",
            "Orchestrator",
            "Executor",
            "曖昧なリライト指示を Executor に戻さず",
        )
        for token in required_tokens:
            self.assertIn(token, text, f"Missing required audit guidance token: {token}")

    def test_readmes_document_agy_plugin_install_and_listing(self) -> None:
        pkg_readme = PKG_README_PATH.read_text(encoding="utf-8")
        self.assertIn(
            "agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/agy-executor-audit",
            pkg_readme,
        )
        self.assertIn("../../README.md#", pkg_readme)
        self.assertNotIn("git clone", pkg_readme)

        root_readme = ROOT_README_PATH.read_text(encoding="utf-8")
        self.assertIn("`agy-executor-audit`", root_readme)
        self.assertIn("./skills/agy-executor-audit/", root_readme)


if __name__ == "__main__":
    unittest.main()
