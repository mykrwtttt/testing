"""A validated "what I laid out in the browser" plan.

The RedNote Lens extension lets you drag a blur band and place captions on top
of the live video. This module is the contract between that live preview and
the offline renderer: the extension serialises its layout to JSON, the bridge
stores it next to the job, and :class:`~rednote_translator.pipeline.Pipeline`
uses it instead of auto-detected geometry so the downloaded MP4 matches exactly
what you saw.

Coordinates are normalised (0..1) against the *displayed video picture*, the
same convention the overlay uses, so a plan made on a laptop still lines up on
a desktop at a different size.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .ocr import CaptionRegion

MAX_ZONES = 8
MAX_TRANSCRIPT_CHARS = 400_000
HEX_COLOUR = re.compile(r"^#[0-9a-fA-F]{3,8}$")


class OverlayPlanError(ValueError):
    """Raised when an overlay plan is malformed."""


def _num(value, fallback: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return fallback
    if number != number or number in (float("inf"), float("-inf")):  # NaN/inf
        return fallback
    return number


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))


def _even(value: float, minimum: int = 2) -> int:
    return max(minimum, int(value)) // 2 * 2


def _colour(value, fallback: str = "#ffffff") -> str:
    if isinstance(value, str) and HEX_COLOUR.match(value.strip()):
        return value.strip().lower()
    return fallback


def ass_colour(hex_colour: str, opacity: float = 1.0) -> str:
    """``#rrggbb`` + opacity -> ASS ``&HAABBGGRR`` (alpha 00 = opaque)."""
    text = (hex_colour or "#ffffff").lstrip("#")
    if len(text) == 3:
        text = "".join(ch * 2 for ch in text)
    if len(text) < 6:
        text = "ffffff"
    try:
        r = int(text[0:2], 16)
        g = int(text[2:4], 16)
        b = int(text[4:6], 16)
    except ValueError:
        r, g, b = 255, 255, 255
    alpha = int(round((1.0 - _clamp(opacity, 0.0, 1.0)) * 255))
    return f"&H{alpha:02X}{b:02X}{g:02X}{r:02X}"


@dataclass(frozen=True)
class Rect:
    """Normalised rectangle, always inside the frame."""

    x: float
    y: float
    w: float
    h: float

    @classmethod
    def from_dict(cls, data, fallback: "Rect | None" = None) -> "Rect":
        base = fallback or cls(0.05, 0.76, 0.9, 0.16)
        if not isinstance(data, dict):
            return base
        w = _clamp(_num(data.get("w"), base.w), 0.02, 1.0)
        h = _clamp(_num(data.get("h"), base.h), 0.02, 1.0)
        x = _clamp(_num(data.get("x"), base.x), 0.0, 1.0 - w)
        y = _clamp(_num(data.get("y"), base.y), 0.0, 1.0 - h)
        return cls(x, y, w, h)

    def to_dict(self) -> dict[str, float]:
        return {"x": round(self.x, 5), "y": round(self.y, 5), "w": round(self.w, 5), "h": round(self.h, 5)}

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        """Even-snapped pixel box, clamped to the frame, at least 16 px tall."""
        x = _clamp(round(self.x * width), 0, max(0, width - 2))
        y = _clamp(round(self.y * height), 0, max(0, height - 2))
        w = _clamp(round(self.w * width), 2, width - x)
        h = _clamp(round(self.h * height), 2, height - y)
        return _even(x, 0), _even(y, 0), _even(w), _even(h)

    @staticmethod
    def union(rects: list["Rect"]) -> "Rect | None":
        if not rects:
            return None
        left = min(rect.x for rect in rects)
        top = min(rect.y for rect in rects)
        right = max(rect.x + rect.w for rect in rects)
        bottom = max(rect.y + rect.h for rect in rects)
        return Rect(left, top, right - left, bottom - top)


@dataclass(frozen=True)
class BlurZone:
    id: str = "band"
    name: str = "Caption band"
    enabled: bool = True
    rect: Rect = field(default_factory=lambda: Rect(0.06, 0.775, 0.88, 0.13))
    radius: float = 20.0
    feather: float = 10.0
    opacity: float = 1.0
    dim: float = 0.15
    shape: str = "rect"

    @classmethod
    def from_dict(cls, data, index: int) -> "BlurZone":
        if not isinstance(data, dict):
            data = {}
        zone_id = data.get("id")
        if not isinstance(zone_id, str) or not re.match(r"^[\w-]{1,40}$", zone_id):
            zone_id = f"zone-{index}"
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            name = f"Band {index + 1}"
        shape = data.get("shape")
        return cls(
            id=zone_id,
            name=name.strip()[:48],
            enabled=data.get("enabled", True) is not False,
            rect=Rect.from_dict(data.get("rect")),
            radius=_clamp(_num(data.get("radius"), 20.0), 0.0, 80.0),
            feather=_clamp(_num(data.get("feather"), 10.0), 0.0, 60.0),
            opacity=_clamp(_num(data.get("opacity"), 1.0), 0.0, 1.0),
            dim=_clamp(_num(data.get("dim"), 0.15), 0.0, 0.85),
            shape=shape if shape in {"rect", "ellipse"} else "rect",
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "enabled": self.enabled,
            "rect": self.rect.to_dict(),
            "radius": round(self.radius, 2),
            "feather": round(self.feather, 2),
            "opacity": round(self.opacity, 3),
            "dim": round(self.dim, 3),
            "shape": self.shape,
        }


