#!/usr/bin/env python3
"""
make_edit.py — build a beat-synced anime highlight edit ("aura farming" style)
from the merged One Punch Man clip file, with an original synthesized track.

Pipeline
  1. scene-detect the source to find clip boundaries            -> shot candidates
  2. pick N candidates across the episode + build an energy arc   -> shot plan
  3. render each shot at 1080p with a rotating effect stack
     (punch-in crop-zoom, speed ramp, jitter shake, grade, chroma
      aberration, grain, vignette, letterbox, impact flash)
  4. concat, upscale to 4K (lanczos + unsharp), mux the synth track
  5. write <out>.mp4 (+ optional 720p preview)

Everything here is ffmpeg + pure-Python audio synthesis: no external music,
no third-party samples.

Usage:
  python3 make_edit.py --source full.mp4 --out edit.mp4 [--shots 28]
                       [--width 3840 --height 2160] [--preview]
"""
import argparse
import math
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import wave

# ---------------------------------------------------------------- ffmpeg setup
FFMPEG = os.environ.get("FFMPEG") or shutil.which("ffmpeg") or "ffmpeg"
FFPROBE = (os.environ.get("FFPROBE") or shutil.which("ffprobe")
           or (FFMPEG.rsplit("/", 1)[0] + "/ffprobe" if "/" in FFMPEG and os.path.exists(FFMPEG.rsplit("/", 1)[0] + "/ffprobe") else None)
           or "ffprobe")


def run(cmd, **kw):
    """Run a command, echo it, and fail loudly."""
    printable = " ".join(cmd if isinstance(cmd, list) else [cmd])
    print(f"$ {printable[:240]}{'…' if len(printable) > 240 else ''}", flush=True)
    p = subprocess.run(cmd, capture_output=True, text=True, **kw)
    if p.returncode != 0:
        sys.stderr.write(p.stdout[-4000:] + "\n" + p.stderr[-4000:] + "\n")
        raise SystemExit(f"command failed ({p.returncode})")
    return p.stdout


def _ffmpeg_info(path):
    """Parse `ffmpeg -i` stderr for duration and video size (no ffprobe needed)."""
    p = subprocess.run([FFMPEG, "-hide_banner", "-nostdin", "-i", path],
                       capture_output=True, text=True)
    txt = p.stderr
    dur = 0.0
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", txt)
    if m:
        dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    size = None
    m = re.search(r"Video:.*?,\s*(\d{2,5})x(\d{2,5})", txt)
    if m:
        size = (int(m.group(1)), int(m.group(2)))
    return dur, size


def probe_duration(path):
    if shutil.which(FFPROBE):
        try:
            out = run([FFPROBE, "-v", "error", "-show_entries", "format=duration",
                       "-of", "csv=p=0", path])
            if out.strip():
                return float(out.strip())
        except SystemExit:
            pass
    return _ffmpeg_info(path)[0]


def probe_size(path):
    if shutil.which(FFPROBE):
        try:
            out = run([FFPROBE, "-v", "error", "-select_streams", "v:0",
                       "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x", path])
            w, h = out.strip().split("x")[:2]
            return int(w), int(h)
        except SystemExit:
            pass
    return _ffmpeg_info(path)[1] or (1920, 1080)


# ------------------------------------------------------------------ audio bed
BPM = 146.0
SR = 48000


def env(t, decay):
    return math.exp(-t * decay)


def kick(buf, i0, sr, gain=1.0):
    n = int(0.42 * sr)
    for i in range(n):
        t = i / sr
        f = 128 * math.exp(-t * 26) + 44
        v = math.sin(2 * math.pi * f * t) * env(t, 7.5)
        v += 0.5 * math.sin(2 * math.pi * (f * 0.5) * t) * env(t, 12)
        if t < 0.012:
            v += 0.35 * (random.random() * 2 - 1) * (1 - t / 0.012)
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def snare(buf, i0, sr, gain=1.0):
    n = int(0.25 * sr)
    prev = 0.0
    for i in range(n):
        t = i / sr
        nz = random.random() * 2 - 1
        hp = nz - prev          # crude high-pass
        prev = nz
        v = 0.75 * hp * env(t, 22) + 0.45 * math.sin(2 * math.pi * 185 * t) * env(t, 30)
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def hat(buf, i0, sr, gain=1.0, open_=False):
    n = int((0.14 if open_ else 0.045) * sr)
    prev = 0.0
    for i in range(n):
        t = i / sr
        nz = random.random() * 2 - 1
        hp = nz - prev
        prev = nz
        v = hp * env(t, 16 if open_ else 70)
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def bass(buf, i0, sr, dur, freq, gain=1.0):
    n = int(dur * sr)
    for i in range(n):
        t = i / sr
        saw = 2 * ((freq * t) % 1.0) - 1
        sub = math.sin(2 * math.pi * freq * 0.5 * t)
        v = (0.55 * saw + 0.65 * sub) * min(1.0, t / 0.01) * env(t, 2.2)
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def riser(buf, i0, sr, dur, gain=1.0):
    n = int(dur * sr)
    prev = 0.0
    for i in range(n):
        p = i / n
        nz = random.random() * 2 - 1
        hp = nz - prev
        prev = nz
        v = hp * (p ** 2.2) * 0.8
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def impact(buf, i0, sr, gain=1.0):
    n = int(1.6 * sr)
    for i in range(n):
        t = i / sr
        f = 70 * math.exp(-t * 3.0) + 28
        v = math.sin(2 * math.pi * f * t) * env(t, 2.6)
        if t < 0.25:
            v += 0.4 * (random.random() * 2 - 1) * env(t, 14)
        s = i0 + i
        if s < len(buf):
            buf[s] += v * gain


