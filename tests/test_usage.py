import gzip
import json
import sqlite3
import tomllib
from datetime import UTC, datetime
from time import time

import pytest
from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer

from harn import usage
from harn.draft_runs import DraftQueue
from harn.drafting import codex_command
from harn.model_proxy import proxy_app
from harn.pricing import RATES, estimate
from harn.telegram import deliver_one, handle_update
from tests.fixtures import event
from tests.test_ask import drain, reviewed, topic


@pytest.mark.parametrize("model,tier,inputs,cached,outputs,units", [
    ("gpt-5.5-2026-04-23", "default", 272000, 1000, 100, 13585000000),
    ("gpt-5.5", "default", 272001, 1000, 100, 27155100000),
    ("gpt-5.4", "priority", 20, 2, 3, 1810000),
    ("gpt-6.1-terra", "flex", 100, 10, 1, 477500),
    ("gpt-6-luna", "default", 20, 10, 0, 11000),
    ("gpt-6.2-sol", "fast", 10, 5, 1, 410000),
])
def test_tariffs(model, tier, inputs, cached, outputs, units):
    assert estimate(model, tier, inputs, cached, outputs) == (units, True)


@pytest.mark.asyncio
async def test_usage_includes_resumed_ask_turn(reviewed, settings, store, bot, tmp_path):
    thread, _, _ = reviewed
    await handle_update(topic(40, "/ask"), settings, store)
    await handle_update(topic(41, "What does the proposal mean?"), settings, store)
    queue = DraftQueue(store.engine, settings)
    run = await queue.next_run(int(time()), 600)
    assert run.asking and run.resume_thread == thread
    command = codex_command(run)
    assert "resume" in command and command[-3] == thread
    config = tomllib.loads("\n".join(command[i + 1] for i, flag in enumerate(command) if flag == "-c"))
    provider = config["model_providers"][config["model_provider"]]

    async def upstream(request):
        assert "X-Harn-Task-Id" not in request.headers
        result = {"id": "resp_ask", "model": "gpt-5.4", "service_tier": "priority",
                  "usage": {"input_tokens": 20, "input_tokens_details": {"cached_tokens": 2}, "output_tokens": 3}}
        data = json.dumps({"type": "response.completed", "response": result})
        return web.Response(text=f"data: {data}\n\n", content_type="text/event-stream")

    app = web.Application()
    app.router.add_post("/responses", upstream)
    async with TestServer(app) as server:
        proxy = proxy_app(str(server.make_url("/responses")), "private", tmp_path / "usage.db")
        async with TestServer(proxy) as endpoint, ClientSession() as client:
            settings.model_proxy_url = str(endpoint.make_url("")).rstrip("/")
            await queue.launched(run)
            async with client.post(endpoint.make_url("/v1/responses"), headers=provider["http_headers"],
                                   json={"model": run.model, "input": command[-1], "stream": True}) as response:
                assert "response.completed" in await response.text()
            await queue.finish(run, result={"answer": "Ready for review."})
            await drain(bot, store)
            await handle_update(topic(42, "/usage"), settings, store)
            await handle_update(event(43, "/usage", thread_id=None), settings, store)
            task, general = await drain(bot, store)
    assert "Task #2" in task and "Service" in general
    for report in (task, general):
        assert "Input tokens: 20 (cached: 2)" in report and "Output tokens: 3" in report
    assert task.count("Estimated cost: 0.00$") == 1
    assert "Codex sessions:" in task
    assert general.count("Estimated cost: 0.00$") == 3
    assert "Codex sessions:" not in general


