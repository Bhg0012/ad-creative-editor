"""Tests for the engine's tools, using synthetic media generated with ffmpeg."""
from __future__ import annotations

import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import captions  # noqa: E402
import common  # noqa: E402
import doctor  # noqa: E402
import inventory  # noqa: E402
import metrics  # noqa: E402
import new_batch  # noqa: E402
import qa  # noqa: E402
import transcribe  # noqa: E402

FF = common.ffmpeg()
EM_DASH = chr(0x2014)  # built at runtime so this file passes its own check


def ff(*args: str) -> None:
    subprocess.run([FF, "-nostdin", "-y", "-v", "error", *args], check=True)


def make_ad(path: Path, size="1080x1920", seconds=6, extra_v=(), extra_a=("-ac", "2")) -> Path:
    """Synthetic ad with speech-like audio normalized to -14 LUFS via the two-pass recipe."""
    raw = path.with_suffix(".raw.mp4")
    ff("-f", "lavfi", "-i", f"testsrc2=size={size}:rate=30:duration={seconds}",
       "-f", "lavfi", "-i", f"sine=frequency=220:sample_rate=48000:duration={seconds}",
       "-af", "volume=0.3,apulsator=hz=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(raw))
    err = subprocess.run([FF, "-nostdin", "-i", str(raw), "-af", "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json",
                          "-f", "null", "-"], capture_output=True, text=True).stderr
    m = json.loads(err[err.rfind("{"):err.rfind("}") + 1])
    af = ("loudnorm=I=-14:TP=-1.5:LRA=11:measured_I={input_i}:measured_TP={input_tp}:measured_LRA={input_lra}:"
          "measured_thresh={input_thresh}:offset={target_offset}:linear=true").format(**m)
    ff("-i", str(raw), "-af", af, "-ar", "48000", *extra_a, "-c:v", "libx264", "-pix_fmt", "yuv420p", *extra_v,
       "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(path))
    raw.unlink()
    return path


@pytest.fixture(scope="session")
def media(tmp_path_factory):
    d = tmp_path_factory.mktemp("media")
    good = make_ad(d / "HSV_reviews_test_question_6s_9x16_v1.mp4")
    twin = make_ad(d / "HSV_reviews_test2_story_6s_9x16_v1.mp4")
    bad = make_ad(d / "bad.mp4", size="1000x1000", extra_a=("-ac", "1"))
    return {"dir": d, "good": good, "twin": twin, "bad": bad}


# ---------- qa ----------

def statuses(report):
    return {c["check"]: c["status"] for c in report["results"]}


def test_qa_passes_good_ad(media, tmp_path):
    r = qa.qa_one(media["good"], tmp_path, -14, -1.0)
    s = statuses(r)
    fails = {k: v for k, v in s.items() if v == "FAIL"}
    assert not fails, r["results"]
    assert s["integrated loudness"] == "PASS" and s["true peak"] == "PASS"
    assert s["length vs name"] == "PASS"
    out = tmp_path / media["good"].stem
    for name in ("first_frame.png", "first_frame_360.png", "contact_sheet.png",
                 "safezone_00_start.png", "mobile360_50pct.png", "report.json"):
        assert (out / name).stat().st_size > 0, name


def test_qa_flags_bad_ad(media, tmp_path):
    s = statuses(qa.qa_one(media["bad"], tmp_path, -14, -1.0))
    assert s.get("aspect ratio") == "FAIL" or s.get("resolution") == "FAIL"
    assert s["audio channels"] == "FAIL"
    assert s["naming convention"] == "WARN"


def test_qa_loudness_fails_when_quiet(media, tmp_path):
    quiet = tmp_path / "quiet_6s_.mp4"
    ff("-i", str(media["good"]), "-af", "volume=-12dB", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", str(quiet))
    s = statuses(qa.qa_one(quiet, tmp_path, -14, -1.0))
    assert s["integrated loudness"] == "FAIL"


def test_similarity_flags_identical_openings(media):
    assert qa.similarity_checks([media["good"], media["twin"]])  # same testsrc frame -> flagged


def test_safe_box_rounds_up():
    assert common.safe_box(1080, 1920, "9:16") == {"top": 269, "bottom": 672, "side": 65}
    assert common.safe_box(1440, 2560, "9:16") == {"top": 359, "bottom": 896, "side": 87}


# ---------- captions ----------

WORDS = [
    {"word": "Huntsville", "start": 0.00, "end": 0.40}, {"word": "roofers,", "start": 0.42, "end": 0.80},
    {"word": "your", "start": 0.85, "end": 1.00}, {"word": "competitor", "start": 1.02, "end": 1.50},
    {"word": "has", "start": 1.52, "end": 1.70}, {"word": "140", "start": 1.72, "end": 2.10},
    {"word": "reviews.", "start": 2.12, "end": 2.60}, {"word": "auburn", "start": 3.20, "end": 3.50},
    {"word": "seo", "start": 3.52, "end": 3.80}, {"word": "fixes", "start": 3.82, "end": 4.10},
    {"word": "that.", "start": 4.12, "end": 4.50},
]


def test_caption_chunks_and_highlight():
    words = captions.apply_fixes(WORDS, {"auburn seo": "AuburnSEO"})
    assert [w["word"] for w in words][7] == "AuburnSEO"
    chunks = captions.chunk(words, 4)
    assert all(1 <= len(c) <= 4 for c in chunks)
    assert [w["word"] for w in chunks[0]] == ["Huntsville", "roofers,"]  # comma ends a chunk
    assert sum(len(c) for c in chunks) == len(words)
    k = captions.pick_keyword(chunks[1], set())
    assert chunks[1][k]["word"] == "140"  # numbers win emphasis


def test_caption_ass_inside_safe_zone_and_burns(tmp_path, media):
    ass = captions.build_ass(WORDS, 1080, 1920, font="DejaVu Sans", accent="#E55B13", keywords={"reviews."})
    style = next(line for line in ass.splitlines() if line.startswith("Style: Cap"))
    fields = style.split(",")
    margin_l, margin_r, margin_v = int(fields[19]), int(fields[20]), int(fields[21])
    assert margin_v >= 672 and margin_l >= 65 and margin_r >= 65
    assert "&H135BE5&" in ass  # #E55B13 in BGR
    assert EM_DASH not in ass
    f = tmp_path / "c.ass"
    f.write_text(ass)
    ff("-i", str(media["good"]), "-vf", f"ass={f}", "-t", "1", "-c:a", "copy", str(tmp_path / "burn.mp4"))
    assert (tmp_path / "burn.mp4").stat().st_size > 0


def test_ass_time_format():
    assert captions.ass_time(3725.456) == "1:02:05.46"


# ---------- transcribe helpers ----------

def test_transcribe_normalize_and_srt():
    result = {"text": " Hi there.", "segments": [
        {"start": 0.0, "end": 1.2, "text": " Hi there.",
         "words": [{"word": " Hi", "start": 0.0, "end": 0.4, "probability": 0.9},
                   {"word": " there.", "start": 0.5, "end": 1.2, "probability": 0.4}]}]}
    words = transcribe.normalize(result)
    assert words == [{"word": "Hi", "start": 0.0, "end": 0.4, "prob": 0.9},
                     {"word": "there.", "start": 0.5, "end": 1.2, "prob": 0.4}]
    assert "00:00:00,000 --> 00:00:01,200" in transcribe.to_srt(result)


def test_load_audio_decodes(media):
    pytest.importorskip("numpy")
    audio = transcribe.load_audio(str(media["good"]))
    assert abs(len(audio) / transcribe.SAMPLE_RATE - 6) < 0.1


# ---------- inventory ----------

def test_inventory_handles_rotation(media, tmp_path):
    landscape = tmp_path / "land.mp4"
    ff("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(landscape))
    rot = tmp_path / "rot.mp4"
    ff("-display_rotation", "90", "-i", str(landscape), "-c", "copy", str(rot))
    row = inventory.describe(rot)
    assert (row["width"], row["height"], row["orientation"]) == (1080, 1920, "vertical")
    assert row["has_audio"] == "no" and row["kind"] == "video"


# ---------- metrics ----------

def test_metrics_rates_and_verdicts():
    df = pd.DataFrame({
        "Ad name": ["HSV_reviews_lostjobs_question_30s_9x16_v1"] * 2 + ["HSV_reviews_founder_story_15s_9x16_v1",
                                                                         "HSV_reviews_demo_demo_30s_4x5_v1"],
        "Amount spent (USD)": ["$60.00", "$60.00", "200", "30"],
        "Impressions": ["5,000", "5,000", "8000", "3000"],
        "3-second video plays": [1500, 1500, 800, 900],
        "ThruPlays": [300, 300, 100, 200],
        "Link clicks": [60, 60, 40, 30],
        "Leads": [2, 2, 0, 1],
    })
    g = metrics.diagnose(metrics.compute(df), target_cpl=50)
    r = g.set_index("ad_name")
    a = r.loc["HSV_reviews_lostjobs_question_30s_9x16_v1"]
    assert a["impressions"] == 10000 and a["leads"] == 4
    assert a["hook_rate"] == pytest.approx(0.30) and a["hold_rate"] == pytest.approx(0.20)
    assert a["cpl"] == pytest.approx(30) and a["verdict"] == "winner candidate"
    assert r.loc["HSV_reviews_founder_story_15s_9x16_v1", "verdict"] == "kill candidate"
    assert r.loc["HSV_reviews_demo_demo_30s_4x5_v1", "verdict"] == "too early"
    groups = metrics.by_convention(g)
    assert set(groups) == {"price", "angle", "hooktype", "length", "ratio"} and groups["price"]["price"].tolist() == ["noprice"]


def test_metrics_requires_core_columns():
    with pytest.raises(SystemExit):
        metrics.compute(pd.DataFrame({"Ad name": ["x"], "Leads": [1]}))


# ---------- doctor / playbook / config ----------

def test_tbd_paths():
    cfg = {"a": "TBD", "b": {"c": "x", "d": ["TBD"]}, "e": [{"f": "tbd"}]}
    assert doctor.tbd_paths(cfg) == ["a", "b.d", "e[0].f"]


def test_playbook_schema_and_staleness():
    facts = common.load_yaml(ROOT / "playbook" / "facts.yaml")["facts"]
    ids = [f["id"] for f in facts]
    assert len(ids) == len(set(ids)), "duplicate fact ids"
    for f in facts:
        for key in ("id", "topic", "claim", "sources", "verified_on", "shelf_life_days", "confidence", "applies_as"):
            assert key in f, (f.get("id"), key)
        assert isinstance(f["verified_on"], dt.date), f["id"]
        assert f["confidence"] in {"high", "medium", "low"}, f["id"]
        assert f["applies_as"] in {"rule", "default", "heuristic", "context"}, f["id"]
        assert all(s["url"].startswith("https://") for s in f["sources"]), f["id"]
    far_future = dt.date(2100, 1, 1)
    assert len(doctor.stale_facts(facts, far_future)) == len(facts)
    newest = max(f["verified_on"] for f in facts)
    assert doctor.stale_facts(facts, newest) == []


def test_config_parses_and_has_expected_keys():
    cfg = common.load_config()
    for key in ("business", "offer", "icp", "proof_assets", "captions", "audio", "data", "batch_defaults"):
        assert key in cfg
    assert re.fullmatch(r"#[0-9A-Fa-f]{6}", cfg["business"]["brand_colors"]["accent"])


def test_new_batch_scaffold(tmp_path, monkeypatch):
    monkeypatch.setattr(new_batch, "ROOT", tmp_path)
    monkeypatch.setattr(sys, "argv", ["new_batch.py", "--market", "HSV", "--offer", "reviews"])
    assert new_batch.main() == 0
    batch = next((tmp_path / "batches").iterdir())
    assert (batch / "BATCH.md").exists() and (batch / "brief" / "swipe").is_dir()
    monkeypatch.setattr(sys, "argv", ["new_batch.py", "--market", "HSV", "--offer", "bad_slug"])
    with pytest.raises(SystemExit):
        new_batch.main()


# ---------- house style ----------

def test_no_em_dashes_anywhere():
    offenders = []
    for p in ROOT.rglob("*"):
        if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts and p.suffix in {
                ".md", ".py", ".yaml", ".yml", ".sh", ".txt", ""}:
            try:
                if EM_DASH in p.read_text():
                    offenders.append(str(p.relative_to(ROOT)))
            except UnicodeDecodeError:
                pass
    assert not offenders, offenders


# ---------- render / selects / statics ----------

import render  # noqa: E402
import selects  # noqa: E402
import statics  # noqa: E402


@pytest.fixture(scope="session")
def footage(tmp_path_factory):
    """A fake batch folder: landscape A-roll, portrait A-roll with a silence gap, a still, green B-roll, music, SFX."""
    b = tmp_path_factory.mktemp("batch")
    (b / "BATCH.md").write_text("# test batch\n")
    for d in ("raw", "audio", "work/edl", "work/transcripts"):
        (b / d).mkdir(parents=True)
    ff("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=8",
       "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=44100:duration=8",
       "-af", "volume=0.3,apulsator=hz=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest",
       str(b / "raw" / "landscape.mp4"))
    # portrait: tone 0-1s, silence 1-2s, tone 2-4s (a gap to tighten)
    ff("-f", "lavfi", "-i", "testsrc=size=1080x1920:rate=30:duration=4",
       "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
       "-af", "volume=0.3,volume=enable='between(t,1,2)':volume=0", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-c:a", "aac", "-shortest", str(b / "raw" / "portrait.mp4"))
    ff("-f", "lavfi", "-i", "color=c=green:s=1280x720:rate=24:duration=3", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-an", str(b / "raw" / "broll.mp4"))
    ff("-f", "lavfi", "-i", "color=c=orange:s=800x600:d=1", "-frames:v", "1", str(b / "raw" / "still.png"))
    import pillow_heif
    from PIL import Image
    pillow_heif.register_heif_opener()
    Image.new("RGB", (600, 400), (200, 40, 40)).save(b / "raw" / "photo.heic", quality=80)
    # rotated phone clip: stored landscape with a 90 degree display rotation (what iPhones write)
    ff("-f", "lavfi", "-i", "testsrc2=size=1920x1080:rate=30:duration=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-an", str(b / "raw" / "flat.mp4"))
    ff("-display_rotation", "90", "-i", str(b / "raw" / "flat.mp4"), "-c", "copy", str(b / "raw" / "rotated.mp4"))
    # HDR-tagged clip (HLG transfer) to exercise the tonemap chain
    ff("-f", "lavfi", "-i", "testsrc2=size=1280x720:rate=30:duration=1", "-c:v", "libx264", "-pix_fmt", "yuv420p",
       "-color_primaries", "bt2020", "-color_trc", "arib-std-b67", "-colorspace", "bt2020nc", "-an", str(b / "raw" / "hdr.mp4"))
    ff("-f", "lavfi", "-i", "sine=frequency=110:sample_rate=48000:duration=3", "-af", "volume=0.5",
       "-c:a", "libmp3lame", str(b / "audio" / "music.mp3"))
    ff("-f", "lavfi", "-i", "sine=frequency=2000:sample_rate=48000:duration=0.2", str(b / "audio" / "whoosh.wav"))
    (b / "work" / "transcripts" / "landscape.words.json").write_text(json.dumps(WORDS))
    (b / "work" / "edl" / "TEST_offer_angle_question_10s_9x16_v1.yaml").write_text("""
name: TEST_offer_angle_question_10s_9x16_v1
ratio: "9:16"
hook_text: "Huntsville roofers: only 9 reviews?"
hook_text_seconds: 2
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 3.0, focus: auto}
  - {src: raw/portrait.mp4, in: 0.0, out: 4.0, zoom: 1.1, tighten: 0.5}
  - {src: raw/landscape.mp4, in: 5.0, out: 6.0, push: 1.08}
  - {src: raw/still.png, duration: 1.0, push: 1.1}
broll:
  - {src: raw/broll.mp4, at: 0.25, duration: 0.5, src_in: 1.0, pip: {w: 0.5, x: 0.5, y: 0.40}}
  - {src: raw/broll.mp4, at: 1.0, duration: 1.0, label: "A text goes out", speaker_inset: {w: 0.40, x: 0.76, y: 0.70}}
  - {src: raw/photo.heic, at: 5.6, duration: 0.8, pip: {w: 0.6, x: 0.5, y: 0.4}}
callouts:
  - {text: "$4,800 job (example)", at: 3.0, duration: 1.0, accent: true}
plates:
  - {type: compare, title: "Same work.", left: {label: You, value: 9}, right: {label: Them, value: 140}, note: "(example)", at: 4.2, duration: 1.2}
  - {type: stat, value: 140, suffix: " reviews", label: "(example)", at: 6.5, duration: 0.9}
look: {contrast: 1.03, saturation: 1.05, sharpen: true}
lower_third: {text: "Bruce, Auburn AL", at: 0.5, duration: 1.5}
music: {src: audio/music.mp3, gain_db: -16, duck: true}
sfx:
  - {src: audio/whoosh.wav, at: 1.0, gain_db: -8}
end_card: {text: "Tap Learn More", subtext: "Huntsville contractors", seconds: 1.5}
""")
    return b


def mean_rgb(video: Path, t: float, crop: str = "crop=iw*0.6:ih*0.3:iw*0.2:ih*0.4") -> tuple[float, float, float]:
    raw = subprocess.run([FF, "-nostdin", "-v", "error", "-ss", f"{t:.2f}", "-i", str(video), "-frames:v", "1",
                          "-vf", f"{crop},scale=8:8", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True).stdout
    px = [raw[i:i + 3] for i in range(0, len(raw), 3)]
    return tuple(sum(p[c] for p in px) / len(px) for c in range(3))


def test_crop_box_and_resolution():
    assert render.crop_box(1920, 1080, "9:16", (0.5, 0.5), 1.0) == (606, 1080, 656, 0)
    w, h, x, y = render.crop_box(1920, 1080, "9:16", (0.9, 0.5), 1.0)
    assert x + w <= 1920 and x >= 1300  # focus near the right edge is clamped inside the frame
    w, h, *_ = render.crop_box(1080, 1920, "4:5", (0.5, 0.5), 1.1)
    assert abs(w / h - 0.8) < 0.01 and w < 1080
    assert render.pick_resolution("9:16", 1440) == (1440, 2560)
    assert render.pick_resolution("9:16", 1080) == (1080, 1920)


def test_tighten_ranges_keeps_edges_and_shortens_gaps():
    gaps = [(0.0, 0.3), (2.0, 3.0), (4.8, 5.0)]
    assert render.tighten_ranges(0.0, 5.0, gaps, keep=0.12) == [(0.0, 2.12), (2.88, 5.0)]
    assert render.tighten_ranges(0.0, 5.0, [], keep=0.12) == [(0.0, 5.0)]


def test_silence_detection_finds_the_gap(footage):
    gaps = render.silences(footage / "raw" / "portrait.mp4", 0.0, 4.0, 0.5)
    assert len(gaps) == 1 and abs(gaps[0][0] - 1.0) < 0.15 and abs(gaps[0][1] - 2.0) < 0.15


def test_render_proxy_and_final(footage):
    edl = footage / "work" / "edl" / "TEST_offer_angle_question_10s_9x16_v1.yaml"
    proxy = render.render(edl, None, None, proxy=True, keep_tmp=False, out_dir=None)
    assert proxy.exists() and proxy.parent.name == "proxies"
    info = common.probe(proxy)
    assert int(common.video_stream(info)["width"]) == 540

    master = render.render(edl, None, None, proxy=False, keep_tmp=False, out_dir=None)
    assert master.name.endswith("_master.mp4")
    final = render.render(edl, None, str(footage / "work" / "transcripts" / "landscape.words.json"),
                          proxy=False, keep_tmp=False, out_dir=None)
    assert final.parent.name == "exports"
    info = common.probe(final)
    v, a = common.video_stream(info), common.audio_stream(info)
    assert (int(v["width"]), int(v["height"])) == (1080, 1920)
    assert v["r_frame_rate"] == "30/1" and a["codec_name"] == "aac" and a.get("channels") == 2
    dur = float(info["format"]["duration"])
    # 2.0 + (4.0 tightened to ~3.24) + 1.0 + 1.0 + end card 1.5 = about 8.7 s
    assert 8.2 < dur < 9.2, dur
    r, g, b = mean_rgb(final, 1.5, "crop=iw*0.4:ih*0.3:iw*0.05:ih*0.4")   # left half of the green B-roll window (0x008000)
    assert g > 90 and g > 2 * r and g > 2 * b, (r, g, b)
    r, g, b = mean_rgb(final, 1.5, "crop=iw*0.3:ih*0.12:iw*0.62:ih*0.60")   # the speaker inset is A-roll, not green
    assert not (g > 90 and g > 2 * r and g > 2 * b), (r, g, b)
    r, g, b = mean_rgb(final, 2.6)       # back on A-roll (testsrc2 is not green)
    assert not (g > 90 and g > 2 * r and g > 2 * b), (r, g, b)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    assert [c["src"] for c in sidecar["clips"]][-1] == "end_card"
    assert sidecar["broll"][1]["at"] == 1.0 and sidecar["graphics"][0]["type"] in ("hook_text", "hook")
    assert sidecar["broll"][1].get("speaker_inset") is True and sidecar["broll"][0]["pip"] is True
    assert len(sidecar["clips"]) == 6  # the tightened clip became two segments
    assert [g["type"] for g in sidecar["graphics"]] == ["hook", "lower_third", "label", "compare", "pip", "stat"]
    assert all(g["engine"] == "html" for g in sidecar["graphics"])
    assert sidecar["captions"]["engine"] == "html" and sidecar["captions"]["style"] == "pill"
    assert sidecar["broll"][2]["pip"] is True
    r, g, b = mean_rgb(final, 5.9, "crop=iw*0.3:ih*0.1:iw*0.35:ih*0.37")   # inside the pip plate of the red HEIC photo
    assert r > 120 and r > 2 * g and r > 2 * b, (r, g, b)
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert s["flash frames (10 fps scan)"] == "PASS" and s["captions inside safe zone"] == "PASS"
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert not [k for k, v in s.items() if v == "FAIL"], s
    feed = render.render(edl, "4:5", None, proxy=True, keep_tmp=False, out_dir=None)
    assert "_4x5_" in feed.name


def test_captions_styles_are_well_formed():
    for style in captions.STYLES:
        ass = captions.build_ass(WORDS, 1080, 1920, font="DejaVu Sans", accent="#E55B13", style=style)
        n = ass.count("Dialogue:")
        assert n >= 3, style
        assert EM_DASH not in ass
        if style in ("highlight", "reveal", "hormozi"):
            assert n == len(WORDS)  # one event per spoken word
        if style == "karaoke":
            assert "\\kf" in ass
        if style == "hormozi":
            assert "HUNTSVILLE" in ass
    with pytest.raises(SystemExit):
        captions.build_ass(WORDS, 1080, 1920, font="x", accent="#E55B13", style="nope")


def test_selects_matches_lines(footage, tmp_path):
    script = tmp_path / "script.md"
    script.write_text("| [0-3s] | Huntsville roofers, your competitor has 140 reviews. | text | A-roll |\n"
                      "Something that was never said on camera at all\n")
    out, edl = tmp_path / "selects.md", tmp_path / "draft.yaml"
    sys_argv = ["selects.py", "--script", str(script), "--transcripts", str(footage / "work" / "transcripts"),
                "--out", str(out), "--edl", str(edl), "--name", "T_a_b_c_15s_9x16_v1", "--raw", str(footage / "raw")]
    import unittest.mock as um
    with um.patch.object(sys, "argv", sys_argv):
        assert selects.main() == 0
    md = out.read_text()
    assert "| 1 | landscape | 0.00 |" in md and "NOT FOUND" in md
    y = common.load_yaml(edl)
    assert len(y["clips"]) == 1 and y["clips"][0]["src"].endswith("landscape.mp4")


def test_statics_builds_png(footage, tmp_path):
    out = statics.build(footage / "raw" / "still.png", "4:5", "Huntsville roofers: only 9 reviews?",
                        "Your competitor has 140.", "Tap Learn More", tmp_path / "s.png")
    from PIL import Image
    assert Image.open(out).size == (1440, 1800)


def test_find_font_prefers_brand_folder(tmp_path):
    (tmp_path / "Montserrat-ExtraBold.ttf").write_bytes(b"x")
    path, exact = common.find_font("Montserrat ExtraBold", tmp_path)
    assert exact and path.endswith("Montserrat-ExtraBold.ttf")
    path, exact = common.find_font("Montserrat ExtraBold", tmp_path / "nope")
    assert not exact


def test_requirements_parse():
    """A bad environment marker makes pip reject the whole file, which leaves the venv empty."""
    from packaging.requirements import Requirement
    for line in (ROOT / "requirements.txt").read_text().splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            Requirement(line)


import variants  # noqa: E402
import review  # noqa: E402


def test_render_handles_rotated_and_hdr_sources(footage):
    edl = footage / "work" / "edl" / "T_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: T_offer_angle_hook_5s_9x16_v1
clips:
  - {src: raw/rotated.mp4, in: 0.0, out: 1.0}
  - {src: raw/hdr.mp4, in: 0.0, out: 0.5, zoom: 1.1}
""")
    out = render.render(edl, None, None, proxy=True, keep_tmp=False, out_dir=None)
    v = common.video_stream(common.probe(out))
    assert (int(v["width"]), int(v["height"])) == (540, 960)
    # the rotated source is displayed portrait, so the crop keeps (almost) its full width
    tl = render.timeline_of(edl)
    assert [c["src"] for c in tl] == ["raw/rotated.mp4", "raw/hdr.mp4"]
    assert render.crop_box(1080, 1920, "9:16", (0.5, 0.5), 1.0)[0] == 1080


def test_variants_matrix(footage):
    base = footage / "work" / "edl" / "HSV_reviews_lostjobs_question_10s_9x16_v1.yaml"
    base.write_text("""
name: HSV_reviews_lostjobs_question_10s_9x16_v1
hook_text: "Huntsville roofers?"
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 2.0, slot: hook}
  - {src: raw/portrait.mp4, in: 0.0, out: 1.0, slot: offer}
lower_third: {text: "Bruce", at: 0.2, duration: 1.0}
end_card: {text: "Tap Learn More", subtext: "Huntsville", seconds: 1.0}
""")
    spec = footage / "work" / "edl" / "HSV_reviews_lostjobs_question_10s_9x16_v1.variants.yaml"
    spec.write_text("""
base: HSV_reviews_lostjobs_question_10s_9x16_v1.yaml
ratios: ["9:16"]
dimensions:
  market:
    HSV: {hook_text: "Huntsville roofers?", end_card: {subtext: "Huntsville"}}
    AUB: {hook_text: "Auburn roofers?", slots: {hook: {src: raw/landscape.mp4, in: 3.0, out: 4.0}}, end_card: {subtext: "Auburn"}}
  price:
    p497: {slots: {offer: {in: 1.0, out: 2.0}}, callouts: [{text: "$497 (example)", at: 0.2, duration: 0.5}]}
    free: {remove: [lower_third]}
skip:
  - {market: AUB, price: free}
""")
    rows = variants.materialize(spec)
    names = [r["name"] for r in rows]
    assert names == ["HSV_reviews_p497_lostjobs_question_10s_9x16_v1", "HSV_reviews_free_lostjobs_question_10s_9x16_v1",
                     "AUB_reviews_p497_lostjobs_question_10s_9x16_v1"]
    aub = common.load_yaml(rows[2]["path"])
    assert aub["hook_text"] == "Auburn roofers?" and aub["clips"][0]["in"] == 3.0 and aub["end_card"]["subtext"] == "Auburn"
    assert aub["clips"][1]["in"] == 1.0 and aub["callouts"][0]["text"].startswith("$497")
    free = common.load_yaml(rows[1]["path"])
    assert "lower_third" not in free and "callouts" not in free
    assert (spec.parent / "variants" / "MATRIX.md").read_text().count("| HSV_") == 2
    out = render.render(rows[2]["path"], "9:16", None, proxy=True, keep_tmp=False, out_dir=None)
    assert out.name.startswith("AUB_reviews_p497_lostjobs")
    with pytest.raises(SystemExit):
        variants.deep_merge({"clips": [{"slot": "hook"}]}, {"slots": {"nope": {}}})


def test_qa_sidecar_checks_and_review_page(footage):
    final = next((footage / "exports").glob("TEST_offer_angle_question_10s_9x16_v1.mp4"))
    script = footage / "script.txt"
    script.write_text("Huntsville roofers, your competitor has 140 reviews.\nA line that is not in the ad.\n")
    r = qa.qa_one(final, footage / "qa", -14, -1.0, script)
    s = statuses(r)
    assert s["headline on frame 1"] == "PASS" and s["end card with CTA"] == "PASS"
    assert s["captions inside safe zone"] == "PASS" and s["caption pages readable"] == "PASS"
    assert s["captions match script"] == "WARN"          # one of two lines is not in the captions
    assert s["face in hook (first 1.5s)"] == "WARN"      # synthetic footage has no face
    page = review.build(footage)
    html_text = page.read_text()
    assert "TEST_offer_angle_question_10s_9x16_v1.mp4" in html_text and "Timeline" in html_text and "QA:" in html_text


def test_inventory_sheets(footage, tmp_path):
    import unittest.mock as um
    with um.patch.object(sys, "argv", ["inventory.py", "--raw", str(footage / "raw"), "--out", str(tmp_path / "inv.csv"),
                                       "--sheets", str(tmp_path / "sheets")]):
        assert inventory.main() == 0
    assert (tmp_path / "sheets" / "landscape.png").stat().st_size > 0
    rows = (tmp_path / "inv.csv").read_text()
    assert "photo.heic" in rows and "rotated.mp4" in rows


import lint_copy  # noqa: E402


def test_lint_copy_catches_house_rule_breaks(tmp_path):
    cfg = {"offer": {"urgency_or_scarcity": "none", "price": "$497"}, "proof_assets": {"client_results": []}}
    f = lint_copy.lint_text("Struggling to pay bills? Our SEO funnel is guaranteed. Only 2 spots left. 140 reviews in 30 days.",
                            "t", cfg)
    whys = " | ".join(x["why"] for x in f)
    levels = {x["level"] for x in f}
    assert "personal attribute" in whys and "jargon 'seo'" in whys and "claim 'guaranteed'" in whys
    assert "urgency 'only 2 spots'" in whys and "not labeled (example)" in whys and "FAIL" in levels
    assert not lint_copy.lint_text("Huntsville roofers: 9 reviews vs 140? (example)", "t", cfg)
    assert not lint_copy.lint_text("Set up for $497. Tap learn more.", "t", cfg)   # price from config is allowed
    assert any("em dash" in x["why"] for x in lint_copy.lint_text("a " + EM_DASH + " b", "t", cfg))
    batch = tmp_path / "b"
    (batch / "exports").mkdir(parents=True)
    (batch / "exports" / "x_copy.md").write_text("# Primary text\n\nWe help contractors. We do SEO. We are the best.\n\n"
                                                 "# Headlines\n\n- More 5-star reviews on autopilot for your business (49)\n")
    (batch / "work" / "edl").mkdir(parents=True)
    (batch / "work" / "edl" / "a.yaml").write_text("name: x\nhook_text: 'Guaranteed #1 on Google'\nclips: []\n")
    findings = lint_copy.lint_batch(batch, cfg)
    whys = " | ".join(x["why"] for x in findings)
    assert "more 'we/I' than 'you'" in whys and "headline is 50 characters" in whys and "claim 'guaranteed'" in whys


def test_metrics_reads_mcp_json_and_flags_fatigue(tmp_path):
    rows = []
    for day in range(14):
        ctr = 0.02 if day < 7 else 0.012   # CTR drops 40% in the last week
        rows.append({"name": "HSV_reviews_lostjobs_question_30s_9x16_v1", "date_start": f"2026-10-{day + 1:02d}",
                     "spend": "20", "impressions": 2000, "inline_link_clicks": int(2000 * ctr), "frequency": 3.1,
                     "actions": [{"action_type": "lead", "value": 1}, {"action_type": "video_view", "value": 500}],
                     "video_thruplay_watched_actions": [{"action_type": "video_view", "value": 100}]})
    j = tmp_path / "pull.json"
    j.write_text(json.dumps({"ad_entities": rows}))
    df = metrics.load_rows(j)
    assert "actions_lead" in df.columns and "date_start" in df.columns
    g = metrics.diagnose(metrics.compute(df), target_cpl=50)
    assert g.iloc[0]["leads"] == 14 and g.iloc[0]["impressions"] == 28000
    fat = g.attrs["fatigue"]
    assert fat is not None and fat.iloc[0]["fatigue"] == "fatigue: refresh creative"


def test_render_all_ratios_reuses_words(footage, monkeypatch):
    edl = footage / "work" / "edl" / "TEST_offer_angle_question_10s_9x16_v1.yaml"
    words = footage / "work" / "transcripts" / "landscape.words.json"
    monkeypatch.setattr(sys, "argv", ["render.py", str(edl), "--all-ratios", "--captions", str(words)])
    assert render.main() == 0
    feed = footage / "exports" / "TEST_offer_angle_question_10s_4x5_v1.mp4"
    assert feed.exists()
    v = common.video_stream(common.probe(feed))
    assert (int(v["width"]), int(v["height"])) == (1080, 1350)
    sc = json.loads((footage / "exports" / "TEST_offer_angle_question_10s_4x5_v1.render.json").read_text())
    assert sc["ratio"] == "4:5" and sc["captions"]["style"] == "pill"


import plates  # noqa: E402


def test_plates_render_alpha_and_storyboard(footage):
    cfg = common.load_config()
    r = plates.Renderer(540, 960)
    try:
        for spec in plates.demo_specs():
            spec = {**spec, "duration": 0.5}
            mov = footage / "work" / f"plate_{spec['type']}.mov"
            r.render_mov(plates.build_html(spec, 540, 960, cfg), 0.5, 10, mov)
            v = common.video_stream(common.probe(mov))
            assert v["codec_name"] == "prores" and v["pix_fmt"].startswith("yuva"), spec["type"]
    finally:
        r.close()
    edl = footage / "work" / "edl" / "TEST_offer_angle_question_10s_9x16_v1.yaml"
    sheet = render.storyboard(edl, None)
    from PIL import Image
    assert sheet.exists() and Image.open(sheet).size[0] > 1000


def test_editor_defaults_alternate_tighten_settle():
    cfg = {"edit": {"auto_tighten": 0.4, "auto_alternate_zoom": True, "alternate_zoom": 1.08, "settle_cuts": 1.04}}
    edl = {"clips": [{"src": "a", "still": False}, {"src": "a", "still": False}, {"src": "img", "still": True},
                     {"src": "a", "still": False, "zoom": 1.2, "tighten": 0, "settle": 0}, {"src": "a", "still": False}]}
    render.apply_editor_defaults(edl, cfg)
    c = edl["clips"]
    assert [x.get("zoom") for x in c] == [1.0, 1.08, None, 1.2, 1.0]
    assert c[0]["tighten"] == 0.4 and c[3]["tighten"] == 0 and "tighten" not in c[2]
    assert "_settle" not in c[0] and c[1]["_settle"] == 1.04 and c[3]["_settle"] is None and c[4]["_settle"] == 1.04
    vf = render.video_filters(1920, 1080, False, "9:16", 1080, 1920, 30, (0.5, 0.5), 1.0, None, 2.0, None, 1.04)
    assert "eval=frame" in vf and "pow(" in vf


def test_qa_flags_overlapping_graphics():
    sc = {"graphics": [{"type": "label", "at": 2.0, "duration": 2.0, "region": "center"},
                       {"type": "stat", "at": 3.0, "duration": 2.0, "region": "center"},
                       {"type": "hook", "at": 0.0, "duration": 3.0, "region": "top"}], "clips": [{"src": "end_card"}]}
    s = {c["check"]: c["status"] for c in qa.sidecar_checks(sc, 20.0)}
    assert s["one graphic per region at a time"] == "FAIL"
    sc["graphics"][1]["at"] = 4.5
    s = {c["check"]: c["status"] for c in qa.sidecar_checks(sc, 20.0)}
    assert s["one graphic per region at a time"] == "PASS"


def test_caption_box_style_builds(footage):
    cfg = common.load_config()
    spec = {"type": "captions", "words": WORDS, "style": "box", "keywords": ["reviews."], "max_words": 3, "duration": 5}
    h = plates.build_html(spec, 540, 960, cfg)
    assert "style-box" in h and h.count('class="w on key"') >= 3


def test_grid_plate_from_clip_and_new_types(footage):
    cfg = common.load_config()
    edl = footage / "work" / "edl" / "G_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: G_offer_angle_hook_5s_9x16_v1
hook_text: "EDITORS SHOULD BE WORRIED"
hook_variant: light
hook_uppercase: true
clips:
  - {src: raw/landscape.mp4, in: 0.0, out: 2.0}
plates:
  - {type: grid, src: raw/landscape.mp4, count: 6, text: "cuts found", at: 0.3, duration: 1.2}
  - {type: step, number: "01", text: "Film it", at: 0.2, duration: 1.0}
""")
    loaded = render.load_edl(edl, None)
    specs = render.plate_specs(loaded, cfg)
    grid = next(sp for sp in specs if sp["type"] == "grid")
    assert len(grid["images"]) == 6 and all(Path(p).exists() for p in grid["images"])
    hook = next(sp for sp in specs if sp["type"] == "hook")
    assert hook["uppercase"] is True and hook["variant"] == "light"
    r = plates.Renderer(540, 960)
    try:
        for sp in specs:
            r.render_still(plates.build_html(sp, 540, 960, cfg), 0.8, footage / "work" / f"still_{sp['type']}.png")
    finally:
        r.close()
    from PIL import Image
    assert Image.open(footage / "work" / "still_grid.png").size == (540, 960)


def test_split_layout_stage_progress_punches_and_source_captions(footage):
    """Reference 3 grammar: speaker in a bottom band over the brand backdrop, graphics on the stage above,
    a progress bar for the whole ad, zoom punches on key words, and captions mapped from the SOURCE transcript."""
    edl = footage / "work" / "edl" / "S_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: S_offer_angle_hook_5s_9x16_v1
progress_bar: true
punches: [0.6, {at: 1.4}]
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 3.0, layout: split, tighten: 0}
  - {src: raw/landscape.mp4, in: 5.0, out: 6.0, tighten: 0}
plates:
  - {type: label, text: "On the *stage*", position: stage, at: 0.3, duration: 1.2}
  - {type: takeover, text: "*Nine*\\nreviews.", sub: "example", at: 2.2, duration: 0.6}
""")
    loaded = render.load_edl(edl, None)
    specs = render.plate_specs(loaded, common.load_config())
    stage = next(sp for sp in specs if sp["type"] == "label")
    assert 0.25 < float(stage["position"]) < 0.40            # centre of the stage above the speaker band
    assert specs[0]["type"] == "progress" and specs[0]["at"] == 0.0
    final = render.render(edl, None, "source", proxy=False, keep_tmp=False, out_dir=None)
    info = common.probe(final)
    assert 2.8 < float(info["format"]["duration"]) < 3.3
    # the stage (top of frame) is the dark navy backdrop while the first clip plays; the band at the bottom is A-roll
    r, g, b = mean_rgb(final, 1.8, "crop=iw*0.6:ih*0.08:iw*0.2:ih*0.04")
    assert r < 60 and g < 60 and b < 90 and b >= r, (r, g, b)
    r2, g2, b2 = mean_rgb(final, 1.8, "crop=iw*0.6:ih*0.2:iw*0.2:ih*0.75")
    assert (r2 + g2 + b2) > (r + g + b) + 60, (r2, g2, b2)
    # second clip is full frame again
    r3, g3, b3 = mean_rgb(final, 2.9, "crop=iw*0.6:ih*0.08:iw*0.2:ih*0.04")   # after the takeover has left
    assert (r3 + g3 + b3) > (r + g + b) + 60, (r3, g3, b3)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    assert sidecar["clips"][0]["layout"] == "split" and sidecar["clips"][1]["layout"] == "full"
    assert sidecar["punches"] == [0.6, 1.4]
    assert [g["type"] for g in sidecar["graphics"]] == ["progress", "label", "takeover"]
    words = json.loads(Path(sidecar["captions"]["words_json"]).read_text())
    # source words 1.02-2.60 s ("competitor has 140 reviews.") land at 0.02-1.60 s on the master; "your" (0.85-1.00) is cut
    assert [w["word"] for w in words] == ["competitor", "has", "140", "reviews."]
    assert abs(words[0]["start"] - 0.02) < 0.02 and abs(words[-1]["end"] - 1.60) < 0.02
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert s["no clicks at cuts"] in ("PASS", "WARN") and s["no repeated words across cuts"] == "PASS"
    assert "no breathy lulls over 0.5s" in s
    assert not [k for k, v in s.items() if v == "FAIL"], s


def test_words_from_sources_drops_removed_pauses():
    timeline = {"clips": [{"src": "raw/landscape.mp4", "src_in": 0.0, "src_out": 1.0, "at": 0.0, "duration": 1.0},
                          {"src": "raw/landscape.mp4", "src_in": 3.0, "src_out": 4.6, "at": 1.0, "duration": 1.6},
                          {"src": "end_card", "at": 2.6, "duration": 1.0}]}
    import tempfile
    with tempfile.TemporaryDirectory() as d:
        tr = Path(d) / "transcripts"
        tr.mkdir()
        (tr / "landscape.words.json").write_text(json.dumps(WORDS))
        out = render.words_from_sources({}, timeline, tr, Path(d) / "m.words.json")
        words = json.loads(out.read_text())
    assert [w["word"] for w in words] == ["Huntsville", "roofers,", "your", "auburn", "seo", "fixes", "that."]
    assert abs(words[3]["start"] - 1.2) < 1e-6 and words[3]["start"] > words[2]["end"]   # the 1.0-3.0 s pause is gone
    assert render.words_from_sources({}, {"clips": [{"src": "raw/none.mp4", "src_in": 0, "src_out": 1, "at": 0, "duration": 1}]},
                                     Path("/nonexistent"), Path("/tmp/x.json")) is None


def test_seam_click_and_repeated_word_checks(tmp_path):
    # a hard step from +0.9 to -0.9 at the 1.0 s cut is a butt-splice click; a continuous signal is not
    ff("-f", "lavfi", "-i", "aevalsrc=0.9:s=48000:d=1", "-f", "lavfi", "-i", "aevalsrc=-0.9:s=48000:d=1",
       "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1", "-c:a", "pcm_s16le", str(tmp_path / "click.wav"))
    ff("-f", "lavfi", "-i", "aevalsrc=0.9:s=48000:d=2", "-c:a", "pcm_s16le", str(tmp_path / "smooth.wav"))
    words = [{"word": "Huntsville", "start": 0.2, "end": 0.6}, {"word": "roofers", "start": 0.62, "end": 0.95},
             {"word": "Roofers,", "start": 1.02, "end": 1.3}, {"word": "listen", "start": 1.32, "end": 1.6}]
    wj = tmp_path / "w.json"
    wj.write_text(json.dumps(words))
    sc = {"clips": [{"src": "a", "at": 0.0}, {"src": "a", "at": 1.0}], "captions": {"words_json": str(wj)}}
    s = {c["check"]: c for c in qa.seam_checks(tmp_path / "click.wav", sc)}
    assert s["no clicks at cuts"]["status"] == "WARN" and "1.00s" in s["no clicks at cuts"]["detail"]
    assert s["no repeated words across cuts"]["status"] == "FAIL" and "roofers" in s["no repeated words across cuts"]["detail"]
    s = {c["check"]: c["status"] for c in qa.seam_checks(tmp_path / "smooth.wav", sc)}
    assert s["no clicks at cuts"] == "PASS"
    words[2]["word"] = "listen"
    words[3]["word"] = "up"
    wj.write_text(json.dumps(words))
    s = {c["check"]: c["status"] for c in qa.seam_checks(tmp_path / "smooth.wav", sc)}
    assert s["no repeated words across cuts"] == "PASS"


def test_lull_scan_finds_quiet_stretch(tmp_path):
    # speech-level tone (about -15 dB) with a breathy -41 dB stretch from 1.5 to 2.5 s: too loud for silencedetect, dead air to a viewer
    ff("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=4",
       "-af", "volume='if(between(t,1.5,2.5),0.2,4)':eval=frame", "-c:a", "pcm_s16le", str(tmp_path / "lull.wav"))
    res = {c["check"]: c for c in qa.lull_scan(tmp_path / "lull.wav")}
    assert res["no breathy lulls over 0.5s"]["status"] == "WARN" and "(1.0s)" in res["no breathy lulls over 0.5s"]["detail"]
    ff("-f", "lavfi", "-i", "sine=frequency=220:sample_rate=48000:duration=4", "-af", "volume=4", "-c:a", "pcm_s16le", str(tmp_path / "even.wav"))
    res = {c["check"]: c["status"] for c in qa.lull_scan(tmp_path / "even.wav")}
    assert res["no breathy lulls over 0.5s"] == "PASS"


def test_speech_spans_split_takes(footage):
    spans = transcribe.speech_spans(footage / "raw" / "portrait.mp4", min_silence=0.6)
    assert len(spans) == 2, spans
    assert spans[0][0] == 0.0 and abs(spans[0][1] - 1.0) < 0.15 and abs(spans[1][0] - 2.0) < 0.15 and spans[1][1] > 3.8


def test_new_plate_types_render_stills(footage):
    cfg = common.load_config()
    specs = [{"type": "progress", "duration": 4.0}, {"type": "backdrop", "duration": 1.0},
             {"type": "takeover", "text": "*Nine*\nreviews.", "sub": "example", "bg": "dark", "duration": 1.4},
             {"type": "strike", "title": "What everyone tries", "items": ["Asking", "A sign", "Hoping"], "answer": "A text, same day", "duration": 4},
             {"type": "pip", "src": str(footage / "raw" / "still.png"), "device": "phone", "stamp": "Live", "highlight": {"x": 0.1, "y": 0.2, "w": 0.6, "h": 0.1}, "duration": 2}]
    assert all(plates.region_of(sp) == "full" for sp in specs[:3])
    r = plates.Renderer(540, 960)
    try:
        for sp in specs:
            r.render_still(plates.build_html(sp, 540, 960, cfg), 0.9, footage / "work" / f"still2_{sp['type']}.png")
    finally:
        r.close()
    from PIL import Image
    bd = Image.open(footage / "work" / "still2_backdrop.png").convert("RGBA")
    assert bd.getpixel((270, 100))[3] == 255 and bd.getpixel((270, 100))[2] > bd.getpixel((270, 100))[0]   # opaque, navy
    pr = Image.open(footage / "work" / "still2_progress.png").convert("RGBA")
    assert pr.getpixel((270, 480))[3] == 0                        # progress plate is transparent below the bar
    tk = Image.open(footage / "work" / "still2_takeover.png").convert("RGBA")
    assert tk.getpixel((270, 480))[3] == 255                      # takeover covers the frame
    h = plates.build_html(specs[4], 540, 960, cfg)
    assert "Live" in h and 'class="hl"' in h


def test_caption_sentiment_classes(footage):
    cfg = common.load_config()
    spec = {"type": "captions", "words": WORDS, "style": "pill", "keywords_neg": ["competitor"], "keywords_pos": ["fixes"], "max_words": 3, "duration": 5}
    h = plates.build_html(spec, 540, 960, cfg)
    assert "neg" in h and "pos" in h and h.index("competitor") < h.index("fixes")


def test_reference_analysis_writes_report(footage):
    import reference
    out = reference.analyze(footage / "raw" / "landscape.mp4", 3, footage / "work" / "ref_analysis")
    text = out.read_text()
    assert out.suffix == ".md" and "hard cuts" in text and (footage / "work" / "ref_analysis" / "sheet.png").exists()
    assert len(list((footage / "work" / "ref_analysis").glob("frame_*.png"))) == 3


def test_reference4_look_renders(footage):
    """Reference 4 grammar: boxless stacked hook, one-word captions above the head, a floating cutout mascot,
    a cream paper words card, a toast notice, a giant word over the footage, and a warm vignetted grade."""
    from PIL import Image, ImageDraw
    im = Image.new("RGBA", (500, 600), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((40, 40, 460, 560), radius=120, fill=(232, 96, 120, 255))
    im.save(footage / "raw" / "mascot.png")
    edl = footage / "work" / "edl" / "R4_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: R4_offer_angle_hook_5s_9x16_v1
hook_kicker: "Building a"
hook_text: "Review machine"
hook_sub: "for Huntsville roofers"
hook_variant: clean
hook_text_seconds: 1.0
caption_style: word
caption_position: high
look: {temperature: 5200, vignette: 0.35}
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 3.0, tighten: 0}
  - {src: raw/landscape.mp4, in: 5.0, out: 6.0, tighten: 0}
broll:
  - {src: raw/mascot.png, at: 1.1, duration: 0.8, pip: {style: cutout, float: true, w: 0.34, y: 0.2, zoom: 1.0}}
plates:
  - {type: toast, title: "Review request", text: "Sent (example).", position: "0.30", at: 1.9, duration: 0.25}
  - {type: words, words: ["without", "*writing*", "code"], chip: "AuburnSEO", at: 2.2, duration: 0.55}
  - {type: takeover, text: "NINE", sub: "reviews", bg: none, at: 2.75, duration: 0.25}
""")
    specs = render.plate_specs(render.load_edl(edl, None), common.load_config())
    hook = next(sp for sp in specs if sp["type"] == "hook")
    assert hook["kicker"] == "Building a" and hook["sub"] == "for Huntsville roofers" and hook["variant"] == "clean"
    assert "temperature=5200" in render.look_filter({"temperature": 5200, "vignette": 0.35}) and "vignette=" in render.look_filter({"vignette": True})
    final = render.render(edl, None, "source", proxy=False, keep_tmp=False, out_dir=None)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    assert sidecar["captions"]["style"] == "word"
    pages = json.loads(Path(sidecar["captions"]["pages"]).read_text())
    assert pages and all(len(p["text"].split()) == 1 for p in pages)      # one word per page
    # the first page (during the hook) is low, later pages are high
    import plates as pl_
    h = pl_.build_html({"type": "captions", "words": WORDS, "style": "word", "position": "high", "hook_until": 1.0, "duration": 5}, 540, 960, common.load_config())
    assert h.count('<div class="cap') == 2 and h.index('style-word  high') > h.index('Huntsville')
    assert sidecar["broll"][0]["pip"] is True and sidecar["broll"][0]["engine"] == "html"
    assert [g["type"] for g in sidecar["graphics"]] == ["hook", "pip", "toast", "words", "takeover"]
    # the mascot cutout floats above the head: pink pixels in the top fifth of the frame at 1.5 s, no card behind it
    r, g, b = mean_rgb(final, 1.5, "crop=iw*0.12:ih*0.06:iw*0.44:ih*0.18")
    assert r > 150 and r > g + 60 and r > b + 40, (r, g, b)
    # the words card at 2.4 s is cream paper across the whole frame
    r, g, b = mean_rgb(final, 2.4, "crop=iw*0.6:ih*0.1:iw*0.2:ih*0.75")
    assert r > 200 and g > 195 and b > 185 and r >= b, (r, g, b)
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert not [k for k, v in s.items() if v == "FAIL"], s


def test_reference5_panel_bezel_mid_captions(footage):
    """Reference 5 grammar: speaker in a rounded glowing panel over the navy stage, a phone frame around a video inset,
    captions in the seam, a card fan and a self-completing checklist on the stage."""
    edl = footage / "work" / "edl" / "R5_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: R5_offer_angle_hook_5s_9x16_v1
caption_style: word
caption_position: mid
split: {style: panel, margin: 0.05}
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 3.0, layout: split, tighten: 0}
  - {src: raw/landscape.mp4, in: 5.0, out: 6.0, tighten: 0}
broll:
  - {src: raw/broll.mp4, at: 2.1, duration: 0.8, src_in: 0.5, pip: {w: 0.34, x: 0.5, y: 0.25, device: phone}}
plates:
  - {type: fan, cards: [{text: "Request sent", badge: "day 1"}, {text: "Reply posted", badge: "day 2"}, {text: "5 stars", badge: "day 3"}], at: 0.2, duration: 0.9}
  - {type: steps, items: ["Job done", "Text goes out", "Review lands"], at: 1.15, duration: 0.8}
""")
    final = render.render(edl, None, "source", proxy=False, keep_tmp=False, out_dir=None)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    assert sidecar["clips"][0]["layout"] == "split" and [g["type"] for g in sidecar["graphics"]] == ["fan", "steps"]
    assert all(g["region"] == "top" for g in sidecar["graphics"])
    # panel margin: the bottom-left corner of the frame is backdrop (dark navy), not footage, while the split clip plays
    r, g, b = mean_rgb(final, 1.0, "crop=iw*0.03:ih*0.03:0:ih*0.96")
    assert r < 60 and g < 60 and b < 100, (r, g, b)
    # inside the panel the footage shows (testsrc2 is bright)
    r2, g2, b2 = mean_rgb(final, 1.0, "crop=iw*0.3:ih*0.15:iw*0.35:ih*0.72")
    assert (r2 + g2 + b2) > (r + g + b) + 100, (r2, g2, b2)
    # phone video inset at 2.5 s: green B-roll inside, a dark bezel ring just outside it
    r3, g3, b3 = mean_rgb(final, 2.5, "crop=iw*0.1:ih*0.04:iw*0.45:ih*0.23")
    assert g3 > 90 and g3 > 2 * r3 and g3 > 2 * b3, (r3, g3, b3)
    pw = 0.34
    r4, g4, b4 = mean_rgb(final, 2.5, f"crop=iw*0.012:ih*0.04:iw*{0.5 - pw / 2 + 0.002}:ih*0.23")
    assert r4 + g4 + b4 < 120, (r4, g4, b4)
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert not [k for k, v in s.items() if v == "FAIL"], s


def test_long_form_16x9_render(footage):
    edl = footage / "work" / "edl" / "L_offer_angle_hook_5s_16x9_v1.yaml"
    edl.write_text("""
name: L_offer_angle_hook_5s_16x9_v1
ratio: "16:9"
hook_text: "Long form works too"
hook_text_seconds: 1.0
clips:
  - {src: raw/portrait.mp4, in: 0.0, out: 1.0, tighten: 0, layout: split}
  - {src: raw/landscape.mp4, in: 1.0, out: 2.0, tighten: 0}
end_card: {text: "Subscribe", seconds: 1.0}
""")
    final = render.render(edl, None, str(footage / "work" / "transcripts" / "landscape.words.json"), proxy=False, keep_tmp=False, out_dir=None)
    v = common.video_stream(common.probe(final))
    assert (int(v["width"]), int(v["height"])) == (1920, 1080)
    assert common.ratio_of(1920, 1080) == "16:9" and common.safe_box(1920, 1080, "16:9")["bottom"] == 108
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert s["duration for all placements"] == "PASS" and not [k for k, v in s.items() if v == "FAIL"], s


def test_reference5_plates_render_stills(footage):
    cfg = common.load_config()
    from PIL import Image
    specs = [sp for sp in plates.demo_specs() if sp["type"] in ("fan", "steps", "timer", "quote", "files", "tracks")]
    specs += [{"type": "fan", "cards": [f"rule {i}" for i in range(20)], "scatter": True, "duration": 3},
              {"type": "pip", "src": str(footage / "raw" / "still.png"), "device": "browser", "title": "auburnseo.com", "w": 0.8, "y": 0.3, "duration": 3},
              {"type": "bezel", "device": "phone", "x": 120, "y": 150, "w": 300, "h": 520, "duration": 1},
              {"type": "chips", "items": [{"text": "Drop", "check": True}, {"text": "Cut"}], "duration": 2}]
    assert {sp["type"] for sp in specs} >= {"fan", "steps", "timer", "quote", "files", "tracks", "bezel"}
    r = plates.Renderer(540, 960)
    try:
        for sp in specs:
            h = plates.build_html(sp, 540, 960, cfg)
            assert "{{" not in h, sp["type"]
            r.render_still(h, 1.4, footage / "work" / f"still5_{sp['type']}{'_s' if sp.get('scatter') else ''}.png")
    finally:
        r.close()
    bz = Image.open(footage / "work" / "still5_bezel.png").convert("RGBA")
    assert bz.getpixel((270, 400))[3] == 0 and bz.getpixel((122, 400))[3] > 200      # transparent inside, dark ring at the edge
    fan = Image.open(footage / "work" / "still5_fan.png").convert("RGBA")
    assert fan.getpixel((270, 230))[3] > 0 or fan.getpixel((270, 300))[3] > 0        # the middle card sits above centre
    h = plates.build_html({"type": "timer", "label": "x", "from": 125, "rate": 1, "duration": 2}, 540, 960, cfg)
    assert "from = 125.0" in h
    h = plates.build_html({"type": "captions", "words": WORDS[:2], "style": "word", "position": "mid", "duration": 2}, 540, 960, cfg)
    assert 'style-word  mid' in h


def test_pipeline_runs_the_assembly_line(footage):
    import pipeline
    edl = footage / "work" / "edl" / "P_offer_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: P_offer_angle_hook_5s_9x16_v1
hook_text: "One command"
hook_text_seconds: 1.0
clips:
  - {src: raw/landscape.mp4, in: 0.5, out: 4.5, tighten: 0}
end_card: {text: "Tap Learn More", seconds: 1.0}
""")
    assert pipeline.sources_of(edl) == [footage / "raw" / "landscape.mp4"]
    rc = subprocess.run([sys.executable, str(ROOT / "tools" / "pipeline.py"), str(edl), "--only", "2,3,5,6,8,10"],
                        capture_output=True, text=True, cwd=str(footage))
    assert rc.returncode == 0, rc.stdout[-2000:] + rc.stderr[-2000:]
    assert "every take already transcribed" in rc.stdout and "[x]  6. Captions" in rc.stdout and "from the source transcripts" in rc.stdout
    assert (footage / "exports" / "P_offer_angle_hook_5s_9x16_v1.mp4").exists() and (footage / "review" / "index.html").exists()
    assert (footage / "qa" / "REPORT.md").exists()


def test_takes_export_and_deliver_folders(footage):
    import takes
    import deliver
    out = footage / "work" / "takes"
    files = takes.export_takes(footage / "raw" / "portrait.mp4", out, None, min_silence=0.6)
    assert len(files) == 2 and all(f.exists() for f in files) and "take01_00m00s" in files[0].name
    d1 = float(common.probe(files[0])["format"]["duration"])
    assert 0.9 < d1 < 1.5, d1
    files = takes.export_takes(footage / "raw" / "landscape.mp4", out, footage / "work" / "transcripts", min_silence=0.5)
    assert files and "huntsville-roofers" in files[0].name
    edl = footage / "work" / "edl" / "P_offer_angle_hook_5s_9x16_v1.yaml"
    if edl.exists():
        clips = takes.export_edl_clips(edl, out / "P")
        assert len(clips) == 1 and clips[0].name.startswith("P_offer_angle_hook_5s_9x16_v1_clip01_landscape")
    assert deliver.parse_name("HSV_reviews_497_lostjobs_question_30s_9x16_v1") == {"market": "HSV", "offer": "reviews", "price": "497", "angle": "lostjobs", "hooktype": "question", "length": "30", "ratio": "9x16", "version": "1"}
    legacy = common.parse_ad_name("HSV_reviews_lostjobs_question_30s_9x16_v1")
    assert legacy["price"] == "noprice" and legacy["has_price"] is False and legacy["angle"] == "lostjobs"
    assert common.format_ad_name(legacy) == "HSV_reviews_noprice_lostjobs_question_30s_9x16_v1"
    assert deliver.parse_name("not_a_name") is None
    (footage / "exports").mkdir(exist_ok=True)
    import shutil
    shutil.copy2(footage / "raw" / "portrait.mp4", footage / "exports" / "TEST_offer_497_angle_question_10s_9x16_v9.mp4")
    (footage / "exports" / "not_a_name.mp4").write_bytes(b"")
    rows = deliver.deliver(footage, "market")
    assert rows and all((footage / r["file"]).exists() for r in rows) and all(r["name"] != "not_a_name" for r in rows)
    assert (footage / "deliver" / "MANIFEST.csv").exists()
    assert any(r["ratio"] == "9x16" and r["market"] == "TEST" for r in rows)
    assert all(str(Path(r["file"]).parts[1]) == r["market"] and str(Path(r["file"]).parts[3]) == r["price"] for r in rows)
    assert any(r["price"] == "497" for r in rows)


def test_fillers_skip_ranges_and_caption_drop(footage):
    import fillers
    words = [{"word": "Um,", "start": 0.0, "end": 0.3}, {"word": "Huntsville", "start": 0.4, "end": 0.8}, {"word": "roofers", "start": 0.85, "end": 1.2},
             {"word": "the", "start": 1.25, "end": 1.35}, {"word": "the", "start": 1.4, "end": 1.5}, {"word": "uh", "start": 1.6, "end": 1.8}, {"word": "phone", "start": 1.9, "end": 2.2}]
    found = fillers.find_fillers(words, repeats=True)
    assert [(f["word"], f["kind"]) for f in found] == [("Um,", "filler"), ("the", "repeat"), ("uh", "filler")]
    assert [w["word"] for w in captions.drop_fillers(words)] == ["Huntsville", "roofers", "the", "the", "phone"]
    assert render.apply_skips([(0.0, 3.0)], [[1.0, 1.2], [2.5, 2.6]]) == [(0.0, 0.97), (1.23, 2.47), (2.63, 3.0)]
    assert render.apply_skips([(0.0, 3.0)], []) == [(0.0, 3.0)]
    edl = footage / "work" / "edl" / "F_offer_noprice_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("name: F_offer_noprice_angle_hook_5s_9x16_v1\nclips:\n  - {src: raw/landscape.mp4, in: 0.0, out: 3.0, tighten: 0}\n  - {src: raw/portrait.mp4, in: 0.0, out: 1.0, tighten: 0}\n")
    wj = footage / "work" / "transcripts" / "landscape.words.json"
    n = fillers.apply_to_edl(edl, {"landscape": [{"start": 0.42, "end": 0.80, "word": "roofers,", "kind": "filler"}, {"start": 3.2, "end": 3.5, "word": "x", "kind": "filler"}]})
    loaded = common.load_yaml(edl)
    assert n == 1 and loaded["clips"][0]["skip"] == [[0.42, 0.8]] and "skip" not in loaded["clips"][1]
    tl = render.timeline_of(edl)
    assert [(c["src_in"], c["src_out"]) for c in tl[:2]] == [(0.0, 0.39), (0.83, 3.0)]
    proxy = render.render(edl, None, None, proxy=True, keep_tmp=False, out_dir=None)
    assert 3.4 < float(common.probe(proxy)["format"]["duration"]) < 3.8


def test_find_moments_across_transcripts(footage):
    import find
    tr = footage / "work" / "transcripts"
    (tr / "office.words.json").write_text(json.dumps([{"word": w, "start": 0.5 * i, "end": 0.5 * i + 0.4} for i, w in enumerate(
        "the phone stopped ringing in the slow season and we had no reviews to show".split())]))
    hits = find.search("slow season no reviews", find.load_transcripts(tr), top=5)
    assert hits and hits[0]["stem"] == "office" and "slow season" in hits[0]["text"]
    hits2 = find.search("competitor has 140 reviews", find.load_transcripts(tr), top=3)
    assert hits2[0]["stem"] == "landscape"
    out = footage / "work" / "edl" / "HSV_reviews_noprice_pull_story_30s_9x16_v1.yaml"
    find.write_edl(hits2[:1], out, footage / "raw", out.stem)
    loaded = common.load_yaml(out)
    assert loaded["clips"][0]["src"] == "raw/landscape.mp4" and loaded["clips"][0]["out"] > loaded["clips"][0]["in"]


def test_export_timeline_formats(footage):
    import export_timeline
    sidecars = sorted((footage / "exports").glob("*.render.json"))
    if not sidecars:
        edl = footage / "work" / "edl" / "T_offer_noprice_angle_hook_5s_9x16_v1.yaml"
        edl.write_text("name: T_offer_noprice_angle_hook_5s_9x16_v1\nclips:\n  - {src: raw/landscape.mp4, in: 1.0, out: 2.5, tighten: 0}\nbroll:\n  - {src: raw/broll.mp4, at: 0.3, duration: 0.5, src_in: 1.0}\nend_card: {text: Go, seconds: 1.0}\n")
        final = render.render(edl, None, str(footage / "work" / "transcripts" / "landscape.words.json"), proxy=False, keep_tmp=False, out_dir=None)
        sidecars = [final.parent / (final.stem + ".render.json")]
    sc = sidecars[0]
    files = export_timeline.export(sc, "all", footage / "exports" / "timelines")
    assert [f.suffix for f in files] == [".xml", ".fcpxml", ".otio"] and all(f.stat().st_size > 500 for f in files)
    xml = files[0].read_text()
    assert "<xmeml" in xml and "landscape.mp4" in xml and "file://" in xml
    import opentimelineio as otio
    tl = otio.adapters.read_from_file(str(files[2]))
    v1 = [t for t in tl.tracks if t.name.startswith("V1")][0]
    sidecar = json.loads(sc.read_text())
    assert len([c for c in v1 if isinstance(c, otio.schema.Clip)]) == len([c for c in sidecar["clips"] if c["src"] != "end_card"])
    assert len(v1.markers) >= len(sidecar["graphics"])


def test_deliver_copies_to_synced_folder(footage, tmp_path):
    import deliver
    deliver.deliver(footage, "market")
    drive = tmp_path / "Library" / "CloudStorage" / "GoogleDrive-someone@example.com" / "My Drive"
    drive.mkdir(parents=True)
    target = deliver.resolve_copy_to(str(tmp_path / "Library" / "CloudStorage" / "GoogleDrive-*" / "My Drive" / "AuburnSEO Ads"))
    assert target == drive / "AuburnSEO Ads"
    dest = deliver.copy_out(footage, target)
    assert dest == drive / "AuburnSEO Ads" / footage.name and (dest / "MANIFEST.csv").exists()
    mp4s = list(dest.rglob("*.mp4"))
    assert mp4s and not list(dest.rglob("raw")) and not list(dest.rglob("work"))
    assert deliver.copy_out(footage, target) == dest            # second run copies nothing new, no error
    with pytest.raises(SystemExit):
        deliver.resolve_copy_to(str(tmp_path / "nope-*" / "My Drive"))


def _rms_db(path, t, span=0.01):
    raw = subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-ss", f"{max(0, t - span / 2):.3f}", "-t", f"{span:.3f}", "-i", str(path),
                          "-vn", "-ac", "1", "-ar", "16000", "-f", "s16le", "-"], capture_output=True).stdout
    import numpy as np
    a = np.frombuffer(raw, np.int16).astype(np.float32) / 32768.0
    return 20 * np.log10(max(float(np.sqrt(np.mean(a ** 2))) if len(a) else 0.0, 1e-6))


