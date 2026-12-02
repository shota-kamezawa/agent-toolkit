#!/usr/bin/env python3
"""GitHub Issue effort estimation and labeling helper CLI.

Uses only the Python 3.9+ standard library and the local GitHub CLI (`gh`).
Strictly scoped to GitHub Issues (Pull Requests are excluded).
"""

import argparse
from dataclasses import asdict, dataclass, field
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple

DEFAULT_TIMEOUT_SECONDS = 60
DEFAULT_PAGE_SIZE = 50
DEFAULT_MAX_COMMENTS = 30
ISSUE_BATCH_CHUNK_SIZE = 25
INSUFFICIENT_BODY_MIN_CHARS = 20

EFFORT_PREFIX = "effort/"
NON_PLANNED_LABELS = frozenset({"duplicate", "invalid", "wontfix"})
VALID_EFFORT_DECISIONS = frozenset({"effort/S", "effort/M", "effort/L"})
VALID_PLAN_DECISIONS = frozenset(
    {"effort/S", "effort/M", "effort/L", "skip", "needs_review"}
)
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@dataclass(frozen=True)
class LabelSpec:
    name: str
    color: str
    description: str


EFFORT_LABELS: Tuple[LabelSpec, ...] = (
    LabelSpec(
        name="effort/S",
        color="0E8A16",
        description="小規模・低難易度（局所的な修正・軽量モデルや短時間で完結）",
    ),
    LabelSpec(
        name="effort/M",
        color="FBCA04",
        description="中規模（単一モデルで設計〜実装・テストまで完結可能）",
    ),
    LabelSpec(
        name="effort/L",
        color="D93F0B",
        description="大規模・高難易度（swarm での並列・分割開発を推奨）",
    ),
)

EFFORT_LABEL_MAP: Dict[str, LabelSpec] = {
    spec.name: spec for spec in EFFORT_LABELS
}


class GhCliError(RuntimeError):
    """Raised when `gh` CLI is unavailable, unauthenticated, or returns an error."""


class GhNotFoundError(GhCliError):
    """Raised when the `gh` executable cannot be found in PATH."""


@dataclass
class IssueRecord:
    number: int
    title: str
    body: str
    state: str
    state_reason: Optional[str]
    url: str
    created_at: str
    updated_at: str
    labels: List[str] = field(default_factory=list)
    current_effort_labels: List[str] = field(default_factory=list)
    has_duplicate_effort: bool = False
    comments_total: int = 0
    comments_truncated: bool = False
    comments: List[Dict[str, Any]] = field(default_factory=list)
    info_sufficient_hint: str = "ok"


@dataclass
class SkippedIssue:
    number: int
    title: str
    state: str
    state_reason: Optional[str]
    url: str
    current_effort_labels: List[str]
    skip_reason: str


@dataclass
class ApplyAction:
    number: int
    title: str
    state: str
    state_reason: Optional[str]
    current_effort_labels: List[str]
    decision: str
    action: str
    add_labels: List[str]
    remove_labels: List[str]
    reason: str
    confidence: str = "high"
    applied: bool = False
    error: Optional[str] = None


ISSUES_PAGE_QUERY = """
query(
  $owner: String!,
  $name: String!,
  $states: [IssueState!],
  $first: Int!,
  $after: String,
  $commentsFirst: Int!
) {
  repository(owner: $owner, name: $name) {
    issues(
      first: $first,
      after: $after,
      states: $states,
      orderBy: {field: CREATED_AT, direction: ASC}
    ) {
      totalCount
      pageInfo {
        hasNextPage
        endCursor
      }
      nodes {
        number
        title
        body
        state
        stateReason
        url
        createdAt
        updatedAt
        labels(first: 100) {
          nodes {
            name
          }
        }
        comments(first: $commentsFirst) {
          totalCount
          nodes {
            author {
              login
            }
            body
            createdAt
          }
        }
      }
    }
  }
}
""".strip()


def normalize_color(color: str) -> str:
    return (color or "").strip().lstrip("#").upper()


def is_effort_label(label_name: str) -> bool:
    return label_name.lower().startswith(EFFORT_PREFIX)


def find_gh() -> str:
    gh_path = shutil.which("gh")
    if not gh_path:
        raise GhNotFoundError(
            "`gh` CLI が見つかりません。GitHub CLI をインストールし、"
            "`gh auth login` で認証してから再実行してください。"
        )
    return gh_path


