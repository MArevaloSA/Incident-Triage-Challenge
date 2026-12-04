#!/usr/bin/env python3
"""Synthetic alert generator (REQ-09). Standard library only.

Writes `data/alerts.jsonl` in the input schema: one JSON object per line with
`timestamp` (ISO-8601 UTC, `Z`, second precision), `service`, `host`, `check`,
`severity` (`critical|error|warning|info|ok`) and `message`.

Run from the repo root:

    python data/generate_alerts.py [--seed 42] [--output data/alerts.jsonl]

The output is reproducible: a fixed base time (no wall clock), a seeded
`random.Random`, only integer draws (`randrange`/`choice`), no set iteration,
sorted keys and `\\n` line endings. The committed file is seed 42.

The file is built in two layers. First the required patterns are injected
deliberately at fixed times (see the `pattern_*` functions). Then random
background noise is added around them. Isolated low-severity lines are added
last, by rejection sampling, so they stay isolated by construction.
"""

from __future__ import annotations

import argparse
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

DEFAULT_SEED = 42
DEFAULT_OUTPUT = Path(__file__).resolve().parent / "alerts.jsonl"

# Fixed base time: never the wall clock.
BASE_TIME = datetime(2026, 11, 30, 8, 0, 0, tzinfo=timezone.utc)
SPAN_MINUTES = 300  # background noise starts within 08:00 .. 13:00

BACKGROUND_CLUSTERS = 60
ISOLATED_LINES = 8
# The grouping gap is 10 minutes (joins at <= 10). Isolated lines keep 15.
ISOLATION_GAP_S = 15 * 60

MIN = 60

SERVICES: dict[str, dict[str, list[str]]] = {
    "web": {
        "hosts": ["web-01", "web-02", "web-03", "web-04", "web-05", "web-06"],
        "checks": ["http_5xx_rate", "latency_p99", "cpu_usage", "disk_usage"],
    },
    "api": {
        "hosts": ["api-01", "api-02", "api-03", "api-04"],
        "checks": ["http_5xx_rate", "latency_p99", "cpu_usage", "memory_usage"],
    },
    "payments": {
        "hosts": ["payments-01", "payments-02", "payments-03", "payments-04"],
        "checks": ["http_5xx_rate", "latency_p99", "queue_depth"],
    },
    "db": {
        "hosts": ["db-01", "db-02", "db-03"],
        "checks": ["replication_lag", "connections", "disk_usage"],
    },
    "auth": {
        "hosts": ["auth-01", "auth-02", "auth-03"],
        "checks": ["login_failures", "latency_p99", "cpu_usage"],
    },
    "cache": {
        "hosts": ["cache-01", "cache-02", "cache-03"],
        "checks": ["memory_usage", "evictions", "hit_ratio"],
    },
    "search": {
        "hosts": ["search-01", "search-02", "search-03"],
        "checks": ["disk_usage", "index_lag", "heap_usage"],
    },
    "queue": {
        "hosts": ["queue-01", "queue-02", "queue-03"],
        "checks": ["consumer_lag", "queue_depth", "disk_usage"],
    },
}

# One message template per check; `{v}` is a random reading.
CHECK_TEXT = {
    "http_5xx_rate": "HTTP 5xx rate at {v}% over the last 5 minutes",
    "latency_p99": "p99 latency at {v}0 ms",
    "cpu_usage": "CPU usage at {v}%",
    "memory_usage": "Memory usage at {v}%",
    "disk_usage": "Disk usage at {v}% on /var",
    "queue_depth": "Queue depth at {v}00 messages",
    "replication_lag": "Replication lag at {v} s",
    "connections": "Connection pool at {v}% of max",
    "login_failures": "Login failures at {v} per minute",
    "evictions": "Cache evictions at {v}0 per second",
    "hit_ratio": "Cache hit ratio dropped to {v}%",
    "index_lag": "Search index lag at {v} s",
    "heap_usage": "JVM heap usage at {v}%",
    "consumer_lag": "Consumer lag at {v}00 messages",
}

# Keys used by deliberate patterns whose exact event sequence must not be
# disturbed by background noise (flapping cycles, orphan recoveries).
RESERVED_KEYS = {
    ("db", "db-02", "replication_lag"),
    ("cache", "cache-01", "memory_usage"),
    ("search", "search-02", "index_lag"),
    ("queue", "queue-03", "queue_depth"),
}


