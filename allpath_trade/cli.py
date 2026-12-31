from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from pydantic import ValidationError

from allpath_trade.agent.readonly_tools import _format_recent_trade
from allpath_trade.agent.reflection_tools import apply_revision_factory
from allpath_trade.broker.base import Broker
from allpath_trade.config import Settings, SettingsStore, account_flag, describe_validation_error
from allpath_trade.llm.base import LLMClient
from allpath_trade.migrate_files import migrate_files
from allpath_trade.store.db import connect
from allpath_trade.store.journal import TradeJournal


def _default_broker(settings: Settings) -> Broker:
    from allpath_trade.broker.alpaca import AlpacaBroker

    return AlpacaBroker(settings.alpaca_api_key, settings.alpaca_secret_key,
                        paper=settings.alpaca_paper)


def _json_default(value: object) -> str:
    # Decimals (and anything else non-native) become exact strings -- an
    # agent reading money must never get a float-rounded 0.1 + 0.2.
    return str(value)


def _print_json(data: object) -> None:
    print(json.dumps(data, default=_json_default, indent=2))


def _trade_to_json(row) -> dict:
    d = dict(row)
    try:
        d["risk_reasons"] = json.loads(d.get("risk_reasons") or "[]")
    except (TypeError, ValueError):
        pass
    return d


def cmd_status_json(settings: Settings, broker: Broker, account: str = "paper") -> int:
    """`status --json`: the same facts as `cmd_status`, as one JSON object
    on stdout (money as exact strings) for an executor agent to parse."""
    try:
        acct = broker.get_account()
        positions = broker.get_positions()
    except Exception as exc:  # noqa: BLE001 - CLI boundary: report and exit, never crash
        _print_json({"account": account, "error": f"could not reach broker: {exc}"})
        return 1
    rows = TradeJournal(connect(settings.db_path), account=account).recent(limit=5)
    _print_json({
        "account": account,
        "broker": broker.name,
        "is_paper": broker.is_paper,
        "equity": acct.equity,
        "cash": acct.cash,
        "buying_power": acct.buying_power,
        "positions": [{"ticker": p.ticker, "qty": p.qty,
                       "avg_entry_price": p.avg_entry_price,
                       "market_value": p.market_value,
                       "unrealized_pl": p.unrealized_pl} for p in positions],
        "recent_trades": [_trade_to_json(r) for r in rows],
    })
    return 0


# Columns `reviews list --json` never emits: the approval-token hash is an
# auth artifact, and `snapshot` can hold whole strategy YAML files (fetch a
# single row's detail from the web UI instead).
_REVIEW_JSON_EXCLUDED = {"approval_token_hash", "snapshot"}
_REVIEW_JSON_PARSED = ("agent_analysis", "intent", "risk_preview", "execution_result",
                       "decision_brief", "brief_drop")


def _review_to_json(row) -> dict:
    d = {k: v for k, v in dict(row).items() if k not in _REVIEW_JSON_EXCLUDED}
    for key in ("decision_brief", "brief_drop", "card_format",
                # V2 track B columns, NULL unless their flags are on.
                "expires_ts", "reject_reason", "reject_reason_text", "resolved_by"):
        if d.get(key) is None:
            # No brief / nothing dropped / classic card (always so with
            # CARD_REASON_BRIEF and COMPACT_CARDS off): the row reads
            # exactly as it did before the column existed.
            d.pop(key, None)
    for key in _REVIEW_JSON_PARSED:
        if isinstance(d.get(key), str):
            try:
                d[key] = json.loads(d[key])
            except ValueError:
                pass  # keep the raw text (e.g. an unparseable analysis)
    return d


def cmd_status(settings: Settings, broker: Broker, account: str = "paper") -> int:
    try:
        acct = broker.get_account()
        mode = "PAPER" if broker.is_paper else "LIVE"
        print(f"[{broker.name} / {mode.lower()}]")
        print(f"equity: {acct.equity}  cash: {acct.cash}  buying_power: {acct.buying_power}")
        positions = broker.get_positions()
    except Exception as exc:  # noqa: BLE001 - CLI boundary: report and exit, never crash
        print(f"Could not reach broker: {exc}. Check your Alpaca keys in .env.",
              file=sys.stderr)
        return 1

    if positions:
        print("\npositions:")
        for p in positions:
            print(f"  {p.ticker:6} qty={p.qty} avg={p.avg_entry_price} "
                  f"value={p.market_value} pl={p.unrealized_pl}")
    else:
        print("\nno open positions")

    # shadow-dual-active T5: `account` (default "paper", matching this
    # function's pre-T5 hardcoded behavior exactly) scopes the journal read
    # to the account `status` was invoked for -- otherwise `--account
    # shadow status` would print paper's trade history under a shadow
    # broker summary.
    journal = TradeJournal(connect(settings.db_path), account=account)
    rows = journal.recent(limit=5)
    if rows:
        print("\nrecent trades:")
        # I1: reuse the same formatter as get_portfolio/build_system_prompt
        # (agent/readonly_tools._format_recent_trade) so `status` prints the
        # same "submitted"-labeled, honesty-checked line everywhere instead
        # of a fourth independent (and previously bare, unlabeled-timestamp)
        # copy.
        for r in rows:
            print(f"  #{r['id']} {_format_recent_trade(r)}")
    return 0


GRACEFUL_SHUTDOWN_SECONDS = 5