def test_snap_crossfade_music_sections_and_new_qa(footage):
    import numpy as np
    env = np.array([-15.0] * 100 + [-55.0] * 20 + [-15.0] * 80)
    assert render.snap_edge(env, 0.0, 0.97, "out", 0.08, -40) > 1.0 and render.snap_edge(env, 0.0, 1.23, "in", 0.08, -40) < 1.2
    assert render.snap_edge(env, 0.0, 0.5, "out", 0.08, -40) == 0.5
    # a skip inside continuous tone makes a seam with sound on both sides: with the crossfade the level never dips to silence
    edl = footage / "work" / "edl" / "X_offer_noprice_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: X_offer_noprice_angle_hook_5s_9x16_v1
clips:
  - {src: raw/landscape.mp4, in: 1.0, out: 3.0, tighten: 0, skip: [[1.8, 1.9]], snap: 0}
  - {src: raw/landscape.mp4, in: 5.0, out: 6.0, tighten: 0, snap: 0}
music:
  - {src: audio/music.mp3, at: 0.0, until: 1.2}
  - {src: audio/music.mp3, at: 1.2, src_in: 0.5}
""")
    final = render.render(edl, None, "source", proxy=False, keep_tmp=False, out_dir=None)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    seam = sidecar["clips"][1]["at"]
    lows = [_rms_db(final, seam + d) for d in (-0.02, -0.01, 0.0, 0.01, 0.02)]
    assert min(lows) > -40, lows
    mus = sidecar["music"]
    assert len(mus["sections"]) == 2 and mus["under_voice_lu"] == 20 and mus["voice_lufs"] is not None
    assert sidecar["audio"]["voice_compress"] == "light" and "sfx" in sidecar
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0, review=True))
    assert s["cut lands in speech"] == "WARN"                     # the skip sits inside the tone on purpose
    assert s["audio and video same length"] == "PASS" and s["music level relative to the voice"] == "PASS"
    assert "pacing: a visual change every few seconds" in s
    pack = footage / "qa" / final.stem / "review_pack"
    assert (pack / "README.md").exists() and (pack / "seams.json").exists() and list(pack.glob("strip_*.png"))
    assert (pack / "loudness_curve.csv").read_text().count("\n") > 3
    # the old fade-to-silence for comparison: config off
    old = render.seam_audio([{"path": footage / "raw" / "landscape.mp4", "a": 1.0, "dur": 0.5, "at": 0.0, "has_audio": True, "src_dur": 8.0}],
                            0.5, footage / "work" / "x.wav", 0.02)
    assert old is True


def test_pace_checks_and_sfx_density():
    sc = {"clips": [{"src": "a", "at": 0.0, "duration": 9.0}, {"src": "end_card", "at": 9.0, "duration": 2.0}],
          "graphics": [{"type": "label", "at": 0.5, "duration": 2}], "broll": [], "sfx": [{"at": 1.0}, {"at": 1.2}]}
    s = {c["check"]: c for c in qa.pace_checks(sc, 11.0)}
    assert s["pacing: a visual change every few seconds"]["status"] == "WARN" and "0.5-9.0s" in s["pacing: a visual change every few seconds"]["detail"]
    assert s["sound effects not too busy"]["status"] == "WARN"
    sc["graphics"] += [{"type": "stat", "at": 3.5, "duration": 2}, {"type": "card", "at": 6.5, "duration": 2}]
    sc["sfx"] = [{"at": 1.0}, {"at": 4.0}]
    s = {c["check"]: c["status"] for c in qa.pace_checks(sc, 11.0)}
    assert s["pacing: a visual change every few seconds"] == "PASS" and s["sound effects not too busy"] == "PASS"


def test_lint_ai_isms_script_cues_and_batch_template(tmp_path):
    cfg = common.load_config()
    assert any("AI-ism" in f["why"] for f in lint_copy.lint_text("It's not just reviews, it's trust.", "x", cfg))
    assert not any("AI-ism" in f["why"] for f in lint_copy.lint_text("Your phone rings when you show up first.", "x", cfg))
    b = tmp_path / "b"
    (b / "brief").mkdir(parents=True)
    (b / "brief" / "08_scripts.md").write_text("Huntsville roofers, here's the thing. [SCREEN: a real Google profile]\n")
    found = lint_copy.lint_batch(b, cfg)
    assert any(f["where"].startswith("08_scripts.md") and "AI-ism" in f["why"] for f in found)
    assert selects.script_lines(b / "brief" / "08_scripts.md") == ["Huntsville roofers, here's the thing."]
    assert selects.script_cues(b / "brief" / "08_scripts.md")[0][1:] == ("SCREEN", "a real Google profile")
    assert "## Session log" in new_batch.TRACKER and "Diagnosis" in new_batch.TRACKER
    assert "downloadNotes" in review.JS and "localStorage" in review.JS


def test_metrics_retention_fair_test_and_qualified(tmp_path):
    df = pd.DataFrame({"Ad name": ["HSV_reviews_497_a_q_10s_9x16_v1", "HSV_reviews_497_b_q_10s_9x16_v1", "HSV_reviews_497_c_q_10s_9x16_v1"],
                       "Amount spent (USD)": [60, 60, 10], "Impressions": [2500, 2200, 400], "3-second video plays": [800, 400, 100],
                       "ThruPlays": [200, 60, 10], "Link clicks": [40, 10, 2], "Leads": [3, 1, 0], "Qualified leads": [2, 0, 0],
                       "Video plays at 25%": [600, 200, 50], "Video plays at 50%": [500, 120, 30], "Video plays at 75%": [300, 80, 20],
                       "Video plays at 95%": [250, 60, 10]})
    g = metrics.diagnose(metrics.compute(df), target_cpl=50)
    assert g.set_index("ad_name").loc["HSV_reviews_497_a_q_10s_9x16_v1", "cost_per_qualified"] == pytest.approx(30)
    rd = tmp_path / "exports"
    rd.mkdir()
    (rd / "HSV_reviews_497_b_q_10s_9x16_v1.render.json").write_text(json.dumps({
        "duration": 10.0, "clips": [{"src": "raw/a.mov", "at": 0, "duration": 10, "layout": "full"}],
        "graphics": [{"type": "compare", "text": "Same work", "at": 0.5, "duration": 3}], "broll": []}))
    ret = metrics.retention(g, rd).set_index("ad_name")
    assert ret.loc["HSV_reviews_497_b_q_10s_9x16_v1", "p25"] == pytest.approx(0.5)
    assert "compare graphic" in ret.loc["HSV_reviews_497_b_q_10s_9x16_v1", "lost_around"]
    cap = metrics.impression_cap(g, 2000)
    assert list(cap["ad_name"])[0] == "HSV_reviews_497_a_q_10s_9x16_v1" and len(cap) == 2
    assert list(cap.attrs["waiting"]["ad_name"]) == ["HSV_reviews_497_c_q_10s_9x16_v1"]


def test_static_templates_post_plate_sfx_and_plate_cache(footage, tmp_path):
    import statics as st
    import sfx as sfxmod
    for t in ("headliner", "versus", "listicle", "quote", "lofi"):
        spec = {"template": t, "headline": "Huntsville roofers: *9 reviews*?", "sub": "example", "cta": "Tap Learn More",
                "items": ["One", "Two", "Three"], "left": "Asking|You forget", "right": "A text|Same day", "name": "Example only",
                "image": str(footage / "raw" / "still.png")}
        out = st.build_template(spec, "4:5", tmp_path / f"{t}.png")
        from PIL import Image
        im = Image.open(out)
        assert im.size == (1440, 1800) and im.mode == "RGB", t
    with pytest.raises(SystemExit):
        st.build_template({"template": "lofi", "headline": "x"}, "4:5", tmp_path / "x.png")
    paths = sfxmod.ensure_defaults(tmp_path / "sfx")
    assert {"impact", "suckback", "hit"} <= set(paths) and all(p.exists() for p in paths.values())
    h = plates.build_html({"type": "post", "name": "A roofer", "text": "Why do they get the call?", "duration": 1}, 540, 960, common.load_config())
    assert "card quote out" in h and "card quote in" not in h
    cache = footage / "work" / "cache" / "plates"
    before = len(list(cache.glob("*.mov"))) if cache.exists() else 0
    edl = footage / "work" / "edl" / "P_offer_angle_hook_5s_9x16_v1.yaml"
    if edl.exists():
        render.render(edl, None, None, proxy=False, keep_tmp=False, out_dir=None)
        mid = len(list(cache.glob("*.mov")))
        render.render(edl, None, None, proxy=False, keep_tmp=False, out_dir=None)
        assert len(list(cache.glob("*.mov"))) == mid >= before


def test_reference7_cards_icons_and_captions(footage):
    cfg = common.load_config()
    assert "<svg" in plates.icon_svg("ui:calendar", 40) and 'fill="#' in plates.icon_svg("brand:google", 40)
    with pytest.raises(SystemExit):
        plates.icon_svg("ui:not-an-icon", 40)
    specs = [
        {"type": "icons", "items": [{"icon": "ui:calendar-days"}, {"icon": "brand:google"}], "ring": 1},
        {"type": "counter", "header": {"icon": "brand:google", "left": "Google", "right": "reviews"}, "value": 140, "from": 9, "sub": "reviews (example)"},
        {"type": "calendar", "title": "the last 30 days", "start": "2026-11-03", "days": 30},
        {"type": "platforms", "items": [{"icon": "brand:google", "name": "Google", "value": 140, "label": "reviews"}]},
        {"type": "typing", "text": "/reviews roofers", "suggestions": ["reviews", "compact"], "foot_left": "Auto"},
        {"type": "choices", "items": [{"label": "trade", "value": "Roofing"}, {"label": "city", "value": "Huntsville"}], "select": 1},
        {"type": "network", "center": {"icon": "ui:star", "text": "5-star review"}, "nodes": [{"icon": "brand:google", "label": "Google"}, {"icon": "brand:yelp", "label": "Yelp"}]},
    ]
    r = plates.Renderer(540, 960)
    try:
        for sp in specs:
            h = plates.build_html({**sp, "duration": 2}, 540, 960, cfg)
            assert "{{" not in h, sp["type"]
            assert plates.region_of(sp) == "top"
            out = footage / "work" / f"card_{sp['type']}.png"
            r.render_still(h, 1.5, out)
            from PIL import Image
            im = Image.open(out).convert("RGBA")
            st = plates.stage_rect(sp, 540, 960)
            assert im.getpixel((st["x"] + st["w"] // 2, st["y"] + 8))[3] == 255          # the card fills the stage rect
            assert im.getpixel((st["x"] + st["w"] // 2, st["y"] + st["h"] + 70))[3] == 0  # and nothing below it but the soft shadow
    finally:
        r.close()
    h = plates.build_html({"type": "counter", "value": 77400, "from": 1300, "duration": 2}, 540, 960, cfg)
    assert 'data-fmt="compact"' in h
    W = [{"word": w, "start": i * 0.4, "end": i * 0.4 + 0.35} for i, w in enumerate("Huntsville roofers your competitor has 140 reviews just type".split())]
    h = plates.build_html({"type": "captions", "words": W, "style": "duo", "position": "seam", "max_words": 3, "duration": 4}, 540, 960, cfg)
    assert 'class="l2"' in h and "style-duo" in h and "seam" in h
    h = plates.build_html({"type": "captions", "words": W, "style": "duo", "style_ranges": [{"from": 2.8, "to": 9, "style": "chip"}], "duration": 4}, 540, 960, cfg)
    assert "style-chip" in h and "style-duo" in h


def test_stack_layout_render(footage):
    edl = footage / "work" / "edl" / "SK_offer_noprice_angle_hook_5s_9x16_v1.yaml"
    edl.write_text("""
