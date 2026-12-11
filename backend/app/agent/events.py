"""Application progress events produced by the ADK workflow."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal
from uuid import UUID


EventKind = Literal[
    "started", "source_status", "comparison_ready", "completed", "run_error"
]


@dataclass(frozen=True)
class WorkflowEvent:
    kind: EventKind
    run_id: UUID
    data: dict[str, Any]

    def payload(self) -> dict[str, Any]:
        """Return the JSON-ready envelope shared by HTTP and workflow users."""
        return {"run_id": str(self.run_id), **self.data}


def sse_frame(event: WorkflowEvent) -> bytes:
    """Encode one complete event so the HTTP server can flush it immediately."""
    payload = json.dumps(event.payload(), ensure_ascii=False, separators=(",", ":"))
    return f"event: {event.kind}\ndata: {payload}\n\n".encode("utf-8")