@pytest.mark.asyncio
async def test_telegram_usage_scopes_and_missing_metrics(tmp_path, settings, store, bot, catalog, monkeypatch):
    path = tmp_path / "usage.db"

    async def upstream(request):
        assert "X-Harn-Task-Id" not in request.headers
        assert request.headers["Authorization"] == "Bearer private"
        body = {"id": "resp_1", "status": "completed", "model": "gpt-5.4", "service_tier": "priority",
                "usage": {"input_tokens": 20, "input_tokens_details": {"cached_tokens": 2}, "output_tokens": 3},
                "output": [{"type": "message", "content": [{"type": "output_text", "text": "OK"}]}]}
        return web.Response(body=gzip.compress(json.dumps(body).encode()), content_type="application/json",
                            headers={"Content-Encoding": "gzip"})

    app = web.Application()
    app.router.add_post("/responses", upstream)
    async with TestServer(app) as server:
        url = str(server.make_url("/responses"))
        async with TestServer(proxy_app(url, "private", path)) as proxy, ClientSession() as client:
            async with client.post(proxy.make_url("/v1/responses"), headers={"X-Harn-Task-Id": "1"},
                                   json={"model": "gpt-5.4", "stream": False}) as response:
                assert (await response.json())["id"] == "resp_1"

    await handle_update(event(1), settings, store)
    await handle_update(event(2, thread_id=11), settings, store)
    await drain(bot, store)

    for task, model, tier, cached in [(2, "gpt-5.5", "default", 5), (None, "unknown", "default", 0),
                                      (1, "gpt-5.5", "unknown", 3), (1, "gpt-5.5", "default", None)]:
        key = usage.begin(path, task)
        usage.record(path, key, {"id": str(key), "model": model, "service_tier": tier,
                                "usage": {"input_tokens": 10, "input_tokens_details": {"cached_tokens": cached},
                                          "output_tokens": 1}})
    monkeypatch.delitem(RATES, "gpt-5.4")
    await store.select_model(4, -42, "another")
    async with TestServer(proxy_app(url, "private", path)) as proxy:
        settings.model_proxy_url = str(proxy.make_url("")).rstrip("/")
        await handle_update(event(5, "/usage", user_id=9), settings, store)
        assert not await store.was_processed(5)
        reports = []
        for number, topic in enumerate([10, 11, None, 90], 6):
            await handle_update(event(number, "/usage", thread_id=topic), settings, store)
            assert await deliver_one(bot, store)
            reports.append(bot.send_message.await_args.kwargs["text"])
    first, second, general, unknown = reports
    assert "Task #1" in first and "Input tokens: 40 (cached: 5)" in first and "Output tokens: 5" in first
    assert "Estimated cost: 0.00$+" in first and "All time" not in first
    assert "Missing" not in first and "Excluded" not in first and "Requests without a task: 1" in first
    assert "Task #2" in second and "Estimated cost: 0.00$" in second and "Excluded" not in second
    assert "Service" in general and "Input tokens: 60 (cached: 10)" in general and "Estimated cost: 0.00$" in general
    assert "Estimated cost: 0.00$+" in general and "Requests without a task: 1" in general
    assert "registered task topic" in unknown
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT COUNT(*) FROM responses").fetchone() == (5,)


def test_usage_calendar_and_rounding(tmp_path):
    path = tmp_path / "usage.db"
    usage.initialize(path)
    with sqlite3.connect(path) as db:
        db.execute("UPDATE accounting_start SET started='2026-11-28'")
        db.executemany("""
            INSERT INTO responses(task_id,input_tokens,cached_tokens,output_tokens,cost_units,priced,recorded_at)
            VALUES (?,?,?,?,?,1,?)
        """, [(1, 270145, 223915, 1180, 1266515000, "2026-12-01 00:00:00"),
              (1, 999950, 999, 5, 0, "2026-11-30 23:59:59"),
              (2, 1050, 0, 1000, 0, "2026-12-02 00:00:00")])
    now = datetime(2026, 12, 2, tzinfo=UTC)
    _, lifetime = usage.report(path, 1, now=now).split("\n\n")
    assert lifetime.startswith("Requests: 2")
    assert "Estimated cost: 0.13$" in lifetime
    empty = usage.report(path, 3, now=now)
    assert "Requests: 0\nInput tokens: 0 (cached: 0)\nOutput tokens: 0\nEstimated cost: 0.00$" in empty
    assert "All time" not in empty and "$+" not in empty
    general = usage.report(path, None, now=now)
    assert "All time (5 days)\nRequests: 3" in general
    assert "This month (UTC)\nRequests: 2" in general
    assert "Today (UTC)\nRequests: 1\nInput tokens: 1.1k (cached: 0)" in general
    assert usage.report(path, None, now=datetime(2026, 12, 3, tzinfo=UTC)).endswith(
        "Today (UTC)\nRequests: 0\nInput tokens: 0 (cached: 0)\nOutput tokens: 0\nEstimated cost: 0.00$"
    )
    assert [usage.compact(count) for count in (999, 1000, 999949, 999950)] == ["999", "1.0k", "999.9k", "1.0M"]