name: SK_offer_noprice_angle_hook_5s_9x16_v1
split: {style: stack}
clips:
  - {src: raw/landscape.mp4, in: 0.0, out: 3.0, layout: split, tighten: 0}
plates:
  - {type: counter, value: 140, from: 9, sub: "reviews (example)", at: 1.0, duration: 1.5}
""")
    final = render.render(edl, None, "source", proxy=False, keep_tmp=False, out_dir=None)
    sidecar = json.loads((final.parent / (final.stem + ".render.json")).read_text())
    assert sidecar["captions"]["style"] == "duo"
    # 0.5 s: the white stage card (top), light page background at the side, footage in the speaker card (bottom)
    r, g, b = mean_rgb(final, 0.5, "crop=iw*0.5:ih*0.05:iw*0.25:ih*0.2")
    assert min(r, g, b) > 230, (r, g, b)
    r, g, b = mean_rgb(final, 0.5, "crop=iw*0.02:ih*0.05:0:ih*0.3")
    assert r > 225 and abs(r - b) < 10, (r, g, b)                    # light page, neutral
    r2, g2, b2 = mean_rgb(final, 0.5, "crop=iw*0.6:ih*0.1:iw*0.2:ih*0.7")
    assert max(r2, g2, b2) < 200, (r2, g2, b2)                         # footage in the speaker card, not the light page
    # 2.0 s: the dark counter card sits exactly on the stage card
    r, g, b = mean_rgb(final, 2.0, "crop=iw*0.5:ih*0.03:iw*0.25:ih*0.16")
    assert max(r, g, b) < 60, (r, g, b)
    s = statuses(qa.qa_one(final, footage / "qa", -14, -1.0))
    assert not [k for k, v in s.items() if v == "FAIL"], s
