"""Generate a realistic temporary synthetic AI Music Video Vault for automated testing."""
from __future__ import annotations

import array
from fractions import Fraction
import math
import sqlite3
from pathlib import Path
import wave

import av
from PIL import Image, ImageDraw


def _write_wav_120bpm(out_path: Path, duration_sec: float = 16.0, sr: int = 22050) -> Path:
    """Create a 16s 120 BPM track with Intro (0-4s), Build-up (4-8s), Drop (8-12s), Outro (12-16s)."""
    n_samples = int(duration_sec * sr)
    buf = array.array("h", [0] * n_samples)

    for i in range(n_samples):
        t = i / float(sr)
        # Base warm harmonic chord
        pad = 0.14 * math.sin(2.0 * math.pi * 110.0 * t) + 0.08 * math.sin(2.0 * math.pi * 164.81 * t)
        beat_phase = (t % 0.5)  # 120 BPM => 0.5s period

        if t < 4.0:
            # Quiet Intro
            sig = pad * 0.45
        elif t < 8.0:
            # Build-up with rising gain and eighth-note soft ticks
            prog = (t - 4.0) / 4.0
            tick = math.exp(-(t % 0.25) * 45.0) * math.sin(2.0 * math.pi * 880.0 * t) * (0.25 + 0.35 * prog)
            sig = pad * (0.55 + 0.5 * prog) + tick
        elif t < 12.0:
            # Energetic Drop: strong 120 BPM kick + crisp transient + loud synth
            kick = math.exp(-beat_phase * 28.0) * math.sin(2.0 * math.pi * (95.0 - 50.0 * min(1.0, beat_phase * 8.0)) * beat_phase)
            hihat = math.exp(-((t % 0.25) * 75.0)) * (1.0 if int(t * 8) % 2 else -1.0) * 0.22
            sig = pad * 1.45 + 0.65 * kick + hihat
        else:
            # Calm Outro fade
            fade = max(0.1, 1.0 - (t - 12.0) / 4.0)
            sig = pad * 0.55 * fade

        val = max(-32767, min(32767, int(sig * 26000)))
        buf[i] = val

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf.tobytes())
    return out_path