def synth_track(path, seconds, seed=7):
    """Original 146 BPM phonk-ish bed: kick / snare / hats / bass / risers / impacts."""
    random.seed(seed)
    beat = 60.0 / BPM
    n = int(seconds * SR)
    buf = [0.0] * n

    # minor-key riff (A phrygian-ish), one bar per chord
    notes = [55.0, 55.0, 65.41, 49.0]          # A1 A1 C2 G1
    bar = 4 * beat
    bars = int(math.ceil(seconds / bar))

    for b in range(bars):
        t0 = b * bar
        root = notes[b % len(notes)]
        # drums: kick on 1 & the "and" of 2, snare on 2 & 4
        for k in (0.0, 1.5 * beat, 2.0 * beat, 3.5 * beat):
            kick(buf, int((t0 + k) * SR), SR, 0.95)
        for s in (1.0 * beat, 3.0 * beat):
            snare(buf, int((t0 + s) * SR), SR, 0.7)
        # hats: 8ths, accent on offbeat, open hat on last 8th
        for h in range(8):
            tt = t0 + h * beat / 2
            hat(buf, int(tt * SR), SR, 0.28 if h % 2 else 0.16, open_=(h == 7))
        # bass: driving 8ths with an octave jump
        for e in range(8):
            f = root * (2 if e in (3, 6) else 1)
            bass(buf, int((t0 + e * beat / 2) * SR), SR, beat / 2 * 0.92, f, 0.5)
        if b % 4 == 3:
            riser(buf, int((t0 + 2 * beat) * SR), SR, 2 * beat, 0.5)
        if b % 4 == 0 and b:
            impact(buf, int(t0 * SR), SR, 0.8)

    # soft clip + gentle top-end smoothing
    with wave.open(path, "w") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(SR)
        frames = bytearray()
        prevl = prevr = 0.0
        for v in buf:
            s = math.tanh(v * 1.25)
            s = 0.85 * s + 0.15 * (prevl + prevr) * 0.5
            prevl = prevr = s
            i16 = int(max(-1.0, min(1.0, s)) * 32000)
            frames += struct.pack("<hh", i16, i16)
        w.writeframes(bytes(frames))
    print(f"track: {path} ({seconds:.1f}s @ {BPM} BPM)")


# --------------------------------------------------------------- shot planning
def detect_cuts(src, scene=0.28):
    """Return timestamps of hard cuts (clip boundaries) in the source."""
    try:
        p = subprocess.run(
            [FFMPEG, "-hide_banner", "-nostdin", "-i", src,
             "-vf", f"select='gt(scene,{scene})',metadata=print:file=-",
             "-an", "-f", "null", "-"],
            capture_output=True, text=True, timeout=1800)
        times = [float(m) for m in re.findall(r"pts_time:([0-9.]+)", p.stdout)]
        times = sorted({round(t, 3) for t in times})
        print(f"scene detection: {len(times)} cuts")
        return times
    except Exception as e:                                    # pragma: no cover
        print("scene detection failed:", e)
        return []


