"""Local authenticated HTTP control API for a running daemon."""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aiohttp import web

from agent_orc import __version__, messaging
from agent_orc.config import AppConfig, app_config_to_dict
from agent_orc.housekeeping import run_housekeeping
from agent_orc.messaging import subscribe_async
from agent_orc.state import (
    SCHEMA_VERSION,
    DaemonState,
    compute_stats,
    iso_utc,
    load_runs_ledger,
    parse_iso_utc,
    parse_since,
    read_log_slice,
    read_log_tail,
    run_matches,
    utc_now,
)
from agent_orc.worktree import inspect_worktrees

logger = logging.getLogger("agent_orc.api")

_TOKEN_HEADER = "Authorization"
_KEEPALIVE_SECONDS = 15.0


class ApiError(Exception):
    """Request error rendered as JSON with the given HTTP status."""

    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class ApiContext:
    """Shared objects the HTTP handlers read from."""

    state: DaemonState
    config: AppConfig
    token: str
    repo_root: Path
    logs_dir: Path
    worktrees_dir: Path
    host: str = "127.0.0.1"
    port: int = 0
    started_at: str = field(default_factory=iso_utc)
    manager: Any | None = None
    server: Any | None = None
    version: str = __version__


@dataclass
class ControlServer:
    runner: web.AppRunner
    site: web.TCPSite
    context: ApiContext
    host: str
    port: int

    async def stop(self) -> None:
        await self.runner.cleanup()


def _ok(**payload: Any) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "ok": True, **payload}


def _error_body(message: str) -> dict[str, Any]:
    return {"schema_version": SCHEMA_VERSION, "ok": False, "error": message}


def _error(message: str, *, status: int) -> web.Response:
    return web.json_response(_error_body(message), status=status)


def _ctx(request: web.Request) -> ApiContext:
    context = request.app["context"]
    assert isinstance(context, ApiContext)
    return context


def _truthy(value: str | None) -> bool:
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


@web.middleware
async def _error_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    try:
        return await handler(request)
    except ApiError as exc:
        return _error(exc.message, status=exc.status)
    except web.HTTPException:
        raise
    except Exception:
        logger.exception("control API error on %s %s", request.method, request.path)
        return _error("internal server error", status=500)


@web.middleware
async def _auth_middleware(request: web.Request, handler: Any) -> web.StreamResponse:
    if not request.path.startswith("/v1/"):
        return await handler(request)
    context = _ctx(request)
    expected = f"Bearer {context.token}"
    provided = request.headers.get(_TOKEN_HEADER, "")
    if not provided or not hmac.compare_digest(provided, expected):
        return _error("unauthorized", status=401)
    return await handler(request)


def _int_query(request: web.Request, name: str, default: int) -> int:
    raw = request.query.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        raise ApiError(f"{name} must be an integer") from None
    if value < 0:
        raise ApiError(f"{name} must be >= 0")
    return value


def _since_query(request: web.Request) -> Any:
    raw = request.query.get("since")
    if not raw:
        return None
    try:
        return parse_since(raw)
    except ValueError as exc:
        raise ApiError(str(exc)) from None


def _merged_runs(
    state: DaemonState,
    logs_dir: Path,
    *,
    agent: str | None = None,
    status: str | None = None,
    issue: str | None = None,
    since: Any = None,
) -> list[dict[str, Any]]:
    active_rows = [
        record.to_dict()
        for record in state.active_runs.values()
        if run_matches(record.to_dict(), agent=agent, status=status, issue=issue, since=since)
    ]
    active_ids = set(state.active_runs)
    disk_rows = [
        row
        for row in load_runs_ledger(logs_dir, agent=agent, status=status, issue=issue, since=since)
        if str(row.get("run_id") or "") not in active_ids
    ]
    combined = active_rows + disk_rows
    combined.sort(
        key=lambda row: (str(row.get("started_at") or ""), str(row.get("run_id") or "")),
        reverse=True,
    )
    return combined


def _find_run(context: ApiContext, run_id: str) -> dict[str, Any] | None:
    active = context.state.active_runs.get(run_id)
    if active is not None:
        return active.to_dict()
    for row in load_runs_ledger(context.logs_dir):
        if str(row.get("run_id")) == run_id:
            return row
    return None


async def handle_health(request: web.Request) -> web.Response:
    context = _ctx(request)
    state = context.state
    slots = list(state.slots.values())
    counts: dict[str, int] = {}
    for slot in slots:
        counts[slot.state] = counts.get(slot.state, 0) + 1
    started = parse_iso_utc(context.started_at)
    uptime = max(0.0, (utc_now() - started).total_seconds()) if started else 0.0
    paused = bool(getattr(context.manager, "daemon_paused", state.daemon_paused))
    return web.json_response(
        _ok(
            status="ok",
            pid=os.getpid(),
            version=context.version,
            host=context.host,
            port=context.port,
            repo_root=str(context.repo_root),
            config_dir=str(context.config.config_dir),
            logs_dir=str(context.logs_dir),
            started_at=context.started_at,
            uptime_seconds=round(uptime, 3),
            slots_total=len(slots),
            slots_by_state=counts,
            active_runs=[record.to_dict() for record in state.active_runs.values()],
            daemon_paused=paused,
            last_housekeeping=state.last_housekeeping,
        )
    )


