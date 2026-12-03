"""Interactive response modes: `ask` (Q&A) and `diagram` (Mermaid).

Share one shape with review mode (structured report.json + trace + a GitHub
side-effect), but the pipeline is deliberately shorter: fetch PR -> fetch
contents -> LLM -> post a plain reply comment. No plan/executor (a single
question is one step) and no sticky-comment upsert (replies are per-interaction).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from patchter.config import Settings
from patchter.diagram import generate_diagram
from patchter.faults import FaultInjector, build_client
from patchter.qa import answer_question
from patchter.tools import build_registry
from patchter.trace import TraceLogger

RESPOND_MODES = ("ask", "diagram")


@dataclass
class RespondResult:
    status: str  # success | partial | failed
    detail: str
    out_dir: Path


def run_respond(
    settings: Settings,
    pr_ref: str,
    *,
    mode: str,
    question: str = "",
    out_dir: Path = Path("out"),
    echo_trace: bool = True,
) -> RespondResult:
    """Answer a question or draw a diagram, then post the reply comment."""
    from patchter.runner import parse_pr_ref  # local import: avoids an import cycle

    repo, number = parse_pr_ref(pr_ref)

    with TraceLogger(out_dir / "trace.jsonl", echo=echo_trace) as tracer:
        registry = build_registry(settings)
        github = registry["github"]
        client = build_client(settings, FaultInjector())  # interactive replies are not failure demos

        def read(action: str) -> dict[str, Any]:
            result = github.run(action=action, repo=repo, number=number)
            if not result.ok:
                raise RuntimeError(result.error or "github tool failed")
            return result.output

        try:
            pr = read("get_pr")
            files_result = read("get_contents")
        except Exception as exc:  # noqa: BLE001 - unreadable PR is a documented failure, not a crash
            return _write_failure(out_dir, f"could not read the PR: {exc}")

        files = files_result.get("contents", [])
        findings = _latest_findings()

        if mode == "ask":
            tracer.llm_call(
                client.providers[0].name, client.providers[0].model, "qa"
            )
            outcome = answer_question(
                client, question, pr=pr, files=files, findings=findings
            )
            body = f"### 🩹 Patchter answer\n\n{outcome.answer or outcome.error}"
            detail = "answer posted"
        else:
            tracer.llm_call(
                client.providers[0].name, client.providers[0].model, "diagram"
            )
            outcome = generate_diagram(client, pr=pr, files=files)
            if outcome.error:
                body = f"### 🩹 Patchter diagram\n\n{outcome.error}"
            else:
                body = (
                    f"### 🩹 Patchter diagram ({outcome.diagram_type})\n\n"
                    f"```mermaid\n{outcome.mermaid}\n```"
                )
            detail = "diagram posted"

        reply = github.run(action="post_comment", repo=repo, number=number, body=body)
        reply_ok = reply.ok
        status = "success" if reply_ok else "failed"
        detail = detail if reply_ok else f"{detail} failed: {reply.error}"

        (out_dir / "report.json").write_text(
            json.dumps(
                {
                    "mode": mode,
                    "question": question,
                    "status": status,
                    "summary": _reply_text(outcome),  # the REPLY TEXT, not the run status line
                    "detail": detail,
                    "provider": f"{client.providers[0].name}:{client.providers[0].model}",
                    "error": getattr(outcome, "error", "") or None,
                    "usage": {
                        "calls": outcome.llm_calls,
                        "prompt_tokens": outcome.prompt_tokens,
                        "completion_tokens": outcome.completion_tokens,
                    },
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
        return RespondResult(status, detail, out_dir)


def _reply_text(outcome: Any) -> str:
    """The artifact this run posted to the PR thread, for the dashboard."""
    answer = getattr(outcome, "answer", "") or ""
    if answer:
        return answer
    mermaid = getattr(outcome, "mermaid", "") or ""
    if mermaid:
        return f"```mermaid\n{mermaid}\n```"
    return getattr(outcome, "error", "") or "(no reply text)"


def _latest_findings() -> list[dict[str, Any]]:
    """Prior findings come from the cloud's stored review (injected via the
    REVIEW_FINDINGS env in the manifest). Local runs answer from live PR data."""
    raw = os.environ.get("REVIEW_FINDINGS", "")
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, ValueError):
        return []


def _write_failure(out_dir: Path, error: str) -> RespondResult:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(
        json.dumps({"mode": "respond", "status": "failed", "detail": error}, indent=2),
        encoding="utf-8",
    )
    return RespondResult("failed", error, out_dir)