class Builder:
    """Collects alert rows; every time is an integer second offset from BASE_TIME."""

    def __init__(self, seed: int) -> None:
        self.rng = random.Random(seed)
        self.rows: list[dict[str, str]] = []
        self.offsets: list[tuple[str, int]] = []  # (service, offset) of every row

    def message(self, check: str, severity: str) -> str:
        if severity == "ok":
            return f"{check} back to normal"
        return CHECK_TEXT[check].format(v=self.rng.randrange(60, 100))

    def add(
        self,
        offset: int,
        service: str,
        host: str,
        check: str,
        severity: str,
        times: int = 1,
    ) -> None:
        """Add one line, repeated `times` (exact duplicates share one message)."""
        stamp = BASE_TIME + timedelta(seconds=offset)
        row = {
            "timestamp": stamp.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "service": service,
            "host": host,
            "check": check,
            "severity": severity,
            "message": self.message(check, severity),
        }
        for _ in range(times):
            self.rows.append(dict(row))
            self.offsets.append((service, offset))

    def random_key(self, service: str | None = None) -> tuple[str, str, str]:
        """A random alert key that no deliberate pattern reserved."""
        while True:
            name = service or self.rng.choice(list(SERVICES))
            spec = SERVICES[name]
            key = (name, self.rng.choice(spec["hosts"]), self.rng.choice(spec["checks"]))
            if key not in RESERVED_KEYS:
                return key


def pattern_payments_outage(b: Builder) -> None:
    """SEV1: critical burst on 3 hosts within 5 min, one line x4 (duplicates),
    a related check, recovered (resolved)."""
    t0 = 75 * MIN + 10  # 09:15:10
    hosts = SERVICES["payments"]["hosts"]
    b.add(t0, "payments", hosts[0], "http_5xx_rate", "critical", times=4)
    b.add(t0 + 70, "payments", hosts[1], "http_5xx_rate", "critical")
    b.add(t0 + 190, "payments", hosts[2], "http_5xx_rate", "critical")
    b.add(t0 + 4 * MIN, "payments", hosts[0], "latency_p99", "error")
    # Recoveries chain within 10 min of the last event, so the incident resolves.
    b.add(t0 + 10 * MIN, "payments", hosts[0], "http_5xx_rate", "ok")
    b.add(t0 + 12 * MIN, "payments", hosts[1], "http_5xx_rate", "ok")
    b.add(t0 + 14 * MIN, "payments", hosts[2], "http_5xx_rate", "ok")
    b.add(t0 + 15 * MIN, "payments", hosts[0], "latency_p99", "ok")


def pattern_web_storm(b: Builder) -> None:
    """The dense period: 30 minutes, 4 alerts a minute on 6 web hosts (SEV1, open)."""
    t0 = 150 * MIN  # 10:30
    hosts = SERVICES["web"]["hosts"]
    for i in range(3):  # critical on 3 hosts in the first 3 minutes
        b.add(t0 + i * MIN + 5, "web", hosts[i], "http_5xx_rate", "critical")
    pool = [
        ("http_5xx_rate", "critical"),
        ("http_5xx_rate", "error"),
        ("latency_p99", "error"),
        ("latency_p99", "warning"),
        ("cpu_usage", "warning"),
        ("cpu_usage", "error"),
    ]
    for minute in range(30):
        for _ in range(4):
            check, severity = b.rng.choice(pool)
            host = b.rng.choice(hosts)
            b.add(t0 + minute * MIN + b.rng.randrange(MIN), "web", host, check, severity)
    # Only two hosts recover, so the incident stays open.
    b.add(t0 + 32 * MIN, "web", hosts[0], "http_5xx_rate", "ok")
    b.add(t0 + 33 * MIN, "web", hosts[1], "http_5xx_rate", "ok")


def pattern_api_related_checks(b: Builder) -> None:
    """SEV3: related checks of one service within 10 min, then resolved."""
    t0 = 45 * MIN + 20  # 08:45:20
    b.add(t0, "api", "api-01", "latency_p99", "warning")
    b.add(t0 + 3 * MIN, "api", "api-01", "http_5xx_rate", "error")
    b.add(t0 + 5 * MIN, "api", "api-02", "cpu_usage", "warning")
    b.add(t0 + 13 * MIN, "api", "api-01", "latency_p99", "ok")
    b.add(t0 + 14 * MIN, "api", "api-01", "http_5xx_rate", "ok")
    b.add(t0 + 15 * MIN, "api", "api-02", "cpu_usage", "ok")


def pattern_flapping(b: Builder) -> None:
    """Two flapping keys: 4 cycles ending resolved (SEV4), and 3 cycles plus a
    final open event (SEV3, open)."""
    t0 = 110 * MIN + 30  # 09:50:30
    for i in range(4):
        b.add(t0 + i * 5 * MIN, "db", "db-02", "replication_lag", "warning")
        b.add(t0 + i * 5 * MIN + 150, "db", "db-02", "replication_lag", "ok")
    t1 = 180 * MIN + 15  # 11:00:15
    for i in range(3):
        b.add(t1 + i * 4 * MIN, "cache", "cache-01", "memory_usage", "error")
        b.add(t1 + i * 4 * MIN + 2 * MIN, "cache", "cache-01", "memory_usage", "ok")
    b.add(t1 + 12 * MIN, "cache", "cache-01", "memory_usage", "error")


