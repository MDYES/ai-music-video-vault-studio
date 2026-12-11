"""HyperFrames HTML composition bridge & player helper for AI Video Vault Studio."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from html import escape
from pathlib import Path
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
        # CSS translate percentages align visually with still_motion pan/tilt direction
        tx = round(-float(kf["pos_x"]) / max(1.0, sc), 3)
        ty = round(float(kf["pos_y"]) / max(1.0, sc), 3)
        stops.append(f"  {pct}% {{ transform: scale({sc:.4f}) translate({tx:.3f}%, {ty:.3f}%); }}")
    css_block = f"@keyframes {kf_name} {{\n" + "\n".join(stops) + "\n}"
    inline_anim = f"animation: {kf_name} {max(0.2, duration_sec):.3f}s ease-in-out forwards; transform-origin: center center;"
    return css_block, inline_anim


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
) -> tuple[str, dict[str, Any]]:
    """Build deterministic HyperFrames composition HTML (videos untouched, optional Ken Burns on stills only)."""
    comp_id = _slug_id(project_name)
    scene_color_map = {str(s.get("name") or ""): str(s.get("color") or "#22d3ee") for s in (scenes or [])}

    timeline_clips: list[dict[str, Any]] = []
    css_keyframes: list[str] = []
    clip_divs: list[str] = []
    cursor_sec = 0.0

    for idx, item in enumerate(clips):
        # Support both raw media_assets dicts and Director timeline slot dicts
        if "v1_file_id" in item:
            fid = str(item.get("v1_file_id") or f"clip_{idx}")
            fname = str(item.get("v1_filename") or fid)
            mtype = str(item.get("v1_media_type") or "video")
            rel_path = str(item.get("v1_rel_path") or "")
            scene_lbl = str(item.get("section_name") or item.get("scene_label") or "")
            dur = max(0.1, float(item.get("duration_sec") or still_sec))
            in_sec = max(0.0, float(item.get("v1_in_sec") or 0.0))
            still_prof = str(
                still_motion_override
                or item.get("v1_still_motion")
                or "drift_push_in"
            )
            subtlety = float(item.get("v1_still_subtlety") or 1.0)
        else:
            fid = str(item.get("file_id") or f"clip_{idx}")
            fname = str(item.get("filename") or fid)
            mtype = str(item.get("media_type") or "video")
            rel_path = str(item.get("rel_path") or "")
            scene_lbl = str(item.get("scene_label") or "")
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
        sc_color = scene_color_map.get(scene_lbl, "#22d3ee")

        if mtype == "image":
            if still_prof not in STILL_MOTION_PROFILES:
                still_prof = "drift_push_in"
            kf_css, anim_style = _still_css_animation_rules(idx, still_prof, dur, subtlety=subtlety)
            if kf_css:
                css_keyframes.append(kf_css)
            media_tag = (
                f'<img class="hf-media hf-still-media" src="{escape(src_url)}" alt="{escape(fname)}" '
                f'style="width:100%;height:100%;object-fit:cover;{escape(anim_style)}" />'
            )
            motion_used = still_prof
        else:
            # Video clips play cleanly as generated — never apply artificial Ken Burns transforms.
            media_tag = (
                f'<video class="hf-media hf-video-media" src="{escape(src_url)}" '
                f'data-in-sec="{in_sec:.3f}" muted playsinline preload="auto" '
                f'style="width:100%;height:100%;object-fit:cover;"></video>'
            )
            motion_used = ""

        clip_divs.append(
            f'      <div class="hf-clip" data-clip-index="{idx}" data-file-id="{escape(fid)}" '
            f'data-media-type="{escape(mtype)}" data-start="{start_sec:.4f}" data-duration="{dur:.4f}" '
            f'data-in-sec="{in_sec:.3f}" data-track-index="0" data-scene="{escape(scene_lbl)}" '
            f'data-scene-color="{escape(sc_color)}" data-label="{escape(fname)}">\n'
            f'        {media_tag}\n'
            f'      </div>'
        )
        timeline_clips.append(
            {
                "index": idx,
                "file_id": fid,
                "filename": fname,
                "media_type": mtype,
                "src": src_url,
                "start_sec": start_sec,
                "duration_sec": dur,
                "in_sec": round(in_sec, 3),
                "scene_label": scene_lbl,
                "still_motion": motion_used,
            }
        )

    total_dur = round(max(0.1, cursor_sec), 4)
    audio_tag = ""
    if audio_rel_path:
        audio_tag = (
            f'      <audio id="hf-master-audio" data-start="0" data-duration="{total_dur:.4f}" '
            f'src="{escape(audio_rel_path)}" preload="auto"></audio>\n'
        )

    kf_block = "\n".join(css_keyframes)
    clips_block = "\n".join(clip_divs)
    manifest = {
        "schema": "hyperframes-composition-v1",
        "composition_id": comp_id,
        "project_name": project_name,
        "width": int(width),
        "height": int(height),
        "fps": int(fps),
        "total_duration_sec": total_dur,
        "audio_src": audio_rel_path or "",
        "clips": timeline_clips,
    }
    manifest_json = json.dumps(manifest, ensure_ascii=False).replace("</", "<\\/")

    html = f"""<!DOCTYPE html>
