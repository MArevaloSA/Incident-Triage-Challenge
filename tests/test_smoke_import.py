import importlib

import pytest

MODULES = [
    "ingest",
    "flapping",
    "grouping",
    "severity",
    "summary",
    "service",
    "api",
    "cli",
]


def test_package_imports():
    import incident_triage

    assert incident_triage.__doc__


@pytest.mark.parametrize("name", MODULES)
def test_module_stub_imports(name):
    importlib.import_module(f"incident_triage.{name}")