@dataclass(frozen=True)
class CaptionPlan:
    enabled: bool = True
    box: Rect = field(default_factory=lambda: Rect(0.06, 0.68, 0.88, 0.12))
    anchor: str = "bottom-center"
    align: str = "center"
    grow: str = "up"
    size: float = 28.0
    colour: str = "#ffffff"
    bg_colour: str = "#000000"
    bg_opacity: float = 0.55
    outline: float = 3.0
    radius: float = 12.0
    max_chars: int = 38
    uppercase: bool = False
    target_lang: str = "en"

    @classmethod
    def from_dict(cls, data) -> "CaptionPlan":
        if not isinstance(data, dict):
            data = {}
        box_data = data.get("box")
        box = Rect.from_dict(box_data, Rect(0.06, 0.68, 0.88, 0.12))
        align = data.get("align") if data.get("align") in {"left", "center", "right"} else None
        if align is None:
            anchor = data.get("anchor")
            align = anchor.split("-")[-1] if isinstance(anchor, str) and "-" in anchor else "center"
        grow = data.get("grow")
        return cls(
            enabled=data.get("enabled", True) is not False,
            box=box,
            anchor=str(data.get("anchor") or "bottom-center")[:20],
            align=align,
            grow=grow if grow in {"up", "down"} else "up",
            size=_clamp(_num(data.get("size"), 28.0), 10.0, 120.0),
            colour=_colour(data.get("color") or data.get("colour")),
            bg_colour=_colour(data.get("bgColor") or data.get("bg_colour"), "#000000"),
            bg_opacity=_clamp(_num(data.get("bgOpacity", data.get("bg_opacity")), 0.55), 0.0, 1.0),
            outline=_clamp(_num(data.get("outline"), 3.0), 0.0, 10.0),
            radius=_clamp(_num(data.get("radius"), 12.0), 0.0, 40.0),
            max_chars=int(_clamp(_num(data.get("maxChars"), 38), 12, 90)),
            uppercase=data.get("uppercase") is True,
            target_lang=str(data.get("targetLang") or "en")[:8],
        )

    def to_dict(self) -> dict:
        return {
            "enabled": self.enabled,
            "box": self.box.to_dict(),
            "anchor": self.anchor,
            "align": self.align,
            "grow": self.grow,
            "size": self.size,
            "color": self.colour,
            "bgColor": self.bg_colour,
            "bgOpacity": self.bg_opacity,
            "outline": self.outline,
            "radius": self.radius,
            "maxChars": self.max_chars,
            "uppercase": self.uppercase,
            "targetLang": self.target_lang,
        }


