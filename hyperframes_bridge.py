"""Spec-compliant @heygen/hyperframes composition builder, CLI bridge & player helper."""
from __future__ import annotations

import base64
from datetime import datetime, timezone
import hashlib
from html import escape
import json
import os
from pathlib import Path
import random
import re
import shutil
import signal
import socket
import struct
import subprocess
import time
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
import zlib

import config
import db
from still_motion import STILL_MOTION_PROFILES, compute_still_keyframes
from timeline_state import TimelineState


_STILL_MEDIA_TYPES = frozenset({"image", "still", "photo"})

STROBE_STYLES: dict[str, dict[str, str]] = {
    "none": {
        "label": "Geen extra filters (puur EDL)",
        "description": "Puur de Regisseur-EDL zonder extra CSS-filters of beat-effecten op clips.",
    },
    "edl_strobe": {
        "label": "Alleen EDL Strobe-bursts",
        "description": "Past uitsluitend een strobe-effect toe op slots waar is_strobe_burst waar is; reguliere clips blijven ongewijzigd.",
    },
    "contrast_strobe": {
        "label": "Contrast Strobe",
        "description": "Ritmische contrast-, helderheids- en saturatie-pieken op de BPM.",
    },
    "blackout_strobe": {
        "label": "Blackout Pulse",
        "description": "Strakke zwarte pulsen op de beat voor harde drop-dynamiek.",
    },
    "invert_flash": {
        "label": "Invert Flash",
        "description": "Psychedelische invert-/negatief-flashes gesynchroniseerd met de BPM.",
    },
    "beat_zoom": {
        "label": "Beat-Zoom Punch",
        "description": "Ritmische zoom-punch op de beat op basis van --beat-zoom en --bpm.",
    },
    "hue_pulse": {
        "label": "Psychedelisch Hue-Pulse",
        "description": "Ritmische hue-rotate- en saturatie-pulsen gesynchroniseerd met de BPM.",
    },
}

_CONCRETE_STROBE_STYLES = frozenset(k for k in STROBE_STYLES if k not in ("none", "edl_strobe"))

EFFECT_STUDIO_CATALOG: dict[str, dict[str, Any]] = {
    "beat_zoom": {
        "label": "Beat-Zoom Punch",
        "category": "bpm",
        "layer": "transform",
        "css_var": "--fx-zoom",
        "default_intensity": 65,
        "description": "Ritmische zoom-punch op elke beat (transform-laag).",
    },
    "contrast_strobe": {
        "label": "Wit/Contrast Strobe",
        "category": "bpm",
        "layer": "filter",
        "css_var": "--fx-strobe",
        "default_intensity": 70,
        "description": "Felle wit-, contrast- en saturatie-pieken op de BPM.",
    },
    "blackout_shutter": {
        "label": "Blackout Shutter",
        "category": "bpm",
        "layer": "filter",
        "css_var": "--fx-blackout",
        "default_intensity": 75,
        "description": "Strakke zwarte shutter-pulsen op de beat.",
    },
    "invert_flash": {
        "label": "Invert Flash",
        "category": "bpm",
        "layer": "filter",
        "css_var": "--fx-invert",
        "default_intensity": 65,
        "description": "Negatief-/invert-flashes gesynchroniseerd met de BPM.",
    },
    "hue_drift": {
        "label": "Psychedelische Hue-Drift",
        "category": "bpm",
        "layer": "filter",
        "css_var": "--fx-hue",
        "default_intensity": 65,
        "description": "Vloeiende kleurverschuiving en saturatie-drift op het tempo.",
    },
    "film_grain": {
        "label": "35mm Film Grain",
        "category": "film",
        "layer": "overlay",
        "css_var": "--fx-grain",
        "default_intensity": 45,
        "description": "Geanimeerde 35mm analoge filmkorrel (globale overlay).",
    },
    "gate_weave": {
        "label": "Gate Weave micro-trilling",
        "category": "film",
        "layer": "transform",
        "css_var": "--fx-weave",
        "default_intensity": 35,
        "description": "Subtiele 70s/80s projector micro-trilling (transform-laag).",
    },
    "vignette_halation": {
        "label": "Anamorfe Vignette & Halation",
        "category": "film",
        "layer": "overlay",
        "css_var": "--fx-vignette",
        "default_intensity": 55,
        "description": "Donkere anamorfe randvignette met warme film-halation gloed.",
    },
    "chromatic_vhs": {
        "label": "Chromatic Aberration / Scanlines",
        "category": "film",
        "layer": "overlay",
        "css_var": "--fx-vhs",
        "default_intensity": 45,
        "description": "Analoge CRT-scanlines en subtiele RGB-randverschuiving.",
    },
}

_BPM_EFFECT_KEYS = tuple(k for k, meta in EFFECT_STUDIO_CATALOG.items() if meta["category"] == "bpm")
_FILM_EFFECT_KEYS = tuple(k for k, meta in EFFECT_STUDIO_CATALOG.items() if meta["category"] == "film")
_TRANSFORM_EFFECT_KEYS = tuple(k for k, meta in EFFECT_STUDIO_CATALOG.items() if meta["layer"] == "transform")
_FILTER_EFFECT_KEYS = tuple(k for k, meta in EFFECT_STUDIO_CATALOG.items() if meta["layer"] == "filter")
_OVERLAY_EFFECT_KEYS = tuple(k for k, meta in EFFECT_STUDIO_CATALOG.items() if meta["layer"] == "overlay")
_VALID_BPM_SCOPES = frozenset({"strobe_burst_only", "all"})


def default_effect_studio_config() -> dict[str, Any]:
    """Return a clean Effect Studio configuration with all effects disabled (100% untouched video)."""
    return {
        "bpm_scope": "all",
        "effects": {
            key: {
                "enabled": False,
                "intensity": int(meta["default_intensity"]),
            }
            for key, meta in EFFECT_STUDIO_CATALOG.items()
        },
    }


def _clamp_fx_intensity(value: Any, default: int = 50) -> int:
    if value is None:
        return int(max(0, min(100, default)))
    try:
        num = float(value)
    except (TypeError, ValueError):
        return int(max(0, min(100, default)))
    # Support legacy 0..1 float values if <= 1.0 and fractional
    if 0.0 < num <= 1.0 and isinstance(value, float):
        num *= 100.0
    return int(round(max(0.0, min(100.0, num))))


def normalize_effect_studio(raw: dict[str, Any] | None) -> dict[str, Any]:
    """Normalize any raw Effect Studio dict into canonical `{bpm_scope, effects}` structure."""
    cfg = default_effect_studio_config()
    if not isinstance(raw, dict):
        return cfg

    raw_scope = str(raw.get("bpm_scope") or "").strip().lower()
    if raw_scope in _VALID_BPM_SCOPES:
        cfg["bpm_scope"] = raw_scope
    elif "bpm_only_strobe_burst" in raw:
        cfg["bpm_scope"] = "strobe_burst_only" if bool(raw.get("bpm_only_strobe_burst")) else "all"

    effects_src = raw.get("effects") if isinstance(raw.get("effects"), dict) else raw
    for key, meta in EFFECT_STUDIO_CATALOG.items():
        entry = effects_src.get(key) if isinstance(effects_src, dict) else None
        if isinstance(entry, dict):
            enabled = bool(entry.get("enabled", False))
            intensity = _clamp_fx_intensity(entry.get("intensity"), int(meta["default_intensity"]))
            cfg["effects"][key] = {"enabled": enabled, "intensity": intensity}
        elif isinstance(entry, bool):
            cfg["effects"][key] = {"enabled": entry, "intensity": int(meta["default_intensity"])}
        elif isinstance(entry, (int, float)):
            ival = _clamp_fx_intensity(entry, int(meta["default_intensity"]))
            cfg["effects"][key] = {"enabled": ival > 0, "intensity": ival}
    return cfg


def get_active_effect_studio_keys(effect_studio: dict[str, Any] | None) -> list[str]:
    """Return ordered list of enabled Effect Studio keys with intensity > 0."""
    cfg = normalize_effect_studio(effect_studio)
    effects = cfg["effects"]
    return [
        key
        for key in EFFECT_STUDIO_CATALOG
        if bool(effects[key]["enabled"]) and int(effects[key]["intensity"]) > 0
    ]


def count_active_effects(effect_studio: dict[str, Any] | None) -> int:
    """Count currently active Effect Studio effects."""
    return len(get_active_effect_studio_keys(effect_studio))


_LAST_EXPORT_VERSION_MS = 0


def _next_export_version() -> tuple[str, str]:
    """Return `(exported_at_iso, version_stamp)` with a strictly increasing millisecond timestamp."""
    global _LAST_EXPORT_VERSION_MS
    now_ms = int(time.time() * 1000)
    if now_ms <= _LAST_EXPORT_VERSION_MS:
        now_ms = _LAST_EXPORT_VERSION_MS + 1
    _LAST_EXPORT_VERSION_MS = now_ms
    iso = datetime.fromtimestamp(now_ms / 1000.0, tz=timezone.utc).isoformat(timespec="milliseconds")
    return iso, str(now_ms)


def _ensure_project_url_fragment(url: str, project_name: str) -> str:
    """Ensure the preview URL carries `#project/<project_name>` when the CLI omitted a hash fragment."""
    raw = str(url or "").strip()
    proj = str(project_name or "").strip()
    if not raw or not proj:
        return raw
    parts = urlsplit(raw)
    if parts.fragment:
        return raw
    path = parts.path or "/"
    return urlunsplit((parts.scheme, parts.netloc, path, parts.query, f"project/{proj}"))


def _append_cache_bust_query(url: str, version: str | int | None = None) -> str:
    """Attach or replace a `?v=<timestamp>` cache-busting query parameter before any URL fragment."""
    raw = str(url or "").strip()
    if not raw:
        return raw
    stamp = str(version).strip() if version is not None and str(version).strip() else str(int(time.time() * 1000))
    parts = urlsplit(raw)
    path = parts.path or "/"
    q_items = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "v"]
    q_items.append(("v", stamp))
    return urlunsplit((parts.scheme, parts.netloc, path, urlencode(q_items), parts.fragment))


def _resolve_project_cache_bust(project_dir: Path, explicit_version: str | int | None = None) -> str:
    """Return explicit cache-bust token, `exportVersion` from `hyperframes.json`, or current ms timestamp."""
    if explicit_version is not None and str(explicit_version).strip():
        return str(explicit_version).strip()
    hf_json_path = project_dir / "hyperframes.json"
    if hf_json_path.is_file():
        try:
            data = json.loads(hf_json_path.read_text(encoding="utf-8"))
            ev = str(data.get("exportVersion") or "").strip()
            if ev:
                return ev
        except Exception:
            pass
    return str(int(time.time() * 1000))


def _sanitize_strobe_style(value: Any) -> str:
    raw = str(value or "none").strip().lower()
    if raw in STROBE_STYLES:
        return raw
    if raw in ("auto", "edl_strobe_bursts", "edl_only"):
        return "edl_strobe"
    return "none"


def _sanitize_strobe_intensity(value: Any, default: float = 0.75) -> float:
    if value is None:
        return default
    try:
        val = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(0.0, min(1.0, val)), 3)


def _sanitize_beat_zoom(value: Any, default: float = 1.06) -> float:
    if value is None:
        return default
    try:
        val = float(value)
    except (TypeError, ValueError):
        return default
    return round(max(1.0, min(1.5, val)), 3)


def _format_css_number(value: float, max_decimals: int = 3) -> str:
    txt = f"{float(value):.{max_decimals}f}".rstrip("0").rstrip(".")
    return txt or "0"


def _build_root_vars_css(
    bpm: float | None = None,
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    effect_studio: dict[str, Any] | None = None,
) -> str:
    """Return `:root` CSS custom properties editable in HyperFrames Studio Variables panel."""
    eff_bpm = 120.0
    if bpm is not None:
        try:
            cand = float(bpm)
            if cand > 0.0:
                eff_bpm = cand
        except (TypeError, ValueError):
            pass
    eff_intensity = _sanitize_strobe_intensity(strobe_intensity)
    eff_zoom = _sanitize_beat_zoom(beat_zoom)
    lines = [
        "  :root {",
        f"    --bpm: {_format_css_number(eff_bpm, 2)};",
        f"    --strobe-intensity: {_format_css_number(eff_intensity, 3)};",
        f"    --beat-zoom: {_format_css_number(eff_zoom, 3)};",
    ]
    if effect_studio is not None:
        norm_fx = normalize_effect_studio(effect_studio)
        for key in get_active_effect_studio_keys(norm_fx):
            css_var = EFFECT_STUDIO_CATALOG[key]["css_var"]
            scale_val = round(int(norm_fx["effects"][key]["intensity"]) / 100.0, 3)
            lines.append(f"    {css_var}: {_format_css_number(scale_val, 3)};")
    lines.append("  }")
    return "\n".join(lines) + "\n"


def _resolve_slot_strobe_effect(
    *,
    is_strobe_burst: bool,
    is_strobe_still: bool = False,
    strobe_style: str = "none",
    slot_override: str = "",
) -> str:
    """Map explicit opt-in strobe style (or EDL strobe-burst flag) to a concrete CSS effect key, or '' for none."""
    style = _sanitize_strobe_style(strobe_style)
    if style == "none":
        return ""
    if style in _CONCRETE_STROBE_STYLES:
        return style
    if style == "edl_strobe":
        if not is_strobe_burst:
            return ""
        override = str(slot_override or "").strip().lower()
        if override in _CONCRETE_STROBE_STYLES:
            return override
        return "contrast_strobe"
    return ""


def _normalize_media_type(value: Any, default: str = "video") -> str:
    raw = str(value or "").strip().lower()
    if not raw:
        return default
    if raw in _STILL_MEDIA_TYPES:
        return "image"
    return "video"


def _sanitize_speed(value: Any) -> float:
    if value is None:
        return 1.0
    try:
        spd = float(value)
    except (TypeError, ValueError):
        return 1.0
    if spd <= 0.0:
        return 1.0
    return round(max(0.1, spd), 4)


def _slug_id(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "project")).strip("_")
    return clean or "ai_video_vault"


def _still_css_animation_rules(
    clip_idx: int,
    profile_name: str,
    duration_sec: float,
    subtlety: float = 1.0,
    *,
    has_beat_zoom: bool = False,
) -> tuple[str, str]:
    """Return (css_keyframes_block, inline_animation_style) ONLY for still images when motion != static_breath."""
    if profile_name == "static_breath":
        return "", ""

    kfs = compute_still_keyframes(profile_name, duration_sec, subtlety=subtlety)
    if not kfs:
        return "", ""
    kf_name = f"hfStillMove_{clip_idx}"
    stops: list[str] = []
    for kf in kfs:
        pct = round(float(kf["frac"]) * 100.0, 2)
        sc = float(kf["scale"])
        tx = round(-float(kf["pos_x"]) / max(1.0, sc), 3)
        ty = round(float(kf["pos_y"]) / max(1.0, sc), 3)
        if has_beat_zoom:
            stops.append(f"  {pct}% {{ transform: scale({sc:.4f}) translate({tx:.3f}%, {ty:.3f}%); }}")
        else:
            props = [f"scale: calc({sc:.4f} * var(--hf-weave-overscan, 1));"]
            if abs(tx) > 1e-4 or abs(ty) > 1e-4:
                props.append(f"transform: translate({tx:.3f}%, {ty:.3f}%);")
            stops.append(f"  {pct}% {{ {' '.join(props)} }}")
    css_block = f"@keyframes {kf_name} {{\n" + "\n".join(stops) + "\n}"
    inline_anim = f"animation: {kf_name} {max(0.2, duration_sec):.3f}s ease-in-out forwards;"
    return css_block, inline_anim


def _resolve_clip_source_path(rel_path: str, vault_dir: Path | None = None) -> Path | None:
    """Resolve a clip's relative or absolute local path against `vault_dir` (None for URLs/empty)."""
    raw = (rel_path or "").strip()
    if not raw or raw.startswith(("http://", "https://")):
        return None
    p = Path(raw).expanduser()
    if p.is_absolute():
        return p
    base = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    return base / p


def _format_video_media_fragment(
    src_url: str,
    in_sec: float,
    duration_sec: float,
    speed: float = 1.0,
) -> tuple[str, float, float]:
    """Attach a W3C Media Fragments URI (`#t=in,out`) to a video src, scaled by `speed`."""
    start = round(max(0.0, float(in_sec)), 3)
    dur = max(0.04, float(duration_sec))
    spd = _sanitize_speed(speed)
    end = round(start + dur * spd, 3)
    if not src_url:
        return "", start, end
    base_src = src_url.split("#", 1)[0]
    return f"{base_src}#t={start:.3f},{end:.3f}", start, end


def _format_audio_media_fragment(
    src_url: str,
    start_sec: float,
    end_sec: float,
) -> tuple[str, float, float]:
    """Attach a W3C Media Fragments URI (`#t=start,end`) to an audio src."""
    start = round(max(0.0, float(start_sec)), 3)
    end = round(max(start + 0.1, float(end_sec)), 3)
    if not src_url:
        return "", start, end
    base_src = src_url.split("#", 1)[0]
    return f"{base_src}#t={start:.3f},{end:.3f}", start, end