async def handle_slots(request: web.Request) -> web.Response:
    context = _ctx(request)
    agent = request.query.get("agent") or None
    state_filter = request.query.get("state") or None
    slots = [slot.to_dict() for slot in context.state.slots.values()]
    if agent:
        slots = [slot for slot in slots if slot["agent"] == agent]
    if state_filter:
        slots = [slot for slot in slots if slot["state"] == state_filter]
    slots.sort(key=lambda slot: slot["slot_id"])
    return web.json_response(_ok(slots=slots, total=len(slots)))


async def handle_worktrees(request: web.Request) -> web.Response:
    context = _ctx(request)
    infos = await asyncio.to_thread(
        inspect_worktrees,
        context.worktrees_dir,
        context.repo_root,
        active_paths=context.state.active_worktree_paths(),
        ignore_patterns=tuple(context.config.orchestrator.preserve_ignore_patterns),
    )
    return web.json_response(_ok(worktrees=[info.to_dict() for info in infos], total=len(infos)))


async def handle_runs(request: web.Request) -> web.Response:
    context = _ctx(request)
    agent = request.query.get("agent") or None
    status = request.query.get("status") or None
    issue = request.query.get("issue") or None
    since = _since_query(request)
    limit = _int_query(request, "limit", 50)
    offset = _int_query(request, "offset", 0)
    rows = _merged_runs(
        context.state,
        context.logs_dir,
        agent=agent,
        status=status,
        issue=issue,
        since=since,
    )
    total = len(rows)
    page = rows[offset : offset + limit] if offset < total else []
    return web.json_response(_ok(runs=page, total=total, limit=limit, offset=offset))


async def handle_run_detail(request: web.Request) -> web.Response:
    context = _ctx(request)
    run_id = request.match_info["run_id"]
    record = _find_run(context, run_id)
    if record is None:
        raise ApiError(f"unknown run: {run_id}", status=404)
    return web.json_response(_ok(run=record))


def _resolve_run_log(context: ApiContext, run_id: str) -> tuple[dict[str, Any], Path]:
    record = _find_run(context, run_id)
    if record is None:
        raise ApiError(f"unknown run: {run_id}", status=404)
    log_raw = record.get("log_path")
    if not isinstance(log_raw, str) or not log_raw:
        raise ApiError(f"run has no log file: {run_id}", status=404)
    try:
        resolved = Path(log_raw).resolve()
    except OSError:
        raise ApiError("invalid log path", status=400) from None
    if not resolved.is_relative_to(context.logs_dir.resolve()):
        raise ApiError("log path is outside the logs directory", status=403)
    if not resolved.is_file():
        raise ApiError(f"log file not found: {run_id}", status=404)
    return record, resolved


def _read_follow_chunk(path: Path, offset: int, limit: int = 65536) -> tuple[bytes, int]:
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            effective = offset if offset <= size else 0
            fh.seek(effective)
            data = fh.read(limit)
            return data, effective + len(data)
    except OSError:
        return b"", offset


async def _log_follow_events(
    context: ApiContext,
    run_id: str,
    log_path: Path,
    request: web.Request,
) -> Any:
    raw_offset = request.query.get("offset")
    if raw_offset not in (None, ""):
        offset = _int_query(request, "offset", 0)
    else:
        tail = _int_query(request, "tail", 200)
        content, offset = await asyncio.to_thread(read_log_tail, log_path, tail)
        if content:
            yield _ok(run_id=run_id, offset=offset, content=content)
            offset += len(content.encode("utf-8"))
    last_keepalive = time.monotonic()
    while True:
        data, next_offset = await asyncio.to_thread(_read_follow_chunk, log_path, offset)
        if data:
            yield _ok(
                run_id=run_id,
                offset=offset,
                content=data.decode("utf-8", errors="replace"),
            )
            offset = next_offset
            last_keepalive = time.monotonic()
            continue
        offset = next_offset
        if run_id not in context.state.active_runs:
            break
        if time.monotonic() - last_keepalive >= _KEEPALIVE_SECONDS:
            yield None
            last_keepalive = time.monotonic()
        await asyncio.sleep(0.2)


