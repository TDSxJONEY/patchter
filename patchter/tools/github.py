"""GitHub API tool: read PR data live, and maintain one sticky review comment.

Reads work unauthenticated on public repos (60 req/h); a ``GITHUB_TOKEN``
raises that to 5,000 req/h and enables comment posting. All data is fetched at
inference time — Patchter never ships a bundled dataset.

Comment strategy: instead of posting a new comment on every ``synchronize``
event, the bot keeps ONE comment identified by a hidden HTML marker and PATCHes
it in place. A reviewer's PR stays clean; the log stays complete.
"""
from __future__ import annotations

import base64
import fnmatch
from collections.abc import Sequence
from typing import Any
from urllib.parse import quote

import requests

from patchter.schemas import ToolResult
from patchter.tools.base import Tool

API_ROOT = "https://api.github.com"
MARKER_PREFIX = "<!-- patchter-review"  # hidden HTML comment, stabilises the sticky comment
DEFAULT_TIMEOUT = 20
DEFAULT_MAX_DIFF_LINES = 300

# Files that burn context without earning review value: lockfiles, minified
# bundles, fonts, images, and vendored/build output. Directories end with "/".
DEFAULT_DENY_GLOBS: tuple = (
    "*.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "poetry.lock",
    "Pipfile.lock", "go.sum", "*.min.js", "*.min.css", "*.map",
    "*.png", "*.jpg", "*.jpeg", "*.gif", "*.ico", "*.svg", "*.pdf",
    "*.woff", "*.woff2", "*.ttf", "*.eot",
    "node_modules/", "vendor/", "dist/", "build/", ".venv/", "__pycache__/",
)


def deny_reason(path: str, globs: Sequence[str] = DEFAULT_DENY_GLOBS) -> str | None:
    """Why this path is excluded from review, or None if it's reviewable."""
    for pattern in globs:
        if pattern.endswith("/"):
            directory = pattern[:-1]
            if path == directory or path.startswith(pattern):
                return f"denied directory {pattern}"
        elif fnmatch.fnmatch(path, pattern):
            return f"denied pattern {pattern}"
    return None


class GitHubError(Exception):
    """Unexpected transport failure (distinct from an ok=False ToolResult)."""

    def __init__(self, status: int | None, message: str) -> None:
        super().__init__(message)
        self.status = status


