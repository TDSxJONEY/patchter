"""Tests for the code-analysis tool (offline; subprocesses are stubbed)."""
import subprocess

from patchter.tools.code_exec import ANALYZERS, CodeExecTool

TOOL = CodeExecTool()


def analyze(content: str, path: str = "app.py", **extra):
    return TOOL.run(action="analyze_files", files=[{"filename": path, "content": content}], **extra)


def categories(result):
    assert result.ok, result.error
    return [f["category"] for f in result.output["findings"]]


def messages(result):
    return " | ".join(f["message"] for f in result.output["findings"])


# ---------- builtin checks ----------


def test_clean_file_has_no_findings():
    result = analyze("def add(a, b):\n    return a + b\n")
    assert result.ok
    assert result.output["findings"] == []
    assert result.output["files_analyzed"] == 1


def test_syntax_error_is_critical():
    result = analyze("def broken(:\n    pass\n")
    assert result.ok
    findings = result.output["findings"]
    assert findings[0]["severity"] == "critical"
    assert "does not parse" in findings[0]["message"]


def test_eval_and_bare_except_detected():
    result = analyze("x = eval('1+1')\ntry:\n    pass\nexcept:\n    pass\n")
    msgs = messages(result)
    assert "eval()" in msgs
    assert "bare 'except:'" in msgs


def test_swallowed_exception_and_mutable_default_detected():
    result = analyze("def f(items=[]):\n    try:\n        return items\n    except ValueError:\n        pass\n")
    msgs = messages(result)
    assert "mutable default" in msgs
    assert "swallowed silently" in msgs


def test_open_without_encoding_detected_but_binary_mode_ignored():
    flagged = analyze("f = open('data.txt', 'w')\n")
    assert "encoding" in messages(flagged)
    not_flagged = analyze("f = open('data.bin', 'rb')\n")
    assert "encoding" not in messages(not_flagged)
    explicit = analyze("f = open('data.txt', 'w', encoding='utf-8')\n")
    assert "encoding" not in messages(explicit)


def test_long_line_and_todo_are_info():
    result = analyze("x = 1  # TODO: clean up\n" + "y = '" + "a" * 200 + "'\n")
    infos = [f for f in result.output["findings"] if f["severity"] == "info"]
    assert any("longer than" in f["message"] for f in infos)
    assert any("TODO/FIXME" in f["message"] for f in infos)


def test_non_python_files_skip_ast_checks():
    result = analyze("just some text\n", path="README.md")
    assert result.ok
    assert result.output["findings"] == []  # generic checks only, none triggered


def test_files_without_content_are_skipped():
    result = TOOL.run(action="analyze_files", files=[{"filename": "gone.py", "content": ""}])
    assert result.output["files_analyzed"] == 0


def test_diff_only_input_gets_generic_checks_not_ast_fabrication():
    """A diff hunk fed to ast.parse yields bogus syntax errors — so patch-only
    inputs must run diff-safe checks only, and say so."""
    patch = "@@ -0,0 +1,2 @@\n+def broken(:\n+x = 1  # TODO: finish this line"
    result = TOOL.run(action="analyze_files", files=[{"filename": "a.py", "patch": patch}])
    assert result.ok
    assert result.output["files_analyzed"] == 1
    # no fake syntax finding for the incomplete def...
    assert not any(f["category"] == "syntax" for f in result.output["findings"])
    # ...but the TODO marker on the added line IS reported
    assert any("TODO/FIXME" in f["message"] for f in result.output["findings"])
    assert any("diff only" in note for note in result.output["notes"])


def test_full_contents_take_priority_over_patches():
    result = TOOL.run(
        action="analyze_files",
        files=[{"filename": "a.py", "content": "x = eval('1')\n", "patch": "@@ x"}],
    )
    assert any("eval()" in f["message"] for f in result.output["findings"])
    assert result.output["notes"] == []  # analyzed from full content, no caveat


# ---------- external analyzer plumbing ----------


def test_unknown_analyzer_is_rejected():
    result = analyze("x = 1\n", analyzers=["pylance"])
    assert not result.ok
    assert "unknown analyzers" in result.error


def test_non_list_files_input_returns_ok_false():
    result = TOOL.run(action="analyze_files", files="definitely-not-a-list")
    assert not result.ok
    assert "must be a list" in result.error


def test_missing_analyzer_degrades_to_note_not_failure(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: None)
    result = analyze("x = eval('1')\n", analyzers=["builtin", "flake8", "bandit"])
    assert result.ok
    assert any("not installed" in note for note in result.output["notes"])
    assert any("eval()" in f["message"] for f in result.output["findings"])  # builtin still ran


def test_analyzer_timeout_becomes_partial_note(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "fake-exe")
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd="flake8", timeout=60)),
    )
    result = analyze("x = 1\n", analyzers=["flake8"])
    assert result.ok
    assert any("timed out" in note for note in result.output["notes"])


def test_flake8_output_is_parsed(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "fake-exe")

    class FakeProc:
        stdout = "app.py:3:1: F401 'os' imported but unused\napp.py:9:80: E501 line too long\n"

    monkeypatch.setattr("subprocess.run", lambda *a, **kw: FakeProc())
    result = analyze("x = 1\n", analyzers=["flake8"])
    findings = result.output["findings"]
    assert len(findings) == 2
    assert findings[0] == {
        "file": "app.py",
        "line": 3,
        "severity": "low",
        "category": "style",
        "message": "F401 'os' imported but unused",
        "suggested_fix": "Apply the linter's suggestion.",
        "evidence": "app.py:3:1: F401 'os' imported but unused",
    }


def test_bandit_json_output_is_parsed(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda _: "fake-exe")
    payload = (
        '{"results": [{"filename": "app.py", "line_number": 12, '
        '"issue_severity": "HIGH", "test_name": "blacklist", '
        '"issue_text": "use of eval", "code": "eval(x)"}]}'
    )

    class FakeProc:
        stdout = payload

    monkeypatch.setattr("subprocess.run", lambda *a, **kw: FakeProc())
    result = analyze("x = 1\n", analyzers=["bandit"])
    findings = result.output["findings"]
    assert findings[0]["severity"] == "high"
    assert findings[0]["line"] == 12
    assert "eval" in findings[0]["message"]


def test_analyzer_argv_is_allowlisted():
    """Defence in depth: a PR cannot smuggle in new analyzer commands."""
    assert set(ANALYZERS) == {"flake8", "radon", "bandit"}
    for argv, timeout in ANALYZERS.values():
        assert all(isinstance(part, str) for part in argv)
        assert timeout <= 120