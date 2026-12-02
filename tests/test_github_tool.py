"""Tests for the GitHub tool — fully offline via requests-mock."""
import base64

import requests_mock as rm

from patchter.tools.github import GitHubTool

PR_JSON = {
    "title": "Fix login bug",
    "body": "closes #12",
    "state": "open",
    "head": {"sha": "abc123", "ref": "fix-login"},
    "base": {"ref": "main"},
    "user": {"login": "dev"},
    "draft": False,
    "html_url": "https://github.com/o/r/pull/7",
}

FILES_PAGE_1 = [
    {"filename": "a.py", "status": "modified", "additions": 3, "deletions": 1, "patch": "@@ -1 +1 @@\n-old\n+new"},
    {"filename": "b.txt", "status": "modified", "additions": 1, "deletions": 0, "patch": ""},
]


def test_get_pr_returns_normalized_fields(requests_mock: rm.Mocker):
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    tool = GitHubTool(token="secret-token")
    result = tool.run(action="get_pr", repo="o/r", number=7)
    assert result.ok
    assert result.output["head_sha"] == "abc123"
    assert result.output["author"] == "dev"
    # token is sent as a Bearer header
    assert requests_mock.last_request.headers["Authorization"] == "Bearer secret-token"


def test_unauthenticated_read_omits_auth_header(requests_mock: rm.Mocker):
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    result = GitHubTool(token="").run(action="get_pr", repo="o/r", number=7)
    assert result.ok
    assert "Authorization" not in requests_mock.last_request.headers


def test_404_returns_ok_false_not_exception(requests_mock: rm.Mocker):
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7", json={"message": "Not Found"}, status_code=404
    )
    result = GitHubTool(token="").run(action="get_pr", repo="o/r", number=7)
    assert not result.ok
    assert "404" in result.error


def test_get_files_marks_unreviewable_and_counts(requests_mock: rm.Mocker):
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7/files", json=FILES_PAGE_1
    )
    result = GitHubTool(token="").run(action="get_files", repo="o/r", number=7)
    assert result.ok
    assert result.output["file_count"] == 2
    assert result.output["reviewable_count"] == 1  # b.txt has no patch
    assert result.output["files"][0]["patch"].startswith("@@")


def test_get_files_paginates(requests_mock: rm.Mocker):
    page1 = [
        {"filename": f"f{i}.py", "status": "modified", "additions": 1,
         "deletions": 0, "patch": "@@ x"}
        for i in range(100)
    ]
    page2 = [{"filename": "last.py", "status": "modified", "additions": 1,
              "deletions": 0, "patch": "@@ y"}]
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7/files",
        [{"json": page1, "status_code": 200}, {"json": page2, "status_code": 200}],
    )
    result = GitHubTool(token="").run(action="get_files", repo="o/r", number=7)
    assert result.ok
    assert result.output["file_count"] == 101  # second page was fetched


def test_patch_truncation_respects_max_lines():
    long_patch = "\n".join(f"line {i}" for i in range(500))
    truncated = GitHubTool._truncate_patch(long_patch, max_lines=10)
    lines = truncated.splitlines()
    assert len(lines) == 11  # 10 kept + truncation notice
    assert "truncated 490 more lines" in lines[-1]


def test_unknown_action_and_missing_inputs():
    tool = GitHubTool(token="")
    unknown = tool.run(action="delete_everything")
    assert not unknown.ok and "unknown github action" in unknown.error
    missing = tool.run(action="get_pr", repo="o/r")  # no number
    assert not missing.ok and "missing required inputs" in missing.error


def test_upsert_creates_then_updates_sticky_comment(requests_mock: rm.Mocker):
    marker = GitHubTool.marker("o/r", 7)  # PR-scoped, so every run finds it
    tool = GitHubTool(token="t")

    # first run: no existing comment -> POST create
    requests_mock.get(
        "https://api.github.com/repos/o/r/issues/7/comments", json=[]
    )
    requests_mock.post(
        "https://api.github.com/repos/o/r/issues/7/comments",
        json={"id": 555, "html_url": "https://github.com/o/r/pull/7#issuecomment-555"},
    )
    result = tool.run(
        action="upsert_comment", repo="o/r", number=7, body="v1",
        run_id="run-1", head_sha="sha-1",
    )
    assert result.ok
    assert result.output["action"] == "created"
    assert marker in requests_mock.last_request.json()["body"]

    # second run with a DIFFERENT run_id/SHA: same PR -> same marker -> PATCH.
    # A per-run marker here would have POSTed a duplicate comment instead.
    requests_mock.get(
        "https://api.github.com/repos/o/r/issues/7/comments",
        json=[{"id": 555, "body": f"older\n{marker}"}],
    )
    requests_mock.patch(
        "https://api.github.com/repos/o/r/issues/comments/555", json={"id": 555}
    )
    result = tool.run(
        action="upsert_comment", repo="o/r", number=7, body="v2",
        run_id="run-2", head_sha="sha-2",
    )
    assert result.ok
    assert result.output == {"action": "updated", "comment_id": 555}
    assert requests_mock.last_request.method == "PATCH"


