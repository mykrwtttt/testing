"""Local HTTP bridge for the RedNote Lens browser extension.

The extension is deliberately thin: it can blur, place captions and burn a plan
into a file, but reading Japanese out of video pixels needs the models this
repository already ships. ``python -m rednote_translator serve`` exposes them on
127.0.0.1:

* ``GET  /health``              capabilities, never blocks on model loading
* ``POST /ocr``                 JPEG frame (or band crop) -> text + translation
* ``POST /detect``              full frame -> normalised caption band
* ``POST /translate``           batch translation
* ``POST /export``              overlay plan -> background render job
* ``GET  /export/<id>``         job state, log tail, output name
* ``GET  /export/<id>/file/<n>``download a finished artefact
* ``DELETE /export/<id>``       stop a running job

Design notes
------------
* Bind to 127.0.0.1 by default. The server executes ``yt-dlp`` for exports, so
  it is a local tool, not a public service; an optional shared token guards it
  against other local processes.
* CORS is open because content scripts send an ``Origin`` of
  ``chrome-extension://…`` that cannot be known in advance. The token is the
  real access control.
* OCR and translation share one lock: the CPU backends are not thread-safe and
  the extension only needs ~1 frame/s.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .overlay_plan import OverlayPlan, OverlayPlanError
from .utils import LOG, PipelineError

MAX_BODY_BYTES = 12 * 1024 * 1024
MAX_TRANSLATE_ITEMS = 200
MAX_TEXT_CHARS = 2000
EXPORT_LOG_TAIL = 6000
JOB_ID = re.compile(r"^[a-f0-9]{8,32}$")
ARTEFACT = re.compile(r"^[\w.-]{1,120}$")

CONTENT_TYPES = {
    ".mp4": "video/mp4",
    ".srt": "text/plain; charset=utf-8",
    ".ass": "text/plain; charset=utf-8",
    ".json": "application/json",
    ".md": "text/markdown; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".log": "text/plain; charset=utf-8",
}


# ---------------------------------------------------------------------------
# Engines
# ---------------------------------------------------------------------------
class StubEngine:
    """Deterministic engine used by tests and ``serve --stub``.

    It never loads a model, which makes the whole HTTP surface testable on a
    machine without the heavy dependencies (and useful for UI work).
    """

    name = "stub"

    def __init__(
        self,
        text: str = "こんにちは",
        translation: str = "Hello",
        region: dict | None = None,
    ):
        self.text = text
        self.translation = translation
        self.region = region or {"x": 0.06, "y": 0.775, "w": 0.88, "h": 0.13}
        self.calls = 0
        self.lock = threading.Lock()

    def capabilities(self) -> dict:
        return {
            "ocr": True,
            "translator": "stub",
            "engine": "stub",
            "target": "en",
            "loaded": True,
        }

    def ocr(self, image, source: str = "ja", target: str = "en") -> dict:
        with self.lock:
            self.calls += 1
        return {
            "text": self.text,
            "translation": self.translation if target else "",
            "confidence": 0.99,
            "lines": [{"text": self.text, "translation": self.translation, "confidence": 0.99}],
        }

    def translate(self, texts: list[str], source: str = "ja", target: str = "en") -> list[str]:
        return [self.translation for _ in texts]

    def detect(self, image) -> dict | None:
        return dict(self.region)

    def shutdown(self) -> None:
        return None


class ModelEngine:
    """The real thing: RapidOCR detector + Japanese recogniser + MarianMT."""

    name = "models"

    def __init__(
        self,
        workdir: Path,
        models_dir: Path | None = None,
        translator_kind: str = "marian",
    ):
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.models_dir = Path(models_dir) if models_dir else self.workdir / "models"
        self.translator_kind = translator_kind
        self._ocr = None
        self._translator = None
        self._lock = threading.RLock()
        self._error = ""

    # -- lifecycle -------------------------------------------------------
    def capabilities(self) -> dict:
        with self._lock:
            return {
                "ocr": True,
                "translator": self.translator_kind,
                "engine": "ppocr-detector + japanese-recogniser",
                "target": "en",
                "loaded": self._ocr is not None,
                "translator_loaded": self._translator is not None,
                "error": self._error,
            }

    def _ensure_ocr(self):
        with self._lock:
            if self._ocr is not None:
                return self._ocr
            from .ocr import OcrEngine

            LOG.info("Bridge: loading OCR models from %s", self.models_dir)
            self._ocr = OcrEngine(
                self.workdir,
                coverage_dir=None,
                models_dir=self.models_dir,
            )
            if not self._ocr.available:
                self._error = "RapidOCR is not available in this environment"
                raise PipelineError(self._error)
            return self._ocr

    def _ensure_translator(self):
        with self._lock:
            if self._translator is not None:
                return self._translator
            from .models import ensure_translation_model
            from .translate import build_translator

            model_dir = None
            if self.translator_kind not in {"phrasebook", "none", "off"}:
                try:
                    model_dir = ensure_translation_model(self.models_dir, self.translator_kind)
                except Exception as exc:  # noqa: BLE001 - offline fallback
                    LOG.warning("Bridge: translation model unavailable (%s)", str(exc)[:200])
            LOG.info("Bridge: loading translator (%s)", self.translator_kind)
            self._translator = build_translator(self.workdir, model_dir, self.translator_kind)
            return self._translator

    # -- operations ------------------------------------------------------
    def _read(self, image) -> list:
        from .japanese import has_japanese

        ocr = self._ensure_ocr()
        with self._lock:
            lines = ocr.read_crop(image, use_det=True)
        kept = [line for line in lines if line.text and (has_japanese(line.text) or line.japanese > 0.2)]
        kept.sort(key=lambda line: (line.y, line.x))
        return kept

    def ocr(self, image, source: str = "ja", target: str = "en") -> dict:
        started = time.time()
        lines = self._read(image)
        texts: list[str] = []
        for line in lines:
            if line.text not in texts:
                texts.append(line.text)
        text = " ".join(texts).strip()
        translation = ""
        if text and target:
            translator = self._ensure_translator()
            with self._lock:
                results = translator.translate([text])
            translation = (results[0] if results else "").strip()
        confidence = (
            sum(line.score for line in lines) / len(lines) if lines else 0.0
        )
        return {
            "text": text,
            "translation": translation,
            "confidence": round(float(confidence), 3),
            "lines": [
                {"text": line.text, "confidence": round(float(line.score), 3)} for line in lines
            ],
            "engine": type(self._ensure_ocr()).__name__,
            "ms": int((time.time() - started) * 1000),
        }

    def translate(self, texts: list[str], source: str = "ja", target: str = "en") -> list[str]:
        translator = self._ensure_translator()
        with self._lock:
            return translator.translate(texts)

    def detect(self, image) -> dict | None:
        width, height = image.size
        if not width or not height:
            return None
        lines = self._read(image)
        boxes = [
            line
            for line in lines
            if line.w / max(1, line.h) >= 1.4
            and 0.01 * height <= line.h <= 0.14 * height
            and line.japanese >= 0.2
        ]
        if not boxes:
            boxes = lines
        if not boxes:
            return None
        left = min(line.x for line in boxes)
        top = min(line.y for line in boxes)
        right = max(line.x + line.w for line in boxes)
        bottom = max(line.y + line.h for line in boxes)
        pad_x = max(8, int((right - left) * 0.03))
        pad_y = max(6, int((bottom - top) * 0.22))
        left = max(0, left - pad_x)
        top = max(0, top - pad_y)
        right = min(width, right + pad_x)
        bottom = min(height, bottom + pad_y)
        return {
            "x": round(left / width, 4),
            "y": round(top / height, 4),
            "w": round((right - left) / width, 4),
            "h": round((bottom - top) / height, 4),
            "pixels": {"x": left, "y": top, "w": right - left, "h": bottom - top},
            "lines": len(boxes),
        }

    def shutdown(self) -> None:
        return None


# ---------------------------------------------------------------------------
# Export jobs
# ---------------------------------------------------------------------------
def _default_runner(cmd: list[str], cwd: Path, env: dict, log_path: Path):
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(log_path, "ab", buffering=0)
    try:
        return subprocess.Popen(
            cmd,
            cwd=str(cwd),
            env=env,
            stdout=handle,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
    finally:
        handle.close()


@dataclass
class ExportJob:
    id: str
    directory: Path
    workdir: Path
    results: Path
    plan_path: Path
    log_path: Path
    process: Any
    started: float = field(default_factory=time.time)
    state: str = "running"
    error: str = ""
    output: str = ""

    def log_tail(self, limit: int = EXPORT_LOG_TAIL) -> str:
        try:
            text = self.log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""
        return text[-limit:]

    def snapshot(self) -> dict:
        self.refresh()
        return {
            "id": self.id,
            "state": self.state,
            "stage": self.stage(),
            "progress": self.progress(),
            "log": self.log_tail(),
            "output": self.output,
            "error": self.error,
            "elapsed": round(time.time() - self.started, 1),
        }

    def refresh(self) -> None:
        if self.state != "running":
            return
        code = self.process.poll()
        if code is None:
            return
        if code == 0:
            self.state = "done"
            self.output = self._find_output()
        else:
            self.state = "failed"
            tail = self.log_tail(1200).strip().splitlines()
            self.error = tail[-1] if tail else f"exit code {code}"

    def _find_output(self) -> str:
        candidates = sorted(
            self.results.glob("*.mp4"), key=lambda path: path.stat().st_mtime, reverse=True
        )
        for candidate in candidates:
            if candidate.stat().st_size > 10_000:
                return candidate.name
        return candidates[0].name if candidates else ""

    def stage(self) -> str:
        log = self.log_tail(4000)
        stages = re.findall(r"=== ([^=]+?) ===", log)
        return stages[-1].strip() if stages else ("queued" if self.state == "running" else self.state)

    def progress(self) -> float:
        log = self.log_tail(4000)
        matches = re.findall(r"(\d{1,3}(?:\.\d+)?)%", log)
        if not matches:
            return 0.0
        try:
            return max(0.0, min(1.0, float(matches[-1]) / 100.0))
        except ValueError:
            return 0.0

    def terminate(self) -> None:
        if self.state != "running":
            return
        try:
            self.process.terminate()
        except Exception:  # noqa: BLE001 - already gone
            pass
        self.state = "cancelled"


# ---------------------------------------------------------------------------
# Application (transport independent, so it is easy to test)
# ---------------------------------------------------------------------------
@dataclass
class Response:
    status: int
    body: bytes
    content_type: str = "application/json"
    headers: dict = field(default_factory=dict)

    @classmethod
    def json(cls, status: int, payload: dict) -> "Response":
        return cls(status=status, body=json.dumps(payload, ensure_ascii=False).encode("utf-8"))


def _error(status: int, message: str, code: str = "") -> Response:
    return Response.json(status, {"error": message, "code": code or f"http-{status}"})


class BridgeApp:
    def __init__(
        self,
        engine,
        workdir: Path,
        *,
        token: str = "",
        runner=_default_runner,
        project_root: Path | None = None,
    ):
        self.engine = engine
        self.workdir = Path(workdir)
        self.workdir.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.runner = runner
        self.project_root = Path(project_root) if project_root else Path(__file__).resolve().parents[2]
        self.jobs: dict[str, ExportJob] = {}
        self._jobs_lock = threading.Lock()
        self.started = time.time()
        self.requests = 0

    # -- routing ---------------------------------------------------------
    def dispatch(self, method: str, path: str, body: bytes, headers: dict) -> Response:
        self.requests += 1
        parsed = urlparse(path)
        route = parsed.path.rstrip("/") or "/"
        if method == "OPTIONS":
            return Response(204, b"")

        if not self._authorised(headers, parsed.query):
            return _error(401, "missing or invalid bridge token", "unauthorised")

        try:
            if method == "GET" and route == "/health":
                return self._health()
            if method == "POST" and route == "/ocr":
                return self._ocr(self._json(body))
            if method == "POST" and route == "/detect":
                return self._detect(self._json(body))
            if method == "POST" and route == "/translate":
                return self._translate(self._json(body))
            if method == "POST" and route == "/export":
                return self._export_start(self._json(body))
            match = re.match(r"^/export/([^/]+)$", route)
            if match and method == "GET":
                return self._export_status(match.group(1))
            if match and method == "DELETE":
                return self._export_cancel(match.group(1))
            match = re.match(r"^/export/([^/]+)/file/(.+)$", route)
            if match and method == "GET":
                return self._export_file(match.group(1), unquote(match.group(2)))
            return _error(404, f"no route for {method} {route}", "not-found")
        except OverlayPlanError as exc:
            return _error(422, str(exc), "bad-plan")
        except (ValueError, KeyError) as exc:
            return _error(400, str(exc), "bad-request")
        except PipelineError as exc:
            return _error(503, str(exc), "engine-unavailable")
        except Exception as exc:  # noqa: BLE001 - a bridge must not die on one frame
            LOG.exception("Bridge request failed")
            return _error(500, f"{type(exc).__name__}: {exc}", "internal")

    def _authorised(self, headers: dict, query: str) -> bool:
        if not self.token:
            return True
        header_token = ""
        for key, value in headers.items():
            if key.lower() == "x-rnl-token":
                header_token = value
                break
        if header_token and header_token == self.token:
            return True
        for pair in query.split("&"):
            if pair.startswith("token=") and pair[6:] == self.token:
                return True
        return False

    @staticmethod
    def _json(body: bytes) -> dict:
        if not body:
            raise ValueError("request body is empty")
        if len(body) > MAX_BODY_BYTES:
            raise ValueError("request body is too large")
        try:
            payload = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"body must be JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise ValueError("body must be a JSON object")
        return payload

    # -- endpoints -------------------------------------------------------
    def _health(self) -> Response:
        caps = dict(self.engine.capabilities())
        caps.update(
            {
                "ok": True,
                "name": "rednote-translator-bridge",
                "version": "0.3.0",
                "uptime": round(time.time() - self.started, 1),
                "requests": self.requests,
                "jobs": len(self.jobs),
                "workdir": str(self.workdir),
            }
        )
        return Response.json(200, caps)

    def _decode(self, payload: dict):
        raw = payload.get("image") or payload.get("frame")
        if not isinstance(raw, str) or not raw:
            raise ValueError("image (data URL or base64 JPEG) is required")
        if isinstance(raw, str) and raw.startswith("data:"):
            header, _, data = raw.partition(",")
            if "base64" not in header:
                raise ValueError("image data URL must be base64 encoded")
        else:
            data = raw
        if len(data) > MAX_BODY_BYTES:
            raise ValueError("image is too large")
        try:
            binary = base64.b64decode(data, validate=False)
        except (binascii.Error, ValueError) as exc:
            raise ValueError(f"image is not valid base64: {exc}") from exc
        if not binary:
            raise ValueError("image is empty")
        try:
            from PIL import Image
        except ImportError as exc:  # pragma: no cover - Pillow is a CI dep
            raise PipelineError("Pillow is required to decode frames") from exc
        try:
            image = Image.open(io.BytesIO(binary))
            image.load()
        except Exception as exc:  # noqa: BLE001 - Pillow raises many types
            raise ValueError(f"image could not be decoded: {exc}") from exc
        return image.convert("RGB")

    def _ocr(self, payload: dict) -> Response:
        image = self._decode(payload)
        source = str(payload.get("source") or "ja")[:12]
        target = str(payload.get("target") or "en")[:12]
        translate = payload.get("translate", True) is not False
        result = self.engine.ocr(image, source=source, target=target if translate else "")
        text = str(result.get("text") or "")[:MAX_TEXT_CHARS]
        return Response.json(
            200,
            {
                "text": text,
                "translation": str(result.get("translation") or "")[:MAX_TEXT_CHARS],
                "confidence": float(result.get("confidence") or 0.0),
                "lines": result.get("lines") or [],
                "engine": result.get("engine") or self.engine.name,
                "ms": int(result.get("ms") or 0),
                "size": {"width": image.width, "height": image.height},
            },
        )

    def _detect(self, payload: dict) -> Response:
        image = self._decode(payload)
        region = self.engine.detect(image)
        if not region:
            return Response.json(200, {"region": None, "lines": 0})
        return Response.json(200, {"region": region, "lines": int(region.get("lines") or 0)})

    def _translate(self, payload: dict) -> Response:
        texts = payload.get("texts")
        if not isinstance(texts, list) or not texts:
            raise ValueError("texts must be a non-empty list")
        if len(texts) > MAX_TRANSLATE_ITEMS:
            raise ValueError(f"at most {MAX_TRANSLATE_ITEMS} lines per request")
        cleaned = [str(text)[:MAX_TEXT_CHARS] for text in texts]
        source = str(payload.get("source") or "ja")[:12]
        target = str(payload.get("target") or "en")[:12]
        translations = self.engine.translate(cleaned, source=source, target=target)
        return Response.json(
            200,
            {
                "translations": [str(item) for item in translations][: len(cleaned)],
                "translator": self.engine.capabilities().get("translator", ""),
            },
        )

    # -- export ----------------------------------------------------------
    def _export_start(self, payload: dict) -> Response:
        plan = OverlayPlan.from_dict(payload)
        url = plan.source.get("url", "")
        if not url:
            raise OverlayPlanError("plan.source.url is required to render a download")
        parsed = urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise OverlayPlanError("plan.source.url must be an http(s) video page")
        job_id = uuid.uuid4().hex[:12]
        directory = self.workdir / "bridge" / "jobs" / job_id
        workdir = directory / "work"
        results = directory / "results"
        for path in (workdir, results):
            path.mkdir(parents=True, exist_ok=True)
        plan_path = directory / "overlay-plan.json"
        plan_path.write_text(json.dumps(plan.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        log_path = directory / "render.log"
        cmd = [
            sys.executable,
            "-m",
            "rednote_translator",
            "run",
            "--url",
            url,
            "--overlay-plan",
            str(plan_path),
            "--workdir",
            str(workdir),
            "--results",
            str(results),
        ]
        env = dict(os.environ)
        source_dir = str(self.project_root / "src")
        env["PYTHONPATH"] = source_dir + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
        env.setdefault("PYTHONUNBUFFERED", "1")
        LOG.info("Bridge: starting render job %s", job_id)
        process = self.runner(cmd, directory, env, log_path)
        job = ExportJob(
            id=job_id,
            directory=directory,
            workdir=workdir,
            results=results,
            plan_path=plan_path,
            log_path=log_path,
            process=process,
        )
        with self._jobs_lock:
            self.jobs[job_id] = job
        return Response.json(
            202,
            {
                "id": job_id,
                "state": job.state,
                "command": " ".join(cmd),
                "statusUrl": f"/export/{job_id}",
            },
        )

    def _job(self, job_id: str) -> ExportJob:
        if not JOB_ID.match(job_id or ""):
            raise ValueError("invalid job id")
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError("unknown job")
        return job

    def _export_status(self, job_id: str) -> Response:
        try:
            job = self._job(job_id)
        except KeyError:
            return _error(404, "unknown job", "no-job")
        return Response.json(200, job.snapshot())

    def _export_cancel(self, job_id: str) -> Response:
        try:
            job = self._job(job_id)
        except KeyError:
            return _error(404, "unknown job", "no-job")
        job.terminate()
        return Response.json(200, job.snapshot())

    def _export_file(self, job_id: str, name: str) -> Response:
        try:
            job = self._job(job_id)
        except KeyError:
            return _error(404, "unknown job", "no-job")
        clean = Path(name).name
        if clean != name or not ARTEFACT.match(clean):
            return _error(400, "invalid artefact name", "bad-name")
        candidate = (job.results / clean).resolve()
        results_root = job.results.resolve()
        if results_root not in candidate.parents and candidate.parent != results_root:
            return _error(400, "artefact is outside the job directory", "bad-path")
        if not candidate.is_file():
            return _error(404, "artefact not found", "no-file")
        content_type = CONTENT_TYPES.get(candidate.suffix.lower(), "application/octet-stream")
        return Response(200, candidate.read_bytes(), content_type=content_type)

    # -- housekeeping ----------------------------------------------------
    def shutdown(self) -> None:
        for job in list(self.jobs.values()):
            job.terminate()
        try:
            self.engine.shutdown()
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# HTTP plumbing
# ---------------------------------------------------------------------------
class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "RedNoteLensBridge/0.3"
    protocol_version = "HTTP/1.1"

    @property
    def app(self) -> BridgeApp:
        return self.server.app  # type: ignore[attr-defined]

    def _read_body(self) -> bytes:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return b""
        if length <= 0:
            return b""
        if length > MAX_BODY_BYTES:
            return b""
        return self.rfile.read(length)

    def _send(self, response: Response) -> None:
        body = response.body
        self.send_response(response.status)
        self.send_header("Content-Type", response.content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, X-RNL-Token")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Cache-Control", "no-store")
        for key, value in response.headers.items():
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _handle(self, method: str) -> None:
        body = self._read_body()
        try:
            response = self.app.dispatch(method, self.path, body, dict(self.headers))
        except Exception as exc:  # noqa: BLE001 - last line of defence
            LOG.exception("Bridge handler crashed")
            response = _error(500, str(exc), "handler-crash")
        self._send(response)

    def do_GET(self) -> None:  # noqa: N802 - stdlib naming
        self._handle("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._handle("POST")

    def do_DELETE(self) -> None:  # noqa: N802
        self._handle("DELETE")

    def do_OPTIONS(self) -> None:  # noqa: N802
        self._handle("OPTIONS")

    def log_message(self, fmt: str, *args) -> None:  # pragma: no cover - logging only
        LOG.debug("bridge %s - %s", self.address_string(), fmt % args)


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, app: BridgeApp):
        super().__init__(address, BridgeHandler)
        self.app = app


def create_server(app: BridgeApp, host: str = "127.0.0.1", port: int = 8765) -> BridgeServer:
    server = BridgeServer((host, port), app)
    LOG.info("RedNote Lens bridge listening on http://%s:%d", host, server.server_address[1])
    return server


def serve(
    workdir: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    models_dir: Path | None = None,
    translator: str = "marian",
    token: str = "",
    stub: bool = False,
) -> int:
    workdir = Path(workdir)
    engine = (
        StubEngine()
        if stub
        else ModelEngine(workdir, models_dir=models_dir, translator_kind=translator)
    )
    app = BridgeApp(engine, workdir, token=token)
    server = create_server(app, host=host, port=port)
    url = f"http://{host}:{server.server_address[1]}"
    print(f"RedNote Lens bridge ready: {url}")
    print("  health : " + url + "/health")
    print("  OCR    : POST " + url + "/ocr")
    if token:
        print("  token  : required (X-RNL-Token header)")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping bridge…")
    finally:
        server.shutdown()
        server.server_close()
        app.shutdown()
    return 0


__all__ = [
    "BridgeApp",
    "BridgeServer",
    "ExportJob",
    "ModelEngine",
    "Response",
    "StubEngine",
    "create_server",
    "serve",
]
