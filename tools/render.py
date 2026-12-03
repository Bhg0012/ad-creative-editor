"""Assemble a finished ad from an edit decision list (EDL) with ffmpeg.

The EDL is a small YAML file Claude writes per ad (see `edl_example()` or
`--example`). render.py turns it into:
    work/cuts/<name>_master.mp4   graded, mixed, loudness-normalized, no captions
    exports/<name>.mp4            final with burned-in captions (if a words.json is given)
    exports/<name>.render.json    timeline sidecar: every clip, overlay, graphic, and text

Pipeline (each step is a plain ffmpeg call so failures are easy to read):
    1. Each A-roll clip becomes a normalized segment: trim, reframe to the target
       ratio around a focus point (face-detected when `focus: auto`), optional
       punch-in or slow push, constant frame rate, SDR, 48 kHz stereo. Clips with
       `tighten` get their internal silences shortened (gaps, never words).
    2. Segments and the end card are concatenated.
    3. One composite pass adds B-roll overlays, the headline hook text, lower
       third, voice processing, ducked music, and SFX.
    4. Two-pass loudnorm to config `audio.target_lufs`, then captions are burned
       with the final encode settings.

Usage:
    .venv/bin/python tools/render.py --example > work/edl/my_ad.yaml
    .venv/bin/python tools/render.py work/edl/my_ad.yaml --proxy          # rough cut, 540 px, timecode
    .venv/bin/python tools/render.py work/edl/my_ad.yaml                  # master, then prints next step
    .venv/bin/python tools/render.py work/edl/my_ad.yaml --captions work/transcripts/my_ad_master.words.json
    .venv/bin/python tools/render.py work/edl/my_ad.yaml --captions auto  # transcribes the master itself
    .venv/bin/python tools/render.py work/edl/my_ad.yaml --ratio 4:5      # same cut reframed for Feed
"""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (ROOT, RESOLUTIONS, SAFE_ZONES, audio_stream, display_size, even, ffmpeg,  # noqa: E402
                    find_font, fps as parse_fps, is_hdr, load_config, load_yaml, probe, run_ffmpeg,
                    safe_box, video_stream)

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".heic"}
RATIO_TOKEN = {"9:16": "9x16", "4:5": "4x5", "1:1": "1x1"}

ENC_INTER = ["-c:v", "libx264", "-preset", "fast", "-crf", "16", "-pix_fmt", "yuv420p"]
ENC_FINAL = ["-c:v", "libx264", "-preset", "slow", "-crf", "18", "-profile:v", "high", "-pix_fmt", "yuv420p"]
ENC_PROXY = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "28", "-pix_fmt", "yuv420p", "-g", "30", "-keyint_min", "30"]
AUD_ENC = ["-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2"]
AUD_NORM = "aresample=48000:async=1,aformat=sample_fmts=fltp:channel_layouts=stereo"
HDR_TO_SDR = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
              "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")

CUT_FADE = 0.03  # seconds of audio fade at each cut boundary

DEFAULTS = {
    "hook_text_seconds": 3.0,
    "end_card_seconds": 2.5,
    "music_gain_db": -18.0,
    "music_fade_out": 1.0,
    "duck": True,
    "tighten_keep": 0.12,      # silence left on each side of a tightened gap, seconds
    "voice_highpass_hz": 80,
    "voice_denoise": False,
    "snap_cuts": 0.08,         # seconds a cut edge may move to land on the quietest 10 ms (0 disables)
    "snap_floor_db": -40.0,    # dBFS that counts as quiet at a cut edge
    "audio_crossfade": 0.02,   # half-width of the equal-power audio crossfade at every seam, seconds (0 = old fade-to-silence)
    "voice_lowpass_hz": 15000,
    "voice_compress": "light",  # light (2:1 at -20 dB) | medium (2.5:1 at -18 dB, the old setting) | off
    "music_under_voice_lu": 20, # music bed sits this many LU under the voice (when gain_db is not set)
    "music_voice_dip_db": 4,    # EQ dip in the voice presence band (around 2 kHz) on the music (house setting)
}


def edl_example() -> str:
    return """# Edit decision list for one ad. Paths are relative to the repo root.
name: HSV_reviews_lostjobs_question_30s_9x16_v1
ratio: "9:16"                 # 9:16 Reels/Stories, 4:5 Feed. Override with --ratio.
hook_text: "Huntsville roofers: 9 reviews?"   # on screen from frame 1, max ~7 words; *word* turns accent
hook_variant: dark            # dark | light (white box, black text) | clean (no box, soft shadow; add hook_kicker and hook_sub lines)  hook_uppercase: true for ALL CAPS
hook_text_seconds: 3
progress_bar: true            # thin brand-gradient bar across the top for the whole ad (retention device)
punches: [9.4, 15.2]          # quick 1.07x zoom punches on these key words
split: {style: panel}         # optional: speaker in a rounded, inset panel with a brand glow instead of a full-width band (margin, radius, glow colour); {style: stack} = light stacked layout: white dotted stage card on top, speaker card below, duo captions in the seam
clips:                        # A-roll in timeline order; in/out are seconds in the source. `layout: split` puts the
                              # speaker in a bottom band over the brand backdrop and gives graphics the stage above (position: stage)
  - {src: raw/take3.mov, in: 12.40, out: 15.90, zoom: 1.0, focus: auto, slot: hook}   # slot: a name variants can swap
  - {src: raw/take3.mov, in: 21.10, out: 26.75, zoom: 1.10, tighten: 0.45, layout: split, skip: [[22.40, 22.71]]}   # skip: source ranges to drop (an um, a false start); tools/fillers.py --apply finds them
  - {src: raw/take5.mov, in: 3.00, out: 8.20, push: 1.08}   # slow push from 1.0 to 1.08
  - {src: raw/screenshot.png, duration: 2.5, push: 1.12}    # still image, Ken Burns push
broll:                        # picture-only overlays on the timeline; the voice continues
  - {src: raw/phone_text.mov, at: 6.0, duration: 2.5, src_in: 0.0, label: "A text goes out"}
  - {src: raw/screen_recording.mov, at: 9.0, duration: 4.0, speaker_inset: {w: 0.40, x: 0.76, y: 0.70}}  # screen full frame, speaker in a corner inset
  - {src: raw/review_screenshot.heic, at: 14.0, duration: 2.0, pip: {w: 0.72, x: 0.5, y: 0.40, stamp: "Old way", highlight: {x: 0.05, y: 0.42, w: 0.9, h: 0.06}}}  # inset with a slammed stamp and a highlight band
callouts:                     # short on-screen text mid-video: a number, a re-hook, a label (rendered as animated cards)
  - {text: "$4,800 roof job (example)", at: 9.0, duration: 2.0, position: center, accent: true}
plates:                       # richer motion graphics (tools/plates.py): stat, compare, card, step, grid, before_after, chips, frame_label, label, pip
  - {type: compare, title: "Same work. Different phone.", left: {label: You, value: 9}, right: {label: "The other guy", value: 140}, note: "Google reviews (example)", at: 4.0, duration: 3.0, position: stage}
  - {type: takeover, text: "*Nine*\nreviews.", sub: "example", bg: dark, at: 7.5, duration: 1.3}       # one giant word, max 3 per ad
  - {type: strike, title: "What everyone tries", items: ["Asking in person", "A sign at the counter", "Hoping"], answer: "A text, the same day", at: 9.0, duration: 4.0}
  - {type: stat, value: 4095186, label: "views (example)", at: 12.0, duration: 2.5}      # counts up with commas
  - {type: step, number: "01", text: "We text your customers", at: 8.0, duration: 2.5}   # numbered step pill at the top
  - {type: grid, src: raw/take3.mov, count: 12, text: "cuts found", tag: cut, at: 14.0, duration: 3.0}   # thumbnails from a clip
  - {type: before_after, label: "Dead space", bad: true, from: "12.5s", to: "4.9s", sub: "pauses removed", at: 17.0, duration: 2.5}
  - {type: chips, title: "What you *get*", items: [{text: Texts, sub: automatic}, {text: Replies, sub: written for you}, {text: Report, sub: monthly}], at: 19.5, duration: 3.0}
  - {type: frame_label, text: "Raw footage", timecode_from: 12.0, at: 2.0, duration: 2.0}   # corner brackets + REC tag
  - {type: label, text: "THE *MOTION* GRAPHICS", variant: boxes, position: lower, at: 22.0, duration: 2.0}
  - {type: card, title: "You get", items: ["Review requests sent for you", "Replies written for you", "Monthly report by text"], at: 24.0, duration: 3.5}
lower_third: {text: "Bruce, Auburn AL", at: 1.0, duration: 3.0}
look: {contrast: 1.04, saturation: 1.08, sharpen: true}   # optional light grade on A-roll only; add temperature: 5200 (warm) and vignette: 0.35 for the dim evening-room look
music: {src: audio/music/track.mp3, gain_db: -18, duck: true, fade_out: 1.0}
sfx:
  - {src: audio/sfx/whoosh.wav, at: 6.0, gain_db: -12}
end_card: {headline: "More reviews. More calls.", text: "Tap Learn More", subtext: "Huntsville contractors", seconds: 2.5, logo: true}
"""


# ---------- EDL ----------

def batch_dir_of(path: Path) -> Path:
    """The enclosing batch folder (has BATCH.md), else the file's own folder."""
    d = path.resolve().parent
    while d != d.parent:
        if (d / "BATCH.md").exists():
            return d
        d = d.parent
    return path.resolve().parent


def resolve(path: str, edl_dir: Path) -> Path:
    """Relative paths are tried against the repo root, the batch folder, the EDL folder, then cwd."""
    p = Path(path).expanduser()
    for base in (ROOT, batch_dir_of(edl_dir / "x"), edl_dir, Path.cwd()):
        cand = p if p.is_absolute() else base / p
        if cand.exists():
            return cand
    raise SystemExit(f"EDL references a file that does not exist: {path}")


def heic_to_png(src: Path, cache: Path) -> Path:
    """iPhone photos arrive as HEIC, which this ffmpeg cannot read. Convert once (pillow-heif, or sips on macOS)."""
    cache.mkdir(parents=True, exist_ok=True)
    out = cache / f"{src.stem}.png"
    if out.exists() and out.stat().st_mtime >= src.stat().st_mtime:
        return out
    try:
        import pillow_heif
        from PIL import Image

        pillow_heif.register_heif_opener()
        img = Image.open(src)
        img = img.convert("RGB")
        from PIL import ImageOps
        ImageOps.exif_transpose(img).save(out)
        return out
    except ImportError:
        pass
    import shutil as _sh
    if _sh.which("sips"):
        subprocess.run(["sips", "-s", "format", "png", str(src), "--out", str(out)], check=True, capture_output=True)
        return out
    raise SystemExit(f"{src}: HEIC needs pillow-heif (.venv/bin/pip install pillow-heif) or macOS sips.")