def plan_shots(cuts, ep_duration, want, rng):
    """Pick shot starts + a duration/speed/effect profile per shot."""
    beat = 60.0 / BPM
    if len(cuts) >= max(8, want):
        # spread the picks across the whole episode so it isn't all one scene
        stride = max(1, len(cuts) // want)
        starts = [cuts[i] for i in range(0, len(cuts), stride)][:want]
    else:
        starts = [ep_duration * (i + 0.5) / want for i in range(want)]

    # energy arc: build (1 beat shots) -> drop (2 beats) -> spam (1 beat) -> settle
    plan = []
    for i, st in enumerate(starts):
        phase = i / max(1, len(starts) - 1)
        if phase < 0.18:                       # intro: longer, slower
            dur, speed, fx = 1.30, 0.55, ["mono", "zoom", "bars"]
        elif phase < 0.55:                     # build
            dur, speed, fx = 0.95, 1.0, ["zoom", "shake", "bars", "grain"]
        elif phase < 0.85:                     # drop: fast, aggressive
            dur, speed, fx = 0.62, 1.35, ["zoom", "shake", "chroma", "bars", "grain"]
        else:                                  # outro
            dur, speed, fx = 1.20, 0.5, ["mono", "zoom", "bars"]
        if rng.random() < 0.22:
            fx = fx + ["chroma"]
        # snap every cut to the beat grid so the montage lands on the drums
        beats = max(1, round(dur / beat))
        dur = round(beats * beat, 4)
        plan.append({"start": round(st + 0.12, 3), "dur": dur, "speed": speed,
                     "fx": sorted(set(fx)), "beats": beats})
    return plan


# ------------------------------------------------------------- per-shot render
def render_shot(src, shot, idx, work, w, h, bar_h):
    out = os.path.join(work, f"shot{idx:03d}.mp4")
    dur = shot["dur"]
    speed = shot["speed"]
    src_dur = dur * speed          # how much source to consume

    chain = [
        f"setpts=(PTS-STARTPTS)/{speed}",
        "fps=30",
        f"scale={int(w*1.2)}:-2:flags=lanczos",
        "setsar=1",
    ]
    # zoom curve: instant punch on the cut, then a slow drift in
    zoom = (f"min(0.17*(1-exp(-9*t))+0.05*min(t/{dur}\\,1),0.4)")
    if "zoom" in shot["fx"]:
        chain.append(
            f"crop=w='trunc({int(w*1.2)}*(1-{zoom})/2)*2'"
            f":h='trunc({int(h*1.2)}*(1-{zoom})/2)*2'"
            ":x='(iw-ow)/2':y='(ih-oh)/2'"
        )
    chain.append(f"scale={w}:{h}:flags=lanczos")
    chain.append("setsar=1")

    if "shake" in shot["fx"]:
        chain += [f"pad={w+48}:{h+48}:24:24",
                  f"crop={w}:{h}:"
                  f"x='24+20*sin(2*PI*t*11)':y='24+20*cos(2*PI*t*8)'"]

    if "mono" in shot["fx"]:
        chain += ["hue=s=0", "eq=contrast=1.34:brightness=0.01:gamma=0.96",
                  "colorbalance=bs=0.12:bm=0.03"]
    else:
        chain += ["eq=contrast=1.18:brightness=0.005:saturation=1.32",
                  "colorbalance=rs=0.05:bs=0.06"]

    if "chroma" in shot["fx"]:
        chain += ["rgbashift=rh=3:bh=-3", "rgbashift=rv=2:bv=-2"]

    chain += ["noise=alls=12:allf=t", "vignette=PI/4.6"]

    # impact flash on the first frames of the aggressive shots
    if shot.get("beats", 0) <= 2 and "mono" not in shot["fx"]:
        flash = "white@0.85" if "chroma" in shot["fx"] else "0xff3b3b@0.55"
        chain.append(f"drawbox=x=0:y=0:w=iw:h=ih:color={flash}:t=fill:"
                     f"enable='lt(t,0.045)'")

    if bar_h > 0:
        chain += [f"drawbox=x=0:y=0:w=iw:h={bar_h}:color=black@1:t=fill",
                  f"drawbox=x=0:y=ih-{bar_h}:w=iw:h={bar_h}:color=black@1:t=fill"]

    chain += ["format=yuv420p"]

    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
         "-ss", f"{shot['start']:.3f}", "-t", f"{src_dur:.3f}", "-i", src,
         "-an", "-vf", ",".join(chain), "-r", "30",
         "-c:v", "libx264", "-preset", "veryfast", "-crf", "17",
         "-pix_fmt", "yuv420p", out])
    return out


def solid_clip(path, seconds, color, w, h, fontfile=None, text=None):
    vf = [f"scale={w}:{h}", "format=yuv420p"]
    if text:
        vf = [
            f"drawtext=fontfile={fontfile}:text='{text}':fontcolor=0xff2b2b:"
            f"fontsize={int(h*0.14)}:x=(w-tw)/2+6:y=(h-th)/2+3",
            f"drawtext=fontfile={fontfile}:text='{text}':fontcolor=0x2bd7ff:"
            f"fontsize={int(h*0.14)}:x=(w-tw)/2-6:y=(h-th)/2-3",
            f"drawtext=fontfile={fontfile}:text='{text}':fontcolor=white:"
            f"fontsize={int(h*0.14)}:x=(w-tw)/2:y=(h-th)/2",
            f"scale={w}:{h}",
            "format=yuv420p",
        ]
    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "lavfi", "-i", f"color=c={color}:s={w}x{h}:r=30:d={seconds}",
         "-vf", ",".join(vf), "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "17", "-pix_fmt", "yuv420p", path])
    return path


