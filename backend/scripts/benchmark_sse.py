"""Measure five concurrent HTTP/SSE runs in distinct chats on a running API.

Run inside the API container so credentials stay in its server environment.
The output contains the actual model name and answer, never the password.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

import httpx


WEST_FIELD = {"lat": 47.25, "lon": 38.5}
LIVE_POINTS = [
    {"lat": 47.2357, "lon": 39.7015},  # Rostov-on-Don; soil raster has no data
    WEST_FIELD,
    {"lat": 49.1, "lon": 41.0},
    {"lat": 47.8, "lon": 42.2},
    {"lat": 46.6, "lon": 40.7},
]


@dataclass(frozen=True)
class RunSample:
    point: dict[str, float]
    first_event_s: float | None
    first_visible_s: float | None
    first_source_status_s: float | None
    total_s: float
    terminal: str
    recommendations: int
    model_name: str | None
    model_available: bool | None
    answer: str | None
    sources: dict[str, bool]
    source_reasons: dict[str, str | None] = field(default_factory=dict)


def _p95(values: list[float | None]) -> float | None:
    if not values or any(value is None for value in values):
        return None
    ordered = sorted(value for value in values if value is not None)
    # With five requests the nearest-rank p95 is the slowest observed run.
    return round(ordered[math.ceil(0.95 * len(ordered)) - 1], 3)


def summarize_samples(samples: list[RunSample]) -> dict:
    return {
        "requests": len(samples),
        "p95_first_event_s": _p95([sample.first_event_s for sample in samples]),
        "p95_first_visible_s": _p95([sample.first_visible_s for sample in samples]),
        "p95_first_source_status_s": _p95([sample.first_source_status_s for sample in samples]),
        "p95_total_s": _p95([sample.total_s for sample in samples]),
    }


def validate_profile(profile: str, report: dict) -> None:
    """Reject timing reports mislabeled as live or as deterministic fixtures."""
    demo_mode = report["demo_mode_env"] == "1"
    samples = report["samples"]
    if profile == "fixture":
        if not demo_mode or any(sample["model_name"] != "demo-fixture-model" for sample in samples):
            raise ValueError("fixture profile requires DEMO_MODE=1 and demo-fixture-model")
    elif profile == "live":
        if demo_mode or any(
            not sample["model_name"] or sample["model_name"] == "demo-fixture-model"
            for sample in samples
        ):
            raise ValueError("live profile requires DEMO_MODE disabled and a live model")
    else:
        raise ValueError(f"unknown profile: {profile}")

    if len(samples) != 5:
        raise ValueError(f"{profile} profile: expected five samples")
    expected_points = [WEST_FIELD] * 5 if profile == "fixture" else LIVE_POINTS
    for index, (sample, point) in enumerate(zip(samples, expected_points, strict=True)):
        if sample["terminal"] != "completed":
            raise ValueError(f"{profile} profile: sample {index + 1} not completed")
        if sample["point"] != point:
            raise ValueError(f"{profile} profile: unexpected point in sample {index + 1}")
        for timing in ("first_event_s", "first_visible_s", "total_s"):
            if sample.get(timing) is None:
                raise ValueError(f"{profile} profile: missing {timing} in sample {index + 1}")
        if sample["model_available"] is not True:
            raise ValueError(f"{profile} profile: model unavailable")
        if not 1 <= sample["recommendations"] <= 3:
            raise ValueError(f"{profile} profile: expected one to three recommendations")
        if profile == "live":
            for source in ("climate", "forecast", "crop_search"):
                if sample["sources"].get(source) is not True:
                    raise ValueError(f"live profile: {source} unavailable")
            if index == 0:
                if sample["sources"].get("soil") is not False or (
                    sample.get("source_reasons") or {}
                ).get("soil") != "nodata":
                    raise ValueError("live profile: city soil unavailable without nodata reason")
            elif sample["sources"].get("soil") is not True:
                raise ValueError(f"live profile: soil unavailable at field {index}")


async def run_one(
    client: httpx.AsyncClient,
    chat_id: str,
    csrf_token: str,
    point: dict[str, float],
    question: str,
) -> RunSample:
    """Measure from the POST to the terminal SSE event, including source status."""
    started_at = time.perf_counter()
    first_event_s = None
    first_visible_s = None
    first_source_status_s = None
    terminal = None
    terminal_at_s = None
    terminal_payload: dict = {}
    statuses: dict[str, bool] = {}
    source_reasons: dict[str, str | None] = {}
    async with client.stream(
        "POST", f"/api/chats/{chat_id}/messages",
        headers={"X-CSRF-Token": csrf_token, "Idempotency-Key": str(uuid4())},
        json={"question": question, "point": point},
    ) as response:
        response.raise_for_status()
        event_name = None
        data_lines: list[str] = []
        async for line in response.aiter_lines():
            if line.startswith("event:"):
                event_name = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif line == "":
                if not event_name or not data_lines:
                    event_name = None
                    data_lines.clear()
                    continue
                elapsed = time.perf_counter() - started_at
                payload = json.loads("\n".join(data_lines))
                if first_event_s is None:
                    first_event_s = elapsed
                if first_visible_s is None and event_name in {
                    "started", "source_status", "comparison_ready"
                }:
                    first_visible_s = elapsed
                if event_name == "source_status":
                    if first_source_status_s is None:
                        first_source_status_s = elapsed
                    name = str(payload["name"])
                    statuses[name] = bool(payload["available"])
                    source_reasons[name] = payload.get("reason")
                if event_name in {"completed", "run_error"}:
                    terminal = event_name
                    terminal_at_s = elapsed
                    terminal_payload = payload
                    break
                event_name = None
                data_lines.clear()

    if terminal is None:
        raise RuntimeError(f"chat {chat_id}: SSE stream ended without a terminal event")
    result = terminal_payload.get("result") or {}
    model = result.get("model") or {}
    return RunSample(
        point=point,
        first_event_s=round(first_event_s, 3) if first_event_s is not None else None,
        first_visible_s=round(first_visible_s, 3) if first_visible_s is not None else None,
        first_source_status_s=(
            round(first_source_status_s, 3) if first_source_status_s is not None else None
        ),
        total_s=round(terminal_at_s, 3),
        terminal=terminal,
        recommendations=len(result.get("recommendation_ids") or []),
        model_name=model.get("name"),
        model_available=model.get("available"),
        answer=result.get("answer") or terminal_payload.get("reason"),
        sources=statuses,
        source_reasons=source_reasons,
    )


async def benchmark(base_url: str, profile: str, username: str, password: str) -> dict:
    points = [WEST_FIELD] * 5 if profile == "fixture" else LIVE_POINTS
    origin = base_url.rstrip("/")
    timeout = httpx.Timeout(connect=10.0, read=240.0, write=10.0, pool=10.0)
    async with httpx.AsyncClient(
        base_url=origin, timeout=timeout, headers={"Origin": origin}
    ) as client:
        login = await client.post(
            "/api/auth/login", json={"username": username, "password": password}
        )
        login.raise_for_status()
        csrf = login.json()["csrf_token"]
        chats = []
        for _ in points:
            created = await client.post("/api/chats", headers={"X-CSRF-Token": csrf})
            created.raise_for_status()
            chats.append(created.json()["id"])
        samples = await asyncio.gather(*(
            run_one(client, chat_id, csrf, point, "Какие культуры подходят здесь и почему?")
            for chat_id, point in zip(chats, points, strict=True)
        ))
    return {
        "measured_at_utc": datetime.now(timezone.utc).isoformat(),
        "api_url": origin,
        "profile": profile,
        "demo_mode_env": os.getenv("DEMO_MODE", ""),
        "configured_model": os.getenv("GEMINI_MODEL", ""),
        "summary": summarize_samples(samples),
        "samples": [asdict(sample) for sample in samples],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--profile", choices=("fixture", "live"), required=True)
    args = parser.parse_args()
    username = os.getenv("BENCHMARK_USER")
    password = os.getenv("BENCHMARK_PASSWORD")
    if not username or not password:
        parser.error("set BENCHMARK_USER and BENCHMARK_PASSWORD in server environment")
    report = asyncio.run(benchmark(args.base_url, args.profile, username, password))
    json.dump(report, sys.stdout, ensure_ascii=False, indent=2)
    print()
    if any(sample["terminal"] != "completed" for sample in report["samples"]):
        raise SystemExit(1)
    try:
        validate_profile(args.profile, report)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        raise SystemExit(2) from None


if __name__ == "__main__":
    main()