def load_edl(path: Path, ratio_override: str | None = None) -> dict:
    edl = load_yaml(path)
    if not edl.get("name"):
        raise SystemExit("EDL needs a `name` (use the naming convention from the ad-batch skill).")
    if not edl.get("clips"):
        raise SystemExit("EDL needs at least one entry under `clips`.")
    ratio = ratio_override or str(edl.get("ratio") or "9:16")
    if ratio not in SAFE_ZONES:
        raise SystemExit(f"ratio {ratio!r} must be one of {list(SAFE_ZONES)}")
    edl["ratio"] = ratio
    edl["_path"] = str(path.resolve())
    name = edl["name"]
    for other, tok in RATIO_TOKEN.items():
        if other != ratio and f"_{tok}_" in name:
            name = name.replace(f"_{tok}_", f"_{RATIO_TOKEN[ratio]}_")
    edl["name"] = name
    edl_dir = path.resolve().parent
    for c in edl["clips"] + (edl.get("broll") or []):
        c["path"] = resolve(c["src"], edl_dir)
        if c["path"].suffix.lower() == ".heic":
            c["path"] = heic_to_png(c["path"], batch_dir_of(path) / "work" / "cuts" / "heic")
    for c in edl["clips"]:
        still = c["path"].suffix.lower() in IMAGE_EXT
        c["still"] = still
        if still:
            if not c.get("duration"):
                raise SystemExit(f"{c['src']}: a still image needs `duration`.")
            c["in"], c["out"] = 0.0, float(c["duration"])
        else:
            if "in" not in c or "out" not in c or float(c["out"]) <= float(c["in"]):
                raise SystemExit(f"{c['src']}: needs `in` and `out` with out > in.")
            c["in"], c["out"] = float(c["in"]), float(c["out"])
    for b in edl.get("broll") or []:
        b["still"] = b["path"].suffix.lower() in IMAGE_EXT
        if "at" not in b or "duration" not in b:
            raise SystemExit(f"broll {b['src']}: needs `at` and `duration`.")
    if edl.get("music"):
        # `music` is one bed ({src, gain_db, duck, fade_out}) or a list of sections
        # ([{src, at, until, src_in, gain_db, fade_in, fade_out}]) e.g. a suspense bed under the hook, then the main bed.
        sections = edl["music"] if isinstance(edl["music"], list) else [edl["music"]]
        for m in sections:
            m["path"] = resolve(m["src"], edl_dir)
    for s in edl.get("sfx") or []:
        s["path"] = resolve(s["src"], edl_dir)
    return edl


# ---------- geometry ----------

def ratio_of_size(w: int, h: int) -> str:
    """Exact 'w:h' ratio string for a pixel size (used for picture-in-picture segments of any shape)."""
    return f"{w}:{h}"


def crop_box(src_w: int, src_h: int, ratio: str, focus: tuple[float, float], zoom: float) -> tuple[int, int, int, int]:
    """(w, h, x, y) of the largest `ratio` box in the source, centered on focus, divided by zoom."""
    a, b = (int(x) for x in ratio.split(":"))
    cw = min(src_w, src_h * a / b)
    ch = cw * b / a
    cw, ch = cw / max(zoom, 1.0), ch / max(zoom, 1.0)
    x = min(max(focus[0] * src_w - cw / 2, 0), src_w - cw)
    y = min(max(focus[1] * src_h - ch / 2, 0), src_h - ch)
    return max(2, even(cw)), max(2, even(ch)), even(x), even(y)


def pick_resolution(ratio: str, crop_w: int) -> tuple[int, int]:
    """1440-class when the reframed source is at least 1440 px wide, else 1080-class. Never upscale soft footage."""
    big, small = RESOLUTIONS[ratio]
    return big if crop_w >= big[0] else small


def pick_fps(sources: list[dict]) -> int:
    for s in sources:
        if s.get("still"):
            continue
        f = parse_fps(s["vstream"].get("avg_frame_rate", "0/1")) or parse_fps(s["vstream"].get("r_frame_rate", "0/1"))
        if 23 <= f <= 26:
            return 25 if f > 24.5 else 24
        return 30
    return 30


YUNET = Path(__file__).resolve().parent / "models" / "face_detection_yunet_2023mar.onnx"


def face_detector():
    """Return a callable(gray_or_bgr ndarray) -> list of (x, y, w, h), or None if OpenCV is missing."""
    try:
        import cv2
    except ImportError:
        return None
    if hasattr(cv2, "FaceDetectorYN") and YUNET.exists():
        try:
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)   # hide the "graph engine" notice
        except AttributeError:
            pass
        det = cv2.FaceDetectorYN.create(str(YUNET), "", (320, 320), 0.6, 0.3, 200)

        def yunet(img):
            h, w = img.shape[:2]
            det.setInputSize((w, h))
            if img.ndim == 2:
                img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
            _, faces = det.detect(img)
            return [tuple(int(v) for v in f[:4]) for f in (faces if faces is not None else [])]
        return yunet
    if hasattr(cv2, "CascadeClassifier"):
        cascade = cv2.CascadeClassifier(cv2.data.haarcascades + "haarcascade_frontalface_default.xml")

        def haar(img):
            if img.ndim == 3:
                img = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
            return [tuple(int(v) for v in f) for f in cascade.detectMultiScale(img, 1.1, 4, minSize=(40, 40))]
        return haar
    return None


