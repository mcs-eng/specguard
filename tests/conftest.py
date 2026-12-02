"""Shared pytest fixtures for the SpecGuard gate suite."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tests.fixtures_pdf import write_spec_pdf


def pytest_configure(config: pytest.Config) -> None:
    """Keep the offline suite off the cloud severity classifier.

    With no classifier injected, severity classification otherwise looks up an API key,
    asks gcloud for a project and builds a hosted model client. ``disabled`` is the
    documented switch that returns the unclassified fallback instead. A value already set
    in the environment (even an empty one) is left alone.
    """
    os.environ.setdefault("SPECGUARD_GEMMA_ENDPOINT", "disabled")


@pytest.fixture(scope="session")
def spec_pdf(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Path to the fictional four-page specification PDF."""
    return write_spec_pdf(tmp_path_factory.mktemp("fixtures"))