def _write_wav_ambient(out_path: Path, duration_sec: float = 16.0, sr: int = 22050) -> Path:
    """Create a 16s purely harmonic ambient drone track with zero percussive beats."""
    n_samples = int(duration_sec * sr)
    buf = array.array("h", [0] * n_samples)

    for i in range(n_samples):
        t = i / float(sr)
        # Slow 6-second breathing LFO envelope
        swell = 0.25 + 0.65 * (0.5 - 0.5 * math.cos(2.0 * math.pi * t / 8.0))
        sig = swell * (
            0.35 * math.sin(2.0 * math.pi * 110.0 * t)
            + 0.25 * math.sin(2.0 * math.pi * 165.0 * t)
            + 0.15 * math.sin(2.0 * math.pi * 220.5 * t)
        )
        buf[i] = max(-32767, min(32767, int(sig * 24000)))

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(out_path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(buf.tobytes())
    return out_path


def _write_test_mp4(
    out_path: Path,
    duration_sec: float,
    base_rgb: tuple[int, int, int],
    motion_speed: float,
    w: int = 320,
    h: int = 180,
    fps: int = 24,
) -> Path:
    """Generate a real playable H.264 MP4 clip with controllable visual motion speed."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    n_frames = int(round(duration_sec * fps))
    with av.open(str(out_path), mode="w") as container:
        stream = container.add_stream("libx264", rate=fps)
        stream.width = w
        stream.height = h
        stream.pix_fmt = "yuv420p"
        stream.time_base = Fraction(1, fps)
        stream.options = {"preset": "ultrafast", "crf": "26"}

        for f in range(n_frames):
            img = Image.new("RGB", (w, h), base_rgb)
            draw = ImageDraw.Draw(img)
            if motion_speed > 0:
                # Moving bright rectangle / diagonal sweep to produce genuine optical motion energy
                cx = int((f * motion_speed * 9) % (w - 40))
                cy = int((f * motion_speed * 5) % (h - 40))
                accent = (
                    (base_rgb[0] + 150) % 256,
                    (base_rgb[1] + 180) % 256,
                    (base_rgb[2] + 200) % 256,
                )
                draw.rectangle([cx, cy, cx + 48, cy + 48], fill=accent)
                if motion_speed >= 3.0:
                    # Extra flashing grid lines for high-energy action clip
                    bx = int(((n_frames - f) * motion_speed * 13) % max(1, w - 30))
                    draw.ellipse([bx, 20, bx + 42, h - 20], outline=(255, 255, 255), width=4)
            vf = av.VideoFrame.from_image(img)
            vf.pts = f
            for pkt in stream.encode(vf):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    return out_path


def _write_test_png(
    out_path: Path,
    base_rgb: tuple[int, int, int],
    high_detail: bool = False,
    w: int = 640,
    h: int = 360,
) -> Path:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (w, h), base_rgb)
    draw = ImageDraw.Draw(img)
    # Draw crisp horizon & geometric focal subject so zoom/pan is clearly visible
    draw.rectangle([0, h // 2, w, h], fill=(max(0, base_rgb[0] - 25), max(0, base_rgb[1] - 25), max(0, base_rgb[2] - 25)))
    draw.ellipse([w // 2 - 70, h // 2 - 70, w // 2 + 70, h // 2 + 70], fill=(235, 210, 250), outline=(40, 220, 240), width=4)
    if high_detail:
        for gx in range(0, w, 32):
            draw.line([(gx, 0), (w - gx, h)], fill=(255, 90, 200), width=2)
    img.save(out_path, format="PNG")
    return out_path


def create_synthetic_vault(vault_dir: Path) -> dict[str, Path]:
    """Build a full temporary vault including Marc's exact legacy catalog.db schema."""
    catalog_dir = vault_dir / "_catalog"
    clips_dir = vault_dir / "clips"
    stills_dir = vault_dir / "stills"
    music_dir = vault_dir / "_music"
    for d in (catalog_dir, clips_dir, stills_dir, music_dir):
        d.mkdir(parents=True, exist_ok=True)

    beat_wav = _write_wav_120bpm(music_dir / "beat_120bpm_track.wav", duration_sec=16.0)
    ambient_wav = _write_wav_ambient(music_dir / "ambient_projection.wav", duration_sec=16.0)

    # 5 videos with varied motion speed, colors, and even spaces/accents in filename
    vid_specs = [
        ("vid_01", "01_calm_forest.mp4", (18, 52, 42), 0.1, 4.5, 10, "Scène 1 - Bos", "establishing", "push_in", 4, 2, "mistig_bos"),
        ("vid_02", "02_amber_drift.mp4", (140, 82, 30), 1.0, 4.0, 20, "Scène 2 - Stad", "wide", "pan_left", 4, 5, "golden_hour"),
        ("vid_03", "03_action_pulse.mp4", (165, 30, 120), 4.2, 4.0, 30, "Scène 3 - Drop", "close_up", "fpv", 5, 9, "neon_strobe"),
        ("vid_04", "Scène 4 — Neon Café.mp4", (35, 120, 175), 3.6, 3.8, 40, "Scène 3 - Drop", "medium", "tracking", 5, 8, "cyber_rain"),
        ("vid_05", "05_outro_horizon.mp4", (30, 35, 78), 0.2, 4.5, 50, "Scène 4 - Outro", "wide", "pull_out", 4, 3, "nacht_rust"),
    ]

    still_specs = [
        ("img_01", "still_01_mist.png", (28, 70, 62), False, 15, "Scène 1 - Bos", "wide", 5, 3, "mistig_bos"),
        ("img_02", "still_02_fractal.png", (95, 25, 155), True, 35, "Scène 3 - Drop", "insert", 4, 6, "psychedelisch"),
        ("img_03", "still_03_temple.png", (175, 115, 55), True, 45, "Scène 4 - Outro", "establishing", 5, 4, "gouden_licht"),
    ]

    # Build legacy catalog.db WITHOUT the new analyzer columns to verify safe migration
    db_path = catalog_dir / "catalog.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE media_assets (
            file_id TEXT PRIMARY KEY,
            filename TEXT,
            rel_path TEXT,
            media_type TEXT,
            platform TEXT,
            resolution TEXT,
            duration_sec REAL,
            fps REAL,
            rating INTEGER,
            motion_energy INTEGER,
            camera_move TEXT,
            tags TEXT,
            prompt TEXT,
            created_at TEXT,
            scene_order INTEGER DEFAULT 999,
            scene_label TEXT DEFAULT '',
            shot_type TEXT DEFAULT 'unknown',
            mood TEXT DEFAULT ''
        )
        """
    )

    for idx, (fid, fname, rgb, spd, dur, s_ord, s_lbl, shot, cam, rat, eng, mood) in enumerate(vid_specs):
        rel = f"clips/{fname}"
        _write_test_mp4(vault_dir / rel, duration_sec=dur, base_rgb=rgb, motion_speed=spd)
        conn.execute(
            """
            INSERT INTO media_assets (
                file_id, filename, rel_path, media_type, platform, resolution,
                duration_sec, fps, rating, motion_energy, camera_move, tags,
                prompt, created_at, scene_order, scene_label, shot_type, mood
            ) VALUES (?, ?, ?, 'video', 'gemini', '320x180', ?, 24.0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fid, fname, rel, dur, rat, eng, cam, f"@{mood} @test",
                f"Test prompt voor {fname}", f"2026-12-01T00:0{idx}:00Z",
                s_ord, s_lbl, shot, mood,
            ),
        )

    for idx, (fid, fname, rgb, detail, s_ord, s_lbl, shot, rat, eng, mood) in enumerate(still_specs):
        rel = f"stills/{fname}"
        _write_test_png(vault_dir / rel, base_rgb=rgb, high_detail=detail)
        conn.execute(
            """
            INSERT INTO media_assets (
                file_id, filename, rel_path, media_type, platform, resolution,
                duration_sec, fps, rating, motion_energy, camera_move, tags,
                prompt, created_at, scene_order, scene_label, shot_type, mood
            ) VALUES (?, ?, ?, 'image', 'midjourney', '640x360', 0.0, 24.0, ?, ?, 'static', ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fid, fname, rel, rat, eng, f"@{mood} @still",
                f"Midjourney still {fname}", f"2026-12-01T01:0{idx}:00Z",
                s_ord, s_lbl, shot, mood,
            ),
        )

    conn.commit()
    conn.close()

    return {
        "vault_dir": vault_dir,
        "db_path": db_path,
        "beat_wav": beat_wav,
        "ambient_wav": ambient_wav,
    }
