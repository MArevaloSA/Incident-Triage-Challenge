"""CLI: `python -m incident_triage {list|show|serve}` over the service facade (REQ-05).

This module holds no business logic. Every command resolves the alerts path and
loads the data through `service`, then only prints (`list`, `show`) or hands the
app to uvicorn (`serve`). `--json` output is `json.dumps` of the same dicts the
API returns.

Text output (table and `show`) goes through `_safe`, so control characters in
alert fields or in a summary cannot reach the terminal. JSON output needs no
cleaning because `json.dumps` escapes them.
"""

import argparse
import json
import os
import re
import stat
import sys
from collections.abc import Sequence
from typing import Any

import uvicorn

from incident_triage import api, service

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
SEVERITIES = ("SEV1", "SEV2", "SEV3", "SEV4")

EXIT_NOT_FOUND = 1
EXIT_FILE_ERROR = 2

# Characters replaced in text output. Same idea as summary's cleaner, kept here
# because the CLI may import only `service` from the package. Tab is kept. The
# code points are written as numbers, not as literal characters.
_UNSAFE_RANGES = (
    (0x00, 0x08),  # C0 controls before tab
    (0x0A, 0x1F),  # LF and the rest of C0
    (0x7F, 0x9F),  # DEL and C1 controls
    (0x061C, 0x061C),  # arabic letter mark
    (0x200E, 0x200F),  # left-to-right and right-to-left marks
    (0x2028, 0x2029),  # line and paragraph separators
    (0x202A, 0x202E),  # bidi embeddings and overrides
    (0x2066, 0x2069),  # bidi isolates
)
_UNSAFE_CHARS = re.compile(
    "["
    + "".join(f"{re.escape(chr(lo))}-{re.escape(chr(hi))}" for lo, hi in _UNSAFE_RANGES)
    + "]"
)

TABLE_HEADER = ("ID", "SEVERITY", "SERVICE", "HOSTS", "ALERTS", "STATUS", "FLAPPING")
TABLE_LAST_COLUMN = "FIRST_SEEN"


def _safe(value: object) -> str:
    """Text of `value` with each unsafe control character replaced by a space."""
    return _UNSAFE_CHARS.sub(" ", str(value))


