"""Offline tests for the interactive modes (stub client + stub github tool)."""
import json

from patchter.diagram import DiagramResult, extract_mermaid, generate_diagram
from patchter.qa import QaResult, answer_question


class StubClient:
    providers = (type("P", (), {"name": "mock", "model": "m"})(),)

    def __init__(self, text):
        self.text = text

    def complete(self, messages, **kwargs):
        return type("R", (), {
            "text": self.text,
            "prompt_tokens": 11,
            "completion_tokens": 7,
            "provider": "mock",
            "model": "m",
        })()


PR = {"title": "add login", "body": "b", "head_ref": "f", "base_ref": "main"}
FILES = [{"filename": "app.py", "content": "x = eval('1')\n"}]


def test_answer_question_grounded():
    result = answer_question(
        StubClient("The `eval` on app.py line 1 executes the raw string."),
        "why is eval used?",
        pr=PR,
        files=FILES,
        findings=[],
    )
    assert isinstance(result, QaResult)
    assert "eval" in result.answer
    assert result.llm_calls == 1
    assert result.prompt_tokens == 11


def test_answer_question_provider_failure_becomes_text():
    class Boom:
        providers = (type("P", (), {"name": "mock", "model": "m"})(),)

        def complete(self, messages, **kwargs):
            raise RuntimeError("429 from provider")

    result = answer_question(Boom(), "why?", pr=PR, files=FILES, findings=[])
    assert result.error
    assert "429" in result.error
    assert result.answer == ""  # never fabricates an answer


def test_extract_mermaid_from_fence_and_json():
    fenced = "some preamble\n```mermaid\nflowchart TD\n  A-->B\n```\ntrailing"
    assert extract_mermaid(fenced) == "flowchart TD\n  A-->B"
    bare = '```\nsequenceDiagram\n  A->>B: hi\n```'
    assert extract_mermaid(bare).startswith("sequenceDiagram")
    js = json.dumps({"diagram_type": "flowchart TD", "mermaid": "flowchart TD\n A-->B"})
    assert extract_mermaid(js).startswith("flowchart TD")
    assert extract_mermaid("") == ""


def test_generate_diagram_happy_path():
    payload = json.dumps({
        "diagram_type": "flowchart TD",
        "mermaid": "flowchart TD\n  A[Login] --> B[Session]",
    })
    result = generate_diagram(StubClient(payload), pr=PR, files=FILES)
    assert isinstance(result, DiagramResult)
    assert result.diagram_type == "flowchart TD"
    assert result.mermaid.startswith("flowchart TD")
    assert result.llm_calls == 1


def test_generate_diagram_failure_paths():
    no_mermaid = generate_diagram(StubClient("I refuse to draw."), pr=PR, files=FILES)
    assert no_mermaid.error and not no_mermaid.mermaid

    class Boom:
        providers = (type("P", (), {"name": "mock", "model": "m"})(),)

        def complete(self, messages, **kwargs):
            raise RuntimeError("timeout")

    exploded = generate_diagram(Boom(), pr=PR, files=FILES)
    assert "timeout" in exploded.error