def _format_gh_error(args: Sequence[str], stderr: str, returncode: int) -> str:
    msg = (stderr or "").strip()
    lower = msg.lower()
    if (
        "not logged into" in lower
        or "gh auth login" in lower
        or "http 401" in lower
        or "bad credentials" in lower
    ):
        return (
            "GitHub CLI の認証が必要です。`gh auth login` を実行してから再試行してください。\n"
            f"詳細: {msg}"
        )
    if (
        "http 403" in lower
        or "resource not accessible" in lower
        or "must have push access" in lower
        or "permission" in lower
    ):
        return (
            "対象リポジトリへの操作権限が不足しています（write / triage 権限を確認してください）。\n"
            f"詳細: {msg}"
        )
    if "rate limit" in lower:
        return (
            "GitHub API のレートリミットに到達しました。時間を置くか対象範囲を絞って再試行してください。\n"
            f"詳細: {msg}"
        )
    if "could not resolve to a repository" in lower or "http 404" in lower:
        return (
            "対象リポジトリまたはリソースが見つかりません。リポジトリ名とアクセス権限を確認してください。\n"
            f"詳細: {msg}"
        )
    cmd_str = "gh " + " ".join(args[:4])
    return f"`{cmd_str}` が終了コード {returncode} で失敗しました: {msg}"


