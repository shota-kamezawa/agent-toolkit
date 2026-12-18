"""Tests for skills/github-issue-effort/ (SKILL.md, rubric.md, issue_effort.py)."""

import importlib.util
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "skills" / "github-issue-effort"
SKILL_DIR = PKG_DIR / "skills" / "github-issue-effort"
SKILL_MD_PATH = SKILL_DIR / "SKILL.md"
RUBRIC_PATH = SKILL_DIR / "references" / "rubric.md"
SCRIPT_PATH = SKILL_DIR / "scripts" / "issue_effort.py"


def _load_effort_module():
    spec = importlib.util.spec_from_file_location("issue_effort", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["issue_effort"] = module
    spec.loader.exec_module(module)
    return module


effort_mod = _load_effort_module()


def _make_graphql_issue_node(
    number: int,
    title: str = "Sample issue",
    body: str = "Detailed requirements and acceptance criteria for this issue.",
    state: str = "OPEN",
    state_reason=None,
    labels=None,
    comments=None,
    comments_total=None,
):
    label_nodes = [{"name": name} for name in (labels or [])]
    comment_nodes = comments or []
    total = len(comment_nodes) if comments_total is None else comments_total
    return {
        "__typename": "Issue",
        "number": number,
        "title": title,
        "body": body,
        "state": state,
        "stateReason": state_reason,
        "url": f"https://github.com/owner/repo/issues/{number}",
        "createdAt": "2026-12-01T00:00:00Z",
        "updatedAt": "2026-12-01T01:00:00Z",
        "labels": {"nodes": label_nodes},
        "comments": {"totalCount": total, "nodes": comment_nodes},
    }


class TestPackageMetadataAndDocs(unittest.TestCase):
    def test_required_package_files_exist_and_no_root_plugin_json(self) -> None:
        for path in (
            PKG_DIR / ".antigravity-plugin" / "plugin.json",
            PKG_DIR / "README.md",
            SKILL_MD_PATH,
            RUBRIC_PATH,
            SCRIPT_PATH,
        ):
            self.assertTrue(path.is_file(), f"Missing required file: {path}")
        self.assertFalse(
            (PKG_DIR / "plugin.json").exists(),
            "Package must place plugin.json under .antigravity-plugin/ to avoid APM Claude parking",
        )
        self.assertFalse((PKG_DIR / "apm.yml").exists())

        pkg_readme = (PKG_DIR / "README.md").read_text(encoding="utf-8")
        for token in (
            "agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/github-issue-effort",
            "claude plugin install github-issue-effort@agent-toolkit",
            "gh skill install shota-kamezawa/agent-toolkit github-issue-effort",
            "apm install -g --target antigravity,claude github-issue-effort@agent-toolkit",
        ):
            self.assertIn(token, pkg_readme)

    def test_skill_frontmatter_relative_links_and_label_specs(self) -> None:
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        self.assertIsNotNone(match, "SKILL.md must begin with YAML frontmatter")
        assert match is not None
        frontmatter = match.group(1)

        name_match = re.search(r"^name:\s*(.+)$", frontmatter, re.MULTILINE)
        self.assertIsNotNone(name_match)
        assert name_match is not None
        self.assertEqual(name_match.group(1).strip(), "github-issue-effort")

        desc_match = re.search(r"^description:\s*(.+)$", frontmatter, re.MULTILINE)
        self.assertIsNotNone(desc_match)
        assert desc_match is not None
        self.assertTrue(len(desc_match.group(1).strip()) > 0)

        rel_links = re.findall(r"\]\((\./[^)#]+)\)", text)
        self.assertIn("./references/rubric.md", rel_links)
        self.assertIn("./scripts/issue_effort.py", rel_links)
        for rel in rel_links:
            target = (SKILL_DIR / rel).resolve()
            self.assertTrue(
                target.exists(), f"Broken relative link in SKILL.md: {rel}"
            )

        for token in ("effort/S", "effort/M", "effort/L", "#0E8A16", "#FBCA04", "#D93F0B"):
            self.assertIn(token, text)

        pkg_readme = (PKG_DIR / "README.md").read_text(encoding="utf-8")
        rubric_text = RUBRIC_PATH.read_text(encoding="utf-8")
        for spec in effort_mod.EFFORT_LABELS:
            self.assertLessEqual(len(spec.description), 100)
            self.assertIn(spec.description, text)
            self.assertIn(spec.description, pkg_readme)

        for legacy_term in ("軽量モデル", "低難易度", "高難易度", "swarm"):
            self.assertNotIn(legacy_term, text.lower())
            self.assertNotIn(legacy_term, rubric_text.lower())
            self.assertNotIn(legacy_term, pkg_readme.lower())

        root_readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("github-issue-effort", root_readme)


class TestLabelAnalysisAndEnsure(unittest.TestCase):
    def test_label_specs_match_requirements(self) -> None:
        specs = {s.name: s for s in effort_mod.EFFORT_LABELS}
        self.assertEqual(set(specs.keys()), {"effort/S", "effort/M", "effort/L"})
        self.assertEqual(specs["effort/S"].color, "0E8A16")
        self.assertEqual(specs["effort/M"].color, "FBCA04")
        self.assertEqual(specs["effort/L"].color, "D93F0B")
        self.assertEqual(
            specs["effort/S"].description,
            "小規模（既存構造内で完結する局所的な変更）",
        )
        self.assertEqual(
            specs["effort/M"].description,
            "中規模・標準（分割せず着手できる1つの機能・責務単位）",
        )
        self.assertEqual(
            specs["effort/L"].description,
            "大規模（直接着手せず Sub-issue 等の S/M へ分解が必要）",
        )

    def test_analyze_labels_missing_matched_mismatched_and_other(self) -> None:
        existing = [
            {
                "name": "effort/S",
                "color": "0e8a16",
                "description": effort_mod.EFFORT_LABEL_MAP["effort/S"].description,
            },
            {
                "name": "effort/M",
                "color": "111111",
                "description": "custom desc",
            },
            {
                "name": "effort/XL",
                "color": "ffffff",
                "description": "extra",
            },
            {"name": "bug", "color": "d73a4a", "description": "Bug"},
        ]
        res = effort_mod.analyze_labels(existing)
        self.assertFalse(res["ready"])
        self.assertEqual([x["name"] for x in res["matched"]], ["effort/S"])
        self.assertEqual([x["name"] for x in res["missing"]], ["effort/L"])
        self.assertEqual([x["name"] for x in res["mismatched"]], ["effort/M"])
        self.assertEqual([x["name"] for x in res["other_effort_labels"]], ["effort/XL"])

    def test_list_repo_labels_flattens_slurped_pages(self) -> None:
        slurped = json.dumps(
            [
                [{"name": "bug", "color": "d73a4a", "description": "Bug"}],
                [{"name": "effort/S", "color": "0e8a16", "description": None}],
            ]
        )
        with mock.patch.object(effort_mod, "run_gh", return_value=slurped):
            labels = effort_mod.list_repo_labels("owner", "repo")
        self.assertEqual(len(labels), 2)
        self.assertEqual(labels[1]["name"], "effort/S")
        self.assertEqual(labels[1]["color"], "0E8A16")
        self.assertEqual(labels[1]["description"], "")

    def test_ensure_labels_dry_run_and_apply(self) -> None:
        existing = [
            {
                "name": "effort/M",
                "color": "000000",
                "description": "old",
            }
        ]
        with mock.patch.object(
            effort_mod, "list_repo_labels", return_value=existing
        ), mock.patch.object(effort_mod, "run_gh") as run_mock:
            dry = effort_mod.ensure_labels("owner", "repo", apply=False)
            self.assertTrue(dry["dry_run"])
            self.assertEqual(
                [x["name"] for x in dry["planned_create"]],
                ["effort/S", "effort/L"],
            )
            self.assertEqual(dry["planned_update"], [])
            run_mock.assert_not_called()

            applied = effort_mod.ensure_labels(
                "owner", "repo", apply=True, update_existing=True
            )
            self.assertFalse(applied["dry_run"])
            self.assertEqual(applied["created"], ["effort/S", "effort/L"])
            self.assertEqual(applied["updated"], ["effort/M"])
            self.assertEqual(run_mock.call_count, 3)


class TestFetchAndClassification(unittest.TestCase):
    def test_parse_issue_numbers_valid_and_invalid(self) -> None:
        self.assertEqual(
            effort_mod.parse_issue_numbers(["12, 15", "#20 12"]),
            [12, 15, 20],
        )
        with self.assertRaises(ValueError):
            effort_mod.parse_issue_numbers(["abc"])
        with self.assertRaises(ValueError):
            effort_mod.parse_issue_numbers(["0"])

    def test_fetch_issues_by_state_paginates_all_pages(self) -> None:
        page1 = {
            "data": {
                "repository": {
                    "issues": {
                        "totalCount": 3,
                        "pageInfo": {"hasNextPage": True, "endCursor": "CUR1"},
                        "nodes": [
                            _make_graphql_issue_node(1, "First"),
                            _make_graphql_issue_node(2, "Second"),
                        ],
                    }
                }
            }
        }
        page2 = {
            "data": {
                "repository": {
                    "issues": {
                        "totalCount": 3,
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [_make_graphql_issue_node(3, "Third")],
                    }
                }
            }
        }
        with mock.patch.object(
            effort_mod, "run_graphql", side_effect=[page1, page2]
        ) as gql_mock:
            records, total = effort_mod.fetch_issues_by_state(
                "owner", "repo", state="all", page_size=2
            )
        self.assertEqual(total, 3)
        self.assertEqual([r.number for r in records], [1, 2, 3])
        self.assertEqual(gql_mock.call_count, 2)
        self.assertEqual(gql_mock.call_args_list[0][0][1]["after"], None)
        self.assertEqual(gql_mock.call_args_list[1][0][1]["after"], "CUR1")

    def test_fetch_issues_by_numbers_excludes_prs_and_tracks_not_found(self) -> None:
        resp = {
            "data": {
                "repository": {
                    "item_0": _make_graphql_issue_node(10, "Real issue"),
                    "item_1": {
                        "__typename": "PullRequest",
                        "number": 11,
                        "title": "Some PR",
                        "url": "https://github.com/owner/repo/pull/11",
                    },
                    "item_2": None,
                }
            },
            "errors": [
                {"type": "NOT_FOUND", "message": "Could not resolve to an issue or pull request"}
            ],
        }
        # Simulate real `gh api graphql` behavior: non-zero exit code with partial JSON on stdout
        fake_proc = subprocess.CompletedProcess(
            args=["gh", "api", "graphql", "--input", "-"],
            returncode=1,
            stdout=json.dumps(resp),
            stderr="gh: Could not resolve to an issue or pull request with the number of 999.",
        )
        with mock.patch.object(effort_mod, "_run_gh_raw", return_value=fake_proc):
            issues, prs, not_found = effort_mod.fetch_issues_by_numbers(
                "owner", "repo", [10, 11, 999]
            )
        self.assertEqual([i.number for i in issues], [10])
        self.assertEqual([p["number"] for p in prs], [11])
        self.assertEqual(not_found, [999])

    def test_classify_fetched_issues_edge_cases(self) -> None:
        issues = [
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(1, "Open unlabeled", body="Full detail body here.")
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(2, "Open labeled", labels=["effort/M"])
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(
                    3, "Open duplicate effort", labels=["effort/S", "effort/L"]
                )
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(
                    4, "Closed not planned", state="CLOSED", state_reason="NOT_PLANNED"
                )
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(
                    5,
                    "Closed duplicate label",
                    state="CLOSED",
                    state_reason="COMPLETED",
                    labels=["duplicate"],
                )
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(
                    6,
                    "Open with duplicate label not closed",
                    state="OPEN",
                    labels=["duplicate"],
                )
            ),
            effort_mod._parse_issue_node(
                _make_graphql_issue_node(
                    7,
                    "Closed completed with short body",
                    body="",
                    state="CLOSED",
                    state_reason="COMPLETED",
                    comments=[],
                    comments_total=0,
                )
            ),
        ]

        # Default: skip single-labeled (#2) and non-planned closed (#4, #5);
        # keep duplicate effort (#3) with warning for normalization.
        to_eval, skipped, warnings = effort_mod.classify_fetched_issues(issues)
        self.assertEqual([i.number for i in to_eval], [1, 3, 6, 7])
        self.assertEqual(
            {s.number: s.skip_reason for s in skipped},
            {
                2: "already_labeled",
                4: "closed_not_planned",
                5: "closed_non_planned_label:duplicate",
            },
        )
        self.assertTrue(any("#3" in w for w in warnings))
        issue7 = [i for i in to_eval if i.number == 7][0]
        self.assertEqual(issue7.info_sufficient_hint, "insufficient")

        # --unlabeled-only skips both #2 and #3
        to_eval_unlabeled, _, _ = effort_mod.classify_fetched_issues(
            issues, unlabeled_only=True
        )
        self.assertEqual([i.number for i in to_eval_unlabeled], [1, 6, 7])

        # --re-evaluate + --include-non-planned includes all 7
        to_eval_all, skipped_all, _ = effort_mod.classify_fetched_issues(
            issues, re_evaluate=True, include_non_planned=True
        )
        self.assertEqual(len(to_eval_all), 7)
        self.assertEqual(skipped_all, [])

        # --limit truncates to_evaluate
        to_eval_lim, _, _ = effort_mod.classify_fetched_issues(issues, limit=2)
        self.assertEqual([i.number for i in to_eval_lim], [1, 3])


