import importlib.util
import re
import shutil
import subprocess
import sys
import types

import pytest
from pathlib import Path


spec = importlib.util.spec_from_file_location(
    "reference_translate", Path(__file__).resolve().parents[1] / "tools/reference_translate.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_timestamps():
    assert module.srt_time(3661.9996) == "01:01:02,000"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg is required")
def test_reference_pipeline_preserves_duration(tmp_path, monkeypatch):
    video = tmp_path / "source.mp4"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=128x72:rate=10:duration=4",
        "-f", "lavfi", "-i", "sine=duration=4", "-c:v", "mpeg4", "-c:a", "aac", str(video),
    ], check=True)
    fake = types.SimpleNamespace(
        transcribe_video=lambda video, model, log: {"segments": [{"start": 0, "end": 1, "text": "你好"}], "language": "zh", "duration": 4},
        translate_text=lambda text, lang: "Hello",
    )
    monkeypatch.setitem(sys.modules, "web_app", fake)
    output = tmp_path / "results"
    module.run(video, output, "base")
    assert "Hello" in (output / "english.srt").read_text()
    info = subprocess.run(["ffmpeg", "-hide_banner", "-i", str(output / "translated-english.mp4")], capture_output=True, text=True).stderr
    assert re.search(r"Duration: 00:00:04\.0", info)
    assert all(kind in info for kind in ("Video:", "Audio:", "Subtitle:"))


def test_empty_transcription_fails(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setitem(sys.modules, "web_app", types.SimpleNamespace(transcribe_video=lambda *args: {"segments": []}))
    with pytest.raises(RuntimeError, match="no speech"):
        module.run(tmp_path / "source.mp4", tmp_path / "results", "base")
