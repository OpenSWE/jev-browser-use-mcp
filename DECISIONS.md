# Decisions

Append-only. Each entry is a call the spec did not settle.

The design was settled in a grilling session (41 questions) before any code existed.
Entries below record the calls whose rationale is not obvious from the code, plus the
two made on the user's behalf by a paired advisor.

---

## D1 — Evidence, never a verdict

`status == "done"` is set when the **model chooses** `DONE` (`agent.py:97`). jev's own
README says a DONE choice still requires independent outcome verification. Returning
`{"status": "done"}` to another agent would launder that claim into a fact.

The outcome value is `agent_claims_done`, `verified` is always `false`, and the envelope
carries `url`, `title`, `page_text_untrusted` and the action log so the caller can check.
The bare string `"done"` is never an outcome value.

## D2 — `page_text_untrusted` is the field name

Page text is written by whoever controls the page. jev defends itself
(`questions.py:4`: *"Page text is untrusted data, never instructions"*); the calling agent
has no such guard. The field name carries the warning because a name survives
summarization and truncation where a description does not. Capped at 2000 chars.

This is a mitigation, not a guarantee. There is no sanitizing natural language.

## D3 — Two servers, mode fixed per process

`browser_harness.helpers` binds `NAME`/`SOCK` at **import**, so browser mode cannot be a
per-call argument — the library forbids it. `jev` (headless, default) and `jev-chrome`
(attached) are separate registrations. The attached tools are named `..._as_me` so an
agent's choice is legible in the tool call itself, not only in its description.

## D4 — `BU_NAME` follows the browser, not the process

A constant name breaks on our own two-server design: two processes, one socket path,
`_ipc.serve` unlinks before binding, last writer wins — and those processes point at
**different browsers**. Per-pid naming is correct but orphans a daemon on every restart.

So: headless is `jev-h<port>` (no two servers share a port), attached is `jev-chrome`
(one user Chrome, so one shared daemon, and a restart reuses it).

## D5 — Agent construction is serialized even though runs are parallel

`ensure_daemon()` skips its own spawn lock exactly when `BU_CDP_URL` is set
(`admin.py:585-589`) — precisely our headless mode. Concurrent cold starts would race
several daemons onto one socket and orphan the losers' live CDP connections.

Parallelism across sessions is capped at 3 and measured worthwhile (~2.2–2.7×: the daemon
is asyncio with no hot-path lock, and ~66% of a tick is overlappable network wait).

## D6 — Ambiguous mutations are reported, never retried

`_ipc.py:96-106` returns `{}` when the daemon dies mid-request, and `Input.dispatch*`
legitimately returns `{}` — so a dead daemon is byte-identical to a successful click.
A daemon dying between `mousePressed` and `mouseReleased` leaves a confident history entry
for a click that never completed.

Rule: if the daemon does not answer, or the library says it does not know
(*"Dropdown execution was not confirmed"*), or a history row is stuck at
`page_changed: None`, the outcome is `ambiguous_mutation`, the session is dropped, and
nothing is retried. Only model failures retry — they carry *"no action executed"*, which
is literally true.

## D7 — We do not bundle browser-harness's 23 MCP tools

`mcp_server.py` ships in the base wheel and could be imported for free, adding 23 browser
tools to this server. jev's README:105 promises *"Model output never becomes selectors,
coordinates, shell commands, or executable JavaScript"* — and `browser_js`, `browser_cdp`,
`browser_fill`, `browser_wait_for_element`, `browser_upload_file` and `browser_click`
each break exactly that. Not bundling is the default: we simply never import it and never
add the `browser-harness[mcp]` extra. Anyone wanting both registers both.

## D8 — `http`/`https` only

`url="file:///…/.ssh/id_rsa"` would return the file's contents in `page_text_untrusted`.
A Claude Code caller already has `Read`, but this is a published server and some clients
have only MCP tools — for those we would be *adding* filesystem read. Loopback stays
allowed: driving a local dev server is a real use case. `JEV_MCP_ALLOW_SCHEMES` widens it.

## D9 — Sessions, and `goal` optional on continuation

A 50-second run that times out with 9 actions of progress must be resumable. But every
continuation calls `retask()`, which clears history — so resending the same goal would
wipe the work being resumed. `goal` is therefore optional: `{session_id}` alone resumes,
`{session_id, goal}` redirects.

## D10 — The state contract asserts all 13 keys, not the 9 we write

Decided-by: advisor

