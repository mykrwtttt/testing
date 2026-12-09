"""The local bridge: HTTP surface, plan validation and export job lifecycle."""

from __future__ import annotations

import base64
import io
import json
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from PIL import Image  # noqa: E402

from rednote_translator.bridge import (  # noqa: E402
    BridgeApp,
    StubEngine,
    create_server,
)
from rednote_translator.overlay_plan import OverlayPlan  # noqa: E402


def png_data_url(width=64, height=32, colour=(20, 20, 20)) -> str:
    image = Image.new("RGB", (width, height), colour)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")


def plan_payload(url="https://www.xiaohongshu.com/explore/abc"):
    return {
        "kind": "rednote-lens/overlay-plan",
        "version": 1,
        "source": {"url": url, "width": 720, "height": 1280},
        "blur": {"enabled": True, "zones": [{"rect": {"x": 0.05, "y": 0.8, "w": 0.9, "h": 0.12}}]},
        "captions": {"box": {"x": 0.1, "y": 0.7, "w": 0.8}, "size": 30},
        "export": {"crf": 20, "preset": "fast"},
        "transcript": "1\n00:00:01,000 --> 00:00:02,000\nHello\n",
    }


def make_app(tmp_path, **kwargs):
    engine = kwargs.pop("engine", None) or StubEngine(text="こんにちは", translation="Hello")
    return BridgeApp(engine, tmp_path, **kwargs)


# --------------------------------------------------------------------------
# App level (no sockets)
# --------------------------------------------------------------------------
def test_health_reports_capabilities(tmp_path):
    app = make_app(tmp_path)
    response = app.dispatch("GET", "/health", b"", {})
    assert response.status == 200
    payload = json.loads(response.body)
    assert payload["ok"] is True
    assert payload["ocr"] is True
    assert payload["translator"] == "stub"
    assert payload["version"]


def test_ocr_decodes_a_frame_and_returns_translation(tmp_path):
    app = make_app(tmp_path)
    body = json.dumps({"image": png_data_url(), "translate": True}).encode()
    response = app.dispatch("POST", "/ocr", body, {})
    assert response.status == 200
    payload = json.loads(response.body)
    assert payload["text"] == "こんにちは"
    assert payload["translation"] == "Hello"
    assert payload["confidence"] == pytest.approx(0.99)
    assert payload["size"] == {"width": 64, "height": 32}


def test_ocr_translate_false_skips_translation(tmp_path):
    engine = StubEngine(text="テスト", translation="")
    app = make_app(tmp_path, engine=engine)
    body = json.dumps({"image": png_data_url(), "translate": False}).encode()
    payload = json.loads(app.dispatch("POST", "/ocr", body, {}).body)
    assert payload["translation"] == ""


def test_ocr_rejects_garbage_frames(tmp_path):
    app = make_app(tmp_path)
    assert app.dispatch("POST", "/ocr", json.dumps({}).encode(), {}).status == 400
    assert (
        app.dispatch("POST", "/ocr", json.dumps({"image": "not-base64!!"}).encode(), {}).status
        == 400
    )
    assert (
        app.dispatch(
            "POST", "/ocr", json.dumps({"image": "data:image/png;base64,aGVsbG8="}).encode(), {}
        ).status
        == 400
    )
    assert app.dispatch("POST", "/ocr", b"{not json", {}).status == 400


def test_detect_returns_the_stub_region(tmp_path):
    app = make_app(tmp_path)
    body = json.dumps({"image": png_data_url()}).encode()
    payload = json.loads(app.dispatch("POST", "/detect", body, {}).body)
    assert payload["region"]["y"] == pytest.approx(0.775)
    assert payload["region"]["w"] == pytest.approx(0.88)


def test_translate_batches_and_caps(tmp_path):
    app = make_app(tmp_path)
    body = json.dumps({"texts": ["a", "b"], "source": "ja", "target": "en"}).encode()
    payload = json.loads(app.dispatch("POST", "/translate", body, {}).body)
    assert payload["translations"] == ["Hello", "Hello"]

    too_many = json.dumps({"texts": ["x"] * 201}).encode()
    assert app.dispatch("POST", "/translate", too_many, {}).status == 400
    assert app.dispatch("POST", "/translate", json.dumps({"texts": []}).encode(), {}).status == 400


def test_token_is_required_when_configured(tmp_path):
    app = make_app(tmp_path, token="s3cret")
    assert app.dispatch("GET", "/health", b"", {}).status == 401
    assert app.dispatch("GET", "/health", b"", {"X-RNL-Token": "wrong"}).status == 401
    assert app.dispatch("GET", "/health", b"", {"X-RNL-Token": "s3cret"}).status == 200
    assert app.dispatch("GET", "/health?token=s3cret", b"", {}).status == 200
    assert app.dispatch("OPTIONS", "/health", b"", {}).status == 204


def test_unknown_routes_are_json_404(tmp_path):
    app = make_app(tmp_path)
    response = app.dispatch("GET", "/nope", b"", {})
    assert response.status == 404
    assert "no route" in json.loads(response.body)["error"]


# --------------------------------------------------------------------------
# Export jobs
# --------------------------------------------------------------------------
class FakeProcess:
    def __init__(self):
        self.code = None
        self.terminated = False

    def poll(self):
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15


