"""Stdlib-only client for the agent-orc local control API."""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_orc.state import daemon_discovery_path, pid_is_alive, read_discovery


class DaemonNotRunning(Exception):
    """No reachable daemon for the target repository (exit code 4)."""


class ApiError(Exception):
    """The daemon answered with a non-2xx HTTP status."""

    def __init__(self, message: str, *, status: int = 500) -> None:
        super().__init__(message)
        self.message = message
        self.status = status


@dataclass
class Discovery:
    host: str
    port: int
    token: str
    pid: int | None
    path: Path
    raw: dict[str, Any]

    @property
    def base_url(self) -> str:
        host = self.host
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        return f"http://{host}:{self.port}"


def _format_host(host: str) -> str:
    if ":" in host and not host.startswith("["):
        return f"[{host}]"
    return host


def load_discovery(config_dir: Path, *, require_live_pid: bool = True) -> Discovery:
    """Read `<config_dir>/daemon.json`; raise DaemonNotRunning when absent/stale."""
    path = daemon_discovery_path(config_dir)
    data = read_discovery(path)
    if data is None:
        raise DaemonNotRunning(f"daemon discovery file not found: {path}")
    host = data.get("host")
    port = data.get("port")
    token = data.get("token")
    if (
        not isinstance(host, str)
        or not host
        or isinstance(port, bool)
        or not isinstance(port, int)
        or not isinstance(token, str)
        or not token
    ):
        raise DaemonNotRunning(f"daemon discovery file is invalid: {path}")
    pid = data.get("pid") if isinstance(data.get("pid"), int) else None
    if require_live_pid and pid is not None and not pid_is_alive(pid):
        raise DaemonNotRunning(f"daemon pid {pid} is not running")
    return Discovery(host=host, port=port, token=token, pid=pid, path=path, raw=data)


def build_url(discovery: Discovery, path: str, query: dict[str, Any] | None = None) -> str:
    url = discovery.base_url + path
    if query:
        cleaned = {
            key: str(value) for key, value in query.items() if value is not None and value != ""
        }
        if cleaned:
            url += "?" + urllib.parse.urlencode(cleaned)
    return url


def _parse_error_body(raw: bytes, fallback: str) -> str:
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return fallback
    if isinstance(parsed, dict) and isinstance(parsed.get("error"), str):
        return parsed["error"]
    return fallback


def request(
    discovery: Discovery,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Perform one authenticated JSON request and return the parsed object."""
    url = build_url(discovery, path, query)
    data = None
    headers = {
        "Authorization": f"Bearer {discovery.token}",
        "Accept": "application/json",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        message = _parse_error_body(raw, exc.reason or f"HTTP {exc.code}")
        raise ApiError(message, status=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DaemonNotRunning(
            f"cannot reach daemon at {discovery.host}:{discovery.port}: {exc}"
        ) from exc
    if not payload:
        return {}
    try:
        parsed = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ApiError("invalid JSON from daemon") from exc
    if not isinstance(parsed, dict):
        raise ApiError("unexpected response from daemon")
    return parsed


def api_request(
    config_dir: Path,
    method: str,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    body: dict[str, Any] | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    discovery = load_discovery(config_dir)
    return request(discovery, method, path, query=query, body=body, timeout=timeout)


def get_health(config_dir: Path, *, timeout: float = 10.0) -> dict[str, Any]:
    return api_request(config_dir, "GET", "/v1/health", timeout=timeout)


def get_slots(
    config_dir: Path,
    *,
    agent: str | None = None,
    state: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    return api_request(
        config_dir,
        "GET",
        "/v1/slots",
        query={"agent": agent, "state": state},
        timeout=timeout,
    )


def get_worktrees(config_dir: Path, *, timeout: float = 10.0) -> dict[str, Any]:
    return api_request(config_dir, "GET", "/v1/worktrees", timeout=timeout)


def get_runs(
    config_dir: Path,
    *,
    agent: str | None = None,
    status: str | None = None,
    issue: str | None = None,
    since: str | None = None,
    limit: int | None = None,
    offset: int | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    return api_request(
        config_dir,
        "GET",
        "/v1/runs",
        query={
            "agent": agent,
            "status": status,
            "issue": issue,
            "since": since,
            "limit": limit,
            "offset": offset,
        },
        timeout=timeout,
    )


def get_run(config_dir: Path, run_id: str, *, timeout: float = 10.0) -> dict[str, Any]:
    return api_request(config_dir, "GET", f"/v1/runs/{run_id}", timeout=timeout)


def get_run_logs(
    config_dir: Path,
    run_id: str,
    *,
    tail: int | None = None,
    offset: int | None = None,
    limit: int | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    return api_request(
        config_dir,
        "GET",
        f"/v1/runs/{run_id}/logs",
        query={"tail": tail, "offset": offset, "limit": limit},
        timeout=timeout,
    )


def get_stats(
    config_dir: Path,
    *,
    agent: str | None = None,
    since: str | None = None,
    timeout: float = 10.0,
) -> dict[str, Any]:
    return api_request(
        config_dir,
        "GET",
        "/v1/stats",
        query={"agent": agent, "since": since},
        timeout=timeout,
    )


def get_config(config_dir: Path, *, timeout: float = 10.0) -> dict[str, Any]:
    return api_request(config_dir, "GET", "/v1/config", timeout=timeout)


def run_housekeeping(config_dir: Path, *, timeout: float = 10.0) -> dict[str, Any]:
    return api_request(config_dir, "POST", "/v1/housekeeping/run", timeout=timeout)


def stream_sse(
    discovery: Discovery,
    path: str,
    *,
    query: dict[str, Any] | None = None,
    timeout: float | None = None,
) -> Iterator[dict[str, Any]]:
    """Yield JSON payloads from a Server-Sent Events endpoint."""
    url = build_url(discovery, path, query)
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {discovery.token}",
            "Accept": "text/event-stream",
        },
        method="GET",
    )
    try:
        response = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raw = exc.read()
        message = _parse_error_body(raw, exc.reason or f"HTTP {exc.code}")
        raise ApiError(message, status=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise DaemonNotRunning(
            f"cannot reach daemon at {discovery.host}:{discovery.port}: {exc}"
        ) from exc
    with response:
        try:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if not data:
                    continue
                try:
                    event = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(event, dict):
                    yield event
        except (TimeoutError, OSError, urllib.error.URLError) as exc:
            raise DaemonNotRunning(f"daemon stream lost: {exc}") from exc


def follow_run_logs(
    config_dir: Path,
    run_id: str,
    *,
    tail: int | None = None,
    offset: int | None = None,
    limit: int | None = None,
) -> Iterator[dict[str, Any]]:
    discovery = load_discovery(config_dir)
    return stream_sse(
        discovery,
        f"/v1/runs/{run_id}/logs",
        query={"follow": "1", "tail": tail, "offset": offset, "limit": limit},
    )


def follow_events(config_dir: Path, *, topics: str | None = None) -> Iterator[dict[str, Any]]:
    discovery = load_discovery(config_dir)
    return stream_sse(discovery, "/v1/events", query={"topics": topics})


def check_health(host: str, port: int, token: str, *, timeout: float = 1.0) -> bool:
    """Return True when GET /v1/health on the given endpoint returns 200."""
    url = f"http://{_format_host(host)}:{port}/v1/health"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return response.status == 200
    except (urllib.error.URLError, TimeoutError, OSError):
        return False