def _lookup_assets_by_ids(conn: Any, file_ids: set[str]) -> dict[str, dict[str, Any]]:
    """Fetch media_assets rows for `file_ids` read-only via `db.py` (honoring mocked `db.fetch_assets`)."""
    clean_ids = {str(fid).strip() for fid in file_ids if str(fid or "").strip()}
    if not clean_ids:
        return {}
    if getattr(db.fetch_assets, "__module__", "") != db.__name__:
        return {
            str(a.get("file_id") or ""): dict(a)
            for a in (db.fetch_assets(conn) or [])
            if str(a.get("file_id") or "") in clean_ids
        }
    if hasattr(conn, "execute"):
        ordered_ids = sorted(clean_ids)
        placeholders = ",".join("?" for _ in ordered_ids)
        rows = db._run_with_io_retry(
            conn,
            lambda cn: cn.execute(
                f"SELECT * FROM media_assets WHERE file_id IN ({placeholders})",
                ordered_ids,
            ).fetchall(),
        )
        return {str(r["file_id"]): dict(r) for r in rows if r["file_id"]}
    return {
        str(a.get("file_id") or ""): dict(a)
        for a in (db.fetch_assets(conn) or [])
        if str(a.get("file_id") or "") in clean_ids
    }


def _enrich_timeline_from_db(
    raw_slots: list[dict[str, Any]],
    raw_v3_flashes: list[dict[str, Any]],
    *,
    timeline_dict: dict[str, Any] | None = None,
    explicit_bpm: float | None = None,
    explicit_audio: str = "",
    vault_dir: Path,
    conn: Any = None,
    db_path: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], float | None, str, float | None]:
    """Resolve missing slot/v3_flash rel_path & media_type from media_assets and missing bpm/audio from music_tracks."""
    slots_out = [dict(item) for item in raw_slots]
    flashes_out = [dict(vf) for vf in raw_v3_flashes]

    needed_asset_ids: set[str] = set()
    for item in slots_out:
        if item.get("is_gap_placeholder"):
            continue
        if "v1_file_id" in item:
            fid = str(item.get("v1_file_id") or "").strip()
            has_path = bool(str(item.get("v1_rel_path") or item.get("v1_abs_path") or "").strip())
            has_type = bool(str(item.get("v1_media_type") or "").strip())
            has_name = bool(str(item.get("v1_filename") or "").strip())
            if fid and (not has_path or not has_type or not has_name):
                needed_asset_ids.add(fid)
        else:
            fid = str(item.get("file_id") or "").strip()
            has_path = bool(str(item.get("rel_path") or item.get("abs_path") or "").strip())
            has_type = bool(str(item.get("media_type") or "").strip())
            has_name = bool(str(item.get("filename") or "").strip())
            if fid and (not has_path or not has_type or not has_name):
                needed_asset_ids.add(fid)

    for vf in flashes_out:
        fid = str(vf.get("file_id") or vf.get("v1_file_id") or "").strip()
        if fid and not str(vf.get("file_id") or "").strip():
            vf["file_id"] = fid
        has_path = bool(str(vf.get("rel_path") or vf.get("abs_path") or "").strip())
        has_type = bool(str(vf.get("media_type") or "").strip())
        has_name = bool(str(vf.get("filename") or "").strip())
        if fid and (not has_path or not has_type or not has_name):
            needed_asset_ids.add(fid)

    resolved_bpm: float | None = None
    for cand_bpm in (explicit_bpm, (timeline_dict or {}).get("bpm")):
        if cand_bpm is not None:
            try:
                val = float(cand_bpm)
                if val > 0.0:
                    resolved_bpm = round(val, 2)
                    break
            except (TypeError, ValueError):
                pass

    resolved_audio = (explicit_audio or "").strip()
    if not resolved_audio and timeline_dict:
        resolved_audio = str(
            timeline_dict.get("audio_path") or timeline_dict.get("track_abs_path") or ""
        ).strip()

    track_dur: float | None = None
    if timeline_dict and timeline_dict.get("track_duration_sec") is not None:
        try:
            td_val = float(timeline_dict["track_duration_sec"])
            if td_val > 0.0:
                track_dur = round(td_val, 4)
        except (TypeError, ValueError):
            pass

    track_id = str((timeline_dict or {}).get("track_id") or "").strip()
    track_filename = str((timeline_dict or {}).get("track_filename") or "").strip()
    need_track_lookup = bool(
        (track_id or track_filename or (timeline_dict is not None and resolved_audio))
        and (resolved_bpm is None or not resolved_audio or track_dur is None)
    )

    if needed_asset_ids or need_track_lookup:
        active_conn = conn
        opened_conn = False
        try:
            if active_conn is None:
                if db_path is not None:
                    active_conn = db.get_conn(db_path)
                    opened_conn = True
                else:
                    vault_db = vault_dir / "_catalog" / "catalog.db"
                    if vault_db.is_file():
                        active_conn = db.get_conn(vault_db)
                        opened_conn = True
                    else:
                        active_conn = db.get_conn()
                        opened_conn = True

            if needed_asset_ids and active_conn is not None:
                asset_map = _lookup_assets_by_ids(active_conn, needed_asset_ids)
                for item in slots_out:
                    if item.get("is_gap_placeholder"):
                        continue
                    if "v1_file_id" in item:
                        fid = str(item.get("v1_file_id") or "").strip()
                        asset = asset_map.get(fid)
                        if not asset:
                            continue
                        if not str(item.get("v1_rel_path") or item.get("v1_abs_path") or "").strip():
                            item["v1_rel_path"] = str(asset.get("rel_path") or "")
                        if not str(item.get("v1_media_type") or "").strip():
                            item["v1_media_type"] = str(asset.get("media_type") or "video")
                        if not str(item.get("v1_filename") or "").strip():
                            item["v1_filename"] = str(asset.get("filename") or fid)
                        if (
                            not str(item.get("section_name") or item.get("scene_label") or "").strip()
                            and str(asset.get("scene_label") or "").strip()
                        ):
                            item["scene_label"] = str(asset.get("scene_label") or "")
                    else:
                        fid = str(item.get("file_id") or "").strip()
                        asset = asset_map.get(fid)
                        if not asset:
                            continue
                        if not str(item.get("rel_path") or item.get("abs_path") or "").strip():
                            item["rel_path"] = str(asset.get("rel_path") or "")
                        if not str(item.get("media_type") or "").strip():
                            item["media_type"] = str(asset.get("media_type") or "video")
                        if not str(item.get("filename") or "").strip():
                            item["filename"] = str(asset.get("filename") or fid)
                        if (
                            not str(item.get("scene_label") or "").strip()
                            and str(asset.get("scene_label") or "").strip()
                        ):
                            item["scene_label"] = str(asset.get("scene_label") or "")

                for vf in flashes_out:
                    fid = str(vf.get("file_id") or "").strip()
                    asset = asset_map.get(fid)
                    if not asset:
                        continue
                    if not str(vf.get("rel_path") or vf.get("abs_path") or "").strip():
                        vf["rel_path"] = str(asset.get("rel_path") or "")
                    if not str(vf.get("media_type") or "").strip():
                        vf["media_type"] = str(asset.get("media_type") or "image")
                    if not str(vf.get("filename") or "").strip():
                        vf["filename"] = str(asset.get("filename") or fid)
                    if vf.get("auto_motion_energy") is None and asset.get("auto_motion_energy") is not None:
                        vf["auto_motion_energy"] = asset.get("auto_motion_energy")
                    if vf.get("motion_energy") is None and asset.get("motion_energy") is not None:
                        vf["motion_energy"] = asset.get("motion_energy")

            if need_track_lookup and active_conn is not None:
                track_row: dict[str, Any] | None = None
                if track_id:
                    track_row = db.get_music_track(active_conn, track_id)
                if track_row is None and (track_filename or resolved_audio):
                    for tr in db.list_music_tracks(active_conn) or []:
                        if track_filename and str(tr.get("filename") or "") == track_filename:
                            track_row = tr
                            break
                        if resolved_audio and str(tr.get("abs_path") or "") == resolved_audio:
                            track_row = tr
                            break
                if track_row:
                    if resolved_bpm is None and track_row.get("bpm") is not None:
                        try:
                            b_val = float(track_row["bpm"])
                            if b_val > 0.0:
                                resolved_bpm = round(b_val, 2)
                        except (TypeError, ValueError):
                            pass
                    if not resolved_audio and str(track_row.get("abs_path") or "").strip():
                        resolved_audio = str(track_row["abs_path"]).strip()
                    if track_dur is None and track_row.get("duration_sec") is not None:
                        try:
                            td_val = float(track_row["duration_sec"])
                            if td_val > 0.0:
                                track_dur = round(td_val, 4)
                        except (TypeError, ValueError):
                            pass
        except Exception:
            pass
        finally:
            if opened_conn and active_conn is not None:
                try:
                    active_conn.close()
                except Exception:
                    pass

    if resolved_bpm is None:
        for vf in flashes_out:
            if vf.get("bpm") is not None:
                try:
                    b_val = float(vf["bpm"])
                    if b_val > 0.0:
                        resolved_bpm = round(b_val, 2)
                        break
                except (TypeError, ValueError):
                    pass

    return slots_out, flashes_out, resolved_bpm, resolved_audio, track_dur


def _normalize_clip_entries(
    clips: list[dict[str, Any]],
    scenes: list[dict[str, Any]] | None = None,
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
    media_src_map: dict[str, str] | None = None,
    vault_dir: Path | None = None,
    strobe_style: str = "none",
) -> list[dict[str, Any]]:
    scene_color_map = {str(s.get("name") or ""): str(s.get("color") or "#22d3ee") for s in (scenes or [])}
    out: list[dict[str, Any]] = []
    cursor_sec = 0.0

    for idx, item in enumerate(clips):
        if "v1_file_id" in item:
            fid = str(item.get("v1_file_id") or f"clip_{idx}")
            fname = str(item.get("v1_filename") or fid)
            mtype = _normalize_media_type(
                item.get("v1_media_type") or item.get("media_type"),
                default="video",
            )
            rel_path = str(item.get("v1_rel_path") or item.get("v1_abs_path") or "")
            scene_lbl = str(item.get("section_name") or item.get("scene_label") or "Hoofdscène")
            raw_slot_dur = item.get("duration_sec")
            if raw_slot_dur is None and item.get("start_sec") is not None and item.get("end_sec") is not None:
                raw_slot_dur = max(0.0, float(item["end_sec"]) - float(item["start_sec"]))
            dur = max(0.04, float(raw_slot_dur or still_sec))
            raw_in = item.get("v1_in_sec") if item.get("v1_in_sec") is not None else item.get("in_sec")
            in_sec = max(0.0, float(raw_in or 0.0))
            raw_speed = item.get("v1_speed") if item.get("v1_speed") is not None else item.get("speed")
            speed = _sanitize_speed(raw_speed) if mtype != "image" else 1.0
            still_prof = str(still_motion_override or item.get("v1_still_motion") or "drift_push_in")
            subtlety = float(item.get("v1_still_subtlety") or 1.0)
            slot_idx_val = int(item["slot_idx"]) if item.get("slot_idx") is not None else idx
        else:
            fid = str(item.get("file_id") or f"clip_{idx}")
            fname = str(item.get("filename") or fid)
            mtype = _normalize_media_type(item.get("media_type"), default="video")
            rel_path = str(item.get("rel_path") or item.get("abs_path") or "")
            scene_lbl = str(item.get("scene_label") or "Hoofdscène")
            raw_dur = float(item.get("duration_sec") or 0.0)
            if mtype == "image":
                dur = max(0.2, float(still_sec))
            elif clip_sec is not None and clip_sec > 0:
                dur = min(float(clip_sec), max(0.4, raw_dur)) if raw_dur > 0 else float(clip_sec)
            else:
                dur = max(0.5, raw_dur) if raw_dur > 0 else 2.5
            raw_in = item.get("in_sec") if item.get("in_sec") is not None else item.get("best_in_sec")
            in_sec = max(0.0, float(raw_in or 0.0))
            speed = _sanitize_speed(item.get("speed")) if mtype != "image" else 1.0
            raw_sp = str(item.get("still_motion_preset") or "auto")
            still_prof = str(
                still_motion_override
                or (raw_sp if raw_sp in STILL_MOTION_PROFILES else "drift_push_in")
            )
            subtlety = 1.0
            slot_idx_val = int(item["slot_idx"]) if item.get("slot_idx") is not None else idx

        is_gap = bool(item.get("is_gap_placeholder", False))
        gap_action = str(item.get("gap_action") or "").strip()
        gap_prompt = str(item.get("gap_prompt") or "").strip()
        gap_after_beat_idx = int(item.get("gap_after_beat_idx") or 0)
        if is_gap:
            mtype = "gap_placeholder"

        mapped_src = (media_src_map or {}).get(fid)
        is_remote_src = bool(
            (mapped_src and str(mapped_src).startswith(("http://", "https://")))
            or rel_path.startswith(("http://", "https://"))
        )
        resolved_path = None if is_gap else _resolve_clip_source_path(rel_path, vault_dir=vault_dir)
        source_exists = bool(resolved_path is not None and resolved_path.is_file())
        if is_gap:
            src_url = ""
            source_missing = False
            missing_reason = ""
        elif mapped_src:
            src_url = str(mapped_src)
            source_missing = False
            missing_reason = ""
        elif is_remote_src:
            src_url = rel_path
            source_missing = False
            missing_reason = ""
        elif source_exists:
            src_url = rel_path
            source_missing = False
            missing_reason = ""
        else:
            src_url = ""
            source_missing = True
            missing_reason = (
                "Bronbestand niet gevonden op schijf"
                if rel_path
                else "Geen bronpad (rel_path) opgegeven"
            )

        start_sec = round(cursor_sec, 4)
        dur = round(dur, 4)
        in_sec_r = round(in_sec, 3)
        out_sec_r = round(in_sec_r + dur * speed, 3)
        cursor_sec = round(cursor_sec + dur, 4)

        is_strobe_burst = bool(item.get("is_strobe_burst", False))
        is_strobe_still = bool(item.get("is_strobe_still", False))
        strobe_effect = _resolve_slot_strobe_effect(
            is_strobe_burst=is_strobe_burst,
            is_strobe_still=is_strobe_still,
            strobe_style=strobe_style,
            slot_override=str(item.get("strobe_style") or ""),
        )
        transition_in = str(item.get("transition_in") or "cut").strip().lower()
        transition_dur = 0.0
        if transition_in == "dissolve":
            raw_td = item.get("transition_dur")
            try:
                td_val = float(raw_td) if raw_td is not None else 0.5
            except (TypeError, ValueError):
                td_val = 0.5
            if td_val <= 0.0:
                td_val = 0.5
            transition_dur = round(min(dur, max(0.05, td_val)), 3)

        out.append(
            {
                "index": idx,
                "slot_idx": slot_idx_val,
                "file_id": fid,
                "filename": fname,
                "media_type": mtype,
                "rel_path": rel_path,
                "source_path": str(resolved_path) if resolved_path is not None else "",
                "source_missing": source_missing,
                "missing_reason": missing_reason,
                "src": src_url,
                "start_sec": start_sec,
                "duration_sec": dur,
                "in_sec": in_sec_r,
                "out_sec": out_sec_r,
                "speed": speed,
                "scene_label": scene_lbl or "Hoofdscène",
                "scene_color": scene_color_map.get(scene_lbl, "#22d3ee"),
                "still_motion": still_prof if mtype == "image" else "",
                "subtlety": subtlety,
                "is_strobe_burst": is_strobe_burst,
                "is_strobe_still": is_strobe_still,
                "strobe_effect": strobe_effect,
                "transition_in": transition_in,
                "transition_dur": transition_dur,
                "is_gap_placeholder": is_gap,
                "gap_action": gap_action,
                "gap_prompt": gap_prompt,
                "gap_after_beat_idx": gap_after_beat_idx,
            }
        )
    return out


