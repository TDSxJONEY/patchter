"""Interactive PR Q&A: answer a reviewer's `@patchter <question>` in-thread.

Stateless by design: evidence = live PR data + the findings from the latest
stored review (passed in by the caller). No session, no memory of past
questions — each answer cites its evidence.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

QA_SYSTEM_PROMPT = """You are the reviewer of Patchter, an autonomous pull-request review \
agent. A reviewer is asking you a question about THIS pull request in a PR comment. Answer \
it concretely, in Markdown, in under 200 words.

Rules:
- Ground every claim in the evidence below (PR diff, file contents, prior review findings). \
Quote the file and line you rely on.
- If the evidence does not answer the question, say exactly that - never speculate.
- Address the reviewer directly, as a reply in a PR thread. No preamble like "Great question".
- If the question is ambiguous, answer the most likely reading and note the assumption.
"""


@dataclass
class QaResult:
    answer: str = ""
    llm_calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""


def answer_question(
    client: Any,
    question: str,
    *,
    pr: dict[str, Any],
    files: list[dict[str, Any]],
    findings: list[dict[str, Any]],
) -> QaResult:
    """Answer one question about the PR. Never raises — failures become text."""
    payload = {
        "question": question,
        "pr": {k: pr.get(k) for k in ("title", "body", "head_ref", "base_ref")},
        "files": files[:20],
        "prior_findings": findings,
    }
    messages = [
        {"role": "system", "content": QA_SYSTEM_PROMPT},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False)[:60_000]},
    ]
    try:
        response = client.complete(messages, purpose="qa")
    except Exception as exc:  # noqa: BLE001 - provider failure must become a readable reply, not a crash
        return QaResult(error=f"Patchter could not answer ({exc}). Try `@patchter review` again.")
    answer = (response.text or "").strip()
    if not answer:
        return QaResult(error="Patchter returned an empty answer. Try rephrasing.")
    return QaResult(
        answer=answer,
        llm_calls=1,
        prompt_tokens=response.prompt_tokens,
        completion_tokens=response.completion_tokens,
    )