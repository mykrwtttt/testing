"""Tests for voice-over assembly, downloads plumbing and the workflow contract."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from rednote_translator import audio, download  # noqa: E402


class FakeClip:
    def __init__(self, path, start, duration, text="hello"):
        self.path = path
        self.start = start
        self.duration = duration
        self.end = start + duration
        self.text = text


@pytest.fixture()
def clip_factory(tmp_path):
    soundfile = pytest.importorskip("soundfile")
    numpy = pytest.importorskip("numpy")

    def make(name, start, seconds, tone=440.0, rate=48000):
        t = numpy.arange(int(seconds * rate)) / rate
        data = 0.3 * numpy.sin(2 * numpy.pi * tone * t).astype("float32")
        path = tmp_path / f"{name}.wav"
        soundfile.write(str(path), data, rate)
        return FakeClip(path, start, seconds)

    return make


def test_build_voiceover_places_clips_at_their_timestamps(clip_factory, tmp_path):
    soundfile = pytest.importorskip("soundfile")
    clips = [clip_factory("a", 1.0, 0.5), clip_factory("b", 3.0, 0.5)]
    out = audio.build_voiceover(clips, duration=5.0, dest=tmp_path / "vo.wav")
    data, rate = soundfile.read(str(out))
    assert rate == 48000
    assert len(data) / rate >= 5.0
    # energy where the clips are, silence elsewhere
    first = abs(data[int(1.1 * rate) : int(1.3 * rate)]).max()
    gap = abs(data[int(2.0 * rate) : int(2.4 * rate)]).max()
    assert first > 0.05
    assert gap < 0.01


def test_build_voiceover_drops_lines_that_cannot_fit(clip_factory, tmp_path):
    clips = [clip_factory("late", 9.5, 3.0)]
    out = audio.build_voiceover(clips, duration=10.0, dest=tmp_path / "vo2.wav")
    assert out.exists()


def test_build_voiceover_requires_clips(tmp_path):
    from rednote_translator.utils import PipelineError

    with pytest.raises(PipelineError):
        audio.build_voiceover([], duration=5.0, dest=tmp_path / "x.wav")


def test_extract_url_from_share_text():
    url = download.extract_url("看看这个视频 http://xhslink.com/a/AbCdEf 复制后打开")
    assert url == "http://xhslink.com/a/AbCdEf"


def test_extract_url_rejects_empty():
    from rednote_translator.utils import PipelineError

    with pytest.raises(PipelineError):
        download.extract_url("   ")
    with pytest.raises(PipelineError):
        download.extract_url("no url here")


def test_is_rednote_url_and_id():
    assert download.is_rednote_url("https://www.xiaohongshu.com/explore/6411cf99000000001300b6d9")
    assert download.is_rednote_url("http://xhslink.com/a/xyz")
    assert not download.is_rednote_url("https://youtube.com/watch?v=1")
    assert (
        download.video_id("https://www.xiaohongshu.com/explore/6411cf99000000001300b6d9?xsec=x")
        == "6411cf99000000001300b6d9"
    )


def test_phrasebook_translator_produces_english():
    from rednote_translator.translate import PhrasebookTranslator

    translator = PhrasebookTranslator(Path("/tmp/phrasebook_test"))
    out = translator.translate(["すごい", "こんにちは", ""])
    assert out[0] == "Amazing!"
    assert out[1] == "Hello."
    assert out[2] == ""


def test_quality_report_helpers():
    from rednote_translator.quality import QualityReport, sanitise_filename

    report = QualityReport()
    report.add("thing", True, "fine")
    report.add("other", False, "not fine")
    assert report.ok
    assert report.warnings == ["not fine"]
    assert sanitise_filename("テスト / video: 01!") .startswith("テスト-video-01")


def test_settings_from_env(monkeypatch):
    from rednote_translator.pipeline import Settings

    monkeypatch.setenv("INPUT_VIDEO_URL", "https://www.xiaohongshu.com/explore/6411cf99000000001300b6d9")
    monkeypatch.setenv("INPUT_AUDIO_MODE", "replace")
    monkeypatch.setenv("INPUT_BLUR_ORIGINAL", "false")
    settings = Settings.from_env(Path("/tmp/work"))
    assert settings.url.startswith("https://www.xiaohongshu.com")
    assert settings.audio_mode == "replace"
    assert settings.blur_original is False


# ---------------------------------------------------------------------------
# The workflow itself is part of the deliverable - keep it honest.
# ---------------------------------------------------------------------------
@pytest.fixture(scope="module")
def workflow():
    path = ROOT / ".github" / "workflows" / "translate.yml"
    if not path.exists():
        pytest.skip("translate workflow not present")
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def test_workflow_is_manually_dispatchable(workflow):
    # PyYAML parses the bare key `on` as boolean True
    triggers = workflow.get("on", workflow.get(True))
    assert "workflow_dispatch" in triggers
    inputs = triggers["workflow_dispatch"]["inputs"]
    assert "video_url" in inputs
    # either a URL or a demo run must produce a video
    assert "demo" in inputs


def test_workflow_needs_no_secrets_for_normal_operation(workflow):
    text = (ROOT / ".github" / "workflows" / "translate.yml").read_text(encoding="utf-8")
    assert "OPENAI" not in text.upper()
    assert "ANTHROPIC" not in text.upper()
    assert "API_KEY" not in text.upper()
    # cookies are optional, for rate limiting only
    assert "XHS_COOKIES_B64" in text


def test_workflow_installs_free_ocr_and_ffmpeg(workflow):
    text = (ROOT / ".github" / "workflows" / "translate.yml").read_text(encoding="utf-8")
    assert "tesseract-ocr-jpn" in text
    assert "ffmpeg" in text
    assert "actions/upload-artifact" in text
    assert "runs-on: ubuntu-24.04" in text


def test_workflow_downloads_models_during_run():
    text = (ROOT / ".github" / "workflows" / "translate.yml").read_text(encoding="utf-8")
    assert "rednote_translator models" in text


def test_url_candidates_cover_hosts_and_paths():
    original = "https://www.rednote.com/discovery/item/6a110560000000000803d4bc?xsec_token=ABC&xsec_source=pc_search"
    canonical = "https://www.xiaohongshu.com/discovery/item/6a110560000000000803d4bc?xsec_token=ABC&xsec_source=pc_search"
    candidates = download.url_candidates(original, canonical)
    # original first: the xsec_token may be bound to the issuing host
    assert candidates[0] == canonical
    assert original in candidates
    assert "https://www.xiaohongshu.com/explore/6a110560000000000803d4bc?xsec_token=ABC&xsec_source=pc_search" in candidates
    assert "https://www.rednote.com/explore/6a110560000000000803d4bc?xsec_token=ABC&xsec_source=pc_search" in candidates
    assert len(candidates) == len(set(candidates))
    # non-note URLs do not explode
    plain = download.url_candidates("https://youtu.be/abc", "https://youtu.be/abc")
    assert plain == ["https://youtu.be/abc"]


def test_extract_initial_state_parses_real_world_pages():
    # The script continues after the object - the old regex truncated this.
    page = (
        'window.__INITIAL_STATE__={"note":{"noteDetailMap":{"k":{"note":'
        '{"title":"T","video":{"media":{"stream":{"h264":[{"masterUrl":'
        '"https://sns-video-a.xhscdn.com/stream/abc"}]}}}}}}}};window.__X__={}</script>'
    )
    state = download._extract_initial_state(page)
    note = list(state["note"]["noteDetailMap"].values())[0]["note"]
    assert note["title"] == "T"
    # undefined -> null, nested braces and strings with braces survive
    page2 = 'window.__INITIAL_STATE__ = {"a": "}}", "b": undefined, "c": {"d": 2}} </script>'
    assert download._extract_initial_state(page2) == {"a": "}}", "b": None, "c": {"d": 2}}
    # no state at all
    assert download._extract_initial_state("<html>login wall</html>") == {}
