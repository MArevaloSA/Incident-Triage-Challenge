"""Entry point for `python -m incident_triage`."""

import sys

from incident_triage.cli import main

if __name__ == "__main__":
    sys.exit(main())
