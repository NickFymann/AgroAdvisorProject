"""The live smoke check must reject unusable numeric comparisons."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts import check_agent


def _result() -> dict:
    return {
        "model": {"name": "test-model", "available": True, "reason": None},
        "sources": {
            name: {"available": True, "reason": None}
            for name in ("climate", "soil", "forecast", "crop_search")
        },
        "kind": "analysis", "recommendation_ids": ["1232", "2114"],
        "forecast": {"available": True, "partial": False},
        "answer": "Числовое сравнение готово.",
    }


def _stub_live_dependencies(monkeypatch: pytest.MonkeyPatch, result: dict) -> None:
    class Connection:
        async def execute(self, *_args):
            pass

    class Acquire:
        async def __aenter__(self):
            return Connection()

        async def __aexit__(self, *_args):
            pass

    class Pool:
        def acquire(self):
            return Acquire()

    class Database:
        async def migrate(self):
            pass

        async def pool(self):
            return Pool()

        async def close(self):
            pass

    class Service:
        adk_app_name = "test-advisor"

        async def create_chat(self, _owner_id):
            return SimpleNamespace(id="test-chat", adk_session_id="test-session")

        async def delete_session(self, **_kwargs):
            pass

        async def close(self):
            pass

    class Workflow:
        async def run(self, *_args):
            yield SimpleNamespace(kind="completed", data={"result": result})

        async def close(self):
            pass

    service = Service()
    service.adk_sessions = service
    state = SimpleNamespace(database=Database(), chat_service=service, agent_workflow=Workflow())
    monkeypatch.setattr(check_agent, "create_app", lambda: SimpleNamespace(state=state))
    monkeypatch.setenv("GOOGLE_API_KEY", "controlled-test-key")


@pytest.mark.asyncio
@pytest.mark.parametrize("missing_source", ["climate", "soil"])
async def test_live_check_rejects_unavailable_numeric_source(
    monkeypatch: pytest.MonkeyPatch, missing_source: str
) -> None:
    result = _result()
    result["sources"][missing_source] = {"available": False, "reason": "timeout"}
    _stub_live_dependencies(monkeypatch, result)

    with pytest.raises(RuntimeError, match=missing_source):
        await check_agent.main()


@pytest.mark.asyncio
async def test_live_check_reports_and_rejects_partial_climate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result()
    result["sources"]["climate"] = {
        "available": True, "partial": True, "reason": "incomplete_climate_data",
    }
    result["model"] = {
        "name": "test-model", "available": False, "reason": "ClientConnectorDNSError",
    }
    _stub_live_dependencies(monkeypatch, result)

    with pytest.raises(RuntimeError, match="climate"):
        await check_agent.main()
    assert "climate:partial:incomplete_climate_data" in capsys.readouterr().out


@pytest.mark.parametrize("changes", [
    {"recommendation_ids": []},
    {"recommendation_ids": ["a", "a"]},
    {"recommendation_ids": ["a", "b", "c", "d"]},
    {"assessments": [{}]},
    {"answer": "Источник https://example.org"},
    {"answer": ""},
    {"kind": "conversation"},
])
def test_live_check_requires_a_shortlist_and_clean_field_reply(changes):
    with pytest.raises(RuntimeError):
        check_agent._assert_usable_result({**_result(), **changes})


@pytest.mark.asyncio
async def test_live_check_accepts_unavailable_forecast_and_search(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result()
    result["sources"]["forecast"] = {"available": False, "reason": "HTTP_503"}
    result["sources"]["crop_search"] = {"available": False, "reason": "timeout"}
    _stub_live_dependencies(monkeypatch, result)

    await check_agent.main()

    output = capsys.readouterr().out
    assert "forecast:HTTP_503" in output
    assert "recommendations=2" in output


@pytest.mark.asyncio
async def test_live_check_accepts_partial_forecast(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    result = _result()
    result["sources"]["forecast"] = {
        "available": True,
        "reason": "missing forecast values for one day",
    }
    result["forecast"]["partial"] = True
    _stub_live_dependencies(monkeypatch, result)

    await check_agent.main()

    assert "recommendations=2" in capsys.readouterr().out
