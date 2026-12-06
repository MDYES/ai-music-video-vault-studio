"""Cinematic, non-cheesy camera motion engine for AI photo stills (Ken Burns / Dolly / Breathe)."""
from __future__ import annotations

import math
import random
from typing import Any

STILL_MOTION_PROFILES: dict[str, dict[str, Any]] = {
    "drift_push_in": {
        "label": "35mm Slow Push-In",
        "description": "Subtiele, gewichtige dolly-voorwaarts zoals op een 35mm cinema-lens.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.00, "pos_x": 0.0, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.07, "pos_x": 0.0, "pos_y": 0.0},
        ],
    },
    "drift_pull_out": {
        "label": "Cinematic Reveal Pull-Out",
        "description": "Onthullende langzame zoom-uit om ruimte en schaal te geven.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.08, "pos_x": 0.0, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.01, "pos_x": 0.0, "pos_y": 0.0},
        ],
    },
    "horizon_pan_lr": {
        "label": "Dolly Slider L → R",
        "description": "Horizontale slider-beweging langs het onderwerp zonder zoom-gewiebel.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.10, "pos_x": -3.6, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.10, "pos_x": 3.6, "pos_y": 0.0},
        ],
    },
    "horizon_pan_rl": {
        "label": "Dolly Slider R → L",
        "description": "Horizontale slider-beweging van rechts naar links.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.10, "pos_x": 3.6, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.10, "pos_x": -3.6, "pos_y": 0.0},
        ],
    },
    "vert_tilt_up": {
        "label": "Tilt Reveal Omhoog",
        "description": "Langzame opwaartse camera-tilt (perfect voor landschappen of portretten).",
        "keyframes": [
            {"frac": 0.0, "scale": 1.10, "pos_x": 0.0, "pos_y": -3.0},
            {"frac": 1.0, "scale": 1.10, "pos_x": 0.0, "pos_y": 3.0},
        ],
    },
    "vert_tilt_down": {
        "label": "Tilt Reveal Omlaag",
        "description": "Langzame neerwaartse camera-tilt naar de grond/horizon.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.10, "pos_x": 0.0, "pos_y": 3.0},
            {"frac": 1.0, "scale": 1.10, "pos_x": 0.0, "pos_y": -3.0},
        ],
    },
    "anamorphic_breathe": {
        "label": "Anamorphic Breathe (Lange Projecties)",
        "description": "Organische ademende micro-drift — blijft minutenlang hypnotisch zonder cliché.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.02, "pos_x": -0.7, "pos_y": 0.25},
            {"frac": 0.52, "scale": 1.065, "pos_x": 0.7, "pos_y": -0.25},
            {"frac": 1.0, "scale": 1.03, "pos_x": 0.0, "pos_y": 0.0},
        ],
    },
    "diagonal_dolly": {
        "label": "Steadicam Float",
        "description": "Gecombineerde vloeiende diagonale zweefbeweging met lichte push.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.045, "pos_x": -1.5, "pos_y": -0.9},
            {"frac": 1.0, "scale": 1.11, "pos_x": 1.8, "pos_y": 0.9},
        ],
    },
    "beat_punch_hold": {
        "label": "Subtle Beat Punch + Drift",
        "description": "Korte impact-push op het in-punt, gevolgd door strakke langzame drift.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.00, "pos_x": 0.0, "pos_y": 0.0},
            {"frac": 0.16, "scale": 1.065, "pos_x": 0.0, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.095, "pos_x": 0.4, "pos_y": 0.0},
        ],
    },
    "static_breath": {
        "label": "Locked Frame (Puur Stil)",
        "description": "Volledig stilstaand beeld voor maximaal contrast of split-second flashes.",
        "keyframes": [
            {"frac": 0.0, "scale": 1.00, "pos_x": 0.0, "pos_y": 0.0},
            {"frac": 1.0, "scale": 1.00, "pos_x": 0.0, "pos_y": 0.0},
        ],
    },
}