def auto_focus(path: Path, t_in: float, t_out: float, samples: int = 5) -> tuple[float, float]:
    """Median face center (fractions of width/height) across a few frames. Falls back to upper-center."""
    detect = face_detector()
    if detect is None:
        print("WARNING: no face detector (OpenCV missing); using upper-center focus")
        return (0.5, 0.42)
    import numpy as np

    w, h = display_size(video_stream(probe(path)))
    sw = 640
    sh = even(h * sw / w)
    centers = []
    for i in range(samples):
        t = t_in + (t_out - t_in) * (i + 0.5) / samples
        res = subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{t:.3f}", "-i", str(path), "-frames:v", "1",
                              "-vf", f"scale={sw}:{sh}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                             capture_output=True)
        if len(res.stdout) < sw * sh * 3:
            continue
        img = np.frombuffer(res.stdout[: sw * sh * 3], np.uint8).reshape(sh, sw, 3)
        faces = detect(img)
        if faces:
            x, y, fw, fh = max(faces, key=lambda f: f[2] * f[3])
            centers.append(((x + fw / 2) / sw, (y + fh / 2) / sh))
    if not centers:
        return (0.5, 0.42)
    xs, ys = sorted(c[0] for c in centers), sorted(c[1] for c in centers)
    return (xs[len(xs) // 2], ys[len(ys) // 2])


# ---------- silence tightening ----------

def silences(path: Path, t_in: float, t_out: float, min_len: float, noise_db: float = -38.0) -> list[tuple[float, float]]:
    # silencedetect reports at info level, so raise verbosity for this call only.
    res = run_ffmpeg(["-v", "info", "-ss", f"{t_in:.3f}", "-t", f"{t_out - t_in:.3f}", "-i", str(path), "-vn",
                      "-af", f"silencedetect=n={noise_db}dB:d={min_len}", "-f", "null", "-"], check=False)
    starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", res.stderr)]
    ends = [float(x) for x in re.findall(r"silence_end: (-?[\d.]+)", res.stderr)]
    out = []
    for s, e in zip(starts, ends):
        out.append((t_in + max(s, 0.0), t_in + e))
    return out


SNAP_RATE = 16000
SNAP_WIN_S = 0.010   # 10 ms RMS frames


def clip_rms(path: Path, t_in: float, t_out: float, margin: float = 0.3):
    """10 ms RMS envelope (dBFS) of a clip's audio from t_in - margin to t_out + margin, plus its start time."""
    import numpy as np

    a0 = max(0.0, t_in - margin)
    raw = subprocess.run([ffmpeg(), "-nostdin", "-v", "error", "-ss", f"{a0:.3f}", "-t", f"{(t_out + margin) - a0:.3f}", "-i", str(path),
                          "-vn", "-ac", "1", "-ar", str(SNAP_RATE), "-f", "s16le", "-"], capture_output=True).stdout
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    win = int(SNAP_RATE * SNAP_WIN_S)
    n = len(a) // win
    if n < 3:
        return None, a0
    rms = np.sqrt(np.mean(a[: n * win].reshape(n, win) ** 2, axis=1))
    return 20 * np.log10(np.maximum(rms, 1e-6)), a0


def snap_edge(env, env_t0: float, t: float, kind: str, window: float, floor_db: float) -> float:
    """Move a cut edge to the nearest quiet 10 ms frame, searching mostly outward (in-points earlier, out-points later)
    so a cut never lands on the onset or tail of a word. Transcript word times drift +/-150 ms; the waveform does not."""
    import numpy as np

    if env is None:
        return t
    lo, hi = (t - window, t + window * 0.3) if kind == "in" else (t - window * 0.3, t + window)
    i0 = max(0, int((lo - env_t0) / SNAP_WIN_S))
    i1 = min(len(env), int((hi - env_t0) / SNAP_WIN_S) + 1)
    if i1 - i0 < 2:
        return t
    seg = env[i0:i1]
    # the frame at the edge itself: already quiet means nothing to fix
    ic = int((t - env_t0) / SNAP_WIN_S)
    if 0 <= ic < len(env) and env[ic] <= floor_db:
        return t
    j = int(np.argmin(seg))
    if seg[j] > floor_db + 12:
        return t   # no quiet spot nearby (continuous speech): leave it, QA will flag a hot seam
    return round(env_t0 + (i0 + j + 0.5) * SNAP_WIN_S, 3)


def cut_ranges(c: dict, keep: float, cfg: dict) -> list[tuple[float, float]]:
    """The kept source ranges of one A-roll clip: pause tightening, filler skips, then edges snapped to the waveform."""
    ranges = [(c["in"], c["out"])]
    if c.get("still"):
        return ranges
    if c.get("tighten"):
        ranges = tighten_ranges(c["in"], c["out"], silences(c["path"], c["in"], c["out"], float(c["tighten"])), keep)
    ranges = apply_skips(ranges, c.get("skip"))
    win = c.get("snap", (cfg.get("edit") or {}).get("snap_cuts", DEFAULTS["snap_cuts"]))
    if win and c.get("astream") is not None and ranges:
        env, t0 = clip_rms(c["path"], ranges[0][0], ranges[-1][1], margin=float(win) + 0.05)
        floor = float((cfg.get("edit") or {}).get("snap_floor_db") or DEFAULTS["snap_floor_db"])
        snapped = []
        for a, b in ranges:
            a2 = max(0.0, snap_edge(env, t0, a, "in", float(win), floor))
            b2 = snap_edge(env, t0, b, "out", float(win), floor)
            if snapped and a2 < snapped[-1][1]:
                a2 = snapped[-1][1]
            if b2 - a2 > 0.05:
                snapped.append((a2, b2))
        ranges = snapped or ranges
    return ranges


def apply_skips(ranges: list[tuple[float, float]], skips: list, pad: float = 0.03) -> list[tuple[float, float]]:
    """Remove `skips` ([[a, b], ...] in source seconds, e.g. filler words from tools/fillers.py) from kept ranges."""
    for sk in skips or []:
        a, b = float(sk[0]) - pad, float(sk[1]) + pad
        nxt = []
        for x, y in ranges:
            if b <= x or a >= y:
                nxt.append((x, y))
                continue
            if a > x:
                nxt.append((x, a))
            if b < y:
                nxt.append((b, y))
        ranges = nxt
    return [(x, y) for x, y in ranges if y - x > 0.05]


def tighten_ranges(t_in: float, t_out: float, gaps: list[tuple[float, float]], keep: float) -> list[tuple[float, float]]:
    """Cut the middle out of each internal silence, leaving `keep` seconds on each side. Edges are left alone."""
    ranges, cur = [], t_in
    for s, e in gaps:
        if s <= t_in + keep or e >= t_out - keep:
            continue  # a pause at the very start or end is a cut point, not a gap to tighten
        if (e - s) <= 2 * keep:
            continue
        ranges.append((cur, s + keep))
        cur = e - keep
    ranges.append((cur, t_out))
    return [(a, b) for a, b in ranges if b - a > 0.05]


# ---------- segments ----------

def look_filter(look: dict | None) -> str | None:
    """Optional light grade: eq (contrast, brightness, saturation) and a gentle unsharp."""
    if not look:
        return None
    parts = []
    eq = []
    for key in ("contrast", "brightness", "saturation", "gamma"):
        if look.get(key) is not None:
            eq.append(f"{key}={float(look[key])}")
    if eq:
        parts.append("eq=" + ":".join(eq))
    if look.get("temperature"):
        # kelvin; below 6500 warms the image (the dim, warm "evening apartment" look of reference 4 is about 5200)
        parts.append(f"colortemperature=temperature={int(look['temperature'])}:mix=0.85")
    if look.get("vignette"):
        v = look["vignette"]
        strength = 0.35 if v is True else max(0.05, min(1.0, float(v)))
        parts.append(f"vignette=angle=PI/{4 + 6 * (1 - strength):.2f}:mode=forward")
    if look.get("sharpen"):
        parts.append("unsharp=5:5:0.6:5:5:0.0")
    return ",".join(parts) or None


SETTLE_S = 0.25   # seconds a settle cut takes to come to rest


def video_filters(src_w: int, src_h: int, hdr: bool, ratio: str, out_w: int, out_h: int, fps: int,
                  focus: tuple[float, float], zoom: float, push: float | None, duration: float,
                  look: dict | None = None, settle: float | None = None) -> str:
    f = []
    if hdr:
        f.append(HDR_TO_SDR)
    cw, ch, x, y = crop_box(src_w, src_h, ratio, focus, zoom)
    f.append(f"crop={cw}:{ch}:{x}:{y}")
    if push and push > 1.0:
        # Slow push from 1.0 to `push` over the clip: scale grows per frame, a fixed center crop keeps the size.
        # (zoompan on video input is slow and memory hungry; scale with eval=frame is cheap.)
        d = max(duration, 0.1)
        grow = f"(1+({push - 1:.4f})*min(t,{d:.3f})/{d:.3f})"
        f.append(f"scale=w='trunc({out_w}*{grow}/2)*2':h='trunc({out_h}*{grow}/2)*2':eval=frame")
        f.append(f"crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2")
    elif settle and settle > 1.0:
        # Settle cut: the clip opens pushed in by `settle` and eases back to its framing over SETTLE_S.
        # Reads as a deliberate motion cut instead of a static jump, the way modern editors cut talking heads.
        ease = f"(1-pow(1-min(t,{SETTLE_S})/{SETTLE_S},3))"   # cubic ease-out
        grow = f"(1+({settle - 1:.4f})*(1-{ease}))"
        f.append(f"scale=w='trunc({out_w}*{grow}/2)*2':h='trunc({out_h}*{grow}/2)*2':eval=frame")
        f.append(f"crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2")
    else:
        f.append(f"scale={out_w}:{out_h}")
    lf = look_filter(look)
    if lf:
        f.append(lf)
    f += [f"fps={fps}", "setsar=1", "format=yuv420p"]
    return ",".join(f)


SPLIT_BAND = 0.4375   # the speaker band in `layout: split` is the bottom 43.75% of the frame (840 of 1920)


def render_segment(clip: dict, t_in: float, t_out: float, out: Path, ratio: str, out_w: int, out_h: int,
                   fps: int, enc: list[str], focus: tuple[float, float], timecode_from: float | None = None,
                   font: str | None = None, backdrop: Path | None = None, panel: dict | None = None) -> None:
    v = clip["vstream"]
    src_w, src_h = display_size(v)
    dur = t_out - t_in
    split = clip.get("layout") == "split" and backdrop is not None
    if split and panel:
        # Panel style: the speaker sits in a rounded, inset panel with a soft brand glow behind it (reference 5).
        pw, ph, px, py = panel["w"], panel["h"], panel["x"], panel["y"]
        vf = video_filters(src_w, src_h, is_hdr(v), f"{pw}:{ph}", pw, ph, fps, (focus[0], min(focus[1] + 0.08, 0.6)),
                           float(clip.get("zoom") or 1.0), clip.get("push"), dur, clip.get("_look"), clip.get("_settle"))
        vf = (f"[0:v]{vf},format=rgba[band];[2:v]format=gray[pm];[band][pm]alphamerge[bandr];"
              f"[1:v][3:v]overlay=x={px - panel['pad']}:y={py - panel['pad']}:shortest=1[bg];[bg][bandr]overlay=x={px}:y={py}:shortest=1,format=yuv420p")
    elif split:
        # The speaker lives in a band at the bottom; the graphics stage above sits on the brand backdrop.
        band_h = even(out_h * SPLIT_BAND)
        band_ratio = f"{out_w}:{band_h}"
        vf = video_filters(src_w, src_h, is_hdr(v), band_ratio, out_w, band_h, fps, (focus[0], min(focus[1] + 0.08, 0.6)),
                           float(clip.get("zoom") or 1.0), clip.get("push"), dur, clip.get("_look"), clip.get("_settle"))
        vf = f"[0:v]{vf}[band];[1:v][band]overlay=0:{out_h - band_h}:shortest=1,format=yuv420p"
    else:
        vf = video_filters(src_w, src_h, is_hdr(v), ratio, out_w, out_h, fps, focus,
                           float(clip.get("zoom") or 1.0), clip.get("push"), dur, clip.get("_look"), clip.get("_settle"))
    if timecode_from is not None and font:
        vf += (f",drawtext=fontfile='{font}':text='%{{pts\\:hms\\:{timecode_from:.3f}}}':fontsize={max(18, out_h // 30)}:"
               f"fontcolor=white:box=1:boxcolor=black@0.6:x=10:y=10")
    args = []
    if clip["still"]:
        args += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(clip["path"])]
    else:
        args += ["-ss", f"{t_in:.3f}", "-t", f"{dur:.3f}", "-i", str(clip["path"])]
    if split:
        args += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(backdrop)]
        if panel:
            args += ["-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(panel["mask"]),
                     "-loop", "1", "-framerate", str(fps), "-t", f"{dur:.3f}", "-i", str(panel["glow"])]
    a_idx = (4 if panel else 2) if split else 1
    if clip["still"] or clip["astream"] is None:
        args += ["-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        a_map = f"{a_idx}:a:0"
    else:
        a_map = "0:a:0"
    # 30 ms fades at every cut so hard cuts never click or pop.
    af = f"{AUD_NORM},afade=t=in:d={CUT_FADE},afade=t=out:st={max(0.0, dur - CUT_FADE):.3f}:d={CUT_FADE}"
    if split:
        args += ["-filter_complex", vf + "[out]", "-map", "[out]", "-map", a_map]
    else:
        args += ["-vf", vf, "-map", "0:v:0", "-map", a_map]
    args += ["-af", af, *enc, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
             "-shortest", "-video_track_timescale", "90000", str(out)]
    run_ffmpeg(args)


def render_end_card(card: dict, out: Path, out_w: int, out_h: int, fps: int, enc: list[str], cfg: dict,
                    font: str, tmp: Path) -> None:
    colors = (cfg.get("business") or {}).get("brand_colors") or {}
    bg = colors.get("primary", "#3B96F6").lstrip("#")
    accent = colors.get("accent", "#E55B13").lstrip("#")
    secs = float(card.get("seconds") or DEFAULTS["end_card_seconds"])
    box = safe_box(out_w, out_h, card["_ratio"])
    text_f = tmp / "endcard_text.txt"
    text_f.write_text(str(card.get("text") or "Tap Learn More"))
    size = max(28, round(out_h * 0.055))
    filters = []
    if card.get("headline"):
        head_f = tmp / "endcard_head.txt"
        head_f.write_text(wrap_text(str(card["headline"]), 20))
        filters.append(f"drawtext=fontfile='{font}':textfile='{head_f}':fontsize={round(size * 0.85)}:fontcolor=white:"
                       f"x=(w-text_w)/2:y=(h*0.36-text_h):line_spacing={round(size * 0.1)}")
    # CTA as a pill button in the accent color (the thing a thumb would tap)
    filters.append(f"drawtext=fontfile='{font}':textfile='{text_f}':fontsize={size}:fontcolor=white:"
                   f"x=(w-text_w)/2:y=(h*0.46-text_h/2):box=1:boxcolor=0x{accent}:boxborderw={round(size * 0.55)}")
    if card.get("subtext"):
        sub_f = tmp / "endcard_sub.txt"
        sub_f.write_text(str(card["subtext"]))
        filters.append(f"drawtext=fontfile='{font}':textfile='{sub_f}':fontsize={round(size * 0.6)}:fontcolor=white@0.92:"
                       f"x=(w-text_w)/2:y=(h*0.46+{round(size * 1.4)})")
    args = ["-f", "lavfi", "-t", f"{secs:.3f}", "-i", f"color=c=0x{bg}:s={out_w}x{out_h}:r={fps}",
            "-f", "lavfi", "-t", f"{secs:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
    logo = ROOT / "brand" / "logo.png"
    maps = ["-map", "0:v:0", "-map", "1:a:0"]
    if card.get("logo") and logo.exists():
        args += ["-loop", "1", "-t", f"{secs:.3f}", "-i", str(logo)]
        lw = even(out_w * 0.28)
        fc = (f"[2:v]scale={lw}:-2[logo];[0:v][logo]overlay=x=(W-w)/2:y={box['top']}+{round(out_h * 0.04)}[bg];"
              f"[bg]{','.join(filters)},format=yuv420p[v]")
        args += ["-filter_complex", fc, "-map", "[v]", "-map", "1:a:0"]
    else:
        args += ["-vf", ",".join(filters) + ",format=yuv420p", *maps]
    args += [*enc, "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2", "-shortest",
             "-video_track_timescale", "90000", str(out)]
    run_ffmpeg(args)


def render_end_card_html(card: dict, out: Path, out_w: int, out_h: int, fps: int, enc: list[str], cfg: dict, tmp: Path) -> None:
    """Animated end card (logo pop, headline, pulsing CTA button) rendered as a plate on the brand color."""
    import plates as pl  # noqa: WPS433

    secs = float(card.get("seconds") or DEFAULTS["end_card_seconds"])
    spec = {"type": "endcard", "headline": card.get("headline", ""), "text": card.get("text") or "Tap Learn More",
            "subtext": card.get("subtext", ""), "logo": card.get("logo", True), "duration": secs}
    mov = tmp / "end_card_plate.mov"
    r = pl.Renderer(out_w, out_h)
    try:
        r.render_mov(pl.build_html(spec, out_w, out_h, cfg), secs, fps, mov)
    finally:
        r.close()
    run_ffmpeg(["-i", str(mov), "-f", "lavfi", "-t", f"{secs:.3f}", "-i", "anullsrc=r=48000:cl=stereo",
                "-map", "0:v:0", "-map", "1:a:0", "-vf", "format=yuv420p", *enc, "-c:a", "aac", "-b:a", "192k", "-ar", "48000",
                "-ac", "2", "-shortest", "-video_track_timescale", "90000", str(out)])


def seam_audio(pieces: list[dict], total: float, out: Path, half: float) -> bool:
    """Rebuild the A-roll audio from the source with an equal-power crossfade at every seam.

    Each kept range is re-read with `half` seconds of handle on both sides (from the removed pause or the
    neighbouring take), placed so the seam sits in the middle of the overlap, and faded in and out over
    2 x half. Picture and lip sync are untouched (the overlap is centred on the cut); room tone never drops
    to silence between segments, which is what made fade-to-zero cuts sound gated. Where a handle is not
    available (start of a file, a still with no audio) that edge falls back to a short fade."""
    live = [pc for pc in pieces if pc["has_audio"]]
    if not live or half <= 0:
        return False
    args, chains = [], []
    for i, pc in enumerate(pieces):
        if not pc["has_audio"]:
            continue
        prev = pieces[i - 1] if i > 0 else None
        nxt = pieces[i + 1] if i + 1 < len(pieces) else None
        joined_prev = prev is not None and prev["has_audio"] and abs(prev["at"] + prev["dur"] - pc["at"]) < 0.02
        joined_next = nxt is not None and nxt["has_audio"] and abs(pc["at"] + pc["dur"] - nxt["at"]) < 0.02
        xl = min(half, pc["a"], (prev["src_dur"] - prev["a"] - prev["dur"]) if joined_prev else 0.0) if joined_prev else 0.0
        xr = min(half, pc["src_dur"] - pc["a"] - pc["dur"], nxt["a"]) if joined_next else 0.0
        pc["_xl"], pc["_xr"] = max(0.0, xl), max(0.0, xr)
    # both sides of a seam must use the same half-width so the overlap stays centred on the cut
    for i in range(len(pieces) - 1):
        l, r = pieces[i], pieces[i + 1]
        if l["has_audio"] and r["has_audio"] and "_xr" in l and "_xl" in r:
            w = min(l["_xr"], r["_xl"])
            l["_xr"] = r["_xl"] = w if w >= 0.005 else 0.0
    k = 0
    for pc in pieces:
        if not pc["has_audio"]:
            continue
        xl, xr = pc["_xl"], pc["_xr"]
        start, length = pc["a"] - xl, pc["dur"] + xl + xr
        args += ["-ss", f"{start:.4f}", "-t", f"{length:.4f}", "-i", str(pc["path"])]
        fin = f"afade=t=in:d={2 * xl:.4f}:curve=qsin" if xl > 0 else f"afade=t=in:d={CUT_FADE}"
        fout_d = 2 * xr if xr > 0 else CUT_FADE
        fout = f"afade=t=out:st={max(0.0, length - fout_d):.4f}:d={fout_d:.4f}" + (":curve=qsin" if xr > 0 else "")
        delay = max(0, round((pc["at"] - xl) * 1000))
        chains.append(f"[{k}:a]{AUD_NORM},atrim=0:{length:.4f},asetpts=PTS-STARTPTS,{fin},{fout},adelay=delays={delay}:all=1[p{k}]")
        k += 1
    mix = "".join(f"[p{i}]" for i in range(k))
    fc = ";".join(chains) + f";{mix}amix=inputs={k}:normalize=0:duration=longest,apad,atrim=0:{total:.4f}[a]"
    run_ffmpeg([*args, "-filter_complex", fc, "-map", "[a]", "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(out)])
    return True


def concat(segments: list[Path], out: Path, tmp: Path) -> None:
    lst = tmp / "concat.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for p in segments))
    run_ffmpeg(["-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", "-movflags", "+faststart", str(out)])


def duration_of(path: Path) -> float:
    return float(probe(path)["format"]["duration"])


# ---------- editor defaults ----------

def apply_editor_defaults(edl: dict, cfg: dict) -> None:
    """What a trained editor does by reflex unless told otherwise (config `edit.*`, per-clip keys override):
    alternate framing on consecutive talking-head clips, tighten every pause, settle every cut after the first."""
    e = cfg.get("edit") or {}
    clips = edl["clips"]
    if e.get("auto_alternate_zoom", True):
        last_zoom = None
        for c in clips:
            if c["still"] or "zoom" in c or c.get("push"):
                last_zoom = None if c["still"] else float(c.get("zoom") or 1.0)
                continue
            c["zoom"] = float(e.get("alternate_zoom") or 1.08) if last_zoom == 1.0 else 1.0
            last_zoom = c["zoom"]
    auto_t = e.get("auto_tighten", 0.45)
    if auto_t:
        for c in clips:
            if not c["still"] and "tighten" not in c:
                c["tighten"] = float(auto_t)
    settle = e.get("settle_cuts", 1.04)
    if settle:
        for n, c in enumerate(clips):
            if n == 0 or c["still"] or c.get("push"):
                continue
            c["_settle"] = float(c["settle"]) if "settle" in c else float(settle)
    for c in clips:
        if c.get("settle") == 0:
            c["_settle"] = None


def grid_frames(spec: dict, edl: dict) -> list[str]:
    """Thumbnails for a grid plate from a source clip: `count` frames spread over `src_in`..`src_out` (or the whole file)."""
    import hashlib

    src = resolve(str(spec["src"]), Path(edl.get("_path", ".")).parent)
    count = int(spec.get("count") or 12)
    info = probe(src)
    dur = float(info["format"]["duration"])
    a = float(spec.get("src_in") or 0.0)
    b = float(spec.get("src_out") or dur)
    tag = hashlib.md5(f"{src}{a}{b}{count}".encode()).hexdigest()[:8]
    out_dir = batch_dir_of(Path(edl.get("_path", "."))) / "work" / "cuts" / f"grid_{tag}"
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for i in range(count):
        t = a + (b - a) * (i + 0.5) / count
        p = out_dir / f"{i:02d}.jpg"
        if not p.exists():
            run_ffmpeg(["-ss", f"{t:.3f}", "-i", str(src), "-frames:v", "1", "-vf", "scale=-2:480", "-q:v", "4", str(p)])
        paths.append(str(p))
    return paths


# ---------- motion plates (browser-rendered graphics) ----------

def plates_available(cfg: dict) -> bool:
    if str((cfg.get("graphics") or {}).get("engine") or "html") != "html":
        return False
    try:
        import playwright  # noqa: F401
        import plates  # noqa: F401
        return True
    except ImportError:
        return False


def plate_specs(edl: dict, cfg: dict) -> list[dict]:
    """Every graphic as a plate spec with `at` and `duration`, in render order (hook first, end card last)."""
    specs = []
    if edl.get("hook_text"):
        specs.append({"type": "hook", "text": str(edl["hook_text"]), "at": 0.0,
                      "duration": float(edl.get("hook_text_seconds") or DEFAULTS["hook_text_seconds"]),
                      "variant": str(edl.get("hook_variant") or "dark"), "uppercase": bool(edl.get("hook_uppercase")),
                      "kicker": edl.get("hook_kicker"), "sub": edl.get("hook_sub")})
    lt = edl.get("lower_third")
    if lt and lt.get("text"):
        text, sub = str(lt["text"]), str(lt.get("sub") or "")
        if not sub and "," in text:
            text, sub = (x.strip() for x in text.split(",", 1))
        specs.append({"type": "lower_third", "text": text, "sub": sub, "at": float(lt.get("at") or 1.0), "duration": float(lt.get("duration") or 3.0)})
    for co in edl.get("callouts") or []:
        specs.append({"type": "label", "text": str(co["text"]), "at": float(co["at"]), "duration": float(co.get("duration") or 2.0),
                      "position": str(co.get("position") or "center"), "variant": "accent" if co.get("accent") else str(co.get("variant") or "dark"),
                      "emoji": co.get("emoji", ""), "sfx": co.get("sfx", "pop")})
    for b in edl.get("broll") or []:
        if b.get("pip") and b.get("still") and b.get("_html_pip"):
            pip = b["pip"]
            specs.append({"type": "pip", "src": str(b["path"]), "at": float(b["at"]), "duration": float(b["duration"]),
                          "w": pip.get("w"), "y": pip.get("y"), "device": pip.get("device"), "zoom": pip.get("zoom"), "caption": b.get("label"),
                          **{k: pip[k] for k in ("stamp", "highlight", "style", "float", "radius", "origin") if k in pip}})
    for pl in edl.get("plates") or []:
        sp = dict(pl)
        sp.setdefault("duration", 2.5)
        if sp.get("type") == "grid" and sp.get("src") and not sp.get("images"):
            sp["images"] = grid_frames(sp, edl)
        if edl.get("_stage") and sp.get("type") in getattr(__import__("plates"), "CARD_TYPES", ()):
            sp.setdefault("_stage", edl["_stage"])
        if sp.get("position") == "stage":
            if edl.get("_stage") and edl.get("_size"):
                st, (ww, hh) = edl["_stage"], edl["_size"]
                sp["position"] = f"{(st['y'] + st['h'] / 2) / hh:.3f}"   # centre of the stack layout's stage card
            else:
                sp["position"] = str(1 - SPLIT_BAND / 2 - 0.5 + 0.03)   # centre of the stage above the speaker band (about 31%)
        specs.append(sp)
    if edl.get("progress_bar"):
        specs.append({"type": "progress", "at": 0.0, "duration": float(edl.get("_total") or 0) or 1.0})
    lead = float((cfg.get("graphics") or {}).get("lead_s") or 0.0)
    for sp in specs:
        if "at" not in sp:
            raise SystemExit(f"plate {sp.get('type')} needs `at`")
        if lead and float(sp["at"]) > 0:
            sp["at"] = round(max(0.0, float(sp["at"]) - lead), 3)   # cue graphics a few frames before the word
    return sorted(specs, key=lambda x: (float(x["at"]), x["type"] != "hook"))


def rounded_mask_and_shadow(w: int, h: int, radius: int, tmp: Path, tag: str) -> tuple[Path, Path, int]:
    """A rounded-rectangle alpha mask for an inset and a soft shadow PNG (returns mask, shadow, shadow padding)."""
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    mask_p = tmp / f"mask_{tag}.png"
    mask.save(mask_p)
    pad = max(24, radius)
    sh = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((pad, pad + pad // 3, pad + w - 1, pad + h - 1 + pad // 3), radius=radius, fill=(0, 0, 0, 150))
    sh = sh.filter(ImageFilter.GaussianBlur(pad / 2))
    sh_p = tmp / f"shadow_{tag}.png"
    sh.save(sh_p)
    return mask_p, sh_p, pad


def panel_mask_and_glow(w: int, h: int, radius: int, tmp: Path, color: str, alpha: int = 150) -> tuple[Path, Path, int]:
    """Rounded mask for the speaker panel of a split layout plus a soft coloured glow behind it (reference 5's neon edge)."""
    from PIL import Image, ImageDraw, ImageFilter

    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius=radius, fill=255)
    mask_p = tmp / "panel_mask.png"
    mask.save(mask_p)
    pad = max(36, radius)
    c = color.lstrip("#")
    rgb = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    glow = Image.new("RGBA", (w + 2 * pad, h + 2 * pad), (0, 0, 0, 0))
    ImageDraw.Draw(glow).rounded_rectangle((pad - 6, pad - 6, pad + w + 5, pad + h + 5), radius=radius + 6, fill=(*rgb, alpha))
    glow = glow.filter(ImageFilter.GaussianBlur(pad / 2.2))
    glow_p = tmp / "panel_glow.png"
    glow.save(glow_p)
    return mask_p, glow_p, pad


# ---------- composite ----------

def drawtext_block(font: str, textfile: Path, size: int, color: str, y_expr: str, start: float, end: float,
                   box_color: str | None = None, line_spacing: int = 0) -> str:
    box = f":box=1:boxcolor={box_color}:boxborderw={max(8, size // 3)}" if box_color else ""
    return (f"drawtext=fontfile='{font}':textfile='{textfile}':fontsize={size}:fontcolor={color}:"
            f"x=(w-text_w)/2:y={y_expr}:line_spacing={line_spacing}{box}:enable='between(t,{start:.3f},{end:.3f})'")


HOOK_SIZE = 0.046      # headline font size as a fraction of frame height
HOOK_WRAP = 18         # characters per headline line
LOWER_THIRD_GAP = 0.15  # fraction of frame height above the bottom safe zone; clears a two-line caption page


def hook_text_height(text: str, out_h: int) -> int:
    """Approximate pixel height of the wrapped headline block, box border included."""
    size = round(out_h * HOOK_SIZE)
    lines = wrap_text(text, HOOK_WRAP).count("\n") + 1
    return round(lines * size * 1.3 + max(8, size // 3) * 2)


def wrap_text(text: str, max_chars: int) -> str:
    words, lines, cur = text.split(), [], ""
    for w in words:
        if cur and len(cur) + 1 + len(w) > max_chars:
            lines.append(cur)
            cur = w
        else:
            cur = f"{cur} {w}".strip()
    if cur:
        lines.append(cur)
    return "\n".join(lines)


def composite(aroll: Path, edl: dict, out: Path, out_w: int, out_h: int, fps: int, total: float,
              cfg: dict, font: str, tmp: Path, enc: list[str], proxy: bool) -> dict:
    """B-roll, graphics, voice chain, music, SFX. Returns the timeline sidecar."""
    ratio = edl["ratio"]
    box = safe_box(out_w, out_h, ratio)
    colors = (cfg.get("business") or {}).get("brand_colors") or {}
    accent = "0x" + colors.get("accent", "#E55B13").lstrip("#")
    inputs = ["-i", str(aroll)]
    vchain, timeline = [], {"name": edl["name"], "ratio": ratio, "size": [out_w, out_h], "fps": fps,
                            "duration": total, "clips": edl["_timeline_clips"], "broll": [], "graphics": []}
    idx = 1
    cur = "[0:v]"
    n_insets = sum(1 for b in (edl.get("broll") or []) if b.get("speaker_inset") and not b.get("pip"))
    if n_insets:
        vchain.append(f"[0:v]split={n_insets + 1}[a0]" + "".join(f"[spk{i}]" for i in range(n_insets)))
        cur = "[a0]"
    inset_i = 0
    # B-roll overlays (picture only)
    use_html = (not proxy) and plates_available(cfg)
    for b in edl.get("broll") or []:
        at, dur = float(b["at"]), float(b["duration"])
        if use_html and b.get("pip") and b.get("still"):
            b["_html_pip"] = True   # rendered as a motion plate below (rounded frame, shadow, slow zoom)
            timeline["broll"].append({"src": b["src"], "at": at, "duration": dur, "src_in": float(b.get("src_in") or 0.0), "label": b.get("label"), "pip": True, "engine": "html"})
            continue
        seg = tmp / f"broll_{idx}.mp4"
        clip = {"path": b["path"], "still": b["still"], "vstream": b["vstream"], "astream": None,
                "zoom": b.get("zoom") or 1.0, "push": b.get("push")}
        src_in = float(b.get("src_in") or 0.0)
        pip = b.get("pip")
        win = f"enable='between(t,{at:.3f},{at + dur:.3f})'"
        k = idx   # label of this B-roll's output; extra mask/shadow inputs bump idx below
        if pip:
            # Picture-in-picture video: rounded corners and a soft shadow (no hard border), scaled to a fraction of the width.
            bw, bh = display_size(b["vstream"])
            pw = even(out_w * float(pip.get("w") or 0.7))
            ph = even(pw * bh / bw)
            render_segment({**clip, "focus": None}, src_in, src_in + dur, seg, ratio_of_size(pw, ph), pw, ph, fps,
                           ENC_INTER, (0.5, 0.5))
            cx, cy = float(pip.get("x") or 0.5), float(pip.get("y") or 0.40)
            px, py = even(cx * out_w - pw / 2), even(cy * out_h - ph / 2)
            device = str(pip.get("device") or "")
            radius = round(pw * 0.12) if device == "phone" else (round(out_w * 0.016) if device == "browser" else round(out_w * 0.035))
            mask_p, sh_p, pad = rounded_mask_and_shadow(pw, ph, radius, tmp, f"pip{idx}")
            inputs += ["-i", str(seg), "-loop", "1", "-i", str(mask_p), "-loop", "1", "-i", str(sh_p)]
            vchain.append(f"[{idx}:v]setpts=PTS-STARTPTS+{at:.3f}/TB,format=rgba[bv{idx}]")
            vchain.append(f"[{idx + 1}:v]format=gray[bm{idx}]")
            vchain.append(f"[bv{idx}][bm{idx}]alphamerge[br{idx}]")
            vchain.append(f"{cur}[{idx + 2}:v]overlay=x={px - pad}:y={py - pad}:{win}[bs{idx}]")
            vchain.append(f"[bs{idx}][br{idx}]overlay=x={px}:y={py}:eof_action=pass:{win}[v{idx}]")
            idx += 2
            if device in ("phone", "browser") and use_html:
                # A phone or browser frame drawn by the plates engine around the video inset (reference 5).
                import plates as pl  # noqa: WPS433

                bezel_p = tmp / f"bezel_{idx}.png"
                rb = pl.Renderer(out_w, out_h)
                try:
                    rb.render_still(pl.build_html({"type": "bezel", "device": device, "x": px, "y": py, "w": pw, "h": ph,
                                                   "title": pip.get("title") or "", "duration": 1}, out_w, out_h, cfg), 0.1, bezel_p)
                finally:
                    rb.close()
                inputs += ["-loop", "1", "-i", str(bezel_p)]
                idx += 1
                vchain.append(f"[{idx}:v]format=rgba[bz{idx}]")
                vchain.append(f"[v{k}][bz{idx}]overlay=x=0:y=0:{win}[v{idx}]")
                k = idx
        else:
            render_segment(clip, src_in, src_in + dur, seg, ratio, out_w, out_h, fps, ENC_INTER, (0.5, 0.5))
            inputs += ["-i", str(seg)]
            vchain.append(f"[{idx}:v]setpts=PTS-STARTPTS+{at:.3f}/TB[b{idx}]")
            vchain.append(f"{cur}[b{idx}]overlay=eof_action=pass:{win}[v{idx}]")
        cur = f"[v{k}]"
        ins = b.get("speaker_inset")
        if ins and not pip:
            # The screen is the set: full-frame B-roll with the speaker kept in a rounded inset in a corner
            # (reference: creator ads, Nov 2026). Taken from the A-roll itself, so lip sync is untouched.
            # Default: 40% wide, lower right, bottom edge 10% off the frame bottom (face lands near 60% height).
            iw_ = even(out_w * float(ins.get("w") or 0.40))
            ih_ = even(iw_ * out_h / out_w)
            cx, cy = float(ins.get("x") or 0.76), float(ins.get("y") or 0.70)
            px, py = even(cx * out_w - iw_ / 2), even(cy * out_h - ih_ / 2)
            mask_p, sh_p, pad = rounded_mask_and_shadow(iw_, ih_, round(out_w * 0.035), tmp, f"spk{idx}")
            inputs += ["-loop", "1", "-i", str(mask_p), "-loop", "1", "-i", str(sh_p)]
            vchain.append(f"[spk{inset_i}]scale={iw_}:{ih_},format=rgba[sp{idx}]")
            inset_i += 1
            vchain.append(f"[{idx + 1}:v]format=gray[sm{idx}]")
            vchain.append(f"[sp{idx}][sm{idx}]alphamerge[sr{idx}]")
            vchain.append(f"{cur}[{idx + 2}:v]overlay=x={px - pad}:y={py - pad}:{win}[ss{idx}]")
            vchain.append(f"[ss{idx}][sr{idx}]overlay=x={px}:y={py}:{win}[sv{idx}]")
            cur = f"[sv{idx}]"
            idx += 2
            b["_inset_done"] = True
        timeline["broll"].append({"src": b["src"], "at": at, "duration": dur, "src_in": src_in, "label": b.get("label"), "pip": bool(pip),
                                  "speaker_inset": bool(b.get("_inset_done"))})
        if b.get("label") and not proxy:
            lf = tmp / f"broll_label_{idx}.txt"
            lf.write_text(wrap_text(str(b["label"]), 22))
            size = round(out_h * 0.034)
            y = box["top"] + round(out_h * 0.03)
            hook_secs = float(edl.get("hook_text_seconds") or DEFAULTS["hook_text_seconds"]) if edl.get("hook_text") else 0.0
            if at < hook_secs:  # the headline is still up: drop the label below it
                y += hook_text_height(str(edl["hook_text"]), out_h) + round(out_h * 0.02)
            vchain.append(f"{cur}{drawtext_block(font, lf, size, 'white', str(y), at, at + dur, 'black@0.55')}[l{idx}]")
            cur = f"[l{idx}]"
        idx += 1
    html_engine = (not proxy) and plates_available(cfg)
    if html_engine:
        # Browser-rendered motion plates: hook, callouts, lower third, cards, stats, pip images. Flat drawtext is the fallback.
        edl["_total"] = total
        edl["_size"] = (out_w, out_h)
        specs = plate_specs(edl, cfg)
        if specs:
            import plates as pl  # noqa: WPS433

            r = pl.Renderer(out_w, out_h)
            try:
                for n, sp in enumerate(specs):
                    page = pl.build_html(sp, out_w, out_h, cfg)
                    # Cache by the exact page (fonts and images are inlined, so any change changes the key): a revision
                    # re-renders only the graphics that changed (Jason Cooperson, V19: render just the part you changed).
                    import hashlib  # noqa: WPS433

                    key = hashlib.md5(f"{page}|{float(sp['duration']):.3f}|{fps}|{out_w}x{out_h}".encode()).hexdigest()[:16]
                    cache = tmp.parent.parent / "cache" / "plates"
                    mov = cache / f"{sp['type']}_{key}.mov"
                    if not mov.exists():
                        cache.mkdir(parents=True, exist_ok=True)
                        part = cache / f".{mov.stem}.part.mov"
                        r.render_mov(page, float(sp["duration"]), fps, part)
                        part.replace(mov)
                    at, dur = float(sp["at"]), float(sp["duration"])
                    inputs += ["-i", str(mov)]
                    vchain.append(f"[{idx}:v]format=rgba,setpts=PTS-STARTPTS+{at:.3f}/TB[p{n}]")
                    vchain.append(f"{cur}[p{n}]overlay=format=auto:eof_action=pass:enable='between(t,{at:.3f},{at + dur:.3f})'[pv{n}]")
                    cur = f"[pv{n}]"
                    idx += 1
                    timeline["graphics"].append({"type": sp["type"], "text": sp.get("text") or sp.get("title") or sp.get("headline") or "",
                                                 "at": at, "duration": dur, "region": pl.region_of(sp), "engine": "html"})
            finally:
                r.close()
    if not proxy and not html_engine:
        # Headline hook text from frame 1, inside the top safe zone
        if edl.get("hook_text"):
            hf = tmp / "hook.txt"
            wrapped = wrap_text(str(edl["hook_text"]), HOOK_WRAP)
            if wrapped.count("\n") >= 2:
                print(f"WARNING: hook_text wraps to {wrapped.count(chr(10)) + 1} lines; shorten it to read in one glance")
            hf.write_text(wrapped)
            secs = float(edl.get("hook_text_seconds") or DEFAULTS["hook_text_seconds"])
            size = round(out_h * HOOK_SIZE)
            vchain.append(f"{cur}{drawtext_block(font, hf, size, 'white', f'{box['top']}+{round(out_h * 0.02)}', 0.0, secs, 'black@0.6', line_spacing=round(size * 0.15))}[hook]")
            cur = "[hook]"
            timeline["graphics"].append({"type": "hook_text", "text": edl["hook_text"], "at": 0.0, "duration": secs})
        # Callouts: short on-screen text mid-video (a number, a re-hook, a label). Centered, above the caption band.
        for n, co in enumerate(edl.get("callouts") or []):
            cf = tmp / f"callout_{n}.txt"
            cf.write_text(wrap_text(str(co["text"]), 16))
            at, dur = float(co["at"]), float(co.get("duration") or 2.0)
            size = round(out_h * float(co.get("size") or 0.05))
            pos = str(co.get("position") or "center")
            y = {"top": f"{box['top']}+{round(out_h * 0.02)}", "center": "(h*0.42-text_h/2)",
                 "lower": f"h-{box['bottom']}-{round(out_h * 0.12)}-text_h"}[pos]
            if pos == "top" and at < (float(edl.get("hook_text_seconds") or DEFAULTS["hook_text_seconds"]) if edl.get("hook_text") else 0.0):
                raise SystemExit(f"callout {co['text']!r} at {at}s collides with the hook text; use position: center")
            color = accent if co.get("accent") else "black@0.6"
            vchain.append(f"{cur}{drawtext_block(font, cf, size, 'white', y, at, at + dur, color, line_spacing=round(size * 0.15))}[co{n}]")
            cur = f"[co{n}]"
            timeline["graphics"].append({"type": "callout", "text": co["text"], "at": at, "duration": dur, "position": pos})
        lt = edl.get("lower_third")
        if lt and lt.get("text"):
            lf = tmp / "lower_third.txt"
            lf.write_text(str(lt["text"]))
            at, dur = float(lt.get("at") or 1.0), float(lt.get("duration") or 3.0)
            size = round(out_h * 0.028)
            # Sits above the caption band (two-line page plus padding) so the two never overlap.
            y = f"h-{box['bottom']}-{round(out_h * LOWER_THIRD_GAP)}-text_h"
            vchain.append(f"{cur}drawtext=fontfile='{font}':textfile='{lf}':fontsize={size}:fontcolor=white:"
                          f"x={box['side']}+{round(out_w * 0.02)}:y={y}:box=1:boxcolor={accent}@0.9:boxborderw={size // 2}:"
                          f"enable='between(t,{at:.3f},{at + dur:.3f})'[lt]")
            cur = "[lt]"
            timeline["graphics"].append({"type": "lower_third", "text": lt["text"], "at": at, "duration": dur})
    punches = [float(x) if not isinstance(x, dict) else float(x["at"]) for x in (edl.get("punches") or [])] if not proxy else []
    if punches:
        # 1.07x punch over 0.15 s, back over 0.35 s, on each listed word time (the retention device from branded ads).
        amt = 0.07
        terms = "+".join(f"between(t,{a:.3f},{a + 0.15:.3f})*((t-{a:.3f})/0.15)+between(t,{a + 0.15:.3f},{a + 0.5:.3f})*(1-(t-{a + 0.15:.3f})/0.35)"
                         for a in punches)
        grow = f"(1+{amt}*({terms}))"
        vchain.append(f"{cur}scale=w='trunc({out_w}*{grow}/2)*2':h='trunc({out_h}*{grow}/2)*2':eval=frame,"
                      f"crop={out_w}:{out_h}:(iw-{out_w})/2:(ih-{out_h})/2[punched]")
        cur = "[punched]"
        timeline["punches"] = punches
    vchain.append(f"{cur}format=yuv420p[vout]")

    # Audio
    achain = []
    hp = int((cfg.get("audio") or {}).get("voice_highpass_hz") or DEFAULTS["voice_highpass_hz"])
    voice = [f"highpass=f={hp}"]
    if (cfg.get("audio") or {}).get("voice_denoise", DEFAULTS["voice_denoise"]):
        voice.append("afftdn=nf=-25")
    acfg = cfg.get("audio") or {}
    lp = int(acfg.get("voice_lowpass_hz", DEFAULTS["voice_lowpass_hz"]) or 0)
    if lp:
        voice.append(f"lowpass=f={lp}")   # the voice lives between about 80 Hz and 12-16 kHz (Gavin Herman, V6)
    comp = str(acfg.get("voice_compress") or DEFAULTS["voice_compress"])
    if comp == "medium":
        voice.append("acompressor=threshold=-18dB:ratio=2.5:attack=5:release=80:makeup=2")
    elif comp != "off":
        voice.append("acompressor=threshold=-20dB:ratio=2:attack=5:release=80:makeup=2")   # light: 2:1 at the speech floor (V6)
    voice.append("deesser")
    timeline["audio"] = {"voice_compress": comp, "voice_lowpass_hz": lp}
    mix_inputs = []
    music_raw = edl.get("music") if not proxy else None
    sections = (music_raw if isinstance(music_raw, list) else [music_raw]) if music_raw else []
    music = sections[0] if sections else None
    if music:
        achain.append(f"[0:a]{','.join(voice)},asplit=2[vo][vokey]")
        lu = acfg.get("music_under_voice_lu", DEFAULTS["music_under_voice_lu"])
        voice_i = None
        if lu is not None and any(m.get("gain_db") is None for m in sections):
            try:
                voice_i = float(measure_loudnorm(aroll, -16, -1.5)["input_i"])
            except (RuntimeError, KeyError, ValueError):
                voice_i = None
        dip = float(acfg.get("music_voice_dip_db", DEFAULTS["music_voice_dip_db"]) or 0)
        parts, levels = [], []
        for n, m in enumerate(sections):
            at = float(m.get("at") or 0.0)
            until = min(total, float(m.get("until") or total))
            if until - at <= 0.05:
                continue
            src_in = float(m.get("src_in") or 0.0)
            inputs += ["-stream_loop", "-1", "-ss", f"{src_in:.3f}", "-i", str(m["path"])]
            if m.get("gain_db") is not None:
                gain = float(m["gain_db"])
            elif voice_i is not None and voice_i > -70:
                try:
                    mus_i = float(measure_loudnorm(m["path"], -16, -1.5)["input_i"])
                    gain = round((voice_i - float(lu)) - mus_i, 2)   # bed sits `lu` LU under the voice, whatever the track's own level
                except (RuntimeError, KeyError, ValueError):
                    gain = DEFAULTS["music_gain_db"]
            else:
                gain = DEFAULTS["music_gain_db"]
            last = until >= total - 0.05
            fout = float(m.get("fade_out") if m.get("fade_out") is not None else (DEFAULTS["music_fade_out"] if last else 0.4))
            fin = float(m.get("fade_in") if m.get("fade_in") is not None else (0.0 if at <= 0.01 else 0.3))
            length = until - at
            chain = (f"[{idx}:a]{AUD_NORM},atrim=0:{length:.3f},asetpts=PTS-STARTPTS,volume={gain}dB"
                     + (f",equalizer=f=2000:t=q:w=1.2:g=-{dip}" if dip else "")
                     + (f",afade=t=in:d={fin:.3f}" if fin > 0 else "")
                     + f",afade=t=out:st={max(0.0, length - fout):.3f}:d={fout:.3f}"
                     + f",adelay=delays={round(at * 1000)}:all=1[ms{n}]")
            achain.append(chain)
            parts.append(f"[ms{n}]")
            levels.append({"src": m["src"], "at": at, "until": round(until, 3), "gain_db": gain})
            idx += 1
        if len(parts) == 1:
            achain.append(f"{parts[0]}apad,atrim=0:{total:.3f}[m0]")
        else:
            achain.append(f"{''.join(parts)}amix=inputs={len(parts)}:normalize=0:duration=longest,apad,atrim=0:{total:.3f}[m0]")
        timeline["music"] = {"sections": levels, "under_voice_lu": lu if voice_i is not None else None,
                             "voice_lufs": round(voice_i, 1) if voice_i is not None else None}
        if music.get("duck", DEFAULTS["duck"]):
            achain.append("[m0][vokey]sidechaincompress=threshold=0.015:ratio=10:attack=15:release=350:level_sc=1:makeup=1[mus]")
        else:
            achain.append("[m0]anull[mus];[vokey]anullsink")
        mix_inputs = ["[vo]", "[mus]"]
    else:
        achain.append(f"[0:a]{','.join(voice)}[vo]")
        mix_inputs = ["[vo]"]
    sfx_list = list(edl.get("sfx") or []) if not proxy else []
    gcfg = cfg.get("graphics") or {}
    if html_engine and gcfg.get("auto_sfx", True):
        import plates as pl  # noqa: WPS433
        import sfx as sfxmod  # noqa: WPS433

        defaults = sfxmod.ensure_defaults(tmp / "sfx")
        gain = float(gcfg.get("sfx_gain_db") if gcfg.get("sfx_gain_db") is not None else -14.0)
        for sp in plate_specs(edl, cfg):
            name = sp.get("sfx", pl.ENTRANCE_SFX.get(sp["type"]))
            if not name or float(sp["at"]) <= 0.0:
                continue
            custom = ROOT / "audio" / "sfx" / f"{name}.wav"
            sfx_list.append({"path": custom if custom.exists() else defaults.get(name, defaults["pop"]), "at": float(sp["at"]), "gain_db": gain, "src": name})
    timeline["sfx"] = [{"at": round(float(s["at"]), 3), "name": str(s.get("src") or Path(str(s["path"])).stem)} for s in sfx_list]
    for n, s in enumerate(sfx_list):
        inputs += ["-i", str(s["path"])]
        at_ms = int(round(float(s["at"]) * 1000))
        gain = float(s.get("gain_db") if s.get("gain_db") is not None else -10.0)
        achain.append(f"[{idx}:a]{AUD_NORM},volume={gain}dB,adelay={at_ms}|{at_ms}[sfx{n}]")
        mix_inputs.append(f"[sfx{n}]")
        idx += 1
    if len(mix_inputs) == 1:
        achain.append(f"{mix_inputs[0]}atrim=0:{total:.3f}[aout]")
    else:
        achain.append(f"{''.join(mix_inputs)}amix=inputs={len(mix_inputs)}:duration=first:normalize=0,atrim=0:{total:.3f}[aout]")

    fc = ";".join(vchain + achain)
    (tmp / "filter_complex.txt").write_text(fc)
    run_ffmpeg([*inputs, "-filter_complex", fc, "-map", "[vout]", "-map", "[aout]", *enc, "-c:a", "pcm_s16le",
                "-ar", "48000", "-ac", "2", "-t", f"{total:.3f}", str(out)])
    return timeline


# ---------- loudness + captions ----------

TP_HEADROOM_DB = 1.0   # limiter ceiling sits this far under audio.true_peak_max_dbtp: AAC encoding adds up to about 1 dB on sharp transients


def measure_loudnorm(path: Path, target: float, tp: float) -> dict:
    res = run_ffmpeg(["-v", "info", "-i", str(path), "-af", f"loudnorm=I={target}:TP={tp}:LRA=11:print_format=json", "-f", "null", "-"],
                     check=False)
    err = res.stderr
    try:
        return json.loads(err[err.rfind("{"):err.rfind("}") + 1])
    except ValueError:
        raise RuntimeError("loudnorm measurement failed; is there an audio track?")


def loudnorm_filter(m: dict, target: float, tp: float) -> str:
    return (f"loudnorm=I={target}:TP={tp}:LRA=11:measured_I={m['input_i']}:measured_TP={m['input_tp']}:"
            f"measured_LRA={m['input_lra']}:measured_thresh={m['input_thresh']}:offset={m['target_offset']}:linear=true")


def finalize(comp: Path, out: Path, lf: str, ass: Path | None, fonts_dir: Path, enc: list[str], fps: int) -> str:
    args = ["-i", str(comp)]
    if ass:
        args += ["-vf", f"ass='{ass.as_posix()}':fontsdir='{fonts_dir.as_posix()}'"]
    args += ["-af", lf, *enc, "-r", str(fps), *AUD_ENC, "-movflags", "+faststart", str(out)]
    res = run_ffmpeg(["-v", "warning", *args])
    return res.stderr


def build_captions(words_json: Path, out_w: int, out_h: int, ass_out: Path, cfg: dict, edl: dict | None = None) -> None:
    """Captions from the master transcript. The EDL may add `caption_keywords` and override `caption_style`."""
    import captions as cap  # noqa: WPS433 (local tool module)

    edl = edl or {}
    biz = cfg.get("business") or {}
    c = cfg.get("captions") or {}
    words = cap.apply_fixes(json.loads(words_json.read_text()), c.get("fixes") or {})
    keywords = {k.lower() for k in (c.get("keywords") or [])} | {k.lower() for k in (edl.get("caption_keywords") or [])}
    ass = cap.build_ass(words, out_w, out_h, font=biz.get("caption_font_name") or "Montserrat ExtraBold",
                        accent=(biz.get("brand_colors") or {}).get("accent", "#E55B13"),
                        max_words=max(2, min(5, int(c.get("words_per_chunk_max") or 4))),
                        uppercase=bool(c.get("uppercase")), keywords=keywords,
                        style=str(edl.get("caption_style") or c.get("style") or "chunk"))
    ass_out.write_text(ass)


ASS_STYLES = {"chunk", "highlight", "karaoke", "reveal", "hormozi"}
HTML_STYLES = {"pill", "highlight", "clean", "box", "word", "duo", "chip"}


def build_caption_plate(words_json: Path, out_w: int, out_h: int, total: float, fps: int, out: Path, cfg: dict, edl: dict) -> list[dict]:
    """Word-timed captions as a transparent plate covering the whole ad. Returns the page list for QA."""
    import captions as cap  # noqa: WPS433
    import plates as pl  # noqa: WPS433

    c = cfg.get("captions") or {}
    words = cap.apply_fixes(json.loads(words_json.read_text()), c.get("fixes") or {})
    if c.get("drop_fillers", True):
        words = cap.drop_fillers(words)
    style = str(edl.get("caption_style") or ("duo" if edl.get("_stage") else None) or c.get("style") or "pill")
    if style not in HTML_STYLES:
        style = {"chunk": "clean", "karaoke": "pill", "reveal": "pill", "hormozi": "pill"}.get(style, "pill")
    keywords = [k for k in (c.get("keywords") or [])] + [k for k in (edl.get("caption_keywords") or [])]
    spec = {"type": "captions", "words": words, "style": style, "keywords": keywords,
            "keywords_neg": list(c.get("keywords_neg") or []) + list(edl.get("caption_keywords_neg") or []),
            "keywords_pos": list(c.get("keywords_pos") or []) + list(edl.get("caption_keywords_pos") or []),
            "max_words": 1 if style in ("word", "chip") else (3 if style == "duo" else max(2, min(5, int(c.get("words_per_chunk_max") or 4)))), "uppercase": bool(c.get("uppercase")),
            "position": str(edl.get("caption_position") or ("seam" if edl.get("_stage") else None) or c.get("position") or "lower"), "duration": total,
            "hook_until": float(edl.get("hook_text_seconds") or DEFAULTS["hook_text_seconds"]) if edl.get("hook_text") else 0.0,
            "style_ranges": edl.get("caption_sections")}
    r = pl.Renderer(out_w, out_h)
    try:
        r.render_mov(pl.build_html(spec, out_w, out_h, cfg), total, fps, out)
    finally:
        r.close()
    chunks = cap.chunk(words, spec["max_words"])
    return [{"start": ch[0]["start"], "end": cap.page_end(chunks, n), "text": " ".join(w["word"] for w in ch)} for n, ch in enumerate(chunks)]


def finalize_with_plate(comp: Path, out: Path, lf: str, plate: Path, enc: list[str], fps: int) -> None:
    run_ffmpeg(["-i", str(comp), "-i", str(plate), "-filter_complex",
                "[1:v]format=rgba[c];[0:v][c]overlay=format=auto:eof_action=pass,format=yuv420p[v]",
                "-map", "[v]", "-map", "0:a:0", "-af", lf, *enc, "-r", str(fps), *AUD_ENC, "-movflags", "+faststart", str(out)])


def words_from_sources(edl: dict, timeline: dict, transcripts: Path, out: Path) -> Path | None:
    """Map word timings of the source takes onto the master timeline through the clip map.

    This is the repo-proven way to caption a cut: transcribe the SOURCE once, never the cut
    (whisper on a concatenated cut drifts late and dedupes retakes). Words whose midpoint falls
    inside a kept range are shifted; words in removed pauses are dropped."""
    merged = []
    found_any = False
    for seg in timeline["clips"]:
        if seg["src"] == "end_card":
            continue
        stem = Path(seg["src"]).stem
        wj = transcripts / f"{stem}.words.json"
        if not wj.exists():
            continue
        found_any = True
        for w in json.loads(wj.read_text()):
            mid = (w["start"] + w["end"]) / 2
            if seg["src_in"] <= mid <= seg["src_out"]:
                off = seg["at"] - seg["src_in"]
                start = max(w["start"], seg["src_in"]) + off
                end = min(w["end"], seg["src_out"]) + off
                merged.append({**w, "start": round(start, 3), "end": round(max(end, start + 0.05), 3)})
    if not found_any:
        return None
    merged.sort(key=lambda w: w["start"])
    out.write_text(json.dumps(merged, indent=1))
    return out


def transcribe_master(master: Path, out_dir: Path) -> Path | None:
    import transcribe as tr  # noqa: WPS433

    backend = tr.pick_backend("auto")
    if backend is None:
        return None
    out_dir.mkdir(parents=True, exist_ok=True)
    tr.transcribe_file(master, out_dir, backend=backend, model=None, prompt=tr.DEFAULT_PROMPT)
    return out_dir / f"{master.stem}.words.json"


def timeline_of(edl_path: Path, ratio: str | None = None) -> list[dict]:
    """Clip map (src, src_in, src_out, at, duration) for an EDL without rendering video.

    Uses the same tightening and still-duration rules as render(), so word timings from
    source transcripts can be mapped onto the master timeline (see tools/make_sample.py).
    """
    cfg = load_config()
    edl = load_edl(edl_path, ratio)
    apply_editor_defaults(edl, cfg)
    keep = float((cfg.get("edit") or {}).get("tighten_keep") or DEFAULTS["tighten_keep"])
    out, t = [], 0.0
    for c in edl["clips"]:
        ranges = cut_ranges(c, keep, cfg)
        for a, b in ranges:
            out.append({"src": c["src"], "src_in": round(a, 3), "src_out": round(b, 3), "at": round(t, 3), "duration": round(b - a, 3)})
            t += b - a
    card = edl.get("end_card")
    if card:
        out.append({"src": "end_card", "at": round(t, 3), "duration": float(card.get("seconds") or DEFAULTS["end_card_seconds"])})
    return out


# ---------- main ----------

def render(edl_path: Path, ratio: str | None, captions_arg: str | None, proxy: bool, keep_tmp: bool,
           out_dir: Path | None) -> Path:
    cfg = load_config()
    edl = load_edl(edl_path, ratio)
    ratio = edl["ratio"]
    batch_dir = batch_dir_of(edl_path)
    exports = out_dir or (batch_dir / ("work/proxies" if proxy else "exports"))
    cuts = batch_dir / "work" / "cuts"
    exports.mkdir(parents=True, exist_ok=True)
    cuts.mkdir(parents=True, exist_ok=True)

    for c in edl["clips"] + (edl.get("broll") or []):
        info = probe(c["path"])
        c["vstream"] = video_stream(info)
        c["astream"] = audio_stream(info)
        try:
            c["_src_dur"] = float(info["format"]["duration"])
        except (KeyError, ValueError, TypeError):
            c["_src_dur"] = None
        if c["vstream"] is None:
            raise SystemExit(f"{c['src']}: no video stream")

    first = edl["clips"][0]
    fw, fh = display_size(first["vstream"])
    cw, *_ = crop_box(fw, fh, ratio, (0.5, 0.5), 1.0)
    out_w, out_h = pick_resolution(ratio, cw)
    if proxy:
        out_w, out_h = even(540), even(540 * out_h / out_w)
    fps = pick_fps(edl["clips"])
    enc = ENC_PROXY if proxy else ENC_INTER
    font_name = (cfg.get("business") or {}).get("caption_font_name") or "Montserrat ExtraBold"
    font, exact = find_font(font_name)
    if not font:
        raise SystemExit(f"No font file found for {font_name!r}. Put the .ttf/.otf in brand/fonts/.")
    if not exact:
        print(f"WARNING: brand font {font_name!r} not in brand/fonts; drawtext is using {font}")

    tmp_ctx = tempfile.TemporaryDirectory(prefix="render_", dir=str(cuts))
    tmp = Path(tmp_ctx.name)
    try:
        segments, t = [], 0.0
        timeline_clips = []
        pieces = []
        keep = float((cfg.get("edit") or {}).get("tighten_keep") or DEFAULTS["tighten_keep"])
        backdrop = None
        panel = None
        if any(c.get("layout") == "split" for c in edl["clips"]) and ratio == "16:9":
            print("WARNING: layout: split is for vertical ads; rendering 16:9 full frame")
            for c in edl["clips"]:
                c.pop("layout", None)
        if any(c.get("layout") == "split" for c in edl["clips"]) and plates_available(cfg):
            import plates as pl  # noqa: WPS433

            sp = edl.get("split") or {}
            style_ = str(sp.get("style") or (cfg.get("edit") or {}).get("split_style") or "band")
            bd = {"type": "backdrop", "duration": 1, **(edl.get("backdrop") or {})}
            if style_ == "stack":
                # Light stacked layout (reference 7): a white dotted stage card on top, the speaker in a rounded card below,
                # captions in the seam. Proportions are set for Reels ads: the stage card and captions sit inside the safe
                # zone, and the speaker card starts at 54% so the face lands above the bottom 35% the app UI covers.
                margin = even(out_w * float(sp.get("margin") or 0.045))
                top = float(sp.get("stage_top") or 0.145)
                stage_bottom = float(sp.get("stage_bottom") or 0.43)
                p_top, p_bottom = float(sp.get("panel_top") or 0.54), float(sp.get("panel_bottom") or 0.94)
                edl["_stage"] = {"x": margin, "y": round(out_h * top), "w": out_w - 2 * margin, "h": round(out_h * (stage_bottom - top))}
                bd = {**bd, "style": bd.get("style", "light"), "card": edl["_stage"]}
            backdrop = tmp / "backdrop.png"
            r = pl.Renderer(out_w, out_h)
            try:
                r.render_still(pl.build_html(bd, out_w, out_h, cfg), 0.1, backdrop)
            finally:
                r.close()
            if style_ == "stack":
                py, ph = even(out_h * p_top), even(out_h * (p_bottom - p_top))
                pw = even(out_w - 2 * margin)
                mask_p, glow_p, pad = panel_mask_and_glow(pw, ph, round(out_w * float(sp.get("radius") or 0.05)), tmp, "#000000", alpha=70)
                panel = {"w": pw, "h": ph, "x": margin, "y": py, "mask": mask_p, "glow": glow_p, "pad": pad}
            if style_ == "panel":
                margin = even(out_w * float(sp.get("margin") or 0.04))
                band_h = even(out_h * SPLIT_BAND)
                pw, ph = even(out_w - 2 * margin), even(band_h - margin)
                colors = (cfg.get("business") or {}).get("brand_colors") or {}
                mask_p, glow_p, pad = panel_mask_and_glow(pw, ph, round(out_w * float(sp.get("radius") or 0.06)), tmp,
                                                          str(sp.get("glow") or colors.get("primary", "#3B96F6")))
                panel = {"w": pw, "h": ph, "x": margin, "y": out_h - band_h, "mask": mask_p, "glow": glow_p, "pad": pad}
        apply_editor_defaults(edl, cfg)
        look = edl.get("look") or (cfg.get("edit") or {}).get("look")
        for n, c in enumerate(edl["clips"]):
            c["_look"] = None if c["still"] else look
            src_w, src_h = display_size(c["vstream"])
            focus = c.get("focus", "auto" if (src_w / src_h) > (out_w / out_h) * 1.05 and not c["still"] else [0.5, 0.5])
            if focus == "auto":
                focus = auto_focus(c["path"], c["in"], c["out"])
            focus = (float(focus[0]), float(focus[1]))
            ranges = cut_ranges(c, keep, cfg)
            for k, (a, b) in enumerate(ranges):
                seg = tmp / f"seg_{n:02d}_{k:02d}.mp4"
                render_segment(c, a, b, seg, ratio, out_w, out_h, fps, enc, focus,
                               timecode_from=t if proxy else None, font=font, backdrop=backdrop, panel=panel)
                d = duration_of(seg)
                pieces.append({"path": c["path"], "a": a, "dur": d, "at": t, "has_audio": (not c["still"]) and c["astream"] is not None,
                               "src_dur": c.get("_src_dur") or 1e9})
                timeline_clips.append({"src": c["src"], "src_in": round(a, 3), "src_out": round(b, 3),
                                       "at": round(t, 3), "duration": round(d, 3), "focus": [round(focus[0], 3), round(focus[1], 3)],
                                       "zoom": c.get("zoom") or 1.0, "push": c.get("push"), "layout": c.get("layout") or "full"})
                t += d
                segments.append(seg)
        card = edl.get("end_card")
        if card and not proxy:
            seg = tmp / "end_card.mp4"
            if plates_available(cfg):
                render_end_card_html(card, seg, out_w, out_h, fps, enc, cfg, tmp)
            else:
                render_end_card({**card, "_ratio": ratio}, seg, out_w, out_h, fps, enc, cfg, font, tmp)
            timeline_clips.append({"src": "end_card", "at": round(t, 3), "duration": round(duration_of(seg), 3)})
            t += duration_of(seg)
            segments.append(seg)
        edl["_timeline_clips"] = timeline_clips
        aroll = tmp / "aroll.mp4"
        concat(segments, aroll, tmp)
        total = duration_of(aroll)
        xf = float((cfg.get("edit") or {}).get("audio_crossfade", DEFAULTS["audio_crossfade"]) or 0)
        if xf > 0 and len(pieces) > 1:
            wav = tmp / "seam_audio.wav"
            if seam_audio(pieces, total, wav, xf):
                joined = tmp / "aroll_xf.mp4"
                run_ffmpeg(["-i", str(aroll), "-i", str(wav), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
                            "-c:a", "aac", "-b:a", "256k", "-ar", "48000", "-ac", "2", "-shortest", "-movflags", "+faststart", str(joined)])
                aroll = joined

        comp = tmp / "comp.mov"
        timeline = composite(aroll, edl, comp, out_w, out_h, fps, total, cfg, font, tmp, enc, proxy)

        if proxy:
            out = exports / f"{edl['name']}_proxy.mp4"
            run_ffmpeg(["-i", str(comp), "-c:v", "copy", *AUD_ENC, "-movflags", "+faststart", str(out)])
            print(f"Proxy: {out} ({total:.2f}s)")
            return out

        audio_cfg = cfg.get("audio") or {}
        target, tp_max = float(audio_cfg.get("target_lufs", -14)), float(audio_cfg.get("true_peak_max_dbtp", -1.0))
        # Aim the true peak 0.5 dB under the ceiling: AAC encoding adds up to about 0.3 dB of overshoot,
        # and QA measures the encoded file against the ceiling itself.
        tp = tp_max - TP_HEADROOM_DB
        lf = loudnorm_filter(measure_loudnorm(comp, target, tp), target, tp) + f",aresample=192000,alimiter=limit={10 ** (tp / 20):.4f}:level=false:attack=2:release=50,aresample=48000"   # 4x oversampled so peaks between samples are caught too

        master = cuts / f"{edl['name']}_master.mp4"
        finalize(comp, master, lf, None, ROOT / "brand" / "fonts", ENC_INTER, fps)
        print(f"Master (no captions): {master} ({total:.2f}s, {out_w}x{out_h}@{fps})")

        words = None
        if captions_arg == "source":
            words = words_from_sources(edl, timeline, batch_dir / "work" / "transcripts", cuts / f"{edl['name']}_master.words.json")
            if words is None:
                print("No source transcripts found in work/transcripts for the clips in this EDL; run tools/transcribe.py on the raw files first.")
        elif captions_arg == "auto":
            words = transcribe_master(master, batch_dir / "work" / "transcripts")
            if words is None:
                print("No transcription backend available (mlx-whisper / faster-whisper / openai-whisper). "
                      f"Transcribe the master elsewhere, then re-run with --captions <words.json>.")
        elif captions_arg:
            words = Path(captions_arg)
            if not words.exists():
                raise SystemExit(f"{words} not found")
        if words is None:
            if captions_arg is None:
                print("Next: .venv/bin/python tools/transcribe.py", master, "--out", batch_dir / "work" / "transcripts",
                      "\n      then re-run with --captions", batch_dir / "work" / "transcripts" / f"{master.stem}.words.json")
            return master

        final = exports / f"{edl['name']}.mp4"
        ccfg = cfg.get("captions") or {}
        cap_engine = str(edl.get("caption_engine") or ccfg.get("engine") or "html")
        if cap_engine == "html" and plates_available(cfg):
            cap_mov = cuts / f"{edl['name']}_captions.mov"
            pages = build_caption_plate(words, out_w, out_h, total, fps, cap_mov, cfg, edl)
            (cuts / f"{edl['name']}.captions.json").write_text(json.dumps(pages, indent=1))
            finalize_with_plate(comp, final, lf, cap_mov, ENC_FINAL, fps)
            timeline["captions"] = {"words_json": str(words), "plate": str(cap_mov), "pages": str(cuts / f"{edl['name']}.captions.json"),
                                    "engine": "html", "style": str(edl.get("caption_style") or ("duo" if edl.get("_stage") else None) or ccfg.get("style") or "pill")}
        else:
            ass = cuts / f"{edl['name']}.ass"
            build_captions(words, out_w, out_h, ass, cfg, edl)
            log = finalize(comp, final, lf, ass, ROOT / "brand" / "fonts", ENC_FINAL, fps)
            if re.search(r"fontselect|Using default font|font.*not found", log, re.I):
                print("WARNING: libass could not load the caption font; check brand/fonts and business.caption_font_name:\n" + log)
            timeline["captions"] = {"words_json": str(words), "ass": str(ass), "engine": "ass",
                                    "style": str(edl.get("caption_style") or ccfg.get("style") or "chunk")}
        (exports / f"{edl['name']}.render.json").write_text(json.dumps(timeline, indent=1))
        print(f"Final: {final} ({total:.2f}s, {out_w}x{out_h}@{fps}); sidecar {exports / (edl['name'] + '.render.json')}")
        return final
    finally:
        if keep_tmp:
            print(f"Kept intermediates in {tmp}")
            tmp_ctx._finalizer.detach()  # noqa: SLF001
        else:
            tmp_ctx.cleanup()


def storyboard(edl_path: Path, ratio: str | None) -> Path:
    """The plan before the build: every graphic at 40% of its life over the clip it sits on, tiled with timecodes."""
    import plates as pl  # noqa: WPS433
    from PIL import Image, ImageDraw

    cfg = load_config()
    edl = load_edl(edl_path, ratio)
    batch_dir = batch_dir_of(edl_path)
    for c in edl["clips"] + (edl.get("broll") or []):
        info = probe(c["path"])
        c["vstream"], c["astream"] = video_stream(info), audio_stream(info)
    fw, fh = display_size(edl["clips"][0]["vstream"])
    cw, *_ = crop_box(fw, fh, edl["ratio"], (0.5, 0.5), 1.0)
    out_w, out_h = pick_resolution(edl["ratio"], cw)
    tl = timeline_of(edl_path, ratio)
    for b in edl.get("broll") or []:
        if b.get("pip") and b.get("still"):
            b["_html_pip"] = True
    specs = plate_specs(edl, cfg)
    tmp = batch_dir / "work" / "storyboard_tmp"
    tmp.mkdir(parents=True, exist_ok=True)

    def frame_at(t: float) -> Image.Image:
        seg = next((c for c in tl if c["at"] <= t < c["at"] + c["duration"] and c["src"] != "end_card"), None)
        if seg is None:
            return Image.new("RGB", (out_w, out_h), (59, 150, 246))
        clip = next(c for c in edl["clips"] if c["src"] == seg["src"])
        src_t = seg["src_in"] + (t - seg["at"])
        png = tmp / "f.png"
        sw, sh = display_size(clip["vstream"])
        bw, bh, bx, by = crop_box(sw, sh, edl["ratio"], (0.5, 0.42), float(clip.get("zoom") or 1.0))
        args = ["-loop", "1", "-t", "0.1", "-i", str(clip["path"])] if clip["still"] else ["-ss", f"{src_t:.3f}", "-i", str(clip["path"])]
        run_ffmpeg([*args, "-frames:v", "1", "-vf", f"crop={bw}:{bh}:{bx}:{by},scale={out_w}:{out_h}", str(png)])
        return Image.open(png).convert("RGB")

    tiles = []
    r = pl.Renderer(out_w, out_h)
    try:
        for sp in specs:
            t = float(sp["at"]) + min(0.6, float(sp["duration"]) * 0.4)
            base = frame_at(t)
            still = tmp / "p.png"
            r.render_still(pl.build_html(sp, out_w, out_h, cfg), min(0.6, float(sp["duration"]) * 0.4), still)
            base.paste(Image.open(still).convert("RGBA"), (0, 0), Image.open(still).convert("RGBA"))
            tiles.append((f"{t:.1f}s {sp['type']}", base))
    finally:
        r.close()
    for seg in tl:
        if seg["src"] != "end_card":
            tiles.append((f"{seg['at']:.1f}s clip {Path(seg['src']).name}", frame_at(seg["at"] + 0.05)))
    tiles.sort(key=lambda x: float(x[0].split("s")[0]))
    tw = 360
    th = round(out_h * tw / out_w)
    cols = 4
    rows = (len(tiles) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tw + 8) + 8, rows * (th + 30) + 8), (32, 34, 40))
    d = ImageDraw.Draw(sheet)
    for i, (label, im) in enumerate(tiles):
        x, y = 8 + (i % cols) * (tw + 8), 8 + (i // cols) * (th + 30)
        sheet.paste(im.resize((tw, th)), (x, y + 22))
        d.text((x, y + 4), label, fill=(230, 230, 230))
    out = batch_dir / "work" / f"storyboard_{edl['name']}.png"
    sheet.save(out)
    import shutil as _sh
    _sh.rmtree(tmp, ignore_errors=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("edl", nargs="?", help="EDL yaml")
    ap.add_argument("--ratio", help="override the EDL ratio: 9:16, 4:5 or 1:1")
    ap.add_argument("--all-ratios", action="store_true",
                    help="render every ratio in config batch_defaults.aspect_ratios; the timeline is identical, so the "
                         "first master is transcribed once and its words are reused for the other ratios")
    ap.add_argument("--captions", help="'source' to map the raw takes' transcripts through the cut (best), "
                                       "'auto' to transcribe the master, or a path to a words.json")
    ap.add_argument("--proxy", action="store_true", help="fast 540 px rough cut with timecode, no music or graphics")
    ap.add_argument("--out-dir", help="override the output folder")
    ap.add_argument("--keep-tmp", action="store_true", help="keep intermediate files for debugging")
    ap.add_argument("--storyboard", action="store_true",
                    help="no render: one still per graphic plus the first frame of every clip, tiled into work/storyboard_<name>.png")
    ap.add_argument("--example", action="store_true", help="print an example EDL and exit")
    args = ap.parse_args()
    if args.example:
        print(edl_example(), end="")
        return 0
    if not args.edl:
        ap.error("edl is required (or --example)")
    out_dir = Path(args.out_dir) if args.out_dir else None
    if args.storyboard:
        print(storyboard(Path(args.edl), args.ratio))
        return 0
    if not args.all_ratios:
        render(Path(args.edl), args.ratio, args.captions, args.proxy, args.keep_tmp, out_dir)
        return 0
    ratios = [str(r) for r in ((load_config().get("batch_defaults") or {}).get("aspect_ratios") or ["9:16", "4:5"])]
    captions_arg = args.captions
    for ratio in ratios:
        out = render(Path(args.edl), ratio, captions_arg, args.proxy, args.keep_tmp, out_dir)
        if captions_arg == "auto" and not args.proxy:
            # Reuse the first ratio's transcript: same cuts, same timeline, same words.
            sidecar = out.parent / f"{out.stem}.render.json"
            if sidecar.exists():
                captions_arg = json.loads(sidecar.read_text()).get("captions", {}).get("words_json") or captions_arg
    return 0


if __name__ == "__main__":
    sys.exit(main())
