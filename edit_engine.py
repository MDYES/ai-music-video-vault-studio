"""Dynamic music-driven montage engine with Regisseur Auto-Director, constraints & A/B/C takes."""
from __future__ import annotations

import copy
import math
import random
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import config
from audio_analyzer import get_section_at, sample_curve_at
from still_motion import choose_cinematic_still_motion
from timeline_state import TimelineState, normalize_clip_effects


@dataclass
class EditSettings:
    mode: str = "alchemist_auto"
    fps: float = 24.0
    # Algorithmic constraints & exploration
    music_adherence: int = 78           # 0..100: how tightly cut boundaries lock to beats/energy/phrases
    story_order_lock: int = 55          # 0..100: 100 = strictly follow scene_order
    strobe_bpm_exploration: int = 35    # 0..100: willingness to split drops into fast rhythmic strobe bursts
    pacing_min_sec: float = 0.25        # hard lower floor for cuts (can be <= 0.25 in strobe)
    pacing_max_sec: float = 10.0        # upper ceiling for calm/cinematic holds
    stills_ratio_target: int = 0        # 0 = video-only default; 100 = stills equal weight with video
    still_subtlety: float = 1.0         # 0.5..1.5 multiplier for Ken Burns amplitude
    repetition_cooldown: int = 4        # min slots before reusing the same asset
    unique_clips_only: bool = False
    color_flow_mode: str = "smooth"     # neutral | smooth | drop_contrast | psychedelic_contrast
    camera_grammar: bool = True
    build_up_riser: bool = True
    artifact_guard_sec: float = 0.35
    cross_dissolve_calm: int = 35       # 0..100 probability/duration factor for dissolves on calm cuts
    beat_anticipation_ms: int = -33     # -80..0ms shift before beat for perceptual tightness
    allow_subtle_retime: bool = True    # 0.85x..1.15x micro-retime when clip is slightly short
    enable_v2_runner_ups: bool = True
    enable_v3_flashes: bool = True
    allow_muted_as_flashes: bool = True
    include_story_gaps: bool = False
    strict_story_lock: bool = False     # Hard lock: strictly preserve story_order, never reorder or splice atmosphere clips
    plot_clip_min_sec: float = 4.0      # Minimum narrative hold reserved for assets marked is_plot_clip=True
    seed: int = 42

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, raw: dict[str, Any] | None) -> "EditSettings":
        valid = set(cls.__dataclass_fields__.keys())
        data = {k: v for k, v in (raw or {}).items() if k in valid}
        return cls(**data)


PRESETS: dict[str, dict[str, Any]] = {
    "alchemist_auto": {
        "label": "✨ Regisseur Auto-Director (Adaptief)",
        "description": "Past zich slim aan het muzieknummer aan: strak ritmisch op beat-tracks, ademend cinematisch op projecties.",
        "overrides": {
            "mode": "alchemist_auto",
            "music_adherence": 82,
            "story_order_lock": 55,
            "strobe_bpm_exploration": 40,
            "pacing_min_sec": 0.28,
            "pacing_max_sec": 9.5,
            "stills_ratio_target": 0,
            "still_subtlety": 0.95,
            "cross_dissolve_calm": 40,
            "color_flow_mode": "smooth",
            "build_up_riser": True,
            "enable_v3_flashes": True,
        },
    },
    "cinematic_projection": {
        "label": "🌌 Lange Cinematische Projectie",
        "description": "Ademende lange shots, vloeiende cross-dissolves en elegante Anamorphic Breathe still-bewegingen.",
        "overrides": {
            "mode": "cinematic_projection",
            "music_adherence": 55,
            "story_order_lock": 65,
            "strobe_bpm_exploration": 0,
            "pacing_min_sec": 3.5,
            "pacing_max_sec": 14.0,
            "stills_ratio_target": 0,
            "still_subtlety": 0.85,
            "cross_dissolve_calm": 80,
            "color_flow_mode": "smooth",
            "build_up_riser": False,
            "beat_anticipation_ms": 0,
            "enable_v3_flashes": True,
        },
    },
    "narrative_arc": {
        "label": "🎬 Narrative Cinema Arc",
        "description": "Volgt primair jouw Storyboard-volgorde en scènes, terwijl het kniptempo meebeweegt met de muziekboog.",
        "overrides": {
            "mode": "narrative_arc",
            "music_adherence": 76,
            "story_order_lock": 85,
            "strobe_bpm_exploration": 20,
            "pacing_min_sec": 0.75,
            "pacing_max_sec": 8.0,
            "stills_ratio_target": 0,
            "still_subtlety": 0.95,
            "cross_dissolve_calm": 35,
            "color_flow_mode": "drop_contrast",
            "build_up_riser": True,
            "enable_v3_flashes": True,
        },
    },
    "beat_locked": {
        "label": "⚡ Strak Beat-Locked Ritme",
        "description": "Hard cuts op maten en beats, build-up accelerators richting drops en punchy camera-flow.",
        "overrides": {
            "mode": "beat_locked",
            "music_adherence": 94,
            "story_order_lock": 30,
            "strobe_bpm_exploration": 48,
            "pacing_min_sec": 0.25,
            "pacing_max_sec": 4.5,
            "stills_ratio_target": 0,
            "still_subtlety": 1.05,
            "cross_dissolve_calm": 0,
            "color_flow_mode": "drop_contrast",
            "build_up_riser": True,
            "beat_anticipation_ms": -35,
            "enable_v3_flashes": True,
        },
    },
    "psychedelic_strobe": {
        "label": "🔮 Psychedelische Strobe & BPM Exploration",
        "description": "Maximale dynamiek: hypnotische kleuromslagen, 1/2- en 1/4-beat strobe clusters op pieken en V3 flashes.",
        "overrides": {
            "mode": "psychedelic_strobe",
            "music_adherence": 96,
            "story_order_lock": 15,
            "strobe_bpm_exploration": 88,
            "pacing_min_sec": 0.16,
            "pacing_max_sec": 5.0,
            "stills_ratio_target": 0,
            "still_subtlety": 1.15,
            "cross_dissolve_calm": 20,
            "color_flow_mode": "psychedelic_contrast",
            "build_up_riser": True,
            "beat_anticipation_ms": -38,
            "enable_v3_flashes": True,
        },
    },
}


def settings_from_preset(preset_key: str, fps: float = 24.0, seed: int = 42) -> EditSettings:
    p = PRESETS.get(preset_key, PRESETS["alchemist_auto"])
    s = EditSettings(fps=fps, seed=seed)
    for k, v in p["overrides"].items():
        setattr(s, k, v)
    return s


def _quantize_time(t: float, fps: float) -> float:
    return round(round(t * fps) / fps, 6)


def _hex_to_rgb_norm(hex_col: str) -> tuple[float, float, float]:
    if not hex_col or not hex_col.startswith("#") or len(hex_col) != 7:
        return (0.5, 0.5, 0.5)
    try:
        r = int(hex_col[1:3], 16) / 255.0
        g = int(hex_col[3:5], 16) / 255.0
        b = int(hex_col[5:7], 16) / 255.0
        return (r, g, b)
    except ValueError:
        return (0.5, 0.5, 0.5)


def _color_distance(c1: str, c2: str) -> float:
    r1, g1, b1 = _hex_to_rgb_norm(c1)
    r2, g2, b2 = _hex_to_rgb_norm(c2)
    return math.sqrt(((r1 - r2) ** 2 + (g1 - g2) ** 2 + (b1 - b2) ** 2) / 3.0)


def _is_still_asset(asset: dict[str, Any]) -> bool:
    """Return True if an asset is a still image (never excluded for duration == 0/None)."""
    return str(asset.get("media_type") or "").strip().lower() in ("image", "still", "photo")


def _get_effective_energy(asset: dict[str, Any]) -> float:
    manual = asset.get("motion_energy")
    auto_e = asset.get("auto_motion_energy")
    if manual is not None and auto_e is not None:
        return 0.45 * float(manual) + 0.55 * float(auto_e)
    if auto_e is not None:
        return float(auto_e)
    if manual is not None:
        return float(manual)
    for fallback_key in ("energy_score", "energy", "motion_score"):
        val = asset.get(fallback_key)
        if val is not None:
            return float(val)
    return 5.0


def _resolve_asset_source_path(asset: dict[str, Any] | None, vault_dir: Path | None = None) -> str:
    """Resolve full original non-destructive file path for an asset."""
    if not isinstance(asset, dict):
        return ""
    for key in ("source_path", "abs_path", "path"):
        raw = str(asset.get(key) or "").strip()
        if raw:
            return raw
    rel = str(asset.get("rel_path") or "").strip()
    if rel:
        v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
        try:
            return str((v_dir / rel).expanduser().resolve())
        except OSError:
            return str(v_dir / rel)
    return ""


def _is_plot_clip_asset(asset: dict[str, Any] | None) -> bool:
    """Return True when an asset is protected as a narrative Plot-clip."""
    if not isinstance(asset, dict):
        return False
    return bool(asset.get("is_plot_clip"))


def _compute_plot_clip_min_duration(
    asset: dict[str, Any],
    settings: EditSettings,
    beat_sec: float,
) -> float:
    """Compute minimum beat-aligned hold duration reserved for a Plot-clip."""
    base_min = max(2.0, float(getattr(settings, "plot_clip_min_sec", 4.0) or 4.0))
    # Reserve at least 1 full 4-beat bar or plot_clip_min_sec (whichever is larger)
    bar_min = max(base_min, beat_sec * 4.0)
    if _is_still_asset(asset):
        return round(bar_min, 4)
    raw_dur = float(asset.get("duration_sec") or 0.0)
    if raw_dur <= 0.0:
        return round(bar_min, 4)
    # Never ask for more than the clip's actual full duration (leave a tiny margin if usable window is slightly smaller)
    return round(min(raw_dur, bar_min), 4)


def _merge_consecutive_slots(slot_group: list[dict[str, Any]]) -> dict[str, Any]:
    """Merge a contiguous slice of beat-grid slots into a single beat-aligned slot."""
    first = dict(slot_group[0])
    last = slot_group[-1]
    s_t = float(first["start_sec"])
    e_t = float(last["end_sec"])
    dur = round(max(0.04, e_t - s_t), 6)
    first["end_sec"] = e_t
    first["duration_sec"] = dur
    first["energy"] = round(sum(float(x.get("energy") or 5.0) for x in slot_group) / len(slot_group), 2)
    first["percussive"] = round(sum(float(x.get("percussive") or 5.0) for x in slot_group) / len(slot_group), 2)
    first["harmonic"] = round(sum(float(x.get("harmonic") or 5.0) for x in slot_group) / len(slot_group), 2)
    first["is_strobe_burst"] = False
    return first


def is_asset_muted(asset: dict[str, Any]) -> bool:
    """Return True if an asset (video or still) is hard-muted in Scene-Studio."""
    return bool(asset.get("preview_muted") or asset.get("is_muted") or asset.get("scene_muted"))


def _is_hard_muted_asset(asset: dict[str, Any], hard_muted_ids: set[str] | None = None) -> bool:
    """Return True if an asset is muted in Scene-Studio or in `hard_muted_ids`."""
    fid = str(asset.get("file_id") or "").strip()
    return is_asset_muted(asset) or bool(hard_muted_ids and fid and fid in hard_muted_ids)