def serve_http(app, host: str, port: int, log_level: str = "warning") -> None:
    """`uvicorn.run` for the app, with two shutdown fixes. A SIGTERM/Ctrl-C
    sets `app.state.shutdown_event` at once, so open `/api/v1/stream`
    connections (a Desk tab) end on their own; and uvicorn waits at most
    GRACEFUL_SHUTDOWN_SECONDS for anything still open before cancelling it.
    Without either, launchd's SIGTERM left the process running as long as a
    tab stayed open. Exits like `uvicorn.run` when the server never started
    (the port was taken)."""
    import uvicorn

    class _Server(uvicorn.Server):
        def handle_exit(self, sig, frame):
            event = getattr(getattr(app, "state", None), "shutdown_event", None)
            if event is not None:
                event.set()
            super().handle_exit(sig, frame)

    config = uvicorn.Config(app, host=host, port=port, log_level=log_level,
                            timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
    server = _Server(config)
    try:
        server.run()
    except KeyboardInterrupt:
        pass
    if not server.started:
        sys.exit(3)  # uvicorn's STARTUP_FAILURE, as uvicorn.run does


def prepare_demo(workdir: Path, host: str):
    """Set up a demo working directory and return `(app, token)`.

    Changes the process's working directory to `workdir`, so every relative
    path (`.env`, the DB, `strategies/`, `memory/`) and any later settings
    save resolve inside it. Split from `cmd_demo` so tests can build the app
    without running uvicorn."""
    from allpath_trade.app import build_components
    from allpath_trade.demo import (
        DEMO_TOKEN,
        DemoBroker,
        DemoData,
        demo_token,
        is_loopback,
        scrub_outbound_env,
        seed_demo,
    )
    from allpath_trade.demo_chat import DemoLLM, build_demo_llm, seed_sample_chat
    from allpath_trade.web.app import create_app

    scrub_outbound_env()
    workdir.mkdir(parents=True, exist_ok=True)
    os.chdir(workdir)
    store = SettingsStore()
    token = store.get("WEB_TOKEN") or demo_token(host)
    if not store.get("WEB_TOKEN"):
        store.set("WEB_TOKEN", token)
    if not store.get("MORNING_NOTE"):
        # The Desk's questions, so a visitor can answer one (demo.py seeds them).
        store.set("MORNING_NOTE", "true")
    settings = store.load()
    broker = DemoBroker()
    conn = connect(settings.db_path)
    try:
        seed_demo(conn, settings.strategies_dir, settings.memory_dir)
        # No LLM key: the chat runs on the scripted stand-in, and opens on
        # one example exchange. With a key nothing is seeded and the chat
        # is the real model's, as before.
        if isinstance(build_demo_llm(settings), DemoLLM):
            seed_sample_chat(conn)
        broker.replay(conn)
    finally:
        conn.close()
    data = DemoData()

    def builder(s, b, c):
        return build_components(s, b, c, data=data)

    app = create_app(settings, broker=broker, start_scheduler=False,
                     builder=builder, llm_builder=build_demo_llm)
    # The sign-in page names the demo's well-known token instead of sending a
    # visitor to an .env file they never made. Never on a bind other machines
    # can reach: there the token stays in the terminal.
    app.state.demo_token = token if token == DEMO_TOKEN and is_loopback(host) else None
    return app, token


def cmd_demo(workdir: str | None, host: str, port: int | None, *,
             open_browser: bool = True, opener=None, run=None) -> int:
    """`allpath-trade demo`. On a loopback bind it opens the browser on a
    one-time link that signs the visitor in, and moves to the next free port
    when the usual one is taken, the way `start` does. Bound to anything
    another machine can reach (Docker, --host 0.0.0.0) it only prints the
    address and the token."""
    import tempfile
    import threading
    import webbrowser

    from allpath_trade.demo import DEMO_PORT, is_loopback
    from allpath_trade.web.auth import issue_start_ticket

    local = is_loopback(host)
    wanted = port or DEMO_PORT
    port = _first_free_port(host, wanted) if local else wanted
    path = (Path(workdir).expanduser().resolve() if workdir
            else Path(tempfile.mkdtemp(prefix="allpath-demo-")))
    app, token = prepare_demo(path, host)
    app.state.listening_on = (host, port)
    shown = ("localhost" if host in {"127.0.0.1", "localhost"}
             else f"[{host}]" if ":" in host else host)
    address = f"http://{shown}:{port}"
    if port != wanted:
        print(f"[allpath-trade demo] port {wanted} is in use, using {port} instead",
              flush=True)
    print(f"[allpath-trade demo] sample data in {path}", flush=True)
    if local:
        url = f"{address}/welcome?k={issue_start_ticket(app)}"
        print(f"[allpath-trade demo] open this link (it signs you in once): {url}",
              flush=True)
        print(f"[allpath-trade demo] or open {address} and sign in with: {token}",
              flush=True)
        if open_browser:
            threading.Thread(target=_open_when_ready,
                             args=(host, port, url, opener or webbrowser.open),
                             daemon=True, name="open-browser").start()
    else:
        print(f"[allpath-trade demo] open {address} and sign in with: {token}", flush=True)
    print("[allpath-trade demo] nothing here reaches a broker; Ctrl-C to stop",
          flush=True)
    (run or serve_http)(app, host=host, port=port, log_level="warning")
    return 0


# A launchd restart (`kickstart -k`) can start the new `serve` while the old
# one is still shutting down: wait this long for its instance lock.
SERVE_LOCK_WAIT_SECONDS = 30.0


def _instance_lock(settings: Settings, *, wait_seconds: float = 0.0):
    """The one-copy-per-data-folder lock (allpath_trade/instance_lock.py)."""
    from allpath_trade import instance_lock

    return instance_lock.acquire(settings.db_path, wait_seconds=wait_seconds)


def cmd_serve(settings: Settings, host: str | None, port: int | None) -> int:
    lock = _instance_lock(settings, wait_seconds=SERVE_LOCK_WAIT_SECONDS)
    if lock is None:
        from allpath_trade import instance_lock

        print("[allpath-trade] not starting: another copy of AllPath Trade is already "
              f"running on this data folder (lock held on "
              f"{instance_lock.lock_path(settings.db_path)} for "
              f"{SERVE_LOCK_WAIT_SECONDS:.0f} s)", file=sys.stderr, flush=True)
        return 1
    try:
        return _serve(settings, host, port)
    finally:
        lock.release()


def _serve(settings: Settings, host: str | None, port: int | None) -> int:
    from allpath_trade.web.app import create_app
    from allpath_trade.web.auth import ensure_token

    host = host or settings.web_host
    port = port or settings.web_port

    # Must run before create_app: `ensure_token` mutates `settings.web_token`
    # in place, and `create_app` hands that same `Settings` instance down
    # through `build_components`/`ComponentHolder`. Calling it first only
    # works today because of that by-reference aliasing; calling it before
    # construction means first-run auth doesn't depend on that fact holding.
    had_token = bool(settings.web_token)
    token = ensure_token(SettingsStore(), settings)
    app = create_app(settings, start_scheduler=True)

    shown = "localhost" if host in {"127.0.0.1", "localhost"} else host
    # flush=True: under a pipe or log capture stdout is block-buffered, and
    # a newcomer would see neither the URL nor the first-run token.
    print(f"[allpath-trade] http://{shown}:{port}", flush=True)
    # The token is the session cookie's value -- only worth printing (into
    # terminal scrollback and any log capture) the moment it's generated.
    # On later starts, point at where it already lives instead of repeating it.
    if had_token:
        print("[allpath-trade] access token: unchanged (see WEB_TOKEN in .env)",
              flush=True)
    else:
        print(f"[allpath-trade] access token: {token}", flush=True)
    serve_http(app, host=host, port=port, log_level="warning")
    return 0


def _first_free_port(host: str, wanted: int, tries: int = 20) -> int:
    """`wanted`, or the next port after it that nothing is listening on.

    A port counts as taken when anything listens on it on ANY interface:
    `serve` binds 0.0.0.0 by default, and on macOS a 127.0.0.1 bind with
    SO_REUSEADDR succeeds next to it, so probing `host` alone is not
    enough."""
    for port in range(wanted, wanted + tries):
        if _port_free(host, port):
            return port
    return wanted


def _port_free(host: str, port: int) -> bool:
    import socket

    # Something answering on this computer, whatever address it bound.
    for target in {host, "127.0.0.1"}:
        try:
            with socket.create_connection((target, port), timeout=0.2):
                return False
        except OSError:
            pass
    # A listener on any interface (or a wildcard one): a plain bind without
    # SO_REUSEADDR on the wildcard address and on `host` both fail then.
    for address in {"0.0.0.0", host}:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind((address, port))
            except OSError:
                return False
    return True


def _open_when_ready(host: str, port: int, url: str, opener) -> None:
    """Open `url` in the browser once the server answers (up to ~20 s)."""
    import socket
    import time

    for _ in range(100):
        try:
            with socket.create_connection((host, port), timeout=0.2):
                break
        except OSError:
            time.sleep(0.2)
    else:
        return
    try:
        opener(url)
    except Exception as exc:  # noqa: BLE001 -- the printed link still works
        print(f"[allpath-trade] could not open a browser: {exc}", file=sys.stderr)


START_LOCK = Path(".allpath-start.json")


def _running_copy(lock: Path = START_LOCK) -> int | None:
    """The port of a copy of the app that `start` already runs from this
    folder, or None. The lock file names the port; it only counts while
    something answers `/healthz` there, so a file left by a crash is ignored."""
    import json
    import urllib.request

    try:
        port = int(json.loads(lock.read_text())["port"])
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/healthz", timeout=1.5) as response:
            return port if response.status == 200 else None
    except Exception:  # noqa: BLE001 -- no file, stale file, nothing listening
        return None


def cmd_start(settings: Settings, port: int | None, *, open_browser: bool = True,
              opener=None, run=None) -> int:
    """`allpath-trade start` (V2 track C): the one command a new user runs.

    The same server as `serve`, with three differences that matter on a
    first run: it listens on this computer only (127.0.0.1) whatever
    WEB_HOST says, it moves to the next free port instead of failing when
    the usual one is taken, and it opens the browser on a one-time link
    that signs the user in, so nothing has to be copied out of the
    terminal. A fresh install then lands on the setup wizard."""
    host = "127.0.0.1"
    # One copy per folder: a second one would run a second price watcher on
    # the same strategies and database, and rules could act twice. The
    # instance lock covers a copy started by `serve` too; START_LOCK only
    # tells us its address, when `start` started it.
    lock = _instance_lock(settings)
    running = _running_copy()
    if lock is None and running is None:
        print("[allpath-trade] A copy of AllPath Trade is already running in this folder, "
              "so a second one was not started.", flush=True)
        print("[allpath-trade] Open the address that copy is running at, or stop it first, "
              "then run this command again.", flush=True)
        return 1
    if running is not None:
        if lock is not None:
            lock.release()
        print(f"[allpath-trade] AllPath Trade is already running from this folder: "
              f"http://localhost:{running}", flush=True)
        print("[allpath-trade] Open that address and sign in with your access token "
              "(the WEB_TOKEN line in the .env file here).", flush=True)
        print("[allpath-trade] For a fresh sign-in link instead: press Ctrl-C in the "
              "window where it is running, then run this command again.", flush=True)
        return 1
    try:
        return _start(settings, port, host=host, open_browser=open_browser,
                      opener=opener, run=run)
    finally:
        lock.release()


def _start(settings: Settings, port: int | None, *, host: str, open_browser: bool,
           opener, run) -> int:
    import threading
    import webbrowser

    from allpath_trade.web.app import create_app
    from allpath_trade.web.auth import ensure_token, issue_start_ticket

    wanted = port or settings.web_port
    port = _first_free_port(host, wanted)
    ensure_token(SettingsStore(), settings)
    app = create_app(settings, start_scheduler=True)
    app.state.started_on = (host, port)
    url = f"http://localhost:{port}/welcome?k={issue_start_ticket(app)}"

    if port != wanted:
        print(f"[allpath-trade] port {wanted} is in use, using {port} instead", flush=True)
    print("[allpath-trade] AllPath Trade is starting on this computer.", flush=True)
    print(f"[allpath-trade] Open this link to begin (it signs you in once): {url}",
          flush=True)
    print("[allpath-trade] Later visits: "
          f"http://localhost:{port} with the access token saved as WEB_TOKEN in .env",
          flush=True)
    print("[allpath-trade] Keep this window open while you use the app. "
          "Press Ctrl-C to stop.", flush=True)
    if open_browser:
        threading.Thread(target=_open_when_ready,
                         args=(host, port, url, opener or webbrowser.open),
                         daemon=True, name="open-browser").start()
    try:
        START_LOCK.write_text(json.dumps({"port": port, "pid": os.getpid()}))
    except OSError:
        pass  # a read-only folder: the app still runs, only the guard is lost
    try:
        (run or serve_http)(app, host=host, port=port, log_level="warning")
    except SystemExit:
        # uvicorn exits this way when the port was taken between the check
        # above and the bind (two starts at the same moment).
        print(f"[allpath-trade] Could not start on port {port}: something else took it. "
              "Run the command again.", file=sys.stderr, flush=True)
        return 1
    finally:
        try:
            if json.loads(START_LOCK.read_text()).get("pid") == os.getpid():
                START_LOCK.unlink()
        except Exception:  # noqa: BLE001, S110 -- nothing to clean up
            pass
    return 0


def cmd_check(sentinel) -> int:
    report = sentinel.run_once()
    print(f"strategies checked: {report.strategies_checked}")
    for o in report.outcomes:
        print(f"  {o.strategy_id}/{o.rule_id}: {o.disposition}"
              + (f" ({o.detail})" if o.detail else ""))
    for e in report.errors:
        print(f"  error: {e}", file=sys.stderr)
    return 1 if report.errors else 0


def cmd_strategies(settings: Settings, store) -> int:
    errors: list[str] = []
    docs = store.load_all(status=None, errors=errors)
    for err in errors:
        print(f"warning: {err}", file=sys.stderr)
    if not docs:
        # store.directory (not settings.strategies_dir) -- shadow-dual-
        # active T2 moved the actual scanned directory to
        # strategies/{account}/, so this must name what `load_all` above
        # actually globbed, not the un-account-scoped settings root.
        print("no strategies found in", store.directory)
        return 0
    for d in docs:
        print(f"{d.id}  [{d.status.value}/{d.authorization.value}]  {d.name}")
        for r in d.rules:
            print(f"    {r.id} ({r.type.value}, {r.state.value}): "
                  f"{r.condition} -> {r.action}")
    return 0


def cmd_rearm(store, strategy_id: str, rule_id: str) -> int:
    from allpath_trade.strategy.loader import StrategyValidationError

    try:
        doc = store.load(strategy_id)
    except FileNotFoundError:
        print(f"strategy '{strategy_id}' not found", file=sys.stderr)
        return 1
    except StrategyValidationError as exc:
        print(f"strategy '{strategy_id}' is invalid: {exc}", file=sys.stderr)
        return 1
    if rule_id not in {r.id for r in doc.rules}:
        print(f"rule {rule_id} not found in {strategy_id}", file=sys.stderr)
        return 1
    store.rearm(strategy_id, rule_id)
    print(f"{strategy_id}/{rule_id} re-armed")
    return 0


def cmd_breaker(breaker, action: str) -> int:
    """Task 8: `allpath-trade breaker status|reset`. Reads/clears the exact
    same app_state keys DrawdownBreaker itself owns (`drawdown_peak:
    {account}` / `drawdown_tripped:{account}`, see risk/breaker.py's
    docstring), so this can never drift from what the breaker actually
    recorded.

    'reset' only clears the peak/tripped state (DrawdownBreaker.reset()) --
    it does NOT re-arm any strategy back to auto. A strategy the breaker
    demoted stays at 'confirm' until a human deliberately restores it via
    the agent (or hand-edits the YAML); the reset copy says so explicitly
    so this command is never mistaken for an all-clear."""
    tripped = breaker.tripped_at()
    peak = breaker.app_state.get(breaker._peak_key)
    if action == "status":
        if tripped:
            print(f"TRIPPED at {tripped} (peak {peak})")
        else:
            print(f"ok (peak {peak or 'not yet recorded'})")
        return 0
    breaker.reset()
    print("breaker reset: peak and tripped state cleared. Strategies stay "
          "at confirm -- restore auto deliberately via the agent.")
    return 0


def _print_regime_status(status) -> None:
    if status.invalid_value is not None:
        print(f"WARNING: invalid stored regime value '{status.invalid_value}' "
              "— treating as human")
        print(f"Regime ({status.account}): invalid — treated as human; fix it "
              "with `allpath-trade regime set`")
    elif status.regime is None:
        print(f"Regime ({status.account}): not set — falling back to "
              f"{status.auto_apply_source}")
    else:
        print(f"Regime ({status.account}): {status.regime}")
    print(f"Revision auto-apply: {'on' if status.auto_apply else 'off'} "
          f"(source: {status.auto_apply_source})")
    counts = " ".join(f"{k}={v}" for k, v in sorted(status.authorization_counts.items()))
    label = status.account.capitalize()
    print(f"{label} strategies (non-archived): {counts}".rstrip())
    if status.regime is not None:
        from allpath_trade.regime import regime_authorization

        expected = regime_authorization(status.regime).value
        for sid in status.mismatches:
            other = "auto" if expected == "confirm" else "confirm"
            print(f"MISMATCH: {sid} is {other}, regime expects {expected}")
        if status.mismatches:
            print("Check the drawdown breaker first (allpath-trade breaker "
                  "status), then re-run `allpath-trade regime set`.")
    print("Recent switches:")
    if not status.events:
        print("  none")
    for ev in status.events:
        print(f"  {ev['ts']} {ev['regime']} by {ev['by']} "
              f"(flipped {ev['strategies_flipped']}) {ev['note']}".rstrip())


def cmd_regime(*, app_state, conn, strategies, settings: Settings, account: str,
               action: str, regime: str | None = None, by: str | None = None,
               note: str = "") -> int:
    """`allpath-trade regime show|set`: the paper-study regime switch (see
    regime.py). Needs no broker -- it reads/writes app_state, the
    regime_events table, and the account's strategy store only."""
    from allpath_trade.regime import RegimeError, regime_status, set_regime

    if action == "show":
        if regime is not None:
            print("error: value is only for set", file=sys.stderr)
            return 2
        _print_regime_status(regime_status(
            app_state=app_state, conn=conn, strategies=strategies,
            settings=settings, account=account))
        return 0
    if regime is None:
        print("error: regime set needs a value (human or auto)", file=sys.stderr)
        return 2
    if not by or not by.strip():
        print("error: --by is required for regime set", file=sys.stderr)
        return 2
    try:
        status = set_regime(app_state=app_state, conn=conn, strategies=strategies,
                            settings=settings, account=account, regime=regime,
                            by=by, note=note)
    except RegimeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    flipped = status.events[0]["strategies_flipped"] if status.events else 0
    print(f"Regime set to {regime} by {by.strip()}; flipped {flipped} strategies.")
    _print_regime_status(status)
    return 0


def _approve_needs_broker(settings: Settings, review_id: int, account: str) -> bool:
    """`reviews approve` on a strategy_revision row is pure file I/O -- no
    broker/executor is ever touched (see ReviewQueue._approve_revision:
    strategy_revision rows never reach `_executor`). Finding 6: the old
    blanket `needs_broker` for every `reviews approve` call demanded Alpaca
    credentials even for those rows. Peeks the row's `kind` directly with a
    throwaway connection -- deliberately not through ReviewQueue/
    build_components, which is exactly the broker-requiring machinery this
    is trying to avoid entering. Missing/unreadable rows keep the old
    conservative default (broker required) so `cmd_reviews` still gets to
    report its own "review not found" error rather than this silently
    swallowing it.

    shadow-dual-active T5 carry (from T1's review): the query now also
    filters on `account` -- `cmd_reviews`'s own `queue` is built scoped to
    `--account` (default paper) below, so an id that exists but belongs to
    the OTHER account must read the same as "not found" here too (that
    queue's own `.get`/`.approve` already treat it that way -- see
    ReviewQueue.get's docstring), not accidentally match a stray row and
    make the wrong claim about whether a broker is needed."""
    # F6: this throwaway connection was never closed -- every `reviews
    # approve` invocation (the common case, not just this function's own
    # narrow strategy_revision check) leaked one sqlite connection for the
    # life of the process. try/finally rather than a `with` block: the
    # LockedConnection connect() returns doesn't implement the context
    # manager protocol (see store/db.py) -- only .close().
    conn = connect(settings.db_path)
    try:
        row = conn.execute(
            "SELECT kind FROM pending_reviews WHERE id = ? AND account = ?",
            (review_id, account)).fetchone()
        return row is None or row["kind"] != "strategy_revision"
    finally:
        conn.close()


def cmd_reviews(q, args, store=None) -> int:
    from allpath_trade.execution import ExecutionError
    from allpath_trade.store.reviews import ReviewError, RevisionValidationError

    try:
        if args.reviews_command == "list":
            rows = q.list()
            if getattr(args, "json", False):
                _print_json([_review_to_json(r) for r in rows])
                return 0
            if not rows:
                print("no pending reviews")
            for r in rows:
                print(f"#{r['id']} {r['ts'][:19]} {r['strategy_id']}/{r['rule_id']} "
                      f"[{r['status']}] {r['condition']} -> {r['action']}")
        elif args.reviews_command == "approve":
            # kind-branch HARD PREREQ (Task 3): fetch the row and read its
            # kind BEFORE calling approve() -- approve() returns None for
            # strategy_revision rows (Task 2), so `result.submitted` below
            # would crash on those if this branch reads `result` first.
            row = q.get(args.review_id)
            kind, strategy_id = row["kind"], row["strategy_id"]
            try:
                result = q.approve(args.review_id)
            except RevisionValidationError as exc:
                # ReviewQueue already rolled the row back to "pending"
                # before raising -- say that, not just "error". M3:
                # `apply_shadow_edit_factory` raises this exact exception
                # too (same rollback-to-pending contract) -- a shadow_edit
                # row failing this must say "Ledger change", not
                # "revision", or the message actively lies about what kind
                # of row this was.
                noun = "ledger change" if kind == "shadow_edit" else "revision"
                print(f"error: {noun} failed re-validation and was left "
                      f"pending: {exc}", file=sys.stderr)
                return 1
            if kind == "strategy_revision":
                # Finding F2: mirror the web approve flow's warning -- see
                # StrategyStore.rearm_warning's docstring for why this never
                # re-arms anything on its own. `store` is None only in
                # cmd_reviews' own tests that construct a bare queue; every
                # real caller (main(), below) passes the StrategyStore.
                note = store.rearm_warning(strategy_id) if store is not None else ""
                print(f"Revision applied to {strategy_id}.{note}")
            elif kind == "shadow_edit":
                # Important 2: approve() returns None for shadow_edit rows
                # too (mirrors strategy_revision above) -- `result.submitted`
                # below would raise AttributeError on None for this kind,
                # after the write already succeeded.
                print("Ledger change applied.")
            elif kind == "option_order":
                # approve() returns OptionApprovalResult here (no .decision).
                print(result.summary)
            else:
                print("executed" if result.submitted
                      else f"rejected by risk gate: {'; '.join(result.decision.reasons)}")
        else:
            q.reject(args.review_id, note=args.note or "")
            print(f"review {args.review_id} rejected")
        return 0
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except ExecutionError as exc:
        # Minor 6: an approve() that claims the row "approved" and then
        # fails during execution (a broker call blowing up, an option
        # order failing after approval -- see _run_option_buy) raises
        # ExecutionError, not ReviewError. Left uncaught, this printed a
        # raw traceback instead of the same clean "error: ..." line every
        # other approve failure gets.
        print(f"error: approved, but execution failed: {exc}", file=sys.stderr)
        return 1


def cmd_reviews_reanalyze(q, review_agent, review_id: int) -> int:
    """Ops 2026-11-06: re-run the review agent on a pending order review --
    the same `ReviewAgent.analyze` + `ReviewQueue.attach_analysis` pair
    `Sentinel._agent_review` runs at trigger time. For reviews queued while
    the LLM was down (empty analysis). Only pending `kind='order'` rows;
    the row's status is never touched (no approve, no reject)."""
    from allpath_trade.store.reviews import ReviewError

    try:
        row = q.get(review_id)
    except ReviewError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if row["status"] != "pending":
        print(f"error: review {review_id} is {row['status']}, not pending",
              file=sys.stderr)
        return 1
    if (row["kind"] or "order") != "order":
        print(f"error: review {review_id} is a {row['kind']} row; only order "
              "reviews can be reanalyzed", file=sys.stderr)
        return 1
    if review_agent is None:
        print("LLM not configured: set OPENROUTER_API_KEY (or provider key) "
              "in .env", file=sys.stderr)
        return 2
    try:
        review = dict(row)
        with contextlib.suppress(TypeError, ValueError):
            # Card text (allpath_trade/card_notes.py), not a fact to judge by.
            snap = json.loads(review["snapshot"])
            if snap.pop("why_now", None) is not None:
                review["snapshot"] = json.dumps(snap)
        analysis = review_agent.analyze(review)
    except Exception as exc:  # noqa: BLE001 — report any agent/LLM failure cleanly
        print(f"error: review agent failed, nothing attached: {exc}", file=sys.stderr)
        return 1
    q.attach_analysis(review_id, analysis.model_dump_json())
    brief, brief_drop = getattr(analysis, "brief", None), getattr(analysis, "brief_drop", None)
    if brief or brief_drop:
        # CARD_REASON_BRIEF on for this account: keep the fresh brief too,
        # and what the grounding check dropped from it.
        from allpath_trade import card_brief

        card_brief.store(q, review_id, card_brief.Checked(brief, "", brief_drop),
                         log="review")
    if analysis.is_unparseable():
        # TDSC red-team F6: a non-answer is not the agent's "skip".
        print(f"review {review_id}: no agent analysis, the agent's reply "
              "could not be parsed")
    else:
        print(f"review {review_id}: agent recommends {analysis.recommendation}")
    print(analysis.reasoning)
    return 0


def cmd_memory_show(memory, layer: str | None, key: str | None) -> int:
    if layer:
        from allpath_trade.memory.store import MemoryStoreError

        try:
            text = memory.read(layer, key)
        except MemoryStoreError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
        print(text if text.strip() else "(empty)")
        return 0
    root = memory.root
    files = sorted(root.rglob("*.md")) if root.exists() else []
    if not files:
        print("no memory files yet — the agent writes them as you work together")
        return 0
    for f in files:
        print(f"{f.relative_to(root)}  ({f.stat().st_size} bytes)")
    return 0


CHAT_BANNER = r"""
          |\
          | \       a l l p a t h   t r a d e
          |  \      your mid/long-term investing copilot
       ___|___\__
       \_________/
    ~ ~ ~ ~ ~ ~ ~ ~
"""


def _cli_chat_bundle(components, account: str):
    """See the call site's comment (`main`'s "chat" branch) for why this
    exists: `cmd_chat` below reads account-scoped stores AND shared
    settings/llm_usage off one object. For paper this is `components`
    itself (unchanged pre-T5 behavior, zero risk to the existing terminal
    chat test suite, which never passes `--account`); for shadow it's a
    thin `SimpleNamespace` bridging `components.accounts["shadow"]`'s own
    stores with `components`'s shared settings/llm_usage -- built fresh on
    every call rather than cached anywhere, since it's cheap and only ever
    used once per `cli chat` invocation."""
    from types import SimpleNamespace

    from allpath_trade.store.accounts import DEFAULT_ACCOUNT

    if account == DEFAULT_ACCOUNT:
        return components
    b = components.accounts[account]
    return SimpleNamespace(
        conn=b.conn, data=b.data, broker=b.broker, journal=b.journal,
        strategies=b.strategies, queue=b.queue, executor=b.executor,
        memory=b.memory, consolidator=b.consolidator,
        settings=components.settings, llm_usage=components.llm_usage)


def cmd_chat(components, llm, *, new: bool, input_fn=None, memory_llm=None,
            account: str | None = None) -> int:
    from rich.console import Console
    from rich.markdown import Markdown
    from rich.panel import Panel

    from allpath_trade.agent.action_tools import register_action_tools
    from allpath_trade.agent.compact import Compactor
    from allpath_trade.agent.context import build_system_prompt, load_identity
    from allpath_trade.agent.loop import AgentSession
    from allpath_trade.agent.memory_tools import register_memory_tools
    from allpath_trade.agent.readonly_tools import register_readonly_tools
    from allpath_trade.agent.tools import ToolRegistry
    from allpath_trade.memory.search import SessionSearch
    from allpath_trade.store.accounts import DEFAULT_ACCOUNT
    from allpath_trade.store.conversations import ConversationStore

    # shadow-dual-active T5 review Critical fix: without this, every
    # ConversationStore/SessionSearch built below defaulted to
    # DEFAULT_ACCOUNT ("paper") regardless of which account's bundle
    # `_cli_chat_bundle` (main's "chat" branch) handed in as `components` --
    # a `cli chat --account shadow` turn landed in paper's conversations
    # table (which paper's web chat would then resume) and the shadow
    # terminal agent's own session_search tool read paper's FTS index.
    # Defaulting the param itself to DEFAULT_ACCOUNT keeps every existing
    # caller that never passes `account` (the whole pre-T5 test suite)
    # behaving exactly as before.
    if account is None:
        account = DEFAULT_ACCOUNT

    # Resolved at call time (not as a default-arg value) so tests can
    # monkeypatch builtins.input and have it take effect here.
    if input_fn is None:
        input_fn = input

    console = Console(highlight=False)
    store = ConversationStore(components.conn, account=account)
    cid = store.start() if new or store.latest() is None else store.latest()

    def confirm(prompt: str) -> bool:
        console.print(Panel(prompt, title="confirmation required",
                            border_style="yellow"))
        return input_fn("Confirm? [y/N] ").strip().lower() in ("y", "yes")

    def on_tool(call) -> None:
        args = ", ".join(f"{k}={v!r}" for k, v in call.arguments.items())
        console.print(f"  [dim]⚙ {call.name}({args})[/dim]")

    registry = ToolRegistry()
    register_readonly_tools(registry, data=components.data,
                            broker=components.broker, journal=components.journal,
                            strategies=components.strategies,
                            queue=components.queue)
    # IMPULSE_GUARD on for this account: the same pause as the web chat (a
    # trade against the owner's plan waits for a "confirm" in a later
    # message), shown here in the terminal. Off: nothing below is passed and
    # the terminal path is exactly as before.
    guard_queue = getattr(components, "queue", None)
    if getattr(guard_queue, "impulse_guard", False) is True:
        def show_notice(text: str, key: str | None = None, on_lost=None) -> None:
            del key, on_lost  # printed at once, so it cannot be lost
            console.print(Panel(text, title="paused", border_style="yellow"))

        guard_kwargs = {"guard_queue": guard_queue, "conversations": store,
                        "conversation_id": cid, "notify_owner": show_notice}
    else:
        guard_kwargs = {}
    register_action_tools(registry, strategies=components.strategies,
                          executor=components.executor, confirm=confirm,
                          account=account, **guard_kwargs)
    register_memory_tools(registry, memory=components.memory,
                          search=SessionSearch(components.conn, account=account))
    if account == "shadow":
        # shadow-dual-active T6: registered ONLY for `cli chat --account
        # shadow` -- the default (paper) terminal session never reaches this
        # branch, so its registry has no ledger-editing tools at all.
        # `components.broker` here is the shadow bundle's ShadowLedger (see
        # `_cli_chat_bundle` above); `queue=None` selects the terminal
        # blocking-`confirm()` path (mirrors `register_action_tools` above,
        # which is also given the same `confirm` and no `queue`/`order_sink`
        # for this terminal session).
        from allpath_trade.agent.shadow_tools import register_shadow_tools

        register_shadow_tools(registry, ledger=components.broker, queue=None,
                              conversation_id_fn=lambda: cid, confirm=confirm)
    # Important 3 (T5 review): the terminal agent must know which account
    # it serves, matching ChatService._build's own `account=self.account`
    # -- otherwise the shadow terminal session's system prompt renders no
    # account section at all (build_system_prompt treats `account=None` as
    # "omit the section"), even though every tool call underneath it is
    # already scoped to shadow's own stores.
    system = build_system_prompt(identity=load_identity(),
                                 broker=components.broker,
                                 journal=components.journal,
                                 strategies=components.strategies,
                                 queue=components.queue,
                                 memory=components.memory,
                                 account=account)
    # The terminal chat resumes the same unbounded conversation the web chat
    # does (allpath_trade/web/chat_service.py ChatService._build) -- without
    # a Compactor here too, a long-lived interactive session grows its
    # context forever in exactly the same way. `memory_llm` is normally
    # supplied by main() (built through the same injectable factory as the
    # chat-tier `llm`, so tests can script it); build it directly here only
    # for callers that construct cmd_chat's dependencies themselves.
    if memory_llm is None:
        from allpath_trade.llm.factory import build_llm

        memory_llm = build_llm(components.settings, tier="memory",
                              usage_store=components.llm_usage)
    # Finding 8: flush durable preferences to curated memory before the
    # older half of the conversation is dropped from context -- see
    # Compactor's docstring on on_before_compact. Without this the only
    # backstop is _finish()'s end-of-session consolidation below, which
    # never runs until the user exits; a preference stated once early in a
    # long session could be compacted away long before that. No-op when no
    # LLM is configured (components.consolidator is None in that case).
    # F2: `propagate=True` -- Compactor's own try/except is what turns a
    # failed flush into "skip compaction this round, keep the messages",
    # but only if the hook actually raises. run_post_chat's default swallows
    # every failure into a string return, which reads to Compactor as an
    # ordinary success.
    compactor = Compactor(
        memory_llm, store, budget_tokens=components.settings.context_budget_tokens,
        on_before_compact=(
            partial(components.consolidator.run_post_chat, propagate=True)
            if components.consolidator is not None else None))
    session = AgentSession(llm, registry, system, store=store,
                           conversation_id=cid, on_tool=on_tool,
                           compactor=compactor)
    # Finding 6: a plain list index (`len(session.history)`) breaks the
    # moment a compaction runs mid-session -- run_turn (loop.py) reassigns
    # `session.history` to the trimmed tail maybe_compact returns, so its
    # length can drop below whatever was captured here before any
    # compaction happened, especially when resuming a conversation that
    # already had history: `session.history[initial_len:]` then silently
    # yields `[]` (or the wrong window) right when there's the most to
    # remember. Turn ids are monotonic and the store keeps the full
    # transcript regardless of what compaction trims from context (see
    # compact.py's class docstring), so anchoring on the last stored turn id
    # instead of a list length survives any number of compactions.
    existing_ids = [tid for tid, _ in store.history_with_ids(cid)]
    start_turn_id = existing_ids[-1] if existing_ids else 0

    mode = "paper" if components.broker.is_paper else "LIVE"
    console.print(f"[bold cyan]{CHAT_BANNER}[/bold cyan]")
    console.print(f"  [dim]model[/dim]  [bold]{llm.model}[/bold] "
                  f"[dim]via {components.settings.llm_provider} · {mode} account[/dim]")
    console.print(f"  [dim]chat[/dim]   conversation #{cid} · /exit to quit · "
                  "orders & strategy changes always ask first\n")

    def _finish() -> None:
        # Finding 7: consolidate_after_chat is a real Settings field and a
        # live checkbox on the settings page, but until now nothing read it
        # -- this ran unconditionally regardless of what the user set.
        if (components.consolidator is not None
                and components.settings.consolidate_after_chat):
            new_msgs = store.history(cid, after_turn_id=start_turn_id)
            if new_msgs:
                try:
                    note = components.consolidator.run_post_chat(new_msgs)
                    console.print(f"[dim]memory: {note}[/dim]")
                except Exception:  # noqa: BLE001, S110 — exit must never fail
                    pass

    # Colored input prompt only on a real terminal (tests/pipes get plain text).
    prompt = "\x1b[1;36myou ▸ \x1b[0m" if sys.stdout.isatty() else "you ▸ "
    interrupted_once = False
    while True:
        try:
            user = input_fn(prompt)
        except EOFError:
            console.print()
            _finish()
            return 0
        except KeyboardInterrupt:
            if interrupted_once:
                console.print()
                _finish()
                console.print("[dim]bye — the sentinel keeps watching your rules.[/dim]")
                return 0
            interrupted_once = True
            console.print("\n[dim](ctrl+c again to exit, or keep typing)[/dim]")
            continue
        interrupted_once = False
        if user.strip() in ("/exit", "/quit"):
            _finish()
            console.print("[dim]bye — the sentinel keeps watching your rules.[/dim]")
            return 0
        if not user.strip():
            continue
        try:
            reply = session.run_turn(user)
        except KeyboardInterrupt:
            console.print("\n[dim](interrupted — the reply was discarded)[/dim]")
            continue
        console.print("\n[bold magenta]◆ allpath[/bold magenta]")
        console.print(Markdown(reply or "(no reply)"))
        console.print()


CLI_DESCRIPTION = """\
allpath-trade — a self-hosted, LLM-powered mid/long-term trading agent.

new here?  allpath-trade start       opens the app in your browser and walks
                                   you through a short setup (begin here)

typical workflow in a terminal:
  1. allpath-trade status              check your (paper) brokerage connection
  2. allpath-trade chat                talk to the agent, co-create strategies
  3. allpath-trade strategies          see what the sentinel is watching
  4. allpath-trade run                 start the hourly monitoring daemon
  5. allpath-trade reviews list        act on triggers awaiting your approval
"""

CLI_EPILOG = """\
examples:
  allpath-trade chat --new                       start a fresh conversation
  allpath-trade rearm aapl-long stop-loss        re-arm a triggered rule
  allpath-trade breaker status                   check the drawdown breaker
  allpath-trade breaker reset                    clear a tripped breaker
  allpath-trade regime show                      show the paper-study regime
  allpath-trade regime set human --by Tian       flip the paper study to human
  allpath-trade reviews approve 3                execute pending review #3
  allpath-trade reviews reanalyze 3              re-run the agent on pending order #3
  allpath-trade memory show --layer stock --key AAPL
                                             read the agent's AAPL dossier

keys live in .env (see .env.example). Read-only commands (strategies, rearm,
reviews list/reject, memory show, breaker, regime) work without any keys.
"""


def _add_account_arg(p: argparse.ArgumentParser) -> None:
    """shadow-dual-active T5: `--account paper|shadow` on every command
    that's scoped to one account (default paper, matching every other
    account-less boundary in this app -- store/accounts.DEFAULT_ACCOUNT).
    `run`/`serve` deliberately do NOT get this: both already run BOTH
    accounts' pipelines at once (scheduler.py's `run_daemon`/`build_jobs`),
    so there is no single account for a flag to select there."""
    from allpath_trade.store.accounts import ACCOUNTS, DEFAULT_ACCOUNT

    p.add_argument("--account", choices=ACCOUNTS, default=DEFAULT_ACCOUNT,
                   help=f"which account to operate on (default: {DEFAULT_ACCOUNT})")


def main(argv: list[str] | None = None,
         broker_factory: Callable[[Settings], Broker] | None = None,
         llm_factory: Callable[[Settings, str], LLMClient] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="allpath-trade", description=CLI_DESCRIPTION, epilog=CLI_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True,
                                metavar="<command>")
    p_status = sub.add_parser(
        "status", help="show account, positions, recent trades",
        description="Show brokerage account (equity/cash/buying power), open "
                    "positions, and the last 5 journaled trades. "
                    "Requires ALPACA_API_KEY / ALPACA_SECRET_KEY in .env.")
    _add_account_arg(p_status)
    p_status.add_argument("--json", action="store_true",
                          help="print one JSON object (money as exact strings)")
    p_check = sub.add_parser(
        "check", help="run one sentinel pass now",
        description="Evaluate every armed rule of every active strategy once, "
                    "right now — useful for testing a strategy you just wrote. "
                    "Hard rules on auto-strategies may EXECUTE (paper) trades.")
    _add_account_arg(p_check)
    sub.add_parser(
        "run", help="run the monitoring daemon",
        description="Long-running daemon: sentinel pass every "
                    "SENTINEL_INTERVAL_MINUTES (default 60) during US market "
                    "hours, plus the daily memory consolidation after close. "
                    "Runs BOTH accounts -- no --account flag, see 'serve'.")
    p_strategies = sub.add_parser(
        "strategies", help="list strategies and rule states",
        description="List every strategy YAML in strategies/{account}/ with "
                    "its status, authorization level, and each rule's "
                    "armed/triggered state. Works without any keys.")
    _add_account_arg(p_strategies)
    p_rearm = sub.add_parser(
        "rearm", help="re-arm a triggered rule",
        description="Rules fire once, then stay 'triggered' until re-armed. "
                    "Example: allpath-trade rearm aapl-long stop-loss")
    p_rearm.add_argument("strategy_id", help="strategy file name without .yaml")
    p_rearm.add_argument("rule_id", help="rule id inside the strategy")
    _add_account_arg(p_rearm)
    p_breaker = sub.add_parser(
        "breaker", help="drawdown circuit breaker status/reset",
        description="Show or reset the drawdown circuit breaker: a safety "
                    "net that demotes every auto strategy to confirm once "
                    "equity falls more than DRAWDOWN_HALT_PCT below its "
                    "recorded peak. 'reset' clears the tripped/peak state "
                    "so the next check starts fresh -- it does NOT restore "
                    "any strategy to auto; that stays a deliberate, "
                    "separate step you take via the agent after reviewing.")
    p_breaker.add_argument(
        "action", choices=["status", "reset"],
        help="status: show tripped/peak state. reset: clear tripped/peak "
             "state (strategies stay at confirm).")
    _add_account_arg(p_breaker)
    p_regime = sub.add_parser(
        "regime", help="paper-study regime: human or auto",
        description="Show or flip the paper-study regime. 'human': nightly "
                    "reflection revisions wait for approval and non-archived "
                    "strategies run at confirm. 'auto': revisions auto-apply "
                    "and strategies run at auto ('set auto' refuses while the "
                    "drawdown breaker is tripped). Paper account only. "
                    "Example: allpath-trade regime set human --by Tian")
    p_regime.add_argument("action", choices=["show", "set"],
                          help="show: print the regime and its effects. "
                               "set: switch the regime (needs a value and --by).")
    p_regime.add_argument("value", nargs="?", choices=["human", "auto"],
                          help="the regime to set (required for 'set')")
    p_regime.add_argument("--by", help="who is flipping the regime (required for set)")
    p_regime.add_argument("--note", default="", help="why (optional, recorded)")
    _add_account_arg(p_regime)
    p_reviews = sub.add_parser(
        "reviews", help="approve/reject triggers awaiting review",
        description="Soft-rule triggers (and everything on confirm-level "
                    "strategies) queue here with the agent's analysis attached. "
                    "Approving executes through the risk gate.")
    _add_account_arg(p_reviews)
    rsub = p_reviews.add_subparsers(dest="reviews_command", required=True,
                                    metavar="<action>")
    p_list = rsub.add_parser("list", help="list pending reviews")
    p_list.add_argument("--json", action="store_true",
                        help="print a JSON array of pending review rows")
    p_app = rsub.add_parser("approve", help="execute a pending review (needs keys)")
    p_app.add_argument("review_id", type=int, help="id from 'reviews list'")
    p_rean = rsub.add_parser(
        "reanalyze", help="re-run the review agent on a pending order review "
                          "(needs keys and an LLM)")
    p_rean.add_argument("review_id", type=int, help="id from 'reviews list'")
    p_rej = rsub.add_parser("reject", help="dismiss a pending review")
    p_rej.add_argument("review_id", type=int, help="id from 'reviews list'")
    p_rej.add_argument("--note", default="", help="reason, stored for the record")
    p_chat = sub.add_parser(
        "chat", help="talk to the agent",
        description="Interactive chat with the trading agent: discuss stocks, "
                    "research with live data + web search, draft strategies, "
                    "propose orders. Every order and strategy change asks for "
                    "your y/N confirmation. Requires Alpaca + LLM keys in .env. "
                    "Exit with /exit, ctrl+d, or ctrl+c twice.")
    p_chat.add_argument("--new", action="store_true",
                        help="start a new conversation instead of resuming the last")
    _add_account_arg(p_chat)
    p_mem = sub.add_parser(
        "memory", help="inspect or consolidate the agent's memory",
        description="The agent's curated memory lives in memory/ as plain "
                    "markdown you can read and edit. Layers: profile, strategy, "
                    "stock, lesson.")
    _add_account_arg(p_mem)
    msub = p_mem.add_subparsers(dest="memory_command", required=True,
                                metavar="<action>")
    m_show = msub.add_parser(
        "show", help="list memory files, or print one layer",
        description="Without arguments: list all memory files with sizes. "
                    "With --layer (and --key for strategy/stock/lesson): print "
                    "that file. Works without any keys.")
    m_show.add_argument("--layer", default=None,
                        help="profile | strategy | stock | lesson")
    m_show.add_argument("--key", default=None,
                        help="strategy id / ticker / lesson slug")
    msub.add_parser(
        "consolidate", help="distill recent events into memory now (needs LLM key)",
        description="Manually run the daily consolidation pass: recent trades, "
                    "triggers, and observations are distilled into the curated "
                    "memory layers. Normally runs automatically after close.")
    p_serve = sub.add_parser(
        "serve", help="run the web interface and sentinel",
        description="Run the FastAPI web UI and the sentinel scheduler in one "
                    "process. Requires Alpaca keys in .env. Serves BOTH "
                    "accounts -- no --account flag, the web UI's own "
                    "switcher picks the account per browser session.")
    p_serve.add_argument("--host", default=None, help="bind address")
    p_serve.add_argument("--port", type=int, default=None, help="port")
    p_start = sub.add_parser(
        "start", help="start the app and open it in your browser (begin here)",
        description="Start AllPath Trade on this computer and open it in "
                    "your browser, already signed in. A new install opens on "
                    "a short setup: one AI model key, then a built-in "
                    "practice account. Listens on 127.0.0.1 only; use "
                    "`serve` to reach it from other devices.")
    p_start.add_argument("--port", type=int, default=None, help="port (default 8791)")
    p_start.add_argument("--no-browser", action="store_true",
                         help="print the link instead of opening a browser")
    p_demo = sub.add_parser(
        "demo", help="tour the web UI on sample data, no keys needed",
        description="Start the web UI on seeded sample data in its own "
                    "working directory: a demo portfolio, simulated "
                    "fills, offline sample prices, no scheduler, no "
                    "Telegram, no email. Never reads or writes the .env, "
                    "database, strategies or memory of the current directory.")
    p_demo.add_argument("--dir", default=None,
                        help="demo working directory (default: a new temp dir)")
    p_demo.add_argument("--host", default="127.0.0.1", help="bind address")
    p_demo.add_argument("--port", type=int, default=None,
                        help="port (default 8790)")
    p_demo.add_argument("--no-browser", action="store_true",
                        help="print the link instead of opening a browser")

    if argv is not None and len(argv) == 0:
        parser.print_help()
        return 0
    args = parser.parse_args(argv)

    # Before any settings load: the demo must never read the .env of the
    # directory it was started from (see allpath_trade/demo.py).
    if args.command == "demo":
        return cmd_demo(args.dir, args.host, args.port,
                        open_browser=not args.no_browser)

    try:
        settings = SettingsStore().load()
    except ValidationError as exc:
        # F1: the range constraints Finding 4 put on Settings (sentinel
        # interval >= 1, context budget >= 2000, smtp port in range) reject a
        # value that was legal before this branch. Without this guard, an
        # existing .env carrying such a value takes down every single
        # command with a raw traceback -- including the settings page that
        # could otherwise fix it, since `serve` loads settings the same way.
        # Same friendly-error-and-exit-2 shape as the missing-credentials
        # check just below, for the same reason: a config problem is the
        # user's to fix in .env, not a crash to report.
        print(f"Invalid setting in .env: {describe_validation_error(exc)}. "
              "Fix or remove that line in .env, then try again.", file=sys.stderr)
        return 2

    # shadow-dual-active T2: every CLI command that touches strategies/ or
    # memory/ must see the post-migration (per-account) layout, not just the
    # ones that happen to route through `build_components` below (that
    # covers "status"/"check"/"run"/"chat"/"serve" and revision-kind
    # "reviews approve" -- but "strategies", "rearm", plain "reviews
    # list"/"reject", and "memory show" all construct their stores directly,
    # with no broker and no build_components call, and must be just as
    # correct against a legacy on-disk layout). Idempotent, so calling it
    # again inside `build_components` a few lines down (that call exists for
    # every OTHER caller of build_components, e.g. the web app) is a no-op,
    # not a double-migration.
    migrate_files(settings)

    # shadow-dual-active T5: which account THIS invocation is scoped to.
    # `getattr` with a default rather than `args.account` directly -- "run"
    # and "serve" never get the `--account` flag at all (see
    # `_add_account_arg`'s docstring: both already run every account), so
    # `args` has no such attribute for those two commands.
    from allpath_trade.store.accounts import DEFAULT_ACCOUNT

    account = getattr(args, "account", DEFAULT_ACCOUNT)

    # Only commands that actually reach the broker require credentials;
    # read-only commands (strategies, rearm, reviews list/reject) work
    # without. `reviews approve` only needs one when the row being approved
    # is order-kind -- a strategy_revision approval is pure file I/O (see
    # `_approve_needs_broker`).
    #
    # shadow-dual-active T5 note: this stays UNCHANGED from before this task
    # (no `account`-conditional relaxation for shadow) even though shadow's
    # own ShadowLedger broker never touches Alpaca -- `build_components`
    # (below) unconditionally constructs BOTH accounts' bundles in one call
    # (Task 4's dual-active design: one process, both pipelines always
    # live), so reaching it AT ALL still needs real Alpaca credentials for
    # paper's own AlpacaBroker construction, regardless of which account
    # `--account` ultimately selects. A shadow-only CLI invocation that
    # never needs `build_components` at all -- "strategies", "rearm", plain
    # "reviews list"/"reject" -- has no such requirement (see the `else`
    # branch below, which builds a bare per-account store/queue with no
    # broker anywhere in the picture).
    # setup-wizard T1: "serve" is deliberately NOT in this set any more.
    # It is the one command that must start with no credentials at all --
    # the first-run setup wizard is a page this very process serves, so
    # exiting 2 before binding a port made the keys unenterable without
    # hand-editing .env. `build_components` gives paper an
    # `UnconfiguredBroker` in that state (app.py's `_build_broker`) and
    # every consumer degrades to a "finish setup" surface instead. Note the
    # `broker` built below was never even passed to `cmd_serve` -- the
    # credential check was the only thing "serve"'s membership here ever
    # did. Every OTHER command keeps the check: they are one-shot terminal
    # commands with no wizard behind them, so failing fast with an
    # actionable message beats a `BrokerNotConfigured` traceback.
    needs_broker = args.command in {"status", "check", "run", "chat"} or (
        args.command == "reviews" and getattr(args, "reviews_command", None) == "approve"
        and _approve_needs_broker(settings, args.review_id, account)) or (
        # reanalyze builds that account's ReviewAgent exactly as serve does
        # (build_components), and its read-only tools reach the broker.
        args.command == "reviews"
        and getattr(args, "reviews_command", None) == "reanalyze") or (
        args.command == "memory" and getattr(args, "memory_command", None) == "consolidate")

    broker: Broker | None = None
    if broker_factory is not None:
        broker = broker_factory(settings)
    elif needs_broker and settings.practice_mode:
        # V2 track C: the practice account needs no Alpaca keys. The broker
        # is built here, the way `build_components` would build it, so the
        # commands below run against the practice book.
        from allpath_trade.broker.practice import PracticeBroker
        from allpath_trade.data.yf import YFinanceSource

        broker = PracticeBroker.open(settings.db_path, YFinanceSource(),
                                     settings.practice_starting_cash)
    elif needs_broker:
        if not (settings.alpaca_api_key and settings.alpaca_secret_key):
            print("Missing credentials: set ALPACA_API_KEY / ALPACA_SECRET_KEY "
                  "in .env (see .env.example)", file=sys.stderr)
            return 2
        broker = _default_broker(settings)

    if args.command == "serve":
        return cmd_serve(settings, args.host, args.port)
    if args.command == "start":
        return cmd_start(settings, args.port, open_browser=not args.no_browser)

    run_lock = None
    if args.command == "run":
        # The same one-copy-per-folder lock as `serve`, taken the same way:
        # BEFORE anything is built (`run` starts the same price watcher and
        # nightly jobs, and building opens and migrates the database).
        run_lock = _instance_lock(settings, wait_seconds=SERVE_LOCK_WAIT_SECONDS)
        if run_lock is None:
            print("[allpath-trade] not starting: another copy of AllPath Trade is already "
                  "running on this data folder", file=sys.stderr, flush=True)
            return 1

    if broker is not None:
        from allpath_trade.app import build_components

        try:
            components = build_components(settings, broker=broker)
        except BaseException:
            if run_lock is not None:
                run_lock.release()
            raise
        bundle = components.accounts[account]
        store = bundle.strategies
        queue = bundle.queue
        sentinel = bundle.sentinel
    else:
        from allpath_trade.store.reviews import ReviewQueue
        from allpath_trade.strategy.store import StrategyStore

        conn = connect(settings.db_path)
        # shadow-dual-active T2: this branch never calls build_components,
        # so it never runs migrate_files() -- it only reads/writes the
        # already-canonical strategies/{account}/ location (a prior
        # build_components call, or a fresh install with nothing to
        # migrate, is what put it there; see migrate_files.py's docstring).
        # Use classmethod for account validation (T4 shadow-bundle gate).
        # shadow-dual-active T5: this branch (broker is None) is reached
        # for EITHER account -- "strategies"/"rearm"/plain "reviews
        # list"/"reject" never need a broker/executor/sentinel regardless of
        # which account they're scoped to, so `account` here can genuinely
        # be "shadow", not just the "paper" this comment used to assume.
        store = StrategyStore.for_account(settings.strategies_dir, conn,
                                          account=account)
        queue = ReviewQueue(conn, executor=None, account=account)
        # Wired unconditionally, same as build_components does for the
        # broker branch: approving a strategy_revision row is plain file
        # I/O, not broker-dependent, so it must work in this no-broker path
        # too (that's the whole point of Finding 6's fix above).
        queue.set_revision_applier(apply_revision_factory(store))
        sentinel = None

    if args.command == "status":
        # "status" is always in `needs_broker` (see above), so `broker`
        # is never None here and `bundle` -- the right broker instance for
        # THIS account (Alpaca for paper, ShadowLedger for shadow) -- is
        # always defined.
        if args.json:
            return cmd_status_json(settings, bundle.broker, account=account)
        return cmd_status(settings, bundle.broker, account=account)

    if args.command == "check":
        return cmd_check(sentinel)
    if args.command == "run":
        from allpath_trade.scheduler import run_daemon, run_daily_jobs, send_morning_notes

        # Same daily sequence as `serve`'s build_jobs -- digest, then each
        # account's gated reflection + gated consolidation -- via the
        # shared helper in scheduler.py so the two entry points can't
        # drift out of sync again (docs/TODO.md's Phase 5 leftover this
        # closes: the headless `run` daemon used to skip the digest
        # entirely and never gated consolidation on `daily_consolidation`).
        # shadow-dual-active T4 (cli run parity): `run_daemon` now iterates
        # `components.accounts` -- both paper and shadow get their own
        # sentinel pass and nightly chain from this one daemon, matching
        # `serve`'s build_jobs exactly. `lambda: components.accounts`
        # mirrors build_jobs's own `holder.get()` indirection even though
        # this particular `components` object never gets rebuilt within
        # one `run` process.
        # `run_lock` was taken above, before the components were built.
        # MORNING_NOTE: passed only when an account has it on.
        morning = ({"morning_job": lambda: send_morning_notes(components, verbose=True)}
                   if any(account_flag(settings, "morning_note", a)
                          for a in components.accounts) else {})
        try:
            run_daemon(lambda: components.accounts, settings.sentinel_interval_minutes,
                       daily_job=lambda: run_daily_jobs(components, verbose=True),
                       app_state=components.app_state, **morning)
        finally:
            run_lock.release()
        return 0
    if args.command == "strategies":
        return cmd_strategies(settings, store)
    if args.command == "rearm":
        return cmd_rearm(store, args.strategy_id, args.rule_id)
    if args.command == "breaker":
        # Task 8: never in `needs_broker` above (like "strategies"/"rearm",
        # this is read/reset of app_state + the strategy store, no broker
        # involved) -- `broker is not None` only when a broker_factory was
        # injected (tests) or another flag on this same invocation happened
        # to need one; either way `components`/`conn` below is whichever one
        # actually got built a few lines up.
        from allpath_trade.risk.breaker import DrawdownBreaker
        from allpath_trade.store.app_state import AppState

        app_state = components.app_state if broker is not None else AppState(conn)
        breaker = DrawdownBreaker(app_state, store, settings.drawdown_halt_pct,
                                  account)
        return cmd_breaker(breaker, args.action)
    if args.command == "regime":
        from allpath_trade.store.app_state import AppState

        # Like "breaker": no broker needed; `store` is already the selected
        # account's StrategyStore. Use whichever conn/app_state is live.
        if broker is not None:
            regime_conn, regime_state = components.conn, components.app_state
        else:
            regime_conn = conn
            regime_state = AppState(conn)
        return cmd_regime(app_state=regime_state, conn=regime_conn,
                          strategies=store, settings=settings, account=account,
                          action=args.action, regime=args.value, by=args.by,
                          note=args.note)
    if args.command == "reviews":
        if args.reviews_command == "reanalyze":
            return cmd_reviews_reanalyze(queue, sentinel.review_agent,
                                         args.review_id)
        return cmd_reviews(queue, args, store)
    if args.command == "chat":
        from allpath_trade.llm.factory import LLMConfigError, build_llm

        factory = llm_factory or build_llm
        try:
            # TODO: neither call below passes usage_store=components.
            # llm_usage the way cmd_chat's own internal build_llm call does
            # (see that function's `if memory_llm is None` branch) -- this
            # `factory` indirection's signature is `Callable[[Settings,
            # str], LLMClient]` (2 positional args, no usage_store), shared
            # with every test's injected `llm_factory`, so widening it here
            # would mean updating every one of those fakes too. Left
            # unwired for now: `cli chat` calls made through THIS factory
            # simply go unrecorded in the Usage panel/daily-digest cost
            # line (llm/factory.py's `_RecordingClient` is the only thing
            # that ever writes to `LLMUsage`, and nothing here constructs
            # one) -- not a correctness bug, just an undercount for this
            # one entry point.
            llm = factory(settings, "chat")
            # Same factory (real or injected) as the chat-tier client, so a
            # test that scripts one scripts the other: the Compactor's LLM
            # calls stay fully deterministic instead of quietly reaching a
            # real provider the moment compaction triggers.
            memory_llm = factory(settings, "memory")
        except LLMConfigError as exc:
            print(f"LLM not configured: {exc}", file=sys.stderr)
            return 2
        # shadow-dual-active T5: `cmd_chat` reads a flat object's
        # `.conn`/`.data`/`.broker`/`.journal`/`.strategies`/`.queue`/
        # `.executor`/`.memory`/`.consolidator` (account-scoped) AND
        # `.settings`/`.llm_usage` (shared) off the SAME argument -- for
        # paper, `components` already carries all of those (the legacy
        # alias surface, see app.py's `Components` docstring), unchanged
        # from before this task. For shadow, `components.accounts["shadow"]`
        # (`AccountComponents`) has the first group but not `.settings`/
        # `.llm_usage` by design (Task 4: those stay shared, off the parent
        # `Components` only) -- `_cli_chat_bundle` below bridges the two
        # into one object `cmd_chat` can read from either account without
        # `cmd_chat` itself needing to know about accounts at all.
        return cmd_chat(_cli_chat_bundle(components, account), llm,
                        new=args.new, memory_llm=memory_llm, account=account)
    if args.command == "memory":
        if args.memory_command == "show":
            from allpath_trade.memory.store import MemoryStore

            memory = MemoryStore(settings.memory_dir, connect(settings.db_path),
                                 account=account)
            return cmd_memory_show(memory, args.layer, args.key)
        if args.memory_command == "consolidate":
            consolidator = components.accounts[account].consolidator
            if consolidator is None:
                print("LLM not configured: set OPENROUTER_API_KEY "
                      "(or provider key) in .env", file=sys.stderr)
                return 2
            print(consolidator.run_daily())
            return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