PROFILE_KEYS = list(STILL_MOTION_PROFILES.keys())


def _clamp_pos_to_safe_bounds(scale: float, pos_x: float, pos_y: float) -> tuple[float, float]:
    """Guarantee zero black borders for every keyframe: |pos| <= (scale - 1.0) * 50 * 0.90."""
    max_shift = max(0.0, (scale - 1.0) * 50.0 * 0.90)
    clamped_x = max(-max_shift, min(max_shift, pos_x))
    clamped_y = max(-max_shift, min(max_shift, pos_y))
    return round(clamped_x, 4), round(clamped_y, 4)


def compute_still_keyframes(
    profile_name: str,
    duration_sec: float,
    subtlety: float = 1.0,
) -> list[dict[str, float]]:
    """Compute time-stamped scale/position keyframes with strict no-black-border safety."""
    prof = STILL_MOTION_PROFILES.get(profile_name, STILL_MOTION_PROFILES["drift_push_in"])
    subtlety = max(0.25, min(1.8, float(subtlety)))
    dur = max(0.05, float(duration_sec))

    # For very short flashes (< 0.45s), lock scale/pos or keep minimal punch so no jitter occurs
    if dur < 0.45 and profile_name != "beat_punch_hold":
        prof = STILL_MOTION_PROFILES["static_breath"]

    out: list[dict[str, float]] = []
    for kf in prof["keyframes"]:
        raw_scale = 1.0 + (kf["scale"] - 1.0) * subtlety
        scale = round(max(1.0, min(1.30, raw_scale)), 5)
        raw_x = kf["pos_x"] * subtlety
        raw_y = kf["pos_y"] * subtlety
        cx, cy = _clamp_pos_to_safe_bounds(scale, raw_x, raw_y)
        out.append(
            {
                "frac": float(kf["frac"]),
                "time": round(float(kf["frac"]) * dur, 6),
                "scale": scale,
                "pos_x": cx,
                "pos_y": cy,
            }
        )
    return out


def choose_cinematic_still_motion(
    slot_energy: float,
    slot_duration: float,
    mode: str = "narrative_arc",
    prev_profile: str | None = None,
    asset_preset: str = "auto",
    rng: random.Random | None = None,
) -> str:
    """Select an appropriate, tasteful still camera move avoiding consecutive opposite pans."""
    if asset_preset and asset_preset != "auto" and asset_preset in STILL_MOTION_PROFILES:
        return asset_preset

    if slot_duration < 0.35:
        return "static_breath"

    r = rng or random.Random(42)

    if mode == "cinematic_projection" or slot_duration >= 5.0:
        pool = [
            "anamorphic_breathe",
            "drift_push_in",
            "drift_pull_out",
            "horizon_pan_lr",
            "horizon_pan_rl",
            "vert_tilt_up",
            "diagonal_dolly",
        ]
    elif slot_energy >= 7.2 or mode in ("beat_locked", "psychedelic_strobe"):
        pool = [
            "beat_punch_hold",
            "drift_push_in",
            "diagonal_dolly",
            "horizon_pan_lr",
            "horizon_pan_rl",
            "drift_pull_out",
        ]
    else:
        pool = [
            "drift_push_in",
            "drift_pull_out",
            "horizon_pan_lr",
            "horizon_pan_rl",
            "vert_tilt_up",
            "vert_tilt_down",
            "anamorphic_breathe",
            "diagonal_dolly",
        ]

    # Avoid jarring back-to-back opposite pans/tilts or identical profile
    opposite = {
        "horizon_pan_lr": "horizon_pan_rl",
        "horizon_pan_rl": "horizon_pan_lr",
        "vert_tilt_up": "vert_tilt_down",
        "vert_tilt_down": "vert_tilt_up",
    }
    filtered = [
        p for p in pool
        if p != prev_profile and p != opposite.get(prev_profile or "", "")
    ]
    return r.choice(filtered or pool)


