"""The acceptance timing tool must measure the real SSE terminal result."""

import asyncio
import json
import time

import httpx
import pytest

from scripts.benchmark_sse import LIVE_POINTS, WEST_FIELD, RunSample, run_one, summarize_samples, validate_profile

VALID_TIMING = {"first_event_s": 0.1, "first_visible_s": 0.1, "total_s": 1.0}


@pytest.mark.asyncio
async def test_run_one_records_first_event_progress_and_completed_result() -> None:
    class DelayedFrames(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'event: started\ndata: {"run_id":"run-1"}\n\n'
            await asyncio.sleep(0.05)
            yield (b': heartbeat\n\n'
                   b'event: source_status\ndata: {"run_id":"run-1","name":"climate","available":true}\n\n')
            yield (b'event: source_status\ndata: {"run_id":"run-1","name":"soil",'
                   b'"available":false,"reason":"nodata"}\n\n')
            await asyncio.sleep(0.05)
            yield ('event: completed\ndata: {"run_id":"run-1","result":'
                   '{"recommendation_ids":["1232","2114"],"model":{"name":"fixture-model","available":true},'
                   '"answer":"Пшеница подходит."}}\n\n').encode('utf-8')

        async def aclose(self):
            await asyncio.sleep(0.05)

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/chats/chat-1/messages"
        payload = json.loads(request.content)
        assert payload["point"] == {"lat": 47.25, "lon": 38.5}
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=DelayedFrames())

    async with httpx.AsyncClient(
        base_url="http://api:8000", transport=httpx.MockTransport(respond)
    ) as client:
        wall_start = time.perf_counter()
        sample = await run_one(
            client, "chat-1", "csrf", {"lat": 47.25, "lon": 38.5}, "Что посадить?"
        )
        wall_total = time.perf_counter() - wall_start

    assert sample.terminal == "completed"
    assert sample.first_event_s is not None
    assert sample.first_visible_s is not None
    assert sample.first_visible_s == sample.first_event_s  # started is now shown in UI
    assert sample.first_source_status_s - sample.first_visible_s >= 0.02
    assert sample.total_s - sample.first_source_status_s >= 0.02
    assert wall_total - sample.total_s >= 0.04  # stream close follows the terminal frame
    assert sample.recommendations == 2
    assert sample.model_name == "fixture-model"
    assert sample.model_available is True
    assert sample.answer == "Пшеница подходит."
    assert sample.sources["soil"] is False
    assert sample.source_reasons["soil"] == "nodata"


def test_five_sample_p95_uses_nearest_rank_and_keeps_full_time_separate() -> None:
    samples = [
        RunSample(
            point={"lat": 47.25, "lon": 38.5},
            first_event_s=first,
            first_visible_s=first,
            first_source_status_s=progress,
            total_s=total,
            terminal="completed", recommendations=3,
            model_name="fixture-model", model_available=True,
            answer="Пшеница подходит.", sources={"climate": True},
        )
        for first, progress, total in [
            (0.10, 0.20, 1.0), (0.30, 0.40, 2.0), (0.20, 0.50, 3.0),
            (0.40, 0.60, 4.0), (0.90, 1.20, 5.0),
        ]
    ]

    summary = summarize_samples(samples)

    assert summary == {
        "requests": 5,
        "p95_first_event_s": 0.90,
        "p95_first_visible_s": 0.90,
        "p95_first_source_status_s": 1.20,
        "p95_total_s": 5.0,
    }


@pytest.mark.asyncio
async def test_error_after_started_has_no_source_status_timing() -> None:
    frames = ('event: started\ndata: {"run_id":"run-1"}\n\n'
              'event: run_error\ndata: {"run_id":"run-1","reason":"source_failure"}\n\n')
    async with httpx.AsyncClient(
        base_url="http://api:8000",
        transport=httpx.MockTransport(lambda _: httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=frames
        )),
    ) as client:
        sample = await run_one(
            client, "chat-1", "csrf", {"lat": 47.25, "lon": 38.5}, "Что посадить?"
        )
    assert sample.terminal == "run_error"
    assert sample.first_event_s is not None
    assert sample.first_visible_s == sample.first_event_s
    assert sample.first_source_status_s is None
    assert sample.answer == "source_failure"


