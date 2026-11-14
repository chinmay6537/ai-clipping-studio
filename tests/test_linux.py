"""Things that behave differently on a Linux VPS than on the Mac."""
import platform

import pytest

from clipstudio.core import ffmpeg, transcribe
from clipstudio.edit.style import style_overrides


def test_transcriber_auto_choice(monkeypatch, cfg):
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    assert transcribe.auto_provider() == "mlx"
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="GROQ_API_KEY"):
        transcribe.auto_provider()
    monkeypatch.setenv("GROQ_API_KEY", "test-key")
    assert transcribe.auto_provider() == "groq"
    assert isinstance(transcribe.make_transcriber(cfg.with_overrides({"transcribe.provider": "auto"})),
                      transcribe.GroqTranscriber)


def test_encoder_is_software_on_linux(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    assert ffmpeg.pick_encoder("auto") == "libx264"


def test_styles_fall_back_when_mac_fonts_are_missing(cfg):
    presets = cfg.get("styles.presets")
    for preset in presets.values():
        preset["fonts"] = ["/no/such/font.ttf"]
    overrides = style_overrides(cfg, "en", 3)
    assert "edit.captions.fonts" not in overrides            # keeps the default list (with DejaVu last)
    assert overrides["hooks.box_color"]                       # colours still apply