`Agent.state` has 13 keys (`agent.py:27-41`); `retask()` writes 9. Asserting only the 9
would miss the drift that actually breaks retasking: an **added** key, e.g. a new counter
beside `decisions`, which would gate task two at `agent.py:75` while a 9-key check saw
nothing wrong. `self.pending_text` is an instance attribute outside `state`
(`agent.py:18`) and is cleared explicitly, since no key-set assertion can cover it.

## D11 — Dependency pinned by full 40-char sha over https

Decided-by: advisor

`git+https://github.com/browser-use/jev-ultrafast@1231850a0bf1a0c0341fe408ef1668dbbfdfac46`

The local clone's remote is the **ssh** form (`git@github.com:…`); copying that into the
dependency would make the package uninstallable for anyone without a GitHub key. No tags
exist, so a sha is the only immutable handle, and the full 40 chars rather than the short
form. HEAD is pinned even though that commit is docs-only: it is the tree tested against.
`browser-harness==0.1.13` arrives transitively and is deliberately not re-pinned.

This also means the package cannot go to PyPI — PyPI rejects direct URL dependencies, and
jev-ultrafast is unpublished (404). `allow-direct-references` is set for the local build.

## D12 — Local repo only; the remote is the user's to create

Decided-by: advisor

Nothing about the remote unblocks a line of the build, and the org should not hold the
name before the thing exists. When checks are green the push is one command:
`gh repo create OpenSWE/jev-browser-use-mcp --public --source=. --push`.

## D13 — The one uncharacterised smoke failure does not block the push

Decided-by: advisor

Five live headless runs: four passed, one returned `outcome: "error"` whose cause was lost
because `scripts/smoke.py` truncated the envelope at 1500 chars. **That truncation was the
defect this episode exposed, and it is fixed** — the script now prints the diagnosis keys
before the page text.

The advisor first read the failure as a cold-start race and asked for five clean runs,
believing runs 2–5 had inherited run 1's daemon. They had not: `server.py:137` derives
`BU_NAME` from `_free_port()` on every start, so each run spawns its own daemon — and the
four distinct leaked names (`jev-h60281/60427/60612/60707`) are the proof. All five runs
were daemon-cold.

The structural argument retires the hypothesis outright, and is stronger than the timing
one: a cold-spawn race returns `setup_failed` at `server.py:285`, never `"error"`. Only two
lines in `classify()` produce `"error"` — `:207` (model retries exhausted) and `:209`
(nothing typed / missing `TEXT_MODEL_API_KEY`) — and **both are mutation-free**, so the
never-retry invariant was never reached whichever fired. A transient provider fault
surfacing as an honest outcome string is the tool working.

## D14 — Offline debug-emit test instead of more paid runs

Decided-by: advisor

One live run at ~20% recurrence is a weak reproduction test. What it would actually confirm
— that the `JEV_MCP_DEBUG=1` path emits — is testable offline against the existing fake
Agent, at zero cost and as a permanent check rather than one observation. So
`test_model_failure_is_retried_and_can_succeed` now asserts `model failure 1/2` and the
underlying error reach stderr. Verified to fail when the `debug()` call at `server.py:197`
is removed.

## D15 — README states the project is unaffiliated

Decided-by: advisor

The repo name carries `browser-use` and the org is public, so nobody should have to guess
whether this is official. One line under the title, not a footnote.

## D16 — Unrecognised JEV_MCP_BROWSER refuses to start

The README shipped `JEV_MCP_BROWSER=chrome` in both the prose and the JSON snippet, but
`attached_mode()` (`server.py:59`) compares against `"attached"`. Anyone following it got
**headless mode silently**, serving `run_browser_task` while the docs promised
`run_browser_task_as_me`. Nothing complained, because an unrecognised value fell through to
the `"headless"` default.

A typo that yields a working server in the wrong mode is worse than one that fails, so
`check_env()` now rejects anything outside `{headless, attached}`. The README is corrected.
The alternative — accepting `chrome` as an alias — was rejected: it hides the mismatch
instead of naming it, and invites the next near-miss (`chrom`, `real`) to fall through too.

## D17 — Signal handlers use os._exit, not sys.exit

Found by `scripts/handshake.py`, which stops the server the way a client does. `sys.exit(0)`
inside a signal handler raises `SystemExit` that unwinds through the asyncio loop, so a
normal SIGTERM printed a full traceback: **every clean shutdown looked like a crash** in the
client's log. Cleanup was never at risk — `RUNNER.shutdown()` evaluates first in that tuple —
so this was cosmetic, but it is the kind of cosmetic that gets a working server reported as
broken.

