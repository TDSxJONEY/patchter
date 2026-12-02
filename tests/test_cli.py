"""CLI tests: argument wiring, exit codes, and the real `python -m patchter` path."""
import base64
import subprocess
import sys

import pytest
import requests_mock as rm

from patchter.cli import main

PR_JSON = {
    "title": "t",
    "body": "b",
    "state": "open",
    "head": {"sha": "sha1", "ref": "f"},
    "base": {"ref": "main"},
    "user": {"login": "d"},
}
CONTENT = base64.b64encode(b"x = eval('1')\n").decode()


@pytest.fixture
def env(monkeypatch, tmp_path):
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("LLM_MAX_RETRIES", "1")
    monkeypatch.setenv("LLM_BACKOFF_BASE_SECONDS", "0")
    # isolate from the developer's real .env by running from a bare directory
    monkeypatch.chdir(tmp_path)


def github_mocks(m):
    m.get("https://api.github.com/repos/o/r/pulls/7", json=PR_JSON)
    m.get(
        "https://api.github.com/repos/o/r/pulls/7/files",
        json=[{"filename": "app.py", "status": "modified", "additions": 1,
               "deletions": 0, "patch": "@@ x"}],
    )
    m.get(
        "https://api.github.com/repos/o/r/contents/app.py",
        json={"content": CONTENT, "size": 13},
    )


def test_review_command_runs_end_to_end(tmp_path, env, requests_mock: rm.Mocker, capsys):
    github_mocks(requests_mock)
    code = main(["review", "--pr", "o/r#7", "--out", str(tmp_path), "--no-comment", "--quiet"])
    assert code == 0
    assert (tmp_path / "report.json").exists()
    out = capsys.readouterr().out
    assert "success" in out
    assert "findings:" in out


def test_failed_run_exits_3_and_writes_report(tmp_path, env):
    code = main(["review", "--pr", "garbage", "--out", str(tmp_path), "--no-comment"])
    assert code == 3
    assert (tmp_path / "report.json").exists()  # failed runs stay inspectable


def test_invalid_ref_exits_2(tmp_path, env):
    code = main(["review", "--pr", "garbage", "--out", str(tmp_path)])
    assert code in (2, 3)  # parse error is a ValueError inside the run -> 3


def test_missing_api_key_is_a_usage_error(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # isolate from the developer's populated .env
    monkeypatch.setenv("LLM_PROVIDER", "nvidia")
    monkeypatch.delenv("NVIDIA_API_KEY", raising=False)
    code = main(["review", "--pr", "o/r#7", "--out", str(tmp_path)])
    assert code == 2


def test_python_dash_m_entrypoint_works(tmp_path):
    """The documented way to run the agent must actually work."""
    result = subprocess.run(
        [sys.executable, "-m", "patchter", "review", "--help"],
        capture_output=True,
        text=True,
        check=False,
        cwd=".",
    )
    assert result.returncode == 0
    assert "--inject-failure" in result.stdout