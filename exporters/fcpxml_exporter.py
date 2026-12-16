"""Frame-accurate FCPXML 1.10 exporter tailored for DaVinci Resolve Studio & YouTube 4K mastering."""
from __future__ import annotations

from fractions import Fraction
from pathlib import Path
from typing import Any
from urllib.parse import quote
import xml.etree.ElementTree as ET

import config
from still_motion import compute_still_keyframes
from timeline_state import TimelineState

EXPORT_FORMATS: dict[str, dict[str, Any]] = {
    "yt_4k_24": {
        "label": "YouTube 4K UHD (3840×2160) — 24 fps (Cinematic)",
        "width": 3840,
        "height": 2160,
        "fps": 24,
        "frame_duration": "100/2400s",
        "format_name": "FFVideoFormat3840x2160p24",
    },
    "yt_4k_25": {
        "label": "YouTube 4K UHD (3840×2160) — 25 fps (EU/PAL)",
        "width": 3840,
        "height": 2160,
        "fps": 25,
        "frame_duration": "100/2500s",
        "format_name": "FFVideoFormat3840x2160p25",
    },
    "yt_4k_30": {
        "label": "YouTube 4K UHD (3840×2160) — 30 fps (Smooth/Beat)",
        "width": 3840,
        "height": 2160,
        "fps": 30,
        "frame_duration": "100/3000s",
        "format_name": "FFVideoFormat3840x2160p30",
    },
    "yt_4k_60": {
        "label": "YouTube 4K UHD (3840×2160) — 60 fps (Hyper Smooth)",
        "width": 3840,
        "height": 2160,
        "fps": 60,
        "frame_duration": "100/6000s",
        "format_name": "FFVideoFormat3840x2160p60",
    },
    "yt_1080_24": {
        "label": "YouTube 1080p HD (1920×1080) — 24 fps",
        "width": 1920,
        "height": 1080,
        "fps": 24,
        "frame_duration": "100/2400s",
        "format_name": "FFVideoFormat1080p24",
    },
    "yt_shorts_916": {
        "label": "YouTube Shorts / Reels 9:16 (1080×1920) — 30 fps",
        "width": 1080,
        "height": 1920,
        "fps": 30,
        "frame_duration": "100/3000s",
        "format_name": "FFVideoFormat1080x1920p30",
    },
}


def path_to_file_uri(path_str: str) -> str:
    """Convert an absolute POSIX/macOS file path to a valid RFC-8089 file:// URI with percent-encoding."""
    raw = str(path_str).strip()
    if raw.startswith("file://"):
        return raw
    if not raw.startswith("/"):
        raw = "/" + raw
    return "file://" + quote(raw, safe="/:")


def _fps_fraction(fps: float | int) -> Fraction:
    if abs(float(fps) - 23.976) < 0.01:
        return Fraction(24000, 1001)
    if abs(float(fps) - 29.97) < 0.01:
        return Fraction(30000, 1001)
    return Fraction(int(round(float(fps))), 1)


def _frame_dur_str(fps: float | int) -> str:
    if abs(float(fps) - 23.976) < 0.01:
        return "1001/24000s"
    if abs(float(fps) - 29.97) < 0.01:
        return "1001/30000s"
    fps_int = int(round(float(fps)))
    return f"100/{fps_int * 100}s"


def _quantize_frames(seconds: float, fps: float | int) -> int:
    frac = _fps_fraction(fps)
    return max(0, int(round(float(seconds) * float(frac))))


def _frames_to_fcpxml_time(frames: int, fps: float | int) -> str:
    if frames <= 0:
        return "0s"
    if abs(float(fps) - 23.976) < 0.01:
        val = Fraction(frames * 1001, 24000)
    elif abs(float(fps) - 29.97) < 0.01:
        val = Fraction(frames * 1001, 30000)
    else:
        fps_int = int(round(float(fps)))
        val = Fraction(frames, fps_int)
    if val.denominator == 1:
        return f"{val.numerator}s"
    return f"{val.numerator}/{val.denominator}s"


def _sec_to_fcpxml_time(seconds: float, fps: float | int) -> str:
    return _frames_to_fcpxml_time(_quantize_frames(seconds, fps), fps)


def _parse_resolution(res_str: str, default_w: int, default_h: int) -> tuple[int, int]:
    if res_str and "x" in res_str.lower():
        parts = res_str.lower().split("x", 1)
        try:
            return int(parts[0].strip()), int(parts[1].strip())
        except ValueError:
            pass
    return default_w, default_h


