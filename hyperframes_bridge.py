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
    inline_anim = f"animation: {kf_name} {max(0.2, duration_sec):.3f}s ease-in-out forwards; transform-origin: center center;"
    return css_block, inline_anim


def _normalize_clip_entries(
    clips: list[dict[str, Any]],
    scenes: list[dict[str, Any]] | None = None,
    clip_sec: float | None = None,
    still_sec: float = 2.0,
    still_motion_override: str | None = None,
    media_src_map: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    scene_color_map = {str(s.get("name") or ""): str(s.get("color") or "#22d3ee") for s in (scenes or [])}
    out: list[dict[str, Any]] = []
    cursor_sec = 0.0

    for idx, item in enumerate(clips):
        if "v1_file_id" in item:
            fid = str(item.get("v1_file_id") or f"clip_{idx}")
            fname = str(item.get("v1_filename") or fid)
            mtype = str(item.get("v1_media_type") or "video")
            rel_path = str(item.get("v1_rel_path") or "")
            scene_lbl = str(item.get("section_name") or item.get("scene_label") or "Hoofdscène")
            dur = max(0.1, float(item.get("duration_sec") or still_sec))
            in_sec = max(0.0, float(item.get("v1_in_sec") or 0.0))
            still_prof = str(still_motion_override or item.get("v1_still_motion") or "drift_push_in")
            subtlety = float(item.get("v1_still_subtlety") or 1.0)
        else:
            fid = str(item.get("file_id") or f"clip_{idx}")
            fname = str(item.get("filename") or fid)
            mtype = str(item.get("media_type") or "video")
            rel_path = str(item.get("rel_path") or "")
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

        src_url = (media_src_map or {}).get(fid) or rel_path or fname
        start_sec = round(cursor_sec, 4)
        dur = round(dur, 4)
        cursor_sec = round(cursor_sec + dur, 4)
        out.append(
            {
                "index": idx,
                "file_id": fid,
                "filename": fname,
                "media_type": mtype,
                "src": src_url,
                "start_sec": start_sec,
                "duration_sec": dur,
                "in_sec": round(in_sec, 3),
                "scene_label": scene_lbl or "Hoofdscène",
                "scene_color": scene_color_map.get(scene_lbl, "#22d3ee"),
                "still_motion": still_prof if mtype == "image" else "",
                "subtlety": subtlety,
            }
        )
    return out


def _group_consecutive_scenes(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    groups: list[dict[str, Any]] = []
    for clip in entries:
        lbl = str(clip.get("scene_label") or "Hoofdscène")
        if not groups or groups[-1]["label"] != lbl:
            groups.append(
                {
                    "label": lbl,
                    "color": clip.get("scene_color") or "#22d3ee",
                    "clips": [clip],
                }
            )
        else:
            groups[-1]["clips"].append(clip)
    return groups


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

    css_keyframes: list[str] = []
    clip_tags: list[str] = []
    for item in group_clips:
        idx = int(item["index"])
        local_start = round(max(0.0, float(item["start_sec"]) - scene_start), 4)
        dur = round(max(0.1, float(item["duration_sec"])), 4)
        src_url = str(item["src"])
        fname = str(item["filename"])
        fid = str(item["file_id"])
        mtype = str(item["media_type"])
        in_sec = float(item["in_sec"])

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
            clip_tags.append(
                f'    <div id="clip_{idx}" class="clip" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="0">\n'
                f'      <img class="hf-media hf-still-media" src="{escape(src_url)}" alt="{escape(fname)}" '
                f'style="width:100%;height:100%;object-fit:cover;{escape(anim_style)}" />\n'
                f'    </div>'
            )
        else:
            # Video clips play clean as generated without Ken Burns CSS animations
            clip_tags.append(
                f'    <video id="clip_{idx}" class="clip hf-media hf-video-media" '
                f'src="{escape(src_url)}" data-file-id="{escape(fid)}" '
                f'data-start="{local_start:.4f}" data-hf-media-start-basis="local" '
                f'data-duration="{dur:.4f}" data-track-index="0" '
                f'data-in-sec="{in_sec:.3f}" muted playsinline preload="auto" '
                f'style="width:100%;height:100%;object-fit:cover;"></video>'
            )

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
        "  .clip {\n"
        "    position: absolute;\n"
        "    inset: 0;\n"
        "  }\n"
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
) -> tuple[str, dict[str, Any]]:
    """Build deterministic @heygen/hyperframes root composition HTML (zero wall-clock APIs)."""
    comp_id = _slug_id(project_name)
    entries = _normalize_clip_entries(
        clips,
        scenes=scenes,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
        media_src_map=media_src_map,
    )
    total_dur = round(
        max(0.1, sum(float(c["duration_sec"]) for c in entries) if entries else 0.1),
        4,
    )

    mount_lines: list[str] = []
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
        for item in entries:
            idx = int(item["index"])
            if item["media_type"] == "image":
                mount_lines.append(
                    f'    <div id="clip_{idx}" class="clip" data-start="{item["start_sec"]:.4f}" '
                    f'data-duration="{item["duration_sec"]:.4f}" data-track-index="0">'
                    f'<img class="hf-media hf-still-media" src="{escape(str(item["src"]))}" '
                    f'alt="{escape(str(item["filename"]))}" style="width:100%;height:100%;object-fit:cover;" /></div>'
                )
            else:
                mount_lines.append(
                    f'    <video id="clip_{idx}" class="clip hf-media hf-video-media" '
                    f'src="{escape(str(item["src"]))}" data-start="{item["start_sec"]:.4f}" '
                    f'data-duration="{item["duration_sec"]:.4f}" data-track-index="0" '
                    f'muted playsinline preload="auto" style="width:100%;height:100%;object-fit:cover;"></video>'
                )

    audio_line = ""
    if audio_rel_path:
        audio_line = (
            f'    <audio id="master-audio" src="{escape(audio_rel_path)}" '
            f'data-start="0" data-duration="{total_dur:.4f}" preload="auto"></audio>\n'
        )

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
  .clip {{
    position: absolute;
    inset: 0;
  }}
</style>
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
    manifest: dict[str, Any] = {
        "schema": "hyperframes-composition-v2",
        "composition_id": "root",
        "project_name": project_name,
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "total_duration_sec": total_dur,
        "audio_src": audio_rel_path,
        "clips": entries,
    }
    return root_html, manifest


def export_hyperframes_project(
    clips: list[dict[str, Any]],
    out_dir: Path,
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
    target_dir = Path(out_dir).expanduser().resolve()
    assets_dir = target_dir / "assets"
    comps_dir = target_dir / "compositions"
    assets_dir.mkdir(parents=True, exist_ok=True)
    comps_dir.mkdir(parents=True, exist_ok=True)

    media_src_map: dict[str, str] = {}
    for idx, item in enumerate(clips):
        fid = str(item.get("v1_file_id") or item.get("file_id") or f"clip_{idx}")
        rel = str(item.get("v1_rel_path") or item.get("rel_path") or "")
        if not rel or fid in media_src_map:
            continue
        src_p = v_dir / rel
        if not src_p.exists():
            continue
        safe_stem = _slug_id(src_p.stem)[:40]
        short_h = hashlib.sha1(fid.encode("utf-8")).hexdigest()[:6]
        link_name = f"{idx + 1:03d}_{safe_stem}_{short_h}{src_p.suffix.lower()}"
        dest_link = assets_dir / link_name
        if not dest_link.exists():
            try:
                rel_target = os.path.relpath(src_p, start=assets_dir)
                os.symlink(rel_target, dest_link)
            except Exception:
                shutil.copy2(str(src_p), str(dest_link))
        media_src_map[fid] = f"assets/{link_name}"

    audio_rel = ""
    if audio_src_path is not None and Path(audio_src_path).exists():
        a_src = Path(audio_src_path).resolve()
        a_name = f"audio_master{a_src.suffix.lower()}"
        a_dest = assets_dir / a_name
        if not a_dest.exists():
            try:
                rel_a = os.path.relpath(a_src, start=assets_dir)
                os.symlink(rel_a, a_dest)
            except Exception:
                shutil.copy2(str(a_src), str(a_dest))
        audio_rel = f"assets/{a_name}"

    entries = _normalize_clip_entries(
        clips,
        scenes=scenes,
        clip_sec=clip_sec,
        still_sec=still_sec,
        still_motion_override=still_motion_override,
        media_src_map=media_src_map,
    )
    scene_groups = _group_consecutive_scenes(entries)
    subcompositions: list[dict[str, Any]] = []
    comp_files: list[str] = []

    for g_idx, grp in enumerate(scene_groups, start=1):
        s_slug = _slug_id(grp["label"]).lower()[:32]
        scene_id = f"scene_{g_idx:02d}_{s_slug}"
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
                "label": grp["label"],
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
    )

    hf_json = {
        "name": project_name,
        "version": 1,
        "entry": "index.html",
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "duration": manifest["total_duration_sec"],
        "assetsDir": "assets",
        "compositions": subcompositions,
    }

    index_path = target_dir / "index.html"
    hf_json_path = target_dir / "hyperframes.json"
    manifest_path = target_dir / "hyperframes_manifest.json"
    index_path.write_text(root_html, encoding="utf-8")
    hf_json_path.write_text(json.dumps(hf_json, indent=2, ensure_ascii=False), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "out_dir": str(target_dir),
        "index_html": str(index_path),
        "hyperframes_json": str(hf_json_path),
        "manifest": str(manifest_path),
        "compositions": comp_files,
        "scene_count": len(subcompositions),
        "clip_count": len(manifest["clips"]),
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
    """Return True if something is currently listening on 127.0.0.1:<port>."""
    try:
        with socket.create_connection(("127.0.0.1", int(port)), timeout=0.25):
            return True
    except OSError:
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


def _stop_stale_hyperframes_on_port(port: int, wait_sec: float = 1.5) -> bool:
    """Gracefully terminate a leftover `hyperframes` server listening on `port` (never kills unrelated apps)."""
    import time

    try:
        lsof_proc = subprocess.run(
            ["lsof", "-ti", f"tcp:{int(port)}", "-sTCP:LISTEN"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
    except Exception:
        return not _is_local_port_open(port)

    pids = [tok.strip() for tok in (lsof_proc.stdout or "").splitlines() if tok.strip().isdigit()]
    stopped_any = False
    for pid_str in pids:
        try:
            ps_proc = subprocess.run(
                ["ps", "-p", pid_str, "-o", "command="],
                capture_output=True,
                text=True,
                timeout=3,
                check=False,
            )
            cmd_line = (ps_proc.stdout or "").lower()
            if "hyperframes" in cmd_line:
                os.kill(int(pid_str), signal.SIGTERM)
                stopped_any = True
        except Exception:
            continue

    if stopped_any:
        deadline = time.time() + max(0.2, float(wait_sec))
        while time.time() < deadline:
            if not _is_local_port_open(port):
                return True
            time.sleep(0.1)
    return not _is_local_port_open(port)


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


def launch_hyperframes_studio(project_dir: Path, port: int = 3173) -> tuple[bool, str]:
    """Launch official `npx hyperframes preview` against `project_dir`, cleanly handling busy ports."""
    import time

    rt = detect_hyperframes_runtime()
    if not rt["ready"]:
        found = f" (gevonden Node {rt['node_version']})" if rt.get("node_version") else ""
        return (
            False,
            f"HyperFrames CLI vereist Node.js 22+{found} — installeer op Mac via: brew install node. "
            f"Projectbestanden staan al wel klaar in: {project_dir}",
        )
    p_dir = Path(project_dir).expanduser().resolve()
    env = _build_runtime_env(rt)
    cmd_base = _hyperframes_cmd_base(rt)
    target_port = int(port)
    if _is_local_port_open(target_port):
        if not _stop_stale_hyperframes_on_port(target_port):
            target_port = _find_free_port(target_port + 1)

    def _run_bg_preview(use_port: int) -> tuple[subprocess.CompletedProcess[str], str]:
        pr = subprocess.run(
            [*cmd_base, "preview", "--background", "--port", str(int(use_port))],
            cwd=str(p_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=45,
            check=False,
        )
        out_txt = f"{pr.stdout or ''}\n{pr.stderr or ''}".strip()
        return pr, out_txt

    try:
        proc, combined = _run_bg_preview(target_port)
        m = re.search(r"https?://localhost:\d+[^\s\"']*", combined)
        if m:
            return True, m.group(0)
        if proc.returncode == 0:
            return True, f"http://localhost:{target_port}/#project/{p_dir.name}"

        lower = combined.lower()
        if any(tok in lower for tok in ("eaddrinuse", "address already in use", "already in use", "port is in use")):
            target_port = _find_free_port(target_port + 1)
            proc, combined = _run_bg_preview(target_port)
            m = re.search(r"https?://localhost:\d+[^\s\"']*", combined)
            if m:
                return True, m.group(0)
            if proc.returncode == 0:
                return True, f"http://localhost:{target_port}/#project/{p_dir.name}"
            lower = combined.lower()

        if proc.returncode == 2 or any(tok in lower for tok in ("unknown option", "unknown flag", "--background")):
            for extra_args in (["--port", str(target_port)], []):
                bg_proc = subprocess.Popen(
                    [*cmd_base, "preview", *extra_args],
                    cwd=str(p_dir),
                    env=env,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    start_new_session=True,
                )
                time.sleep(1.5)
                if bg_proc.poll() is None:
                    active_port = target_port if extra_args else 3173
                    return True, f"http://localhost:{active_port}/#project/{p_dir.name}"
                err_txt = ""
                if bg_proc.stderr is not None:
                    try:
                        err_txt = bg_proc.stderr.read().decode("utf-8", errors="ignore").strip()
                    except Exception:
                        pass
                if extra_args and any(tok in err_txt.lower() for tok in ("unknown option", "unknown flag", "--port")):
                    continue
                if err_txt:
                    combined = err_txt
                    break
        return False, f"HyperFrames Studio startfout: {combined[:280]}"
    except Exception as exc:
        return False, f"Kon HyperFrames CLI niet starten: {exc}"


def render_with_hyperframes_cli(
    project_dir: Path,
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
    p_dir = Path(project_dir).expanduser().resolve()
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


def render_hyperframes_player_html(
    video_src: str,
    poster_src: str = "",
    title: str = "",
    subtitle: str = "",
    media_type: str = "video",
    autoplay: bool = False,
    loop: bool = True,
    muted: bool = True,
) -> str:
    """Return a clean HyperFrames player HTML snippet with offline HTML5 fallback."""
    uid = hashlib.sha1(f"{video_src}|{title}".encode("utf-8")).hexdigest()[:8]
    if media_type == "image":
        img_src = video_src or poster_src
        return (
            f"<div class='hf-player-shell' id='hf-shell-{uid}' "
            f"style='background:#0a0a0a;border:1px solid #2a2a2a;border-radius:8px;overflow:hidden;'>"
            f"<img src='{escape(img_src)}' alt='{escape(title)}' style='width:100%;display:block;max-height:360px;object-fit:contain;background:#050505;' />"
            f"</div>"
        )

    attrs = ["controls", "playsinline"]
    if autoplay:
        attrs.append("autoplay")
    if loop:
        attrs.append("loop")
    if muted:
        attrs.append("muted")
    if poster_src:
        attrs.append(f"poster='{escape(poster_src)}'")
    attr_str = " ".join(attrs)

    return (
        f"<div class='hf-player-shell' id='hf-shell-{uid}' "
        f"style='background:#0a0a0a;border:1px solid #2a2a2a;border-radius:8px;overflow:hidden;'>"
        f"<hyperframes-player id='hf-el-{uid}' type='video/mp4' src='{escape(video_src)}' {attr_str} "
        f"style='width:100%;display:block;aspect-ratio:16/9;'></hyperframes-player>"
        f"<video id='hf-fb-{uid}' src='{escape(video_src)}' {attr_str} "
        f"style='width:100%;display:none;aspect-ratio:16/9;background:#050505;'></video>"
        f"<script>(function(){{var s=document.createElement('script');s.src='https://cdn.jsdelivr.net/npm/@hyperframes/player/dist/hyperframes-player.global.js';"
        f"function useFb(){{var hp=document.getElementById('hf-el-{uid}'),fb=document.getElementById('hf-fb-{uid}');if(hp)hp.style.display='none';if(fb)fb.style.display='block';}}"
        f"s.onerror=useFb;document.head.appendChild(s);"
        f"setTimeout(function(){{if(!window.customElements||!window.customElements.get('hyperframes-player'))useFb();}},900);}})();</script>"
        f"</div>"
    )