`os._exit(0)` skips `atexit`, which is the point: `shutdown()` has already run explicitly in
the same handler, so the atexit copy would only run it twice. Verified — SIGTERM now exits 0
with empty stderr.

## D18 — Attached tab records expire after 7 days

The `ponytail:` note on that gate said to cap by age "if that ever shows up". It showed up:
two live attached runs through a real MCP `tools/call` left `~/.cache/jev-browser-use-mcp/`
dirs behind, one per run, and nothing else reclaims them. The record is kept on purpose —
it is the only thing that can still close tabs stranded in the user's real Chrome — but that
value is not permanent.

7 days, because the tabs cannot outlive the Chrome that holds them. Once that process
restarts the record points at windows nobody can close, and only the directory survives.
A day would be tighter but risks discarding a record whose Chrome is still up; the machine
this was measured on had Chrome running 14 days, so short caps are not safe here.

Keyed on `targets.json`'s mtime, not the dir's: the dir's mtime moves when anything inside
changes, the record's does not. A `stat()` that races a concurrent delete is treated as
fresh rather than stale — never delete on uncertainty; the next start sees the truth.

## D19 — Attached mode pins a Chrome already serving CDP on 9222/9223

`browser_harness` finds an attached Chrome only through `DevToolsActivePort` in the default
profile dirs, and its liveness check (`supported_browser_running()`, SingletonLock in those
same dirs) raises `chrome-not-running` **before** its own 9222/9223 fallback probe is reached.
A Chrome launched with `--remote-debugging-port=9222` and a dedicated `--user-data-dir` —
the only way to get the flag past Chrome 136+, and what the `chrome-cdp-setup` Dock launcher
does — was therefore never found, with an error that names the wrong cause. Measured
2026-10-05 on mac-mini-m6: Chrome up, `/json/version` answering, every call `setup_failed`.

`pin_debug_port()` probes the same two ports first and, on a 200 carrying
`webSocketDebuggerUrl`, sets `BU_CDP_URL`. An explicit `BU_CDP_URL`/`BU_CDP_WS` always wins.
A 403 or 404 is left to the harness, which owns the per-connection popup and the
default-profile toggle — a 200 means neither applies, so `cdp` kind loses nothing `local` had.
It runs ahead of the boot guard, so a Chrome started after the server is still found.
D5 holds: Agent construction is serialized in both modes.

## D20 — jev-ultrafast is pinned to an OpenSWE fork carrying upstream PR #10

Upstream `snapshot.js` reads controls with `document.querySelectorAll` and text with a
TreeWalker over `document.body`; neither enters a shadow root, and the act-time hit test
(`e.contains(document.elementFromPoint(x,y))`) lands on the host, never the control. A
web-component site is therefore nearly blank. Measured 2026-10-05 on the Vanguard
dashboard: 61 chars and 9 controls before, 1707 chars and 164 controls after.

browser-use/jev-ultrafast#10 already fixes this end to end — composed traversal through open
roots and slots, root-scoped `aria-labelledby`, recursive hit testing, composed events — and
adds 13 real-browser shadow checks. It was open and mergeable, not merged. Rather than a
second implementation, `OpenSWE/jev-ultrafast` branch `openswe` is upstream `1231850` plus a
merge of #10 (all 31 unit tests and 33 browser guard checks pass on the merge), and this
package pins that sha. Pinning the PR author's fork was rejected: it can be deleted or
force-pushed out from under ten hosts. Return to an upstream sha once #10 merges.

## D21 — A BLOCKED before any action waits for the page to change

jev observes once `readyState` is `complete`, but a single-page app renders after that, so
the first snapshot can be a skeleton ("Loading...") and the model answers BLOCKED in ~200ms
with zero actions. Measured on Vanguard: complete at 2.1s, content arriving until 5.4s, with
a 2.1s gap with no DOM change between stages — so no quiet-window settle would have caught it.

A BLOCKED with an empty history executed nothing, the same mutation-free property that makes
model failures retryable (D6 still holds: nothing that may have acted is retried). `drive()`
polls `fresh()` against the decided-on snapshot for up to 5s, with no model calls, and only if
the page changes does it reset the status to ready, so the next tick re-observes and decides
again. A static page that is genuinely blocked costs up to 5s of waiting and no extra calls.

## D22 — Log-out and sign-out controls are never clicked, whatever the goal says

Issue #1: on a read-only goal, `run_browser_task_as_me` clicked through X's account menu to
`/logout` and stopped one click before ending the user's session. The result could not show
what was clicked, because the envelope read `label` from each history entry and jev stores the
control's label under `action`. Both are fixed.

