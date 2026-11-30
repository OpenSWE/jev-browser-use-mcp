"""The shared HTTP server, over a real loopback socket and the SDK's own client.

Only jev's Agent is faked; the transport, the session store and the Runner are real.
"""

from __future__ import annotations

import asyncio
import json
import socket
import sys
import threading
import time
import types

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.shared.exceptions import MCPError
from mcp_types.version import HANDSHAKE_PROTOCOL_VERSIONS

from jev_browser_use_mcp import server, sessions


class Browser:
    target = None

    def act(self, action, page, text=None):
        pass


class Agent:
    """jev's Agent, minus the browser. Each tick waits on `gate`, so a test controls the timing."""

    gate: threading.Event | threading.Barrier | None = None
    built = 0

    def __init__(self, url, goal, screenshots=False):
        type(self).built += 1
        self.browser = Browser()
        self.state = {
            "page": {"url": url, "title": "T", "text": goal},
            "history": [],
            "status": "ready",
        }

    def command(self, name):
        gate = type(self).gate
        if isinstance(gate, threading.Barrier):
            gate.wait(timeout=5)  # Both runs must be inside a tick at once, or this breaks.
        elif gate is not None:
            gate.wait(timeout=10)
        self.state["history"] = self.state["history"] + [{"kind": "click", "action": "Go", "page_changed": True}]
        self.state["status"] = "done"
        return self.state

    def close(self):
        pass


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture
def http(monkeypatch):
    """A fresh headless Runner served over HTTP on a free loopback port. Yields the /mcp URL."""
    monkeypatch.delenv("JEV_MCP_BROWSER", raising=False)
    runner = server.Runner()
    monkeypatch.setattr(runner, "ensure_browser", lambda: None)
    monkeypatch.setattr(server, "RUNNER", runner)
    monkeypatch.setitem(sys.modules, "jev_ultrafast", types.SimpleNamespace(Agent=Agent))
    monkeypatch.setattr(Agent, "gate", None)
    monkeypatch.setattr(Agent, "built", 0)

    port = free_port()
    app = server.http_app(server.build_server(), port)
    uv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
    thread = threading.Thread(target=uv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not uv.started:
        assert time.monotonic() < deadline, "server did not start"
        time.sleep(0.02)
    yield f"http://127.0.0.1:{port}/mcp"
    if isinstance(Agent.gate, threading.Event):
        Agent.gate.set()
    uv.should_exit = True
    thread.join(timeout=10)


async def call(client: Client, tool: str, **args) -> dict:
    result = await client.call_tool(tool, args)
    assert not result.is_error, result
    return json.loads(result.content[0].text)


def test_two_clients_run_tasks_at_the_same_time(http):
    Agent.gate = threading.Barrier(2)

    async def scenario():
        async with Client(http) as a, Client(http) as b:
            # The default client probes the sessionless 2026-07-28 wire first; it must fall
            # back to the handshake, or there is no session to own a browser session.
            assert a.protocol_version in HANDSHAKE_PROTOCOL_VERSIONS
            return await asyncio.gather(
                call(a, "run_browser_task", url="https://a.test", goal="a"),
                call(b, "run_browser_task", url="https://b.test", goal="b"),
            )

    first, second = asyncio.run(scenario())
    assert first["outcome"] == second["outcome"] == "agent_claims_done"
    assert first["session_id"] != second["session_id"]


def test_another_client_cannot_see_or_touch_a_session(http):
    Agent.gate = threading.Event()

    async def scenario():
        async with Client(http) as a, Client(http) as b:
            running = asyncio.create_task(call(a, "run_browser_task", url="https://a.test", goal="a"))
            for _ in range(500):
                if len(server.RUNNER.store) or running.done():
                    break
                await asyncio.sleep(0.01)
            assert not running.done(), running.result()
            (session,) = server.RUNNER.store._sessions.values()
            idle_since = session.last_used

            # While A's task runs: "already running" would confirm the id exists.
            assert (await call(b, "run_browser_task", session_id=session.id))["outcome"] == "session_expired"
            unknown = await call(b, "close_browser_session", session_id="000000000000")
            foreign = await call(b, "close_browser_session", session_id=session.id)
            assert foreign == {**unknown, "session_id": session.id} == {"closed": False, "session_id": session.id}
            assert session.last_used == idle_since, "another client's probe must not keep A's session alive"

            Agent.gate.set()
            done = await running
            assert done["session_id"] == session.id

            # Idle now: still refused, still there for its owner.
            assert (await call(b, "run_browser_task", session_id=session.id))["outcome"] == "session_expired"
            assert (await call(b, "close_browser_session", session_id=session.id))["closed"] is False
            assert (await call(a, "close_browser_session", session_id=session.id))["closed"] is True

    asyncio.run(scenario())


def test_busy_when_every_session_is_running_and_none_is_evicted(monkeypatch):
    monkeypatch.setattr(sessions, "MAX_SESSIONS", 2)
    runner = server.Runner()
    monkeypatch.setattr(runner, "ensure_browser", lambda: None)
    monkeypatch.setitem(sys.modules, "jev_ultrafast", types.SimpleNamespace(Agent=Agent))
    monkeypatch.setattr(Agent, "built", 0)
    running = [runner.store.add(Agent("https://e.test", g), g) for g in "ab"]
    for session in running:
        session.lock.acquire()
    built = Agent.built

    body = runner.run_task("https://e.test", "c", None, 50)
    assert body["outcome"] == "busy" and body["resumable"] is False and "session_id" not in body
    assert Agent.built == built, "busy must be decided before a tab is opened"
    assert all(runner.store._sessions.get(s.id) is s for s in running)

    # A start that lost the race for the last idle slot gets past the check and reaches add():
    # still busy, still no eviction, and the Agent it built is closed, not leaked as a stray tab.
    built_agents = []
    monkeypatch.setattr(Agent, "close", lambda self: built_agents.append(self))
    monkeypatch.setattr(runner.store, "has_room", lambda: True)
    assert runner.run_task("https://e.test", "d", None, 50)["outcome"] == "busy"
    assert Agent.built == built + 1 and len(built_agents) == 1
    assert all(runner.store._sessions.get(s.id) is s for s in running)

    # Once one finishes, it is the one evicted.
    running[0].lock.release()
    runner.store.add(Agent("https://e.test", "e"), "e")
    assert running[0].id not in runner.store._sessions and running[1].id in runner.store._sessions


@pytest.mark.parametrize(
    "headers, status",
    [
        ({"host": "evil.example"}, 421),  # A page that DNS-rebinds its own name to 127.0.0.1.
        ({"host": "127.0.0.1:1"}, 421),  # Right address, another port.
        ({"origin": "http://evil.example"}, 403),  # A browser page posting cross-origin.
        ({"host": "localhost:{port}"}, 200),
    ],
)
def test_only_a_loopback_host_on_this_port_is_served(http, headers, status):
    port = http.split(":")[2].split("/")[0]
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}},
    }
    response = httpx2.post(
        http,
        json=body,
        headers={
            "accept": "application/json, text/event-stream",
            **{k: v.format(port=port) for k, v in headers.items()},
        },
    )
    assert response.status_code == status


def test_the_sessionless_wire_is_refused(http):
    """2026-07-28 has no Mcp-Session-Id, so every caller would share one owner."""

    async def scenario():
        async with Client(http, mode="2026-07-28") as client:
            await client.list_tools()

    with pytest.raises(ExceptionGroup) as caught:
        asyncio.run(scenario())
    assert caught.group_contains(MCPError)


def test_an_http_call_without_a_session_is_refused():
    """The fail-closed check behind that guard: over HTTP, no session id is never "the same owner"."""
    assert server.client_id(types.SimpleNamespace(headers=None)) is None  # stdio: one client
    assert server.client_id(types.SimpleNamespace(headers={"mcp-session-id": "abc"})) == "abc"
    with pytest.raises(ValueError, match="needs an MCP session"):
        server.client_id(types.SimpleNamespace(headers={}))