def make_runner(process, log="=== Download source video ===\nprogress 42%\n", artefact="x-en.mp4"):
    calls = {}

    def runner(cmd, cwd, env, log_path):
        calls["cmd"] = cmd
        calls["cwd"] = Path(cwd)
        calls["env"] = env
        calls["log"] = Path(log_path)
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text(log, encoding="utf-8")
        if artefact:
            results = Path(cmd[cmd.index("--results") + 1])
            results.mkdir(parents=True, exist_ok=True)
            (results / artefact).write_bytes(b"0" * 25_000)
        return process

    runner.calls = calls
    return runner


def test_export_validates_the_plan(tmp_path):
    app = make_app(tmp_path)
    assert app.dispatch("POST", "/export", json.dumps(plan_payload(url="")).encode(), {}).status == 422
    assert (
        app.dispatch(
            "POST", "/export", json.dumps(plan_payload(url="file:///etc/passwd")).encode(), {}
        ).status
        == 422
    )
    assert app.dispatch("POST", "/export", json.dumps({"kind": "other"}).encode(), {}).status == 422


def test_export_job_lifecycle_and_artefacts(tmp_path):
    process = FakeProcess()
    runner = make_runner(process)
    app = make_app(tmp_path, runner=runner)

    response = app.dispatch("POST", "/export", json.dumps(plan_payload()).encode(), {})
    assert response.status == 202
    started = json.loads(response.body)
    job_id = started["id"]
    assert started["state"] == "running"

    # The plan is persisted next to the job and passed to the pipeline.
    job_dir = tmp_path / "bridge" / "jobs" / job_id
    persisted = OverlayPlan.from_json(job_dir / "overlay-plan.json")
    assert persisted.captions.size == 30
    command = runner.calls["cmd"]
    assert "--overlay-plan" in command
    assert command[command.index("--url") + 1] == "https://www.xiaohongshu.com/explore/abc"
    assert str(Path(command[command.index("--workdir") + 1]).name) == "work"
    assert str(Path(__file__).resolve().parents[1] / "src") in runner.calls["env"]["PYTHONPATH"]

    running = json.loads(app.dispatch("GET", f"/export/{job_id}", b"", {}).body)
    assert running["state"] == "running"
    assert running["stage"] == "Download source video"
    assert running["progress"] == pytest.approx(0.42)

    process.code = 0
    done = json.loads(app.dispatch("GET", f"/export/{job_id}", b"", {}).body)
    assert done["state"] == "done"
    assert done["output"] == "x-en.mp4"

    artefact = app.dispatch("GET", f"/export/{job_id}/file/x-en.mp4", b"", {})
    assert artefact.status == 200
    assert artefact.content_type == "video/mp4"
    assert len(artefact.body) == 25_000

    missing = app.dispatch("GET", f"/export/{job_id}/file/nope.mp4", b"", {})
    assert missing.status == 404
    traversal = app.dispatch("GET", f"/export/{job_id}/file/..%2Foverlay-plan.json", b"", {})
    assert traversal.status == 400


def test_failed_export_reports_the_last_log_line(tmp_path):
    process = FakeProcess()
    runner = make_runner(process)
    app = make_app(tmp_path, runner=runner)
    job_id = json.loads(app.dispatch("POST", "/export", json.dumps(plan_payload()).encode(), {}).body)["id"]

    runner.calls["log"].write_text(
        "=== Download source video ===\nERROR: RedNote refused the download\n", encoding="utf-8"
    )
    process.code = 2
    failed = json.loads(app.dispatch("GET", f"/export/{job_id}", b"", {}).body)
    assert failed["state"] == "failed"
    assert "refused" in failed["error"]


def test_cancel_stops_the_job(tmp_path):
    process = FakeProcess()
    app = make_app(tmp_path, runner=make_runner(process))
    job_id = json.loads(app.dispatch("POST", "/export", json.dumps(plan_payload()).encode(), {}).body)["id"]
    cancelled = json.loads(app.dispatch("DELETE", f"/export/{job_id}", b"", {}).body)
    assert cancelled["state"] == "cancelled"
    assert process.terminated is True
    assert app.dispatch("GET", "/export/000000000000", b"", {}).status == 404
    assert app.dispatch("GET", "/export/not-a-job", b"", {}).status in {400, 404}


# --------------------------------------------------------------------------
# Real HTTP (CORS + framing)
# --------------------------------------------------------------------------
@pytest.fixture()
def live_server(tmp_path):
    app = make_app(tmp_path)
    server = create_server(app, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def post(url, payload, headers=None):
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        return response.status, dict(response.headers), json.loads(response.read())


def test_http_round_trip_and_cors(live_server):
    base = f"http://127.0.0.1:{live_server.server_address[1]}"
    with urllib.request.urlopen(base + "/health", timeout=10) as response:
        assert response.status == 200
        assert response.headers["Access-Control-Allow-Origin"] == "*"
        assert response.headers["Cache-Control"] == "no-store"

    status, headers, payload = post(base + "/ocr", {"image": png_data_url(), "translate": True})
    assert status == 200
    assert headers["Access-Control-Allow-Origin"] == "*"
    assert payload["text"] == "こんにちは"

    request = urllib.request.Request(base + "/health", method="OPTIONS")
    with urllib.request.urlopen(request, timeout=10) as response:
        assert response.status == 204
        assert "X-RNL-Token" in response.headers["Access-Control-Allow-Headers"]

    with pytest.raises(urllib.error.HTTPError) as info:
        post(base + "/nope", {})
    assert info.value.code == 404
    assert json.loads(info.value.read())["code"] == "not-found"