def test_upsert_without_token_is_actionable_failure():
    result = GitHubTool(token="").run(
        action="upsert_comment", repo="o/r", number=7, body="x",
        run_id="r", head_sha="s",
    )
    assert not result.ok
    assert "GITHUB_TOKEN" in result.error


# ---------- rate limiting ----------


def rate_limited_headers(remaining: str = "0", reset: str = "9999999999", limit: str = "60"):
    return {
        "X-RateLimit-Limit": limit,
        "X-RateLimit-Remaining": remaining,
        "X-RateLimit-Reset": reset,
        "X-RateLimit-Resource": "core",
    }


def test_429_is_retried_then_succeeds(requests_mock: rm.Mocker):
    sleeps: list = []
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [
            {"status_code": 429, "headers": rate_limited_headers()},
            {"json": PR_JSON, "status_code": 200,
             "headers": rate_limited_headers(remaining="57", limit="60")},
        ],
    )
    tool = GitHubTool(token="t", max_retries=3, backoff_base=1.0,
                      sleep=sleeps.append, jitter=lambda: 0.0)
    result = tool.run(action="get_pr", repo="o/r", number=7)
    assert result.ok
    assert sleeps == [1.0]  # one backoff before the successful retry
    # quota state is exposed for tracing
    assert tool.last_rate_limit["remaining"] == 57
    assert tool.last_rate_limit["limit"] == 60


def test_persistent_429_fails_after_max_retries(requests_mock: rm.Mocker):
    sleeps: list = []
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [{"status_code": 429, "headers": rate_limited_headers()} for _ in range(3)],
    )
    tool = GitHubTool(token="t", max_retries=3, backoff_base=1.0,
                      sleep=sleeps.append, jitter=lambda: 0.0)
    result = tool.run(action="get_pr", repo="o/r", number=7)
    assert not result.ok
    assert "rate limited" in result.error
    assert len(sleeps) == 2  # backing off between attempts, not after the last


def test_retry_after_header_is_honoured_over_backoff(requests_mock: rm.Mocker):
    sleeps: list = []
    headers = dict(rate_limited_headers(), **{"Retry-After": "61"})
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [
            {"status_code": 429, "headers": headers},
            {"json": PR_JSON, "status_code": 200},
        ],
    )
    tool = GitHubTool(token="t", max_retries=2, sleep=sleeps.append)
    assert tool.run(action="get_pr", repo="o/r", number=7).ok
    assert sleeps == [61.0]  # GitHub's Retry-After wins


def test_403_with_exhausted_quota_is_treated_as_rate_limit(requests_mock: rm.Mocker):
    sleeps: list = []
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [
            {"status_code": 403, "headers": rate_limited_headers(remaining="0")},
            {"json": PR_JSON, "status_code": 200},
        ],
    )
    tool = GitHubTool(token="t", max_retries=2, sleep=sleeps.append, jitter=lambda: 0.0)
    assert tool.run(action="get_pr", repo="o/r", number=7).ok
    assert sleeps  # the exhausted-quota 403 got backed off, not failed


def test_403_permission_error_is_not_retried(requests_mock: rm.Mocker):
    sleeps: list = []
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [{"status_code": 403, "headers": rate_limited_headers(remaining="4999"),
          "json": {"message": "Resource not accessible"}}],
    )
    tool = GitHubTool(token="bad", max_retries=3, sleep=sleeps.append)
    result = tool.run(action="get_pr", repo="o/r", number=7)
    assert not result.ok
    assert "403" in result.error
    assert sleeps == []  # permissions are structural: retrying wastes quota


def test_404_is_not_retried(requests_mock: rm.Mocker):
    sleeps: list = []
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7",
        [{"status_code": 404, "json": {"message": "Not Found"}}],
    )
    tool = GitHubTool(token="t", max_retries=3, sleep=sleeps.append)
    result = tool.run(action="get_pr", repo="o/r", number=7)
    assert not result.ok and "404" in result.error
    assert sleeps == []


# ---------- denylist ----------