<html lang="nl">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>{escape(project_name)} — HyperFrames Composition</title>
<style>
  :root {{
    --bg: #0a0a0a;
    --surface: #141414;
    --surface2: #1a1a1a;
    --border: #2a2a2a;
    --text: #e5e5e5;
    --muted: #a0a0a0;
    --cyan: #22d3ee;
    --amber: #f59e0b;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    background: var(--bg);
    color: var(--text);
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
    min-height: 100vh;
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 18px;
  }}
  .hf-topbar {{
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 10px 14px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
  }}
  .hf-brand {{ font-weight: 600; font-size: 0.95rem; color: #f5f5f5; }}
  .hf-meta {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.78rem; color: var(--muted); }}
  .hf-stage-wrap {{
    display: flex;
    justify-content: center;
    background: #050505;
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px;
  }}
  #composition {{
    position: relative;
    width: 100%;
    max-width: 1080px;
    aspect-ratio: {int(width)} / {int(height)};
    background: #000000;
    overflow: hidden;
    border-radius: 6px;
  }}
  .hf-clip {{
    position: absolute;
    inset: 0;
    opacity: 0;
    pointer-events: none;
  }}
  .hf-clip.hf-active {{
    opacity: 1;
    pointer-events: auto;
  }}
  .hf-controls {{
    display: flex;
    flex-direction: column;
    gap: 10px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 12px 14px;
  }}
  .hf-ctrl-row {{
    display: flex;
    align-items: center;
    gap: 12px;
  }}
  .hf-btn {{
    background: #22d3ee;
    color: #04131a;
    border: none;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: 600;
    font-size: 0.82rem;
    cursor: pointer;
  }}
  #hf-scrubber {{ flex: 1; accent-color: #22d3ee; cursor: pointer; }}
  .hf-timecode {{ font-family: 'IBM Plex Mono', monospace; font-size: 0.80rem; color: var(--cyan); min-width: 130px; text-align: right; }}
  .hf-strip {{
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
  }}
  .hf-pill {{
    background: var(--surface2);
    border: 1px solid var(--border);
    color: var(--text);
    border-radius: 6px;
    padding: 5px 9px;
    font-size: 0.75rem;
    font-family: 'IBM Plex Mono', monospace;
    cursor: pointer;
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }}
  .hf-pill.active {{
    border: 2px solid var(--cyan);
    background: #0f252e;
    color: #ffffff;
  }}
{kf_block}
</style>
</head>
<body>
  <div class="hf-topbar">
    <div class="hf-brand">⚡ HyperFrames Studio Export — {escape(project_name)}</div>
    <div class="hf-meta">{int(width)}×{int(height)} · {int(fps)} fps · {len(timeline_clips)} clips · {total_dur:.1f}s</div>
  </div>

  <div class="hf-stage-wrap">
    <div id="composition" class="hf-composition"
         data-composition-id="{escape(comp_id)}"
         data-project="{escape(project_name)}"
         data-width="{int(width)}"
         data-height="{int(height)}"
         data-fps="{int(fps)}"
         data-duration="{total_dur:.4f}">
{clips_block}
{audio_tag}    </div>
  </div>

  <div class="hf-controls">
    <div class="hf-ctrl-row">
      <button id="hf-play-btn" class="hf-btn" type="button">▶ Afspelen</button>
      <input id="hf-scrubber" type="range" min="0" max="{total_dur:.4f}" step="0.04" value="0" />
      <span id="hf-timecode" class="hf-timecode">0.00s / {total_dur:.2f}s</span>
    </div>
    <div id="hf-strip" class="hf-strip"></div>
  </div>

