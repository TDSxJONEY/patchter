"""Tests for the end-to-end pipeline (offline: mock LLM + requests-mock)."""
import base64

import pytest
import requests_mock as rm

from patchter.config import Settings
from patchter.runner import parse_pr_ref, run_review

PR_JSON = {
    "title": "Add feature",
    "body": "adds a feature",
    "state": "open",
    "head": {"sha": "heads-ha", "ref": "feature"},
    "base": {"ref": "main"},
    "user": {"login": "dev"},
    "draft": False,
    "html_url": "https://github.com/o/r/pull/7",
}
FILES_JSON = [
    {
        "filename": "app.py",
        "status": "modified",
        "additions": 1,
        "deletions": 0,
        "patch": "@@ -0,0 +1 @@\n+x = eval('1')",
    }
]
APP_PY = "def run(cmd):\n    return eval(cmd)\n"


def mock_settings(**extra):
    env = {
        "LLM_PROVIDER": "mock",
        "LLM_MAX_RETRIES": "1",
        "LLM_BACKOFF_BASE_SECONDS": "0",
    }
    env.update(extra)
    return Settings.from_env(environ=env, dotenv_path=None)


def mock_github(requests_mock: rm.Mocker, token_needed: bool = True):
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7/files", json=FILES_JSON)
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/app.py",
        json={"content": base64.b64encode(APP_PY.encode()).decode(), "size": len(APP_PY)},
    )
    if token_needed:
        requests_mock.get("https://api.github.com/repos/o/r/issues/7/comments", json=[])
        requests_mock.post(
            "https://api.github.com/repos/o/r/issues/7/comments",
            json={"id": 99, "html_url": "https://github.com/o/r/pull/7#c99"},
        )


# ---------- PR reference parsing ----------


@pytest.mark.parametrize(
    "ref,expected",
    [
        ("o/r#7", ("o/r", 7)),
        ("https://github.com/o/r/pull/7", ("o/r", 7)),
        ("https://github.com/o/r/pull/7/", ("o/r", 7)),
    ],
)
def test_parse_pr_ref_accepts_common_formats(ref, expected):
    assert parse_pr_ref(ref) == expected


def test_parse_pr_ref_rejects_garbage():
    with pytest.raises(ValueError, match="cannot parse PR reference"):
        parse_pr_ref("o/r")


# ---------- pipeline ----------


def test_pipeline_success_end_to_end(tmp_path, requests_mock: rm.Mocker):
    mock_github(requests_mock)
    report = run_review(
        mock_settings(), "o/r#7", out_dir=tmp_path, post_comment=False
    )
    assert report.status.value == "success"
    # full contents were fetched and analyzed (eval in app.py -> HIGH security finding)
    assert any(f.message.startswith("use of eval") for f in report.findings)
    assert report.usage.calls == 2  # plan + synthesis
    # outputs written
    assert (tmp_path / "report.json").exists()
    assert (tmp_path / "report.md").exists()
    trace_lines = (tmp_path / "trace.jsonl").read_text(encoding="utf-8").splitlines()
    events = [line.split('"event": "')[1].split('"')[0] for line in trace_lines if '"event"' in line]
    assert events[0] == "run_start"
    assert events[-1] == "run_end"
    assert "plan" in events and "replan" not in events


def test_pipeline_posts_sticky_comment_when_token_present(tmp_path, requests_mock: rm.Mocker):
    mock_github(requests_mock)
    report = run_review(
        mock_settings(GITHUB_TOKEN="t"), "o/r#7", out_dir=tmp_path, post_comment=True
    )
    assert report.status.value in ("success", "partial")
    posted = [
        r for r in requests_mock.request_history if r.method == "POST" and "comments" in r.url
    ]
    assert len(posted) == 1
    assert "<!-- patchter-review" in posted[0].json()["body"]
    assert (tmp_path / "trace.jsonl").exists()


def test_pipeline_comment_failure_degrades_to_partial(tmp_path, requests_mock: rm.Mocker):
    """No token -> comment stage fails, but the report still lands."""
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    requests_mock.get("https://api.github.com/repos/o/r/pulls/7/files", json=FILES_JSON)
    requests_mock.get(
        "https://api.github.com/repos/o/r/contents/app.py",
        json={"content": base64.b64encode(APP_PY.encode()).decode(), "size": len(APP_PY)},
    )
    report = run_review(
        mock_settings(), "o/r#7", out_dir=tmp_path, post_comment=True
    )
    assert report.status.value == "partial"
    assert any("post_comment" in f.get("step", "") for f in report.failures)
    assert "GITHUB_TOKEN" in str(report.failures)


def test_pipeline_dry_run_plans_without_touching_tools(tmp_path, requests_mock: rm.Mocker):
    # no github endpoints registered: any call would raise
    report = run_review(
        mock_settings(), "o/r#7", out_dir=tmp_path, dry_run=True, post_comment=False
    )
    assert report.status.value == "success"
    assert report.plan is not None and len(report.plan.steps) == 3
    assert "Plan-only" in report.summary
    assert requests_mock.call_count == 0


def test_pipeline_invalid_ref_fails_gracefully(tmp_path):
    report = run_review(mock_settings(), "not-a-pr-ref", out_dir=tmp_path)
    assert report.status.value == "failed"
    assert "cannot parse PR reference" in report.failures[0]["error"]
    # outputs are still written: a failed run must be inspectable
    assert (tmp_path / "report.json").exists()


def test_pipeline_llm_429_fault_recovers_via_retry(tmp_path, requests_mock: rm.Mocker):
    mock_github(requests_mock)
    report = run_review(
        # 2 retries: attempt 1 burns on the injected 429, attempt 2 succeeds
        mock_settings(LLM_MAX_RETRIES="2"), "o/r#7", out_dir=tmp_path,
        post_comment=False, inject_failure="llm_429",
    )
    assert report.status.value == "success"
    assert report.usage.calls == 2
    trace = (tmp_path / "trace.jsonl").read_text(encoding="utf-8")
    assert "error" in trace  # the fault was visible in the trace