def _run_gh_raw(
    args: Sequence[str],
    *,
    input_text: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    gh_bin = find_gh()
    try:
        return subprocess.run(
            [gh_bin] + list(args),
            input=input_text,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise GhCliError(
            f"`gh` コマンドがタイムアウトしました（{timeout}秒）: {' '.join(args[:4])}"
        ) from exc


def run_gh(
    args: Sequence[str],
    *,
    input_text: Optional[str] = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> str:
    proc = _run_gh_raw(args, input_text=input_text, timeout=timeout)
    if proc.returncode != 0:
        raise GhCliError(_format_gh_error(args, proc.stderr, proc.returncode))
    return proc.stdout


def run_graphql(
    query: str,
    variables: Dict[str, Any],
    *,
    allow_not_found_errors: bool = False,
) -> Dict[str, Any]:
    payload = json.dumps({"query": query, "variables": variables})
    args = ["api", "graphql", "--input", "-"]
    proc = _run_gh_raw(args, input_text=payload)

    data: Optional[Dict[str, Any]] = None
    if proc.stdout and proc.stdout.strip():
        try:
            parsed = json.loads(proc.stdout)
            if isinstance(parsed, dict):
                data = parsed
        except json.JSONDecodeError:
            data = None

    if proc.returncode != 0:
        # `gh api graphql` exits non-zero when GraphQL `errors` is present even
        # if partial `data` was returned (e.g. NOT_FOUND on one alias in a batch).
        if allow_not_found_errors and data is not None and data.get("data") is not None:
            errors = data.get("errors") or []
            if errors and all(err.get("type") == "NOT_FOUND" for err in errors):
                return data
        raise GhCliError(_format_gh_error(args, proc.stderr, proc.returncode))

    if data is None:
        raise GhCliError("GraphQL レスポンスの JSON 解析に失敗しました。")

    errors = data.get("errors") or []
    if errors:
        non_ignorable = []
        for err in errors:
            if allow_not_found_errors and err.get("type") == "NOT_FOUND":
                continue
            non_ignorable.append(err.get("message") or str(err))
        if non_ignorable:
            raise GhCliError(
                "GraphQL API エラー: " + "; ".join(non_ignorable)
            )
    return data


def resolve_repo(repo_arg: Optional[str]) -> Tuple[str, str]:
    if repo_arg:
        repo = repo_arg.strip()
        if not REPO_RE.match(repo):
            raise ValueError(
                f"リポジトリ指定は `owner/repo` 形式で指定してください: {repo_arg!r}"
            )
        owner, name = repo.split("/", 1)
        return owner, name

    raw = run_gh(["repo", "view", "--json", "nameWithOwner"])
    try:
        info = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GhCliError(
            f"`gh repo view` の出力解析に失敗しました: {exc}"
        ) from exc
    name_with_owner = (info.get("nameWithOwner") or "").strip()
    if not REPO_RE.match(name_with_owner):
        raise GhCliError(
            "カレントディレクトリから GitHub リポジトリを特定できませんでした。"
            "`--repo owner/repo` を明示してください。"
        )
    owner, name = name_with_owner.split("/", 1)
    return owner, name


def list_repo_labels(owner: str, name: str) -> List[Dict[str, str]]:
    raw = run_gh(
        [
            "api",
            "--paginate",
            "--slurp",
            f"repos/{owner}/{name}/labels?per_page=100",
        ]
    )
    if not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise GhCliError(f"ラベル一覧の JSON 解析に失敗しました: {exc}") from exc

    items: List[Dict[str, Any]] = []
    if isinstance(parsed, list):
        for entry in parsed:
            if isinstance(entry, list):
                items.extend(entry)
            elif isinstance(entry, dict):
                items.append(entry)
    result: List[Dict[str, str]] = []
    for item in items:
        lbl_name = str(item.get("name") or "")
        if not lbl_name:
            continue
        result.append(
            {
                "name": lbl_name,
                "color": normalize_color(str(item.get("color") or "")),
                "description": str(item.get("description") or "").strip(),
            }
        )
    return result


def analyze_labels(existing_labels: Sequence[Dict[str, str]]) -> Dict[str, Any]:
    by_lower: Dict[str, Dict[str, str]] = {
        lbl["name"].lower(): lbl for lbl in existing_labels
    }
    matched: List[Dict[str, Any]] = []
    missing: List[Dict[str, Any]] = []
    mismatched: List[Dict[str, Any]] = []

    spec_lowers: Set[str] = {spec.name.lower() for spec in EFFORT_LABELS}

    for spec in EFFORT_LABELS:
        found = by_lower.get(spec.name.lower())
        if found is None:
            missing.append(
                {
                    "name": spec.name,
                    "color": spec.color,
                    "description": spec.description,
                }
            )
            continue

        diffs: List[str] = []
        if found["name"] != spec.name:
            diffs.append(f"name: {found['name']} != {spec.name}")
        if normalize_color(found["color"]) != spec.color:
            diffs.append(
                f"color: #{normalize_color(found['color'])} != #{spec.color}"
            )
        if found["description"].strip() != spec.description:
            diffs.append("description differs")

        if diffs:
            mismatched.append(
                {
                    "name": spec.name,
                    "expected": {
                        "name": spec.name,
                        "color": spec.color,
                        "description": spec.description,
                    },
                    "actual": found,
                    "diffs": diffs,
                }
            )
        else:
            matched.append(
                {
                    "name": spec.name,
                    "color": spec.color,
                    "description": spec.description,
                }
            )

    other_effort = [
        lbl
        for lbl in existing_labels
        if is_effort_label(lbl["name"]) and lbl["name"].lower() not in spec_lowers
    ]

    return {
        "matched": matched,
        "missing": missing,
        "mismatched": mismatched,
        "other_effort_labels": other_effort,
        "ready": len(missing) == 0,
    }


def ensure_labels(
    owner: str,
    name: str,
    *,
    apply: bool = False,
    update_existing: bool = False,
    only_names: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    repo = f"{owner}/{name}"
    existing = list_repo_labels(owner, name)
    analysis = analyze_labels(existing)

    allowed: Optional[Set[str]] = (
        {n.lower() for n in only_names} if only_names is not None else None
    )

    to_create = [
        item
        for item in analysis["missing"]
        if allowed is None or item["name"].lower() in allowed
    ]
    to_update = (
        [
            item
            for item in analysis["mismatched"]
            if allowed is None or item["name"].lower() in allowed
        ]
        if update_existing
        else []
    )

    created: List[str] = []
    updated: List[str] = []
    errors: List[Dict[str, str]] = []

    if apply:
        for item in to_create:
            try:
                run_gh(
                    [
                        "label",
                        "create",
                        item["name"],
                        "--repo",
                        repo,
                        "--color",
                        item["color"],
                        "--description",
                        item["description"],
                    ]
                )
                created.append(item["name"])
            except GhCliError as exc:
                errors.append({"name": item["name"], "error": str(exc)})

        for item in to_update:
            actual_name = item["actual"]["name"]
            expected = item["expected"]
            try:
                run_gh(
                    [
                        "label",
                        "edit",
                        actual_name,
                        "--repo",
                        repo,
                        "--name",
                        expected["name"],
                        "--color",
                        expected["color"],
                        "--description",
                        expected["description"],
                    ]
                )
                updated.append(expected["name"])
            except GhCliError as exc:
                errors.append({"name": expected["name"], "error": str(exc)})

    return {
        "repo": repo,
        "dry_run": not apply,
        "analysis": analysis,
        "planned_create": to_create,
        "planned_update": to_update,
        "created": created,
        "updated": updated,
        "errors": errors,
        "ok": len(errors) == 0,
    }


def parse_issue_numbers(raw_values: Sequence[str]) -> List[int]:
    numbers: List[int] = []
    seen: Set[int] = set()
    for raw in raw_values:
        for token in re.split(r"[\s,]+", raw.strip()):
            if not token:
                continue
            cleaned = token.lstrip("#")
            if not cleaned.isdigit() or int(cleaned) <= 0:
                raise ValueError(f"不正な Issue 番号です: {token!r}")
            num = int(cleaned)
            if num not in seen:
                seen.add(num)
                numbers.append(num)
    return numbers


def _parse_issue_node(node: Dict[str, Any]) -> IssueRecord:
    raw_labels = [
        str(lbl.get("name") or "")
        for lbl in ((node.get("labels") or {}).get("nodes") or [])
        if lbl and lbl.get("name")
    ]
    effort_labels = [lbl for lbl in raw_labels if is_effort_label(lbl)]

    comments_obj = node.get("comments") or {}
    comments_total = int(comments_obj.get("totalCount") or 0)
    raw_comments = comments_obj.get("nodes") or []
    comments: List[Dict[str, Any]] = []
    for cmt in raw_comments:
        if not cmt:
            continue
        author_obj = cmt.get("author") or {}
        comments.append(
            {
                "author": str(author_obj.get("login") or "unknown"),
                "body": str(cmt.get("body") or ""),
                "created_at": str(cmt.get("createdAt") or ""),
            }
        )

    body = str(node.get("body") or "")
    body_len = len(body.strip())
    info_hint = (
        "insufficient"
        if body_len < INSUFFICIENT_BODY_MIN_CHARS and comments_total == 0
        else "ok"
    )

    return IssueRecord(
        number=int(node["number"]),
        title=str(node.get("title") or ""),
        body=body,
        state=str(node.get("state") or "OPEN").upper(),
        state_reason=node.get("stateReason"),
        url=str(node.get("url") or ""),
        created_at=str(node.get("createdAt") or ""),
        updated_at=str(node.get("updatedAt") or ""),
        labels=raw_labels,
        current_effort_labels=effort_labels,
        has_duplicate_effort=len(effort_labels) > 1,
        comments_total=comments_total,
        comments_truncated=comments_total > len(comments),
        comments=comments,
        info_sufficient_hint=info_hint,
    )


def fetch_issues_by_state(
    owner: str,
    name: str,
    *,
    state: str = "open",
    max_comments: int = DEFAULT_MAX_COMMENTS,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_nodes: Optional[int] = None,
) -> Tuple[List[IssueRecord], int]:
    state_lower = state.lower()
    if state_lower == "open":
        states = ["OPEN"]
    elif state_lower == "closed":
        states = ["CLOSED"]
    elif state_lower == "all":
        states = ["OPEN", "CLOSED"]
    else:
        raise ValueError(f"不正な state 指定です: {state!r}")

    records: List[IssueRecord] = []
    cursor: Optional[str] = None
    total_count = 0

    while True:
        batch_first = page_size
        if max_nodes is not None:
            remaining = max_nodes - len(records)
            if remaining <= 0:
                break
            batch_first = min(batch_first, remaining)

        resp = run_graphql(
            ISSUES_PAGE_QUERY,
            {
                "owner": owner,
                "name": name,
                "states": states,
                "first": batch_first,
                "after": cursor,
                "commentsFirst": max_comments,
            },
        )
        repo_data = (resp.get("data") or {}).get("repository")
        if repo_data is None:
            raise GhCliError(f"リポジトリ `{owner}/{name}` を取得できませんでした。")
        issues_conn = repo_data.get("issues") or {}
        total_count = int(issues_conn.get("totalCount") or 0)

        for node in issues_conn.get("nodes") or []:
            if node:
                records.append(_parse_issue_node(node))

        page_info = issues_conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage"):
            break
        cursor = page_info.get("endCursor")
        if not cursor:
            break

    return records, total_count


def _build_numbers_query(numbers: Sequence[int]) -> str:
    fields: List[str] = []
    for idx, num in enumerate(numbers):
        fields.append(
            f"""
    item_{idx}: issueOrPullRequest(number: {num}) {{
      __typename
      ... on Issue {{
        number
        title
        body
        state
        stateReason
        url
        createdAt
        updatedAt
        labels(first: 100) {{
          nodes {{
            name
          }}
        }}
        comments(first: $commentsFirst) {{
          totalCount
          nodes {{
            author {{
              login
            }}
            body
            createdAt
          }}
        }}
      }}
      ... on PullRequest {{
        number
        title
        url
      }}
    }}"""
        )
    body = "\n".join(fields)
    return (
        "query($owner: String!, $name: String!, $commentsFirst: Int!) {\n"
        "  repository(owner: $owner, name: $name) {"
        f"{body}\n"
        "  }\n"
        "}"
    )


def fetch_issues_by_numbers(
    owner: str,
    name: str,
    numbers: Sequence[int],
    *,
    max_comments: int = DEFAULT_MAX_COMMENTS,
) -> Tuple[List[IssueRecord], List[Dict[str, Any]], List[int]]:
    issues: List[IssueRecord] = []
    pull_requests: List[Dict[str, Any]] = []
    not_found: List[int] = []

    for start in range(0, len(numbers), ISSUE_BATCH_CHUNK_SIZE):
        chunk = numbers[start : start + ISSUE_BATCH_CHUNK_SIZE]
        query = _build_numbers_query(chunk)
        resp = run_graphql(
            query,
            {
                "owner": owner,
                "name": name,
                "commentsFirst": max_comments,
            },
            allow_not_found_errors=True,
        )
        repo_data = (resp.get("data") or {}).get("repository")
        if repo_data is None:
            raise GhCliError(f"リポジトリ `{owner}/{name}` を取得できませんでした。")

        for idx, num in enumerate(chunk):
            node = repo_data.get(f"item_{idx}")
            if not node:
                not_found.append(num)
                continue
            typename = node.get("__typename")
            if typename == "Issue":
                issues.append(_parse_issue_node(node))
            elif typename == "PullRequest":
                pull_requests.append(
                    {
                        "number": int(node.get("number") or num),
                        "title": str(node.get("title") or ""),
                        "url": str(node.get("url") or ""),
                    }
                )
            else:
                not_found.append(num)

    return issues, pull_requests, not_found


def detect_non_planned_reason(issue: IssueRecord) -> Optional[str]:
    if issue.state != "CLOSED":
        return None
    if issue.state_reason == "NOT_PLANNED":
        return "closed_not_planned"
    for lbl in issue.labels:
        lower = lbl.lower()
        if lower in NON_PLANNED_LABELS:
            return f"closed_non_planned_label:{lower}"
    return None


def classify_fetched_issues(
    issues: Sequence[IssueRecord],
    *,
    unlabeled_only: bool = False,
    re_evaluate: bool = False,
    include_non_planned: bool = False,
    limit: Optional[int] = None,
) -> Tuple[List[IssueRecord], List[SkippedIssue], List[str]]:
    to_evaluate: List[IssueRecord] = []
    skipped: List[SkippedIssue] = []
    warnings: List[str] = []

    for issue in issues:
        if issue.has_duplicate_effort:
            warnings.append(
                f"Issue #{issue.number} に複数の effort/* ラベルが重複付与されています: "
                f"{', '.join(issue.current_effort_labels)}"
            )
        if issue.comments_truncated:
            warnings.append(
                f"Issue #{issue.number} のコメント数が上限を超えたため一部のみ取得しました "
                f"({len(issue.comments)}/{issue.comments_total} 件)"
            )

        non_planned_reason = detect_non_planned_reason(issue)
        if non_planned_reason and not include_non_planned:
            skipped.append(
                SkippedIssue(
                    number=issue.number,
                    title=issue.title,
                    state=issue.state,
                    state_reason=issue.state_reason,
                    url=issue.url,
                    current_effort_labels=list(issue.current_effort_labels),
                    skip_reason=non_planned_reason,
                )
            )
            continue

        if unlabeled_only and len(issue.current_effort_labels) > 0:
            skipped.append(
                SkippedIssue(
                    number=issue.number,
                    title=issue.title,
                    state=issue.state,
                    state_reason=issue.state_reason,
                    url=issue.url,
                    current_effort_labels=list(issue.current_effort_labels),
                    skip_reason="already_labeled",
                )
            )
            continue

        if not re_evaluate and len(issue.current_effort_labels) == 1:
            skipped.append(
                SkippedIssue(
                    number=issue.number,
                    title=issue.title,
                    state=issue.state,
                    state_reason=issue.state_reason,
                    url=issue.url,
                    current_effort_labels=list(issue.current_effort_labels),
                    skip_reason="already_labeled",
                )
            )
            continue

        if limit is not None and len(to_evaluate) >= limit:
            continue
        to_evaluate.append(issue)

    return to_evaluate, skipped, warnings


def build_apply_actions(plan_items: Sequence[Dict[str, Any]]) -> List[ApplyAction]:
    actions: List[ApplyAction] = []
    seen_numbers: Set[int] = set()

    for idx, item in enumerate(plan_items):
        if not isinstance(item, dict):
            raise ValueError(f"items[{idx}] はオブジェクトである必要があります。")
        num = item.get("number")
        if not isinstance(num, int) or isinstance(num, bool) or num <= 0:
            raise ValueError(f"items[{idx}].number は正の整数である必要があります: {num!r}")
        if num in seen_numbers:
            raise ValueError(f"Issue #{num} が計画内で重複しています。")
        seen_numbers.add(num)

        decision = str(item.get("decision") or "").strip()
        if decision not in VALID_PLAN_DECISIONS:
            raise ValueError(
                f"Issue #{num} の decision が不正です: {decision!r} "
                f"(許可値: {', '.join(sorted(VALID_PLAN_DECISIONS))})"
            )

        raw_current = item.get("current_effort_labels") or []
        if not isinstance(raw_current, list):
            raise ValueError(
                f"Issue #{num} の current_effort_labels は配列である必要があります。"
            )
        current = [str(lbl) for lbl in raw_current if str(lbl).strip()]

        title = str(item.get("title") or "")
        state = str(item.get("state") or "UNKNOWN").upper()
        state_reason = item.get("state_reason")
        reason = str(item.get("reason") or "").strip()
        confidence = str(item.get("confidence") or "high").strip()

        if decision == "skip":
            action_kind = "skip"
            add_labels: List[str] = []
            remove_labels: List[str] = []
        elif decision == "needs_review":
            action_kind = "needs_review"
            add_labels = []
            remove_labels = []
        else:
            has_target = any(lbl.lower() == decision.lower() for lbl in current)
            remove_labels = [
                lbl for lbl in current if lbl.lower() != decision.lower()
            ]
            add_labels = [] if has_target else [decision]

            if not add_labels and not remove_labels:
                action_kind = "noop"
            elif len(current) > 1 or (remove_labels and not add_labels):
                action_kind = "normalize"
            elif remove_labels and add_labels:
                action_kind = "replace"
            else:
                action_kind = "add"

        actions.append(
            ApplyAction(
                number=num,
                title=title,
                state=state,
                state_reason=state_reason,
                current_effort_labels=current,
                decision=decision,
                action=action_kind,
                add_labels=add_labels,
                remove_labels=remove_labels,
                reason=reason,
                confidence=confidence,
            )
        )

    return actions


def execute_apply_actions(
    owner: str,
    name: str,
    actions: Sequence[ApplyAction],
    *,
    apply: bool = False,
    create_missing_labels: bool = False,
) -> Dict[str, Any]:
    repo = f"{owner}/{name}"
    label_result: Optional[Dict[str, Any]] = None

    required_labels = sorted(
        {lbl for act in actions for lbl in act.add_labels}
    )

    if apply and create_missing_labels and required_labels:
        label_result = ensure_labels(
            owner,
            name,
            apply=True,
            update_existing=False,
            only_names=required_labels,
        )

    applied_count = 0
    error_count = 0

    if apply:
        for act in actions:
            if act.action not in ("add", "replace", "normalize"):
                continue
            cmd: List[str] = ["issue", "edit", str(act.number), "--repo", repo]
            for lbl in act.add_labels:
                cmd.extend(["--add-label", lbl])
            for lbl in act.remove_labels:
                cmd.extend(["--remove-label", lbl])
            try:
                run_gh(cmd)
                act.applied = True
                applied_count += 1
            except GhCliError as exc:
                act.error = str(exc)
                error_count += 1

    counts: Dict[str, int] = {
        "total": len(actions),
        "add": 0,
        "replace": 0,
        "normalize": 0,
        "noop": 0,
        "skip": 0,
        "needs_review": 0,
        "applied": applied_count,
        "errors": error_count,
    }
    for act in actions:
        if act.action in counts:
            counts[act.action] += 1

    ok = error_count == 0 and (label_result is None or label_result["ok"])
    return {
        "repo": repo,
        "dry_run": not apply,
        "required_labels": required_labels,
        "label_ensure": label_result,
        "counts": counts,
        "actions": [asdict(act) for act in actions],
        "ok": ok,
    }


def _md_escape(text: str) -> str:
    return text.replace("|", "\\|").replace("\r\n", " ").replace("\n", " ").strip()


def format_labels_markdown(repo: str, analysis: Dict[str, Any]) -> str:
    lines = [f"### ラベル確認結果 (`{repo}`)", ""]
    lines.append("| ラベル | 状態 | 色 | Description / 備考 |")
    lines.append("| :--- | :--- | :--- | :--- |")
    for item in analysis["matched"]:
        lines.append(
            f"| `{item['name']}` | 一致 | `#{item['color']}` | {_md_escape(item['description'])} |"
        )
    for item in analysis["missing"]:
        lines.append(
            f"| `{item['name']}` | **未作成** | `#{item['color']}` | 作成予定: {_md_escape(item['description'])} |"
        )
    for item in analysis["mismatched"]:
        actual = item["actual"]
        diffs = ", ".join(item["diffs"])
        lines.append(
            f"| `{item['name']}` | **差異あり** | `#{actual['color']}` | "
            f"{_md_escape(actual['description'])}（差異: {_md_escape(diffs)}） |"
        )
    if analysis["other_effort_labels"]:
        others = ", ".join(f"`{lbl['name']}`" for lbl in analysis["other_effort_labels"])
        lines.extend(["", f"- その他の `effort/*` ラベル: {others}"])
    return "\n".join(lines)


def format_plan_markdown(result: Dict[str, Any]) -> str:
    mode_label = "ドライラン（未適用）" if result["dry_run"] else "適用結果"
    lines = [
        f"### Issue 見積もり{mode_label} (`{result['repo']}`)",
        "",
        "| Issue | タイトル | 状態 | 現在ラベル | 判定 | 操作 | 根拠 |",
        "| :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
    ]
    action_labels = {
        "add": "付与",
        "replace": "付け替え",
        "normalize": "重複正規化",
        "noop": "変更なし",
        "skip": "スキップ",
        "needs_review": "要確認（保留）",
    }
    for act in result["actions"]:
        state_str = act["state"].lower()
        if act.get("state_reason"):
            state_str = f"{state_str} ({act['state_reason'].lower()})"
        current_str = (
            ", ".join(f"`{lbl}`" for lbl in act["current_effort_labels"])
            if act["current_effort_labels"]
            else "-"
        )
        decision_str = (
            f"`{act['decision']}`"
            if act["decision"] in VALID_EFFORT_DECISIONS
            else act["decision"]
        )
        if act.get("confidence") == "low" and act["decision"] in VALID_EFFORT_DECISIONS:
            decision_str += " (暫定)"
        op_str = action_labels.get(act["action"], act["action"])
        if not result["dry_run"] and act["action"] in ("add", "replace", "normalize"):
            op_str += " ✓" if act.get("applied") else f" ✗ ({_md_escape(str(act.get('error') or ''))})"
        lines.append(
            f"| #{act['number']} | {_md_escape(act['title'])} | {state_str} | "
            f"{current_str} | {decision_str} | {op_str} | {_md_escape(act['reason'])} |"
        )

    c = result["counts"]
    lines.extend(
        [
            "",
            (
                f"**集計**: 全 {c['total']} 件 "
                f"（付与: {c['add']} / 付け替え: {c['replace']} / 正規化: {c['normalize']} / "
                f"変更なし: {c['noop']} / スキップ: {c['skip']} / 要確認: {c['needs_review']}）"
            ),
        ]
    )
    if not result["dry_run"]:
        lines.append(f"**適用結果**: 成功 {c['applied']} 件 / エラー {c['errors']} 件")
    return "\n".join(lines)


def _load_plan_json(plan_path: str) -> Dict[str, Any]:
    if plan_path == "-":
        raw = sys.stdin.read()
    else:
        path = Path(plan_path)
        if not path.is_file():
            raise FileNotFoundError(f"計画ファイルが見つかりません: {plan_path}")
        raw = path.read_text(encoding="utf-8")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"計画 JSON の解析に失敗しました: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("items"), list):
        raise ValueError("計画 JSON には `items` 配列が必要です。")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="issue_effort.py",
        description="GitHub Issue 専用の effort/S・M・L 見積もり・ラベル管理ヘルパー",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    p_check = subparsers.add_parser(
        "check-labels", help="対象リポジトリの effort/* ラベル状態を確認"
    )
    p_check.add_argument("--repo", help="対象リポジトリ（owner/repo）。省略時は自動検出")
    p_check.add_argument(
        "--format", choices=("json", "markdown"), default="json", help="出力形式"
    )

    p_ensure = subparsers.add_parser(
        "ensure-labels", help="不足している effort/* ラベルを作成（デフォルトはドライラン）"
    )
    p_ensure.add_argument("--repo", help="対象リポジトリ（owner/repo）。省略時は自動検出")
    p_ensure.add_argument(
        "--apply", action="store_true", help="実際にラベル作成・更新を実行する"
    )
    p_ensure.add_argument(
        "--update-existing",
        action="store_true",
        help="色・Description に差異がある既存ラベルも仕様どおりに更新する",
    )
    p_ensure.add_argument(
        "--format", choices=("json", "markdown"), default="json", help="出力形式"
    )

    p_fetch = subparsers.add_parser(
        "fetch", help="対象 Issue を一括取得（ページネーション対応・PR 完全除外）"
    )
    p_fetch.add_argument("--repo", help="対象リポジトリ（owner/repo）。省略時は自動検出")
    p_fetch.add_argument(
        "--issues",
        action="append",
        default=[],
        help="対象 Issue 番号（カンマ区切り・複数回指定可、例: --issues 12,15）",
    )
    p_fetch.add_argument(
        "--state",
        choices=("open", "closed", "all"),
        default="open",
        help="取得対象の Issue 状態（--issues 未指定時に有効、デフォルト: open）",
    )
    p_fetch.add_argument(
        "--unlabeled-only",
        action="store_true",
        help="effort/* ラベル未付与の Issue のみを評価対象とする",
    )
    p_fetch.add_argument(
        "--re-evaluate",
        action="store_true",
        help="既存の effort/* ラベル付き Issue も再評価対象に含める",
    )
    p_fetch.add_argument(
        "--include-non-planned",
        action="store_true",
        help="NOT_PLANNED / duplicate / invalid / wontfix クローズ Issue も評価対象に含める",
    )
    p_fetch.add_argument(
        "--max-comments",
        type=int,
        default=DEFAULT_MAX_COMMENTS,
        help=f"1 Issue あたりの取得コメント上限（デフォルト: {DEFAULT_MAX_COMMENTS}）",
    )
    p_fetch.add_argument(
        "--limit",
        type=int,
        default=None,
        help="評価対象として返す最大 Issue 件数（バッチ分割向け）",
    )
    p_fetch.add_argument(
        "--format", choices=("json", "summary"), default="json", help="出力形式"
    )

    p_apply = subparsers.add_parser(
        "apply", help="判定計画 JSON のドライラン確認またはラベル一括適用"
    )
    p_apply.add_argument("--repo", help="対象リポジトリ（owner/repo）。計画 JSON 内の repo より優先")
    p_apply.add_argument(
        "--plan", required=True, help="判定計画 JSON ファイルパス（`-` で標準入力）"
    )
    p_apply.add_argument(
        "--apply",
        action="store_true",
        help="実際に GitHub Issue へラベルを適用する（省略時はドライラン）",
    )
    p_apply.add_argument(
        "--create-missing-labels",
        action="store_true",
        help="--apply 併用時、計画で必要な未作成 effort/* ラベルも先に作成する",
    )
    p_apply.add_argument(
        "--format", choices=("markdown", "json"), default="markdown", help="出力形式"
    )

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        if args.command == "check-labels":
            owner, name = resolve_repo(args.repo)
            repo = f"{owner}/{name}"
            existing = list_repo_labels(owner, name)
            analysis = analyze_labels(existing)
            if args.format == "markdown":
                print(format_labels_markdown(repo, analysis))
            else:
                print(
                    json.dumps(
                        {"repo": repo, **analysis},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 0

        if args.command == "ensure-labels":
            owner, name = resolve_repo(args.repo)
            result = ensure_labels(
                owner,
                name,
                apply=args.apply,
                update_existing=args.update_existing,
            )
            if args.format == "markdown":
                print(format_labels_markdown(result["repo"], result["analysis"]))
                if result["dry_run"]:
                    names = [item["name"] for item in result["planned_create"]]
                    print(
                        f"\nドライラン: 作成予定 {len(names)} 件 "
                        f"({', '.join(names) if names else 'なし'})"
                    )
                else:
                    print(
                        f"\n適用完了: 作成 {len(result['created'])} 件 / "
                        f"更新 {len(result['updated'])} 件 / エラー {len(result['errors'])} 件"
                    )
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1

        if args.command == "fetch":
            if args.max_comments < 0:
                raise ValueError("--max-comments は 0 以上を指定してください。")
            if args.limit is not None and args.limit <= 0:
                raise ValueError("--limit は 1 以上を指定してください。")

            owner, name = resolve_repo(args.repo)
            repo = f"{owner}/{name}"
            issue_numbers = parse_issue_numbers(args.issues)

            pull_requests: List[Dict[str, Any]] = []
            not_found: List[int] = []
            total_in_query = 0

            if issue_numbers:
                fetched, pull_requests, not_found = fetch_issues_by_numbers(
                    owner,
                    name,
                    issue_numbers,
                    max_comments=args.max_comments,
                )
                total_in_query = len(issue_numbers)
            else:
                # Fetch all pages unless neither skip filter nor limit needs full scan
                max_nodes = (
                    args.limit
                    if (
                        args.limit is not None
                        and not args.unlabeled_only
                        and args.re_evaluate
                        and args.include_non_planned
                    )
                    else None
                )
                fetched, total_in_query = fetch_issues_by_state(
                    owner,
                    name,
                    state=args.state,
                    max_comments=args.max_comments,
                    max_nodes=max_nodes,
                )

            to_evaluate, skipped, warnings = classify_fetched_issues(
                fetched,
                unlabeled_only=args.unlabeled_only,
                re_evaluate=args.re_evaluate,
                include_non_planned=args.include_non_planned,
                limit=args.limit,
            )

            for pr in pull_requests:
                warnings.append(
                    f"#{pr['number']} は Pull Request のため非スコープとして除外しました: {pr['title']}"
                )
            for nf in not_found:
                warnings.append(f"#{nf} はリポジトリ `{repo}` に見つかりませんでした。")

            output = {
                "repo": repo,
                "query": {
                    "issues": issue_numbers,
                    "state": None if issue_numbers else args.state,
                    "unlabeled_only": args.unlabeled_only,
                    "re_evaluate": args.re_evaluate,
                    "include_non_planned": args.include_non_planned,
                    "max_comments": args.max_comments,
                    "limit": args.limit,
                },
                "total_in_query": total_in_query,
                "counts": {
                    "fetched_issues": len(fetched),
                    "to_evaluate": len(to_evaluate),
                    "skipped": len(skipped),
                    "skipped_pull_request": len(pull_requests),
                    "not_found": len(not_found),
                    "duplicate_effort_warnings": sum(
                        1 for i in fetched if i.has_duplicate_effort
                    ),
                },
                "to_evaluate": [asdict(item) for item in to_evaluate],
                "skipped": [asdict(item) for item in skipped],
                "skipped_pull_requests": pull_requests,
                "not_found": not_found,
                "warnings": warnings,
            }

            if args.format == "summary":
                c = output["counts"]
                print(
                    f"Repository: {repo}\n"
                    f"Fetched Issues: {c['fetched_issues']} (total in query: {total_in_query})\n"
                    f"To Evaluate: {c['to_evaluate']} / Skipped: {c['skipped']} / "
                    f"PR Excluded: {c['skipped_pull_request']} / Not Found: {c['not_found']}"
                )
                for w in warnings:
                    print(f"WARNING: {w}")
            else:
                print(json.dumps(output, ensure_ascii=False, indent=2))
            return 0

        if args.command == "apply":
            plan_data = _load_plan_json(args.plan)
            repo_arg = args.repo or plan_data.get("repo")
            owner, name = resolve_repo(repo_arg)
            actions = build_apply_actions(plan_data["items"])
            result = execute_apply_actions(
                owner,
                name,
                actions,
                apply=args.apply,
                create_missing_labels=args.create_missing_labels,
            )
            if args.format == "markdown":
                print(format_plan_markdown(result))
            else:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["ok"] else 1

    except (GhCliError, ValueError, FileNotFoundError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
