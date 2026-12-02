"""The offline suite runs with the cloud severity classifier switched off."""

from __future__ import annotations

import os


def test_the_suite_runs_with_the_severity_endpoint_disabled() -> None:
    """tests/conftest.py sets the documented switch before collection (see test_severity.py
    for what the switch does); a value set by hand is left alone."""
    assert os.environ.get("SPECGUARD_GEMMA_ENDPOINT") is not None
