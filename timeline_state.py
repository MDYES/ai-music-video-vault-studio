"""Central non-destructive TimelineState schema shared across Director, Kdenlive MLT, DaVinci FCPXML, HyperFrames, FilmCraft & YouTube."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
import json
from pathlib import Path
from typing import Any

import config


class EffectScope(str, Enum):
    """Defines where and how a Kdenlive/MLT visual effect is applied on the timeline."""

    CLIP_OR_RANGE = "clip_or_range"
    SCENE = "scene"
    GLOBAL = "global"
    AUDIO_REACTIVE = "audio_reactive"


EFFECT_SCOPE_LABELS: dict[str, str] = {
    EffectScope.CLIP_OR_RANGE.value: "🎞️ Per gekozen clip / audio-segment",
    EffectScope.SCENE.value: "🎭 Per scène",
    EffectScope.GLOBAL.value: "🎬 Totaal (gehele film)",
    EffectScope.AUDIO_REACTIVE.value: "🎵 Op geleide van beats / intensiteit",
}
VALID_EFFECT_SCOPES: frozenset[str] = frozenset(EFFECT_SCOPE_LABELS.keys())

# Canonical per-clip director effects supported across TimelineState, MLT/Kdenlive, and UI
DIRECTOR_EFFECT_PRESETS: dict[str, dict[str, Any]] = {
    "golden_hour_glow": {
        "label": "Golden Hour / Glow",
        "description": "Warme gouden zonnegloed en zachte halation via frei0r.glow + warme kleurbalans.",
        "default_intensity": 0.65,
        "default_beat_sync": False,
        "mlt_primary_service": "frei0r.glow",
    },
    "rainbow_psychedelic": {
        "label": "Regenboog / Psychedelisch",
        "description": "Geanimeerde kleurencirkel en chromatische RGB-shift via avfilter.hue + avfilter.rgbashift.",
        "default_intensity": 0.70,
        "default_beat_sync": True,
        "mlt_primary_service": "avfilter.hue",
    },
    "strobe_vhs_70s": {
        "label": "70s Stroboscoop / VHS",
        "description": "Analoge 70s filmkorrel/VHS-ruis met beat-gesynchroniseerde helderheidspulsen (frei0r.oldfilm / avfilter.noise + brightness).",
        "default_intensity": 0.75,
        "default_beat_sync": True,
        "mlt_primary_service": "frei0r.oldfilm",
    },
}

_STILL_MEDIA_TYPES = frozenset({"image", "still", "photo"})


def _normalize_intensity(raw: Any, default: float = 0.65) -> float:
    """Coerce intensity to normalized 0.0..1.0 float (accepts both 0..1 floats and 0..100 percentages)."""
    if raw is None:
        return round(max(0.0, min(1.0, float(default))), 4)
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return round(max(0.0, min(1.0, float(default))), 4)
    if val > 1.0:
        val = val / 100.0
    return round(max(0.0, min(1.0, val)), 4)


@dataclass
class ClipEffect:
    """Targeted or track-wide non-destructive visual effect (clip, scene, global, or audio-reactive)."""

    effect_type: str
    intensity: float = 0.65
    start_offset: float = 0.0
    end_offset: float | None = None
    beat_sync: bool = False
    params: dict[str, Any] = field(default_factory=dict)
    scope: str = EffectScope.CLIP_OR_RANGE.value
    scene_label: str = ""
    timeline_start: float | None = None
    timeline_end: float | None = None
    threshold: float = 0.45
    max_intensity: float | None = None

    def __post_init__(self) -> None:
        self.effect_type = str(self.effect_type or "golden_hour_glow").strip()
        self.intensity = _normalize_intensity(self.intensity, 0.65)
        try:
            self.start_offset = max(0.0, round(float(self.start_offset or 0.0), 4))
        except (TypeError, ValueError):
            self.start_offset = 0.0
        if self.end_offset is not None and str(self.end_offset).strip() != "":
            try:
                end_val = round(float(self.end_offset), 4)
                self.end_offset = end_val if end_val > self.start_offset else None
            except (TypeError, ValueError):
                self.end_offset = None
        else:
            self.end_offset = None
        self.beat_sync = bool(self.beat_sync)
        if not isinstance(self.params, dict):
            self.params = {}
        raw_scope = str(self.scope.value if isinstance(self.scope, Enum) else (self.scope or "")).strip().lower()
        self.scope = raw_scope if raw_scope in VALID_EFFECT_SCOPES else EffectScope.CLIP_OR_RANGE.value
        self.scene_label = str(self.scene_label or "").strip()
        if self.timeline_start is not None and str(self.timeline_start).strip() != "":
            try:
                self.timeline_start = max(0.0, round(float(self.timeline_start), 4))
            except (TypeError, ValueError):
                self.timeline_start = None
        else:
            self.timeline_start = None
        if self.timeline_end is not None and str(self.timeline_end).strip() != "":
            try:
                te = round(float(self.timeline_end), 4)
                self.timeline_end = te if (self.timeline_start is None or te > self.timeline_start) else None
            except (TypeError, ValueError):
                self.timeline_end = None
        else:
            self.timeline_end = None
        self.threshold = _normalize_intensity(self.threshold, 0.45)
        if self.max_intensity is not None and str(self.max_intensity).strip() != "":
            self.max_intensity = _normalize_intensity(self.max_intensity, self.intensity)
        else:
            self.max_intensity = self.intensity
        if self.scope == EffectScope.AUDIO_REACTIVE.value:
            self.beat_sync = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "effect_type": self.effect_type,
            "intensity": self.intensity,
            "start_offset": self.start_offset,
            "end_offset": self.end_offset,
            "beat_sync": self.beat_sync,
            "params": dict(self.params),
            "scope": self.scope,
            "scene_label": self.scene_label,
            "timeline_start": self.timeline_start,
            "timeline_end": self.timeline_end,
            "threshold": self.threshold,
            "max_intensity": self.max_intensity,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any] | ClipEffect) -> ClipEffect:
        if isinstance(data, cls):
            return cls(
                effect_type=data.effect_type,
                intensity=data.intensity,
                start_offset=data.start_offset,
                end_offset=data.end_offset,
                beat_sync=data.beat_sync,
                params=dict(data.params),
                scope=data.scope,
                scene_label=data.scene_label,
                timeline_start=data.timeline_start,
                timeline_end=data.timeline_end,
                threshold=data.threshold,
                max_intensity=data.max_intensity,
            )
        if not isinstance(data, dict):
            return cls(effect_type="golden_hour_glow")
        return cls(
            effect_type=str(data.get("effect_type") or data.get("type") or "golden_hour_glow"),
            intensity=data.get("intensity", 0.65),
            start_offset=data.get("start_offset", 0.0),
            end_offset=data.get("end_offset"),
            beat_sync=bool(data.get("beat_sync", False)),
            params=dict(data.get("params") or {}) if isinstance(data.get("params"), dict) else {},
            scope=str(data.get("scope") or EffectScope.CLIP_OR_RANGE.value),
            scene_label=str(data.get("scene_label") or ""),
            timeline_start=data.get("timeline_start"),
            timeline_end=data.get("timeline_end"),
            threshold=data.get("threshold", 0.45),
            max_intensity=data.get("max_intensity"),
        )


def normalize_clip_effects(raw_effects: Any) -> list[ClipEffect]:
    """Normalize a list of ClipEffect instances or dicts into validated ClipEffect objects."""
    if not raw_effects or not isinstance(raw_effects, (list, tuple)):
        return []
    out: list[ClipEffect] = []
    for item in raw_effects:
        if isinstance(item, (ClipEffect, dict)):
            out.append(ClipEffect.from_dict(item))
    return out


@dataclass
class TimelineSegment:
    """Non-destructive clip segment referencing the full original media file via in_point/out_point."""

    segment_id: str
    slot_idx: int
    file_id: str
    filename: str
    media_type: str
    source_path: str
    source_duration: float
    in_point: float
    out_point: float
    timeline_start: float
    timeline_end: float
    duration_sec: float = 0.0
    rel_path: str = ""
    speed: float = 1.0
    story_order: int = 999
    is_plot_clip: bool = False
    locked: bool = False
    section_name: str = ""
    scene_target: str = ""
    scene_label: str = ""
    energy: float = 5.0
    percussive: float = 5.0
    harmonic: float = 5.0
    color: str = "#6d28d9"
    transition_in: str = "cut"
    transition_dur: float = 0.0
    still_motion: str = "static_breath"
    still_subtlety: float = 1.0
    is_strobe_burst: bool = False
    is_strobe_still: bool = False
    is_gap_placeholder: bool = False
    gap_action: str = ""
    gap_prompt: str = ""
    effects: list[ClipEffect] = field(default_factory=list)
    # Optional V2 runner-up metadata for DaVinci FCPXML, FilmCraft & Director Shot-List swap
    v2_file_id: str | None = None
    v2_filename: str | None = None
    v2_media_type: str | None = None
    v2_source_path: str = ""
    v2_source_duration: float = 0.0
    v2_in_point: float = 0.0
    v2_out_point: float = 0.0
    v2_speed: float = 1.0
    v2_still_motion: str = "drift_pull_out"

    def __post_init__(self) -> None:
        self.media_type = str(self.media_type or "video").strip().lower()
        self.speed = max(0.25, min(4.0, float(self.speed or 1.0)))
        self.timeline_start = max(0.0, round(float(self.timeline_start or 0.0), 4))
        if float(self.timeline_end or 0.0) <= self.timeline_start:
            dur = max(0.04, float(self.duration_sec or 0.0) or max(0.04, float(self.out_point or 0.0) - float(self.in_point or 0.0)))
            self.timeline_end = round(self.timeline_start + dur, 4)
        else:
            self.timeline_end = round(float(self.timeline_end), 4)
        self.duration_sec = round(max(0.04, self.timeline_end - self.timeline_start), 4)
        self.in_point = max(0.0, round(float(self.in_point or 0.0), 4))
        raw_src_dur = float(self.source_duration or 0.0)
        raw_out = float(self.out_point or 0.0)
        if raw_out <= self.in_point:
            raw_out = self.in_point + (self.duration_sec * self.speed)
        if self.media_type in _STILL_MEDIA_TYPES:
            self.source_duration = round(max(raw_src_dur, raw_out, self.duration_sec), 4)
            self.out_point = round(max(self.in_point + 0.04, raw_out), 4)
        else:
            if raw_src_dur > 0.0:
                self.source_duration = round(raw_src_dur, 4)
                self.out_point = round(min(self.source_duration, max(self.in_point + 0.04, raw_out)), 4)
                if self.out_point <= self.in_point:
                    self.in_point = max(0.0, round(self.source_duration - self.duration_sec, 4))
                    self.out_point = self.source_duration
            else:
                self.out_point = round(max(self.in_point + 0.04, raw_out), 4)
                self.source_duration = self.out_point
        self.is_plot_clip = bool(self.is_plot_clip)
        self.locked = bool(self.locked)
        self.story_order = int(self.story_order if self.story_order is not None else 999)
        self.effects = normalize_clip_effects(self.effects)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["effects"] = [fx.to_dict() for fx in self.effects]
        return d

    @classmethod
    def from_dict(cls, data: dict[str, Any] | TimelineSegment) -> TimelineSegment:
        if isinstance(data, cls):
            return cls.from_dict(data.to_dict())
        d = dict(data)
        d["effects"] = normalize_clip_effects(d.get("effects"))
        valid_keys = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in d.items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class OverlaySegment:
    """Optional upper-track overlay clip (e.g., transparent HyperFrames overlay or V3 flash)."""

    overlay_id: str
    file_id: str
    filename: str
    source_path: str
    media_type: str = "image"
    source_duration: float = 0.0
    in_point: float = 0.0
    out_point: float = 0.0
    timeline_start: float = 0.0
    duration_sec: float = 0.25
    opacity: float = 1.0
    blend_mode: str = "over"
    kind: str = "overlay"
    energy: float = 5.0
    bpm: float = 120.0
    mood_tag: str = ""
    slot_idx: int = 0

    def __post_init__(self) -> None:
        self.media_type = str(self.media_type or "image").strip().lower()
        self.timeline_start = max(0.0, round(float(self.timeline_start or 0.0), 4))
        self.duration_sec = max(0.04, round(float(self.duration_sec or 0.25), 4))
        self.in_point = max(0.0, round(float(self.in_point or 0.0), 4))
        raw_out = float(self.out_point or 0.0)
        if raw_out <= self.in_point:
            raw_out = self.in_point + self.duration_sec
        self.out_point = round(raw_out, 4)
        self.source_duration = round(max(float(self.source_duration or 0.0), self.out_point), 4)
        self.opacity = round(max(0.0, min(1.0, float(self.opacity if self.opacity is not None else 1.0))), 4)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | OverlaySegment) -> OverlaySegment:
        if isinstance(data, cls):
            return cls.from_dict(data.to_dict())
        valid_keys = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in dict(data).items() if k in valid_keys}
        return cls(**filtered)


@dataclass
class TimelineState:
    """Single source of truth for non-destructive timeline state across all 5 export targets."""

    version: str = "1.0"
    project_name: str = "AI_Music_Video_01"
    take_key: str = "A"
    fps: float = 24.0
    width: int = 1920
    height: int = 1080
    bpm: float = 120.0
    beats: list[float] = field(default_factory=list)
    energy_curve: list[dict[str, float]] = field(default_factory=list)
    audio_path: str = ""
    audio_filename: str = ""
    audio_duration: float = 0.0
    audio_start_sec: float = 0.0
    audio_end_sec: float = 0.0
    track_id: str = ""
    strict_story_lock: bool = False
    segments: list[TimelineSegment] = field(default_factory=list)
    overlays: list[OverlaySegment] = field(default_factory=list)
    global_effects: list[ClipEffect] = field(default_factory=list)
    markers: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.fps = max(1.0, float(self.fps or 24.0))
        self.width = max(2, int(self.width or 1920))
        self.height = max(2, int(self.height or 1080))
        self.bpm = max(30.0, float(self.bpm or 120.0))
        self.beats = [round(float(b), 4) for b in (self.beats or [])]
        clean_curve: list[dict[str, float]] = []
        for pt in (self.energy_curve or []):
            if isinstance(pt, dict) and "t" in pt and "v" in pt:
                try:
                    clean_curve.append({"t": round(float(pt["t"]), 4), "v": round(float(pt["v"]), 4)})
                except (TypeError, ValueError):
                    pass
        self.energy_curve = clean_curve
        self.segments = [TimelineSegment.from_dict(s) for s in (self.segments or [])]
        self.overlays = [OverlaySegment.from_dict(o) for o in (self.overlays or [])]
        self.global_effects = normalize_clip_effects(self.global_effects)
        self.markers = [dict(m) for m in (self.markers or []) if isinstance(m, dict)]
        if not isinstance(self.meta, dict):
            self.meta = {}

    @property
    def total_duration_sec(self) -> float:
        if not self.segments:
            return max(0.0, round(float(self.audio_end_sec or 0.0) - float(self.audio_start_sec or 0.0), 4))
        return round(sum(float(s.duration_sec) for s in self.segments), 4)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "project_name": self.project_name,
            "take_key": self.take_key,
            "fps": self.fps,
            "width": self.width,
            "height": self.height,
            "bpm": self.bpm,
            "beats": list(self.beats),
            "energy_curve": [dict(pt) for pt in self.energy_curve],
            "audio_path": self.audio_path,
            "audio_filename": self.audio_filename,
            "audio_duration": self.audio_duration,
            "audio_start_sec": self.audio_start_sec,
            "audio_end_sec": self.audio_end_sec,
            "track_id": self.track_id,
            "strict_story_lock": bool(self.strict_story_lock),
            "total_duration_sec": self.total_duration_sec,
            "segments": [s.to_dict() for s in self.segments],
            "overlays": [o.to_dict() for o in self.overlays],
            "global_effects": [fx.to_dict() for fx in self.global_effects],
            "markers": [dict(m) for m in self.markers],
            "meta": dict(self.meta),
        }

    def to_json(self, indent: int = 2) -> str:
        return json.dumps(self.to_dict(), indent=indent, ensure_ascii=False)

    @classmethod
    def from_dict(cls, data: dict[str, Any] | TimelineState) -> TimelineState:
        if isinstance(data, cls):
            return cls.from_dict(data.to_dict())
        d = dict(data or {})
        valid_keys = set(cls.__dataclass_fields__.keys())
        filtered = {k: v for k, v in d.items() if k in valid_keys}
        return cls(**filtered)

    @classmethod
    def from_json(cls, raw_json: str) -> TimelineState:
        return cls.from_dict(json.loads(raw_json))

    @classmethod
    def from_director_timeline(
        cls,
        timeline: dict[str, Any],
        track: dict[str, Any] | None = None,
        assets_by_id: dict[str, dict[str, Any]] | None = None,
        *,
        vault_dir: Path | None = None,
        project_name: str = "AI_Music_Video_01",
        take_key: str = "A",
        width: int = 1920,
        height: int = 1080,
        fps: float | None = None,
        extra_overlays: list[OverlaySegment | dict[str, Any]] | None = None,
    ) -> TimelineState:
        """Convert a Director timeline dict into the canonical non-destructive TimelineState."""
        v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
        a_map = assets_by_id or {}
        tr = track or {}
        tl = timeline or {}
        eff_fps = float(fps or tl.get("fps") or 24.0)
        settings_d = tl.get("settings") if isinstance(tl.get("settings"), dict) else {}
        strict_lock = bool(
            tl.get("strict_story_lock")
            or settings_d.get("strict_story_lock")
            or int(settings_d.get("story_order_lock") or 0) >= 100
        )

        def _resolve_source(fid: str | None, slot_source_path: str = "", slot_rel_path: str = "") -> tuple[str, str, float, bool]:
            asset = a_map.get(str(fid or "")) if fid else None
            rel = str((asset or {}).get("rel_path") or slot_rel_path or "").strip()
            src_p = str(slot_source_path or "").strip()
            if not src_p and asset:
                raw_abs = str(asset.get("abs_path") or asset.get("path") or "").strip()
                if raw_abs:
                    src_p = raw_abs
                elif rel:
                    src_p = str((v_dir / rel).expanduser().resolve())
            elif not src_p and rel:
                src_p = str((v_dir / rel).expanduser().resolve())
            src_dur = float((asset or {}).get("duration_sec") or 0.0)
            is_plot = bool((asset or {}).get("is_plot_clip"))
            return src_p, rel, src_dur, is_plot

        segments: list[TimelineSegment] = []
        raw_slots = tl.get("slots") or []
        for idx, s in enumerate(raw_slots):
            v1_fid = str(s.get("v1_file_id") or "")
            v1_src, v1_rel, asset_dur, asset_plot = _resolve_source(
                v1_fid,
                slot_source_path=str(s.get("v1_source_path") or s.get("source_path") or ""),
                slot_rel_path=str(s.get("v1_rel_path") or ""),
            )
            slot_src_dur = float(s.get("v1_source_duration") or s.get("source_duration") or asset_dur or 0.0)
            s_start = float(s.get("start_sec") or 0.0)
            s_end = float(s.get("end_sec") or (s_start + float(s.get("duration_sec") or 0.5)))
            s_dur = max(0.04, float(s.get("duration_sec") or (s_end - s_start)))
            s_speed = float(s.get("v1_speed") or 1.0)
            v1_in = max(0.0, float(s.get("v1_in_sec") if s.get("v1_in_sec") is not None else s.get("in_point", 0.0)))
            raw_v1_out = s.get("v1_out_sec") if s.get("v1_out_sec") is not None else s.get("out_point")
            if raw_v1_out is not None and float(raw_v1_out) > v1_in:
                v1_out = float(raw_v1_out)
            else:
                v1_out = v1_in + s_dur * s_speed

            v2_fid = s.get("v2_file_id")
            v2_src, _, v2_asset_dur, _ = _resolve_source(
                str(v2_fid or ""),
                slot_source_path=str(s.get("v2_source_path") or ""),
            )
            v2_in = max(0.0, float(s.get("v2_in_sec") or 0.0))
            v2_spd = float(s.get("v2_speed") or 1.0)
            v2_out = float(s.get("v2_out_sec") or (v2_in + s_dur * v2_spd))

            is_plot = bool(s.get("v1_is_plot_clip") or s.get("is_plot_clip") or asset_plot)
            story_ord = int(
                s.get("story_order")
                if s.get("story_order") is not None
                else (s.get("v1_scene_order") if s.get("v1_scene_order") is not None else idx + 1)
            )
            seg_effects = normalize_clip_effects(s.get("effects"))

            segments.append(
                TimelineSegment(
                    segment_id=str(s.get("segment_id") or f"seg_{idx:03d}"),
                    slot_idx=idx,
                    file_id=v1_fid,
                    filename=str(s.get("v1_filename") or (Path(v1_src).name if v1_src else v1_fid)),
                    media_type=str(s.get("v1_media_type") or "video"),
                    source_path=v1_src,
                    rel_path=v1_rel,
                    source_duration=slot_src_dur,
                    in_point=v1_in,
                    out_point=v1_out,
                    timeline_start=s_start,
                    timeline_end=s_end,
                    duration_sec=s_dur,
                    speed=s_speed,
                    story_order=story_ord,
                    is_plot_clip=is_plot,
                    locked=bool(s.get("locked", False)),
                    section_name=str(s.get("section_name") or ""),
                    scene_target=str(s.get("scene_target") or ""),
                    scene_label=str(
                        s.get("scene_label")
                        or (a_map.get(v1_fid) or {}).get("scene_label")
                        or s.get("scene_target")
                        or ""
                    ).strip(),
                    energy=float(s.get("energy") or 5.0),
                    percussive=float(s.get("percussive") or s.get("energy") or 5.0),
                    harmonic=float(s.get("harmonic") or s.get("energy") or 5.0),
                    color=str(s.get("v1_color") or "#6d28d9"),
                    transition_in=str(s.get("transition_in") or "cut"),
                    transition_dur=float(s.get("transition_dur") or 0.0),
                    still_motion=str(s.get("v1_still_motion") or "static_breath"),
                    still_subtlety=float(s.get("v1_still_subtlety") or 1.0),
                    is_strobe_burst=bool(s.get("is_strobe_burst", False)),
                    is_strobe_still=bool(s.get("is_strobe_still", False)),
                    is_gap_placeholder=bool(s.get("is_gap_placeholder", False)),
                    gap_action=str(s.get("gap_action") or ""),
                    gap_prompt=str(s.get("gap_prompt") or ""),
                    effects=seg_effects,
                    v2_file_id=str(v2_fid) if v2_fid else None,
                    v2_filename=str(s.get("v2_filename")) if s.get("v2_filename") else None,
                    v2_media_type=str(s.get("v2_media_type")) if s.get("v2_media_type") else None,
                    v2_source_path=v2_src,
                    v2_source_duration=float(s.get("v2_source_duration") or v2_asset_dur or 0.0),
                    v2_in_point=v2_in,
                    v2_out_point=v2_out,
                    v2_speed=v2_spd,
                    v2_still_motion=str(s.get("v2_still_motion") or "drift_pull_out"),
                )
            )

        overlays: list[OverlaySegment] = []
        for ov_idx, vf in enumerate(tl.get("v3_flashes") or []):
            vf_fid = str(vf.get("file_id") or "")
            vf_src, _, vf_src_dur, _ = _resolve_source(
                vf_fid,
                slot_source_path=str(vf.get("source_path") or ""),
            )
            vf_dur = max(0.04, float(vf.get("duration_sec") or 0.15))
            vf_in = max(0.0, float(vf.get("in_sec") or vf.get("in_point") or 0.0))
            overlays.append(
                OverlaySegment(
                    overlay_id=str(vf.get("overlay_id") or f"v3_{ov_idx:03d}"),
                    file_id=vf_fid,
                    filename=str(vf.get("filename") or (Path(vf_src).name if vf_src else vf_fid)),
                    source_path=vf_src,
                    media_type=str(vf.get("media_type") or "image"),
                    source_duration=float(vf.get("source_duration") or vf_src_dur or vf_dur),
                    in_point=vf_in,
                    out_point=float(vf.get("out_point") or (vf_in + vf_dur)),
                    timeline_start=float(vf.get("start_sec") or vf.get("timeline_start") or 0.0),
                    duration_sec=vf_dur,
                    opacity=float(vf.get("opacity") if vf.get("opacity") is not None else 1.0),
                    blend_mode=str(vf.get("blend_mode") or "over"),
                    kind=str(vf.get("kind") or "v3_flash"),
                    energy=float(vf.get("energy") or 5.0),
                    bpm=float(vf.get("bpm") or tr.get("bpm") or 120.0),
                    mood_tag=str(vf.get("mood_tag") or ""),
                    slot_idx=int(vf.get("slot_idx") or 0),
                )
            )

        for raw_ov in (tl.get("overlays") or []):
            ov_obj = OverlaySegment.from_dict(raw_ov)
            if not any(existing.overlay_id == ov_obj.overlay_id for existing in overlays):
                overlays.append(ov_obj)

        for raw_ov in (extra_overlays or []):
            ov_obj = OverlaySegment.from_dict(raw_ov)
            if not any(existing.overlay_id == ov_obj.overlay_id for existing in overlays):
                overlays.append(ov_obj)

        audio_path = str(tr.get("abs_path") or tl.get("audio_path") or "").strip()
        audio_filename = str(tr.get("filename") or tl.get("track_filename") or (Path(audio_path).name if audio_path else "")).strip()
        audio_dur = float(tr.get("duration_sec") or tl.get("track_duration_sec") or tl.get("duration_sec") or 0.0)
        a_start = float(tl.get("audio_start_sec") if tl.get("audio_start_sec") is not None else (segments[0].timeline_start if segments else 0.0))
        a_end = float(tl.get("audio_end_sec") if tl.get("audio_end_sec") is not None else (segments[-1].timeline_end if segments else audio_dur))

        return cls(
            project_name=str(project_name or tl.get("project_name") or "AI_Music_Video_01"),
            take_key=str(take_key or tl.get("take_key") or "A"),
            fps=eff_fps,
            width=int(width),
            height=int(height),
            bpm=float(tr.get("bpm") or tl.get("bpm") or 120.0),
            beats=[float(b) for b in (tr.get("beats") or tl.get("beats") or [])],
            energy_curve=list(tr.get("energy_curve") or tl.get("energy_curve") or []),
            audio_path=audio_path,
            audio_filename=audio_filename,
            audio_duration=audio_dur,
            audio_start_sec=a_start,
            audio_end_sec=a_end,
            track_id=str(tr.get("track_id") or tl.get("track_id") or ""),
            strict_story_lock=strict_lock,
            segments=segments,
            overlays=overlays,
            global_effects=normalize_clip_effects(tl.get("global_effects")),
            markers=[dict(m) for m in (tl.get("markers") or []) if isinstance(m, dict)],
            meta={
                "scene_name": str(tl.get("scene_name") or ""),
                "pool_choice": str(tl.get("pool_choice") or ""),
                "mode": str(tl.get("mode") or ""),
                "director_config_sig": str(tl.get("director_config_sig") or ""),
            },
        )

    def to_director_timeline(
        self,
        base_timeline: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Convert this TimelineState back into a Director-compatible timeline dict for all 5 exporters."""
        tl = dict(base_timeline or {})
        slots: list[dict[str, Any]] = []
        cursor = float(self.audio_start_sec or 0.0)

        for idx, seg in enumerate(self.segments):
            s_start = round(cursor, 4)
            dur = round(max(0.04, float(seg.duration_sec or (seg.out_point - seg.in_point) / max(0.25, seg.speed))), 4)
            s_end = round(s_start + dur, 4)
            cursor = s_end

            slots.append(
                {
                    "segment_id": seg.segment_id or f"seg_{idx:03d}",
                    "slot_idx": idx,
                    "start_sec": s_start,
                    "end_sec": s_end,
                    "duration_sec": dur,
                    "energy": round(float(seg.energy), 2),
                    "percussive": round(float(seg.percussive), 2),
                    "harmonic": round(float(seg.harmonic), 2),
                    "section_name": seg.section_name or "Main",
                    "scene_target": seg.scene_target,
                    "scene_label": seg.scene_label,
                    "is_strobe_burst": bool(seg.is_strobe_burst),
                    "is_strobe_still": bool(seg.is_strobe_still),
                    "is_gap_placeholder": bool(seg.is_gap_placeholder),
                    "gap_action": seg.gap_action,
                    "gap_prompt": seg.gap_prompt,
                    "transition_in": seg.transition_in or "cut",
                    "transition_dur": float(seg.transition_dur or 0.0),
                    "locked": bool(seg.locked),
                    "v1_file_id": seg.file_id,
                    "v1_filename": seg.filename,
                    "v1_media_type": seg.media_type,
                    "v1_source_path": seg.source_path,
                    "source_path": seg.source_path,
                    "v1_rel_path": seg.rel_path,
                    "v1_source_duration": seg.source_duration,
                    "source_duration": seg.source_duration,
                    "v1_in_sec": seg.in_point,
                    "in_point": seg.in_point,
                    "v1_out_sec": seg.out_point,
                    "out_point": seg.out_point,
                    "v1_speed": seg.speed,
                    "v1_still_motion": seg.still_motion,
                    "v1_still_subtlety": seg.still_subtlety,
                    "v1_energy": round(float(seg.energy), 2),
                    "v1_color": seg.color or "#6d28d9",
                    "v1_scene_order": seg.story_order,
                    "story_order": seg.story_order,
                    "v1_is_plot_clip": bool(seg.is_plot_clip),
                    "is_plot_clip": bool(seg.is_plot_clip),
                    "effects": [fx.to_dict() for fx in seg.effects],
                    "v2_file_id": seg.v2_file_id,
                    "v2_filename": seg.v2_filename,
                    "v2_media_type": seg.v2_media_type,
                    "v2_source_path": seg.v2_source_path,
                    "v2_source_duration": seg.v2_source_duration,
                    "v2_in_sec": seg.v2_in_point,
                    "v2_out_sec": seg.v2_out_point,
                    "v2_speed": seg.v2_speed,
                    "v2_still_motion": seg.v2_still_motion,
                }
            )

        v3_flashes: list[dict[str, Any]] = []
        overlays_dicts: list[dict[str, Any]] = []
        for ov in self.overlays:
            overlays_dicts.append(ov.to_dict())
            if ov.kind == "v3_flash":
                v3_flashes.append(
                    {
                        "overlay_id": ov.overlay_id,
                        "slot_idx": ov.slot_idx,
                        "start_sec": ov.timeline_start,
                        "duration_sec": ov.duration_sec,
                        "file_id": ov.file_id,
                        "filename": ov.filename,
                        "source_path": ov.source_path,
                        "source_duration": ov.source_duration,
                        "media_type": ov.media_type,
                        "in_sec": ov.in_point,
                        "out_point": ov.out_point,
                        "energy": ov.energy,
                        "bpm": ov.bpm,
                        "mood_tag": ov.mood_tag,
                    }
                )

        n_cuts = len(slots)
        total_dur = round(sum(float(s["duration_sec"]) for s in slots), 4)
        avg_dur = round(total_dur / max(1, n_cuts), 2)
        unique_ids = {
            s["v1_file_id"] for s in slots if s.get("v1_file_id") and not s.get("is_gap_placeholder")
        } | {vf["file_id"] for vf in v3_flashes if vf.get("file_id")}

        prev_summary = dict(tl.get("summary") or {})
        prev_summary.update(
            {
                "total_cuts": n_cuts,
                "avg_cut_sec": avg_dur,
                "v3_flash_count": len(v3_flashes),
                "unique_assets_used": len(unique_ids),
                "plot_clip_slots": sum(1 for s in slots if s.get("is_plot_clip")),
                "effect_count": sum(len(s.get("effects") or []) for s in slots),
            }
        )

        tl["track_id"] = self.track_id or str(tl.get("track_id") or "")
        tl["track_filename"] = self.audio_filename or str(tl.get("track_filename") or "")
        tl["audio_path"] = self.audio_path or str(tl.get("audio_path") or "")
        tl["audio_start_sec"] = round(float(self.audio_start_sec or 0.0), 4)
        tl["audio_end_sec"] = round(cursor if slots else float(self.audio_end_sec or self.audio_start_sec or 0.0), 4)
        tl["track_duration_sec"] = round(float(self.audio_duration or tl.get("track_duration_sec") or tl["audio_end_sec"]), 4)
        tl["duration_sec"] = total_dur
        tl["fps"] = float(self.fps)
        tl["bpm"] = float(self.bpm)
        tl["strict_story_lock"] = bool(self.strict_story_lock)
        tl["slots"] = slots
        tl["v3_flashes"] = v3_flashes
        tl["overlays"] = overlays_dicts
        tl["global_effects"] = [fx.to_dict() for fx in self.global_effects]
        if self.energy_curve:
            tl["energy_curve"] = [dict(pt) for pt in self.energy_curve]
        tl["markers"] = [dict(m) for m in self.markers]
        tl["summary"] = prev_summary
        tl["timeline_state"] = self.to_dict()
        if self.meta.get("scene_name"):
            tl.setdefault("scene_name", self.meta["scene_name"])
        if self.meta.get("pool_choice"):
            tl.setdefault("pool_choice", self.meta["pool_choice"])
        return tl


def ensure_timeline_state(
    timeline_or_state: TimelineState | dict[str, Any],
    track: dict[str, Any] | None = None,
    assets_by_id: dict[str, dict[str, Any]] | None = None,
    *,
    vault_dir: Path | None = None,
    project_name: str = "AI_Music_Video_01",
    take_key: str = "A",
    width: int = 1920,
    height: int = 1080,
    fps: float | None = None,
) -> TimelineState:
    """Accept either a TimelineState, serialized TimelineState dict, or Director timeline dict and return TimelineState."""
    if isinstance(timeline_or_state, TimelineState):
        return timeline_or_state
    if isinstance(timeline_or_state, dict) and "segments" in timeline_or_state and "slots" not in timeline_or_state:
        return TimelineState.from_dict(timeline_or_state)
    return TimelineState.from_director_timeline(
        timeline_or_state if isinstance(timeline_or_state, dict) else {},
        track=track,
        assets_by_id=assets_by_id,
        vault_dir=vault_dir,
        project_name=project_name,
        take_key=take_key,
        width=width,
        height=height,
        fps=fps,
    )
