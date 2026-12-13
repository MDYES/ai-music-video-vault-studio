"""Spec-compliant @heygen/hyperframes composition builder, CLI bridge & player helper."""
from __future__ import annotations

import hashlib
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
from typing import Any

import config
from still_motion import STILL_MOTION_PROFILES, compute_still_keyframes


def _slug_id(text: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]+", "_", (text or "project")).strip("_")
    return clean or "ai_video_vault"


def _still_css_animation_rules(
    clip_idx: int,
    profile_name: str,
    duration_sec: float,
    subtlety: float = 1.0,
) -> tuple[str, str]:
    """Return (css_keyframes_block, inline_animation_style) ONLY for still images when motion != static_breath."""
    if profile_name == "static_breath":
        return "", "transform:scale(1) translate(0%,0%);"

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
        stops.append(f"  {pct}% {{ transform: scale({sc:.4f}) translate({tx:.3f}%, {ty:.3f}%); }}")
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


def _format_video_media_fragment(src_url: str, in_sec: float, duration_sec: float) -> tuple[str, float, float]:
    """Attach a W3C Media Fragments URI (`#t=in,out`) to a video src."""
    start = round(max(0.0, float(in_sec)), 3)
    dur = max(0.1, float(duration_sec))
    end = round(start + dur, 3)
    if not src_url:
        return "", start, end
    base_src = src_url.split("#", 1)[0]
    return f"{base_src}#t={start:.3f},{end:.3f}", start, end


