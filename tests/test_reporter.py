"""Tests for synthesis parsing, markdown rendering, and output writing."""
import json

from patchter.llm_client import LLMResponse
from patchter.reporter import (
    _parse_synthesis,
    render_markdown,
    synthesize_review,
    write_outputs,
)
from patchter.schemas import (
    Finding,
    Plan,
    RunReport,
    RunStatus,
    Severity,
    Step,
    StepOutcome,
    ToolResult,
)
from patchter.trace import TraceLogger

STUB_PROVIDER = type("P", (), {"name": "mock", "model": "m"})()


class StubClient:
    providers = (STUB_PROVIDER,)

    def __init__(self, text):
        self.text = text

    def complete(self, messages, **kwargs):
        return LLMResponse(self.text, "mock", "m", 10, 5, 1)


def make_report():
    step = Step(description="Analyze", tool="code_exec", inputs={"action": "analyze_files"})
    outcome = StepOutcome(
        step=step,
        status="failed",
        result=ToolResult(tool="code_exec", ok=False, error="analyzer crashed"),
        attempts=2,
    )
    return RunReport(
        run_id="r1",
        repo="o/r",
        pr_number=7,
        goal="g",
        status=RunStatus.PARTIAL,
        plan=Plan(goal="g", rationale="fetch then analyze", steps=[step]),
        steps=[outcome],
        findings=[
            Finding(
                file="app.py",
                line=12,
                severity=Severity.HIGH,
                category="security",
                message="eval on user input",
                suggested_fix="use ast.literal_eval",
                evidence="eval(x)",
            )
        ],
        failures=[{"step": "Analyze", "error": "analyzer crashed"}],
        summary="One high-severity issue found.",
    )


def test_parse_synthesis_valid():
    result = _parse_synthesis(
        '{"summary": "looks fine", "findings": ['
        '{"file": "a.py", "message": "issue", "severity": "high", "line": 3}]}'
    )
    assert result.summary == "looks fine"
    assert len(result.findings) == 1
    assert result.findings[0].severity == Severity.HIGH


def test_parse_synthesis_invalid_json_degrades():
    result = _parse_synthesis("I am not JSON")
    assert result.findings == []
    assert "invalid JSON" in result.summary


def test_parse_synthesis_skips_malformed_findings_but_keeps_valid_ones():
    result = _parse_synthesis(
        '{"summary": "s", "findings": [{"file": "a.py", "message": "ok"}, {"nope": 1}]}'
    )
    assert len(result.findings) == 1
    assert result.invalid_entries == 1


def test_synthesize_review_traces_llm_calls():
    tracer = TraceLogger(path=None, echo=False)
    result = synthesize_review(
        StubClient('{"summary": "s", "findings": []}'),
        tracer,
        goal="g",
        pr={"title": "t"},
        files=[{"filename": "a.py", "content": "x = 1"}],
        analysis={"findings": []},
    )
    assert result.summary == "s"
    events = [e["event"] for e in tracer.events]
    assert events == ["llm_call", "llm_result"]


def test_render_markdown_contains_all_sections():
    report = make_report()
    md = render_markdown(report)
    assert "## " in md
    assert "### Findings (1)" in md
    assert "| 🔴 high | `app.py` | 12 | security |" in md
    assert "### How this review happened" in md
    assert "❌ `code_exec` — Analyze (attempt 2)" in md
    assert "**Failures & recoveries**" in md
    assert "### Run metadata" in md
    assert "llm calls: 0" in md


def test_render_markdown_comment_variant_is_a_single_header():
    md = render_markdown(make_report(), for_comment=True)
    first_line = md.splitlines()[0]
    assert first_line.startswith("## ")
    assert not first_line.startswith("# ")  # exactly one H2, no stray H1


def test_write_outputs_creates_json_and_md(tmp_path):
    report = make_report()
    paths = write_outputs(tmp_path, report, "# body")
    assert paths["report_json"].exists() and paths["report_md"].exists()
    data = json.loads(paths["report_json"].read_text(encoding="utf-8"))
    assert data["run_id"] == "r1"
    assert data["status"] == "partial"
    assert data["findings"][0]["severity"] == "high"