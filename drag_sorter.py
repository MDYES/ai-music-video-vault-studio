"""Zero-dependency native Streamlit custom component wrapper for drag-and-drop scene & clip sorting."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import streamlit as st

COMPONENT_DIR = Path(__file__).resolve().parent / "components" / "drag_sorter"
_COMPONENT_FUNC: Any = None


def _get_component() -> Any:
    """Declare or return cached Streamlit custom component cleanly (safe in headless unit mocks)."""
    global _COMPONENT_FUNC
    if _COMPONENT_FUNC is not None:
        return _COMPONENT_FUNC
    comps = getattr(st, "components", None)
    v1 = getattr(comps, "v1", None) if comps is not None else None
    declare = getattr(v1, "declare_component", None) if v1 is not None else None
    if declare is None or not COMPONENT_DIR.exists():
        return None
    _COMPONENT_FUNC = declare("alchemist_drag_sorter", path=str(COMPONENT_DIR))
    return _COMPONENT_FUNC


def render_drag_board(
    scenes_payload: list[dict[str, Any]],
    clips_by_scene: dict[str, list[dict[str, Any]]],
    tile_size: str = "large",
    key: str = "drag_board",
    active_scene_name: str = "",
    active_file_id: str = "",
    active_clip_preview: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Render full visual scene & clip drag-and-drop board with click-to-mini-preview & active highlight."""
    comp = _get_component()
    if comp is None:
        return None
    res = comp(
        mode="board",
        scenes=scenes_payload,
        clips_by_scene=clips_by_scene,
        tile_size=tile_size,
        active_scene_name=active_scene_name or "",
        active_file_id=active_file_id or "",
        active_clip_preview=active_clip_preview,
        key=key,
        default=None,
    )
    return res if isinstance(res, dict) else None


def render_scene_clip_sorter(
    scene_name: str,
    clips_payload: list[dict[str, Any]],
    scene_color: str = "#3b82f6",
    tile_size: str = "large",
    key: str = "drag_scene_clips",
    active_file_id: str = "",
    active_clip_preview: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Render horizontal drag-and-drop clip sorter for a single focused scene."""
    comp = _get_component()
    if comp is None:
        return None
    res = comp(
        mode="scene_clips",
        scene_name=scene_name,
        scene_color=scene_color,
        clips=clips_payload,
        tile_size=tile_size,
        active_file_id=active_file_id or "",
        active_clip_preview=active_clip_preview,
        key=key,
        default=None,
    )
    return res if isinstance(res, dict) else None


def render_preview_mute_console(
    clips_payload: list[dict[str, Any]],
    scope_title: str = "",
    scope_color: str = "#f59e0b",
    clip_sec: float = 1.8,
    still_sec: float = 1.8,
    key: str = "preview_mute_console",
    active_file_id: str = "",
) -> dict[str, Any] | None:
    """Render LED mute/solo console for Scene-Studio Preview Module."""
    comp = _get_component()
    if comp is None:
        return None
    res = comp(
        mode="preview_console",
        clips=clips_payload,
        scope_title=scope_title,
        scope_color=scope_color,
        clip_sec=float(clip_sec),
        still_sec=float(still_sec),
        active_file_id=active_file_id or "",
        key=key,
        default=None,
    )
    return res if isinstance(res, dict) else None


def render_hyperframes_nle_studio(
    scenes_payload: list[dict[str, Any]],
    clips_by_scene: dict[str, list[dict[str, Any]]],
    tile_size: str = "normal",
    cols_per_row: int | None = None,
    active_scene_name: str = "",
    active_file_id: str = "",
    clip_sec: float = 1.8,
    still_sec: float = 1.8,
    max_stills: int = 0,
    hyperframes_ready: bool = False,
    key: str = "scene_nle_studio",
) -> dict[str, Any] | None:
    """Render unified HyperFrames NLE workspace (Bin + 0ms Live Monitor + Inspector + Timeline)."""
    comp = _get_component()
    if comp is None:
        return None
    res = comp(
        mode="nle_studio",
        scenes=scenes_payload,
        clips_by_scene=clips_by_scene,
        tile_size=tile_size,
        cols_per_row=(int(cols_per_row) if cols_per_row is not None else None),
        active_scene_name=active_scene_name or "",
        active_file_id=active_file_id or "",
        clip_sec=float(clip_sec),
        still_sec=float(still_sec),
        max_stills=int(max_stills),
        hyperframes_ready=bool(hyperframes_ready),
        key=key,
        default=None,
    )
    return res if isinstance(res, dict) else None
