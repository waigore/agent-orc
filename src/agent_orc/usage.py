"""Normalize provider usage estimates and append complete sessions to a JSONL ledger."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

USAGE_LEDGER_NAME = "usage.jsonl"

logger = logging.getLogger("agent_orc.usage")


@dataclass
class RunUsage:
    """Normalized per-session usage estimate. Absent fields stay unset (not zero-filled)."""

    provider: str | None = None
    model: str | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None
    total_tokens: int | None = None
    cost_usd: float | None = None
    num_turns: int | None = None
    api_calls: int | None = None
    session_id: str | None = None
    incomplete: bool = False
    extra: dict[str, Any] = field(default_factory=dict)

    def has_usable_tokens(self) -> bool:
        if self.incomplete:
            return False
        if self.total_tokens is not None and self.total_tokens > 0:
            return True
        parts = [self.input_tokens, self.output_tokens, self.reasoning_tokens]
        known = [p for p in parts if p is not None]
        return bool(known) and sum(known) > 0

    def to_ledger_fields(self) -> dict[str, Any]:
        """Sparse dict for JSONL: omit None token/cost fields; never invent zeros."""
        out: dict[str, Any] = {}
        for key in (
            "provider",
            "model",
            "input_tokens",
            "output_tokens",
            "cache_read_tokens",
            "cache_write_tokens",
            "reasoning_tokens",
            "total_tokens",
            "cost_usd",
            "num_turns",
            "api_calls",
            "session_id",
        ):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        return out


def usage_ledger_path(logs_dir: Path) -> Path:
    return Path(logs_dir) / USAGE_LEDGER_NAME


def append_usage(logs_dir: Path, row: dict[str, Any]) -> Path:
    """Append one JSON object + newline to ``{logs_dir}/usage.jsonl``."""
    path = usage_ledger_path(logs_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    return path


def build_ledger_row(
    usage: RunUsage,
    *,
    agent: str,
    parallel_id: int,
    issue: str,
    log: str,
    provider_name: str | None = None,
) -> dict[str, Any]:
    row = usage.to_ledger_fields()
    if provider_name and "provider" not in row:
        row["provider"] = provider_name
    row.update(
        {
            "ts": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ"),
            "agent": agent,
            "parallel_id": parallel_id,
            "issue": issue,
            "log": log,
        }
    )
    return row


def _as_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _as_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _load_json_object(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        # Trailing noise or multiple objects: try last JSON object in the blob.
        decoder = json.JSONDecoder()
        last: dict[str, Any] | None = None
        idx = 0
        while idx < len(text):
            while idx < len(text) and text[idx].isspace():
                idx += 1
            if idx >= len(text):
                break
            try:
                obj, end = decoder.raw_decode(text, idx)
            except json.JSONDecodeError:
                idx += 1
                continue
            if isinstance(obj, dict):
                last = obj
            idx = end
        data = last
    if not isinstance(data, dict):
        return None
    return data


def parse_grok_stdout(text: str) -> RunUsage | None:
    """Parse grok/cursor-agent ``--output-format json`` result (or NDJSON terminal object)."""
    data = _load_json_object(text)
    if data is None:
        # NDJSON: prefer last type=end / type=result / plain result object with usage.
        last_usage: dict[str, Any] | None = None
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(obj, dict):
                continue
            typ = obj.get("type")
            if typ in {"end", "result"} or "usage" in obj:
                last_usage = obj
        data = last_usage
    if data is None:
        return None
    if data.get("usage_is_incomplete") is True:
        return RunUsage(incomplete=True)
    usage_block = data.get("usage")
    if not isinstance(usage_block, dict):
        return None
    model = None
    model_usage = data.get("modelUsage")
    if isinstance(model_usage, dict) and model_usage:
        model = next(iter(model_usage.keys()))
    cost = None
    if data.get("cost_is_partial") is not True:
        cost = _as_float(data.get("total_cost_usd"))
    return RunUsage(
        provider="grok",
        model=model if isinstance(model, str) else None,
        input_tokens=_as_int(
            usage_block.get("input_tokens", usage_block.get("inputTokens"))
        ),
        output_tokens=_as_int(
            usage_block.get("output_tokens", usage_block.get("outputTokens"))
        ),
        cache_read_tokens=_as_int(
            usage_block.get(
                "cache_read_input_tokens",
                usage_block.get("cacheReadTokens", usage_block.get("cache_read_tokens")),
            )
        ),
        cache_write_tokens=_as_int(
            usage_block.get(
                "cache_creation_input_tokens",
                usage_block.get("cacheWriteTokens", usage_block.get("cache_write_tokens")),
            )
        ),
        reasoning_tokens=_as_int(
            usage_block.get("reasoning_tokens", usage_block.get("reasoningTokens"))
        ),
        total_tokens=_as_int(
            usage_block.get("total_tokens", usage_block.get("totalTokens"))
        ),
        cost_usd=cost,
        num_turns=_as_int(data.get("num_turns", data.get("numTurns"))),
        session_id=_as_str(data.get("sessionId", data.get("session_id"))),
    )


def parse_hermes_usage_file(path: Path) -> RunUsage | None:
    """Parse Hermes ``--usage-file`` JSON."""
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    status_flags = {
        str(data.get("status", "")).lower(),
        str(data.get("turn_exit_reason", "")).lower(),
    }
    if data.get("interrupted") is True or data.get("failed") is True:
        return RunUsage(incomplete=True)
    if "interrupted" in status_flags or "partial" in status_flags:
        return RunUsage(incomplete=True)
    total = _as_int(data.get("total_including_auxiliary"))
    if total is None:
        total = _as_int(data.get("total_tokens"))
    return RunUsage(
        provider=_as_str(data.get("provider")) or "hermes",
        model=_as_str(data.get("model")),
        input_tokens=_as_int(data.get("input_tokens")),
        output_tokens=_as_int(data.get("output_tokens")),
        cache_read_tokens=_as_int(data.get("cache_read_tokens")),
        cache_write_tokens=_as_int(data.get("cache_write_tokens")),
        reasoning_tokens=_as_int(data.get("reasoning_tokens")),
        total_tokens=total,
        cost_usd=_as_float(data.get("estimated_cost_usd")),
        api_calls=_as_int(data.get("api_calls")),
        session_id=_as_str(data.get("session_id")),
    )


def parse_opencode_export(data: dict[str, Any]) -> RunUsage | None:
    """Parse ``opencode session export`` JSON (``info.tokens`` / ``info.cost``)."""
    info = data.get("info")
    if not isinstance(info, dict):
        info = data
    tokens = info.get("tokens")
    if not isinstance(tokens, dict):
        return None
    cache = tokens.get("cache")
    cache_read = None
    cache_write = None
    if isinstance(cache, dict):
        cache_read = _as_int(cache.get("read"))
        cache_write = _as_int(cache.get("write"))
    else:
        cache_read = _as_int(tokens.get("cache_read"))
        cache_write = _as_int(tokens.get("cache_write"))
    model = info.get("model")
    if isinstance(model, dict):
        provider_id = model.get("providerID") or model.get("provider")
        model_id = model.get("modelID") or model.get("model")
        model_str = (
            f"{provider_id}/{model_id}"
            if provider_id and model_id
            else _as_str(model_id) or _as_str(provider_id)
        )
    else:
        model_str = _as_str(model)
    input_tokens = _as_int(tokens.get("input"))
    output_tokens = _as_int(tokens.get("output"))
    reasoning_tokens = _as_int(tokens.get("reasoning"))
    known = [v for v in (input_tokens, output_tokens, reasoning_tokens) if v is not None]
    total = sum(known) if known else None
    return RunUsage(
        provider="opencode",
        model=model_str,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cache_read_tokens=cache_read,
        cache_write_tokens=cache_write,
        reasoning_tokens=reasoning_tokens,
        total_tokens=total,
        cost_usd=_as_float(info.get("cost")),
        session_id=_as_str(info.get("id") or data.get("id")),
    )


def _as_str(value: Any) -> str | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, str):
        return value or None
    return str(value)


def record_complete_usage(
    logs_dir: Path,
    usage: RunUsage | None,
    *,
    agent: str,
    parallel_id: int,
    issue: str,
    log: str,
    provider_name: str | None = None,
) -> dict[str, Any] | None:
    """
    Append a ledger row when usage is usable; return the row or None.

    Incomplete / empty usage is treated as overhead (no row).
    """
    if usage is None or not usage.has_usable_tokens():
        return None
    row = build_ledger_row(
        usage,
        agent=agent,
        parallel_id=parallel_id,
        issue=issue,
        log=log,
        provider_name=provider_name,
    )
    append_usage(logs_dir, row)
    logger.info(
        "usage agent=%s provider=%s in=%s out=%s total=%s cost=%s",
        agent,
        row.get("provider"),
        row.get("input_tokens"),
        row.get("output_tokens"),
        row.get("total_tokens"),
        row.get("cost_usd"),
    )
    return row
