"""Severity: ordered rule table mapping a `Group` to SEV1-SEV4 and a reason (REQ-04).

Pure and deterministic: no wall clock, no environment reads, no network. This
module only scores a group; it does not build, sort, filter or serialize.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from incident_triage.grouping import Group
from incident_triage.ingest import UniqueAlert, plural

MULTI_HOST_THRESHOLD = 3

FLAPPING_SUFFIX = " (flapping)"


@dataclass(frozen=True)
class Incident:
    """A scored group: every spec Incident field except `summary`.

    `alerts` are the unique alerts (with counts) sorted by timestamp, for the
    "show" output.
    """

    id: str
    service: str
    hosts: tuple[str, ...]
    checks: tuple[str, ...]
    first_seen: datetime
    last_seen: datetime
    alert_count: int
    unique_alert_count: int
    duplicate_count: int
    severity: str
    severity_reason: str
    status: str
    flapping: bool
    alerts: tuple[UniqueAlert, ...]


@dataclass(frozen=True)
class Rule:
    """One row of the severity table.

    `input_severity` is the alert severity the rule looks at; `None` marks the
    catch-all `low` rule. `min_hosts` is the number of distinct hosts with at
    least one open event of that severity needed to match.
    """

    code: str
    input_severity: str | None
    min_hosts: int
    result: str


# Ordered: the first matching rule wins.
RULES: tuple[Rule, ...] = (
    Rule("critical-multi-host", "critical", MULTI_HOST_THRESHOLD, "SEV1"),
    Rule("critical", "critical", 1, "SEV2"),
    Rule("error-multi-host", "error", MULTI_HOST_THRESHOLD, "SEV2"),
    Rule("error", "error", 1, "SEV3"),
    Rule("warning-multi-host", "warning", MULTI_HOST_THRESHOLD, "SEV3"),
    Rule("low", None, 0, "SEV4"),
)


def _hosts_by_severity(group: Group) -> dict[str, set[str]]:
    """Distinct hosts per input severity, from the open events only."""
    hosts: dict[str, set[str]] = {}
    for event in group.alerts:
        if event.alert.is_open:
            hosts.setdefault(event.alert.severity, set()).add(event.alert.host)
    return hosts


def _match(group: Group) -> tuple[Rule, str, set[str]]:
    """Return the first matching rule, the severity it names and its hosts."""
    hosts_by_sev = _hosts_by_severity(group)
    for rule in RULES:
        if rule.input_severity is None:
            sev = "warning" if "warning" in hosts_by_sev else "info"
            return rule, sev, hosts_by_sev.get(sev, set())
        hosts = hosts_by_sev.get(rule.input_severity, set())
        if len(hosts) >= rule.min_hosts:
            return rule, rule.input_severity, hosts
    raise AssertionError("the `low` rule always matches")  # pragma: no cover


def score(group: Group) -> Incident:
    """Map a group to an `Incident` with its SEV and `severity_reason`."""
    rule, sev, hosts = _match(group)
    reason = (
        f"{rule.code}: {sev} alerts on {plural(len(hosts), 'host')} "
        f"of {group.service} ({', '.join(sorted(hosts))})"
    )
    if group.flapping:
        reason += FLAPPING_SUFFIX
    return Incident(
        id=group.id,
        service=group.service,
        hosts=group.hosts,
        checks=group.checks,
        first_seen=group.first_seen,
        last_seen=group.last_seen,
        alert_count=group.alert_count,
        unique_alert_count=group.unique_alert_count,
        duplicate_count=group.duplicate_count,
        severity=rule.result,
        severity_reason=reason,
        status=group.status,
        flapping=group.flapping,
        alerts=group.alerts,
    )
