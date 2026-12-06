"""Optional DaVinci Resolve Studio Python Scripting API bridge (macOS)."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

RESOLVE_SCRIPT_MODULES = Path(
    "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules"
)


def _load_resolve_module():
    if not RESOLVE_SCRIPT_MODULES.exists():
        return None
    mod_path = str(RESOLVE_SCRIPT_MODULES)
    if mod_path not in sys.path:
        sys.path.insert(0, mod_path)
    os.environ.setdefault(
        "RESOLVE_SCRIPT_API",
        "/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting",
    )
    os.environ.setdefault(
        "RESOLVE_SCRIPT_LIB",
        "/Applications/DaVinci Resolve/DaVinci Resolve.app/Contents/Libraries/Fusion/fusionscript.so",
    )
    try:
        import DaVinciResolveScript as dvr  # type: ignore[import-not-found]
        return dvr
    except Exception:
        return None


def is_resolve_available() -> bool:
    dvr = _load_resolve_module()
    if dvr is None:
        return False
    try:
        resolve = dvr.scriptapp("Resolve")
        return resolve is not None
    except Exception:
        return False


def push_to_resolve(
    fcpxml_path: Path,
    project_name: str,
    assets: list[dict[str, Any]] | None = None,
    vault_dir: Path | None = None,
    configure_youtube_4k: bool = True,
) -> tuple[bool, str]:
    """
    Connect to a running DaVinci Resolve Studio instance on macOS, import FCPXML timeline,
    optionally create scene bins, and set YouTube 4K mastering render defaults.
    """
    dvr = _load_resolve_module()
    if dvr is None:
        return (
            False,
            "DaVinci Resolve Scripting API niet gevonden op deze machine. "
            "Gebruik 'Exporteer FCPXML' en importeer via File → Import → Timeline in DaVinci Resolve.",
        )

    try:
        resolve = dvr.scriptapp("Resolve")
        if resolve is None:
            return (
                False,
                "DaVinci Resolve draait niet (of External Scripting is uitgeschakeld onder Preferences → System → General).",
            )

        pm = resolve.GetProjectManager()
        proj = pm.GetCurrentProject()
        if proj is None:
            proj = pm.CreateProject(project_name)
        if proj is None:
            return False, "Kon geen actief DaVinci Resolve-project openen of aanmaken."

        media_pool = proj.GetMediaPool()
        root_folder = media_pool.GetRootFolder()

        # Organize clips into scene bins if requested
        if assets and vault_dir:
            scene_bins: dict[str, list[str]] = {}
            for a in assets:
                lbl = (a.get("scene_label") or "Unassigned").strip() or "Unassigned"
                p = str(Path(vault_dir) / a["rel_path"])
                scene_bins.setdefault(lbl, []).append(p)
            for lbl, paths in scene_bins.items():
                sub = media_pool.AddSubFolder(root_folder, lbl)
                if sub:
                    media_pool.SetCurrentFolder(sub)
                    media_pool.ImportMedia(paths)
            media_pool.SetCurrentFolder(root_folder)

        tl = media_pool.ImportTimelineFromFile(
            str(Path(fcpxml_path).resolve()),
            {"timelineName": project_name, "importSourceClips": True},
        )
        if tl is None:
            return False, f"Resolve kon FCPXML niet importeren: {fcpxml_path}"

        if configure_youtube_4k:
            proj.SetSetting("timelineResolutionWidth", "3840")
            proj.SetSetting("timelineResolutionHeight", "2160")
            proj.SetSetting("colorScienceMode", "davinciYRGBColorManagedv2")

        return True, f"Timeline '{project_name}' succesvol geopend in DaVinci Resolve Studio!"
    except Exception as exc:
        return False, f"Resolve bridge fout: {exc}"
