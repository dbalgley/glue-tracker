"""Fixtures for the OctoPrint-independent SQLite state machine."""

import pytest

from octoprint_buildplategluetracker import store as STORE_MODULE


@pytest.fixture
def store(tmp_path):
    tracker = STORE_MODULE.TrackerStore(str(tmp_path / "tracker.sqlite3"))
    tracker.initialize()
    return tracker


@pytest.fixture
def store_module():
    return STORE_MODULE