def _error(message: str) -> None:
    print(message, file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="incident_triage", description="Incident Triage Copilot."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    file_option = argparse.ArgumentParser(add_help=False)
    file_option.add_argument(
        "--file",
        metavar="PATH",
        default=None,
        help="alerts JSONL file (default: $INCIDENT_TRIAGE_ALERTS or data/alerts.jsonl)",
    )

    list_cmd = sub.add_parser(
        "list", parents=[file_option], help="list incidents as a table or JSON"
    )
    list_cmd.add_argument("--severity", choices=SEVERITIES, default=None)
    list_cmd.add_argument("--service", metavar="NAME", default=None)
    list_cmd.add_argument("--json", action="store_true", help="print JSON")

    show_cmd = sub.add_parser(
        "show", parents=[file_option], help="show one incident with its alerts"
    )
    show_cmd.add_argument("id", metavar="ID", help="incident id, e.g. INC-0001")
    show_cmd.add_argument("--json", action="store_true", help="print JSON")

    serve_cmd = sub.add_parser(
        "serve", parents=[file_option], help="start the HTTP API"
    )
    serve_cmd.add_argument("--host", default=DEFAULT_HOST)
    serve_cmd.add_argument("--port", type=int, default=DEFAULT_PORT)
    return parser


def _load(args: argparse.Namespace) -> service.TriageService | None:
    """Resolve the path and load the service.

    On a file problem prints exactly one stderr line naming the path and returns
    None. Otherwise prints `skipped N invalid lines` (when N > 0) and returns it.
    """
    path = service.resolve_alerts_path(args.file, os.environ)
    try:
        # Only regular files: a FIFO would block the open and /dev/zero would
        # never end. stat follows symlinks, so a link to a regular file is fine.
        if not stat.S_ISREG(os.stat(path).st_mode):
            _error(f"cannot read alerts file: {_safe(path)} (not a regular file)")
            return None
        svc = service.load_service(path, os.environ)
    except FileNotFoundError:
        _error(f"alerts file not found: {_safe(path)}")
        return None
    except OSError as exc:
        reason = exc.strerror or type(exc).__name__
        _error(f"cannot read alerts file: {_safe(path)} ({_safe(reason)})")
        return None
    if svc.rejected > 0:
        _error(f"skipped {svc.rejected} invalid lines")
    return svc


def _table_row(incident: dict[str, Any]) -> tuple[str, ...]:
    return (
        _safe(incident["id"]),
        _safe(incident["severity"]),
        _safe(incident["service"]),
        str(len(incident["hosts"])),
        str(incident["alert_count"]),
        _safe(incident["status"]),
        "yes" if incident["flapping"] else "no",
        _safe(incident["first_seen"]),
    )


def _format_table(incidents: list[dict[str, Any]]) -> list[str]:
    rows = [(*TABLE_HEADER, TABLE_LAST_COLUMN)]
    rows += [_table_row(i) for i in incidents]
    widths = [max(len(row[col]) for row in rows) for col in range(len(rows[0]) - 1)]
    lines = []
    for row in rows:
        cells = [row[col].ljust(widths[col]) for col in range(len(widths))]
        lines.append("  ".join([*cells, row[-1]]))
    return lines


def _cmd_list(args: argparse.Namespace) -> int:
    svc = _load(args)
    if svc is None:
        return EXIT_FILE_ERROR
    incidents = svc.list_incidents(severity=args.severity, service=args.service)
    if args.json:
        print(json.dumps(incidents))
    else:
        for line in _format_table(incidents):
            print(line)
    return 0


def _format_show(incident: dict[str, Any]) -> list[str]:
    lines = [
        f"id: {_safe(incident['id'])}",
        f"service: {_safe(incident['service'])}",
        f"severity: {_safe(incident['severity'])}",
        f"severity_reason: {_safe(incident['severity_reason'])}",
        f"status: {_safe(incident['status'])}",
        f"flapping: {'yes' if incident['flapping'] else 'no'}",
        f"hosts: {', '.join(_safe(h) for h in incident['hosts'])}",
        f"checks: {', '.join(_safe(c) for c in incident['checks'])}",
        f"first_seen: {_safe(incident['first_seen'])}",
        f"last_seen: {_safe(incident['last_seen'])}",
        f"alert_count: {incident['alert_count']}",
        f"unique_alert_count: {incident['unique_alert_count']}",
        f"duplicate_count: {incident['duplicate_count']}",
        f"summary: {_safe(incident['summary'])}",
        "alerts:",
    ]
    for alert in incident["alerts"]:
        lines.append(
            "  "
            + " ".join(
                [
                    _safe(alert["timestamp"]),
                    _safe(alert["severity"]),
                    _safe(alert["service"]),
                    _safe(alert["host"]),
                    _safe(alert["check"]),
                    f"count={alert['count']}",
                    _safe(alert["message"]),
                ]
            )
        )
    return lines


def _cmd_show(args: argparse.Namespace) -> int:
    svc = _load(args)
    if svc is None:
        return EXIT_FILE_ERROR
    incident = svc.get_incident(args.id)
    if incident is None:
        _error(f"incident not found: {_safe(args.id)}")
        return EXIT_NOT_FOUND
    if args.json:
        print(json.dumps(incident))
    else:
        for line in _format_show(incident):
            print(line)
    return 0


def _cmd_serve(args: argparse.Namespace) -> int:
    svc = _load(args)
    if svc is None:
        return EXIT_FILE_ERROR
    uvicorn.run(api.create_app(svc), host=args.host, port=args.port)
    return 0


_COMMANDS = {"list": _cmd_list, "show": _cmd_show, "serve": _cmd_serve}


def main(argv: Sequence[str] | None = None) -> int:
    """Run the CLI and return the process exit code."""
    args = _build_parser().parse_args(argv)
    return _COMMANDS[args.command](args)