async def _stream_events(request: web.Request, events: Any) -> web.StreamResponse:
    response = web.StreamResponse(
        status=200,
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
    await response.prepare(request)
    try:
        async for payload in events:
            if payload is None:
                await response.write(b": keepalive\n\n")
                continue
            data = json.dumps(payload, ensure_ascii=False, default=str)
            await response.write(f"data: {data}\n\n".encode())
    except (ConnectionResetError, asyncio.CancelledError):
        return response
    try:
        await response.write_eof()
    except (ConnectionResetError, asyncio.CancelledError):
        return response
    return response


async def handle_run_logs(request: web.Request) -> web.StreamResponse:
    context = _ctx(request)
    run_id = request.match_info["run_id"]
    _, log_path = _resolve_run_log(context, run_id)
    if _truthy(request.query.get("follow")):
        return await _stream_events(request, _log_follow_events(context, run_id, log_path, request))
    limit = _int_query(request, "limit", 65536)
    try:
        total_bytes = log_path.stat().st_size
    except OSError:
        raise ApiError(f"log file not found: {run_id}", status=404) from None
    offset_raw = request.query.get("offset")
    if offset_raw not in (None, ""):
        offset = _int_query(request, "offset", 0)
        data, actual_offset = await asyncio.to_thread(read_log_slice, log_path, offset, limit)
        content = data.decode("utf-8", errors="replace")
        return web.json_response(
            _ok(
                run_id=run_id,
                content=content,
                offset=actual_offset,
                length=len(data),
                total_bytes=total_bytes,
                lines=content.count("\n"),
                truncated=False,
            )
        )
    tail = _int_query(request, "tail", 200)
    content, start_offset = await asyncio.to_thread(read_log_tail, log_path, tail)
    return web.json_response(
        _ok(
            run_id=run_id,
            content=content,
            offset=start_offset,
            length=len(content.encode("utf-8")),
            total_bytes=total_bytes,
            lines=content.count("\n"),
            truncated=start_offset > 0,
        )
    )


async def handle_stats(request: web.Request) -> web.Response:
    context = _ctx(request)
    agent = request.query.get("agent") or None
    since = _since_query(request)
    stats = await asyncio.to_thread(compute_stats, context.logs_dir, agent=agent, since=since)
    return web.json_response(_ok(stats=stats))


async def _event_events(topics: list[str] | None) -> Any:
    async with subscribe_async(topics) as subscription:
        while True:
            try:
                event = await asyncio.wait_for(subscription.queue.get(), timeout=_KEEPALIVE_SECONDS)
            except TimeoutError:
                yield None
                continue
            yield _ok(**event)


async def handle_events(request: web.Request) -> web.StreamResponse:
    topics_raw = request.query.get("topics")
    topics = (
        [part.strip() for part in topics_raw.split(",") if part.strip()] if topics_raw else None
    )
    return await _stream_events(request, _event_events(topics))


async def handle_config(request: web.Request) -> web.Response:
    context = _ctx(request)
    overrides = (
        dict(getattr(context.manager, "ephemeral_overrides", {}) or {})
        if context.manager is not None
        else {}
    )
    return web.json_response(_ok(config=app_config_to_dict(context.config), overrides=overrides))


async def handle_housekeeping(request: web.Request) -> web.Response:
    context = _ctx(request)
    report = await asyncio.to_thread(
        run_housekeeping,
        context.logs_dir,
        retention_days=context.config.orchestrator.log_retention_days,
        active_log_paths=context.state.active_log_paths(),
        active_run_ids=set(context.state.active_runs),
    )
    context.state.last_housekeeping = report.ran_at
    messaging.publish("housekeeping.done", report.to_dict())
    return web.json_response(_ok(report=report.to_dict()))


def create_app(context: ApiContext) -> web.Application:
    app = web.Application(middlewares=[_error_middleware, _auth_middleware])
    app["context"] = context
    app.router.add_get("/v1/health", handle_health)
    app.router.add_get("/v1/slots", handle_slots)
    app.router.add_get("/v1/worktrees", handle_worktrees)
    app.router.add_get("/v1/runs", handle_runs)
    app.router.add_get("/v1/runs/{run_id}", handle_run_detail)
    app.router.add_get("/v1/runs/{run_id}/logs", handle_run_logs)
    app.router.add_get("/v1/stats", handle_stats)
    app.router.add_get("/v1/events", handle_events)
    app.router.add_get("/v1/config", handle_config)
    app.router.add_post("/v1/housekeeping/run", handle_housekeeping)
    return app


def _site_port(site: web.TCPSite, fallback: int) -> int:
    server = getattr(site, "_server", None)
    sockets = getattr(server, "sockets", None)
    if sockets:
        try:
            return int(sockets[0].getsockname()[1])
        except OSError:
            return fallback
    return fallback


async def start_control_server(context: ApiContext) -> ControlServer:
    """Start the local API on the configured loopback host and port."""
    app = create_app(context)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, context.host, context.port)
    await site.start()
    port = _site_port(site, context.port)
    context.port = port
    server = ControlServer(
        runner=runner,
        site=site,
        context=context,
        host=context.host,
        port=port,
    )
    context.server = server
    return server