def _normalize_v3_flashes(
    v3_flashes: list[dict[str, Any]] | None,
    *,
    timeline_origin_sec: float = 0.0,
    media_src_map: dict[str, str] | None = None,
    vault_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Normalize Director V3 beat-flash overlays into composition-relative timed entries."""
    out: list[dict[str, Any]] = []
    origin = max(0.0, float(timeline_origin_sec or 0.0))
    for idx, vf in enumerate(v3_flashes or []):
        fid = str(vf.get("file_id") or f"v3_flash_{idx}")
        fname = str(vf.get("filename") or fid)
        mtype = _normalize_media_type(vf.get("media_type"), default="image")
        rel_path = str(vf.get("rel_path") or vf.get("abs_path") or "")
        raw_start = float(vf.get("start_sec") or 0.0)
        rel_start = (raw_start - origin) if (origin > 0.0 and raw_start >= origin - 0.05) else raw_start
        start_sec = round(max(0.0, rel_start), 4)
        dur = round(max(0.04, float(vf.get("duration_sec") or 0.125)), 4)
        in_sec_r = round(max(0.0, float(vf.get("in_sec") or 0.0)), 3)
        speed = _sanitize_speed(vf.get("speed")) if mtype != "image" else 1.0
        out_sec_r = round(in_sec_r + dur * speed, 3)

        mapped_src = (media_src_map or {}).get(fid)
        is_remote_src = bool(
            (mapped_src and str(mapped_src).startswith(("http://", "https://")))
            or rel_path.startswith(("http://", "https://"))
        )
        resolved_path = _resolve_clip_source_path(rel_path, vault_dir=vault_dir)
        source_exists = bool(resolved_path is not None and resolved_path.is_file())
        if mapped_src:
            src_url = str(mapped_src)
            source_missing = False
            missing_reason = ""
        elif is_remote_src:
            src_url = rel_path
            source_missing = False
            missing_reason = ""
        elif source_exists:
            src_url = rel_path
            source_missing = False
            missing_reason = ""
        else:
            src_url = ""
            source_missing = True
            missing_reason = (
                "Bronbestand niet gevonden op schijf"
                if rel_path
                else "Geen bronpad (rel_path) opgegeven"
            )

        out.append(
            {
                "index": idx,
                "slot_idx": int(vf["slot_idx"]) if vf.get("slot_idx") is not None else idx,
                "file_id": fid,
                "filename": fname,
                "media_type": mtype,
                "rel_path": rel_path,
                "source_path": str(resolved_path) if resolved_path is not None else "",
                "source_missing": source_missing,
                "missing_reason": missing_reason,
                "src": src_url,
                "start_sec": start_sec,
                "duration_sec": dur,
                "in_sec": in_sec_r,
                "out_sec": out_sec_r,
                "speed": speed,
                "track": "v3",
            }
        )
    return out


def _collect_missing_entries(entries: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """Extract structured missing-source info and human-readable warnings from normalized entries."""
    missing: list[dict[str, Any]] = []
    warnings: list[str] = []
    for item in entries:
        if not item.get("source_missing"):
            continue
        expected = str(item.get("source_path") or item.get("rel_path") or "")
        reason = str(item.get("missing_reason") or "Bronbestand ontbreekt")
        missing.append(
            {
                "index": int(item["index"]),
                "file_id": str(item["file_id"]),
                "filename": str(item["filename"]),
                "rel_path": str(item.get("rel_path") or ""),
                "expected_path": expected,
                "reason": reason,
            }
        )
        warnings.append(
            f"Clip #{int(item['index']) + 1} ({item['filename']}): {reason}"
            + (f" ({expected})" if expected else "")
        )
    return missing, warnings


MAX_CLIPS_PER_SUBCOMPOSITION = 3
MAX_V3_FLASHES_PER_EXPORT = 30
PREVIEW_STAGE_WIDTH = 1280
PREVIEW_STAGE_HEIGHT = 720
FULL_RES_STAGE_WIDTH = 1920
FULL_RES_STAGE_HEIGHT = 1080


def _group_consecutive_scenes(
    entries: list[dict[str, Any]],
    max_clips_per_subcomposition: int = MAX_CLIPS_PER_SUBCOMPOSITION,
) -> list[dict[str, Any]]:
    """Group consecutive clips by scene and split scenes exceeding `max_clips_per_subcomposition` into numbered parts."""
    raw_groups: list[dict[str, Any]] = []
    for clip in entries:
        lbl = str(clip.get("scene_label") or "Hoofdscène")
        if not raw_groups or raw_groups[-1]["label"] != lbl:
            raw_groups.append(
                {
                    "label": lbl,
                    "color": clip.get("scene_color") or "#22d3ee",
                    "clips": [clip],
                }
            )
        else:
            raw_groups[-1]["clips"].append(clip)

    limit = max(1, int(max_clips_per_subcomposition))
    chunked: list[dict[str, Any]] = []
    for scene_idx, grp in enumerate(raw_groups, start=1):
        grp_clips = grp["clips"]
        if len(grp_clips) <= limit:
            chunked.append(
                {
                    "scene_index": scene_idx,
                    "part_index": None,
                    "part_count": 1,
                    "label": grp["label"],
                    "color": grp["color"],
                    "clips": grp_clips,
                }
            )
        else:
            part_count = (len(grp_clips) + limit - 1) // limit
            for part_idx, start_i in enumerate(range(0, len(grp_clips), limit), start=1):
                chunked.append(
                    {
                        "scene_index": scene_idx,
                        "part_index": part_idx,
                        "part_count": part_count,
                        "label": grp["label"],
                        "color": grp["color"],
                        "clips": grp_clips[start_i : start_i + limit],
                    }
                )
    return chunked


_SHARED_MEDIA_CSS = (
    "  .clip {\n"
    "    position: absolute;\n"
    "    inset: 0;\n"
    "    width: 100%;\n"
    "    height: 100%;\n"
    "    overflow: hidden;\n"
    "    z-index: 1;\n"
    "    will-change: transform, opacity;\n"
    "    backface-visibility: hidden;\n"
    "  }\n"
    "  .hf-media,\n"
    "  video.clip,\n"
    "  img.clip {\n"
    "    width: 100%;\n"
    "    height: 100%;\n"
    "    object-fit: cover;\n"
    "    display: block;\n"
    "    transform-origin: center center;\n"
    "  }\n"
    "  .hf-v3-flash {\n"
    "    z-index: 20;\n"
    "    pointer-events: none;\n"
    "  }\n"
    "  .hf-dissolve-in {\n"
    "    z-index: 2;\n"
    "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both;\n"
    "  }\n"
    "  .hf-global-overlay {\n"
    "    position: absolute;\n"
    "    inset: 0;\n"
    "    width: 100%;\n"
    "    height: 100%;\n"
    "    z-index: 30;\n"
    "    pointer-events: none;\n"
    "  }\n"
    "  .hf-gap-card {\n"
    "    display: flex;\n"
    "    flex-direction: column;\n"
    "    justify-content: center;\n"
    "    align-items: center;\n"
    "    text-align: center;\n"
    "    padding: 6% 8%;\n"
    "    background: radial-gradient(circle at 50% 42%, #1f1638 0%, #0d0b14 68%, #050508 100%);\n"
    "    border: 2px dashed rgba(251, 191, 36, 0.55);\n"
    "    color: #f8fafc;\n"
    "    font-family: system-ui, -apple-system, sans-serif;\n"
    "  }\n"
    "  .hf-gap-badge {\n"
    "    font-size: clamp(14px, 1.8vw, 34px);\n"
    "    font-weight: 800;\n"
    "    letter-spacing: 0.16em;\n"
    "    color: #fbbf24;\n"
    "    margin-bottom: 18px;\n"
    "  }\n"
    "  .hf-gap-title {\n"
    "    font-size: clamp(22px, 3vw, 62px);\n"
    "    font-weight: 700;\n"
    "    line-height: 1.25;\n"
    "    max-width: 82%;\n"
    "    color: #f8fafc;\n"
    "  }\n"
    "  .hf-gap-prompt {\n"
    "    margin-top: 18px;\n"
    "    font-size: clamp(12px, 1.2vw, 24px);\n"
    "    line-height: 1.4;\n"
    "    max-width: 78%;\n"
    "    color: #cbd5e1;\n"
    "  }\n"
    "  @keyframes hfDissolveIn {\n"
    "    0% { opacity: 0; }\n"
    "    100% { opacity: 1; }\n"
    "  }\n"
)

_STROBE_ANIMATION_MAP: dict[str, str] = {
    "contrast_strobe": "hfContrastStrobe calc(60s / var(--bpm)) linear infinite",
    "blackout_strobe": "hfBlackoutStrobe calc(60s / var(--bpm)) linear infinite",
    "invert_flash": "hfInvertFlash calc(60s / var(--bpm)) steps(1, end) infinite",
    "beat_zoom": "hfBeatZoom calc(60s / var(--bpm)) cubic-bezier(0.2, 0.8, 0.2, 1) infinite",
    "hue_pulse": "hfHuePulse calc(60s / var(--bpm)) linear infinite",
}

_STROBE_EFFECT_CSS_MAP: dict[str, str] = {
    "contrast_strobe": (
        "  .hf-strobe-contrast_strobe {\n"
        "    animation: hfContrastStrobe calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  .hf-dissolve-in.hf-strobe-contrast_strobe {\n"
        "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both,\n"
        "      hfContrastStrobe calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfContrastStrobe {\n"
        "    0%, 100% { filter: contrast(1) brightness(1) saturate(1); }\n"
        "    10%, 24% { filter: contrast(calc(1 + var(--strobe-intensity) * 1.15)) brightness(calc(1 + var(--strobe-intensity) * 0.45)) saturate(calc(1 + var(--strobe-intensity) * 0.5)); }\n"
        "    35%, 55% { filter: contrast(1) brightness(1) saturate(1); }\n"
        "    62%, 74% { filter: contrast(calc(1 + var(--strobe-intensity) * 0.75)) brightness(calc(1 + var(--strobe-intensity) * 0.25)) saturate(calc(1 + var(--strobe-intensity) * 0.3)); }\n"
        "  }\n"
    ),
    "blackout_strobe": (
        "  .hf-strobe-blackout_strobe {\n"
        "    animation: hfBlackoutStrobe calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  .hf-dissolve-in.hf-strobe-blackout_strobe {\n"
        "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both,\n"
        "      hfBlackoutStrobe calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfBlackoutStrobe {\n"
        "    0%, 22%, 100% { filter: brightness(1) contrast(1); }\n"
        "    28%, 46% { filter: brightness(calc(1 - var(--strobe-intensity) * 0.92)) contrast(calc(1 + var(--strobe-intensity) * 0.35)); }\n"
        "    54%, 74% { filter: brightness(1) contrast(1); }\n"
        "    80%, 92% { filter: brightness(calc(1 - var(--strobe-intensity) * 0.78)) contrast(calc(1 + var(--strobe-intensity) * 0.2)); }\n"
        "  }\n"
    ),
    "invert_flash": (
        "  .hf-strobe-invert_flash {\n"
        "    animation: hfInvertFlash calc(60s / var(--bpm)) steps(1, end) infinite;\n"
        "  }\n"
        "  .hf-dissolve-in.hf-strobe-invert_flash {\n"
        "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both,\n"
        "      hfInvertFlash calc(60s / var(--bpm)) steps(1, end) infinite;\n"
        "  }\n"
        "  @keyframes hfInvertFlash {\n"
        "    0%, 18% { filter: invert(calc(var(--strobe-intensity) * 0.95)) contrast(calc(1 + var(--strobe-intensity) * 0.45)) brightness(calc(1 + var(--strobe-intensity) * 0.2)); }\n"
        "    20%, 62% { filter: invert(0) contrast(1) brightness(1); }\n"
        "    64%, 76% { filter: invert(calc(var(--strobe-intensity) * 0.65)) contrast(calc(1 + var(--strobe-intensity) * 0.3)) brightness(calc(1 + var(--strobe-intensity) * 0.12)); }\n"
        "    78%, 100% { filter: invert(0) contrast(1) brightness(1); }\n"
        "  }\n"
    ),
    "beat_zoom": (
        "  .hf-strobe-beat_zoom {\n"
        "    animation: hfBeatZoom calc(60s / var(--bpm)) cubic-bezier(0.2, 0.8, 0.2, 1) infinite;\n"
        "  }\n"
        "  .hf-dissolve-in.hf-strobe-beat_zoom {\n"
        "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both,\n"
        "      hfBeatZoom calc(60s / var(--bpm)) cubic-bezier(0.2, 0.8, 0.2, 1) infinite;\n"
        "  }\n"
        "  @keyframes hfBeatZoom {\n"
        "    0% { scale: var(--hf-weave-overscan, 1); filter: brightness(1); }\n"
        "    14% { scale: calc(var(--hf-weave-overscan, 1) * (1 + (var(--beat-zoom) - 1) * var(--strobe-intensity))); filter: brightness(calc(1 + var(--strobe-intensity) * 0.18)); }\n"
        "    45%, 100% { scale: var(--hf-weave-overscan, 1); filter: brightness(1); }\n"
        "  }\n"
    ),
    "hue_pulse": (
        "  .hf-strobe-hue_pulse {\n"
        "    animation: hfHuePulse calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  .hf-dissolve-in.hf-strobe-hue_pulse {\n"
        "    animation: hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both,\n"
        "      hfHuePulse calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfHuePulse {\n"
        "    0%, 100% { filter: hue-rotate(0deg) saturate(1); }\n"
        "    25% { filter: hue-rotate(calc(90deg * var(--strobe-intensity))) saturate(calc(1 + var(--strobe-intensity) * 0.65)); }\n"
        "    50% { filter: hue-rotate(calc(180deg * var(--strobe-intensity))) saturate(calc(1 + var(--strobe-intensity) * 0.85)); }\n"
        "    75% { filter: hue-rotate(calc(270deg * var(--strobe-intensity))) saturate(calc(1 + var(--strobe-intensity) * 0.5)); }\n"
        "  }\n"
    ),
}


def _build_strobe_effects_css(active_effects: set[str]) -> str:
    """Return CSS rules/keyframes strictly for the concrete strobe effects actually used by clips."""
    if not active_effects:
        return ""
    return "".join(
        _STROBE_EFFECT_CSS_MAP[key]
        for key in STROBE_STYLES
        if key in active_effects and key in _STROBE_EFFECT_CSS_MAP
    )


def _build_film_grain_png_data_uri(size: int = 64) -> str:
    """Build a compact deterministic 8-bit grayscale noise PNG data URI (avoids live SVG feTurbulence)."""
    side = max(16, int(size))
    rng = random.Random(35035)
    rows: list[bytes] = []
    for _ in range(side):
        row_pixels = bytes(
            max(0, min(255, int(round(128.0 + rng.gauss(0.0, 58.0)))))
            for _ in range(side)
        )
        rows.append(b"\x00" + row_pixels)
    raw = b"".join(rows)

    def _png_chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", side, side, 8, 0, 0, 0, 0)
    idat = zlib.compress(raw, 9)
    png_bytes = b"".join(
        [
            b"\x89PNG\r\n\x1a\n",
            _png_chunk(b"IHDR", ihdr),
            _png_chunk(b"IDAT", idat),
            _png_chunk(b"IEND", b""),
        ]
    )
    b64 = base64.b64encode(png_bytes).decode("ascii")
    return f"data:image/png;base64,{b64}"


_FILM_GRAIN_PNG_URI = _build_film_grain_png_data_uri(64)

_EFFECT_STUDIO_ANIMATION_MAP: dict[str, str] = {
    "beat_zoom": "hfFxBeatZoom calc(60s / var(--bpm)) cubic-bezier(0.2, 0.8, 0.2, 1) infinite",
    "gate_weave": "hfFxGateWeave 0.36s steps(2, end) infinite",
    "contrast_strobe": "hfFxContrastStrobe calc(60s / var(--bpm)) linear infinite",
    "blackout_shutter": "hfFxBlackoutShutter calc(60s / var(--bpm)) linear infinite",
    "invert_flash": "hfFxInvertFlash calc(60s / var(--bpm)) steps(1, end) infinite",
    "hue_drift": "hfFxHueDrift calc(240s / var(--bpm)) linear infinite",
}

_EFFECT_STUDIO_CSS_MAP: dict[str, str] = {
    "beat_zoom": (
        "  .hf-fx-beat_zoom {\n"
        "    will-change: scale;\n"
        "    animation: hfFxBeatZoom calc(60s / var(--bpm)) cubic-bezier(0.2, 0.8, 0.2, 1) infinite;\n"
        "  }\n"
        "  @keyframes hfFxBeatZoom {\n"
        "    0% { scale: var(--hf-weave-overscan, 1); }\n"
        "    14% { scale: calc(var(--hf-weave-overscan, 1) * (1 + var(--fx-zoom, 0) * 0.22)); }\n"
        "    34% { scale: calc(var(--hf-weave-overscan, 1) * (1 + var(--fx-zoom, 0) * 0.05)); }\n"
        "    52%, 100% { scale: var(--hf-weave-overscan, 1); }\n"
        "  }\n"
    ),
    "gate_weave": (
        "  .hf-fx-gate_weave {\n"
        "    --hf-weave-overscan: 1.025;\n"
        "    scale: var(--hf-weave-overscan, 1);\n"
        "    will-change: translate, rotate;\n"
        "    animation: hfFxGateWeave 0.36s steps(2, end) infinite;\n"
        "  }\n"
        "  @keyframes hfFxGateWeave {\n"
        "    0% { translate: calc(var(--fx-weave, 0) * -12px) calc(var(--fx-weave, 0) * 9px); rotate: calc(var(--fx-weave, 0) * -0.18deg); }\n"
        "    17% { translate: calc(var(--fx-weave, 0) * 10px) calc(var(--fx-weave, 0) * -11px); rotate: calc(var(--fx-weave, 0) * 0.16deg); }\n"
        "    34% { translate: calc(var(--fx-weave, 0) * -14px) calc(var(--fx-weave, 0) * -8px); rotate: calc(var(--fx-weave, 0) * 0.12deg); }\n"
        "    50% { translate: calc(var(--fx-weave, 0) * 13px) calc(var(--fx-weave, 0) * 10px); rotate: calc(var(--fx-weave, 0) * -0.18deg); }\n"
        "    67% { translate: calc(var(--fx-weave, 0) * -9px) calc(var(--fx-weave, 0) * 12px); rotate: calc(var(--fx-weave, 0) * 0.15deg); }\n"
        "    84% { translate: calc(var(--fx-weave, 0) * 11px) calc(var(--fx-weave, 0) * -10px); rotate: calc(var(--fx-weave, 0) * -0.14deg); }\n"
        "    100% { translate: calc(var(--fx-weave, 0) * -12px) calc(var(--fx-weave, 0) * 9px); rotate: calc(var(--fx-weave, 0) * -0.18deg); }\n"
        "  }\n"
    ),
    "contrast_strobe": (
        "  .hf-fx-contrast_strobe {\n"
        "    will-change: filter;\n"
        "    animation: hfFxContrastStrobe calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfFxContrastStrobe {\n"
        "    0%, 100% { filter: contrast(1) brightness(1) saturate(1); }\n"
        "    10%, 24% { filter: contrast(calc(1 + var(--fx-strobe, 0) * 1.15)) brightness(calc(1 + var(--fx-strobe, 0) * 0.5)) saturate(calc(1 + var(--fx-strobe, 0) * 0.45)); }\n"
        "    35%, 55% { filter: contrast(1) brightness(1) saturate(1); }\n"
        "    62%, 74% { filter: contrast(calc(1 + var(--fx-strobe, 0) * 0.72)) brightness(calc(1 + var(--fx-strobe, 0) * 0.28)) saturate(calc(1 + var(--fx-strobe, 0) * 0.25)); }\n"
        "  }\n"
    ),
    "blackout_shutter": (
        "  .hf-fx-blackout_shutter {\n"
        "    will-change: filter;\n"
        "    animation: hfFxBlackoutShutter calc(60s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfFxBlackoutShutter {\n"
        "    0%, 20%, 100% { filter: brightness(1) contrast(1); }\n"
        "    24%, 44% { filter: brightness(calc(1 - var(--fx-blackout, 0) * 0.98)) contrast(calc(1 + var(--fx-blackout, 0) * 0.4)); }\n"
        "    50%, 72% { filter: brightness(1) contrast(1); }\n"
        "    76%, 90% { filter: brightness(calc(1 - var(--fx-blackout, 0) * 0.86)) contrast(calc(1 + var(--fx-blackout, 0) * 0.25)); }\n"
        "  }\n"
    ),
    "invert_flash": (
        "  .hf-fx-invert_flash {\n"
        "    will-change: filter;\n"
        "    animation: hfFxInvertFlash calc(60s / var(--bpm)) steps(1, end) infinite;\n"
        "  }\n"
        "  @keyframes hfFxInvertFlash {\n"
        "    0%, 18% { filter: invert(calc(var(--fx-invert, 0) * 0.95)) contrast(calc(1 + var(--fx-invert, 0) * 0.45)); }\n"
        "    20%, 62% { filter: invert(0) contrast(1); }\n"
        "    64%, 76% { filter: invert(calc(var(--fx-invert, 0) * 0.65)) contrast(calc(1 + var(--fx-invert, 0) * 0.28)); }\n"
        "    78%, 100% { filter: invert(0) contrast(1); }\n"
        "  }\n"
    ),
    "hue_drift": (
        "  .hf-fx-hue_drift {\n"
        "    will-change: filter;\n"
        "    animation: hfFxHueDrift calc(240s / var(--bpm)) linear infinite;\n"
        "  }\n"
        "  @keyframes hfFxHueDrift {\n"
        "    0%, 100% { filter: hue-rotate(0deg) saturate(calc(1 + var(--fx-hue, 0) * 0.35)); }\n"
        "    25% { filter: hue-rotate(calc(90deg * var(--fx-hue, 0))) saturate(calc(1 + var(--fx-hue, 0) * 0.75)); }\n"
        "    50% { filter: hue-rotate(calc(180deg * var(--fx-hue, 0))) saturate(calc(1 + var(--fx-hue, 0) * 0.95)); }\n"
        "    75% { filter: hue-rotate(calc(270deg * var(--fx-hue, 0))) saturate(calc(1 + var(--fx-hue, 0) * 0.6)); }\n"
        "  }\n"
    ),
    "film_grain": (
        "  .hf-overlay-film_grain {\n"
        "    position: absolute;\n"
        "    inset: -96px;\n"
        "    width: auto;\n"
        "    height: auto;\n"
        "    z-index: 30;\n"
        "    pointer-events: none;\n"
        f"    background-image: url(\"{_FILM_GRAIN_PNG_URI}\");\n"
        "    background-size: 128px 128px;\n"
        "    background-repeat: repeat;\n"
        "    mix-blend-mode: overlay;\n"
        "    opacity: calc(var(--fx-grain, 0) * 0.72);\n"
        "    will-change: transform;\n"
        "    backface-visibility: hidden;\n"
        "    animation: hfFxFilmGrain 0.16s steps(2, end) infinite;\n"
        "  }\n"
        "  @keyframes hfFxFilmGrain {\n"
        "    0% { transform: translate3d(0px, 0px, 0); }\n"
        "    20% { transform: translate3d(-48px, 32px, 0); }\n"
        "    40% { transform: translate3d(36px, -54px, 0); }\n"
        "    60% { transform: translate3d(-60px, -28px, 0); }\n"
        "    80% { transform: translate3d(52px, 44px, 0); }\n"
        "    100% { transform: translate3d(0px, 0px, 0); }\n"
        "  }\n"
    ),
    "vignette_halation": (
        "  .hf-overlay-vignette_halation {\n"
        "    position: absolute;\n"
        "    inset: 0;\n"
        "    z-index: 30;\n"
        "    pointer-events: none;\n"
        "    background-image:\n"
        "      radial-gradient(ellipse 92% 48% at 50% 50%, rgba(255, 132, 68, 0.28) 0%, rgba(255, 68, 38, 0.14) 46%, rgba(0, 0, 0, 0) 76%),\n"
        "      radial-gradient(ellipse 106% 86% at 50% 50%, rgba(0, 0, 0, 0) 34%, rgba(0, 0, 0, 0.54) 70%, rgba(0, 0, 0, 0.96) 100%);\n"
        "    opacity: calc(var(--fx-vignette, 0) * 0.96);\n"
        "    will-change: opacity;\n"
        "    backface-visibility: hidden;\n"
        "  }\n"
    ),
    "chromatic_vhs": (
        "  .hf-overlay-chromatic_vhs {\n"
        "    position: absolute;\n"
        "    inset: -24px;\n"
        "    width: auto;\n"
        "    height: auto;\n"
        "    z-index: 30;\n"
        "    pointer-events: none;\n"
        "    background-image:\n"
        "      repeating-linear-gradient(0deg, rgba(0, 0, 0, 0.56) 0px, rgba(0, 0, 0, 0.56) 3px, rgba(255, 255, 255, 0.06) 3px, transparent 4px, transparent 8px),\n"
        "      linear-gradient(90deg, rgba(255, 0, 80, 0.34) 0%, rgba(255, 0, 80, 0.09) 4%, transparent 11%, transparent 89%, rgba(0, 228, 255, 0.09) 96%, rgba(0, 228, 255, 0.36) 100%);\n"
        "    opacity: calc(var(--fx-vhs, 0) * 0.9);\n"
        "    will-change: transform;\n"
        "    backface-visibility: hidden;\n"
        "    animation: hfFxVhsScan 1.1s steps(4, end) infinite;\n"
        "  }\n"
        "  @keyframes hfFxVhsScan {\n"
        "    0% { transform: translate3d(calc(var(--fx-vhs, 0) * -4px), 0px, 0); }\n"
        "    25% { transform: translate3d(calc(var(--fx-vhs, 0) * 3px), 2px, 0); }\n"
        "    50% { transform: translate3d(calc(var(--fx-vhs, 0) * -3px), 4px, 0); }\n"
        "    75% { transform: translate3d(calc(var(--fx-vhs, 0) * 5px), 6px, 0); }\n"
        "    100% { transform: translate3d(calc(var(--fx-vhs, 0) * -4px), 8px, 0); }\n"
        "  }\n"
    ),
}


def _build_effect_studio_css(active_fx_keys: set[str] | list[str]) -> str:
    """Return CSS rules/keyframes strictly for active Effect Studio layers."""
    if not active_fx_keys:
        return ""
    key_set = set(active_fx_keys)
    return "".join(
        _EFFECT_STUDIO_CSS_MAP[key]
        for key in EFFECT_STUDIO_CATALOG
        if key in key_set and key in _EFFECT_STUDIO_CSS_MAP
    )


def _resolve_slot_effect_layers(
    effect_studio: dict[str, Any] | None,
    *,
    is_strobe_burst: bool = False,
    track_index: int = 0,
) -> tuple[list[str], list[str]]:
    """Return `(transform_keys, filter_keys)` applied directly on a clip element via independent CSS properties."""
    if effect_studio is None or int(track_index) >= 1:
        return [], []
    norm_fx = normalize_effect_studio(effect_studio)
    active = set(get_active_effect_studio_keys(norm_fx))
    if not active:
        return [], []
    bpm_only_burst = norm_fx.get("bpm_scope") == "strobe_burst_only"

    def _applies(key: str) -> bool:
        if key not in active:
            return False
        if EFFECT_STUDIO_CATALOG[key]["category"] == "bpm" and bpm_only_burst:
            return bool(is_strobe_burst)
        return True

    transform_keys = [k for k in _TRANSFORM_EFFECT_KEYS if _applies(k)]
    filter_keys = [k for k in _FILTER_EFFECT_KEYS if _applies(k)]
    return transform_keys, filter_keys


def _build_global_overlay_html(effect_studio: dict[str, Any] | None) -> tuple[list[str], set[str]]:
    """Build global `pointer-events: none` film overlay divs for `index.html`."""
    if effect_studio is None:
        return [], set()
    active = set(get_active_effect_studio_keys(effect_studio))
    overlay_keys = [k for k in _OVERLAY_EFFECT_KEYS if k in active]
    lines = [
        f'    <div id="hf-overlay-{escape(key)}" class="hf-global-overlay hf-overlay-{escape(key)}" '
        f'data-fx-overlay="{escape(key)}" aria-hidden="true"></div>'
        for key in overlay_keys
    ]
    return lines, set(overlay_keys)


def _render_clip_elements(
    group_clips: list[dict[str, Any]],
    time_offset_sec: float = 0.0,
    *,
    id_prefix: str = "clip",
    track_index: int = 0,
    extra_class: str = "",
    strobe_style: str = "none",
    used_effects_out: set[str] | None = None,
    effect_studio: dict[str, Any] | None = None,
    used_studio_effects_out: set[str] | None = None,
) -> tuple[list[str], list[str]]:
    """Render deterministic clip HTML tags + still-motion CSS keyframes shared by scene, V3 & root compositions."""
    css_keyframes: list[str] = []
    clip_tags: list[str] = []
    base_media_style = "width:100%;height:100%;object-fit:cover;display:block;transform-origin:center center;"
    base_extra_cls = [c for c in extra_class.strip().split() if c]
    eff_style = _sanitize_strobe_style(strobe_style)
    has_active_studio = bool(get_active_effect_studio_keys(effect_studio)) if effect_studio is not None else False

    for item in group_clips:
        idx = int(item["index"])
        local_start = round(max(0.0, float(item["start_sec"]) - float(time_offset_sec)), 4)
        dur = round(max(0.04, float(item["duration_sec"])), 4)
        src_url = str(item.get("src") or "")
        fname = str(item["filename"])
        fid = str(item["file_id"])
        mtype = _normalize_media_type(item.get("media_type"), default="video")
        in_sec = float(item.get("in_sec") or 0.0)
        speed = _sanitize_speed(item.get("speed")) if mtype != "image" else 1.0
        elem_id = f"{id_prefix}_{idx}"

        is_strobe_burst = bool(item.get("is_strobe_burst", False))
        is_strobe_still = bool(item.get("is_strobe_still", False))
        fx_transform_keys, fx_filter_keys = _resolve_slot_effect_layers(
            effect_studio,
            is_strobe_burst=is_strobe_burst,
            track_index=int(track_index),
        )
        slot_studio_keys = [*fx_transform_keys, *fx_filter_keys]
        if used_studio_effects_out is not None and slot_studio_keys:
            used_studio_effects_out.update(slot_studio_keys)

        # Legacy single strobe_style only applies when Effect Studio is not actively driving clip effects
        if has_active_studio or eff_style == "none":
            strobe_effect = ""
        elif int(track_index) >= 1:
            cand_eff = str(item.get("strobe_effect") or "").strip().lower()
            strobe_effect = cand_eff if cand_eff in _CONCRETE_STROBE_STYLES else ""
        elif "strobe_effect" in item:
            cand_eff = str(item.get("strobe_effect") or "").strip().lower()
            strobe_effect = cand_eff if cand_eff in _CONCRETE_STROBE_STYLES else ""
        else:
            strobe_effect = _resolve_slot_strobe_effect(
                is_strobe_burst=is_strobe_burst,
                is_strobe_still=is_strobe_still,
                strobe_style=eff_style,
                slot_override=str(item.get("strobe_style") or ""),
            )
        transition_in = str(item.get("transition_in") or "cut").strip().lower()
        transition_dur = float(item.get("transition_dur") or 0.0)
        is_dissolve = transition_in == "dissolve" and transition_dur > 0.0

        item_classes = list(base_extra_cls)
        effect_attrs: list[str] = []
        inline_style_parts: list[str] = []
        anim_specs: list[str] = []
        if is_dissolve:
            item_classes.append("hf-dissolve-in")
            effect_attrs.append(f'data-transition-in="dissolve" data-transition-dur="{transition_dur:.3f}"')
            inline_style_parts.append(f"--hf-dissolve-dur:{transition_dur:.3f}s;")
            anim_specs.append("hfDissolveIn var(--hf-dissolve-dur, 0.500s) ease-in-out both")
        if strobe_effect in _CONCRETE_STROBE_STYLES:
            if used_effects_out is not None:
                used_effects_out.add(strobe_effect)
            item_classes.extend(["hf-strobe", f"hf-strobe-{strobe_effect}"])
            effect_attrs.append(f'data-strobe-style="{escape(strobe_effect)}"')
            if is_strobe_burst:
                effect_attrs.append('data-strobe-burst="true"')
            if is_strobe_still:
                effect_attrs.append('data-strobe-still="true"')
            if strobe_effect in _STROBE_ANIMATION_MAP:
                anim_specs.append(_STROBE_ANIMATION_MAP[strobe_effect])
        if slot_studio_keys:
            for fx_key in slot_studio_keys:
                item_classes.append(f"hf-fx-{fx_key}")
                if fx_key in _EFFECT_STUDIO_ANIMATION_MAP:
                    anim_specs.append(_EFFECT_STUDIO_ANIMATION_MAP[fx_key])
            effect_attrs.append(f'data-fx-layers="{escape(",".join(slot_studio_keys))}"')
            if is_strobe_burst:
                effect_attrs.append('data-strobe-burst="true"')

        cls_suffix = (" " + " ".join(item_classes)) if item_classes else ""
        extra_attr_str = (" " + " ".join(effect_attrs)) if effect_attrs else ""
        inline_prefix_str = "".join(inline_style_parts)

        if item.get("is_gap_placeholder"):
            gap_action_txt = str(item.get("gap_action") or fname or "Ontbrekend shot").strip()
            gap_prompt_txt = str(item.get("gap_prompt") or "").strip()
            gap_style_parts = [inline_prefix_str] if inline_prefix_str else []
            if len(anim_specs) > 1:
                gap_style_parts.append(f"animation:{', '.join(anim_specs)};")
            gap_style_str = "".join(gap_style_parts)
            gap_style_attr = f' style="{escape(gap_style_str)}"' if gap_style_str else ""
            prompt_html = (
                f'<div class="hf-gap-prompt">{escape(gap_prompt_txt[:220])}</div>'
                if gap_prompt_txt
                else ""
            )
            clip_tags.append(
                f'    <div id="{elem_id}" class="clip hf-gap-card{cls_suffix}" data-file-id="{escape(fid)}" '
                f'data-gap-placeholder="true" data-gap-action="{escape(gap_action_txt)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="{int(track_index)}"{extra_attr_str}{gap_style_attr}>'
                f'<div class="hf-gap-badge">ONTBREKEND SHOT</div>'
                f'<div class="hf-gap-title">{escape(gap_action_txt)}</div>'
                f'{prompt_html}'
                f'</div>'
            )
            continue

        if item.get("source_missing") or not src_url:
            expected = str(item.get("source_path") or item.get("rel_path") or "")
            missing_style_parts = [inline_prefix_str] if inline_prefix_str else []
            if len(anim_specs) > 1:
                missing_style_parts.append(f"animation:{', '.join(anim_specs)};")
            missing_style_str = "".join(missing_style_parts)
            missing_style_attr = f' style="{escape(missing_style_str)}"' if missing_style_str else ""
            clip_tags.append(
                f'    <div id="{elem_id}" class="clip hf-missing-media{cls_suffix}" data-file-id="{escape(fid)}" '
                f'data-missing-source="true" data-expected-path="{escape(expected)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="{int(track_index)}"{extra_attr_str}{missing_style_attr}></div>'
            )
            continue

        if mtype == "image":
            still_prof = str(item.get("still_motion") or ("static_breath" if track_index >= 1 else "drift_push_in"))
            if still_prof not in STILL_MOTION_PROFILES:
                still_prof = "drift_push_in"
            has_beat_zoom = ("beat_zoom" in fx_transform_keys) or (strobe_effect == "beat_zoom")
            kf_css, anim_style = _still_css_animation_rules(
                idx,
                still_prof,
                dur,
                subtlety=float(item.get("subtlety") or 1.0),
                has_beat_zoom=has_beat_zoom,
            )
            if kf_css:
                css_keyframes.append(kf_css)
            still_anim_spec = ""
            if anim_style.startswith("animation:") and anim_style.endswith(";"):
                still_anim_spec = anim_style[len("animation:") : -1].strip()
                if still_anim_spec:
                    anim_specs.append(still_anim_spec)
            style_parts = [inline_prefix_str, base_media_style]
            if still_anim_spec or len(anim_specs) > 1:
                style_parts.append(f"animation:{', '.join(anim_specs)};")
            elif anim_style and not still_anim_spec:
                style_parts.append(anim_style)
            img_style = "".join(style_parts)
            clip_tags.append(
                f'    <img id="{elem_id}" class="clip hf-media hf-still-media{cls_suffix}" '
                f'src="{escape(src_url)}" alt="{escape(fname)}" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="{int(track_index)}"{extra_attr_str} '
                f'style="{escape(img_style)}" />'
            )
        else:
            # Video clips play clean (no Ken Burns CSS) with Media Fragment `#t=in,out` (scaled by speed) + trim/speed attrs
            video_src, trim_in, trim_out = _format_video_media_fragment(src_url, in_sec, dur, speed=speed)
            speed_attrs = f'data-speed="{speed:.3f}"'
            if abs(speed - 1.0) > 1e-4:
                speed_attrs += (
                    f' data-playback-rate="{speed:.3f}"'
                    f' onloadedmetadata="this.playbackRate={speed:.3f}"'
                )
            style_parts = [inline_prefix_str, base_media_style]
            if len(anim_specs) > 1:
                style_parts.append(f"animation:{', '.join(anim_specs)};")
            video_style = "".join(style_parts)
            clip_tags.append(
                f'    <video id="{elem_id}" class="clip hf-media hf-video-media{cls_suffix}" '
                f'src="{escape(video_src)}" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="{int(track_index)}" '
                f'data-media-start="{trim_in:.3f}" data-in-sec="{trim_in:.3f}" data-out-sec="{trim_out:.3f}" '
                f'{speed_attrs}{extra_attr_str} muted playsinline preload="metadata" '
                f'style="{escape(video_style)}"></video>'
            )

    return clip_tags, css_keyframes


def _render_scene_subcomposition_html(
    scene_id: str,
    group_clips: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    bpm: float | None = None,
    strobe_style: str = "none",
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    effect_studio: dict[str, Any] | None = None,
) -> tuple[str, float, float]:
    """Build deterministic @heygen/hyperframes scene template (`compositions/<file>.html`)."""
    scene_start = float(group_clips[0]["start_sec"]) if group_clips else 0.0
    last_c = group_clips[-1] if group_clips else {"start_sec": 0.0, "duration_sec": 0.5}
    scene_dur = round(max(0.1, (float(last_c["start_sec"]) + float(last_c["duration_sec"])) - scene_start), 4)

    norm_fx = normalize_effect_studio(effect_studio) if effect_studio is not None else None
    root_vars_css = _build_root_vars_css(
        bpm=bpm,
        strobe_intensity=strobe_intensity,
        beat_zoom=beat_zoom,
        effect_studio=norm_fx,
    )
    used_effects: set[str] = set()
    used_studio_effects: set[str] = set()
    clip_tags, css_keyframes = _render_clip_elements(
        group_clips,
        time_offset_sec=scene_start,
        strobe_style=strobe_style,
        used_effects_out=used_effects,
        effect_studio=norm_fx,
        used_studio_effects_out=used_studio_effects,
    )
    overlay_lines, overlay_keys = _build_global_overlay_html(norm_fx)
    if overlay_lines:
        clip_tags.extend(overlay_lines)
        used_studio_effects.update(overlay_keys)
    strobe_css = _build_strobe_effects_css(used_effects)
    studio_fx_css = _build_effect_studio_css(used_studio_effects)
    kf_block = ("\n" + "\n".join(css_keyframes) + "\n") if css_keyframes else ""
    clips_block = "\n".join(clip_tags)
    tmpl = (
        "<template>\n"
        "<style>\n"
        f"{root_vars_css}"
        "  #root {\n"
        "    position: relative;\n"
        "    width: 100%;\n"
        "    height: 100%;\n"
        "    background: #000000;\n"
        "    overflow: hidden;\n"
        "  }\n"
        f"{_SHARED_MEDIA_CSS}"
        f"{strobe_css}"
        f"{studio_fx_css}"
        f"{kf_block}"
        "</style>\n"
        f'<div id="root" data-composition-id="{escape(scene_id)}" data-start="0" '
        f'data-duration="{scene_dur:.4f}" data-width="{int(width)}" data-height="{int(height)}">\n'
        f"{clips_block}\n"
        "</div>\n"
        "</template>\n"
    )
    return tmpl, scene_start, scene_dur


def _group_v3_flashes(
    flash_entries: list[dict[str, Any]],
    *,
    max_flashes_per_subcomposition: int = MAX_CLIPS_PER_SUBCOMPOSITION,
) -> list[dict[str, Any]]:
    """Split V3 flashes into small chronological chunks (max 3 per subcomposition file)."""
    if not flash_entries:
        return []
    limit = max(1, int(max_flashes_per_subcomposition))
    ordered = sorted(flash_entries, key=lambda item: (float(item.get("start_sec") or 0.0), int(item.get("index") or 0)))
    chunks = [ordered[i : i + limit] for i in range(0, len(ordered), limit)]
    total_parts = len(chunks)
    return [
        {
            "id": f"v3_flashes_part{part_idx}",
            "part_index": part_idx,
            "part_count": total_parts,
            "flashes": chunk,
        }
        for part_idx, chunk in enumerate(chunks, start=1)
    ]


def _render_v3_flash_subcomposition_html(
    part_id: str,
    group_flashes: list[dict[str, Any]],
    width: int,
    height: int,
    *,
    bpm: float | None = None,
    strobe_style: str = "none",
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    effect_studio: dict[str, Any] | None = None,
) -> tuple[str, float, float]:
    """Build transparent V3 flash overlay subcomposition (`compositions/v3_flashes_part*.html`)."""
    part_start = min(float(f["start_sec"]) for f in group_flashes) if group_flashes else 0.0
    part_end = (
        max(float(f["start_sec"]) + float(f["duration_sec"]) for f in group_flashes)
        if group_flashes
        else part_start + 0.1
    )
    part_dur = round(max(0.1, part_end - part_start), 4)

    norm_fx = normalize_effect_studio(effect_studio) if effect_studio is not None else None
    root_vars_css = _build_root_vars_css(
        bpm=bpm,
        strobe_intensity=strobe_intensity,
        beat_zoom=beat_zoom,
        effect_studio=norm_fx,
    )
    used_effects: set[str] = set()
    used_studio_effects: set[str] = set()
    clip_tags, css_keyframes = _render_clip_elements(
        group_flashes,
        time_offset_sec=part_start,
        id_prefix="v3_flash",
        track_index=1,
        extra_class="hf-v3-flash",
        strobe_style=strobe_style,
        used_effects_out=used_effects,
        effect_studio=norm_fx,
        used_studio_effects_out=used_studio_effects,
    )
    strobe_css = _build_strobe_effects_css(used_effects)
    studio_fx_css = _build_effect_studio_css(used_studio_effects)
    kf_block = ("\n" + "\n".join(css_keyframes) + "\n") if css_keyframes else ""
    clips_block = "\n".join(clip_tags)
    tmpl = (
        "<template>\n"
        "<style>\n"
        f"{root_vars_css}"
        "  #root {\n"
        "    position: relative;\n"
        "    width: 100%;\n"
        "    height: 100%;\n"
        "    background: transparent;\n"
        "    overflow: hidden;\n"
        "    pointer-events: none;\n"
        "  }\n"
        f"{_SHARED_MEDIA_CSS}"
        f"{strobe_css}"
        f"{studio_fx_css}"
        f"{kf_block}"
        "</style>\n"
        f'<div id="root" data-composition-id="{escape(part_id)}" data-start="0" '
        f'data-duration="{part_dur:.4f}" data-width="{int(width)}" data-height="{int(height)}">\n'
        f"{clips_block}\n"
        "</div>\n"
        "</template>\n"
    )
    return tmpl, part_start, part_dur


def build_hyperframes_composition_html(
    clips: list[dict[str, Any]],
    scenes: list[dict[str, Any]] | None = None,
    project_name: str = "AI_Video_Vault",
    width: int = 1920,
    height: int = 1080,
    fps: int = 24,
    audio_rel_path: str = "",
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
    media_src_map: dict[str, str] | None = None,
    subcompositions: list[dict[str, Any]] | None = None,
    vault_dir: Path | None = None,
    normalized_entries: list[dict[str, Any]] | None = None,
    audio_path: str | Path = "",
    audio_start_sec: float = 0.0,
    audio_duration_sec: float | None = None,
    audio_end_sec: float | None = None,
    track_duration_sec: float | None = None,
    v3_flashes: list[dict[str, Any]] | None = None,
    normalized_v3_flashes: list[dict[str, Any]] | None = None,
    v3_subcompositions: list[dict[str, Any]] | None = None,
    bpm: float | None = None,
    timeline_origin_sec: float = 0.0,
    strobe_style: str = "none",
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    export_version: str = "",
    exported_at: str = "",
    effect_studio: dict[str, Any] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build deterministic @heygen/hyperframes root composition HTML (zero wall-clock APIs)."""
    comp_id = _slug_id(project_name)
    eff_strobe_style = _sanitize_strobe_style(strobe_style)
    eff_strobe_intensity = _sanitize_strobe_intensity(strobe_intensity)
    eff_beat_zoom = _sanitize_beat_zoom(beat_zoom)
    norm_fx = normalize_effect_studio(effect_studio) if effect_studio is not None else None
    active_fx_keys = get_active_effect_studio_keys(norm_fx) if norm_fx is not None else []
    entries = (
        normalized_entries
        if normalized_entries is not None
        else _normalize_clip_entries(
            clips,
            scenes=scenes,
            clip_sec=clip_sec,
            still_sec=still_sec,
            still_motion_override=still_motion_override,
            media_src_map=media_src_map,
            vault_dir=vault_dir,
            strobe_style=eff_strobe_style,
        )
    )
    flash_entries = (
        normalized_v3_flashes
        if normalized_v3_flashes is not None
        else _normalize_v3_flashes(
            v3_flashes,
            timeline_origin_sec=timeline_origin_sec,
            media_src_map=media_src_map,
            vault_dir=vault_dir,
        )
    )
    total_dur = round(
        max(0.1, sum(float(c["duration_sec"]) for c in entries) if entries else 0.1),
        4,
    )

    mount_lines: list[str] = []
    css_keyframes: list[str] = []
    used_effects: set[str] = set()
    used_studio_effects: set[str] = set()
    if subcompositions:
        for sc in subcompositions:
            mount_lines.append(
                f'    <div id="mount_{escape(str(sc["id"]))}" class="clip" '
                f'data-composition-id="{escape(str(sc["id"]))}" '
                f'data-composition-src="{escape(str(sc["src"]))}" '
                f'data-start="{float(sc["start_sec"]):.4f}" '
                f'data-duration="{float(sc["duration_sec"]):.4f}" '
                f'data-track-index="0" '
                f'data-width="{int(width)}" data-height="{int(height)}"></div>'
            )
    else:
        mount_lines, css_keyframes = _render_clip_elements(
            entries,
            time_offset_sec=0.0,
            strobe_style=eff_strobe_style,
            used_effects_out=used_effects,
            effect_studio=norm_fx,
            used_studio_effects_out=used_studio_effects,
        )

    if v3_subcompositions:
        for v3_sc in v3_subcompositions:
            mount_lines.append(
                f'    <div id="mount_{escape(str(v3_sc["id"]))}" class="clip hf-v3-flash" '
                f'data-composition-id="{escape(str(v3_sc["id"]))}" '
                f'data-composition-src="{escape(str(v3_sc["src"]))}" '
                f'data-start="{float(v3_sc["start_sec"]):.4f}" '
                f'data-duration="{float(v3_sc["duration_sec"]):.4f}" '
                f'data-track-index="1" '
                f'data-width="{int(width)}" data-height="{int(height)}"></div>'
            )
    elif flash_entries:
        v3_tags, v3_kfs = _render_clip_elements(
            flash_entries,
            time_offset_sec=0.0,
            id_prefix="v3_flash",
            track_index=1,
            extra_class="hf-v3-flash",
            strobe_style=eff_strobe_style,
            used_effects_out=used_effects,
            effect_studio=norm_fx,
            used_studio_effects_out=used_studio_effects,
        )
        mount_lines.extend(v3_tags)
        css_keyframes.extend(v3_kfs)

    if not subcompositions:
        overlay_lines, overlay_keys = _build_global_overlay_html(norm_fx)
        if overlay_lines:
            mount_lines.extend(overlay_lines)
            used_studio_effects.update(overlay_keys)

    audio_src_base = str(audio_rel_path or audio_path or "").strip()
    audio_start = round(max(0.0, float(audio_start_sec or 0.0)), 4)
    if audio_end_sec is not None:
        audio_end = round(max(audio_start + 0.1, float(audio_end_sec)), 4)
        audio_dur = round(
            max(0.1, float(audio_duration_sec) if audio_duration_sec is not None else (audio_end - audio_start)),
            4,
        )
    else:
        audio_dur = round(
            max(0.1, float(audio_duration_sec) if audio_duration_sec is not None else total_dur),
            4,
        )
        audio_end = round(audio_start + audio_dur, 4)

    is_partial_audio = False
    if audio_src_base:
        if audio_start > 0.0:
            is_partial_audio = True
        elif audio_end_sec is not None:
            if track_duration_sec is None or audio_end < float(track_duration_sec) - 0.05:
                is_partial_audio = True
        elif audio_duration_sec is not None and track_duration_sec is not None:
            if audio_dur < float(track_duration_sec) - 0.05:
                is_partial_audio = True

    audio_tag_src = audio_src_base
    audio_line = ""
    if audio_src_base:
        media_trim_attrs = ""
        if is_partial_audio:
            audio_tag_src, a_in, a_out = _format_audio_media_fragment(audio_src_base, audio_start, audio_end)
            media_trim_attrs = (
                f' data-media-start="{a_in:.3f}" data-in-sec="{a_in:.3f}" data-out-sec="{a_out:.3f}"'
            )
        audio_line = (
            f'    <audio src="{escape(audio_tag_src)}" id="master-audio" class="hf-audio-media" '
            f'data-start="0.0000" data-hf-media-start-basis="local" '
            f'data-duration="{audio_dur:.4f}" data-track-index="2"{media_trim_attrs} preload="auto"></audio>\n'
        )

    has_retimed_video = any(
        c.get("media_type") != "image" and abs(float(c.get("speed") or 1.0) - 1.0) > 1e-4
        for c in (*entries, *flash_entries)
    )
    speed_script = ""
    if has_retimed_video:
        speed_script = (
            "<script>\n"
            "(function () {\n"
            "  function applyPlaybackRate(el) {\n"
            "    if (!el || el.tagName !== 'VIDEO') return;\n"
            "    var spd = parseFloat(el.getAttribute('data-speed') || '1');\n"
            "    if (isFinite(spd) && spd > 0 && Math.abs(el.playbackRate - spd) > 0.0005) {\n"
            "      el.playbackRate = spd;\n"
            "    }\n"
            "  }\n"
            "  document.addEventListener('DOMContentLoaded', function () {\n"
            "    document.querySelectorAll('video[data-speed]').forEach(applyPlaybackRate);\n"
            "  });\n"
            "  document.addEventListener('loadedmetadata', function (ev) {\n"
            "    applyPlaybackRate(ev.target);\n"
            "  }, true);\n"
            "})();\n"
            "</script>\n"
        )

    bpm_val: float | None = None
    if bpm is not None:
        try:
            bv = float(bpm)
            if bv > 0.0:
                bpm_val = round(bv, 2)
        except (TypeError, ValueError):
            bpm_val = None
    bpm_attr = f'\n       data-bpm="{bpm_val:.2f}"' if bpm_val is not None else ""
    strobe_attr = f'\n       data-strobe-style="{escape(eff_strobe_style)}"'
    fx_attr = (
        f'\n       data-active-effects="{escape(",".join(active_fx_keys))}"'
        if active_fx_keys
        else ""
    )
    ver_attr = f'\n       data-export-version="{escape(str(export_version))}"' if export_version else ""
    root_vars_css = _build_root_vars_css(
        bpm=bpm_val,
        strobe_intensity=eff_strobe_intensity,
        beat_zoom=eff_beat_zoom,
        effect_studio=norm_fx,
    )
    strobe_css = _build_strobe_effects_css(used_effects)
    studio_fx_css = _build_effect_studio_css(used_studio_effects)

    kf_block = ("\n" + "\n".join(css_keyframes) + "\n") if css_keyframes else ""
    mounts_block = "\n".join(mount_lines)
    root_html = f"""<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{escape(project_name)} — HyperFrames</title>
<style>
{root_vars_css}  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    width: 100%;
    height: 100%;
    background: #0a0a0a;
    overflow: hidden;
  }}
  #root {{
    position: relative;
    width: {int(width)}px;
    height: {int(height)}px;
    background: #000000;
    overflow: hidden;
  }}
{_SHARED_MEDIA_CSS}{strobe_css}{studio_fx_css}{kf_block}</style>
</head>
<body>
  <div id="root"
       data-composition-id="root"
       data-no-timeline
       data-project="{escape(comp_id)}"
       data-start="0"
       data-duration="{total_dur:.4f}"
       data-width="{int(width)}"
       data-height="{int(height)}"
       data-fps="{int(fps)}"{bpm_attr}{strobe_attr}{fx_attr}{ver_attr}>
{mounts_block}
{audio_line}  </div>
{speed_script}</body>
</html>
"""
    missing_files, warnings = _collect_missing_entries(entries)
    if flash_entries:
        missing_v3, v3_warnings = _collect_missing_entries(flash_entries)
        for m in missing_v3:
            m["track"] = "v3"
        missing_files.extend(missing_v3)
        warnings.extend(f"V3 Flash: {w}" for w in v3_warnings)

    manifest: dict[str, Any] = {
        "schema": "hyperframes-composition-v2",
        "composition_id": "root",
        "project_name": project_name,
        "export_version": str(export_version or ""),
        "exported_at": str(exported_at or ""),
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "bpm": bpm_val,
        "strobe_style": eff_strobe_style,
        "strobe_intensity": eff_strobe_intensity,
        "beat_zoom": eff_beat_zoom,
        "effect_studio": norm_fx if norm_fx is not None else default_effect_studio_config(),
        "active_effects": active_fx_keys,
        "total_duration_sec": total_dur,
        "audio_src": audio_src_base,
        "audio_media_src": audio_tag_src if audio_src_base else "",
        "audio_start_sec": audio_start if audio_src_base else 0.0,
        "audio_end_sec": audio_end if audio_src_base else 0.0,
        "audio_duration_sec": audio_dur if audio_src_base else 0.0,
        "clips": entries,
        "v3_flashes": flash_entries,
        "missing_files": missing_files,
        "warnings": warnings,
    }
    return root_html, manifest


def _cleanup_export_dirs(
    assets_dir: Path,
    comps_dir: Path,
    project_dir: Path | None = None,
) -> None:
    """Remove stale compositions, generated/audio assets, and hidden `.hyperframes/` cache before re-export."""
    base_dir = project_dir if project_dir is not None else assets_dir.parent
    hf_cache_dir = base_dir / ".hyperframes"
    if hf_cache_dir.is_symlink() or hf_cache_dir.is_file():
        try:
            hf_cache_dir.unlink()
        except OSError:
            pass
    elif hf_cache_dir.is_dir():
        shutil.rmtree(hf_cache_dir, ignore_errors=True)

    stale_comps = {
        *comps_dir.glob("*.html"),
        *comps_dir.glob("scene_*.html"),
        *comps_dir.glob("v3_flashes_part*.html"),
        *comps_dir.glob("*_part*.html"),
    }
    for old_comp in stale_comps:
        try:
            old_comp.unlink()
        except OSError:
            pass

    generated_asset_re = re.compile(r"^\d{3}_.+_[0-9a-f]{6}(?:\.[^.]+)?$")
    for entry in list(assets_dir.iterdir()):
        if entry.is_symlink() or entry.name.startswith("audio_master.") or generated_asset_re.match(entry.name):
            try:
                entry.unlink()
            except OSError:
                pass


def _link_or_copy_asset(src_path: Path, dest_path: Path) -> None:
    """Replace `dest_path` with an up-to-date relative symlink to `src_path` (copy fallback)."""
    if dest_path.is_symlink() or dest_path.exists():
        dest_path.unlink()
    try:
        rel_target = os.path.relpath(src_path, start=dest_path.parent)
        os.symlink(rel_target, dest_path)
    except Exception:
        shutil.copy2(str(src_path), str(dest_path))


def _validate_export_target_dir(target_dir: Path, vault_dir: Path) -> None:
    """Refuse exporting/cleaning into `_catalog/`, the Vault root, or any of their parent directories."""
    resolved = target_dir.expanduser().resolve()
    code_dir = Path(__file__).resolve().parent
    catalog_dir = config.CATALOG_DIR.resolve()
    cfg_vault_dir = config.VAULT_DIR.resolve()
    v_dir = vault_dir.expanduser().resolve()
    v_catalog_dir = (v_dir / "_catalog").resolve()
    forbidden = {
        code_dir,
        code_dir.parent,
        catalog_dir,
        cfg_vault_dir,
        v_dir,
        v_catalog_dir,
    }
    if (
        resolved in forbidden
        or resolved.name == "_catalog"
        or resolved in catalog_dir.parents
        or resolved in code_dir.parents
        or catalog_dir in resolved.parents
        or v_catalog_dir in resolved.parents
        or code_dir in resolved.parents
    ):
        raise ValueError(
            f"Ongeldige HyperFrames exportmap '{resolved}': exporteren of opschonen in '_catalog/' "
            f"of de Vault-root is niet toegestaan. Gebruik bijv. '{config.EXPORTS_DIR / (config.HYPERFRAMES_STUDIO_PREFIX + '<timestamp>')}'."
        )


def _cleanup_stale_hyperframes_studio_dirs(
    exports_dir: Path,
    keep_dir: Path,
    vault_dir: Path,
) -> list[str]:
    """Safely remove older `hf_studio_*` folders and legacy `hyperframes_studio` inside `exports_dir`."""
    removed: list[str] = []
    resolved_exports = exports_dir.expanduser().resolve()
    resolved_keep = keep_dir.expanduser().resolve()
    if not resolved_exports.is_dir():
        return removed

    _validate_export_target_dir(resolved_exports, vault_dir)

    prefix = getattr(config, "HYPERFRAMES_STUDIO_PREFIX", "hf_studio_")
    legacy_name = getattr(config, "HYPERFRAMES_STUDIO_DIR", resolved_exports / "hyperframes_studio").name

    for entry in list(resolved_exports.iterdir()):
        name = entry.name
        if not (name == legacy_name or name.startswith(prefix)):
            continue
        try:
            if entry.parent.resolve() != resolved_exports:
                continue
            resolved_entry = entry.resolve()
        except OSError:
            continue
        if resolved_entry == resolved_keep:
            continue
        try:
            _validate_export_target_dir(resolved_entry, vault_dir)
        except ValueError:
            continue
        try:
            if entry.is_symlink() or entry.is_file():
                entry.unlink()
                removed.append(str(entry))
            elif entry.is_dir():
                shutil.rmtree(entry, ignore_errors=True)
                if not entry.exists():
                    removed.append(str(entry))
        except OSError:
            pass
    return removed


def _extract_flash_energy(vf: dict[str, Any]) -> float:
    """Return numeric energy score for a V3 flash entry for ranking."""
    for key in (
        "energy",
        "peak_energy",
        "beat_energy",
        "percussive_energy",
        "percussive",
        "intensity",
        "score",
        "auto_motion_energy",
        "motion_energy",
    ):
        val = vf.get(key)
        if val is not None:
            try:
                num = float(val)
                if num == num:
                    return num
            except (TypeError, ValueError):
                continue
    return 0.0


def _cap_v3_flashes(
    flashes: list[dict[str, Any]],
    *,
    max_flashes: int | None = MAX_V3_FLASHES_PER_EXPORT,
) -> list[dict[str, Any]]:
    """Cap V3 flashes to the `max_flashes` highest-energy flashes, spread evenly across ties."""
    if max_flashes is None or len(flashes) <= int(max_flashes):
        return list(flashes)
    limit = int(max_flashes)
    if limit <= 0:
        return []

    indexed = [
        (idx, _extract_flash_energy(vf), float(vf.get("start_sec") or 0.0), vf)
        for idx, vf in enumerate(flashes)
    ]
    by_energy_desc = sorted(indexed, key=lambda item: (-item[1], item[2], item[0]))
    cutoff_energy = by_energy_desc[limit - 1][1]

    strict_above = [item for item in by_energy_desc if item[1] > cutoff_energy]
    tied_bucket = sorted(
        (item for item in indexed if item[1] == cutoff_energy),
        key=lambda item: (item[2], item[0]),
    )
    need_from_tie = limit - len(strict_above)
    if need_from_tie >= len(tied_bucket):
        chosen_ties = tied_bucket
    elif need_from_tie == 1:
        chosen_ties = [tied_bucket[len(tied_bucket) // 2]]
    else:
        step = (len(tied_bucket) - 1) / float(need_from_tie - 1)
        chosen_ties = [tied_bucket[int(round(i * step))] for i in range(need_from_tie)]

    selected = sorted([*strict_above, *chosen_ties], key=lambda item: (item[2], item[0]))
    return [item[3] for item in selected]


def _resolve_export_stage_resolution(
    width: int | None,
    height: int | None,
    *,
    render_full_res: bool = False,
) -> tuple[int, int]:
    """Resolve stage resolution: 1280x720 cap for smooth Studio preview, full-res when `render_full_res=True`."""
    if render_full_res:
        eff_w = int(width) if width is not None else FULL_RES_STAGE_WIDTH
        eff_h = int(height) if height is not None else FULL_RES_STAGE_HEIGHT
        return max(2, eff_w), max(2, eff_h)

    if width is None and height is None:
        return PREVIEW_STAGE_WIDTH, PREVIEW_STAGE_HEIGHT

    req_w = max(2, int(width) if width is not None else PREVIEW_STAGE_WIDTH)
    req_h = max(2, int(height) if height is not None else PREVIEW_STAGE_HEIGHT)
    box_w, box_h = (
        (PREVIEW_STAGE_WIDTH, PREVIEW_STAGE_HEIGHT)
        if req_w >= req_h
        else (PREVIEW_STAGE_HEIGHT, PREVIEW_STAGE_WIDTH)
    )
    scale = min(1.0, box_w / float(req_w), box_h / float(req_h))
    if scale >= 1.0:
        return req_w, req_h
    scaled_w = max(2, int(round((req_w * scale) / 2.0)) * 2)
    scaled_h = max(2, int(round((req_h * scale) / 2.0)) * 2)
    return scaled_w, scaled_h


def export_hyperframes_project(
    clips: list[dict[str, Any]] | dict[str, Any] | None = None,
    out_dir: Path | None = None,
    vault_dir: Path | None = None,
    scenes: list[dict[str, Any]] | None = None,
    project_name: str = "AI_Video_Vault",
    width: int | None = None,
    height: int | None = None,
    fps: int | None = None,
    audio_src_path: Path | str | None = None,
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
    audio_path: Path | str | None = None,
    audio_start_sec: float | None = None,
    audio_duration_sec: float | None = None,
    timeline: dict[str, Any] | None = None,
    audio_end_sec: float | None = None,
    bpm: float | None = None,
    conn: Any = None,
    db_path: Path | None = None,
    strobe_style: str = "none",
    strobe_intensity: float = 0.75,
    beat_zoom: float = 1.06,
    effect_studio: dict[str, Any] | None = None,
    *,
    render_full_res: bool = False,
    max_v3_flashes: int | None = MAX_V3_FLASHES_PER_EXPORT,
) -> dict[str, Any]:
    """Export clips or a full Director timeline + audio as a @heygen/hyperframes project."""
    exported_at, export_version = _next_export_version()
    eff_width, eff_height = _resolve_export_stage_resolution(
        width,
        height,
        render_full_res=bool(render_full_res),
    )
    eff_strobe_style = _sanitize_strobe_style(strobe_style)
    eff_strobe_intensity = _sanitize_strobe_intensity(strobe_intensity)
    eff_beat_zoom = _sanitize_beat_zoom(beat_zoom)
    norm_fx = normalize_effect_studio(effect_studio) if effect_studio is not None else None
    active_fx_keys = get_active_effect_studio_keys(norm_fx) if norm_fx is not None else []
    timeline_dict: dict[str, Any] | None = None
    if isinstance(clips, TimelineState):
        timeline_dict = clips.to_director_timeline()
        raw_slots = list(timeline_dict.get("slots") or [])
    elif isinstance(timeline, TimelineState):
        timeline_dict = timeline.to_director_timeline()
        raw_slots = list(clips) if isinstance(clips, list) else list(timeline_dict.get("slots") or [])
    elif isinstance(clips, dict):
        timeline_dict = (
            TimelineState.from_dict(clips).to_director_timeline()
            if ("segments" in clips and "slots" not in clips)
            else clips
        )
        raw_slots = list(timeline_dict.get("slots") or [])
    elif isinstance(timeline, dict):
        timeline_dict = (
            TimelineState.from_dict(timeline).to_director_timeline()
            if ("segments" in timeline and "slots" not in timeline)
            else timeline
        )
        raw_slots = list(clips) if clips is not None else list(timeline_dict.get("slots") or [])
    else:
        raw_slots = list(clips or [])
    raw_v3_flashes = list(timeline_dict.get("v3_flashes") or []) if timeline_dict else []

    eff_fps = int(round(float(fps if fps is not None else ((timeline_dict or {}).get("fps") or 24))))
    eff_audio_start = float(
        audio_start_sec
        if audio_start_sec is not None
        else ((timeline_dict or {}).get("audio_start_sec") or 0.0)
    )
    eff_audio_end: float | None = (
        float(audio_end_sec)
        if audio_end_sec is not None
        else (
            float(timeline_dict["audio_end_sec"])
            if (timeline_dict and timeline_dict.get("audio_end_sec") is not None)
            else None
        )
    )

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    exports_base = ((v_dir / "05_exports") if vault_dir is not None else config.EXPORTS_DIR).expanduser().resolve()
    use_auto_timestamped_dir = out_dir is None
    if use_auto_timestamped_dir:
        target_dir = config.build_hyperframes_studio_dir(
            timestamp=export_version,
            exports_dir=exports_base,
        ).expanduser().resolve()
    else:
        target_dir = Path(out_dir).expanduser().resolve()
    _validate_export_target_dir(target_dir, v_dir)
    assets_dir = target_dir / "assets"
    comps_dir = target_dir / "compositions"
    assets_dir.mkdir(parents=True, exist_ok=True)
    comps_dir.mkdir(parents=True, exist_ok=True)

    _cleanup_export_dirs(assets_dir, comps_dir, project_dir=target_dir)

    raw_audio = audio_path if (audio_path is not None and str(audio_path).strip()) else audio_src_path
    raw_audio_str = str(raw_audio).strip() if raw_audio is not None else ""

    enriched_slots, enriched_flashes, resolved_bpm, resolved_audio_str, track_dur = _enrich_timeline_from_db(
        raw_slots,
        raw_v3_flashes,
        timeline_dict=timeline_dict,
        explicit_bpm=bpm,
        explicit_audio=raw_audio_str,
        vault_dir=v_dir,
        conn=conn,
        db_path=db_path,
    )
    enriched_flashes = _cap_v3_flashes(enriched_flashes, max_flashes=max_v3_flashes)

    media_src_map: dict[str, str] = {}
    asset_link_counter = 0

    def _register_asset(fid: str, rel: str) -> None:
        nonlocal asset_link_counter
        if not rel or fid in media_src_map:
            return
        src_p = _resolve_clip_source_path(rel, vault_dir=v_dir)
        if src_p is None or not src_p.is_file():
            return
        asset_link_counter += 1
        safe_stem = _slug_id(src_p.stem)[:40]
        short_h = hashlib.sha1(fid.encode("utf-8")).hexdigest()[:6]
        link_name = f"{asset_link_counter:03d}_{safe_stem}_{short_h}{src_p.suffix.lower()}"
        dest_link = assets_dir / link_name
        _link_or_copy_asset(src_p.resolve(), dest_link)
        media_src_map[fid] = f"assets/{link_name}"

    for idx, item in enumerate(enriched_slots):
        if item.get("is_gap_placeholder"):
            continue
        fid = str(item.get("v1_file_id") or item.get("file_id") or f"clip_{idx}")
        rel = str(item.get("v1_rel_path") or item.get("rel_path") or item.get("v1_abs_path") or item.get("abs_path") or "")
        _register_asset(fid, rel)

    for idx, vf in enumerate(enriched_flashes):
        fid = str(vf.get("file_id") or f"v3_flash_{idx}")
        rel = str(vf.get("rel_path") or vf.get("abs_path") or "")
        _register_asset(fid, rel)

    audio_rel = ""
    audio_missing = False
    extra_warnings: list[str] = []
    if resolved_audio_str:
        a_cand = Path(resolved_audio_str).expanduser()
        if not a_cand.is_absolute() and not a_cand.is_file():
            a_cand = v_dir / a_cand
        if a_cand.is_file():
            a_src = a_cand.resolve()
            a_ext = a_src.suffix.lower() or ".audio"
            a_name = f"audio_master{a_ext}"
            a_dest = assets_dir / a_name
            _link_or_copy_asset(a_src, a_dest)
            audio_rel = f"assets/{a_name}"
        else:
            audio_missing = True
            extra_warnings.append(f"Audiobestand niet gevonden op schijf: {a_cand}")

    entries = _normalize_clip_entries(
        enriched_slots,
        scenes=scenes,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
        media_src_map=media_src_map,
        vault_dir=v_dir,
        strobe_style=eff_strobe_style,
    )
    timeline_origin = eff_audio_start
    if timeline_origin <= 0.0 and enriched_slots and enriched_slots[0].get("start_sec") is not None:
        timeline_origin = max(0.0, float(enriched_slots[0]["start_sec"] or 0.0))
    flash_entries = _normalize_v3_flashes(
        enriched_flashes,
        timeline_origin_sec=timeline_origin,
        media_src_map=media_src_map,
        vault_dir=v_dir,
    )
    scene_groups = _group_consecutive_scenes(entries)
    subcompositions: list[dict[str, Any]] = []
    comp_files: list[str] = []

    for g_idx, grp in enumerate(scene_groups, start=1):
        s_slug = _slug_id(grp["label"]).lower()[:32]
        scene_idx = int(grp.get("scene_index") or g_idx)
        part_idx = grp.get("part_index")
        if part_idx is not None:
            scene_id = f"scene_{scene_idx:02d}_{s_slug}_part{int(part_idx)}"
            part_label = f"{grp['label']} (deel {int(part_idx)}/{int(grp.get('part_count') or 1)})"
        else:
            scene_id = f"scene_{scene_idx:02d}_{s_slug}"
            part_label = grp["label"]
        file_name = f"{scene_id}.html"
        comp_path = comps_dir / file_name
        tmpl_html, s_start, s_dur = _render_scene_subcomposition_html(
            scene_id,
            grp["clips"],
            width=eff_width,
            height=eff_height,
            bpm=resolved_bpm,
            strobe_style=eff_strobe_style,
            strobe_intensity=eff_strobe_intensity,
            beat_zoom=eff_beat_zoom,
            effect_studio=norm_fx,
        )
        comp_path.write_text(tmpl_html, encoding="utf-8")
        comp_files.append(str(comp_path))
        subcompositions.append(
            {
                "id": scene_id,
                "label": part_label,
                "color": grp["color"],
                "src": f"compositions/{file_name}",
                "start_sec": round(s_start, 4),
                "duration_sec": round(s_dur, 4),
                "clip_count": len(grp["clips"]),
                "track_index": 0,
            }
        )

    v3_subcompositions: list[dict[str, Any]] = []
    if len(flash_entries) > MAX_CLIPS_PER_SUBCOMPOSITION:
        v3_groups = _group_v3_flashes(
            flash_entries,
            max_flashes_per_subcomposition=MAX_CLIPS_PER_SUBCOMPOSITION,
        )
        for v3_grp in v3_groups:
            part_id = str(v3_grp["id"])
            file_name = f"{part_id}.html"
            comp_path = comps_dir / file_name
            v3_html, v3_start, v3_dur = _render_v3_flash_subcomposition_html(
                part_id,
                v3_grp["flashes"],
                width=eff_width,
                height=eff_height,
                bpm=resolved_bpm,
                strobe_style=eff_strobe_style,
                strobe_intensity=eff_strobe_intensity,
                beat_zoom=eff_beat_zoom,
                effect_studio=norm_fx,
            )
            comp_path.write_text(v3_html, encoding="utf-8")
            comp_files.append(str(comp_path))
            v3_subcompositions.append(
                {
                    "id": part_id,
                    "label": f"V3 Flashes (deel {int(v3_grp['part_index'])}/{int(v3_grp['part_count'])})",
                    "src": f"compositions/{file_name}",
                    "start_sec": round(v3_start, 4),
                    "duration_sec": round(v3_dur, 4),
                    "clip_count": len(v3_grp["flashes"]),
                    "track_index": 1,
                }
            )

    root_html, manifest = build_hyperframes_composition_html(
        enriched_slots,
        scenes=scenes,
        project_name=project_name,
        width=eff_width,
        height=eff_height,
        fps=eff_fps,
        audio_rel_path=audio_rel,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
        media_src_map=media_src_map,
        subcompositions=subcompositions,
        vault_dir=v_dir,
        normalized_entries=entries,
        audio_start_sec=eff_audio_start,
        audio_duration_sec=audio_duration_sec,
        audio_end_sec=eff_audio_end,
        track_duration_sec=track_dur,
        normalized_v3_flashes=flash_entries,
        v3_subcompositions=v3_subcompositions or None,
        bpm=resolved_bpm,
        timeline_origin_sec=timeline_origin,
        strobe_style=eff_strobe_style,
        strobe_intensity=eff_strobe_intensity,
        beat_zoom=eff_beat_zoom,
        export_version=export_version,
        exported_at=exported_at,
        effect_studio=norm_fx,
    )

    missing_files = list(manifest.get("missing_files") or [])
    missing_v1 = [m for m in missing_files if m.get("track", "v1") != "v3"]
    warnings = [*list(manifest.get("warnings") or []), *extra_warnings]
    manifest["warnings"] = warnings

    error_msg = ""
    if missing_v1 and len(missing_v1) == len(entries):
        error_msg = f"Geen geldige bronbestanden gevonden ({len(missing_v1)} clip(s) ontbreken op schijf)."
    elif missing_files:
        error_msg = f"{len(missing_files)} bronbestand(en) ontbreken op schijf."
    elif audio_missing:
        error_msg = extra_warnings[0]

    hf_json: dict[str, Any] = {
        "name": project_name,
        "version": 1,
        "exportVersion": export_version,
        "exportedAt": exported_at,
        "entry": "index.html",
        "width": eff_width,
        "height": eff_height,
        "fps": int(eff_fps),
        "duration": manifest["total_duration_sec"],
        "assetsDir": "assets",
        "audio": audio_rel,
        "strobeStyle": eff_strobe_style,
        "activeEffects": active_fx_keys,
        "effectStudio": norm_fx if norm_fx is not None else default_effect_studio_config(),
        "compositions": [*subcompositions, *v3_subcompositions],
    }
    if resolved_bpm is not None:
        hf_json["bpm"] = resolved_bpm

    index_path = target_dir / "index.html"
    hf_json_path = target_dir / "hyperframes.json"
    manifest_path = target_dir / "hyperframes_manifest.json"
    index_path.write_text(root_html, encoding="utf-8")
    hf_json_path.write_text(json.dumps(hf_json, indent=2, ensure_ascii=False), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    cleaned_studio_dirs: list[str] = []
    if use_auto_timestamped_dir:
        cleaned_studio_dirs = _cleanup_stale_hyperframes_studio_dirs(
            exports_base,
            keep_dir=target_dir,
            vault_dir=v_dir,
        )

    return {
        "ok": not missing_files and not audio_missing,
        "error": error_msg,
        "warnings": warnings,
        "missing_files": missing_files,
        "missing_count": len(missing_files),
        "audio_missing": audio_missing,
        "audio_src": audio_rel,
        "audio_media_src": manifest["audio_media_src"],
        "audio_start_sec": manifest["audio_start_sec"],
        "audio_end_sec": manifest["audio_end_sec"],
        "bpm": resolved_bpm,
        "strobe_style": eff_strobe_style,
        "strobe_intensity": eff_strobe_intensity,
        "beat_zoom": eff_beat_zoom,
        "effect_studio": norm_fx if norm_fx is not None else default_effect_studio_config(),
        "active_effects": active_fx_keys,
        "export_version": export_version,
        "exported_at": exported_at,
        "out_dir": str(target_dir),
        "cleaned_studio_dirs": cleaned_studio_dirs,
        "index_html": str(index_path),
        "hyperframes_json": str(hf_json_path),
        "manifest": str(manifest_path),
        "compositions": comp_files,
        "scene_count": len(subcompositions),
        "clip_count": len(manifest["clips"]),
        "v3_flash_count": len(manifest["v3_flashes"]),
        "valid_clip_count": len(manifest["clips"]) - len(missing_v1),
        "total_duration_sec": manifest["total_duration_sec"],
        "width": eff_width,
        "height": eff_height,
        "render_full_res": bool(render_full_res),
    }


def _candidate_node_bins() -> list[Path]:
    """Return candidate Node.js binary paths ordered by standard macOS/Linux locations."""
    home = Path.home()
    dirs: list[Path] = []
    which_node = shutil.which("node")
    if which_node:
        dirs.append(Path(which_node).parent)
    dirs.extend(
        [
            Path("/opt/homebrew/bin"),
            Path("/opt/homebrew/opt/node/bin"),
            Path("/opt/homebrew/opt/node@22/bin"),
            Path("/opt/homebrew/opt/node@24/bin"),
            Path("/usr/local/bin"),
            Path("/usr/local/opt/node/bin"),
            Path("/usr/local/opt/node@22/bin"),
            Path("/usr/local/opt/node@24/bin"),
            home / ".volta" / "bin",
            home / ".local" / "share" / "fnm" / "aliases" / "default" / "bin",
            home / "Library" / "Application Support" / "fnm" / "aliases" / "default" / "bin",
            home / ".asdf" / "shims",
            home / ".local" / "share" / "mise" / "shims",
        ]
    )
    nvm_base = home / ".nvm" / "versions" / "node"
    if nvm_base.is_dir():
        dirs.extend(sorted(nvm_base.glob("v*/bin"), reverse=True))
    mise_node_base = home / ".local" / "share" / "mise" / "installs" / "node"
    if mise_node_base.is_dir():
        dirs.extend(sorted(mise_node_base.glob("*/bin"), reverse=True))
    fnm_base = home / ".local" / "share" / "fnm" / "node-versions"
    if fnm_base.is_dir():
        dirs.extend(sorted(fnm_base.glob("*/installation/bin"), reverse=True))
    fnm_mac_base = home / "Library" / "Application Support" / "fnm" / "node-versions"
    if fnm_mac_base.is_dir():
        dirs.extend(sorted(fnm_mac_base.glob("*/installation/bin"), reverse=True))
    dirs.extend([Path("/usr/bin"), Path("/bin")])

    seen: set[str] = set()
    bins: list[Path] = []
    for d in dirs:
        cand = d / "node"
        key = str(cand)
        if key not in seen and cand.is_file():
            seen.add(key)
            bins.append(cand)
    return bins


def _probe_node_version(node_bin: Path) -> tuple[int, str]:
    """Return (major_version, version_string) for a Node.js binary."""
    try:
        proc = subprocess.run([str(node_bin), "-v"], capture_output=True, text=True, timeout=5, check=False)
        node_ver = (proc.stdout or "").strip()
        m = re.match(r"v?(\d+)", node_ver)
        return (int(m.group(1)) if m else 0), node_ver
    except Exception:
        return 0, ""


def _find_binary_near(primary_dir: Path | None, name: str) -> str:
    """Find an executable near a selected Node bin dir, on PATH, or in standard Mac/Linux dirs."""
    if primary_dir is not None:
        sibling = primary_dir / name
        if sibling.is_file():
            return str(sibling)
    on_path = shutil.which(name)
    if on_path:
        return on_path
    home = Path.home()
    for d in (
        Path("/opt/homebrew/bin"),
        Path("/opt/homebrew/opt/node/bin"),
        Path("/opt/homebrew/opt/node@22/bin"),
        Path("/opt/homebrew/opt/node@24/bin"),
        Path("/usr/local/bin"),
        Path("/usr/local/opt/node/bin"),
        Path("/usr/local/opt/node@22/bin"),
        home / ".volta" / "bin",
        home / ".asdf" / "shims",
        home / ".local" / "share" / "mise" / "shims",
        Path("/usr/bin"),
        Path("/bin"),
    ):
        cand = d / name
        if cand.is_file():
            return str(cand)
    return ""


def _build_runtime_env(rt: dict[str, Any]) -> dict[str, str]:
    """Return subprocess environment with detected Node/npx/HyperFrames/FFmpeg bin dirs prepended to PATH."""
    import os

    env = os.environ.copy()
    prefix_dirs: list[str] = []
    for key in ("node_bin", "npx_bin", "hyperframes_bin", "ffmpeg_bin"):
        val = str(rt.get(key) or "").strip()
        if val:
            parent = str(Path(val).parent)
            if parent not in prefix_dirs:
                prefix_dirs.append(parent)
    for extra in ("/opt/homebrew/bin", "/usr/local/bin"):
        if extra not in prefix_dirs and Path(extra).is_dir():
            prefix_dirs.append(extra)
    existing_path = env.get("PATH", "")
    merged = prefix_dirs + ([p for p in existing_path.split(os.pathsep) if p] if existing_path else [])
    deduped: list[str] = []
    for entry in merged:
        if entry not in deduped:
            deduped.append(entry)
    env["PATH"] = os.pathsep.join(deduped)
    return env


def _find_cached_npx_hyperframes() -> str:
    """Return newest cached `~/.npm/_npx/*/node_modules/.bin/hyperframes` executable if present."""
    npx_cache = Path.home() / ".npm" / "_npx"
    if not npx_cache.is_dir():
        return ""
    candidates: list[tuple[float, str]] = []
    try:
        for cand in npx_cache.glob("*/node_modules/.bin/hyperframes"):
            if cand.is_file() and os.access(str(cand), os.X_OK):
                try:
                    mtime = cand.stat().st_mtime
                except OSError:
                    mtime = 0.0
                candidates.append((mtime, str(cand)))
    except Exception:
        return ""
    if not candidates:
        return ""
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _is_local_port_open(port: int) -> bool:
    """Return True if something is currently listening on localhost (IPv4 127.0.0.1 or IPv6 ::1) on `port`."""
    for host in ("127.0.0.1", "::1"):
        try:
            with socket.create_connection((host, int(port)), timeout=0.25):
                return True
        except OSError:
            continue
    return False


def _find_free_port(preferred_start: int = 3174, max_tries: int = 30) -> int:
    """Pick an available local TCP port starting at `preferred_start`, falling back to an OS ephemeral port."""
    for cand in range(int(preferred_start), int(preferred_start) + max(1, int(max_tries))):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind(("127.0.0.1", cand))
                return cand
        except OSError:
            continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _stop_stale_hyperframes_on_port(port: int, wait_sec: float = 2.0) -> bool:
    """Gracefully terminate any process listening on `port` (SIGTERM, then SIGKILL if stuck) before launching preview."""
    import time

    lsof_bin = shutil.which("lsof")
    if not lsof_bin:
        for cand in ("/usr/sbin/lsof", "/usr/bin/lsof"):
            if Path(cand).is_file():
                lsof_bin = cand
                break
    lsof_bin = lsof_bin or "lsof"

    def _run_lsof(args: list[str]) -> list[int]:
        try:
            lsof_proc = subprocess.run(
                [lsof_bin, *args],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
        except Exception:
            return []
        my_pid = os.getpid()
        return [
            int(tok.strip())
            for tok in (lsof_proc.stdout or "").splitlines()
            if tok.strip().isdigit() and int(tok.strip()) != my_pid
        ]

    def _listening_pids() -> list[int]:
        pids_found = _run_lsof(["-ti", f":{int(port)}", "-sTCP:LISTEN"])
        if not pids_found and _is_local_port_open(port):
            pids_found = _run_lsof(["-ti", f":{int(port)}"])
        return pids_found

    pids = _listening_pids()
    if not pids:
        return not _is_local_port_open(port)

    for pid in pids:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            continue

    deadline = time.time() + max(0.2, float(wait_sec))
    while time.time() < deadline:
        if not _listening_pids() and not _is_local_port_open(port):
            return True
        time.sleep(0.1)

    still_alive = [pid for pid in _listening_pids() if pid in pids]
    for pid in still_alive:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            continue
    if still_alive:
        kill_deadline = time.time() + 0.6
        while time.time() < kill_deadline:
            if not _listening_pids() and not _is_local_port_open(port):
                return True
            time.sleep(0.1)

    return not _listening_pids() and not _is_local_port_open(port)


def detect_hyperframes_runtime() -> dict[str, Any]:
    """Check whether Node.js (>=22), npx/hyperframes, and ffmpeg are available for HyperFrames CLI."""
    node_bin = ""
    node_major = 0
    node_ver = ""

    best_any: tuple[int, str, str] = (-1, "", "")
    for cand in _candidate_node_bins():
        major, ver = _probe_node_version(cand)
        if major >= 22:
            node_bin = str(cand)
            node_major = major
            node_ver = ver
            break
        if major > best_any[0] or (best_any[0] < 0 and cand.is_file()):
            best_any = (major, ver, str(cand))

    if not node_bin and best_any[2]:
        node_major = max(0, best_any[0])
        node_ver = best_any[1]
        node_bin = best_any[2]

    primary_dir = Path(node_bin).parent if node_bin else None
    npx_bin = _find_binary_near(primary_dir, "npx")
    hyperframes_bin = _find_binary_near(primary_dir, "hyperframes") or _find_cached_npx_hyperframes()
    ffmpeg_bin = _find_binary_near(None, "ffmpeg")

    ready = bool((npx_bin or hyperframes_bin) and node_major >= 22)
    return {
        "ready": ready,
        "node_bin": node_bin,
        "node_version": node_ver,
        "node_major": node_major,
        "npx_bin": npx_bin,
        "hyperframes_bin": hyperframes_bin,
        "ffmpeg_bin": ffmpeg_bin,
    }


def _hyperframes_cmd_base(rt: dict[str, Any]) -> list[str]:
    """Build base CLI invocation list using installed hyperframes binary or npx."""
    if rt.get("hyperframes_bin"):
        return [str(rt["hyperframes_bin"])]
    return [str(rt["npx_bin"]), "--yes", "hyperframes"]


def _extract_preview_url_and_port(text: str) -> tuple[str, int | None]:
    """Extract first local HTTP preview URL and its TCP port from CLI output."""
    m = re.search(r"(https?://(?:localhost|127\.0\.0\.1):(\d+)[^\s\"']*)", text or "")
    if not m:
        return "", None
    return m.group(1), int(m.group(2))


def _latest_hyperframes_studio_dir(exports_dir: Path | None = None) -> Path | None:
    """Return the newest existing `hf_studio_*` directory inside `exports_dir`, or None."""
    base = (Path(exports_dir) if exports_dir is not None else config.EXPORTS_DIR).expanduser().resolve()
    if not base.is_dir():
        return None
    prefix = getattr(config, "HYPERFRAMES_STUDIO_PREFIX", "hf_studio_")
    candidates: list[tuple[str, float, Path]] = []
    try:
        for entry in base.iterdir():
            if entry.is_dir() and not entry.is_symlink() and entry.name.startswith(prefix):
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    mtime = 0.0
                candidates.append((entry.name, mtime, entry.resolve()))
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return candidates[0][2]


def resolve_hyperframes_project_dir(project_dir: Path | str | None = None) -> Path:
    """Resolve a safe HyperFrames studio project dir, never returning `_catalog` or the Vault root."""
    default_dir = _latest_hyperframes_studio_dir() or config.HYPERFRAMES_STUDIO_DIR.expanduser().resolve()
    if project_dir is None or not str(project_dir).strip():
        return default_dir
    try:
        resolved = Path(project_dir).expanduser().resolve()
    except OSError:
        return default_dir
    code_dir = Path(__file__).resolve().parent
    catalog_dir = config.CATALOG_DIR.resolve()
    vault_dir = config.VAULT_DIR.resolve()
    forbidden = {code_dir, code_dir.parent, catalog_dir, vault_dir}
    if (
        resolved in forbidden
        or resolved.name == "_catalog"
        or catalog_dir in resolved.parents
        or resolved in catalog_dir.parents
        or resolved in code_dir.parents
    ):
        return default_dir
    return resolved


def build_hyperframes_preview_command(
    project_dir: Path | str | None = None,
    port: int | None = 3173,
    *,
    background: bool = True,
    include_project_arg: bool = True,
    rt: dict[str, Any] | None = None,
) -> tuple[list[str], str]:
    """Build exact `(cmd, cwd)` for `hyperframes preview` without launching any subprocess."""
    target_dir = resolve_hyperframes_project_dir(project_dir)
    runtime = rt if rt is not None else detect_hyperframes_runtime()
    cmd_base = _hyperframes_cmd_base(runtime) if (runtime.get("hyperframes_bin") or runtime.get("npx_bin")) else ["npx", "--yes", "hyperframes"]
    cmd = [*cmd_base, "preview"]
    if include_project_arg:
        cmd.append(str(target_dir))
    if background:
        cmd.append("--background")
    if port is not None:
        cmd.extend(["--port", str(int(port))])
    return cmd, str(target_dir)


def launch_hyperframes_studio(
    project_dir: Path | None = None,
    port: int = 3173,
    *,
    return_dict: bool = False,
    cache_bust: str | int | None = None,
) -> tuple[bool, str] | dict[str, Any]:
    """Launch official `npx hyperframes preview` against `project_dir`, cleanly handling busy ports.

    Returns `(ok, url_or_error)` by default for UI backwards compatibility, or a dict with
    `ok`, `url`, `message`, `port`, and `log_path` when `return_dict=True`.
    """
    target_dir = resolve_hyperframes_project_dir(project_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
    bust_token = _resolve_project_cache_bust(target_dir, cache_bust)

    def _finish(
        ok: bool,
        message: str,
        chosen_port: int | None = None,
        log_path: Path | None = None,
    ) -> tuple[bool, str] | dict[str, Any]:
        if ok:
            with_fragment = _ensure_project_url_fragment(message, target_dir.name)
            final_msg = _append_cache_bust_query(with_fragment, bust_token)
        else:
            final_msg = message
        if return_dict:
            return {
                "ok": ok,
                "url": final_msg if ok else "",
                "message": final_msg,
                "port": chosen_port,
                "log_path": str(log_path) if log_path is not None else "",
            }
        return ok, final_msg

    rt = detect_hyperframes_runtime()
    if not rt["ready"]:
        found = f" (gevonden Node {rt['node_version']})" if rt.get("node_version") else ""
        return _finish(
            False,
            f"HyperFrames CLI vereist Node.js 22+{found} — installeer op Mac via: brew install node. "
            f"Projectbestanden staan al wel klaar in: {target_dir}",
        )
    env = _build_runtime_env(rt)
    env["PWD"] = str(target_dir)
    target_port = int(port)
    # Stop any existing listener on target_port first so a directory change never serves a stale `_catalog` root
    if not _stop_stale_hyperframes_on_port(target_port):
        target_port = _find_free_port(target_port + 1)

    arg_err_tokens = ("too many arguments", "unexpected argument", "unknown argument", "excess arguments")

    def _run_bg_preview(use_port: int) -> tuple[subprocess.CompletedProcess[str], str]:
        last_pr: subprocess.CompletedProcess[str] | None = None
        last_out = ""
        for include_dir_arg in (True, False):
            cmd, cwd_str = build_hyperframes_preview_command(
                target_dir,
                port=use_port,
                background=True,
                include_project_arg=include_dir_arg,
                rt=rt,
            )
            pr = subprocess.run(
                cmd,
                cwd=cwd_str,
                env=env,
                capture_output=True,
                text=True,
                timeout=45,
                check=False,
            )
            out_txt = f"{pr.stdout or ''}\n{pr.stderr or ''}".strip()
            last_pr, last_out = pr, out_txt
            if pr.returncode == 0:
                return pr, out_txt
            if include_dir_arg and any(tok in out_txt.lower() for tok in arg_err_tokens):
                continue
            return pr, out_txt
        assert last_pr is not None
        return last_pr, last_out

    log_path: Path | None = None
    try:
        proc, combined = _run_bg_preview(target_port)
        found_url, found_port = _extract_preview_url_and_port(combined)
        if found_url:
            return _finish(True, found_url, chosen_port=found_port or target_port)
        if proc.returncode == 0:
            return _finish(True, f"http://localhost:{target_port}/#project/{target_dir.name}", chosen_port=target_port)

        lower = combined.lower()
        if any(tok in lower for tok in ("eaddrinuse", "address already in use", "already in use", "port is in use")):
            target_port = _find_free_port(target_port + 1)
            proc, combined = _run_bg_preview(target_port)
            found_url, found_port = _extract_preview_url_and_port(combined)
            if found_url:
                return _finish(True, found_url, chosen_port=found_port or target_port)
            if proc.returncode == 0:
                return _finish(True, f"http://localhost:{target_port}/#project/{target_dir.name}", chosen_port=target_port)
            lower = combined.lower()

        if proc.returncode == 2 or any(tok in lower for tok in ("unknown option", "unknown flag", "--background")):
            log_path = target_dir / "hyperframes_preview.log"
            fallback_variants: tuple[tuple[bool, int | None], ...] = (
                (True, target_port),
                (False, target_port),
                (True, None),
                (False, None),
            )
            for include_dir_arg, use_port in fallback_variants:
                if use_port is None and not _stop_stale_hyperframes_on_port(3173):
                    combined = "Standaardpoort 3173 is bezet en deze HyperFrames CLI ondersteunt geen --port optie."
                    break
                cmd, cwd_str = build_hyperframes_preview_command(
                    target_dir,
                    port=use_port,
                    background=False,
                    include_project_arg=include_dir_arg,
                    rt=rt,
                )
                try:
                    with open(log_path, "wb") as log_fh:
                        bg_proc = subprocess.Popen(
                            cmd,
                            cwd=cwd_str,
                            env=env,
                            stdout=log_fh,
                            stderr=subprocess.STDOUT,
                            start_new_session=True,
                        )
                except OSError:
                    log_path = None
                    bg_proc = subprocess.Popen(
                        cmd,
                        cwd=cwd_str,
                        env=env,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        start_new_session=True,
                    )
                time.sleep(1.5)
                log_txt = ""
                if log_path is not None and log_path.is_file():
                    try:
                        log_txt = log_path.read_text(encoding="utf-8", errors="ignore").strip()
                    except OSError:
                        log_txt = ""
                if bg_proc.poll() is None:
                    found_url, found_port = _extract_preview_url_and_port(log_txt)
                    if found_url:
                        return _finish(True, found_url, chosen_port=found_port, log_path=log_path)
                    active_port = use_port if use_port is not None else 3173
                    return _finish(
                        True,
                        f"http://localhost:{active_port}/#project/{target_dir.name}",
                        chosen_port=active_port,
                        log_path=log_path,
                    )
                low_log = log_txt.lower()
                if include_dir_arg and any(tok in low_log for tok in arg_err_tokens):
                    continue
                if use_port is not None and any(tok in low_log for tok in ("unknown option", "unknown flag", "--port")):
                    continue
                if log_txt:
                    combined = log_txt
                    break
        return _finish(False, f"HyperFrames Studio startfout: {combined[:280]}", log_path=log_path)
    except Exception as exc:
        return _finish(False, f"Kon HyperFrames CLI niet starten: {exc}", log_path=log_path)


def build_hyperframes_render_output_path(
    project_name: str | None = None,
    *,
    exports_dir: Path | None = None,
    timestamp: str | None = None,
) -> Path:
    """Build a recognizable `<project_slug>_<timestamp>.mp4` target path inside `05_exports/`."""
    base_dir = (Path(exports_dir) if exports_dir is not None else config.EXPORTS_DIR).expanduser().resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    slug = _slug_id(project_name or "hyperframes_render")[:48].strip("_") or "hyperframes_render"
    ts = (timestamp or datetime.now().strftime("%Y%m%d_%H%M%S")).strip()
    candidate = base_dir / f"{slug}_{ts}.mp4"
    if not candidate.exists():
        return candidate
    idx = 2
    while True:
        alt = base_dir / f"{slug}_{ts}_{idx}.mp4"
        if not alt.exists():
            return alt
        idx += 1


def register_hyperframes_render_in_vault(
    mp4_path: Path | str,
    *,
    project_name: str | None = None,
    vault_dir: Path | None = None,
    conn: Any = None,
    prompt_text: str | None = None,
) -> dict[str, Any]:
    """Register a completed HyperFrames MP4 render inside `05_exports/` into SQLite `media_assets`."""
    import ingest

    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR.expanduser().resolve()
    src_path = Path(mp4_path).expanduser().resolve()
    if not src_path.exists() or not src_path.is_file() or src_path.stat().st_size <= 0:
        return {
            "ok": False,
            "registered": False,
            "error": f"Gerenderde MP4 ontbreekt of is leeg: {src_path}",
        }

    try:
        rel_posix = src_path.relative_to(v_dir).as_posix()
        dest_path = src_path
    except ValueError:
        dest_path = build_hyperframes_render_output_path(
            project_name or src_path.stem,
            exports_dir=v_dir / "05_exports",
        )
        shutil.copy2(str(src_path), str(dest_path))
        rel_posix = dest_path.relative_to(v_dir).as_posix()

    file_hash = ingest.calculate_sha256(dest_path)
    own_conn = None
    active_conn = conn
    if active_conn is None:
        own_conn = db.get_conn(v_dir / "_catalog" / "catalog.db")
        active_conn = own_conn

    try:
        existing = db._run_with_io_retry(
            active_conn,
            lambda cn: cn.execute(
                "SELECT file_id, filename, rel_path FROM media_assets WHERE file_hash = ? OR rel_path = ? LIMIT 1",
                (file_hash, rel_posix),
            ).fetchone(),
        )
        if existing:
            return {
                "ok": True,
                "registered": True,
                "already_exists": True,
                "file_id": str(existing["file_id"]),
                "filename": str(existing["filename"]),
                "rel_path": str(existing["rel_path"]),
                "abs_path": str(dest_path),
            }

        dur, fps, res = ingest.get_video_metadata(dest_path)
        analysis: dict[str, Any] = {}
        try:
            raw_analysis = ingest.analyze_media_asset(dest_path, "video")
            if isinstance(raw_analysis, dict) and "error" not in raw_analysis:
                analysis = raw_analysis
        except Exception:
            analysis = {}

        if dur <= 0.0 and analysis.get("duration_sec"):
            dur = float(analysis["duration_sec"])
        if (not res or res == "unknown") and analysis.get("resolution"):
            res = str(analysis["resolution"])
        if analysis.get("fps"):
            fps = float(analysis["fps"])

        clean_stem = ingest.sanitize_name(dest_path.stem)
        clean_proj = (project_name or dest_path.stem).strip()
        final_prompt = (prompt_text or f"HyperFrames Studio render: {clean_proj}").strip()
        camera_move, parsed_tags = ingest.parse_prompt_insights(final_prompt, clean_stem, dest_path.stem)
        tag_parts = [t.strip() for t in parsed_tags.split(",") if t.strip()]
        for extra_tag in ("hyperframes", "render", "export"):
            if extra_tag not in tag_parts:
                tag_parts.append(extra_tag)
        tags_str = ", ".join(tag_parts)

        mtime = datetime.fromtimestamp(dest_path.stat().st_mtime)
        ts_str = mtime.strftime("%Y%m%d_%H%M%S")
        file_id = f"vid_{ts_str}_{file_hash[:8]}"
        dup_id = db._run_with_io_retry(
            active_conn,
            lambda cn: cn.execute("SELECT 1 FROM media_assets WHERE file_id = ?", (file_id,)).fetchone(),
        )
        if dup_id:
            file_id = f"vid_{ts_str}_{file_hash[:12]}"

        now_iso = datetime.now().isoformat()

        def _insert(cn: Any) -> None:
            cn.execute(
                """
                INSERT INTO media_assets (
                    file_id, file_hash, filename, rel_path, media_type, platform, prompt,
                    duration_sec, fps, resolution, camera_move, tags, created_at,
                    auto_motion_energy, motion_curve_json, best_in_sec,
                    usable_start_sec, usable_end_sec, avg_brightness, dominant_color,
                    analyzed_at, asset_origin
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_id,
                    file_hash,
                    dest_path.name,
                    rel_posix,
                    "video",
                    "hyperframes",
                    final_prompt,
                    float(dur),
                    float(fps),
                    str(res or "unknown"),
                    camera_move,
                    tags_str,
                    now_iso,
                    analysis.get("auto_motion_energy"),
                    json.dumps(analysis.get("motion_curve", [])),
                    float(analysis.get("best_in_sec", 0.0) or 0.0),
                    float(analysis.get("usable_start_sec", 0.0) or 0.0),
                    analysis.get("usable_end_sec"),
                    analysis.get("avg_brightness"),
                    str(analysis.get("dominant_color", "") or ""),
                    now_iso if analysis else "",
                    "hyperframes_render",
                ),
            )
            cn.commit()

        db._run_with_io_retry(active_conn, _insert)
        try:
            db.sync_json_and_sidecar(
                active_conn,
                vault_dir=v_dir,
                json_path=v_dir / "_catalog" / "catalog.json",
            )
        except Exception:
            pass

        return {
            "ok": True,
            "registered": True,
            "already_exists": False,
            "file_id": file_id,
            "filename": dest_path.name,
            "rel_path": rel_posix,
            "abs_path": str(dest_path),
            "duration_sec": float(dur),
            "fps": float(fps),
            "resolution": str(res or "unknown"),
        }
    finally:
        if own_conn is not None:
            try:
                own_conn.close()
            except Exception:
                pass


def render_with_hyperframes_cli(
    project_dir: Path | None,
    output_mp4: Path | None = None,
    quality: str | None = None,
    *,
    project_name: str | None = None,
    vault_dir: Path | None = None,
    conn: Any = None,
    register_in_vault: bool = True,
    return_dict: bool = False,
) -> tuple[bool, str] | dict[str, Any]:
    """Render deterministic MP4 from a HyperFrames project into `05_exports/` and register it in `media_assets`."""
    def _finish(
        ok: bool,
        message: str,
        *,
        out_path: Path | None = None,
        reg_info: dict[str, Any] | None = None,
    ) -> tuple[bool, str] | dict[str, Any]:
        if return_dict:
            info = reg_info or {}
            return {
                "ok": ok,
                "message": message,
                "output_mp4": str(out_path) if out_path is not None else "",
                "rel_path": str(info.get("rel_path") or ""),
                "file_id": str(info.get("file_id") or ""),
                "vault_registered": bool(info.get("registered")),
                "vault_already_exists": bool(info.get("already_exists")),
                "vault_error": str(info.get("error") or ""),
            }
        return ok, message

    rt = detect_hyperframes_runtime()
    if not rt["ready"] or not rt["ffmpeg_bin"]:
        missing: list[str] = []
        if not rt["ready"]:
            missing.append("Node.js 22+ (`brew install node`)")
        if not rt["ffmpeg_bin"]:
            missing.append("FFmpeg (`brew install ffmpeg`)")
        return _finish(False, "HyperFrames render vereist " + " & ".join(missing) + ".")

    p_dir = resolve_hyperframes_project_dir(project_dir)
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR.expanduser().resolve()
    exports_dir = (v_dir / "05_exports") if vault_dir is not None else config.EXPORTS_DIR.expanduser().resolve()
    effective_name = (project_name or p_dir.name or "hyperframes_render").strip()

    if output_mp4 is None:
        out_p = build_hyperframes_render_output_path(effective_name, exports_dir=exports_dir)
    else:
        cand = Path(output_mp4).expanduser().resolve()
        if (cand.exists() and cand.is_dir()) or not cand.suffix:
            out_p = build_hyperframes_render_output_path(effective_name, exports_dir=cand)
        else:
            out_p = cand
            out_p.parent.mkdir(parents=True, exist_ok=True)

    cmd = [*_hyperframes_cmd_base(rt), "render", "--output", str(out_p)]
    if quality in ("draft", "standard", "high"):
        cmd.extend(["--quality", quality])
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(p_dir),
            env=_build_runtime_env(rt),
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        if proc.returncode == 0 and out_p.exists() and out_p.stat().st_size > 0:
            reg_info: dict[str, Any] = {}
            final_mp4 = out_p
            if register_in_vault:
                try:
                    reg_info = register_hyperframes_render_in_vault(
                        out_p,
                        project_name=effective_name,
                        vault_dir=v_dir,
                        conn=conn,
                    )
                    if reg_info.get("abs_path"):
                        final_mp4 = Path(str(reg_info["abs_path"]))
                except Exception as reg_exc:
                    reg_info = {"ok": False, "registered": False, "error": str(reg_exc)}
            return _finish(True, str(final_mp4), out_path=final_mp4, reg_info=reg_info)
        err = (proc.stderr or proc.stdout or "").strip()
        return _finish(False, f"HyperFrames render fout: {err[:300]}")
    except Exception as exc:
        return _finish(False, f"HyperFrames render uitzondering: {exc}")