def _attach_still_transform(
    elem: ET.Element,
    profile_name: str,
    duration_sec: float,
    fps: float,
    subtlety: float,
    base_time_frames: int = 0,
) -> None:
    """Attach DaVinci-compatible Ken Burns scale + position keyframe animations."""
    kfs = compute_still_keyframes(profile_name, duration_sec, subtlety=subtlety)
    if not kfs:
        return

    adj = ET.SubElement(elem, "adjust-transform", position="0 0", scale="1 1")

    # Scale keyframes
    p_scale = ET.SubElement(adj, "param", name="scale", value=f"{kfs[0]['scale']:.4f} {kfs[0]['scale']:.4f}")
    anim_scale = ET.SubElement(p_scale, "keyframeAnimation")
    for kf in kfs:
        kf_frames = base_time_frames + _quantize_frames(kf["time"], fps)
        ET.SubElement(
            anim_scale,
            "keyframe",
            time=_frames_to_fcpxml_time(kf_frames, fps),
            value=f"{kf['scale']:.4f} {kf['scale']:.4f}",
            interp="easeInOut",
        )

    # Position keyframes (% of canvas height/width mapped cleanly in FCPXML coordinate space)
    p_pos = ET.SubElement(adj, "param", name="position", value=f"{kfs[0]['pos_x']:.3f} {kfs[0]['pos_y']:.3f}")
    anim_pos = ET.SubElement(p_pos, "keyframeAnimation")
    for kf in kfs:
        kf_frames = base_time_frames + _quantize_frames(kf["time"], fps)
        ET.SubElement(
            anim_pos,
            "keyframe",
            time=_frames_to_fcpxml_time(kf_frames, fps),
            value=f"{kf['pos_x']:.3f} {kf['pos_y']:.3f}",
            interp="easeInOut",
        )


def _attach_timemap(elem: ET.Element, in_frames: int, dur_frames: int, speed: float, fps: float) -> None:
    if abs(speed - 1.0) <= 0.005:
        return
    src_frames = max(1, int(round(dur_frames * speed)))
    tm = ET.SubElement(elem, "timeMap")
    ET.SubElement(
        tm,
        "timept",
        time="0s",
        value=_frames_to_fcpxml_time(in_frames, fps),
        interp="linear",
    )
    ET.SubElement(
        tm,
        "timept",
        time=_frames_to_fcpxml_time(dur_frames, fps),
        value=_frames_to_fcpxml_time(in_frames + src_frames, fps),
        interp="linear",
    )


def _indent_xml(elem: ET.Element, level: int = 0) -> None:
    i = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + "  "
        for child in elem:
            _indent_xml(child, level + 1)
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = i
    if level and (not elem.tail or not elem.tail.strip()):
        elem.tail = i