class TestApplyPlanAndCli(unittest.TestCase):
    def test_build_apply_actions_all_transitions(self) -> None:
        items = [
            {
                "number": 1,
                "title": "Add new",
                "state": "OPEN",
                "current_effort_labels": [],
                "decision": "effort/S",
                "reason": "Small typo fix",
            },
            {
                "number": 2,
                "title": "Replace existing",
                "state": "OPEN",
                "current_effort_labels": ["effort/S"],
                "decision": "effort/M",
                "reason": "Scope expanded",
            },
            {
                "number": 3,
                "title": "Same decision noop",
                "state": "CLOSED",
                "state_reason": "COMPLETED",
                "current_effort_labels": ["effort/M"],
                "decision": "effort/M",
                "reason": "Unchanged",
            },
            {
                "number": 4,
                "title": "Normalize duplicate keeping target",
                "state": "OPEN",
                "current_effort_labels": ["effort/S", "effort/M"],
                "decision": "effort/M",
                "reason": "Remove duplicate effort/S",
            },
            {
                "number": 5,
                "title": "Normalize duplicate to new",
                "state": "OPEN",
                "current_effort_labels": ["effort/S", "effort/M"],
                "decision": "effort/L",
                "reason": "Requires decomposition into sub-issues",
            },
            {
                "number": 6,
                "title": "Skip not planned",
                "state": "CLOSED",
                "state_reason": "NOT_PLANNED",
                "current_effort_labels": [],
                "decision": "skip",
                "reason": "NOT_PLANNED",
            },
            {
                "number": 7,
                "title": "Need info",
                "state": "OPEN",
                "current_effort_labels": [],
                "decision": "needs_review",
                "reason": "Empty body",
            },
        ]
        actions = effort_mod.build_apply_actions(items)
        by_num = {a.number: a for a in actions}

        self.assertEqual(by_num[1].action, "add")
        self.assertEqual(by_num[1].add_labels, ["effort/S"])
        self.assertEqual(by_num[1].remove_labels, [])

        self.assertEqual(by_num[2].action, "replace")
        self.assertEqual(by_num[2].add_labels, ["effort/M"])
        self.assertEqual(by_num[2].remove_labels, ["effort/S"])

        self.assertEqual(by_num[3].action, "noop")
        self.assertEqual(by_num[3].add_labels, [])
        self.assertEqual(by_num[3].remove_labels, [])

        self.assertEqual(by_num[4].action, "normalize")
        self.assertEqual(by_num[4].add_labels, [])
        self.assertEqual(by_num[4].remove_labels, ["effort/S"])

        self.assertEqual(by_num[5].action, "normalize")
        self.assertEqual(by_num[5].add_labels, ["effort/L"])
        self.assertEqual(by_num[5].remove_labels, ["effort/S", "effort/M"])

        self.assertEqual(by_num[6].action, "skip")
        self.assertEqual(by_num[7].action, "needs_review")

    def test_build_apply_actions_rejects_invalid_decision_or_duplicate_number(self) -> None:
        with self.assertRaises(ValueError):
            effort_mod.build_apply_actions(
                [{"number": 1, "decision": "effort/XL", "reason": "bad"}]
            )
        with self.assertRaises(ValueError):
            effort_mod.build_apply_actions(
                [
                    {"number": 1, "decision": "effort/S", "reason": "a"},
                    {"number": 1, "decision": "effort/M", "reason": "b"},
                ]
            )

    def test_execute_apply_dry_run_vs_apply_and_error_handling(self) -> None:
        actions = effort_mod.build_apply_actions(
            [
                {
                    "number": 1,
                    "title": "A | B\nC",
                    "state": "OPEN",
                    "current_effort_labels": [],
                    "decision": "effort/S",
                    "reason": "Simple | quick",
                },
                {
                    "number": 2,
                    "title": "Replace",
                    "state": "OPEN",
                    "current_effort_labels": ["effort/S"],
                    "decision": "effort/M",
                    "reason": "Bigger",
                },
                {
                    "number": 3,
                    "title": "Noop",
                    "state": "OPEN",
                    "current_effort_labels": ["effort/L"],
                    "decision": "effort/L",
                    "reason": "Same",
                },
            ]
        )

        # Dry run must not invoke gh
        with mock.patch.object(effort_mod, "run_gh") as run_mock:
            dry = effort_mod.execute_apply_actions("owner", "repo", actions, apply=False)
            run_mock.assert_not_called()
            self.assertTrue(dry["dry_run"])
            self.assertTrue(dry["ok"])
            md = effort_mod.format_plan_markdown(dry)
            self.assertIn("A \\| B C", md)
            self.assertIn("Simple \\| quick", md)

        # Apply mode calls gh issue edit only for #1 and #2
        with mock.patch.object(
            effort_mod,
            "run_gh",
            side_effect=["", effort_mod.GhCliError("HTTP 403")],
        ) as run_mock:
            res = effort_mod.execute_apply_actions("owner", "repo", actions, apply=True)
            self.assertFalse(res["ok"])
            self.assertEqual(res["counts"]["applied"], 1)
            self.assertEqual(res["counts"]["errors"], 1)
            self.assertEqual(run_mock.call_count, 2)
            self.assertEqual(
                run_mock.call_args_list[0][0][0],
                ["issue", "edit", "1", "--repo", "owner/repo", "--add-label", "effort/S"],
            )
            self.assertEqual(
                run_mock.call_args_list[1][0][0],
                [
                    "issue",
                    "edit",
                    "2",
                    "--repo",
                    "owner/repo",
                    "--add-label",
                    "effort/M",
                    "--remove-label",
                    "effort/S",
                ],
            )

    def test_gh_error_formatting_and_missing_binary(self) -> None:
        with mock.patch.object(effort_mod.shutil, "which", return_value=None):
            with self.assertRaises(effort_mod.GhNotFoundError):
                effort_mod.find_gh()

        self.assertIn(
            "gh auth login",
            effort_mod._format_gh_error(["api"], "not logged into any hosts", 1),
        )
        self.assertIn(
            "権限",
            effort_mod._format_gh_error(["issue", "edit"], "HTTP 403 Forbidden", 1),
        )
        self.assertIn(
            "レートリミット",
            effort_mod._format_gh_error(["api"], "API rate limit exceeded", 1),
        )

    def test_cli_apply_dry_run_from_file(self) -> None:
        plan = {
            "repo": "owner/repo",
            "items": [
                {
                    "number": 17,
                    "title": "New skill",
                    "state": "OPEN",
                    "current_effort_labels": [],
                    "decision": "effort/M",
                    "reason": "Single feature unit deliverable without splitting",
                }
            ],
        }
        with tempfile.TemporaryDirectory() as tmp:
            plan_path = Path(tmp) / "plan.json"
            plan_path.write_text(json.dumps(plan), encoding="utf-8")
            buf = io.StringIO()
            with mock.patch("sys.stdout", buf):
                rc = effort_mod.main(
                    ["apply", "--plan", str(plan_path), "--format", "json"]
                )
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["dry_run"])
        self.assertEqual(data["counts"]["add"], 1)


if __name__ == "__main__":
    unittest.main()