def test_profile_validation_rejects_mislabeled_live_run() -> None:
    samples = [{
        **VALID_TIMING,
        "point": WEST_FIELD, "model_name": "demo-fixture-model",
        "model_available": True, "terminal": "completed", "recommendations": 3,
        "sources": {"climate": True, "forecast": True, "crop_search": True, "soil": True},
        "source_reasons": {"soil": None},
    } for _ in range(5)]
    report = {"demo_mode_env": "1", "samples": samples}
    validate_profile("fixture", report)
    with pytest.raises(ValueError, match="live profile"):
        validate_profile("live", report)
    with pytest.raises(ValueError, match="five"):
        validate_profile("fixture", {**report, "samples": samples[:4]})
    with pytest.raises(ValueError, match="completed"):
        validate_profile("fixture", {**report, "samples": [{**samples[0], "terminal": "run_error"}, *samples[1:]]})
    with pytest.raises(ValueError, match="point"):
        validate_profile("fixture", {**report, "samples": [{**samples[0], "point": LIVE_POINTS[0]}, *samples[1:]]})


@pytest.mark.parametrize("override", [
    {"model_available": False},
    {"recommendations": 0},
    {"recommendations": 10},
    {"first_event_s": None},
    {"first_visible_s": None},
    {"total_s": None},
])
def test_fixture_profile_rejects_unavailable_model_invalid_recommendations_or_sse_timing(override: dict) -> None:
    sample = {
        **VALID_TIMING,
        "point": WEST_FIELD, "terminal": "completed", "model_name": "demo-fixture-model",
        "model_available": True, "recommendations": 3,
        "sources": {"climate": True, "forecast": True, "crop_search": True, "soil": True},
        "source_reasons": {"soil": None},
    }
    report = {"demo_mode_env": "1", "samples": [dict(sample) for _ in range(5)]}
    validate_profile("fixture", report)
    bad_samples = [*report["samples"]]
    bad_samples[0] = {**sample, **override}
    with pytest.raises(ValueError):
        validate_profile("fixture", {**report, "samples": bad_samples})


def test_live_profile_requires_model_and_core_sources_but_allows_city_soil_gap() -> None:

    samples = [{
        **VALID_TIMING,
        "point": point, "terminal": "completed", "model_name": "gemini-3.5-flash-lite",
        "model_available": True, "recommendations": 3,
        "sources": {"climate": True, "forecast": True, "crop_search": True, "soil": index != 0},
        "source_reasons": {"soil": "nodata" if index == 0 else None},
    } for index, point in enumerate(LIVE_POINTS)]
    report = {"demo_mode_env": "0", "samples": samples}
    validate_profile("live", report)
    with pytest.raises(ValueError, match="live model"):
        validate_profile("live", {**report, "samples": [{**samples[0], "model_name": None}, *samples[1:]]})
    with pytest.raises(ValueError, match="five"):
        validate_profile("live", {**report, "samples": samples[:4]})
    with pytest.raises(ValueError, match="point"):
        validate_profile("live", {**report, "samples": [samples[1], samples[0], *samples[2:]]})
    with pytest.raises(ValueError, match="model unavailable"):
        validate_profile("live", {**report, "samples": [{**samples[0], "model_available": False}, *samples[1:]]})
    with pytest.raises(ValueError, match="climate unavailable"):
        validate_profile("live", {**report, "samples": [{**samples[0], "sources": {**samples[0]["sources"], "climate": False}}, *samples[1:]]})


def test_live_profile_rejects_missing_field_soil_and_city_source_failure() -> None:
    samples = [{
        **VALID_TIMING,
        "point": point, "terminal": "completed", "model_name": "gemini-3.5-flash-lite",
        "model_available": True, "recommendations": 3,
        "sources": {"climate": True, "forecast": True, "crop_search": True, "soil": False},
        "source_reasons": {"soil": "nodata"},
    } for point in LIVE_POINTS]
    report = {"demo_mode_env": "0", "samples": samples}
    with pytest.raises(ValueError, match="soil unavailable at field"):
        validate_profile("live", report)

    samples = [
        {**samples[0], "sources": {**samples[0]["sources"], "soil": False},
         "source_reasons": {"soil": "timeout"}},
        *[{**sample, "sources": {**sample["sources"], "soil": True}} for sample in samples[1:]],
    ]
    with pytest.raises(ValueError, match="city soil.*nodata"):
        validate_profile("live", {**report, "samples": samples})
    with pytest.raises(ValueError, match="city soil.*nodata"):
        validate_profile("live", {**report, "samples": [{key: value for key, value in samples[0].items() if key != "source_reasons"}, *samples[1:]]})

    city_with_soil = {
        **samples[0],
        "sources": {**samples[0]["sources"], "soil": True},
        "source_reasons": {"soil": None},
    }
    with pytest.raises(ValueError, match="city soil.*nodata"):
        validate_profile("live", {**report, "samples": [city_with_soil, *samples[1:]]})
