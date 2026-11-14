"""Shared test setup: a config that writes into a temporary folder and
never calls a real AI API."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from clipstudio.core.config import load_config  # noqa: E402


@pytest.fixture
def cfg(tmp_path):
    return load_config(overrides={
        "llm.provider": "fake",
        "learning.file": str(tmp_path / "learned.yaml"),
        "voice.provider": "tone",          # a beep instead of real TTS: tests need no internet
        "paths.database": str(tmp_path / "studio.db"),
        "paths.work": str(tmp_path / "work"),
        "paths.clips": str(tmp_path / "clips"),
    })