class GitHubTool(Tool):
    name = "github"
    description = (
        "Read pull-request data and full file contents from the GitHub API, "
        "and maintain a single sticky review comment. Actions: get_pr, "
        "get_files, get_contents, upsert_comment."
    )

    def __init__(
        self,
        token: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        deny_globs: Sequence[str] = DEFAULT_DENY_GLOBS,
    ) -> None:
        self._token = token
        self._timeout = timeout
        self._deny_globs = tuple(deny_globs)
        self.last_rate_limit: dict[str, Any] = {}  # traced by the executor
        self._session = requests.Session()
        self._session.headers["Accept"] = "application/vnd.github+json"
        self._session.headers["X-GitHub-Api-Version"] = "2022-11-28"

    # ---------- actions ----------

    def run(self, **inputs: Any) -> ToolResult:
        action = inputs.get("action")
        handlers = {
            "get_pr": self._get_pr,
            "get_files": self._get_files,
            "get_contents": self._get_contents,
            "upsert_comment": self._upsert_comment,
        }
        handler = handlers.get(str(action))
        if handler is None:
            return self._fail(f"unknown github action {action!r}; valid: {sorted(handlers)}")
        try:
            output = handler(inputs)
        except ValueError as exc:  # bad planned inputs
            return self._fail(str(exc))
        except GitHubError as exc:
            return self._fail(f"github api error {exc.status}: {exc}")
        except requests.RequestException as exc:
            return self._fail(f"network error: {exc}")
        return self._ok(output)

    def _get_pr(self, inputs: dict[str, Any]) -> dict[str, Any]:
        self.require(inputs, "repo", "number")
        repo, number = inputs["repo"], int(inputs["number"])
        data = self._request("GET", f"/repos/{repo}/pulls/{number}")
        return {
            "repo": repo,
            "number": number,
            "title": data.get("title", ""),
            "body": data.get("body", "") or "",
            "state": data.get("state", ""),
            "head_sha": data.get("head", {}).get("sha", ""),
            "head_ref": data.get("head", {}).get("ref", ""),
            "base_ref": data.get("base", {}).get("ref", ""),
            "author": data.get("user", {}).get("login", ""),
            "draft": data.get("draft", False),
            "url": data.get("html_url", ""),
        }

    def _get_files(self, inputs: dict[str, Any]) -> dict[str, Any]:
        self.require(inputs, "repo", "number")
        repo, number = inputs["repo"], int(inputs["number"])
        max_lines = int(inputs.get("max_diff_lines", DEFAULT_MAX_DIFF_LINES))
        files: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        page = 1
        while True:  # paginate 100/page until GitHub stops giving files
            batch = self._request(
                "GET", f"/repos/{repo}/pulls/{number}/files", params={"page": page, "per_page": 100}
            )
            if not batch:
                break
            for item in batch:
                filename = item.get("filename", "")
                reason = deny_reason(filename, self._deny_globs)
                if reason:
                    skipped.append({"filename": filename, "reason": reason})
                    continue  # denylisted: never even fetch its patch
                files.append(
                    {
                        "filename": filename,
                        "status": item.get("status", ""),
                        "additions": item.get("additions", 0),
                        "deletions": item.get("deletions", 0),
                        "patch": self._truncate_patch(item.get("patch", ""), max_lines),
                    }
                )
            if len(batch) < 100:
                break
            page += 1
        reviewable = [f for f in files if f["patch"]]
        return {
            "repo": repo,
            "number": number,
            "file_count": len(files) + len(skipped),
            "reviewable_count": len(reviewable),
            "files": files,
            "skipped_files": skipped,
        }

    def _get_contents(self, inputs: dict[str, Any]) -> dict[str, Any]:
        """Fetch full contents of changed files at the PR head.

        Why this exists: /files returns diffs (patches), which are unusable for
        whole-file static analysis — parsing a diff hunk as Python yields
        bogus syntax errors. So analysis input = real file contents, fetched
        at the PR's head SHA.
        """
        self.require(inputs, "repo", "number")
        repo, number = inputs["repo"], int(inputs["number"])
        max_files = int(inputs.get("max_files", 20))
        max_bytes = int(inputs.get("max_file_bytes", 500_000))
        pr = self._get_pr({"repo": repo, "number": number})
        head_sha = pr["head_sha"]
        if not head_sha:
            raise GitHubError(422, "PR has no head SHA to fetch contents at")

        wanted = inputs.get("paths")
        if wanted:
            paths = [p for p in list(wanted)]
        else:
            files = self._get_files({"repo": repo, "number": number})
            # get_files already applied the denylist; only reviewable ones remain
            paths = [f["filename"] for f in files.get("files", [])]

        contents: list[dict[str, Any]] = []
        skipped: list[dict[str, str]] = []
        for path in paths[:max_files]:
            reason = deny_reason(path, self._deny_globs)
            if reason:
                skipped.append({"filename": path, "reason": reason})
                continue
            quoted = quote(path, safe="/")
            try:
                item = self._request(
                    "GET",
                    f"/repos/{repo}/contents/{quoted}",
                    params={"ref": head_sha},
                )
            except GitHubError as exc:
                skipped.append({"filename": path, "reason": f"api error {exc.status}"})
                continue
            if item.get("size", 0) > max_bytes:
                skipped.append(
                    {"filename": path, "reason": f"too large ({item['size']} bytes)"}
                )
                continue
            encoded = item.get("content", "")
            text = base64.b64decode(encoded).decode("utf-8", errors="replace") if encoded else ""
            contents.append({"filename": path, "content": text})
        if len(paths) > max_files:
            skipped.append(
                {"filename": f"...{len(paths) - max_files} more", "reason": "max_files cap"}
            )
        return {
            "repo": repo,
            "number": number,
            "head_sha": head_sha,
            "contents": contents,
            "skipped": skipped,
        }

    def _upsert_comment(self, inputs: dict[str, Any]) -> dict[str, Any]:
        self.require(inputs, "repo", "number", "body", "run_id", "head_sha")
        repo, number = inputs["repo"], int(inputs["number"])
        body, run_id, head_sha = inputs["body"], inputs["run_id"], inputs["head_sha"]
        if not self._token:
            raise GitHubError(401, "GITHUB_TOKEN required to post or update comments")
        marker = self.marker(run_id, head_sha)
        if marker not in body:
            body = f"{body}\n\n{marker}"  # always embed, so the next run can find us
        existing_id = self._find_comment(repo, number, marker)
        if existing_id is not None:
            self._request("PATCH", f"/repos/{repo}/issues/comments/{existing_id}", json={"body": body})
            return {"action": "updated", "comment_id": existing_id}
        data = self._request(
            "POST", f"/repos/{repo}/issues/{number}/comments", json={"body": body}
        )
        return {"action": "created", "comment_id": data.get("id"), "url": data.get("html_url", "")}

    # ---------- internals ----------

    @staticmethod
    def marker(run_id: str, head_sha: str) -> str:
        """Hidden marker identifying Patchter's sticky comment for one run+SHA."""
        return f"{MARKER_PREFIX} run={run_id} sha={head_sha} -->"

    def _find_comment(self, repo: str, number: int, marker: str) -> int | None:
        """Find our own sticky comment by marker, so we PATCH instead of POST."""
        page = 1
        while True:
            batch = self._request(
                "GET",
                f"/repos/{repo}/issues/{number}/comments",
                params={"page": page, "per_page": 100},
            )
            if not batch:
                return None
            for comment in batch:
                if marker in (comment.get("body") or ""):
                    return comment.get("id")
            if len(batch) < 100:
                return None
            page += 1

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = kwargs.pop("headers", {})
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        response = self._session.request(
            method,
            f"{API_ROOT}{path}",
            headers=headers,
            timeout=self._timeout,
            **kwargs,
        )
        if response.status_code >= 400:
            raise GitHubError(
                response.status_code,
                f"{method} {path} -> {response.text[:200]}",
            )
        if response.status_code == 204 or not response.content:
            return {}
        return response.json()

    @staticmethod
    def _truncate_patch(patch: str, max_lines: int) -> str:
        if not patch:
            return ""
        lines = patch.splitlines()
        if len(lines) <= max_lines:
            return patch
        kept = lines[:max_lines]
        kept.append(f"... [patchter] truncated {len(lines) - max_lines} more lines ...")
        return "\n".join(kept)

    # ---------- ToolResult helpers ----------

    def _ok(self, output: dict[str, Any]) -> ToolResult:
        return ToolResult(tool=self.name, ok=True, output=output)

    def _fail(self, error: str) -> ToolResult:
        return ToolResult(tool=self.name, ok=False, error=error)