def pattern_queue_backlog(b: Builder) -> None:
    """SEV2 (error on 3 hosts, open) with an orphan recovery inside its window."""
    t0 = 120 * MIN + 40  # 10:00:40
    for i, host in enumerate(SERVICES["queue"]["hosts"]):
        b.add(t0 + i * 95, "queue", host, "consumer_lag", "error")
    # queue-03/queue_depth was never open: the ok is discarded as an orphan.
    b.add(t0 + 4 * MIN, "queue", "queue-03", "queue_depth", "ok")


def pattern_early_orphan(b: Builder) -> None:
    """An orphan ok at the very start. Its key opens only much later (so the ok
    still has no earlier non-ok line)."""
    b.add(3 * MIN + 12, "search", "search-02", "index_lag", "ok")
    b.add(220 * MIN + 5, "search", "search-02", "index_lag", "warning")


def pattern_misc_incidents(b: Builder) -> None:
    """SEV2 (critical on 2 hosts, open) and SEV3 (warning on 3 hosts, open)."""
    t0 = 200 * MIN + 30  # 11:20:30
    b.add(t0, "auth", "auth-01", "login_failures", "critical")
    b.add(t0 + 2 * MIN, "auth", "auth-02", "login_failures", "critical")
    t1 = 270 * MIN + 45  # 12:30:45
    for i, host in enumerate(SERVICES["search"]["hosts"]):
        b.add(t1 + i * 100, "search", host, "disk_usage", "warning")


def background_clusters(b: Builder) -> None:
    """Random small incidents: single alerts, pairs, duplicates, some recovered."""
    rng = b.rng
    for _ in range(BACKGROUND_CLUSTERS):
        start = rng.randrange(0, (SPAN_MINUTES - 15) * MIN)
        service, host, check = b.random_key()
        kind = rng.randrange(10)
        recover = rng.randrange(2) == 0
        recover_at = start + rng.randrange(3 * MIN, 9 * MIN)
        if kind <= 3:
            severity = "warning"
        elif kind <= 5:
            severity = "info"
        elif kind == 6:
            severity = "error"
        elif kind == 7:
            severity = "critical"
        elif kind == 8:  # two checks of one service, a few minutes apart
            severity = "warning"
            other_check = rng.choice(SERVICES[service]["checks"])
            b.add(start + rng.randrange(2 * MIN, 5 * MIN), service, host, other_check, "error")
        else:  # the same line repeated 2-3 times in one second
            b.add(start, service, host, check, "warning", times=rng.randrange(2, 4))
            continue
        b.add(start, service, host, check, severity)
        if recover and recover_at > start:
            b.add(recover_at, service, host, check, "ok")


def isolated_noise(b: Builder) -> None:
    """`warning`/`info` lines with no other line of the same service within
    ISOLATION_GAP_S (15 min, more than the 10-minute grouping gap) either side."""
    rng = b.rng
    for _ in range(ISOLATED_LINES):
        for _attempt in range(10_000):
            service, host, check = b.random_key()
            offset = rng.randrange(0, SPAN_MINUTES * MIN)
            if all(
                abs(offset - other) > ISOLATION_GAP_S
                for name, other in b.offsets
                if name == service
            ):
                b.add(offset, service, host, check, rng.choice(["warning", "info"]))
                break
        else:
            raise RuntimeError("could not place an isolated line")


def generate(seed: int = DEFAULT_SEED) -> list[dict[str, str]]:
    """All alert rows for `seed`, sorted by timestamp (stable)."""
    b = Builder(seed)
    pattern_payments_outage(b)
    pattern_web_storm(b)
    pattern_api_related_checks(b)
    pattern_flapping(b)
    pattern_queue_backlog(b)
    pattern_early_orphan(b)
    pattern_misc_incidents(b)
    background_clusters(b)
    isolated_noise(b)
    return sorted(b.rows, key=lambda row: row["timestamp"])


def render(rows: list[dict[str, str]]) -> str:
    """Stable JSONL text: sorted keys, ASCII only, `\\n` after every line."""
    return "".join(
        json.dumps(row, sort_keys=True, ensure_ascii=True, separators=(",", ":")) + "\n"
        for row in rows
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate the synthetic alerts dataset.")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help="default 42")
    parser.add_argument(
        "--output", type=Path, default=DEFAULT_OUTPUT, help="default data/alerts.jsonl"
    )
    args = parser.parse_args(argv)
    # write_bytes: no platform newline translation.
    args.output.write_bytes(render(generate(args.seed)).encode("ascii"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