def find_font():
    for p in ("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
              "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
              "/usr/share/fonts/TTF/DejaVuSans-Bold.ttf"):
        if os.path.exists(p):
            return p
    return None


# ------------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--source", required=True)
    ap.add_argument("--out", default="edit.mp4")
    ap.add_argument("--shots", type=int, default=28)
    ap.add_argument("--width", type=int, default=3840)
    ap.add_argument("--height", type=int, default=2160)
    ap.add_argument("--work", default="build")
    ap.add_argument("--seed", type=int, default=11)
    ap.add_argument("--title", default="SAITAMA")
    ap.add_argument("--preview", action="store_true", help="also write a 720p preview")
    ap.add_argument("--no-4k", action="store_true", help="skip the 4K upscale (faster)")
    ap.add_argument("--track-only", action="store_true")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    os.makedirs(args.work, exist_ok=True)
    tw, th = 1920, 1080                      # shots render at 1080p
    bar_h = int(th * 0.055)

    ep_dur = probe_duration(args.source)
    sw, sh = probe_size(args.source)
    print(f"source: {args.source} {sw}x{sh} {ep_dur/60:.1f} min")

    cuts = detect_cuts(args.source)
    plan = plan_shots(cuts, ep_dur, args.shots, rng)
    total = sum(s["dur"] for s in plan) + 3.2          # + title/outro cards

    track = os.path.join(args.work, "track.wav")
    synth_track(track, total + 1.5, seed=args.seed)
    if args.track_only:
        return

    # title card -> shots -> outro card
    font = find_font()
    parts = []
    parts.append(solid_clip(os.path.join(args.work, "card_in.mp4"), 1.7, "black",
                            tw, th, font, args.title))
    for i, shot in enumerate(plan):
        print(f"shot {i+1}/{len(plan)}  t={shot['start']:.2f}s  dur={shot['dur']}s "
              f"speed={shot['speed']}  fx={'+'.join(shot['fx'])}", flush=True)
        parts.append(render_shot(args.source, shot, i, args.work, tw, th, bar_h))
    parts.append(solid_clip(os.path.join(args.work, "card_out.mp4"), 1.5, "black",
                            tw, th, font, "AURA"))

    with open(os.path.join(args.work, "concat.txt"), "w") as f:
        for p in parts:
            f.write(f"file '{os.path.basename(p)}'\n")
    stitched = os.path.join(args.work, "stitched.mp4")
    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
         "-f", "concat", "-safe", "0", "-i", os.path.join(args.work, "concat.txt"),
         "-c", "copy", stitched])

    # final: optional 4K upscale + grade, mux the track with a loud master chain
    video_chain = []
    if not args.no_4k:
        video_chain += [f"scale={args.width}:{args.height}:flags=lanczos",
                        "unsharp=5:5:0.55:5:5:0.0"]
    video_chain += ["format=yuv420p"]

    afilter = ("highpass=f=28,"
               "equalizer=f=62:t=q:w=1.0:g=5,"
               "equalizer=f=2600:t=q:w=1.4:g=2.5,"
               "equalizer=f=9000:t=q:w=1.0:g=2,"
               "acompressor=threshold=-18dB:ratio=3:attack=6:release=140,"
               "loudnorm=I=-9:TP=-1.0:LRA=9")

    run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
         "-i", stitched, "-i", track,
         "-map", "0:v:0", "-map", "1:a:0",
         "-vf", ",".join(video_chain),
         "-af", afilter,
         "-c:v", "libx264", "-preset", "medium", "-crf", "20",
         "-profile:v", "high", "-level", "5.1", "-pix_fmt", "yuv420p",
         "-c:a", "aac", "-b:a", "256k", "-ar", "48000",
         "-shortest", "-movflags", "+faststart",
         "-metadata", "title=", "-metadata", "comment=",
         args.out])

    if args.preview:
        prev = os.path.splitext(args.out)[0] + "-720p.mp4"
        run([FFMPEG, "-hide_banner", "-loglevel", "error", "-nostdin",
             "-i", args.out, "-vf", "scale=-2:720",
             "-c:v", "libx264", "-preset", "veryfast", "-crf", "26",
             "-maxrate", "1500k", "-bufsize", "3000k",
             "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", prev])
        print("preview:", prev)

    print("done:", args.out, f"({os.path.getsize(args.out)/1048576:.1f} MB)")


if __name__ == "__main__":
    main()