def summarize_mute_state(
    scoped_assets: list[dict[str, Any]],
    *,
    story_analysis: dict[str, Any] | None = None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    hard_muted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Compute transparent breakdown of Scene-Studio hard mutes, story mutes, restorations, and active clips."""
    hard_ids = {str(x).strip() for x in (hard_muted_ids or set()) if str(x or "").strip()}
    unmuted = {str(x).strip() for x in (manual_unmuted_ids or set()) if str(x or "").strip()}
    manual_muted = {str(x).strip() for x in (manual_muted_ids or set()) if str(x or "").strip()}

    ai_muted_reasons: dict[str, str] = {}
    if isinstance(story_analysis, dict):
        for m in story_analysis.get("muted") or []:
            if isinstance(m, dict):
                fid = str(m.get("file_id") or "").strip()
                if fid:
                    ai_muted_reasons[fid] = str(m.get("reason") or "")

    scene_studio_muted: list[dict[str, str]] = []
    story_ai_muted: list[dict[str, str]] = []
    story_restored: list[dict[str, str]] = []
    story_manual_muted: list[dict[str, str]] = []
    story_effective_muted: list[dict[str, str]] = []
    active_assets: list[dict[str, str]] = []

    for a in scoped_assets:
        fid = str(a.get("file_id") or "").strip()
        fname = str(a.get("filename") or fid or "").strip()
        mtype = str(a.get("media_type") or "video")
        entry: dict[str, Any] = {
            "file_id": fid,
            "filename": fname,
            "media_type": mtype,
            "rel_path": str(a.get("rel_path") or ""),
            "source_path": _resolve_asset_source_path(a),
            "duration_sec": float(a.get("duration_sec") or 0.0),
        }
        if _is_hard_muted_asset(a, hard_ids):
            scene_studio_muted.append(entry)
            continue

        is_ai = fid in ai_muted_reasons
        is_manual = fid in manual_muted
        is_restored = is_ai and (fid in unmuted)
        if is_ai:
            ai_entry = {**entry, "reason": ai_muted_reasons[fid]}
            story_ai_muted.append(ai_entry)
            if is_restored:
                story_restored.append(ai_entry)
        if is_manual:
            story_manual_muted.append(entry)

        if (is_ai and not is_restored) or is_manual:
            story_effective_muted.append({**entry, "reason": ai_muted_reasons.get(fid, "Handmatig gemute")})
        else:
            active_assets.append(entry)

    return {
        "total_scoped_count": len(scoped_assets),
        "scene_studio_muted": scene_studio_muted,
        "scene_studio_muted_count": len(scene_studio_muted),
        "story_ai_muted": story_ai_muted,
        "story_ai_muted_count": len(story_ai_muted),
        "story_restored": story_restored,
        "story_restored_count": len(story_restored),
        "story_manual_muted": story_manual_muted,
        "story_manual_muted_count": len(story_manual_muted),
        "story_effective_muted": story_effective_muted,
        "story_effective_muted_count": len(story_effective_muted),
        "active_assets": active_assets,
        "active_count": len(active_assets),
    }


def _extract_story_controls(
    story_analysis: dict[str, Any] | None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Extract effective mute IDs, per-clip beat assignments, beat camera targets, and story gaps."""
    unmuted = {str(x).strip() for x in (manual_unmuted_ids or set()) if str(x or "").strip()}
    manual_muted = {str(x).strip() for x in (manual_muted_ids or set()) if str(x or "").strip()}
    ai_muted: set[str] = set()
    assignments_map: dict[str, dict[str, Any]] = {}
    beat_camera_map: dict[int, str] = {}
    gaps: list[dict[str, Any]] = []
    num_beats = 0

    if isinstance(story_analysis, dict) and story_analysis:
        beats = story_analysis.get("beats") or []
        if isinstance(beats, list):
            for idx, b in enumerate(beats, start=1):
                if not isinstance(b, dict):
                    continue
                try:
                    b_idx = int(b.get("beat_idx") or idx)
                except (TypeError, ValueError):
                    b_idx = idx
                num_beats = max(num_beats, b_idx)
                exp_cam = str(b.get("expected_camera") or "").strip().lower()
                if exp_cam:
                    beat_camera_map[b_idx] = exp_cam

        for m in story_analysis.get("muted") or []:
            if isinstance(m, dict):
                fid = str(m.get("file_id") or "").strip()
                if fid:
                    ai_muted.add(fid)

        for a in story_analysis.get("assignments") or []:
            if not isinstance(a, dict):
                continue
            fid = str(a.get("file_id") or "").strip()
            if not fid:
                continue
            try:
                b_idx = int(a.get("beat_idx") or 1)
            except (TypeError, ValueError):
                b_idx = 1
            try:
                fit = float(a.get("fit_score") if a.get("fit_score") is not None else 0.5)
            except (TypeError, ValueError):
                fit = 0.5
            assignments_map[fid] = {
                "beat_idx": max(1, b_idx),
                "fit_score": max(0.0, min(1.0, fit)),
                "camera_type": str(a.get("camera_type") or "").strip().lower(),
                "reason": str(a.get("reason") or ""),
            }
            num_beats = max(num_beats, b_idx)

        raw_gaps = story_analysis.get("gaps") or []
        if isinstance(raw_gaps, list):
            gaps = [dict(g) for g in raw_gaps if isinstance(g, dict)]

    effective_muted = (ai_muted - unmuted) | manual_muted
    return {
        "effective_muted_ids": effective_muted,
        "assignments_map": assignments_map,
        "beat_camera_map": beat_camera_map,
        "num_beats": num_beats,
        "gaps": gaps,
    }


def select_director_pools(
    scoped_assets: list[dict[str, Any]],
    all_assets: list[dict[str, Any]],
    scope_mode: str = "vault",
    exclude_muted: bool = True,
    allow_cross_scene_stills: bool = False,
    target_scene_name: str = "",
    story_analysis: dict[str, Any] | None = None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    allow_muted_as_flashes: bool = True,
    hard_muted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Build consistent active montage pool + strobe still pool respecting scene scope, hard Scene-Studio mutes & story mutes."""
    _ = exclude_muted  # Scene-Studio mutes are always hard-excluded from montage & render.
    hard_ids = {str(x).strip() for x in (hard_muted_ids or set()) if str(x or "").strip()}
    eff_scoped = list(scoped_assets)
    if scope_mode == "scene" and (target_scene_name or "").strip():
        tgt_norm = target_scene_name.strip().lower()
        eff_scoped = [
            a for a in eff_scoped
            if str(a.get("scene_label") or "").strip().lower() == tgt_norm
        ]

    story_ctrl = _extract_story_controls(
        story_analysis,
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
    )
    story_muted_ids: set[str] = story_ctrl["effective_muted_ids"]

    muted_skipped = sum(1 for a in eff_scoped if _is_hard_muted_asset(a, hard_ids))
    muted_stills_skipped = sum(
        1 for a in eff_scoped if _is_still_asset(a) and _is_hard_muted_asset(a, hard_ids)
    )
    base_unmuted = [a for a in eff_scoped if not _is_hard_muted_asset(a, hard_ids)]
    active_pool = [a for a in base_unmuted if str(a.get("file_id") or "") not in story_muted_ids]
    story_muted_skipped = len(base_unmuted) - len(active_pool)

    muted_flash_candidates: list[dict[str, Any]] = []
    if allow_muted_as_flashes and story_muted_ids:
        muted_flash_candidates = [
            a
            for a in base_unmuted
            if not _is_hard_muted_asset(a, hard_ids)
            and str(a.get("file_id") or "") in story_muted_ids
            and _get_effective_energy(a) >= 6.0
        ]

    scene_own_stills = [a for a in active_pool if _is_still_asset(a)]
    use_vault_stills = (scope_mode == "vault") or bool(allow_cross_scene_stills)
    if use_vault_stills:
        strobe_stills = [
            a
            for a in all_assets
            if _is_still_asset(a)
            and not _is_hard_muted_asset(a, hard_ids)
            and str(a.get("file_id") or "") not in story_muted_ids
        ]
    else:
        strobe_stills = list(scene_own_stills)

    mute_summary = summarize_mute_state(
        eff_scoped,
        story_analysis=story_analysis,
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
        hard_muted_ids=hard_ids,
    )

    return {
        "active_pool": active_pool,
        "scene_own_stills": scene_own_stills,
        "strobe_stills": strobe_stills,
        "muted_flash_candidates": muted_flash_candidates,
        "muted_skipped": muted_skipped,
        "story_muted_skipped": story_muted_skipped,
        "muted_stills_skipped": muted_stills_skipped,
        "uses_cross_scene_stills": use_vault_stills and scope_mode != "vault",
        "mute_summary": mute_summary,
    }


def validate_timeline_scene_membership(
    timeline: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    target_scene_name: str,
    allow_cross_scene_stills: bool = False,
) -> bool:
    """Hard pre-render invariant: when a specific scene is selected, EVERY slot and flash MUST belong to it.

    Raises ``ValueError`` with offending items if any foreign-scene asset is found.
    Returns ``True`` when valid (or when ``target_scene_name`` is empty, meaning all scenes/Vault).
    """
    tgt = (target_scene_name or "").strip()
    if not tgt:
        return True
    tgt_norm = tgt.lower()
    violations: list[str] = []

    for sl in timeline.get("slots") or []:
        if sl.get("is_gap_placeholder"):
            continue
        slot_idx = sl.get("slot_idx")
        for track_key in ("v1_file_id", "v2_file_id"):
            fid = sl.get(track_key)
            if not fid:
                continue
            asset = assets_by_id.get(fid)
            if asset is None:
                violations.append(f"slot#{slot_idx} {track_key}={fid} (niet gevonden in catalogus)")
                continue
            actual_scene = str(asset.get("scene_label") or "").strip()
            if actual_scene.lower() != tgt_norm:
                if allow_cross_scene_stills and _is_still_asset(asset):
                    continue
                violations.append(
                    f"slot#{slot_idx} {track_key}={asset.get('filename', fid)} "
                    f"(scène='{actual_scene}', verwacht='{tgt}')"
                )

    if not allow_cross_scene_stills:
        for vf in timeline.get("v3_flashes") or []:
            fid = vf.get("file_id")
            if not fid:
                continue
            asset = assets_by_id.get(fid)
            if asset is None:
                violations.append(f"v3_flash {fid} (niet gevonden in catalogus)")
                continue
            actual_scene = str(asset.get("scene_label") or "").strip()
            if actual_scene.lower() != tgt_norm:
                violations.append(
                    f"v3_flash {asset.get('filename', fid)} "
                    f"(scène='{actual_scene}', verwacht='{tgt}')"
                )

    if violations:
        preview_list = "; ".join(violations[:5])
        extra = f" (+{len(violations) - 5} meer)" if len(violations) > 5 else ""
        raise ValueError(
            f"Scène-controle gefaald voor '{tgt}': {len(violations)} item(s) buiten de gekozen scène ({preview_list}{extra})."
        )
    return True


def resolve_audio_range(
    track: dict[str, Any],
    audio_start_sec: float = 0.0,
    audio_end_sec: float | None = None,
) -> tuple[float, float]:
    """Clamp and return the active working audio range [start_sec, end_sec] within track bounds."""
    track_dur = max(1.0, float(track.get("duration_sec") or 10.0))
    min_span = min(0.5, track_dur * 0.5)
    a_start = max(0.0, min(track_dur - min_span, float(audio_start_sec or 0.0)))
    if audio_end_sec is None:
        a_end = track_dur
    else:
        a_end = max(a_start + min_span, min(track_dur, float(audio_end_sec)))
    return round(a_start, 4), round(a_end, 4)


def _build_cut_grid(
    track: dict[str, Any],
    settings: EditSettings,
    audio_start_sec: float = 0.0,
    audio_end_sec: float | None = None,
) -> list[dict[str, Any]]:
    """Build frame-exact contiguous timeline slots synced to track beats, phrases & sections within [audio_start_sec, audio_end_sec]."""
    a_start, a_end = resolve_audio_range(track, audio_start_sec, audio_end_sec)
    fps = float(settings.fps or 24.0)
    bpm = max(40.0, float(track.get("bpm") or 120.0))
    beat_sec = 60.0 / bpm
    beats = sorted(
        float(b) for b in (track.get("beats") or [])
        if (a_start - 0.25) <= float(b) <= (a_end + 0.25)
    )
    phrases = sorted(
        float(p) for p in (track.get("phrases") or [])
        if (a_start - 0.25) <= float(p) <= (a_end + 0.25)
    )
    energy_curve = track.get("energy_curve") or []
    perc_curve = track.get("percussive_curve") or energy_curve
    harm_curve = track.get("harmonic_curve") or energy_curve
    sections = track.get("sections") or []
    is_beat_driven = bool(track.get("is_beat_driven", True))

    # Effective mode resolves alchemist_auto based on music character
    eff_mode = settings.mode
    if eff_mode == "alchemist_auto":
        eff_mode = "beat_locked" if is_beat_driven else "cinematic_projection"

    adherence = max(0.0, min(1.0, settings.music_adherence / 100.0))
    strobe_lvl = max(0.0, min(1.0, settings.strobe_bpm_exploration / 100.0))
    min_cut = max(0.12, float(settings.pacing_min_sec))
    max_cut = max(min_cut + 0.25, float(settings.pacing_max_sec))
    anticipation = (settings.beat_anticipation_ms / 1000.0) * adherence

    # Helper to snap any candidate cut time toward nearest beat or phrase inside [a_start, a_end]
    def snap_time(raw_t: float, prefer_phrases: bool) -> float:
        if raw_t >= a_end - 0.15:
            return a_end
        anchors = phrases if (prefer_phrases and phrases) else (beats if beats else phrases)
        if not anchors or adherence < 0.15:
            return raw_t
        nearest = min(anchors, key=lambda a: abs(a - raw_t))
        # Blend between raw_t and nearest anchor + micro-anticipation
        target_anchor = max(a_start, min(a_end, nearest + (0.0 if prefer_phrases else anticipation)))
        if abs(nearest - raw_t) <= max(0.75, beat_sec * 1.15):
            return raw_t * (1.0 - adherence) + target_anchor * adherence
        return raw_t

    raw_boundaries: list[tuple[float, bool]] = [(a_start, False)]  # (time, is_strobe_burst)
    cur_t = a_start

    while cur_t < a_end - 1e-4:
        e_val = sample_curve_at(energy_curve, cur_t, 5.0)
        p_val = sample_curve_at(perc_curve, cur_t, e_val)
        sec = get_section_at(sections, cur_t) or {}
        sec_name = (sec.get("name") or "").lower()
        is_buildup = "build" in sec_name
        is_drop = ("drop" in sec_name or "climax" in sec_name or "peak" in sec_name)

        # 1. Determine base desired duration for this musical moment
        if eff_mode == "cinematic_projection" or (not is_beat_driven and adherence < 0.7):
            # Long breathing holds: 4..14s scaled inversely by energy
            base_dur = max_cut - (e_val / 10.0) * (max_cut - max(min_cut, 3.0))
            prefer_phrases = True
        else:
            # Beat-driven rhythmic scaling: map energy 0..10 to bars -> beats
            if e_val < 2.8:
                n_beats = 8.0
            elif e_val < 5.0:
                n_beats = 4.0
            elif e_val < 7.2:
                n_beats = 2.0
            else:
                n_beats = 1.0
            # Relaxation when music_adherence is low
            if adherence < 0.5:
                n_beats *= 1.0 + (0.5 - adherence) * 1.8
            base_dur = n_beats * beat_sec
            prefer_phrases = not is_beat_driven

        # 2. Build-up Riser acceleration
        if settings.build_up_riser and is_buildup and sec.get("end", 0) > sec.get("start", 0):
            prog = (cur_t - sec["start"]) / max(0.5, sec["end"] - sec["start"])
            # Progressively tighten duration from 1.2x down to 0.35x toward the drop
            riser_factor = 1.15 - 0.80 * max(0.0, min(1.0, prog))
            base_dur *= riser_factor

        # 3. Strobe BPM Exploration burst clusters on high-energy / percussive drops
        use_strobe = False
        if strobe_lvl >= 0.30 and (e_val >= 6.8 or p_val >= 7.0 or (is_drop and e_val >= 6.0)):
            # Probability & intensity scale with strobe_lvl
            if eff_mode == "psychedelic_strobe" or (strobe_lvl >= 0.45 and p_val >= 6.2):
                use_strobe = True

        if use_strobe:
            prev_t = cur_t
            # Subdivide beat: 1/2 beat or 1/4 beat depending on strobe_lvl, floored by min_cut
            sub_div = 4.0 if (strobe_lvl >= 0.72 and e_val >= 8.0) else 2.0
            burst_step = max(min_cut, beat_sec / sub_div)
            # Emit a rhythmic burst of 2..4 micro-cuts (not forever — keep musical breath!)
            burst_count = 4 if strobe_lvl >= 0.75 else 2
            for _ in range(burst_count):
                if cur_t >= a_end - min_cut:
                    break
                nxt = min(a_end, cur_t + burst_step)
                if nxt - cur_t >= min_cut * 0.85:
                    raw_boundaries.append((nxt, True))
                    cur_t = nxt
            # After burst, step at least 1 full beat before considering another burst
            if cur_t < a_end - min_cut:
                release_t = min(a_end, snap_time(cur_t + max(min_cut, beat_sec * 2.0), prefer_phrases))
                if release_t - cur_t >= min_cut * 0.85:
                    raw_boundaries.append((release_t, False))
                    cur_t = release_t
            # Guarantee forward progress when strobe ends near a_end (prevents infinite loop when trimmed inside a drop)
            if cur_t >= a_end - min_cut or cur_t <= prev_t + 1e-6:
                raw_boundaries.append((a_end, False))
                cur_t = a_end
            continue

        # Clamp normal slot duration and snap toward grid
        target_dur = max(min_cut, min(max_cut, base_dur))
        cand_t = min(a_end, cur_t + target_dur)
        snapped = snap_time(cand_t, prefer_phrases)
        # Ensure minimum slot duration & guaranteed forward progress
        if snapped - cur_t < min_cut and snapped < a_end:
            snapped = min(a_end, cur_t + min_cut)
        if a_end - snapped < max(0.20, min_cut * 0.65):
            snapped = a_end
        if snapped <= cur_t + 1e-6:
            snapped = a_end
        raw_boundaries.append((snapped, False))
        cur_t = snapped

    # Quantize to exact frame grid & deduplicate within [start_q, total_q]
    start_q = _quantize_time(a_start, fps)
    total_q = _quantize_time(a_end, fps)
    if total_q <= start_q:
        total_q = _quantize_time(start_q + max(1.0 / fps, min_cut), fps)
    q_bounds: list[tuple[float, bool]] = [(start_q, False)]
    min_frame_dur = max(1.0 / fps, min_cut * 0.5)
    for t_val, is_strb in raw_boundaries[1:]:
        qt = _quantize_time(min(a_end, max(a_start, t_val)), fps)
        if qt - q_bounds[-1][0] >= min_frame_dur:
            q_bounds.append((qt, is_strb))
    if q_bounds[-1][0] < total_q:
        if total_q - q_bounds[-1][0] < min_frame_dur and len(q_bounds) > 1:
            q_bounds[-1] = (total_q, q_bounds[-1][1])
        else:
            q_bounds.append((total_q, False))

    slots: list[dict[str, Any]] = []
    for idx in range(len(q_bounds) - 1):
        s_t = q_bounds[idx][0]
        e_t = q_bounds[idx + 1][0]
        is_strb = q_bounds[idx + 1][1]
        dur = round(e_t - s_t, 6)
        if dur <= 0:
            continue
        mid_t = 0.5 * (s_t + e_t)
        e_val = round(sample_curve_at(energy_curve, mid_t, 5.0), 2)
        p_val = round(sample_curve_at(perc_curve, mid_t, e_val), 2)
        h_val = round(sample_curve_at(harm_curve, mid_t, e_val), 2)
        sec = get_section_at(sections, mid_t) or {}
        sec_name = sec.get("name", "Main")
        scene_target = sec.get("scene_target", "")

        # Cross-dissolve decision on calm transitions
        dissolve_prob = max(0.0, min(1.0, settings.cross_dissolve_calm / 100.0))
        trans_in = "cut"
        trans_dur = 0.0
        if idx > 0 and not is_strb and not slots[-1]["is_strobe_burst"]:
            if dissolve_prob >= 0.5 and e_val <= 5.5 and dur >= 2.0 and slots[-1]["duration_sec"] >= 2.0:
                trans_in = "dissolve"
                trans_dur = _quantize_time(min(1.0, 0.35 + 0.55 * dissolve_prob, dur * 0.25, slots[-1]["duration_sec"] * 0.25), fps)
                if trans_dur < 2.0 / fps:
                    trans_in = "cut"
                    trans_dur = 0.0

        slots.append(
            {
                "slot_idx": idx,
                "start_sec": s_t,
                "end_sec": e_t,
                "duration_sec": dur,
                "energy": e_val,
                "percussive": p_val,
                "harmonic": h_val,
                "section_name": sec_name,
                "scene_target": scene_target,
                "is_strobe_burst": is_strb,
                "transition_in": trans_in,
                "transition_dur": trans_dur,
            }
        )
    return slots


def _choose_video_in_point(
    asset: dict[str, Any],
    slot_dur: float,
    settings: EditSettings,
    occurrence_idx: int = 0,
) -> tuple[float, float]:
    """Return (in_sec, speed) for a video clip respecting artifact guard, subtle retime & repeat in-point shifting."""
    raw_dur = float(asset.get("duration_sec") or 0.0)
    u_start = float(asset.get("usable_start_sec") or 0.0)
    u_end = float(asset.get("usable_end_sec") or raw_dur) if raw_dur > 0 else 0.0
    guard = float(settings.artifact_guard_sec or 0.0)

    safe_start = min(max(0.0, u_start, guard if raw_dur > guard * 2.5 else 0.0), max(0.0, raw_dur - 0.2))
    safe_end = max(safe_start + 0.2, min(raw_dur, u_end if u_end > safe_start else raw_dur) - (guard if raw_dur > guard * 2.8 else 0.0))
    usable_len = max(0.2, safe_end - safe_start)

    speed = 1.0
    needed_source = slot_dur
    if usable_len < slot_dur:
        if settings.allow_subtle_retime and usable_len >= slot_dur * 0.72:
            # Slow down gently within 0.72..1.0x so it fills the slot seamlessly
            speed = round(max(0.72, min(1.0, usable_len / slot_dur)), 4)
            needed_source = usable_len
        elif raw_dur >= slot_dur:
            safe_start = 0.0
            safe_end = raw_dur
            usable_len = raw_dur
            needed_source = slot_dur
        else:
            needed_source = usable_len

    best_in = float(asset.get("best_in_sec") if asset.get("best_in_sec") is not None else safe_start)
    # Center around best_in on first use while staying in [safe_start, safe_end - needed_source]
    max_in = max(safe_start, safe_end - needed_source)
    base_in = max(safe_start, min(max_in, best_in))

    if occurrence_idx > 0:
        span = max_in - safe_start
        # If artifact-guarded window has too little room to shift, widen into full clip bounds when available
        if span < 0.25 and raw_dur > needed_source + 0.25:
            safe_start = 0.0
            max_in = max(0.0, raw_dur - needed_source)
            base_in = max(safe_start, min(max_in, best_in))
            span = max_in - safe_start
        if span > 0.05:
            rel_base = base_in - safe_start
            # Golden-ratio stride modulo usable span guarantees distinct, well-spaced segments on every reuse
            stride = max(min(slot_dur * 0.85, span * 0.65), span * 0.38196601125)
            rem = stride % span
            if rem < 0.08 or (span - rem) < 0.08:
                stride = span * 0.38196601125
            in_sec = safe_start + ((rel_base + occurrence_idx * stride) % span)
        else:
            in_sec = base_in
    else:
        in_sec = base_in

    return round(in_sec, 4), speed


def _score_candidate(
    asset: dict[str, Any],
    slot: dict[str, Any],
    slot_idx: int,
    total_slots: int,
    settings: EditSettings,
    prev_asset: dict[str, Any] | None,
    usage_history: list[str],
    stills_so_far: int,
    rank_by_story: dict[str, float],
    rng: random.Random,
    usage_counts: dict[str, int] | None = None,
    num_story_beats: int = 0,
    beat_camera_map: dict[int, str] | None = None,
) -> float:
    fid = asset["file_id"]
    slot_dur = slot["duration_sec"]
    slot_e = slot["energy"]
    is_still = _is_still_asset(asset)

    # 1. Energy match (0..32 pts)
    clip_e = _get_effective_energy(asset)
    # Stills gently cap high-energy penalty if slot is short or still motion fits
    e_diff = abs(clip_e - slot_e)
    adherence = settings.music_adherence / 100.0
    energy_score = max(0.0, 32.0 - e_diff * (2.2 + 2.2 * adherence))

    # 2. Duration fitness for videos (+12 pts if fits without heavy trim, penalty if much too short)
    if not is_still:
        raw_dur = float(asset.get("duration_sec") or 0.0)
        if raw_dur >= slot_dur:
            dur_score = 12.0
        elif raw_dur >= slot_dur * 0.75:
            dur_score = 5.0
        else:
            dur_score = -22.0
    else:
        dur_score = 9.0

    # 3. Storyboard order lock & narrative beat alignment (0..38 pts)
    story_w = (settings.story_order_lock / 100.0) * 38.0
    if num_story_beats > 0 and asset.get("story_beat_idx") is not None:
        clip_beat = max(1, min(num_story_beats, int(asset["story_beat_idx"])))
        target_beat = min(
            num_story_beats,
            1 + int(math.floor((slot_idx / max(1, total_slots)) * num_story_beats)),
        )
        beat_dist = abs(clip_beat - target_beat) / max(1, num_story_beats - 1)
        story_score = max(0.0, 1.0 - beat_dist * 1.4) * story_w
    else:
        target_prog = slot_idx / max(1, total_slots - 1)
        clip_prog = rank_by_story.get(fid, 0.5)
        story_score = max(0.0, 1.0 - abs(target_prog - clip_prog) * 1.8) * story_w

    # 3b. Narrative fit_score & beat camera_type bonus
    story_fit_bonus = 0.0
    if asset.get("story_fit_score") is not None:
        story_fit_bonus = (float(asset["story_fit_score"]) - 0.45) * 24.0
    story_cam_bonus = 0.0
    clip_story_cam = str(asset.get("story_camera_type") or "").strip().lower()
    if clip_story_cam and beat_camera_map and asset.get("story_beat_idx") is not None:
        exp_cam = str(beat_camera_map.get(int(asset["story_beat_idx"])) or "").strip().lower()
        if exp_cam and clip_story_cam == exp_cam:
            story_cam_bonus += 5.0
        if (
            prev_asset is not None
            and prev_asset.get("story_beat_idx") == asset.get("story_beat_idx")
            and str(prev_asset.get("story_camera_type") or "").strip().lower() != clip_story_cam
        ):
            story_cam_bonus += 3.5

    # 4. Section -> Scene/Mood match (+18 pts)
    section_score = 0.0
    target_lbl = (slot.get("scene_target") or "").strip().lower()
    if target_lbl:
        hay = f"{asset.get('scene_label', '')} {asset.get('mood', '')} {asset.get('tags', '')}".lower()
        if target_lbl in hay:
            section_score = 18.0
        else:
            section_score = -6.0

    # 5. Rating quality (+0..12 pts)
    rating_score = (float(asset.get("rating") or 3) - 1.0) * 3.0

    # 6. Stills vs Video balance (0% = video only, 100% = equal weight across all assets)
    cur_still_pct = (stills_so_far / max(1, slot_idx)) * 100.0 if slot_idx > 0 else 0.0
    desired_share_pct = max(0.0, min(50.0, float(settings.stills_ratio_target) * 0.5))
    still_balance_score = 0.0
    if desired_share_pct <= 0.5 and is_still:
        still_balance_score = -60.0
    elif int(settings.stills_ratio_target) >= 100:
        still_balance_score = 0.0
    elif is_still:
        still_balance_score = 10.0 if cur_still_pct < desired_share_pct else -6.0
    else:
        still_balance_score = 6.0 if cur_still_pct >= desired_share_pct else -2.0

    # 7. Camera-Flow & Shot Grammar
    cam_score = 0.0
    if settings.camera_grammar and prev_asset is not None:
        c_prev = (prev_asset.get("camera_move") or "unknown").lower()
        c_cur = (asset.get("camera_move") or "unknown").lower()
        opposites = {
            ("pan_left", "pan_right"), ("pan_right", "pan_left"),
            ("push_in", "pull_out"), ("pull_out", "push_in"),
            ("zoom_in", "zoom_out"), ("zoom_out", "zoom_in"),
        }
        if (c_prev, c_cur) in opposites:
            cam_score -= 10.0
        elif c_cur != "unknown" and c_cur != c_prev:
            cam_score += 3.0

        # Encourage closer shots on higher energy peaks
        shot = (asset.get("shot_type") or "unknown").lower()
        if slot_e >= 7.0 and shot in ("close_up", "extreme_close_up", "insert", "pov"):
            cam_score += 5.0
        elif slot_e <= 4.0 and shot in ("establishing", "wide"):
            cam_score += 5.0

    # 8. Color & Brightness Flow
    color_score = 0.0
    if prev_asset is not None and settings.color_flow_mode != "neutral":
        c_prev = prev_asset.get("dominant_color") or ""
        c_cur = asset.get("dominant_color") or ""
        b_prev = prev_asset.get("avg_brightness")
        b_cur = asset.get("avg_brightness")
        if c_prev and c_cur:
            cdist = _color_distance(c_prev, c_cur)
            if settings.color_flow_mode == "smooth":
                color_score += (1.0 - cdist) * 8.0
            elif settings.color_flow_mode == "drop_contrast":
                if slot_e >= 7.2:
                    color_score += cdist * 10.0
                else:
                    color_score += (1.0 - cdist) * 7.0
            elif settings.color_flow_mode == "psychedelic_contrast":
                color_score += cdist * 11.0
        if b_prev is not None and b_cur is not None and settings.color_flow_mode in ("drop_contrast", "psychedelic_contrast"):
            if slot_e >= 7.5 and b_cur > b_prev:
                color_score += 4.0

    # 9. Anti-Repetition Cooldown / Global Usage Penalty
    rep_penalty = 0.0
    global_uses = (usage_counts or {}).get(fid, 0)
    if settings.unique_clips_only and (fid in usage_history or global_uses > 0):
        rep_penalty -= 1000.0
    else:
        rep_penalty -= 42.0 * global_uses
        if usage_history:
            recent = usage_history[-max(1, settings.repetition_cooldown) :]
            if fid == usage_history[-1]:
                rep_penalty -= 120.0
            elif fid in recent:
                dist = len(recent) - recent[::-1].index(fid)
                rep_penalty -= 55.0 / max(1, dist)

    # Controlled creative variation (distinct A/B/C takes without overriding fairness)
    noise = rng.uniform(-3.5, 3.5)
    return (
        energy_score
        + dur_score
        + story_score
        + story_fit_bonus
        + story_cam_bonus
        + section_score
        + rating_score
        + still_balance_score
        + cam_score
        + color_score
        + rep_penalty
        + noise
    )


def _generate_markers(
    track: dict[str, Any],
    slots: list[dict[str, Any]],
    audio_start_sec: float = 0.0,
    audio_end_sec: float | None = None,
) -> list[dict[str, Any]]:
    a_start, a_end = resolve_audio_range(track, audio_start_sec, audio_end_sec)
    markers: list[dict[str, Any]] = []
    for sec in track.get("sections") or []:
        t = float(sec.get("start") or 0.0)
        if t < a_start - 0.05 or t > a_end + 0.05:
            continue
        t_clamped = max(a_start, min(a_end, t))
        name = sec.get("name") or "Section"
        color = "red" if ("drop" in name.lower() or "climax" in name.lower()) else ("purple" if "build" in name.lower() else "blue")
        markers.append({"time_sec": t_clamped, "label": name, "kind": "section", "color": color})

    # Mark strongest energy peaks from slots
    if slots:
        peak_slots = sorted(slots, key=lambda s: s["energy"], reverse=True)[:3]
        for ps in peak_slots:
            if ps["energy"] >= 7.0 and not any(abs(m["time_sec"] - ps["start_sec"]) < 1.5 for m in markers):
                markers.append(
                    {
                        "time_sec": ps["start_sec"],
                        "label": f"Peak ({ps['energy']}/10)",
                        "kind": "peak",
                        "color": "pink",
                    }
                )
    markers.sort(key=lambda m: m["time_sec"])
    return markers


def _score_strobe_still(
    asset: dict[str, Any],
    slot: dict[str, Any],
    v1_color: str,
    usage_counts: dict[str, int],
    last_flash_fid: str | None,
    rng: random.Random,
) -> float:
    """Score a project still candidate for a BPM- and mood/energy-aligned V3 strobe flash."""
    fid = asset["file_id"]
    slot_e = float(slot.get("energy") or 5.0)
    clip_e = _get_effective_energy(asset)

    # 1. Energy match (0..24 pts)
    energy_score = max(0.0, 24.0 - abs(clip_e - slot_e) * 2.8)

    # 2. Mood / atmosphere / section keyword match (0..22 pts)
    hay = " ".join(
        str(asset.get(k) or "") for k in ("mood", "tags", "prompt", "scene_label", "filename")
    ).lower()
    sec_name = (slot.get("section_name") or "").lower()
    scene_target = (slot.get("scene_target") or "").lower()

    mood_score = 0.0
    if scene_target and scene_target in hay:
        mood_score += 14.0
    if slot_e >= 7.0 or any(k in sec_name for k in ("drop", "climax", "peak")):
        mood_tokens = ("neon", "electric", "intense", "psychedelic", "vivid", "fire", "flash", "bright", "energy", "rave", "cyber", "storm")
    elif any(k in sec_name for k in ("build", "riser")) or slot_e >= 5.5:
        mood_tokens = ("glow", "pulse", "tension", "rising", "mist", "laser", "kinetic", "motion", "warm", "aura")
    else:
        mood_tokens = ("dream", "calm", "ambient", "ethereal", "mist", "forest", "dark", "soft", "cosmic", "still", "serene")
    hits = sum(1 for tok in mood_tokens if tok in hay)
    mood_score += min(12.0, hits * 4.0)

    # 3. Visual color contrast against underlying V1 clip (0..12 pts)
    still_col = asset.get("dominant_color") or ""
    contrast_score = _color_distance(v1_color, still_col) * 12.0 if (v1_color and still_col) else 4.0

    # 4. Rating quality (0..10 pts)
    rating_score = (float(asset.get("rating") or 3) - 1.0) * 2.5

    # 5. Rotation across ALL project stills so every still gets featured
    uses = usage_counts.get(fid, 0)
    rot_penalty = -28.0 * uses - (85.0 if fid == last_flash_fid else 0.0)

    return energy_score + mood_score + contrast_score + rating_score + rot_penalty + rng.uniform(-1.0, 1.0)


def _generate_strobe_flashes(
    populated_slots: list[dict[str, Any]],
    track: dict[str, Any],
    settings: EditSettings,
    still_candidates: list[dict[str, Any]],
    fallback_by_slot: dict[int, tuple[dict[str, Any], float]],
    rng: random.Random,
    require_stills: bool = False,
    global_usage_counts: dict[str, int] | None = None,
) -> list[dict[str, Any]]:
    """Generate BPM- and mood/energy-driven V3 strobe flashes using scoped/project stills with fair least-used rotation."""
    if not settings.enable_v3_flashes or not populated_slots:
        return []
    if require_stills and not still_candidates:
        return []

    fps = float(settings.fps or 24.0)
    bpm = max(40.0, float(track.get("bpm") or 120.0))
    beat_sec = 60.0 / bpm
    beats = sorted(float(b) for b in (track.get("beats") or []))
    strobe_lvl = max(0.0, min(1.0, float(settings.strobe_bpm_exploration) / 100.0))

    energies = [float(s.get("energy") or 5.0) for s in populated_slots]
    avg_e = sum(energies) / max(1, len(energies))
    peak_e = max(energies) if energies else 5.0

    # BPM-adaptive flash duration (2..4 frames, tighter on fast BPM)
    base_frames = 2.0 if bpm >= 132.0 else (3.0 if bpm >= 95.0 else 4.0)
    flash_dur = _quantize_time(max(2.0 / fps, min(base_frames / fps, beat_sec * 0.28)), fps)

    # BPM-adaptive minimum spacing between flashes (scales with BPM & strobe exploration)
    base_beats_gap = 1.0 if strobe_lvl >= 0.70 else (2.0 if strobe_lvl >= 0.35 else 3.0)
    min_gap_sec = max(flash_dur * 2.5, beat_sec * base_beats_gap * 0.85)

    flashes: list[dict[str, Any]] = []
    v3_usage_counts: dict[str, int] = {}
    v3_history: list[str] = []
    g_counts = global_usage_counts if global_usage_counts is not None else {}
    min_v3_cd = max(3, min(10, len(still_candidates) // 2)) if still_candidates else 3
    cooldown_n = max(int(settings.repetition_cooldown or 4), min_v3_cd)
    last_flash_t = -999.0
    last_flash_fid: str | None = None

    def _emit_flash(slot: dict[str, Any], start_t: float) -> None:
        nonlocal last_flash_t, last_flash_fid
        s_idx = int(slot["slot_idx"])
        v1_col = slot.get("v1_color") or "#6d28d9"
        v1_fid = slot.get("v1_file_id")
        if still_candidates:
            recent_v3 = v3_history[-cooldown_n:] if v3_history else []
            cand = min(
                still_candidates,
                key=lambda a: (
                    v3_usage_counts.get(a["file_id"], 0),
                    g_counts.get(a["file_id"], 0),
                    1 if a["file_id"] == last_flash_fid else 0,
                    1 if a["file_id"] == v1_fid else 0,
                    (len(recent_v3) - recent_v3[::-1].index(a["file_id"])) if a["file_id"] in recent_v3 else 0,
                    -_score_strobe_still(a, slot, v1_col, g_counts, last_flash_fid, rng),
                ),
            )
            in_sec = 0.0 if _is_still_asset(cand) else float(cand.get("best_in_sec") or 0.0)
        else:
            cand, in_sec = fallback_by_slot[s_idx]
        fid = cand["file_id"]
        v3_usage_counts[fid] = v3_usage_counts.get(fid, 0) + 1
        g_counts[fid] = g_counts.get(fid, 0) + 1
        v3_history.append(fid)
        last_flash_t = start_t
        last_flash_fid = fid
        dur_clamped = _quantize_time(min(flash_dur, max(1.0 / fps, float(slot["end_sec"]) - start_t)), fps)
        if dur_clamped <= 0:
            return
        flashes.append(
            {
                "slot_idx": s_idx,
                "start_sec": _quantize_time(start_t, fps),
                "duration_sec": dur_clamped,
                "file_id": fid,
                "filename": cand["filename"],
                "media_type": cand.get("media_type") or "image",
                "in_sec": 0.0 if (cand.get("media_type") == "image") else in_sec,
                "energy": round(float(slot.get("energy") or 5.0), 2),
                "bpm": round(bpm, 1),
                "mood_tag": str(cand.get("mood") or slot.get("section_name") or ""),
            }
        )

    for idx, slot in enumerate(populated_slots):
        s_t = float(slot["start_sec"])
        e_t = float(slot["end_sec"])
        dur = float(slot["duration_sec"])
        e_val = float(slot.get("energy") or 5.0)
        p_val = float(slot.get("percussive") or e_val)
        sec_name = (slot.get("section_name") or "").lower()
        is_drop = any(k in sec_name for k in ("drop", "climax", "peak"))
        is_buildup = "build" in sec_name
        is_burst = bool(slot.get("is_strobe_burst"))

        if idx == 0 and not is_burst and not is_drop:
            continue

        # Effective gap tightens on strobe bursts & drops
        eff_gap = min_gap_sec * (0.55 if is_burst else (0.75 if is_drop else 1.0))
        high_energy_hit = (
            is_burst
            or (is_drop and e_val >= max(4.8, avg_e - 0.3))
            or (is_buildup and e_val >= max(5.2, avg_e))
            or e_val >= max(6.2, avg_e + 0.6)
            or p_val >= max(6.4, avg_e + 0.7)
        )

        if high_energy_hit and (s_t - last_flash_t) >= eff_gap and dur >= flash_dur * 1.1:
            _emit_flash(slot, s_t)
            # On longer high-energy slots, also fire BPM-synced flashes on interior beats
            if dur >= beat_sec * 1.8 and (is_drop or e_val >= 6.8 or strobe_lvl >= 0.45):
                interior_beats = [b for b in beats if (s_t + eff_gap) <= b <= (e_t - flash_dur * 1.5)]
                for bt in interior_beats:
                    if (bt - last_flash_t) >= eff_gap:
                        _emit_flash(slot, bt)

    # Ambient / calm fallback: if strobe is ON and project stills exist, accent the peak atmosphere moments
    if not flashes and still_candidates and populated_slots:
        peak_threshold = max(3.0, peak_e - 1.2)
        ambient_gap = max(beat_sec * 4.0, 2.5)
        for idx, slot in enumerate(populated_slots):
            s_t = float(slot["start_sec"])
            e_val = float(slot.get("energy") or 5.0)
            if (idx > 0 or len(populated_slots) == 1) and e_val >= peak_threshold and (s_t - last_flash_t) >= ambient_gap:
                _emit_flash(slot, s_t)

    flashes.sort(key=lambda vf: vf["start_sec"])
    return flashes


def _inject_v1_strobe_stills(
    populated_slots: list[dict[str, Any]],
    track: dict[str, Any],
    settings: EditSettings,
    still_candidates: list[dict[str, Any]],
    seed_flashes: list[dict[str, Any]],
    usage_counts: dict[str, int],
    rng: random.Random,
    strict_story: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Splice BPM/energy-synced Strobe stills directly as real short cuts (0.15–0.35s) into V1 slots.

    Guarantees 100% of non-muted scoped stills appear at least once in V1 via round-robin spread
    when Strobe is ON, with Ken Burns motion for preview_renderer and frame-exact contiguity.
    """
    if not settings.enable_v3_flashes or not still_candidates or not populated_slots:
        return populated_slots, seed_flashes
    if strict_story:
        # Hard 100% story-order lock: NEVER splice extra atmosphere/strobe stills before or between plot scenes.
        return populated_slots, seed_flashes

    already_in_v1 = {
        s["v1_file_id"]
        for s in populated_slots
        if str(s.get("v1_media_type") or "").strip().lower() in ("image", "still", "photo")
    }
    missing_stills = [a for a in still_candidates if a["file_id"] not in already_in_v1]

    # When stills_ratio_target > 0 and every still is already placed in V1, preserve the balanced V1 spread
    # and simply tag strobe/peak still slots so the Shot-List Inspector can highlight them.
    if int(settings.stills_ratio_target) > 0 and not missing_stills:
        flash_times = [float(vf["start_sec"]) for vf in seed_flashes]
        for s in populated_slots:
            if str(s.get("v1_media_type") or "").strip().lower() in ("image", "still", "photo"):
                near_flash = any(abs(ft - float(s["start_sec"])) <= 0.25 for ft in flash_times)
                if s.get("is_strobe_burst") or near_flash:
                    s["is_strobe_still"] = True
        return populated_slots, seed_flashes

    fps = float(settings.fps or 24.0)
    bpm = max(40.0, float(track.get("bpm") or 120.0))
    beat_sec = 60.0 / bpm
    eff_start = float(populated_slots[0]["start_sec"])
    eff_end = float(populated_slots[-1]["end_sec"])
    total_dur = max(0.2, eff_end - eff_start)

    stills_to_cycle = list(still_candidates) if int(settings.stills_ratio_target) <= 0 else list(missing_stills)
    if not stills_to_cycle:
        return populated_slots, seed_flashes

    # Flash duration strictly in [0.15s, 0.35s], scaled to BPM and quantized to exact frames
    raw_flash = max(0.15, min(0.35, beat_sec * 0.5))
    flash_dur = _quantize_time(raw_flash, fps)
    min_vid_rem = _quantize_time(max(0.15, 3.0 / fps), fps)

    if int(settings.stills_ratio_target) <= 0:
        natural_n = len(seed_flashes)
        max_by_dur = max(len(stills_to_cycle), int(total_dur / max(0.45, flash_dur + min_vid_rem * 1.5)))
        target_count = min(max(len(stills_to_cycle), natural_n), max_by_dur)
    else:
        target_count = len(missing_stills)

    # Ensure flash_dur stays compact enough when many stills must fit in a short timeline
    if total_dur < target_count * (flash_dur + min_vid_rem):
        flash_dur = _quantize_time(max(0.15, min(0.35, total_dur / max(1.0, target_count * 2.1))), fps)
        min_vid_rem = _quantize_time(max(0.10, min(min_vid_rem, total_dur / max(1.0, target_count * 2.5))), fps)

    unlocked_indices = [
        i for i, s in enumerate(populated_slots)
        if not s.get("locked")
        and not s.get("v1_is_plot_clip")
        and not s.get("is_plot_clip")
        and str(s.get("v1_media_type") or "").strip().lower() not in ("image", "still", "photo")
        and float(s["duration_sec"]) >= flash_dur + min_vid_rem
    ]
    if not unlocked_indices:
        # Fallback: allow splitting any unlocked non-plot slot that is at least flash_dur + 2 frames
        min_vid_rem = _quantize_time(max(2.0 / fps, 0.08), fps)
        unlocked_indices = [
            i for i, s in enumerate(populated_slots)
            if not s.get("locked")
            and not s.get("v1_is_plot_clip")
            and not s.get("is_plot_clip")
            and float(s["duration_sec"]) >= flash_dur + min_vid_rem
        ]
    if not unlocked_indices:
        return populated_slots, seed_flashes

    # Build prioritized candidate splice timestamps strictly within unlocked slots (keep opening frame of slot 0 intact)
    first_allowed_t = _quantize_time(eff_start + min_vid_rem, fps)
    last_allowed_t = _quantize_time(max(first_allowed_t, eff_end - flash_dur), fps)

    def _find_host_slot(t_val: float) -> int | None:
        for idx in unlocked_indices:
            sl = populated_slots[idx]
            s_t = float(sl["start_sec"])
            e_t = float(sl["end_sec"])
            lo = first_allowed_t if idx == 0 else s_t
            if lo - 1e-5 <= t_val <= e_t - flash_dur + 1e-5:
                return idx
        return None

    cand_times: list[float] = []
    # Priority 1: Natural BPM/energy peak flash timestamps from _generate_strobe_flashes
    for vf in seed_flashes:
        t_val = _quantize_time(float(vf["start_sec"]), fps)
        if first_allowed_t <= t_val <= last_allowed_t and _find_host_slot(t_val) is not None:
            cand_times.append(t_val)

    # Priority 2: Start boundaries of unlocked video slots (idx >= 1), high-energy first
    slot_starts = sorted(
        (idx for idx in unlocked_indices if idx > 0),
        key=lambda i: (-float(populated_slots[i].get("energy") or 5.0), float(populated_slots[i]["start_sec"])),
    )
    for idx in slot_starts:
        t_val = _quantize_time(float(populated_slots[idx]["start_sec"]), fps)
        if first_allowed_t <= t_val <= last_allowed_t:
            cand_times.append(t_val)

    # Priority 3: Beat timestamps inside unlocked video slots
    beats = sorted(float(b) for b in (track.get("beats") or []) if first_allowed_t <= float(b) <= last_allowed_t)
    for bt in beats:
        t_val = _quantize_time(bt, fps)
        if _find_host_slot(t_val) is not None:
            cand_times.append(t_val)

    # Priority 4: Evenly spaced fallback positions across the timeline so 100% of stills always fit
    span = max(0.05, last_allowed_t - first_allowed_t)
    n_grid = max(target_count * 3, 24)
    for k in range(n_grid):
        t_val = _quantize_time(first_allowed_t + (span * (k + 0.5)) / n_grid, fps)
        if _find_host_slot(t_val) is not None:
            cand_times.append(t_val)

    # Select target_count well-spaced timestamps without overlaps
    preferred_sep = max(flash_dur + min_vid_rem, min(beat_sec * 1.5, total_dur / max(1.0, target_count + 1.0)) * 0.72)
    min_sep = flash_dur + min_vid_rem
    chosen_ts: list[float] = []

    for sep_try in (preferred_sep, max(min_sep, preferred_sep * 0.55), min_sep):
        for t_val in cand_times:
            if len(chosen_ts) >= target_count:
                break
            if all(abs(t_val - ex) >= sep_try - 1e-5 for ex in chosen_ts):
                chosen_ts.append(t_val)
        if len(chosen_ts) >= target_count:
            break

    if not chosen_ts:
        return populated_slots, seed_flashes

    chosen_ts.sort()

    # Map chosen timestamps to their host slots
    flashes_by_slot: dict[int, list[float]] = {}
    for t_val in chosen_ts:
        host_idx = _find_host_slot(t_val)
        if host_idx is not None:
            flashes_by_slot.setdefault(host_idx, []).append(t_val)

    # Splice strobe stills into V1 slots with strict round-robin coverage across all stills_to_cycle
    rr_counts: dict[str, int] = {a["file_id"]: 0 for a in stills_to_cycle}
    last_still_fid: str | None = None
    prev_still_profile: str | None = None
    new_slots: list[dict[str, Any]] = []
    synced_v3: list[dict[str, Any]] = []

    def _make_video_piece(orig: dict[str, Any], p_start: float, p_end: float) -> dict[str, Any]:
        piece = dict(orig)
        orig_start = float(orig["start_sec"])
        piece["start_sec"] = p_start
        piece["end_sec"] = p_end
        piece["duration_sec"] = round(p_end - p_start, 6)
        if p_start > orig_start + 1e-5:
            piece["transition_in"] = "cut"
            piece["transition_dur"] = 0.0
            spd = float(orig.get("v1_speed") or 1.0)
            piece["v1_in_sec"] = round(float(orig.get("v1_in_sec") or 0.0) + (p_start - orig_start) * spd, 4)
        spd_eff = float(piece.get("v1_speed") or 1.0)
        src_dur = float(piece.get("v1_source_duration") or piece.get("source_duration") or 0.0)
        v1_out = round(float(piece.get("v1_in_sec") or 0.0) + piece["duration_sec"] * spd_eff, 4)
        if src_dur > 0.0 and str(piece.get("v1_media_type") or "").lower() not in ("image", "still", "photo"):
            v1_out = min(src_dur, v1_out)
        piece["in_point"] = piece.get("v1_in_sec", 0.0)
        piece["v1_out_sec"] = v1_out
        piece["out_point"] = v1_out
        return piece

    for idx, sl in enumerate(populated_slots):
        slot_ts = sorted(flashes_by_slot.get(idx) or [])
        if not slot_ts:
            new_slots.append(dict(sl))
            continue

        s_t = float(sl["start_sec"])
        e_t = float(sl["end_sec"])
        cur = s_t
        for t_f in slot_ts:
            f_s = _quantize_time(max(cur, t_f), fps)
            # Keep opening piece of slot 0 intact
            if idx == 0 and f_s < first_allowed_t:
                f_s = first_allowed_t
            # Avoid tiny unwatchable leading video sliver (except on slot 0)
            if idx > 0 and 0.0 < (f_s - cur) < min_vid_rem:
                f_s = cur
            f_e = _quantize_time(min(e_t, f_s + flash_dur), fps)
            # Avoid tiny unwatchable trailing video sliver
            if 0.0 < (e_t - f_e) < min_vid_rem:
                if f_s - cur >= min_vid_rem:
                    f_s = _quantize_time(max(cur, e_t - flash_dur), fps)
                    f_e = e_t
                else:
                    f_e = e_t
            if f_e - f_s < max(0.10, 2.0 / fps):
                continue

            if f_s > cur + 1e-5:
                new_slots.append(_make_video_piece(sl, cur, f_s))

            # Pick least-used still via strict round-robin so 100% of stills appear before any repeats
            prev_v1_fid = new_slots[-1]["v1_file_id"] if new_slots else None
            v1_col = sl.get("v1_color") or "#6d28d9"
            still_asset = min(
                stills_to_cycle,
                key=lambda a: (
                    rr_counts.get(a["file_id"], 0),
                    1 if a["file_id"] == last_still_fid else 0,
                    1 if a["file_id"] == prev_v1_fid else 0,
                    usage_counts.get(a["file_id"], 0),
                    -_score_strobe_still(a, sl, v1_col, usage_counts, last_still_fid, rng),
                ),
            )
            sfid = still_asset["file_id"]
            rr_counts[sfid] = rr_counts.get(sfid, 0) + 1
            usage_counts[sfid] = usage_counts.get(sfid, 0) + 1
            last_still_fid = sfid

            still_dur = round(f_e - f_s, 6)
            still_motion = choose_cinematic_still_motion(
                slot_energy=float(sl.get("energy") or 7.0),
                slot_duration=still_dur,
                mode=settings.mode,
                prev_profile=prev_still_profile,
                asset_preset=still_asset.get("still_motion_preset") or "auto",
                rng=rng,
            )
            prev_still_profile = still_motion

            # Use host video clip as V2 runner-up so v2_file_id != v1_file_id and user can 1-click swap
            v2_fid = sl.get("v1_file_id") if sl.get("v1_file_id") != sfid else sl.get("v2_file_id")
            v2_fname = sl.get("v1_filename") if v2_fid == sl.get("v1_file_id") else sl.get("v2_filename")
            v2_mtype = sl.get("v1_media_type") if v2_fid == sl.get("v1_file_id") else sl.get("v2_media_type")
            v2_in = sl.get("v1_in_sec", 0.0) if v2_fid == sl.get("v1_file_id") else sl.get("v2_in_sec", 0.0)
            v2_spd = sl.get("v1_speed", 1.0) if v2_fid == sl.get("v1_file_id") else sl.get("v2_speed", 1.0)
            v2_sm = sl.get("v1_still_motion", "static_breath") if v2_fid == sl.get("v1_file_id") else sl.get("v2_still_motion", "static_breath")

            strobe_slot = {
                "slot_idx": 0,
                "start_sec": f_s,
                "end_sec": f_e,
                "duration_sec": still_dur,
                "energy": sl["energy"],
                "percussive": sl["percussive"],
                "harmonic": sl["harmonic"],
                "section_name": sl["section_name"],
                "scene_target": sl.get("scene_target", ""),
                "is_strobe_burst": True,
                "is_strobe_still": True,
                "transition_in": "cut",
                "transition_dur": 0.0,
                "locked": False,
                "v1_file_id": sfid,
                "v1_filename": still_asset["filename"],
                "v1_media_type": "image",
                "v1_in_sec": 0.0,
                "v1_speed": 1.0,
                "v1_still_motion": still_motion,
                "v1_still_subtlety": settings.still_subtlety,
                "v1_energy": round(_get_effective_energy(still_asset), 2),
                "v1_color": still_asset.get("dominant_color") or "#ec4899",
                "v1_scene_order": still_asset.get("scene_order", 999),
                "v1_beat_idx": sl.get("v1_beat_idx"),
                "v1_fit_score": sl.get("v1_fit_score"),
                "v2_file_id": v2_fid if settings.enable_v2_runner_ups else None,
                "v2_filename": v2_fname if settings.enable_v2_runner_ups else None,
                "v2_media_type": v2_mtype if settings.enable_v2_runner_ups else None,
                "v2_in_sec": v2_in if settings.enable_v2_runner_ups else 0.0,
                "v2_speed": v2_spd if settings.enable_v2_runner_ups else 1.0,
                "v2_still_motion": v2_sm if settings.enable_v2_runner_ups else "static_breath",
            }
            new_slots.append(strobe_slot)
            synced_v3.append(
                {
                    "slot_idx": len(new_slots) - 1,
                    "start_sec": f_s,
                    "duration_sec": still_dur,
                    "file_id": sfid,
                    "filename": still_asset["filename"],
                    "media_type": "image",
                    "in_sec": 0.0,
                    "energy": round(float(sl.get("energy") or 5.0), 2),
                    "bpm": round(bpm, 1),
                    "mood_tag": str(still_asset.get("mood") or sl.get("section_name") or ""),
                }
            )
            cur = f_e

        if cur < e_t - 1e-5:
            new_slots.append(_make_video_piece(sl, cur, e_t))

    for new_i, ns in enumerate(new_slots):
        ns["slot_idx"] = new_i

    synced_v3.sort(key=lambda vf: vf["start_sec"])
    return new_slots, synced_v3


def _insert_story_gap_placeholders(
    populated_slots: list[dict[str, Any]],
    v3_flashes: list[dict[str, Any]],
    gaps: list[dict[str, Any]],
    fps: float,
    fallback_start: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Insert missing-shot storyboard placeholder cards after their target beat and shift subsequent times."""
    if not gaps:
        return populated_slots, v3_flashes

    base_slots = [dict(s) for s in populated_slots]
    base_start = float(base_slots[0]["start_sec"]) if base_slots else float(fallback_start)
    sorted_gaps = sorted(gaps, key=lambda g: int(g.get("after_beat_idx") or 0))

    # Build mapping from original slot_idx -> list of gap placeholders to insert before/after
    inserts_after_pos: dict[int, list[dict[str, Any]]] = {}
    for g_idx, g in enumerate(sorted_gaps, start=1):
        try:
            after_beat = max(0, int(g.get("after_beat_idx") or 0))
        except (TypeError, ValueError):
            after_beat = 0
        try:
            g_dur = max(1.0, float(g.get("suggested_duration_sec") or 5.0))
        except (TypeError, ValueError):
            g_dur = 5.0
        g_dur = _quantize_time(g_dur, fps or 24.0)
        missing_action = str(g.get("missing_action") or "Ontbrekend verhaalshot").strip()
        gap_prompt = str(g.get("suggested_kling_prompt") or "").strip()

        insert_pos = -1
        if after_beat > 0:
            for pos, sl in enumerate(base_slots):
                b_val = sl.get("v1_beat_idx")
                if b_val is not None and int(b_val) <= after_beat:
                    insert_pos = pos
        placeholder = {
            "slot_idx": 0,
            "start_sec": 0.0,
            "end_sec": g_dur,
            "duration_sec": g_dur,
            "energy": 4.0,
            "percussive": 3.0,
            "harmonic": 5.0,
            "section_name": (base_slots[max(0, insert_pos)]["section_name"] if base_slots else "Storyboard"),
            "transition_in": "cut",
            "transition_dur": 0.0,
            "is_strobe_burst": False,
            "is_strobe_still": False,
            "locked": False,
            "is_gap_placeholder": True,
            "gap_action": missing_action,
            "gap_prompt": gap_prompt,
            "gap_after_beat_idx": after_beat,
            "v1_file_id": f"__story_gap_{g_idx}__",
            "v1_filename": f"ONTBREKEND SHOT: {missing_action[:48]}",
            "v1_media_type": "gap_placeholder",
            "v1_in_sec": 0.0,
            "v1_speed": 1.0,
            "v1_still_motion": "static_breath",
            "v1_still_subtlety": 1.0,
            "v1_energy": 4.0,
            "v1_color": "#1e1b4b",
            "v1_scene_order": 999,
            "v1_beat_idx": after_beat,
            "v1_fit_score": 0.0,
            "v2_file_id": None,
            "v2_filename": None,
            "v2_media_type": None,
            "v2_in_sec": 0.0,
            "v2_speed": 1.0,
            "v2_still_motion": "static_breath",
        }
        inserts_after_pos.setdefault(insert_pos, []).append(placeholder)

    rebuilt: list[dict[str, Any]] = []
    shift_by_orig_slot_idx: dict[int, float] = {}
    cum_shift = 0.0
    cursor = base_start

    for ph in inserts_after_pos.get(-1, []):
        ph_copy = dict(ph)
        ph_copy["start_sec"] = round(cursor, 4)
        ph_copy["end_sec"] = round(cursor + float(ph_copy["duration_sec"]), 4)
        cursor = ph_copy["end_sec"]
        cum_shift += float(ph_copy["duration_sec"])
        rebuilt.append(ph_copy)

    for pos, sl in enumerate(base_slots):
        orig_idx = int(sl.get("slot_idx", pos))
        shift_by_orig_slot_idx[orig_idx] = cum_shift
        sl_copy = dict(sl)
        dur = float(sl_copy.get("duration_sec") or max(0.04, float(sl_copy["end_sec"]) - float(sl_copy["start_sec"])))
        sl_copy["start_sec"] = round(cursor, 4)
        sl_copy["end_sec"] = round(cursor + dur, 4)
        sl_copy["duration_sec"] = round(dur, 4)
        cursor = sl_copy["end_sec"]
        rebuilt.append(sl_copy)

        for ph in inserts_after_pos.get(pos, []):
            ph_copy = dict(ph)
            ph_copy["start_sec"] = round(cursor, 4)
            ph_copy["end_sec"] = round(cursor + float(ph_copy["duration_sec"]), 4)
            cursor = ph_copy["end_sec"]
            cum_shift += float(ph_copy["duration_sec"])
            rebuilt.append(ph_copy)

    orig_to_new_idx: dict[int, int] = {}
    new_pos = 0
    for idx, sl in enumerate(rebuilt):
        if not sl.get("is_gap_placeholder"):
            orig_idx = int(sl.get("slot_idx", new_pos))
            orig_to_new_idx[orig_idx] = idx
            new_pos += 1
        sl["slot_idx"] = idx

    shifted_flashes: list[dict[str, Any]] = []
    for vf in v3_flashes:
        vf_copy = dict(vf)
        o_idx = int(vf_copy.get("slot_idx") or 0)
        delta = shift_by_orig_slot_idx.get(o_idx, 0.0)
        vf_copy["start_sec"] = round(float(vf_copy.get("start_sec") or 0.0) + delta, 4)
        if o_idx in orig_to_new_idx:
            vf_copy["slot_idx"] = orig_to_new_idx[o_idx]
        shifted_flashes.append(vf_copy)

    return rebuilt, shifted_flashes


def generate_timeline(
    assets: list[dict[str, Any]],
    track: dict[str, Any],
    settings: EditSettings,
    locked_slots: dict[int, dict[str, Any]] | None = None,
    project_stills: list[dict[str, Any]] | None = None,
    exclude_muted: bool = True,
    audio_start_sec: float = 0.0,
    audio_end_sec: float | None = None,
    story_analysis: dict[str, Any] | None = None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    allow_muted_as_flashes: bool | None = None,
    include_story_gaps: bool | None = None,
    hard_muted_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Generate a complete multi-track (V1 + V2 Runner-Ups + V3 Flashes + A1 + Markers) montage timeline."""
    _ = exclude_muted  # Hard Scene-Studio mutes are ALWAYS excluded from V1, V2, and V3.
    hard_ids = {str(x).strip() for x in (hard_muted_ids or set()) if str(x or "").strip()}
    for a in assets:
        if is_asset_muted(a):
            fid_m = str(a.get("file_id") or "").strip()
            if fid_m:
                hard_ids.add(fid_m)
    if project_stills:
        for a in project_stills:
            if is_asset_muted(a):
                fid_m = str(a.get("file_id") or "").strip()
                if fid_m:
                    hard_ids.add(fid_m)

    base_working = [a for a in assets if not _is_hard_muted_asset(a, hard_ids)]
    if not base_working:
        raise ValueError("Geen actieve media-clips beschikbaar (alle clips in selectie zijn gemute in Scène-Studio).")

    story_ctrl = _extract_story_controls(
        story_analysis,
        manual_unmuted_ids=manual_unmuted_ids,
        manual_muted_ids=manual_muted_ids,
    )
    effective_muted_ids: set[str] = story_ctrl["effective_muted_ids"]
    assignments_map: dict[str, dict[str, Any]] = story_ctrl["assignments_map"]
    beat_camera_map: dict[int, str] = story_ctrl["beat_camera_map"]
    num_story_beats: int = int(story_ctrl["num_beats"] or 0)
    story_gaps: list[dict[str, Any]] = story_ctrl["gaps"]

    eff_allow_muted_flashes = (
        bool(settings.allow_muted_as_flashes)
        if allow_muted_as_flashes is None
        else bool(allow_muted_as_flashes)
    )
    eff_include_gaps = (
        bool(settings.include_story_gaps)
        if include_story_gaps is None
        else bool(include_story_gaps)
    )

    def _enrich_story_asset(a: dict[str, Any]) -> dict[str, Any]:
        fid = str(a.get("file_id") or "")
        info = assignments_map.get(fid)
        if not info:
            return a
        cp = dict(a)
        cp["story_beat_idx"] = info["beat_idx"]
        cp["story_fit_score"] = info["fit_score"]
        cp["story_camera_type"] = info["camera_type"]
        return cp

    unmuted_working = [
        _enrich_story_asset(a)
        for a in base_working
        if str(a.get("file_id") or "") not in effective_muted_ids
    ]
    working_assets = unmuted_working if unmuted_working else [_enrich_story_asset(a) for a in base_working]
    muted_flash_pool = (
        [
            a
            for a in base_working
            if not _is_hard_muted_asset(a, hard_ids)
            and str(a.get("file_id") or "") in effective_muted_ids
            and _get_effective_energy(a) >= 6.0
        ]
        if eff_allow_muted_flashes and effective_muted_ids
        else []
    )

    a_start, a_end = resolve_audio_range(track, audio_start_sec, audio_end_sec)
    rng = random.Random(int(settings.seed))
    slots = _build_cut_grid(track, settings, audio_start_sec=a_start, audio_end_sec=a_end)
    total_slots = len(slots)

    asset_map = {a["file_id"]: a for a in working_assets}
    if project_stills is not None:
        still_candidates = [
            a
            for a in project_stills
            if _is_still_asset(a)
            and not _is_hard_muted_asset(a, hard_ids)
            and str(a.get("file_id") or "") not in effective_muted_ids
        ]
        require_stills = True
    else:
        still_candidates = [a for a in working_assets if _is_still_asset(a)]
        require_stills = False

    v3_flash_candidates = list(still_candidates)
    if muted_flash_pool:
        seen_flash_ids = {str(a.get("file_id") or "") for a in v3_flash_candidates}
        for mf in muted_flash_pool:
            mf_id = str(mf.get("file_id") or "")
            if mf_id and mf_id not in seen_flash_ids:
                v3_flash_candidates.append(mf)
                seen_flash_ids.add(mf_id)

    if int(settings.stills_ratio_target) <= 0:
        video_only = [a for a in working_assets if not _is_still_asset(a)]
        pool = video_only if video_only else list(working_assets)
    else:
        pool = list(working_assets)

    video_pool = [a for a in pool if not _is_still_asset(a)]
    still_pool = [a for a in pool if _is_still_asset(a)]

    # Precompute story rank (0..1) sorted by (chapter_order, beat_idx, scene_order, created_at, filename)
    ordered_assets = sorted(
        pool,
        key=lambda a: (
            a.get("chapter_order") if a.get("chapter_order") is not None else 999999,
            a.get("story_beat_idx") if a.get("story_beat_idx") is not None else 999,
            a.get("scene_order") if a.get("scene_order") is not None else 999,
            a.get("created_at") or "",
            a.get("filename") or "",
        ),
    )
    n_assets = len(ordered_assets)
    rank_by_story = {
        a["file_id"]: (i / max(1, n_assets - 1)) for i, a in enumerate(ordered_assets)
    }

    locked = locked_slots or {}
    strict_story = bool(getattr(settings, "strict_story_lock", False)) or int(settings.story_order_lock or 0) >= 100
    last_story_idx = -1
    bpm = max(40.0, float(track.get("bpm") or 120.0))
    beat_sec = 60.0 / bpm

    # When 100% hard story lock is enabled, lock strictly to explicit story_order (chapter_order, scene_order)
    if strict_story:
        ordered_assets = sorted(
            pool,
            key=lambda a: (
                a.get("chapter_order") if a.get("chapter_order") is not None else 999999,
                a.get("story_order") if a.get("story_order") is not None else (a.get("scene_order") if a.get("scene_order") is not None else 999),
                a.get("created_at") or "",
                a.get("filename") or "",
            ),
        )
        n_assets = len(ordered_assets)
        rank_by_story = {
            a["file_id"]: (i / max(1, n_assets - 1)) for i, a in enumerate(ordered_assets)
        }
    story_order_by_id = {
        a["file_id"]: int(a.get("story_order") if a.get("story_order") is not None else (i + 1))
        for i, a in enumerate(ordered_assets)
    }

    usage_history: list[str] = []
    usage_counts: dict[str, int] = {}
    min_auto_cooldown = max(3, min(10, len(pool) // 2))
    cooldown_n = max(int(settings.repetition_cooldown or 4), min_auto_cooldown)
    prev_asset: dict[str, Any] | None = None
    prev_still_profile: str | None = None
    stills_count = 0
    populated_slots: list[dict[str, Any]] = []
    fallback_by_slot: dict[int, tuple[dict[str, Any], float]] = {}

    def _rank_candidates(cands: list[dict[str, Any]], slot_obj: dict[str, Any], s_i: int) -> list[dict[str, Any]]:
        """Sort candidates primarily by least global usage & recency cooldown, secondarily by mood/energy/color/camera score."""
        recent_win = usage_history[-cooldown_n:] if usage_history else []
        prev_fid = prev_asset["file_id"] if prev_asset is not None else None
        keyed: list[tuple[tuple[int, int, int, int, float], dict[str, Any]]] = []
        for a in cands:
            fid = a["file_id"]
            u_cnt = usage_counts.get(fid, 0)
            is_imm = 1 if (prev_fid is not None and fid == prev_fid) else 0
            if fid in recent_win:
                in_cd = 1
                recency_rank = len(recent_win) - recent_win[::-1].index(fid)
            else:
                in_cd = 0
                recency_rank = 0
            sc = _score_candidate(
                a,
                slot_obj,
                s_i,
                total_slots,
                settings,
                prev_asset,
                usage_history,
                stills_count,
                rank_by_story,
                rng,
                usage_counts=usage_counts,
                num_story_beats=num_story_beats,
                beat_camera_map=beat_camera_map,
            )
            keyed.append(((u_cnt, is_imm, in_cd, recency_rank, -sc), a))
        keyed.sort(key=lambda pair: pair[0])
        return [pair[1] for pair in keyed]

    grid_pos = 0
    strict_asset_cursor = 0
    while grid_pos < len(slots):
        idx = grid_pos
        slot = slots[grid_pos]
        out_slot_idx = len(populated_slots)

        # Handle manually locked slot preservation
        if idx in locked and locked[idx].get("v1_file_id") in asset_map:
            lk = copy.deepcopy(locked[idx])
            v1_asset = asset_map[lk["v1_file_id"]]
            v2_ok = bool(lk.get("v2_file_id") and lk.get("v2_file_id") in asset_map)
            v1_src_path = str(lk.get("v1_source_path") or lk.get("source_path") or _resolve_asset_source_path(v1_asset))
            v1_src_dur = float(lk.get("v1_source_duration") or lk.get("source_duration") or v1_asset.get("duration_sec") or 0.0)
            v1_in_val = float(lk.get("v1_in_sec", 0.0) or 0.0)
            v1_spd_val = float(lk.get("v1_speed", 1.0) or 1.0)
            v1_out_val = round(v1_in_val + float(slot["duration_sec"]) * v1_spd_val, 4)
            if v1_src_dur > 0.0 and not _is_still_asset(v1_asset):
                v1_out_val = min(v1_src_dur, v1_out_val)
            slot_out = dict(slot)
            slot_out.update(
                {
                    "slot_idx": out_slot_idx,
                    "segment_id": str(lk.get("segment_id") or f"seg_{out_slot_idx:03d}"),
                    "locked": True,
                    "v1_file_id": v1_asset["file_id"],
                    "v1_filename": v1_asset["filename"],
                    "v1_media_type": v1_asset["media_type"],
                    "v1_source_path": v1_src_path,
                    "source_path": v1_src_path,
                    "v1_rel_path": str(v1_asset.get("rel_path") or ""),
                    "v1_source_duration": v1_src_dur,
                    "source_duration": v1_src_dur,
                    "v1_in_sec": v1_in_val,
                    "in_point": v1_in_val,
                    "v1_out_sec": v1_out_val,
                    "out_point": v1_out_val,
                    "v1_speed": v1_spd_val,
                    "v1_still_motion": lk.get("v1_still_motion", "drift_push_in"),
                    "v1_still_subtlety": lk.get("v1_still_subtlety", settings.still_subtlety),
                    "v1_energy": _get_effective_energy(v1_asset),
                    "v1_color": v1_asset.get("dominant_color") or "#5b21b6",
                    "v1_scene_order": v1_asset.get("scene_order", 999),
                    "story_order": story_order_by_id.get(v1_asset["file_id"], int(v1_asset.get("scene_order") or 999)),
                    "v1_is_plot_clip": _is_plot_clip_asset(v1_asset),
                    "is_plot_clip": _is_plot_clip_asset(v1_asset),
                    "effects": [fx.to_dict() for fx in normalize_clip_effects(lk.get("effects"))],
                    "v2_file_id": lk.get("v2_file_id") if v2_ok else None,
                    "v2_filename": lk.get("v2_filename") if v2_ok else None,
                    "v2_media_type": lk.get("v2_media_type") if v2_ok else None,
                    "v2_in_sec": lk.get("v2_in_sec", 0.0) if v2_ok else 0.0,
                    "v2_speed": lk.get("v2_speed", 1.0) if v2_ok else 1.0,
                    "v2_still_motion": lk.get("v2_still_motion", "drift_pull_out") if v2_ok else "drift_pull_out",
                }
            )
            populated_slots.append(slot_out)
            fallback_by_slot[out_slot_idx] = (v1_asset, v1_in_val)
            usage_history.append(v1_asset["file_id"])
            usage_counts[v1_asset["file_id"]] = usage_counts.get(v1_asset["file_id"], 0) + 1
            prev_asset = v1_asset
            if v1_asset.get("media_type") == "image":
                stills_count += 1
                prev_still_profile = slot_out["v1_still_motion"]
            grid_pos += 1
            continue

        # Strict sequential story enforcement if 100% story_order_lock / strict_story_lock is active
        if strict_story:
            remaining_grid = max(1, len(slots) - grid_pos)
            remaining_assets = max(1, n_assets - strict_asset_cursor)
            if remaining_grid <= remaining_assets:
                cand_idx = min(n_assets - 1, strict_asset_cursor)
            else:
                # Advance smoothly in strict monotonic story_order without ever going backwards
                prog_idx = int(math.floor((grid_pos * n_assets) / max(1, len(slots))))
                cand_idx = min(n_assets - 1, max(last_story_idx, strict_asset_cursor if strict_asset_cursor < n_assets else last_story_idx, prog_idx))
            v1_asset = ordered_assets[cand_idx]
            last_story_idx = cand_idx
            if strict_asset_cursor <= cand_idx and strict_asset_cursor < n_assets - 1:
                strict_asset_cursor = cand_idx + 1
            others = [a for a in pool if a["file_id"] != v1_asset["file_id"]]
            v2_asset = _rank_candidates(others, slot, idx)[0] if others else None
        else:
            # Choose eligible pool respecting stills_ratio_target while cycling EVERY allowed video & still 1x before repeating
            stills_tgt = int(settings.stills_ratio_target)
            if stills_tgt <= 0 or not still_pool:
                primary_pool = video_pool if video_pool else pool
            elif not video_pool or stills_tgt >= 100:
                primary_pool = pool
            else:
                desired_still_share = max(0.05, min(0.5, stills_tgt * 0.005))
                want_still = (stills_count + 0.5) < ((out_slot_idx + 1) * desired_still_share)
                primary_pool = still_pool if want_still else video_pool
                # Always exhaust ALL unused allowed videos & stills (usage_count == 0) before repeating any file
                prim_min = min(usage_counts.get(a["file_id"], 0) for a in primary_pool)
                alt_pool = video_pool if want_still else still_pool
                alt_min = min(usage_counts.get(a["file_id"], 0) for a in alt_pool)
                if prim_min > 0 and alt_min == 0:
                    primary_pool = alt_pool

            ranked_primary = _rank_candidates(primary_pool, slot, idx)
            v1_asset = ranked_primary[0]
            others_pool = [a for a in pool if a["file_id"] != v1_asset["file_id"]]
            v2_asset = _rank_candidates(others_pool, slot, idx)[0] if others_pool else None

        # Plot-clip protection: reserve a longer beat-aligned window by merging consecutive short slots
        consumed = 1
        eff_slot = dict(slot)
        v1_is_plot = _is_plot_clip_asset(v1_asset)
        if v1_is_plot:
            min_plot_dur = _compute_plot_clip_min_duration(v1_asset, settings, beat_sec)
            if float(eff_slot["duration_sec"]) < min_plot_dur - 1e-4:
                group = [slot]
                cur_dur = float(slot["duration_sec"])
                look_pos = grid_pos + 1
                while look_pos < len(slots) and cur_dur < min_plot_dur - 1e-4:
                    if look_pos in locked:
                        break
                    # In strict story mode, still keep at least 1 slot available for remaining ordered assets if possible
                    if strict_story and (len(slots) - (look_pos + 1)) < max(0, (n_assets - 1) - last_story_idx):
                        break
                    group.append(slots[look_pos])
                    cur_dur += float(slots[look_pos]["duration_sec"])
                    look_pos += 1
                eff_slot = _merge_consecutive_slots(group)
                consumed = len(group)

        # Configure V1 timing & still motion (shift video in_point automatically on 2nd/3rd reuse)
        v1_occ_idx = usage_counts.get(v1_asset["file_id"], 0)
        if _is_still_asset(v1_asset):
            v1_in, v1_speed = 0.0, 1.0
            v1_still_motion = choose_cinematic_still_motion(
                slot_energy=eff_slot["energy"],
                slot_duration=eff_slot["duration_sec"],
                mode=settings.mode,
                prev_profile=prev_still_profile,
                asset_preset=v1_asset.get("still_motion_preset") or "auto",
                rng=rng,
            )
            prev_still_profile = v1_still_motion
            stills_count += 1
        else:
            v1_in, v1_speed = _choose_video_in_point(
                v1_asset, eff_slot["duration_sec"], settings, occurrence_idx=v1_occ_idx
            )
            v1_still_motion = "static_breath"

        v1_src_path = _resolve_asset_source_path(v1_asset)
        v1_src_dur = float(v1_asset.get("duration_sec") or 0.0)
        if _is_still_asset(v1_asset):
            v1_out = round(v1_in + float(eff_slot["duration_sec"]), 4)
            v1_src_dur = max(v1_src_dur, v1_out)
        else:
            v1_out = round(v1_in + float(eff_slot["duration_sec"]) * float(v1_speed), 4)
            if v1_src_dur > 0.0:
                v1_out = round(min(v1_src_dur, max(v1_in + 0.04, v1_out)), 4)

        # Configure V2 runner-up
        if v2_asset and settings.enable_v2_runner_ups:
            if _is_still_asset(v2_asset):
                v2_in, v2_speed = 0.0, 1.0
                v2_still_motion = choose_cinematic_still_motion(
                    slot_energy=eff_slot["energy"],
                    slot_duration=eff_slot["duration_sec"],
                    mode=settings.mode,
                    prev_profile=v1_still_motion,
                    asset_preset=v2_asset.get("still_motion_preset") or "auto",
                    rng=rng,
                )
            else:
                v2_occ_idx = usage_counts.get(v2_asset["file_id"], 0)
                v2_in, v2_speed = _choose_video_in_point(
                    v2_asset, eff_slot["duration_sec"], settings, occurrence_idx=v2_occ_idx
                )
                v2_still_motion = "static_breath"
            v2_src_path = _resolve_asset_source_path(v2_asset)
            v2_src_dur = float(v2_asset.get("duration_sec") or 0.0)
            v2_out = round(v2_in + float(eff_slot["duration_sec"]) * float(v2_speed), 4)
            if v2_src_dur > 0.0 and not _is_still_asset(v2_asset):
                v2_out = round(min(v2_src_dur, max(v2_in + 0.04, v2_out)), 4)
        else:
            v2_asset = None
            v2_in, v2_speed, v2_still_motion = 0.0, 1.0, "static_breath"
            v2_src_path, v2_src_dur, v2_out = "", 0.0, 0.0

        fallback_by_slot[out_slot_idx] = (v2_asset or v1_asset, v2_in if v2_asset else v1_in)

        slot_out = dict(eff_slot)
        slot_out.update(
            {
                "slot_idx": out_slot_idx,
                "segment_id": f"seg_{out_slot_idx:03d}",
                "locked": False,
                "v1_file_id": v1_asset["file_id"],
                "v1_filename": v1_asset["filename"],
                "v1_media_type": v1_asset["media_type"],
                "v1_source_path": v1_src_path,
                "source_path": v1_src_path,
                "v1_rel_path": str(v1_asset.get("rel_path") or ""),
                "v1_source_duration": round(v1_src_dur, 4),
                "source_duration": round(v1_src_dur, 4),
                "v1_in_sec": v1_in,
                "in_point": v1_in,
                "v1_out_sec": v1_out,
                "out_point": v1_out,
                "v1_speed": v1_speed,
                "v1_still_motion": v1_still_motion,
                "v1_still_subtlety": settings.still_subtlety,
                "v1_energy": round(_get_effective_energy(v1_asset), 2),
                "v1_color": v1_asset.get("dominant_color") or "#6d28d9",
                "v1_scene_order": v1_asset.get("scene_order", 999),
                "story_order": story_order_by_id.get(v1_asset["file_id"], int(v1_asset.get("scene_order") or 999)),
                "v1_is_plot_clip": v1_is_plot,
                "is_plot_clip": v1_is_plot,
                "effects": [],
                "v1_beat_idx": v1_asset.get("story_beat_idx"),
                "v1_fit_score": v1_asset.get("story_fit_score"),
                "v2_file_id": v2_asset["file_id"] if v2_asset else None,
                "v2_filename": v2_asset["filename"] if v2_asset else None,
                "v2_media_type": v2_asset["media_type"] if v2_asset else None,
                "v2_source_path": v2_src_path,
                "v2_source_duration": round(v2_src_dur, 4),
                "v2_in_sec": v2_in,
                "v2_out_sec": v2_out,
                "v2_speed": v2_speed,
                "v2_still_motion": v2_still_motion,
            }
        )
        populated_slots.append(slot_out)
        usage_history.append(v1_asset["file_id"])
        usage_counts[v1_asset["file_id"]] = usage_counts.get(v1_asset["file_id"], 0) + 1
        prev_asset = v1_asset
        grid_pos += consumed

    v3_flashes = (
        []
        if strict_story
        else _generate_strobe_flashes(
            populated_slots=populated_slots,
            track=track,
            settings=settings,
            still_candidates=v3_flash_candidates,
            fallback_by_slot=fallback_by_slot,
            rng=rng,
            require_stills=require_stills and not muted_flash_pool,
            global_usage_counts=usage_counts,
        )
    )

    populated_slots, v3_flashes = _inject_v1_strobe_stills(
        populated_slots=populated_slots,
        track=track,
        settings=settings,
        still_candidates=still_candidates,
        seed_flashes=v3_flashes,
        usage_counts=usage_counts,
        rng=rng,
        strict_story=strict_story,
    )

    if eff_include_gaps and story_gaps:
        populated_slots, v3_flashes = _insert_story_gap_placeholders(
            populated_slots=populated_slots,
            v3_flashes=v3_flashes,
            gaps=story_gaps,
            fps=float(settings.fps or 24.0),
            fallback_start=a_start,
        )

    markers = _generate_markers(track, populated_slots, audio_start_sec=a_start, audio_end_sec=a_end)
    n_cuts = len(populated_slots)
    avg_dur = round(sum(s["duration_sec"] for s in populated_slots) / max(1, n_cuts), 2)
    v1_still_slots = sum(
        1 for s in populated_slots
        if str(s.get("v1_media_type") or "").strip().lower() in ("image", "still", "photo")
    )
    v1_strobe_still_slots = sum(1 for s in populated_slots if s.get("is_strobe_still"))
    strobe_cuts = sum(1 for s in populated_slots if s.get("is_strobe_burst") or s.get("is_strobe_still"))
    if strobe_cuts == 0:
        strobe_cuts = len(v3_flashes)
    dissolves = sum(1 for s in populated_slots if s["transition_in"] == "dissolve")
    stills_pct = round((v1_still_slots / max(1, n_cuts)) * 100.0, 1)
    if stills_pct == 0.0 and v3_flashes:
        v3_still_count = sum(1 for vf in v3_flashes if _is_still_asset(vf))
        stills_pct = round((v3_still_count / max(1, n_cuts + len(v3_flashes))) * 100.0, 1)
    eff_start = round(populated_slots[0]["start_sec"], 4) if populated_slots else a_start
    eff_end = round(populated_slots[-1]["end_sec"], 4) if populated_slots else a_end
    used_unique_videos = len(
        {
            s["v1_file_id"]
            for s in populated_slots
            if not s.get("is_gap_placeholder")
            and str(s.get("v1_media_type") or "").lower() not in ("image", "still", "photo")
        }
        | {vf["file_id"] for vf in v3_flashes if not _is_still_asset(vf)}
    )
    used_unique_stills = len(
        {
            s["v1_file_id"]
            for s in populated_slots
            if not s.get("is_gap_placeholder")
            and str(s.get("v1_media_type") or "").lower() in ("image", "still", "photo")
        }
        | {vf["file_id"] for vf in v3_flashes if _is_still_asset(vf)}
    )

    result_tl = {
        "track_id": track.get("track_id", ""),
        "track_filename": track.get("filename", ""),
        "audio_path": str(track.get("abs_path") or ""),
        "audio_start_sec": eff_start,
        "audio_end_sec": eff_end,
        "track_duration_sec": round(float(track.get("duration_sec") or eff_end), 4),
        "duration_sec": round(sum(s["duration_sec"] for s in populated_slots), 4),
        "fps": settings.fps,
        "bpm": round(bpm, 2),
        "mode": settings.mode,
        "strict_story_lock": bool(strict_story),
        "settings": settings.to_dict(),
        "slots": populated_slots,
        "v3_flashes": v3_flashes,
        "markers": markers,
        "summary": {
            "total_cuts": n_cuts,
            "avg_cut_sec": avg_dur,
            "stills_pct": stills_pct,
            "strobe_cuts": strobe_cuts,
            "v1_strobe_still_count": v1_strobe_still_slots,
            "v3_flash_count": len(v3_flashes),
            "dissolves": dissolves,
            "pool_videos": sum(1 for a in working_assets if not _is_still_asset(a)),
            "pool_stills": max(sum(1 for a in working_assets if _is_still_asset(a)), len(still_candidates)),
            "used_unique_videos": used_unique_videos,
            "used_unique_stills": used_unique_stills,
            "unique_assets_used": len(
                {s["v1_file_id"] for s in populated_slots if not s.get("is_gap_placeholder")}
                | {vf["file_id"] for vf in v3_flashes}
            ),
            "plot_clip_slots": sum(1 for s in populated_slots if s.get("is_plot_clip")),
            "story_gap_count": sum(1 for s in populated_slots if s.get("is_gap_placeholder")),
        },
    }
    tl_state = TimelineState.from_director_timeline(
        result_tl,
        track=track,
        assets_by_id=asset_map,
        fps=float(settings.fps or 24.0),
    )
    result_tl["timeline_state"] = tl_state.to_dict()
    return result_tl


def generate_abc_takes(
    assets: list[dict[str, Any]],
    track: dict[str, Any],
    base_settings: EditSettings,
    locked_slots: dict[int, dict[str, Any]] | None = None,
    project_stills: list[dict[str, Any]] | None = None,
    exclude_muted: bool = True,
    audio_start_sec: float = 0.0,
    audio_end_sec: float | None = None,
    story_analysis: dict[str, Any] | None = None,
    manual_unmuted_ids: set[str] | None = None,
    manual_muted_ids: set[str] | None = None,
    allow_muted_as_flashes: bool | None = None,
    include_story_gaps: bool | None = None,
    hard_muted_ids: set[str] | None = None,
) -> dict[str, dict[str, Any]]:
    """Generate 3 curated creative takes (A: Current, B: Alt Rhythm/Seed, C: Bold Contrast)."""
    s_a = copy.deepcopy(base_settings)

    s_b = copy.deepcopy(base_settings)
    s_b.seed = int(base_settings.seed) + 17
    s_b.strobe_bpm_exploration = min(100, base_settings.strobe_bpm_exploration + 18)

    s_c = copy.deepcopy(base_settings)
    s_c.seed = int(base_settings.seed) + 73
    s_c.color_flow_mode = "psychedelic_contrast" if base_settings.color_flow_mode == "smooth" else "smooth"
    is_hard_locked = bool(getattr(base_settings, "strict_story_lock", False)) or int(base_settings.story_order_lock or 0) >= 100
    if not is_hard_locked:
        s_c.story_order_lock = max(0, base_settings.story_order_lock - 25)

    story_kwargs = {
        "story_analysis": story_analysis,
        "manual_unmuted_ids": manual_unmuted_ids,
        "manual_muted_ids": manual_muted_ids,
        "allow_muted_as_flashes": allow_muted_as_flashes,
        "include_story_gaps": include_story_gaps,
        "hard_muted_ids": hard_muted_ids,
    }

    return {
        "A": generate_timeline(
            assets,
            track,
            s_a,
            locked_slots=locked_slots,
            project_stills=project_stills,
            exclude_muted=exclude_muted,
            audio_start_sec=audio_start_sec,
            audio_end_sec=audio_end_sec,
            **story_kwargs,
        ),
        "B": generate_timeline(
            assets,
            track,
            s_b,
            locked_slots=locked_slots,
            project_stills=project_stills,
            exclude_muted=exclude_muted,
            audio_start_sec=audio_start_sec,
            audio_end_sec=audio_end_sec,
            **story_kwargs,
        ),
        "C": generate_timeline(
            assets,
            track,
            s_c,
            locked_slots=locked_slots,
            project_stills=project_stills,
            exclude_muted=exclude_muted,
            audio_start_sec=audio_start_sec,
            audio_end_sec=audio_end_sec,
            **story_kwargs,
        ),
    }


def swap_slot_with_v2(timeline: dict[str, Any], slot_idx: int) -> dict[str, Any]:
    """Swap V1 and V2 clips inside a specific timeline slot and lock it."""
    tl = copy.deepcopy(timeline)
    for s in tl["slots"]:
        if s["slot_idx"] == slot_idx and s.get("v2_file_id"):
            for suffix in ("file_id", "filename", "media_type", "in_sec", "speed", "still_motion"):
                s[f"v1_{suffix}"], s[f"v2_{suffix}"] = s[f"v2_{suffix}"], s[f"v1_{suffix}"]
            s["locked"] = True
            break
    return tl


def override_slot_clip(
    timeline: dict[str, Any],
    slot_idx: int,
    asset: dict[str, Any],
    still_motion: str | None = None,
) -> dict[str, Any]:
    """Manually replace V1 clip in a slot and lock it."""
    tl = copy.deepcopy(timeline)
    settings = EditSettings.from_dict(tl.get("settings") or {})
    for s in tl["slots"]:
        if s["slot_idx"] == slot_idx:
            # Push old V1 to V2 for easy undo
            for suffix in ("file_id", "filename", "media_type", "in_sec", "speed", "still_motion", "source_path", "source_duration", "out_sec"):
                if f"v1_{suffix}" in s:
                    s[f"v2_{suffix}"] = s[f"v1_{suffix}"]
            v_src = _resolve_asset_source_path(asset)
            v_src_dur = float(asset.get("duration_sec") or 0.0)
            s["v1_file_id"] = asset["file_id"]
            s["v1_filename"] = asset["filename"]
            s["v1_media_type"] = asset["media_type"]
            s["v1_source_path"] = v_src
            s["source_path"] = v_src
            s["v1_rel_path"] = str(asset.get("rel_path") or "")
            s["v1_source_duration"] = round(v_src_dur, 4)
            s["source_duration"] = round(v_src_dur, 4)
            s["v1_is_plot_clip"] = _is_plot_clip_asset(asset)
            s["is_plot_clip"] = _is_plot_clip_asset(asset)
            s["v1_energy"] = round(_get_effective_energy(asset), 2)
            s["v1_color"] = asset.get("dominant_color") or "#6d28d9"
            if asset["media_type"] == "image":
                s["v1_in_sec"] = 0.0
                s["in_point"] = 0.0
                s["v1_out_sec"] = round(float(s["duration_sec"]), 4)
                s["out_point"] = s["v1_out_sec"]
                s["v1_speed"] = 1.0
                s["v1_still_motion"] = still_motion or s.get("v1_still_motion") or "drift_push_in"
            else:
                v_in, v_spd = _choose_video_in_point(asset, s["duration_sec"], settings)
                v_out = round(v_in + float(s["duration_sec"]) * float(v_spd), 4)
                if v_src_dur > 0.0:
                    v_out = round(min(v_src_dur, max(v_in + 0.04, v_out)), 4)
                s["v1_in_sec"] = v_in
                s["in_point"] = v_in
                s["v1_out_sec"] = v_out
                s["out_point"] = v_out
                s["v1_speed"] = v_spd
                s["v1_still_motion"] = "static_breath"
            s["locked"] = True
            break
    return tl