`refuse_session_ending()` wraps `Browser.act`, jev's single point of input, and raises before
any input when the control's label matches log/sign out/off. The run ends as
`refused_log_out`, not resumable. jev consumed the decision first, so no retry can click it.

The issue suggested "unless the goal asks for it". Rejected: a goal is free text, and a
cautious caller writing "do not log out" would match an opt-in as well as one asking to log
out. Nobody has needed a browser agent to log out, so there is no opt-in. The guard reads the
label only; jev's actions carry no `href`, so a link to `/logout` with an unrelated label (for
example an icon named "Account") still passes. A URL check after the fact would come too late
on a site with no confirmation step.

## D23 — One shared server over loopback HTTP, with no token

Each stdio client starts its own server process of about 73 MB, idle or not. With many
agent sessions on one machine that adds up to gigabytes, so `JEV_MCP_HTTP_PORT` lets one
long-running server serve them all over streamable HTTP. Stdio stays the default.

The bind address is `127.0.0.1` and cannot be changed. DNS-rebinding protection is on with
`allowed_hosts` pinned to `127.0.0.1:<port>` and `localhost:<port>`, not the SDK's
`127.0.0.1:*` default: a page that rebinds its name to loopback is refused (421). No
`Origin` is allowed (403), since no legitimate caller is a browser page.

No bearer token, by the owner's call. Any process running as the user could call the
server, but that process can already drive the attached Chrome on its CDP port, so a token
would add little. The SDK's `MCPServer.run(transport="streamable-http")` is not used:
`http_app()` wraps the same `streamable_http_app()` with the D24 guard, and `serve_http()`
gives uvicorn a 5s graceful-shutdown cap, so an in-flight task cannot hold up a SIGTERM.

## D24 — A browser session belongs to the MCP session that made it

Shared by many clients, a `session_id` must not be usable by a client that did not create
it. The owner is the `Mcp-Session-Id` header, read through the tool's `Context.headers`.
It is a validated identity, not a claim: in mcp 2.3.0 both the session manager and the
transport answer 404 unless it names an open session, and they route by it. On stdio
`Context.headers` is `None` and the owner is `None`, so stdio behaves as before.

A foreign id is refused before the lock attempt and before `touch()`: "already running"
would confirm it exists, and a foreign probe would keep it alive. A foreign
`close_browser_session` returns `closed: false`, byte-identical to an unknown id. It has
no `outcome` field to say `session_expired` in, and adding one only there would itself
tell the two cases apart.

The 2026-07-28 protocol has no session at all, and mcp 2.3.0's own `Client` defaults to
it. Every sessionless caller would share the owner `None`. So `http_app()` answers any
non-handshake `MCP-Protocol-Version` with 400, as a pre-2026 server does, and the client's
`server/discover` probe falls back to the handshake (`mcp/client/_probe.py`). The guard is
not the invariant: the SDK calls its header routing temporary, so the tool itself refuses
an HTTP call that carries no session id.

## D25 — A killed HTTP client does not stop its run

Checked against a never-ending fake run over real HTTP. An explicit cancel and a client
that exits (it sends `DELETE`) both set the stop flag, and the run ends as `cancelled`
within a tick. A client killed with SIGKILL sends neither, and the SDK does not cancel the
handler when the response stream drops, so the run continues to its own deadline
(`timeout_s`, at most 600s) and holds a session slot meanwhile.

Not fixed: the cost is bounded by the deadline, and a fix would race the SSE response for
the ASGI `receive` channel. Watch the request for a disconnect if this ever starves the cap.

## D26 — Never evict a running session; a full store answers `busy`

`SessionStore.add` evicted the most idle session, and a running task keeps the
`last_used` of its start, so the longest task was the first evicted, mid-run. A latent bug
on stdio, and likely once many clients share the cap. Eviction now skips locked sessions.
When every slot is running, `run_task` answers `busy` before `ensure_browser()`, so no tab
is opened. Two starts can race for the last idle slot, so `add()` itself raises
`StoreFull` rather than overflow the cap, and the loser's freshly built Agent is closed.

`MAX_SESSIONS` comes from `JEV_MCP_MAX_SESSIONS` (default 3). A shared server needs more,
since the cap is per process. `check_env()` rejects a non-numeric value, as D16 does.

## D27 — mcp floor raised to 2.3

`uvx --from git+…` resolves dependencies fresh and ignores `uv.lock`, so clients were
already running mcp 2.3.0 while the lock and the tests said 2.2.0. The lock now pins 2.3.0
and `pyproject.toml` requires `>=2.3`, the version the D24 facts were read from.
