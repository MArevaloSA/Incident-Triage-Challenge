"""Ingest: load, validate and parse alerts.jsonl, plus shared models and helpers.

Pure and deterministic. Imports only the standard library and reads no
environment variables directly (the environment is passed in).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ALERTS_PATH = "data/alerts.jsonl"
ALERTS_ENV_VAR = "INCIDENT_TRIAGE_ALERTS"

SEVERITIES = frozenset({"critical", "error", "warning", "info", "ok"})

# Second precision, `T` separator, then `Z` or a signed `HH:MM` offset.
# ASCII digits only; matched with re.fullmatch (no `$` anchor, which would
# accept a trailing newline). Hour is 00-23: fromisoformat would turn hour 24
# into the next day.
_TIMESTAMP_RE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T([01][0-9]|2[0-3]):[0-9]{2}:[0-9]{2}"
    r"(Z|[+-][0-9]{2}:[0-9]{2})"
)

_REQUIRED_FIELDS = ("timestamp", "service", "host", "check", "severity", "message")
_NON_EMPTY_FIELDS = ("service", "host", "check")


@dataclass(frozen=True)
class Alert:
    """A validated alert. `timestamp` is a timezone-aware UTC datetime."""

    timestamp: datetime
    service: str
    host: str
    check: str
    severity: str
    message: str

    @property
    def key(self) -> tuple[str, str, str]:
        return (self.service, self.host, self.check)

    @property
    def is_open(self) -> bool:
        return self.severity != "ok"


@dataclass(frozen=True)
class UniqueAlert:
    """An alert after exact deduplication, with the number of identical lines."""

    alert: Alert
    count: int


@dataclass(frozen=True)
class IngestResult:
    alerts: list[Alert]
    rejected: int


def _parse_timestamp(raw: str) -> datetime | None:
    """Parse a strict `YYYY-MM-DDTHH:MM:SS(Z|+HH:MM)` string to aware UTC.

    Returns None when the value is not in that exact form or is out of range.
    """
    if _TIMESTAMP_RE.fullmatch(raw) is None:
        return None
    # fromisoformat accepts offset minutes above 59 (e.g. +02:60), so check them.
    if raw[-1] != "Z" and int(raw[-2:]) > 59:
        return None
    try:
        parsed = datetime.fromisoformat(raw)
        if parsed.tzinfo is None:
            return None
        return parsed.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        return None


def _parse_line(text: str) -> Alert | None:
    """Return the Alert for one non-blank line, or None when it is invalid."""
    try:
        data = json.loads(text)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict):
        return None
    for name in _REQUIRED_FIELDS:
        if not isinstance(data.get(name), str):
            return None
        # A JSON escape such as \ud800 decodes to a lone surrogate, which cannot
        # be encoded to UTF-8 later (output would raise), so treat it as invalid.
        try:
            data[name].encode("utf-8")
        except UnicodeEncodeError:
            return None
    for name in _NON_EMPTY_FIELDS:
        if data[name] == "":
            return None
    if data["severity"] not in SEVERITIES:
        return None
    timestamp = _parse_timestamp(data["timestamp"])
    if timestamp is None:
        return None
    return Alert(
        timestamp=timestamp,
        service=data["service"],
        host=data["host"],
        check=data["check"],
        severity=data["severity"],
        message=data["message"],
    )


def load_alerts(path: str | Path) -> IngestResult:
    """Load alerts from a JSONL file.

    Blank lines are ignored and not counted. Invalid lines are counted in
    `rejected`, never raised. Alerts are stably sorted by timestamp, so ties
    keep file order. A missing file raises FileNotFoundError.
    """
    alerts: list[Alert] = []
    rejected = 0
    with open(path, "rb") as handle:
        for raw_line in handle:
            try:
                text = raw_line.decode("utf-8")
            except UnicodeDecodeError:
                if raw_line.strip() == b"":
                    continue
                rejected += 1
                continue
            if text.strip() == "":
                continue
            alert = _parse_line(text)
            if alert is None:
                rejected += 1
            else:
                alerts.append(alert)
    alerts.sort(key=lambda a: a.timestamp)
    return IngestResult(alerts=alerts, rejected=rejected)


def format_ts(dt: datetime) -> str:
    """Format an aware datetime as `YYYY-MM-DDTHH:MM:SSZ` (UTC)."""
    if dt.tzinfo is None:
        raise ValueError("format_ts requires a timezone-aware datetime")
    u = dt.astimezone(timezone.utc)
    return (
        f"{u.year:04d}-{u.month:02d}-{u.day:02d}"
        f"T{u.hour:02d}:{u.minute:02d}:{u.second:02d}Z"
    )


def plural(n: int, word: str) -> str:
    """`1 host` / `3 hosts`: singular only when n is exactly 1."""
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def resolve_alerts_path(cli_value: str | None, env: Mapping[str, str]) -> Path:
    """Pick the alerts file: `--file` > INCIDENT_TRIAGE_ALERTS > data/alerts.jsonl.

    Pure: the environment mapping is passed in. Empty values count as unset.
    """
    if cli_value:
        return Path(cli_value)
    from_env = env.get(ALERTS_ENV_VAR)
    if from_env:
        return Path(from_env)
    return Path(DEFAULT_ALERTS_PATH)