<script>
(function() {{
  const MANIFEST = {manifest_json};
  const clipEls = Array.from(document.querySelectorAll(".hf-clip"));
  const playBtn = document.getElementById("hf-play-btn");
  const scrubber = document.getElementById("hf-scrubber");
  const timecode = document.getElementById("hf-timecode");
  const strip = document.getElementById("hf-strip");
  const audioEl = document.getElementById("hf-master-audio");

  let playing = false;
  let currentT = 0;
  let lastTick = null;
  let activeIdx = -1;

  function renderStrip() {{
    strip.innerHTML = "";
    MANIFEST.clips.forEach(function(c, idx) {{
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "hf-pill" + (idx === activeIdx ? " active" : "");
      btn.textContent = "#" + (idx + 1) + " " + (c.media_type === "image" ? "📷" : "🎬") + " " + c.filename.slice(0, 20) + " (" + c.duration_sec.toFixed(1) + "s)";
      btn.addEventListener("click", function() {{ seekTo(c.start_sec); }});
      strip.appendChild(btn);
    }});
  }}

  function syncFrame(t) {{
    currentT = Math.max(0, Math.min(MANIFEST.total_duration_sec, t));
    scrubber.value = String(currentT);
    timecode.textContent = currentT.toFixed(2) + "s / " + MANIFEST.total_duration_sec.toFixed(2) + "s";

    let nextIdx = -1;
    for (let i = 0; i < MANIFEST.clips.length; i++) {{
      const c = MANIFEST.clips[i];
      if (currentT >= c.start_sec && (currentT < c.start_sec + c.duration_sec || i === MANIFEST.clips.length - 1)) {{
        nextIdx = i;
        break;
      }}
    }}

    if (nextIdx !== activeIdx) {{
      if (activeIdx >= 0 && clipEls[activeIdx]) {{
        clipEls[activeIdx].classList.remove("hf-active");
        const oldV = clipEls[activeIdx].querySelector("video");
        if (oldV) oldV.pause();
      }}
      activeIdx = nextIdx;
      if (activeIdx >= 0 && clipEls[activeIdx]) {{
        clipEls[activeIdx].classList.add("hf-active");
        const v = clipEls[activeIdx].querySelector("video");
        if (v) {{
          const c = MANIFEST.clips[activeIdx];
          const targetLocal = Math.max(0, (c.in_sec || 0) + (currentT - c.start_sec));
          try {{ v.currentTime = targetLocal; }} catch (_e) {{}}
          if (playing) v.play().catch(function() {{}});
        }}
      }}
      Array.from(strip.children).forEach(function(el, i) {{
        el.classList.toggle("active", i === activeIdx);
      }});
    }}
  }}

  function seekTo(t) {{
    syncFrame(t);
    if (audioEl) {{
      try {{ audioEl.currentTime = currentT; }} catch (_e) {{}}
    }}
  }}

  function rafStep(ts) {{
    if (!playing) return;
    if (lastTick === null) lastTick = ts;
    const dt = (ts - lastTick) / 1000.0;
    lastTick = ts;
    let nextT = currentT + dt;
    if (nextT >= MANIFEST.total_duration_sec) {{
      nextT = 0;
      if (audioEl) {{
        try {{ audioEl.currentTime = 0; }} catch (_e) {{}}
      }}
    }}
    syncFrame(nextT);
    requestAnimationFrame(rafStep);
  }}

  playBtn.addEventListener("click", function() {{
    playing = !playing;
    playBtn.textContent = playing ? "⏸ Pauze" : "▶ Afspelen";
    lastTick = null;
    if (playing) {{
      if (audioEl) audioEl.play().catch(function() {{}});
      const curV = activeIdx >= 0 && clipEls[activeIdx] ? clipEls[activeIdx].querySelector("video") : null;
      if (curV) curV.play().catch(function() {{}});
      requestAnimationFrame(rafStep);
    }} else {{
      if (audioEl) audioEl.pause();
      clipEls.forEach(function(el) {{
        const v = el.querySelector("video");
        if (v) v.pause();
      }});
    }}
  }});

  scrubber.addEventListener("input", function() {{
    seekTo(parseFloat(scrubber.value || "0"));
  }});

  window.__hyperframesSeek = seekTo;
  renderStrip();
  syncFrame(0);
}})();
</script>
</body>
</html>
"""
    return html, manifest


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
    """Export clips + audio as a self-contained HyperFrames HTML project directory."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR
    target_dir = Path(out_dir).expanduser().resolve()
    media_dir = target_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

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
        dest_link = media_dir / link_name
        if not dest_link.exists():
            try:
                rel_target = os.path.relpath(src_p, start=media_dir)
                os.symlink(rel_target, dest_link)
            except Exception:
                shutil.copy2(str(src_p), str(dest_link))
        media_src_map[fid] = f"media/{link_name}"

    audio_rel = ""
    if audio_src_path is not None and Path(audio_src_path).exists():
        a_src = Path(audio_src_path).resolve()
        a_name = f"audio_master{a_src.suffix.lower()}"
        a_dest = media_dir / a_name
        if not a_dest.exists():
            try:
                rel_a = os.path.relpath(a_src, start=media_dir)
                os.symlink(rel_a, a_dest)
            except Exception:
                shutil.copy2(str(a_src), str(a_dest))
        audio_rel = f"media/{a_name}"

    html, manifest = build_hyperframes_composition_html(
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
    )

    index_path = target_dir / "index.html"
    manifest_path = target_dir / "hyperframes_manifest.json"
    index_path.write_text(html, encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "out_dir": str(target_dir),
        "index_html": str(index_path),
        "manifest": str(manifest_path),
        "clip_count": len(manifest["clips"]),
        "total_duration_sec": manifest["total_duration_sec"],
    }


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
