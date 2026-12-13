"""Shared test setup.

Tests marked `bambu` need an installed Bambu Studio and the project files
listed below in tests/fixtures/, which git ignores. They skip themselves when
something is missing, so `pytest` runs cleanly on any machine.
"""

from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES_DIR = Path(__file__).parent / "fixtures"

# The project files the `bambu` tests look for in tests/fixtures/. Both hold a
# MakerWorld model under the MakerWorld Exclusive License: never commit or
# upload them.
FIXTURE_FILES = {
    # The unchanged test project: 4 plates, plate 1 holds the head ("Modelo 2").
    "my_melody": "Figura da My Melody - Sanrio - NO AMS.3mf",
    # The same project with the head's settings made faster by hand.
    "my_melody_faster": "My Melody - NO AMS - faster head.3mf",
}


def fixture_file(key: str) -> Path:
    """The path of a fixture file, or a clean skip when it isn't there."""
    path = FIXTURES_DIR / FIXTURE_FILES[key]
    if not path.is_file():
        pytest.skip(f"test file missing: tests/fixtures/{FIXTURE_FILES[key]}")
    return path


@pytest.fixture
def my_melody() -> Path:
    return fixture_file("my_melody")


@pytest.fixture
def my_melody_faster() -> Path:
    return fixture_file("my_melody_faster")


@pytest.fixture(scope="session")
def bambu_studio():
    """The installed Bambu Studio, found the same way the app finds it."""
    from hangtime.core.bambu_cli import find_bambu_studio
    from hangtime.core.config import load_config

    studio = find_bambu_studio(load_config().bambu_studio_path)
    if studio is None:
        pytest.skip("Bambu Studio isn't installed")
    return studio