def test_deny_reason_matches_globs_and_directories():
    from patchter.tools.github import deny_reason

    assert deny_reason("assets/logo.png") is not None
    assert deny_reason("poetry.lock") is not None
    assert deny_reason("node_modules/left-pad/index.js") is not None
    assert deny_reason("vendor/lib/x.py") is not None
    assert deny_reason("dist/app.min.js") is not None
    assert deny_reason("node_modules_helper/x.py") is None  # not the same dir
    assert deny_reason("app/main.py") is None


def test_get_files_excludes_denied_paths(requests_mock: rm.Mocker):
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7/files",
        json=[
            {"filename": "app.py", "status": "modified", "additions": 1,
             "deletions": 0, "patch": "@@ x"},
            {"filename": "poetry.lock", "status": "modified", "additions": 5,
             "deletions": 5, "patch": "@@ y"},
            {"filename": "assets/logo.png", "status": "modified", "additions": 0,
             "deletions": 0, "patch": ""},
        ],
    )
    result = GitHubTool(token="").run(action="get_files", repo="o/r", number=7)
    assert result.ok
    assert result.output["file_count"] == 3  # nothing hidden from the count
    assert result.output["reviewable_count"] == 1
    assert [f["filename"] for f in result.output["files"]] == ["app.py"]
    reasons = {s["filename"]: s["reason"] for s in result.output["skipped_files"]}
    assert "denied pattern" in reasons["poetry.lock"]
    assert "denied pattern" in reasons["assets/logo.png"]


def test_denylist_is_overridable_per_tool(requests_mock: rm.Mocker):
    requests_mock.get(
        "https://api.github.com/repos/o/r/pulls/7/files",
        json=[{"filename": "app.py", "status": "modified", "additions": 1,
               "deletions": 0, "patch": "@@ x"}],
    )
    result = GitHubTool(token="", deny_globs=["*.py"]).run(
        action="get_files", repo="o/r", number=7
    )
    assert result.ok
    assert result.output["files"] == []
    assert result.output["skipped_files"][0]["reason"] == "denied pattern *.py"


def test_get_contents_skips_denied_explicit_paths(requests_mock: rm.Mocker):
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/app.py",
        json={"content": base64.b64encode(b"x = 1\n").decode(), "size": 6},
    )
    result = GitHubTool(token="t").run(
        action="get_contents", repo="o/r", number=7,
        paths=["app.py", "node_modules/pkg/index.js"],
    )
    assert result.ok
    assert [c["filename"] for c in result.output["contents"]] == ["app.py"]
    assert "denied directory" in result.output["skipped"][0]["reason"]
    # 2 calls happened (get_pr + app.py content); the denied path was never requested
    assert requests_mock.call_count == 2
    assert not any("node_modules" in r.url for r in requests_mock.request_history)


# ---------- get_contents: full files at PR head ----------


def setup_contents_mocks(requests_mock: rm.Mocker, contents_json, size=42):
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7/files", json=FILES_PAGE_1)
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/a.py", json=contents_json
    )
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/b.txt",
        json={"content": "", "size": 3},
    )


def test_get_contents_decodes_base64_at_head_sha(requests_mock: rm.Mocker):
    import base64

    payload = base64.b64encode(b"x = eval('1')\n").decode()
    setup_contents_mocks(
        requests_mock, {"content": payload, "size": 13}
    )
    result = GitHubTool(token="t").run(action="get_contents", repo="o/r", number=7)
    assert result.ok
    assert result.output["head_sha"] == "abc123"
    file_entry = result.output["contents"][0]
    assert file_entry["filename"] == "a.py"
    assert file_entry["content"] == "x = eval('1')\n"
    # fetched at the PR head, not the default branch
    assert requests_mock.last_request.qs.get("ref") == ["abc123"]


def test_get_contents_skips_oversized_files(requests_mock: rm.Mocker):
    setup_contents_mocks(requests_mock, {"content": "", "size": 999_999})
    result = GitHubTool(token="t").run(action="get_contents", repo="o/r", number=7)
    assert result.ok
    # a.py is skipped as oversized; the tiny b.txt still comes through
    assert [c["filename"] for c in result.output["contents"]] == ["b.txt"]
    assert any(
        s["filename"] == "a.py" and "too large" in s["reason"]
        for s in result.output["skipped"]
    )


def test_get_contents_accepts_explicit_paths(requests_mock: rm.Mocker):
    import base64

    payload = base64.b64encode(b"y = 1\n").decode()
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/lib/core.py",
        json={"content": payload, "size": 7},
    )
    result = GitHubTool(token="t").run(
        action="get_contents", repo="o/r", number=7, paths=["lib/core.py"]
    )
    assert result.ok
    assert result.output["contents"][0]["filename"] == "lib/core.py"