def export_fcpxml(
    timeline: dict[str, Any] | TimelineState,
    track: dict[str, Any],
    assets_by_id: dict[str, dict[str, Any]],
    output_path: Path,
    project_name: str = "AI Music Video Montage",
    format_key: str = "yt_4k_24",
    width: int | None = None,
    height: int | None = None,
    fps: float | None = None,
    include_v2: bool = True,
    include_v3: bool = True,
    include_markers: bool = True,
    include_beat_markers: bool = False,
    vault_dir: Path | None = None,
) -> Path:
    """Export timeline (or central TimelineState) to a non-destructive DaVinci Resolve FCPXML 1.10 document."""
    if isinstance(timeline, TimelineState):
        timeline = timeline.to_director_timeline()
    elif isinstance(timeline, dict) and "segments" in timeline and "slots" not in timeline:
        timeline = TimelineState.from_dict(timeline).to_director_timeline()

    fmt = EXPORT_FORMATS.get(format_key, EXPORT_FORMATS["yt_4k_24"])
    out_w = int(width or fmt["width"])
    out_h = int(height or fmt["height"])
    out_fps = float(fps or fmt["fps"] or timeline.get("fps") or 24)
    v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR

    slots = timeline.get("slots") or []
    if not slots:
        raise ValueError("Kan lege tijdlijn niet exporteren naar FCPXML.")

    root = ET.Element("fcpxml", version="1.10")
    resources = ET.SubElement(root, "resources")

    # r1 = Master timeline format (4K Rec.709 by default)
    ET.SubElement(
        resources,
        "format",
        id="r1",
        name=fmt["format_name"],
        frameDuration=_frame_dur_str(out_fps),
        width=str(out_w),
        height=str(out_h),
        colorSpace="1-1-1 (Rec. 709)",
    )

    has_dissolves = any(s.get("transition_in") == "dissolve" and float(s.get("transition_dur") or 0) > 0 for s in slots)
    if has_dissolves:
        ET.SubElement(
            resources,
            "effect",
            id="r_dissolve",
            name="Cross Dissolve",
            uid="FxPlug:4731E73A-8DAC-4113-9A30-AE85B1761265",
        )

    # Register unique media assets (using full original source_path & full source_duration for non-destructive trims)
    asset_ref_map: dict[str, str] = {}
    slot_meta_by_fid: dict[str, dict[str, Any]] = {}
    res_counter = 2
    used_file_ids: list[str] = []
    for s in slots:
        v1_fid = s.get("v1_file_id")
        if v1_fid:
            if v1_fid not in used_file_ids:
                used_file_ids.append(v1_fid)
            slot_meta_by_fid.setdefault(
                v1_fid,
                {
                    "filename": s.get("v1_filename") or v1_fid,
                    "media_type": s.get("v1_media_type") or "video",
                    "source_path": s.get("v1_source_path") or s.get("source_path") or "",
                    "rel_path": s.get("v1_rel_path") or "",
                    "source_duration": float(s.get("v1_source_duration") or s.get("source_duration") or 0.0),
                },
            )
        v2_fid = s.get("v2_file_id")
        if v2_fid:
            if v2_fid not in used_file_ids:
                used_file_ids.append(v2_fid)
            slot_meta_by_fid.setdefault(
                v2_fid,
                {
                    "filename": s.get("v2_filename") or v2_fid,
                    "media_type": s.get("v2_media_type") or "video",
                    "source_path": s.get("v2_source_path") or "",
                    "rel_path": "",
                    "source_duration": float(s.get("v2_source_duration") or 0.0),
                },
            )
    for vf in timeline.get("v3_flashes") or []:
        fid = vf.get("file_id")
        if fid:
            if fid not in used_file_ids:
                used_file_ids.append(fid)
            slot_meta_by_fid.setdefault(
                fid,
                {
                    "filename": vf.get("filename") or fid,
                    "media_type": vf.get("media_type") or "image",
                    "source_path": vf.get("source_path") or "",
                    "rel_path": "",
                    "source_duration": float(vf.get("source_duration") or 0.0),
                },
            )

    for fid in used_file_ids:
        a = assets_by_id.get(fid)
        sm = slot_meta_by_fid.get(fid) or {}
        if not a and not sm.get("source_path"):
            continue
        ref_id = f"r{res_counter}"
        res_counter += 1
        asset_ref_map[fid] = ref_id

        abs_media = str(sm.get("source_path") or "").strip()
        if not abs_media and a:
            raw_abs = str(a.get("abs_path") or a.get("path") or "").strip()
            abs_media = raw_abs if raw_abs else str(v_dir / a["rel_path"])
        elif not abs_media and sm.get("rel_path"):
            abs_media = str(v_dir / sm["rel_path"])

        mtype = str((a or {}).get("media_type") or sm.get("media_type") or "video").lower()
        is_still = mtype in ("image", "still", "photo")
        raw_dur = max(
            float((a or {}).get("duration_sec") or 0.0),
            float(sm.get("source_duration") or 0.0),
        )
        src_dur_str = "0s" if is_still else _sec_to_fcpxml_time(max(0.5, raw_dur), out_fps)

        # Register optional per-still native format or reuse r1
        a_el = ET.SubElement(
            resources,
            "asset",
            id=ref_id,
            name=(a or {}).get("filename") or sm.get("filename") or fid,
            start="0s",
            duration=src_dur_str,
            hasVideo="1",
            hasAudio="0",
            format="r1",
        )
        ET.SubElement(a_el, "media-rep", kind="original-media", src=path_to_file_uri(abs_media))

    # Register master audio track
    audio_ref = f"r{res_counter}"
    track_dur = float(track.get("duration_sec") or timeline.get("duration_sec") or 10.0)
    track_frames = max(1, _quantize_frames(track_dur, out_fps))
    audio_el = ET.SubElement(
        resources,
        "asset",
        id=audio_ref,
        name=track.get("filename") or "music_track",
        start="0s",
        duration=_frames_to_fcpxml_time(track_frames, out_fps),
        hasVideo="0",
        hasAudio="1",
        audioSources="1",
        audioChannels="2",
        audioRate="48000",
    )
    ET.SubElement(
        audio_el,
        "media-rep",
        kind="original-media",
        src=path_to_file_uri(track.get("abs_path") or ""),
    )

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", name="AI Video Vault Studio")
    project = ET.SubElement(event, "project", name=project_name)

    base_audio_sec = float(
        timeline.get("audio_start_sec")
        if timeline.get("audio_start_sec") is not None
        else (slots[0]["start_sec"] if slots else 0.0)
    )
    base_offset_f = max(0, _quantize_frames(base_audio_sec, out_fps))

    total_tl_frames = 0
    slot_frame_spans: list[tuple[int, int, dict[str, Any]]] = []
    for s in slots:
        s_f = _quantize_frames(float(s["start_sec"]), out_fps)
        e_f = _quantize_frames(float(s["end_sec"]), out_fps)
        dur_f = max(1, e_f - s_f)
        slot_frame_spans.append((total_tl_frames, dur_f, s))
        total_tl_frames += dur_f

    sequence = ET.SubElement(
        project,
        "sequence",
        format="r1",
        duration=_frames_to_fcpxml_time(total_tl_frames, out_fps),
        tcStart="0s",
        tcFormat="NDF",
        audioLayout="stereo",
        audioRate="48k",
    )
    spine = ET.SubElement(sequence, "spine")

    # Pre-group markers and V3 flashes so each attaches cleanly inside its covering V1 spine clip
    markers = timeline.get("markers") or []
    all_markers = list(markers) if include_markers else []
    if include_beat_markers:
        for b_idx, b_t in enumerate(track.get("downbeats") or []):
            all_markers.append(
                {
                    "time_sec": float(b_t),
                    "label": f"Bar {b_idx + 1}",
                    "kind": "downbeat",
                    "color": "green",
                }
            )

    v3_flashes = (timeline.get("v3_flashes") or []) if include_v3 else []

    for idx, (offset_f, dur_f, s) in enumerate(slot_frame_spans):
        # Insert cross-dissolve transition between previous and current spine clip
        if idx > 0 and s.get("transition_in") == "dissolve" and float(s.get("transition_dur") or 0) > 0:
            t_frames = max(2, min(dur_f // 2, _quantize_frames(float(s["transition_dur"]), out_fps)))
            if t_frames % 2 == 1:
                t_frames += 1
            half_t = t_frames // 2
            tr_el = ET.SubElement(
                spine,
                "transition",
                name="Cross Dissolve",
                offset=_frames_to_fcpxml_time(max(0, offset_f - half_t), out_fps),
                duration=_frames_to_fcpxml_time(t_frames, out_fps),
            )
            ET.SubElement(tr_el, "filter-video", ref="r_dissolve", name="Cross Dissolve")

        v1_fid = s.get("v1_file_id")
        v1_asset = assets_by_id.get(v1_fid, {})
        ref_id = asset_ref_map.get(v1_fid, "r2")
        is_still = s.get("v1_media_type") == "image"
        in_frames = 0 if is_still else _quantize_frames(float(s.get("v1_in_sec") or 0.0), out_fps)
        speed = float(s.get("v1_speed") or 1.0)

        clip_tag = "video" if is_still else "asset-clip"
        clip_el = ET.SubElement(
            spine,
            clip_tag,
            ref=ref_id,
            offset=_frames_to_fcpxml_time(offset_f, out_fps),
            name=s.get("v1_filename") or v1_fid,
            start=_frames_to_fcpxml_time(in_frames, out_fps),
            duration=_frames_to_fcpxml_time(dur_f, out_fps),
        )
        if not is_still:
            clip_el.set("tcFormat", "NDF")

        if is_still:
            _attach_still_transform(
                clip_el,
                profile_name=s.get("v1_still_motion") or "drift_push_in",
                duration_sec=dur_f / out_fps,
                fps=out_fps,
                subtlety=float(s.get("v1_still_subtlety") or 1.0),
                base_time_frames=in_frames,
            )
        else:
            _attach_timemap(clip_el, in_frames, dur_f, speed, out_fps)

        # Attach Master Music Audio (A1) to the very first spine clip (lane="-1"), starting at active audio_start_sec
        if idx == 0:
            avail_audio_frames = max(1, track_frames - base_offset_f)
            ET.SubElement(
                clip_el,
                "asset-clip",
                ref=audio_ref,
                lane="-1",
                offset=_frames_to_fcpxml_time(in_frames, out_fps),
                name=track.get("filename") or "Music Track",
                start=_frames_to_fcpxml_time(base_offset_f, out_fps),
                duration=_frames_to_fcpxml_time(min(avail_audio_frames, total_tl_frames), out_fps),
                role="music",
            )

        # Attach V2 Runner-Up (lane="1", enabled="0" so user presses 'D' in Resolve to audition!)
        v2_fid = s.get("v2_file_id")
        if include_v2 and v2_fid and v2_fid in asset_ref_map:
            v2_still = s.get("v2_media_type") == "image"
            v2_in_f = 0 if v2_still else _quantize_frames(float(s.get("v2_in_sec") or 0.0), out_fps)
            v2_tag = "video" if v2_still else "asset-clip"
            v2_el = ET.SubElement(
                clip_el,
                v2_tag,
                ref=asset_ref_map[v2_fid],
                lane="1",
                offset=_frames_to_fcpxml_time(in_frames, out_fps),
                name=f"[Runner-Up] {s.get('v2_filename') or v2_fid}",
                start=_frames_to_fcpxml_time(v2_in_f, out_fps),
                duration=_frames_to_fcpxml_time(dur_f, out_fps),
                enabled="0",
            )
            if v2_still:
                _attach_still_transform(
                    v2_el,
                    profile_name=s.get("v2_still_motion") or "drift_pull_out",
                    duration_sec=dur_f / out_fps,
                    fps=out_fps,
                    subtlety=float(s.get("v1_still_subtlety") or 1.0),
                    base_time_frames=v2_in_f,
                )

        # Attach V3 Strobe/Flash accents falling in this slot (lane="2")
        slot_end_f = offset_f + dur_f
        for vf in v3_flashes:
            vf_f = _quantize_frames(float(vf["start_sec"]), out_fps) - base_offset_f
            if offset_f <= vf_f < slot_end_f:
                vf_fid = vf["file_id"]
                if vf_fid in asset_ref_map:
                    vf_dur_f = max(1, _quantize_frames(float(vf["duration_sec"]), out_fps))
                    vf_still = vf.get("media_type") == "image"
                    vf_in_f = 0 if vf_still else _quantize_frames(float(vf.get("in_sec") or 0.0), out_fps)
                    local_offset_f = in_frames + (vf_f - offset_f)
                    ET.SubElement(
                        clip_el,
                        "video" if vf_still else "asset-clip",
                        ref=asset_ref_map[vf_fid],
                        lane="2",
                        offset=_frames_to_fcpxml_time(local_offset_f, out_fps),
                        name=f"[Flash] {vf.get('filename') or vf_fid}",
                        start=_frames_to_fcpxml_time(vf_in_f, out_fps),
                        duration=_frames_to_fcpxml_time(vf_dur_f, out_fps),
                    )

        # Attach timeline markers that fall within [offset_f, slot_end_f)
        for m in all_markers:
            m_f = _quantize_frames(float(m["time_sec"]), out_fps) - base_offset_f
            if offset_f <= m_f < slot_end_f:
                local_m_f = in_frames + (m_f - offset_f)
                ET.SubElement(
                    clip_el,
                    "marker",
                    start=_frames_to_fcpxml_time(local_m_f, out_fps),
                    duration=_frames_to_fcpxml_time(1, out_fps),
                    value=str(m["label"]),
                )

        # Add rich clip metadata note for Resolve's Edit Index / Notes column
        prompt_txt = (v1_asset.get("prompt") or "").strip()[:140]
        sc_desc = (v1_asset.get("scene_description") or "").strip()[:120]
        note_parts = [
            f"Muzieksectie: {s.get('section_name', '')}",
            f"Energie: {s.get('energy', '')}/10",
            f"Shot: {v1_asset.get('shot_type', 'unknown')}",
        ]
        if v1_asset.get("scene_label"):
            note_parts.append(f"Scène: {v1_asset.get('scene_label')}")
        if sc_desc:
            note_parts.append(f"Scène-info: {sc_desc}")
        if is_still:
            note_parts.append(f"Still Motion: {s.get('v1_still_motion')}")
        if s.get("is_plot_clip") or s.get("v1_is_plot_clip"):
            note_parts.append("Plot-clip (beschermd)")
        if s.get("effects"):
            fx_names = ", ".join(str(e.get("effect_type") or "") for e in (s.get("effects") or []) if isinstance(e, dict))
            if fx_names:
                note_parts.append(f"Effecten: {fx_names}")
        if prompt_txt:
            note_parts.append(f"Prompt: {prompt_txt}")
        note_el = ET.SubElement(clip_el, "note")
        note_el.text = " | ".join(note_parts)

    _indent_xml(root)
    xml_body = ET.tostring(root, encoding="unicode")
    full_xml = '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + xml_body + "\n"

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(full_xml, encoding="utf-8")
    return out