def _normalize_clip_entries(
    clips: list[dict[str, Any]],
    scenes: list[dict[str, Any]] | None = None,
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
    media_src_map: dict[str, str] | None = None,
    vault_dir: Path | None = None,
) -> list[dict[str, Any]]:
    scene_color_map = {str(s.get("name") or ""): str(s.get("color") or "#22d3ee") for s in (scenes or [])}
    out: list[dict[str, Any]] = []
    cursor_sec = 0.0

    for idx, item in enumerate(clips):
        if "v1_file_id" in item:
            fid = str(item.get("v1_file_id") or f"clip_{idx}")
            fname = str(item.get("v1_filename") or fid)
            mtype = str(item.get("v1_media_type") or "video")
            rel_path = str(item.get("v1_rel_path") or item.get("v1_abs_path") or "")
            scene_lbl = str(item.get("section_name") or item.get("scene_label") or "Hoofdscène")
            dur = max(0.1, float(item.get("duration_sec") or still_sec))
            in_sec = max(0.0, float(item.get("v1_in_sec") or 0.0))
            still_prof = str(still_motion_override or item.get("v1_still_motion") or "drift_push_in")
            subtlety = float(item.get("v1_still_subtlety") or 1.0)
        else:
            fid = str(item.get("file_id") or f"clip_{idx}")
            fname = str(item.get("filename") or fid)
            mtype = str(item.get("media_type") or "video")
            rel_path = str(item.get("rel_path") or item.get("abs_path") or "")
            scene_lbl = str(item.get("scene_label") or "Hoofdscène")
            raw_dur = float(item.get("duration_sec") or 0.0)
            if mtype == "image":
                dur = max(0.2, float(still_sec))
            elif clip_sec is not None and clip_sec > 0:
                dur = min(float(clip_sec), max(0.4, raw_dur)) if raw_dur > 0 else float(clip_sec)
            else:
                dur = max(0.5, raw_dur) if raw_dur > 0 else 2.5
            in_sec = max(0.0, float(item.get("best_in_sec") or 0.0))
            raw_sp = str(item.get("still_motion_preset") or "auto")
            still_prof = str(
                still_motion_override
                or (raw_sp if raw_sp in STILL_MOTION_PROFILES else "drift_push_in")
            )
            subtlety = 1.0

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

        start_sec = round(cursor_sec, 4)
        dur = round(dur, 4)
        in_sec_r = round(in_sec, 3)
        out_sec_r = round(in_sec_r + dur, 3)
        cursor_sec = round(cursor_sec + dur, 4)
        out.append(
            {
                "index": idx,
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
                "scene_label": scene_lbl or "Hoofdscène",
                "scene_color": scene_color_map.get(scene_lbl, "#22d3ee"),
                "still_motion": still_prof if mtype == "image" else "",
                "subtlety": subtlety,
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


MAX_CLIPS_PER_SUBCOMPOSITION = 4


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
    "  }\n"
    "  .hf-media,\n"
    "  .clip video,\n"
    "  .clip img,\n"
    "  video.clip {\n"
    "    width: 100%;\n"
    "    height: 100%;\n"
    "    object-fit: cover;\n"
    "    display: block;\n"
    "    transform-origin: center center;\n"
    "  }\n"
)


def _render_clip_elements(
    group_clips: list[dict[str, Any]],
    time_offset_sec: float = 0.0,
) -> tuple[list[str], list[str]]:
    """Render deterministic clip HTML tags + still-motion CSS keyframes shared by scene & root compositions."""
    css_keyframes: list[str] = []
    clip_tags: list[str] = []
    base_media_style = "width:100%;height:100%;object-fit:cover;display:block;transform-origin:center center;"

    for item in group_clips:
        idx = int(item["index"])
        local_start = round(max(0.0, float(item["start_sec"]) - float(time_offset_sec)), 4)
        dur = round(max(0.1, float(item["duration_sec"])), 4)
        src_url = str(item.get("src") or "")
        fname = str(item["filename"])
        fid = str(item["file_id"])
        mtype = str(item["media_type"])
        in_sec = float(item.get("in_sec") or 0.0)

        if item.get("source_missing") or not src_url:
            expected = str(item.get("source_path") or item.get("rel_path") or "")
            clip_tags.append(
                f'    <div id="clip_{idx}" class="clip hf-missing-media" data-file-id="{escape(fid)}" '
                f'data-missing-source="true" data-expected-path="{escape(expected)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="0"></div>'
            )
            continue

        if mtype == "image":
            still_prof = str(item.get("still_motion") or "drift_push_in")
            if still_prof not in STILL_MOTION_PROFILES:
                still_prof = "drift_push_in"
            kf_css, anim_style = _still_css_animation_rules(
                idx,
                still_prof,
                dur,
                subtlety=float(item.get("subtlety") or 1.0),
            )
            if kf_css:
                css_keyframes.append(kf_css)
            img_style = f"{base_media_style}{anim_style}" if anim_style else base_media_style
            clip_tags.append(
                f'    <div id="clip_{idx}" class="clip" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="0">\n'
                f'      <img class="hf-media hf-still-media" src="{escape(src_url)}" alt="{escape(fname)}" '
                f'style="{escape(img_style)}" />\n'
                f'    </div>'
            )
        else:
            # Video clips play clean (no Ken Burns CSS) with Media Fragment `#t=in,out` + timeline trim attrs
            video_src, trim_in, trim_out = _format_video_media_fragment(src_url, in_sec, dur)
            clip_tags.append(
                f'    <video id="clip_{idx}" class="clip hf-media hf-video-media" '
                f'src="{escape(video_src)}" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="0" '
                f'data-media-start="{trim_in:.3f}" data-in-sec="{trim_in:.3f}" data-out-sec="{trim_out:.3f}" '
                f'muted playsinline preload="auto" '
                f'style="{base_media_style}"></video>'
            )

    return clip_tags, css_keyframes


def _render_scene_subcomposition_html(
    scene_id: str,
    group_clips: list[dict[str, Any]],
    width: int,
    height: int,
) -> tuple[str, float, float]:
    """Build deterministic @heygen/hyperframes scene template (`compositions/<file>.html`)."""
    scene_start = float(group_clips[0]["start_sec"]) if group_clips else 0.0
    last_c = group_clips[-1] if group_clips else {"start_sec": 0.0, "duration_sec": 0.5}
    scene_dur = round(max(0.1, (float(last_c["start_sec"]) + float(last_c["duration_sec"])) - scene_start), 4)

    clip_tags, css_keyframes = _render_clip_elements(group_clips, time_offset_sec=scene_start)
    kf_block = ("\n" + "\n".join(css_keyframes) + "\n") if css_keyframes else ""
    clips_block = "\n".join(clip_tags)
    tmpl = (
        "<template>\n"
        "<style>\n"
        "  #root {\n"
        "    position: relative;\n"
        "    width: 100%;\n"
        "    height: 100%;\n"
        "    background: #000000;\n"
        "    overflow: hidden;\n"
        "  }\n"
        f"{_SHARED_MEDIA_CSS}"
        f"{kf_block}"
        "</style>\n"
        f'<div id="root" data-composition-id="{escape(scene_id)}" data-start="0" '
        f'data-duration="{scene_dur:.4f}" data-width="{int(width)}" data-height="{int(height)}">\n'
        f"{clips_block}\n"
        "</div>\n"
        "</template>\n"
    )
    return tmpl, scene_start, scene_dur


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
) -> tuple[str, dict[str, Any]]:
    """Build deterministic @heygen/hyperframes root composition HTML (zero wall-clock APIs)."""
    comp_id = _slug_id(project_name)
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
        )
    )
    total_dur = round(
        max(0.1, sum(float(c["duration_sec"]) for c in entries) if entries else 0.1),
        4,
    )

    mount_lines: list[str] = []
    css_keyframes: list[str] = []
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
        mount_lines, css_keyframes = _render_clip_elements(entries, time_offset_sec=0.0)

    audio_src = str(audio_rel_path or "").strip()
    audio_line = ""
    if audio_src:
        audio_line = (
            f'    <audio id="master-audio" class="hf-audio-media" src="{escape(audio_src)}" '
            f'data-start="0.0000" data-hf-media-start-basis="local" '
            f'data-duration="{total_dur:.4f}" data-track-index="1" preload="auto"></audio>\n'
        )

    kf_block = ("\n" + "\n".join(css_keyframes) + "\n") if css_keyframes else ""
    mounts_block = "\n".join(mount_lines)
    root_html = f"""<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{escape(project_name)} — HyperFrames</title>
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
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
{_SHARED_MEDIA_CSS}{kf_block}</style>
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
       data-fps="{int(fps)}">
{mounts_block}
{audio_line}  </div>
</body>
</html>
"""
    missing_files, warnings = _collect_missing_entries(entries)
    manifest: dict[str, Any] = {
        "schema": "hyperframes-composition-v2",
        "composition_id": "root",
        "project_name": project_name,
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "total_duration_sec": total_dur,
        "audio_src": audio_src,
        "clips": entries,
        "missing_files": missing_files,
        "warnings": warnings,
    }
    return root_html, manifest


