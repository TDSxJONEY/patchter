"""Structured run trace: an append-only JSONL log of every agent decision.

The trace is a first-class deliverable (sample transcripts) and a debugging
tool: plan emitted, each tool call in/out, every retry, replan, and failure
lands here as one JSON object per line.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, TextIO

from typing_extensions import Self


class TraceLogger:
    """Append-only JSONL tracer with optional pretty console echo.

    Usage:
        with TraceLogger(Path("out/trace.jsonl")) as trace:
            trace.log("plan", steps=3)
    """

    def __init__(
        self,
        path: Path | None = None,
        echo: bool = True,
        stream: TextIO | None = None,
        clock=time.time,
    ) -> None:
        self.path = path
        self._echo = echo
        self._stream = stream or sys.stderr
        self._clock = clock
        self._fh: TextIO | None = None
        self.events: list = []
        if path is not None:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._fh = path.open("a", encoding="utf-8")

    # ---------- core ----------

    def log(self, event: str, **data: Any) -> dict:
        """Record one event; returns the event dict (handy for tests)."""
        record = {"ts": round(self._clock(), 3), "event": event, **data}
        self.events.append(record)
        if self._fh is not None:
            self._fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            self._fh.flush()
        if self._echo:
            self._render(event, data)
        return record

    # ---------- convenience wrappers (readable call sites) ----------

    def run_start(self, run_id: str, goal: str, repo: str, pr_number: int | None) -> None:
        self.log("run_start", run_id=run_id, goal=goal, repo=repo, pr=pr_number)

    def llm_call(self, provider: str, model: str, purpose: str) -> None:
        self.log("llm_call", provider=provider, model=model, purpose=purpose)

    def llm_result(self, provider: str, model: str, tokens: int, purpose: str) -> None:
        self.log(
            "llm_result", provider=provider, model=model, tokens=tokens, purpose=purpose
        )

    def plan(self, rationale: str, step_count: int) -> None:
        self.log("plan", rationale=rationale, steps=step_count)

    def replan(self, reason: str, step_count: int) -> None:
        self.log("replan", reason=reason, steps=step_count)

    def step_start(self, index: int, tool: str, description: str) -> None:
        self.log("step_start", index=index, tool=tool, description=description)

    def tool_call(self, tool: str, inputs: dict) -> None:
        self.log("tool_call", tool=tool, inputs=inputs)

    def tool_result(self, tool: str, ok: bool, duration_ms: int, error: str | None) -> None:
        self.log("tool_result", tool=tool, ok=ok, duration_ms=duration_ms, error=error)

    def error(self, message: str, **data: Any) -> None:
        self.log("error", message=message, **data)

    def run_end(self, status: str, findings: int, failures: int) -> None:
        self.log("run_end", status=status, findings=findings, failures=failures)

    # ---------- internals ----------

    def _render(self, event: str, data: dict) -> None:
        parts = [f"\n[trace {self._fmt_ts()}] {event}"]
        for key, value in data.items():
            parts.append(f"  {key}: {self._shorten(value)}")
        self._stream.write("\n".join(parts) + "\n")
        self._stream.flush()

    @staticmethod
    def _shorten(value: Any, limit: int = 160) -> str:
        text = value if isinstance(value, str) else json.dumps(value, default=str)
        text = " ".join(text.split())
        return text if len(text) <= limit else text[: limit - 3] + "..."

    def _fmt_ts(self) -> str:
        return time.strftime("%H:%M:%S", time.localtime(self.events[-1]["ts"]))

    def close(self) -> None:
        if self._fh is not None:
            self._fh.close()
            self._fh = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()