def build_zoompan_args(
    out_w: int,
    out_h: int,
    duration_sec: float,
    fps: float,
    profile_name: str,
    subtlety: float = 1.0,
) -> str:
    """
    Build the FFmpeg zoompan argument string shared by FFmpeg CLI and PyAV libavfilter.
    Commas inside single-quoted expressions are NOT escaped with backslashes (verified against libavfilter).
    """
    n_frames = max(1, int(round(max(0.08, duration_sec) * fps)))
    kfs = compute_still_keyframes(profile_name, duration_sec, subtlety=subtlety)

    if len(kfs) == 2:
        k0, k1 = kfs[0], kfs[1]
        denom = max(1, n_frames - 1)
        ease = f"(0.5-0.5*cos(PI*on/{denom}))"
        z_expr = f"{k0['scale']:.5f}+({k1['scale'] - k0['scale']:.5f})*{ease}"
        px_expr = f"({k0['pos_x']:.4f}+({k1['pos_x'] - k0['pos_x']:.4f})*{ease})"
        py_expr = f"({k0['pos_y']:.4f}+({k1['pos_y'] - k0['pos_y']:.4f})*{ease})"
    else:
        k0, k1, k2 = kfs[0], kfs[1], kfs[2]
        mid_f = max(1, int(round(k1["frac"] * max(1, n_frames - 1))))
        rem_f = max(1, (n_frames - 1) - mid_f)
        t1 = f"clip(on/{mid_f},0,1)"
        t2 = f"clip((on-{mid_f})/{rem_f},0,1)"
        e1 = f"(0.5-0.5*cos(PI*{t1}))"
        e2 = f"(0.5-0.5*cos(PI*{t2}))"
        z_expr = (
            f"{k0['scale']:.5f}"
            f"+({k1['scale'] - k0['scale']:.5f})*{e1}"
            f"+({k2['scale'] - k1['scale']:.5f})*{e2}"
        )
        px_expr = (
            f"({k0['pos_x']:.4f}"
            f"+({k1['pos_x'] - k0['pos_x']:.4f})*{e1}"
            f"+({k2['pos_x'] - k1['pos_x']:.4f})*{e2})"
        )
        py_expr = (
            f"({k0['pos_y']:.4f}"
            f"+({k1['pos_y'] - k0['pos_y']:.4f})*{e1}"
            f"+({k2['pos_y'] - k1['pos_y']:.4f})*{e2})"
        )

    x_expr = f"clip((iw-iw/zoom)/2+({px_expr}/100)*iw,0,iw-iw/zoom)"
    # Note: in FCPXML +y is up, in FFmpeg y=0 is top, so subtract py_expr to match direction
    y_expr = f"clip((ih-ih/zoom)/2-({py_expr}/100)*ih,0,ih-ih/zoom)"

    return (
        f"z='{z_expr}':x='{x_expr}':y='{y_expr}':"
        f"d={n_frames}:s={out_w}x{out_h}:fps={fps:.4f}"
    )


def build_ffmpeg_still_filter(
    out_w: int,
    out_h: int,
    duration_sec: float,
    fps: float,
    profile_name: str,
    subtlety: float = 1.0,
) -> str:
    """
    Build a smooth, subpixel-stable FFmpeg -vf filter chain for an animated still image.
    Upscales 2x before zoompan to eliminate integer rounding jitter on slow cinema drifts.
    """
    up_w = out_w * 2
    up_h = out_h * 2
    prep = (
        f"scale={up_w}:{up_h}:force_original_aspect_ratio=increase,"
        f"crop={up_w}:{up_h},setsar=1"
    )
    zp_args = build_zoompan_args(
        out_w=out_w,
        out_h=out_h,
        duration_sec=duration_sec,
        fps=fps,
        profile_name=profile_name,
        subtlety=subtlety,
    )
    return f"{prep},zoompan={zp_args},format=yuv420p"