def _cleanup_export_dirs(assets_dir: Path, comps_dir: Path) -> None:
    """Remove stale `compositions/scene_*.html` & `*_part*.html`, symlinks, and previous generated/audio assets before re-export."""
    stale_comps = {
        *comps_dir.glob("scene_*.html"),
        *comps_dir.glob("*_part*.html"),
    }
    for old_comp in stale_comps:
        try:
            old_comp.unlink()
        except OSError:
            pass

    generated_asset_re = re.compile(r"^\d{3}_.+_[0-9a-f]{6}\.[^.]+$")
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
    forbidden = {
        code_dir,
        code_dir.parent,
        catalog_dir,
        cfg_vault_dir,
        v_dir,
        v_dir / "_catalog",
    }
    if resolved in forbidden or resolved in catalog_dir.parents or resolved in code_dir.parents:
        raise ValueError(
            f"Ongeldige HyperFrames exportmap '{resolved}': exporteren of opschonen in '_catalog/' "
            f"of de Vault-root is niet toegestaan. Gebruik bijv. '{config.HYPERFRAMES_STUDIO_DIR}'."
        )


def export_hyperframes_project(
    clips: list[dict[str, Any]],
    out_dir: Path | None = None,
    vault_dir: Path | None = None,
    scenes: list[dict[str, Any]] | None = None,
    project_name: str = "AI_Video_Vault",
    width: int = 1920,
    height: int = 1080,
    fps: int = 24,
    audio_src_path: Path | None = None,
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
) -> dict[str, Any]:
    """Export clips + audio as a full @heygen/hyperframes project (`index.html`, `hyperframes.json`, `compositions/`, `assets/`)."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    if out_dir is None:
        default_dir = (v_dir / "05_exports" / "hyperframes_studio") if vault_dir is not None else config.HYPERFRAMES_STUDIO_DIR
        target_dir = default_dir.expanduser().resolve()
    else:
        target_dir = Path(out_dir).expanduser().resolve()
    _validate_export_target_dir(target_dir, v_dir)
    assets_dir = target_dir / "assets"
    comps_dir = target_dir / "compositions"
    assets_dir.mkdir(parents=True, exist_ok=True)
    comps_dir.mkdir(parents=True, exist_ok=True)

    _cleanup_export_dirs(assets_dir, comps_dir)

    media_src_map: dict[str, str] = {}
    for idx, item in enumerate(clips):
        fid = str(item.get("v1_file_id") or item.get("file_id") or f"clip_{idx}")
        rel = str(item.get("v1_rel_path") or item.get("rel_path") or item.get("v1_abs_path") or item.get("abs_path") or "")
        if not rel or fid in media_src_map:
            continue
        src_p = _resolve_clip_source_path(rel, vault_dir=v_dir)
        if src_p is None or not src_p.is_file():
            continue
        safe_stem = _slug_id(src_p.stem)[:40]
        short_h = hashlib.sha1(fid.encode("utf-8")).hexdigest()[:6]
        link_name = f"{idx + 1:03d}_{safe_stem}_{short_h}{src_p.suffix.lower()}"
        dest_link = assets_dir / link_name
        _link_or_copy_asset(src_p.resolve(), dest_link)
        media_src_map[fid] = f"assets/{link_name}"

    audio_rel = ""
    audio_missing = False
    extra_warnings: list[str] = []
    if audio_src_path is not None:
        a_cand = Path(audio_src_path).expanduser()
        if not a_cand.is_absolute() and not a_cand.is_file():
            a_cand = v_dir / a_cand
        if a_cand.is_file():
            a_src = a_cand.resolve()
            a_name = f"audio_master{a_src.suffix.lower()}"
            a_dest = assets_dir / a_name
            _link_or_copy_asset(a_src, a_dest)
            audio_rel = f"assets/{a_name}"
        else:
            audio_missing = True
            extra_warnings.append(f"Audiobestand niet gevonden op schijf: {a_cand}")

    entries = _normalize_clip_entries(
        clips,
        scenes=scenes,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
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
            width=int(width),
            height=int(height),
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
            }
        )

    root_html, manifest = build_hyperframes_composition_html(
        clips,
        scenes=scenes,
        project_name=project_name,
        width=width,
        height=height,
        fps=fps,
        audio_rel_path=audio_rel,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
        media_src_map=media_src_map,
        subcompositions=subcompositions,
        vault_dir=v_dir,
        normalized_entries=entries,
    )

    missing_files = list(manifest.get("missing_files") or [])
    warnings = [*list(manifest.get("warnings") or []), *extra_warnings]
    manifest["warnings"] = warnings

    error_msg = ""
    if missing_files and len(missing_files) == len(entries):
        error_msg = f"Geen geldige bronbestanden gevonden ({len(missing_files)} clip(s) ontbreken op schijf)."
    elif missing_files:
        error_msg = f"{len(missing_files)} van {len(entries)} bronbestand(en) ontbreken op schijf."
    elif audio_missing:
        error_msg = extra_warnings[0]

    hf_json = {
        "name": project_name,
        "version": 1,
        "entry": "index.html",
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "duration": manifest["total_duration_sec"],
        "assetsDir": "assets",
        "audio": audio_rel,
        "compositions": subcompositions,
    }

    index_path = target_dir / "index.html"
    hf_json_path = target_dir / "hyperframes.json"
    manifest_path = target_dir / "hyperframes_manifest.json"
    index_path.write_text(root_html, encoding="utf-8")
    hf_json_path.write_text(json.dumps(hf_json, indent=2, ensure_ascii=False), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "ok": not missing_files and not audio_missing,
        "error": error_msg,
        "warnings": warnings,
        "missing_files": missing_files,
        "missing_count": len(missing_files),
        "audio_missing": audio_missing,
        "audio_src": audio_rel,
        "out_dir": str(target_dir),
        "index_html": str(index_path),
        "hyperframes_json": str(hf_json_path),
        "manifest": str(manifest_path),
        "compositions": comp_files,
        "scene_count": len(subcompositions),
        "clip_count": len(manifest["clips"]),
        "valid_clip_count": len(manifest["clips"]) - len(missing_files),
        "total_duration_sec": manifest["total_duration_sec"],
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


def resolve_hyperframes_project_dir(project_dir: Path | str | None = None) -> Path:
    """Resolve a safe HyperFrames studio project dir, never returning `_catalog` or the Vault root."""
    default_dir = config.HYPERFRAMES_STUDIO_DIR.expanduser().resolve()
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
) -> tuple[bool, str] | dict[str, Any]:
    """Launch official `npx hyperframes preview` against `project_dir`, cleanly handling busy ports.

    Returns `(ok, url_or_error)` by default for UI backwards compatibility, or a dict with
    `ok`, `url`, `message`, `port`, and `log_path` when `return_dict=True`.
    """
    import time

    def _finish(
        ok: bool,
        message: str,
        chosen_port: int | None = None,
        log_path: Path | None = None,
    ) -> tuple[bool, str] | dict[str, Any]:
        if return_dict:
            return {
                "ok": ok,
                "url": message if ok else "",
                "message": message,
                "port": chosen_port,
                "log_path": str(log_path) if log_path is not None else "",
            }
        return ok, message

    target_dir = resolve_hyperframes_project_dir(project_dir)
    target_dir.mkdir(parents=True, exist_ok=True)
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


def render_with_hyperframes_cli(
    project_dir: Path | None,
    output_mp4: Path,
    quality: str | None = None,
) -> tuple[bool, str]:
    """Render deterministic MP4 from a HyperFrames project using `npx hyperframes render`."""
    rt = detect_hyperframes_runtime()
    if not rt["ready"] or not rt["ffmpeg_bin"]:
        missing: list[str] = []
        if not rt["ready"]:
            missing.append("Node.js 22+ (`brew install node`)")
        if not rt["ffmpeg_bin"]:
            missing.append("FFmpeg (`brew install ffmpeg`)")
        return (
            False,
            "HyperFrames render vereist " + " & ".join(missing) + ".",
        )
    p_dir = resolve_hyperframes_project_dir(project_dir)
    out_p = Path(output_mp4).expanduser().resolve()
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
            return True, str(out_p)
        err = (proc.stderr or proc.stdout or "").strip()
        return False, f"HyperFrames render fout: {err[:300]}"
    except Exception as exc:
        return False, f"HyperFrames render uitzondering: {exc}"