@dataclass(frozen=True)
class OverlayPlan:
    """Everything the renderer needs to reproduce the live layout."""

    version: int = 1
    source: dict = field(default_factory=dict)
    blur_enabled: bool = True
    zones: tuple[BlurZone, ...] = ()
    captions: CaptionPlan = field(default_factory=CaptionPlan)
    burn_blur: bool = True
    burn_captions: bool = True
    crf: int = 20
    preset: str = "medium"
    audio_mode: str = "mix"
    transcript: str = ""

    # -- construction ----------------------------------------------------
    @classmethod
    def from_dict(cls, data) -> "OverlayPlan":
        if not isinstance(data, dict):
            raise OverlayPlanError("an overlay plan must be a JSON object")
        kind = data.get("kind")
        if kind is not None and kind != "rednote-lens/overlay-plan":
            raise OverlayPlanError(f"unexpected plan kind: {kind!r}")

        source = data.get("source") if isinstance(data.get("source"), dict) else {}
        url = source.get("url") if isinstance(source.get("url"), str) else ""
        if url and not re.match(r"^https?://", url):
            raise OverlayPlanError("plan source URL must be http(s)")

        blur = data.get("blur") if isinstance(data.get("blur"), dict) else {}
        raw_zones = blur.get("zones") if isinstance(blur.get("zones"), list) else None
        if raw_zones is None:
            # No zones key at all: assume the classic bottom band.
            zones: tuple[BlurZone, ...] = (BlurZone(),)
        else:
            zones = tuple(
                BlurZone.from_dict(zone, index) for index, zone in enumerate(raw_zones[:MAX_ZONES])
            )

        export = data.get("export") if isinstance(data.get("export"), dict) else {}
        crf = int(_clamp(_num(export.get("crf"), 20), 12, 32))
        preset = export.get("preset") if export.get("preset") in {"veryfast", "fast", "medium", "slow"} else "medium"
        audio_mode = export.get("audioMode") if export.get("audioMode") in {"mix", "replace"} else "mix"
        transcript = data.get("transcript")
        transcript = transcript[:MAX_TRANSCRIPT_CHARS] if isinstance(transcript, str) else ""

        return cls(
            version=int(_clamp(_num(data.get("version"), 1), 1, 99)),
            source={
                "url": url[:500],
                "videoSrc": str(source.get("videoSrc") or "")[:2000],
                "title": str(source.get("title") or "")[:300],
                "width": int(_clamp(_num(source.get("width"), 0), 0, 20000)),
                "height": int(_clamp(_num(source.get("height"), 0), 0, 20000)),
            },
            blur_enabled=blur.get("enabled", True) is not False,
            zones=zones,
            captions=CaptionPlan.from_dict(data.get("captions")),
            burn_blur=export.get("burnBlur", True) is not False,
            burn_captions=export.get("burnCaptions", True) is not False,
            crf=crf,
            preset=preset,
            audio_mode=audio_mode,
            transcript=transcript,
        )

    @classmethod
    def from_json(cls, path: str | Path) -> "OverlayPlan":
        file_path = Path(path)
        try:
            payload = json.loads(file_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise OverlayPlanError(f"could not read overlay plan {file_path}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise OverlayPlanError(f"overlay plan is not valid JSON: {exc}") from exc
        return cls.from_dict(payload)

    # -- geometry --------------------------------------------------------
    @property
    def active_zones(self) -> list[BlurZone]:
        return [zone for zone in self.zones if zone.enabled]

    def region(self, width: int, height: int) -> CaptionRegion | None:
        """Union of the enabled bands, as the pixel region the renderer blurs."""
        if not self.blur_enabled or not self.active_zones or width <= 0 or height <= 0:
            return None
        rects = [zone.rect for zone in self.active_zones]
        union = Rect.union(rects)
        if union is None:
            return None
        x, y, w, h = union.to_pixels(width, height)
        if w < 16 or h < 16:
            raise OverlayPlanError("the blur band is too small to render")
        return CaptionRegion(x=x, y=y, w=w, h=h, confidence=1.0, source="overlay-plan")

    def blur_sigma(self, height: int) -> float:
        """Map the overlay's CSS blur radius (at 720p) to an FFmpeg sigma."""
        if not self.blur_enabled:
            return 0.0
        zones = self.active_zones
        if not zones:
            return 0.0
        radius = sum(zone.radius for zone in zones) / len(zones)
        scaled = radius * (max(1, height) / 720.0)
        # CSS blur(r) is a Gaussian with sigma ~= r / 2; FFmpeg gblur takes sigma.
        return _clamp(scaled / 2.0, 0.0, 60.0)

    def caption_metrics(self, width: int, height: int) -> dict:
        """Font size, ASS margins and wrap width for the burned-in captions."""
        captions = self.captions
        scale = max(1, height) / 720.0
        size = int(round(_clamp(captions.size * scale, 10, height * 0.16)))
        box = captions.box
        left = int(round(box.x * width))
        right = int(round((1.0 - (box.x + box.w)) * width))
        left = max(0, min(width // 3, left))
        right = max(0, min(width // 3, right))
        if captions.grow == "down":
            alignment = {"left": 7, "center": 8, "right": 9}[captions.align]
            margin_v = int(round(box.y * height))
        else:
            alignment = {"left": 1, "center": 2, "right": 3}[captions.align]
            margin_v = int(round((1.0 - box.y) * height))
        margin_v = max(0, min(height - size, margin_v))
        # Keep ~92% of the box width usable for glyphs.
        usable = max(20.0, box.w * width * 0.92)
        max_chars = int(max(12, min(90, usable / max(1.0, size * 0.52))))
        return {
            "font_size": size,
            "alignment": alignment,
            "margin_l": left,
            "margin_r": right,
            "margin_v": margin_v,
            "max_chars": max_chars,
            "border_style": 3 if captions.bg_opacity > 0.05 else 1,
            "primary_colour": ass_colour(captions.colour),
            "back_colour": ass_colour(captions.bg_colour, captions.bg_opacity),
            "outline": max(1.0, captions.outline * scale) if captions.bg_opacity <= 0.05 else max(2.0, size * 0.14),
        }

    # -- serialisation ---------------------------------------------------
    def to_dict(self) -> dict:
        return {
            "kind": "rednote-lens/overlay-plan",
            "version": self.version,
            "source": self.source,
            "blur": {"enabled": self.blur_enabled, "zones": [zone.to_dict() for zone in self.zones]},
            "captions": self.captions.to_dict(),
            "export": {
                "crf": self.crf,
                "preset": self.preset,
                "audioMode": self.audio_mode,
                "burnBlur": self.burn_blur,
                "burnCaptions": self.burn_captions,
            },
            "transcriptChars": len(self.transcript),
        }


def load_overlay_plan(path: str | Path | None) -> OverlayPlan | None:
    return None if path in (None, "") else OverlayPlan.from_json(path)
