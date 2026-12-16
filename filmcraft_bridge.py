import json
import os
import re
import secrets
import socket
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union


TimeSpec = Union[int, Dict[str, Any]]
TICKS_PER_SECOND = 254016000000


def time_seconds(seconds: float) -> Dict[str, float]:
    return {"seconds": float(seconds)}


def time_frame(frame: int) -> Dict[str, int]:
    return {"frame": int(frame)}


def check_filmcraft_status(
    host: str = "127.0.0.1",
    port: Optional[int] = None,
    token: Optional[str] = None,
    timeout: float = 0.8,
) -> Dict[str, Any]:
    """Controleert snel of FilmCraft bereikbaar is op de control-poort en of authenticatie werkt."""
    resolved_port = int(port or os.environ.get("FILMCRAFT_CONTROL_PORT", "9876"))
    result: Dict[str, Any] = {
        "host": host,
        "port": resolved_port,
        "reachable": False,
        "authenticated": False,
        "project_name": "",
        "active_sequence": None,
        "error": "",
    }
    try:
        sock = socket.create_connection((host, resolved_port), timeout=timeout)
        sock.close()
        result["reachable"] = True
    except OSError as exc:
        result["error"] = (
            f"FilmCraft control server niet bereikbaar op {host}:{resolved_port} ({exc}). "
            f"Start FilmCraft met `--control {resolved_port}`."
        )
        return result

    try:
        with FilmCraftBridge(host=host, port=resolved_port, token=token, timeout=max(1.5, timeout)) as fc:
            proj = fc.inspect_project()
            result["authenticated"] = True
            if isinstance(proj, dict):
                result["project_name"] = str(proj.get("name") or "")
                result["active_sequence"] = proj.get("activeSequence")
    except Exception as exc:
        result["error"] = str(exc)
    return result


FILMCRAFT_APP_BINARY = Path("/Applications/FilmCraft.app/Contents/MacOS/FilmCraft")


def _load_or_create_control_token() -> str:
    """Leest `~/.filmcraft_control_token` of maakt een nieuw 64-tekens hex-token aan."""
    token_file = Path.home() / ".filmcraft_control_token"
    if token_file.exists():
        existing = token_file.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    env_token = os.environ.get("FILMCRAFT_CONTROL_TOKEN", "").strip()
    token = env_token if env_token else secrets.token_hex(32)
    token_file.write_text(token + "\n", encoding="utf-8")
    return token


def ensure_filmcraft_running(
    port: int = 9876,
    timeout: float = 12.0,
) -> Dict[str, Any]:
    """Zorgt dat FilmCraft Desktop met `--control <port>` draait en geauthenticeerd bereikbaar is."""
    resolved_port = int(port or os.environ.get("FILMCRAFT_CONTROL_PORT", "9876"))
    status = check_filmcraft_status(port=resolved_port, timeout=0.6)
    if status.get("reachable") and status.get("authenticated"):
        return status

    token = _load_or_create_control_token()

    if not FILMCRAFT_APP_BINARY.exists():
        raise RuntimeError(
            f"FilmCraft.app niet gevonden op {FILMCRAFT_APP_BINARY}. "
            "Installeer FilmCraft in /Applications of start het handmatig met "
            f"`--control {resolved_port}`."
        )

    # Sluit een eventueel draaiende FilmCraft-instantie zonder actieve control-poort netjes af
    pgrep_res = subprocess.run(
        ["pgrep", "-x", "FilmCraft"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if pgrep_res.returncode == 0:
        subprocess.run(
            ["pkill", "-x", "FilmCraft"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        time.sleep(0.8)

    env = os.environ.copy()
    env["FILMCRAFT_CONTROL_TOKEN"] = token
    env["FILMCRAFT_CONTROL_PORT"] = str(resolved_port)

    subprocess.Popen(
        [str(FILMCRAFT_APP_BINARY), "--control", str(resolved_port)],
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    deadline = time.monotonic() + max(1.0, float(timeout))
    last_status = status
    while time.monotonic() < deadline:
        last_status = check_filmcraft_status(port=resolved_port, token=token, timeout=0.6)
        if last_status.get("reachable") and last_status.get("authenticated"):
            return last_status
        time.sleep(0.5)

    detail = str(last_status.get("error") or "geen respons op control-poort")
    raise RuntimeError(
        f"FilmCraft kon niet binnen {float(timeout):.1f}s bereikt worden op poort {resolved_port}: {detail}"
    )


class FilmCraftBridge:
    """Directe lokale TCP-koppeling met de FilmCraft JSON-lines control server."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: Optional[int] = None,
        token: Optional[str] = None,
        timeout: float = 5.0,
    ):
        self.host = host
        self.port = port or int(os.environ.get("FILMCRAFT_CONTROL_PORT", "9876"))
        self.token = token or self._load_token()
        self.timeout = timeout
        self._sock: Optional[socket.socket] = None
        self._buf = ""
        self._req_id = 0

    @staticmethod
    def _load_token() -> str:
        env_token = os.environ.get("FILMCRAFT_CONTROL_TOKEN")
        if env_token:
            return env_token.strip()
        token_file = Path.home() / ".filmcraft_control_token"
        if token_file.exists():
            return token_file.read_text().strip()
        raise RuntimeError(
            "Geen FilmCraft control token gevonden. Zet FILMCRAFT_CONTROL_TOKEN "
            "of maak ~/.filmcraft_control_token aan."
        )

    def __enter__(self) -> "FilmCraftBridge":
        self.connect()
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> None:
        self.close()

    def connect(self) -> None:
        self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
        self._sock.settimeout(self.timeout)
        self._buf = ""

    def close(self) -> None:
        if self._sock:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def call(self, method: str, **params: Any) -> Any:
        """Stuurt een control-request en leest het volledige JSON-antwoord."""
        if not self._sock:
            self.connect()
        assert self._sock is not None

        self._req_id += 1
        payload: Dict[str, Any] = {
            "id": self._req_id,
            "token": self.token,
            "method": method,
        }
        if params:
            payload["params"] = params

        self._sock.sendall((json.dumps(payload) + "\n").encode("utf-8"))
        decoder = json.JSONDecoder()

        while True:
            stripped = self._buf.lstrip()
            if stripped:
                try:
                    obj, idx = decoder.raw_decode(stripped)
                    self._buf = stripped[idx:]
                    if not obj.get("ok", False):
                        raise RuntimeError(f"FilmCraft fout bij '{method}': {obj.get('error')}")
                    return obj.get("result", obj)
                except json.JSONDecodeError:
                    pass

            chunk = self._sock.recv(8192).decode("utf-8", errors="replace")
            if not chunk:
                raise ConnectionError("Verbinding met FilmCraft verbroken.")
            self._buf += chunk

    def execute(self, command: str, **params: Any) -> Any:
        """Voert een FilmCraft engine-commando uit via `engine.execute`."""
        req_params: Dict[str, Any] = {"command": command}
        if params:
            req_params["params"] = params
        return self.call("engine.execute", **req_params)

    def list_commands(self) -> List[Dict[str, Any]]:
        return self.call("engine.commands")

    def inspect_ui(self) -> Dict[str, Any]:
        return self.call("ui.inspect")

    def inspect_project(self) -> Dict[str, Any]:
        return self.execute("project.inspect")

    def inspect_state(self) -> Dict[str, Any]:
        return self.execute("state.inspect")

    def new_project(self, name: str = "Untitled") -> Any:
        return self.execute("file.newProject", name=name)

    def new_sequence(
        self,
        name: str = "Sequence 01",
        width: int = 1920,
        height: int = 1080,
        fps: float = 24.0,
        sample_rate: int = 48000,
        video_tracks: int = 3,
        audio_tracks: int = 3,
    ) -> Any:
        return self.execute(
            "file.newSequence",
            name=name,
            width=int(width),
            height=int(height),
            fps=float(fps),
            sampleRate=int(sample_rate),
            video=int(video_tracks),
            audio=int(audio_tracks),
        )

    def open_project(self, path: str) -> Any:
        return self.execute("file.open", path=str(Path(path).resolve()))

    def save_project(self, path: Optional[str] = None) -> Any:
        if path:
            return self.execute("file.saveAs", path=str(Path(path).resolve()))
        return self.execute("file.save")

    def import_media(
        self,
        paths: List[Union[str, Path]],
        bin_id: Optional[int] = None,
        image_sequence: Optional[bool] = None,
        replace: Optional[bool] = None,
    ) -> Any:
        params: Dict[str, Any] = {
            "paths": [str(Path(p).resolve()) for p in paths],
        }
        if bin_id is not None:
            params["bin"] = bin_id
        if image_sequence is not None:
            params["imageSequence"] = image_sequence
        if replace is not None:
            params["replace"] = replace
        return self.execute("file.import", **params)

    def get_project_items(self, bin_id: Optional[int] = None, recursive: bool = True) -> Dict[str, Any]:
        params: Dict[str, Any] = {"recursive": recursive}
        if bin_id is not None:
            params["bin"] = bin_id
        return self.execute("project.items", **params)

    def get_sequences(self) -> List[Dict[str, Any]]:
        """Haalt alle sequences op uit `project.inspect` en markeert de actieve sequence."""
        project = self.inspect_project()
        active_id = project.get("activeSequence")
        sequences: List[Dict[str, Any]] = []

        def _walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            if node.get("type") == "Sequence":
                seq = dict(node)
                seq["active"] = node.get("item") == active_id
                sequences.append(seq)
            for child in node.get("children", []):
                _walk(child)

        _walk(project.get("root"))
        return sequences

    def open_sequence(self, item_id: int) -> Any:
        return self.execute("sequence.open", item=item_id)

    def inspect_sequence(self, item_id: Optional[int] = None) -> Dict[str, Any]:
        params: Dict[str, Any] = {}
        if item_id is not None:
            params["item"] = item_id
        return self.execute("sequence.inspect", **params)

    def get_sequence_tracks(self, item_id: Optional[int] = None) -> Dict[str, List[Dict[str, Any]]]:
        """Haalt video- en audiotracks op voor de gevraagde of actieve sequence."""
        seq = self.inspect_sequence(item_id=item_id)
        return {
            "video": seq.get("video", []),
            "audio": seq.get("audio", []),
        }

    @staticmethod
    def _apply_top_level_time_params(
        params: Dict[str, Any],
        at: TimeSpec,
        allow_timecode: bool = False,
    ) -> None:
        """Schrijft een TimeSpec als top-level `frame`, `seconds`, `time` (ticks) of `timecode`."""
        if isinstance(at, int) and not isinstance(at, bool):
            params["time"] = int(at)
            return
        if isinstance(at, dict):
            if at.get("frame") is not None:
                params["frame"] = int(at["frame"])
            elif at.get("seconds") is not None:
                params["seconds"] = float(at["seconds"])
            elif allow_timecode and at.get("timecode") is not None:
                params["timecode"] = str(at["timecode"])
            elif at.get("time") is not None:
                params["time"] = int(at["time"])
            elif at.get("ticks") is not None:
                params["time"] = int(at["ticks"])
            else:
                params["time"] = 0
            return
        params["time"] = 0

    @staticmethod
    def _time_spec_to_ticks(at: TimeSpec, fps: float = 24.0) -> int:
        """Converteert een TimeSpec (ticks, frame of seconds) naar integer ticks."""
        if isinstance(at, int) and not isinstance(at, bool):
            return int(at)
        eff_fps = float(fps) if float(fps) > 0 else 24.0
        if isinstance(at, dict):
            if at.get("time") is not None:
                return int(at["time"])
            if at.get("ticks") is not None:
                return int(at["ticks"])
            if at.get("frame") is not None:
                return int(round(float(at["frame"]) * TICKS_PER_SECOND / eff_fps))
            if at.get("seconds") is not None:
                return int(round(float(at["seconds"]) * TICKS_PER_SECOND))
        return 0

    def set_playhead(self, at: TimeSpec) -> Any:
        """Verplaatst de playhead via `playhead.set` naar een frame, seconde, tick of tijdcode."""
        params: Dict[str, Any] = {}
        self._apply_top_level_time_params(params, at, allow_timecode=True)
        return self.execute("playhead.set", **params)

    def set_targeting(
        self,
        track: Union[str, int] = "V1",
        targeted: Optional[bool] = True,
        source_patch: Optional[bool] = None,
    ) -> Any:
        """Stelt track targeting en/of source patching in via `timeline.setTargeting`."""
        params: Dict[str, Any] = {"track": track}
        if targeted is not None:
            params["targeted"] = bool(targeted)
        if source_patch is not None:
            params["sourcePatch"] = bool(source_patch)
        return self.execute("timeline.setTargeting", **params)

    def set_track_settings(
        self,
        track: Union[str, int],
        *,
        enabled: Optional[bool] = None,
        muted: Optional[bool] = None,
        locked: Optional[bool] = None,
        solo: Optional[bool] = None,
        name: Optional[str] = None,
    ) -> Any:
        """Stelt track-eigenschappen (zoals zichtbaarheid `enabled` en `muted`) in via `timeline.setTrack`."""
        params: Dict[str, Any] = {"track": track}
        if enabled is not None:
            params["enabled"] = bool(enabled)
        if muted is not None:
            params["muted"] = bool(muted)
        if locked is not None:
            params["locked"] = bool(locked)
        if solo is not None:
            params["solo"] = bool(solo)
        if name is not None:
            params["name"] = str(name)
        return self.execute("timeline.setTrack", **params)

    def set_effect_param(
        self,
        clip_id: int,
        effect: Union[str, int],
        param: str,
        value: Any,
        *,
        mask: Optional[int] = None,
        time: Optional[int] = None,
        keyframe: Optional[bool] = None,
    ) -> Any:
        """Stelt een effect-parameter in via `effects.setParam` (bijv. `motion` -> `scale`/`position`)."""
        params: Dict[str, Any] = {
            "clip": int(clip_id),
            "effect": effect,
            "param": str(param),
            "value": value,
        }
        if mask is not None:
            params["mask"] = int(mask)
        if time is not None:
            params["time"] = int(time)
        if keyframe is not None:
            params["keyframe"] = bool(keyframe)
        return self.execute("effects.setParam", **params)

    def select_timeline(
        self,
        clips: Optional[List[int]] = None,
        transitions: Optional[List[int]] = None,
        add: bool = False,
        toggle: bool = False,
    ) -> Any:
        """Selecteert of deselecteert clips/transities via `timeline.select`."""
        params: Dict[str, Any] = {
            "clips": list(clips or []),
            "add": bool(add),
            "toggle": bool(toggle),
        }
        if transitions is not None:
            params["transitions"] = list(transitions)
        return self.execute("timeline.select", **params)

    def place_clip(
        self,
        item_id: Union[int, List[int]],
        track: Union[str, int] = "V1",
        at: TimeSpec = 0,
        insert: bool = False,
        audio_track: Optional[Union[str, int]] = None,
        source_in: Optional[TimeSpec] = None,
        duration: Optional[TimeSpec] = None,
        video: bool = True,
        audio: bool = True,
        match_sequence: bool = False,
    ) -> Any:
        params: Dict[str, Any] = {
            "track": track,
            "insert": insert,
            "video": video,
            "audio": audio,
            "matchSequence": match_sequence,
        }
        self._apply_top_level_time_params(params, at, allow_timecode=False)
        if isinstance(item_id, list):
            params["items"] = item_id
        else:
            params["item"] = item_id
        if audio_track is not None:
            params["audioTrack"] = audio_track
        if source_in is not None:
            params["sourceIn"] = source_in
        if duration is not None:
            params["duration"] = duration
        return self.execute("timeline.place", **params)

    def trim_clip(
        self,
        clip_id: int,
        delta_frames: int,
        edge: str = "out",
        mode: str = "regular",
        linked: Optional[bool] = None,
    ) -> Any:
        params: Dict[str, Any] = {
            "clip": clip_id,
            "edge": edge,
            "mode": mode,
            "deltaFrames": delta_frames,
        }
        if linked is not None:
            params["linked"] = linked
        return self.execute("timeline.trim", **params)

    def delete_clips(self, clip_ids: List[int], ripple: bool = False) -> Any:
        return self.execute("timeline.delete", clips=clip_ids, ripple=ripple)

    def close_gap(
        self,
        track: Optional[Union[str, int]] = None,
        at: Optional[TimeSpec] = None,
        fps: float = 24.0,
    ) -> Any:
        params: Dict[str, Any] = {}
        if track is not None:
            params["track"] = track
        if at is not None:
            params["time"] = self._time_spec_to_ticks(at, fps=fps)
        return self.execute("sequence.closeGap", **params)

    def set_transition(
        self,
        transition_id: int,
        duration_frames: Optional[int] = None,
        align: Optional[str] = None,
        reverse: Optional[bool] = None,
        params: Optional[Dict[str, Any]] = None,
    ) -> Any:
        req_params: Dict[str, Any] = {"transition": transition_id}
        if duration_frames is not None:
            req_params["frames"] = duration_frames
        if align is not None:
            req_params["align"] = align
        if reverse is not None:
            req_params["reverse"] = reverse
        if params is not None:
            req_params["params"] = params
        return self.execute("sequence.setTransition", **req_params)

    def apply_video_transition(
        self,
        clip_id: Optional[int] = None,
        effect: str = "Cross Dissolve",
        frames: Optional[int] = None,
        edge: Optional[str] = None,
        align: Optional[str] = None,
        reverse: Optional[bool] = None,
    ) -> Any:
        params: Dict[str, Any] = {"effect": effect}
        if clip_id is not None:
            params["clip"] = clip_id
        if frames is not None:
            params["frames"] = frames
        if edge is not None:
            params["edge"] = edge
        if align is not None:
            params["align"] = align
        if reverse is not None:
            params["reverse"] = reverse
        return self.execute("sequence.applyVideoTransition", **params)

    def apply_effect(self, clip_ids: Union[int, List[int]], effect: str) -> Any:
        clips = clip_ids if isinstance(clip_ids, list) else [clip_ids]
        return self.execute("effects.apply", clips=clips, effect=effect)

    def add_marker(
        self,
        at: Optional[TimeSpec] = None,
        name: str = "",
        duration_frames: Optional[int] = None,
        target: str = "program",
        comment: Optional[str] = None,
        color: Optional[str] = None,
        fps: float = 24.0,
    ) -> Any:
        params: Dict[str, Any] = {"target": target, "name": name}
        if at is not None:
            params["time"] = self._time_spec_to_ticks(at, fps=fps)
        if duration_frames is not None:
            params["durationFrames"] = duration_frames
        if comment is not None:
            params["comment"] = comment
        if color is not None:
            params["color"] = color
        return self.execute("markers.add", **params)

    def export_fcpxml(self, output_path: Union[str, Path], sequence_id: Optional[int] = None) -> Any:
        params: Dict[str, Any] = {
            "format": "fcpxml",
            "path": str(Path(output_path).resolve()),
        }
        if sequence_id is not None:
            params["sequence"] = sequence_id
        return self.execute("file.exportInterchange", **params)

    @staticmethod
    def _resolve_asset_path(
        asset: Optional[Dict[str, Any]],
        vault_dir: Optional[Union[str, Path]] = None,
    ) -> Optional[Path]:
        if not isinstance(asset, dict):
            return None
        for key in ("abs_path", "path"):
            raw = str(asset.get(key) or "").strip()
            if raw:
                p = Path(raw).expanduser()
                if p.exists():
                    return p.resolve()
        rel = str(asset.get("rel_path") or "").strip()
        if rel and vault_dir is not None:
            p = (Path(vault_dir) / rel).expanduser()
            if p.exists():
                return p.resolve()
        return None

    @staticmethod
    def _extract_item_id(node: Any) -> Optional[int]:
        if not isinstance(node, dict):
            return None
        for key in ("id", "item", "itemId"):
            val = node.get(key)
            if isinstance(val, int) and not isinstance(val, bool):
                return val
        return None

    @staticmethod
    def _extract_item_path(node: Any) -> str:
        if not isinstance(node, dict):
            return ""
        for key in ("path", "filePath", "mediaPath", "sourcePath", "url"):
            val = str(node.get(key) or "").strip()
            if not val:
                continue
            if val.startswith("file://"):
                val = val[7:]
            try:
                return str(Path(val).resolve())
            except OSError:
                return val
        return ""

    @staticmethod
    def _extract_placed_clip_id(place_result: Any) -> Optional[int]:
        if isinstance(place_result, int) and not isinstance(place_result, bool):
            return place_result
        if isinstance(place_result, dict):
            for key in ("clip", "clipId", "id"):
                val = place_result.get(key)
                if isinstance(val, int) and not isinstance(val, bool):
                    return val
            for list_key in ("clips", "items", "placed"):
                seq = place_result.get(list_key)
                if isinstance(seq, list) and seq:
                    first = seq[0]
                    if isinstance(first, int) and not isinstance(first, bool):
                        return first
                    if isinstance(first, dict):
                        cid = FilmCraftBridge._extract_placed_clip_id(first)
                        if cid is not None:
                            return cid
        return None

    def _collect_project_item_rows(self) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        try:
            items_res = self.get_project_items(recursive=True)
            if isinstance(items_res, dict):
                for key in ("rows", "items"):
                    cand = items_res.get(key)
                    if isinstance(cand, list):
                        rows.extend(r for r in cand if isinstance(r, dict))
            elif isinstance(items_res, list):
                rows.extend(r for r in items_res if isinstance(r, dict))
        except Exception:
            pass
        if rows:
            return rows

        # Fallback: doorloop project-boom uit project.inspect()
        project = self.inspect_project()

        def _walk(node: Any) -> None:
            if not isinstance(node, dict):
                return
            if node.get("type") not in ("Root", "Bin", "Sequence"):
                rows.append(node)
            for child in node.get("children", []):
                _walk(child)

        _walk(project.get("root"))
        return rows

    def _resolve_imported_item_ids(
        self,
        import_paths: Sequence[str],
        pre_existing_ids: set,
        import_results: Sequence[Any],
    ) -> Dict[str, int]:
        """Koppelt elk geimporteerd bestandspad aan zijn FilmCraft project-item ID."""
        path_to_id: Dict[str, int] = {}

        # 1. Directe inspectie van file.import-resultaten (indien aanwezig)
        for res in import_results:
            candidates: List[Any] = []
            if isinstance(res, dict):
                for k in ("items", "imported", "rows", "clips"):
                    val = res.get(k)
                    if isinstance(val, list):
                        candidates.extend(val)
            elif isinstance(res, list):
                candidates.extend(res)
            for cand in candidates:
                if isinstance(cand, dict):
                    iid = self._extract_item_id(cand)
                    ipath = self._extract_item_path(cand)
                    if iid is not None and ipath:
                        path_to_id[ipath] = iid

        # 2. Volledige itemlijst uit project.items / project.inspect
        rows = self._collect_project_item_rows()
        by_path: Dict[str, int] = {}
        new_by_name: Dict[str, List[int]] = {}
        all_by_name: Dict[str, List[int]] = {}

        for row in rows:
            iid = self._extract_item_id(row)
            if iid is None:
                continue
            rpath = self._extract_item_path(row)
            if rpath:
                # Prefereer nieuw geimporteerde IDs bij dubbele paden
                if rpath not in by_path or iid not in pre_existing_ids:
                    by_path[rpath] = iid
            rname = str(row.get("name") or row.get("filename") or "").strip()
            if rname:
                all_by_name.setdefault(rname, []).append(iid)
                if iid not in pre_existing_ids:
                    new_by_name.setdefault(rname, []).append(iid)

        for p_str in import_paths:
            if p_str in path_to_id:
                continue
            if p_str in by_path:
                path_to_id[p_str] = by_path[p_str]
                continue
            base = Path(p_str).name
            if base in new_by_name and new_by_name[base]:
                path_to_id[p_str] = new_by_name[base].pop(0)
            elif base in all_by_name and all_by_name[base]:
                path_to_id[p_str] = all_by_name[base][0]

        return path_to_id

    @staticmethod
    def _extract_sequence_fps(seq_info: Optional[Dict[str, Any]], fallback_fps: float) -> float:
        """Leest de exacte sequence-FPS uit `sequence.inspect().settings.frame_rate`."""
        if isinstance(seq_info, dict):
            settings = seq_info.get("settings")
            if isinstance(settings, dict):
                fr = settings.get("frame_rate")
                if isinstance(fr, dict):
                    num = fr.get("num")
                    den = fr.get("den")
                    try:
                        if num and den and float(den) > 0 and float(num) > 0:
                            return float(num) / float(den)
                    except (TypeError, ValueError):
                        pass
                elif isinstance(fr, (int, float)) and float(fr) > 0:
                    return float(fr)
        return float(fallback_fps) if float(fallback_fps) > 0 else 24.0

    @staticmethod
    def _find_v1_track(seq_info: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """Vindt de primaire videotrack (V1 / Video 1) in `sequence.inspect()`."""
        if not isinstance(seq_info, dict):
            return None
        vtracks = list(seq_info.get("video") or [])
        if not vtracks:
            return None
        return next(
            (t for t in vtracks if str(t.get("name") or "").strip().upper() in ("V1", "VIDEO 1")),
            vtracks[0],
        )

    @staticmethod
    def _parse_video_info_resolution(video_info: Any) -> Optional[Tuple[float, float]]:
        """Haalt breedte en hoogte uit een resolutie-string zoals `'3840 x 2160 (1.0000)'` of `'1920x1080'`."""
        text = str(video_info or "").strip()
        if not text:
            return None
        match = re.search(r"(\d+(?:\.\d+)?)\s*[x×]\s*(\d+(?:\.\d+)?)", text)
        if not match:
            return None
        w = float(match.group(1))
        h = float(match.group(2))
        if w > 0.0 and h > 0.0:
            return (w, h)
        return None

    @staticmethod
    def _parse_vec2(raw: Any) -> Optional[Tuple[float, float]]:
        """Parseert een FilmCraft Vec2-waarde uit string, dict of lijst."""
        if isinstance(raw, (list, tuple)) and len(raw) >= 2:
            try:
                return (float(raw[0]), float(raw[1]))
            except (TypeError, ValueError):
                return None
        if isinstance(raw, dict):
            try:
                if "x" in raw and "y" in raw:
                    return (float(raw["x"]), float(raw["y"]))
            except (TypeError, ValueError):
                return None
        text = str(raw or "")
        match = re.search(r"x:\s*([-+]?\d+(?:\.\d+)?)\s*,\s*y:\s*([-+]?\d+(?:\.\d+)?)", text)
        if match:
            return (float(match.group(1)), float(match.group(2)))
        return None

    @staticmethod
    def _parse_float_param(raw: Any) -> Optional[float]:
        """Parseert een FilmCraft Float-waarde uit float/int of `'Float(100.0)'`."""
        if isinstance(raw, (int, float)) and not isinstance(raw, bool):
            return float(raw)
        text = str(raw or "")
        match = re.search(r"Float\(\s*([-+]?\d+(?:\.\d+)?)\s*\)", text)
        if match:
            return float(match.group(1))
        return None

    @classmethod
    def _parse_motion_anchor_resolution(cls, seq_item: Optional[Dict[str, Any]]) -> Optional[Tuple[float, float]]:
        """Leidt de bronresolutie af uit het `motion.anchor`-middelpunt (`2 * anchor_x, 2 * anchor_y`)."""
        if not isinstance(seq_item, dict):
            return None
        for eff in seq_item.get("effects") or []:
            if not isinstance(eff, dict) or eff.get("effect") != "motion":
                continue
            anchor_val = ((eff.get("params") or {}).get("anchor") or {}).get("value")
            vec = cls._parse_vec2(anchor_val)
            if vec and vec[0] > 0.0 and vec[1] > 0.0:
                return (vec[0] * 2.0, vec[1] * 2.0)
        return None

    @classmethod
    def _extract_motion_scale_and_pos(
        cls,
        seq_item: Optional[Dict[str, Any]],
    ) -> Tuple[Optional[float], Optional[Tuple[float, float]]]:
        """Leest huidige `motion.scale` en `motion.position` van een geplaatste clip."""
        if not isinstance(seq_item, dict):
            return (None, None)
        for eff in seq_item.get("effects") or []:
            if not isinstance(eff, dict) or eff.get("effect") != "motion":
                continue
            params = eff.get("params") or {}
            scale_val = cls._parse_float_param((params.get("scale") or {}).get("value"))
            pos_val = cls._parse_vec2((params.get("position") or {}).get("value"))
            return (scale_val, pos_val)
        return (None, None)

    def _collect_item_resolutions(
        self,
        assets_by_id: Optional[Dict[str, Dict[str, Any]]] = None,
        path_to_id: Optional[Dict[str, int]] = None,
    ) -> Dict[int, Tuple[float, float]]:
        """Verzamelt `(width, height)` per FilmCraft project-item ID uit `project.items` en `assets_by_id`."""
        res_by_item: Dict[int, Tuple[float, float]] = {}
        for row in self._collect_project_item_rows():
            iid = self._extract_item_id(row)
            if iid is None:
                continue
            cells = row.get("cells")
            if isinstance(cells, dict):
                parsed = self._parse_video_info_resolution(cells.get("Video Info"))
                if parsed is not None:
                    res_by_item[iid] = parsed
                    continue
            row_w = row.get("width")
            row_h = row.get("height")
            if isinstance(row_w, (int, float)) and isinstance(row_h, (int, float)) and row_w > 0 and row_h > 0:
                res_by_item[iid] = (float(row_w), float(row_h))

        if assets_by_id and path_to_id:
            for asset in assets_by_id.values():
                if not isinstance(asset, dict):
                    continue
                parsed = self._parse_video_info_resolution(asset.get("resolution"))
                if parsed is None:
                    aw = asset.get("width")
                    ah = asset.get("height")
                    if isinstance(aw, (int, float)) and isinstance(ah, (int, float)) and aw > 0 and ah > 0:
                        parsed = (float(aw), float(ah))
                if parsed is None:
                    continue
                for key in ("abs_path", "path"):
                    raw_p = str(asset.get(key) or "").strip()
                    if not raw_p:
                        continue
                    try:
                        resolved_p = str(Path(raw_p).expanduser().resolve())
                    except OSError:
                        resolved_p = raw_p
                    iid = path_to_id.get(resolved_p)
                    if iid is not None and iid not in res_by_item:
                        res_by_item[iid] = parsed
                        break
        return res_by_item

    def _scale_clip_to_cover(
        self,
        clip_id: int,
        clip_w: float,
        clip_h: float,
        seq_w: float,
        seq_h: float,
        *,
        current_scale: Optional[float] = None,
        current_pos: Optional[Tuple[float, float]] = None,
    ) -> float:
        """Schaalt een clip schermvullend (`max(seq_w/clip_w, seq_h/clip_h) * 100`) en centreert de positie."""
        scale_pct = round(max(float(seq_w) / float(clip_w), float(seq_h) / float(clip_h)) * 100.0, 4)
        center_x = round(float(seq_w) / 2.0, 4)
        center_y = round(float(seq_h) / 2.0, 4)
        if current_scale is None or abs(current_scale - scale_pct) > 0.01:
            self.set_effect_param(clip_id=clip_id, effect="motion", param="scale", value=scale_pct)
        if (
            current_pos is None
            or abs(current_pos[0] - center_x) > 0.1
            or abs(current_pos[1] - center_y) > 0.1
        ):
            self.set_effect_param(clip_id=clip_id, effect="motion", param="position", value=[center_x, center_y])
        return scale_pct

    def _scale_sequence_clips(
        self,
        seq_info: Optional[Dict[str, Any]],
        item_resolutions: Dict[int, Tuple[float, float]],
    ) -> Tuple[int, List[str]]:
        """Schaalt alle geplaatste videoclips in `seq_info` schermvullend zonder zwarte randen."""
        if not isinstance(seq_info, dict):
            return (0, [])
        settings = seq_info.get("settings") or {}
        seq_w = float(settings.get("width") or 1920)
        seq_h = float(settings.get("height") or 1080)
        if seq_w <= 0.0 or seq_h <= 0.0:
            return (0, [])

        scaled_count = 0
        scale_warnings: List[str] = []
        for track in seq_info.get("video") or []:
            if not isinstance(track, dict):
                continue
            for seq_item in track.get("items") or []:
                if not isinstance(seq_item, dict):
                    continue
                clip_id = self._extract_placed_clip_id(seq_item)
                if clip_id is None:
                    continue
                item_id = self._extract_item_id(seq_item)
                dims = item_resolutions.get(item_id) if item_id is not None else None
                if dims is None:
                    dims = self._parse_motion_anchor_resolution(seq_item)
                if dims is None or dims[0] <= 0.0 or dims[1] <= 0.0:
                    continue
                cur_scale, cur_pos = self._extract_motion_scale_and_pos(seq_item)
                try:
                    self._scale_clip_to_cover(
                        clip_id=clip_id,
                        clip_w=dims[0],
                        clip_h=dims[1],
                        seq_w=seq_w,
                        seq_h=seq_h,
                        current_scale=cur_scale,
                        current_pos=cur_pos,
                    )
                    scaled_count += 1
                except Exception as exc:
                    clip_name = str(seq_item.get("name") or clip_id)
                    scale_warnings.append(f"Schalen van '{clip_name}' (clip {clip_id}) mislukt: {exc}")
        return (scaled_count, scale_warnings)

    def _reconcile_v1_clips(
        self,
        placed_v1: List[Tuple[Dict[str, Any], Optional[int]]],
        seq_info: Optional[Dict[str, Any]] = None,
    ) -> List[Dict[str, Any]]:
        """Haalt echte clip-ID's en frame-grenzen op uit `inspect_sequence()` voor geplaatste V1-clips."""
        v1_track = self._find_v1_track(seq_info if seq_info is not None else self.inspect_sequence())
        v1_items = list((v1_track or {}).get("items") or [])
        by_clip_id: Dict[int, Dict[str, Any]] = {}
        by_start_frame: Dict[int, Dict[str, Any]] = {}
        for item in v1_items:
            if not isinstance(item, dict):
                continue
            cid = self._extract_placed_clip_id(item)
            if cid is not None:
                by_clip_id[cid] = item
            sf = item.get("startFrame")
            if isinstance(sf, int) and not isinstance(sf, bool) and sf not in by_start_frame:
                by_start_frame[sf] = item

        reconciled: List[Dict[str, Any]] = []
        for plan, cid in placed_v1:
            seq_item = by_clip_id.get(cid) if cid is not None else None
            if seq_item is None:
                seq_item = by_start_frame.get(int(plan["start_frame"]))
                if seq_item is not None:
                    cid = self._extract_placed_clip_id(seq_item)
            start_f = int(seq_item["startFrame"]) if seq_item and isinstance(seq_item.get("startFrame"), int) else int(plan["start_frame"])
            end_f = int(seq_item["endFrame"]) if seq_item and isinstance(seq_item.get("endFrame"), int) else int(plan["end_frame"])
            dur_f = int(seq_item["durationFrames"]) if seq_item and isinstance(seq_item.get("durationFrames"), int) else max(1, end_f - start_f)
            reconciled.append(
                {
                    "plan": plan,
                    "clip_id": cid,
                    "start_frame": start_f,
                    "end_frame": end_f,
                    "dur_frames": dur_f,
                }
            )
        reconciled.sort(key=lambda r: int(r["start_frame"]))
        return reconciled

    def _apply_cut_transition(
        self,
        cur_clip_id: Optional[int],
        cut_frame: int,
        effect: str,
        frames: int,
        *,
        prev_clip_id: Optional[int] = None,
    ) -> Any:
        """Past een video-overgang toe op een V1-cut, met fallback via `edge='out'` en playhead + targeting."""
        if cur_clip_id is not None:
            try:
                return self.apply_video_transition(
                    clip_id=cur_clip_id,
                    effect=effect,
                    frames=frames,
                    edge="in",
                    align="center",
                )
            except Exception:
                pass

        if prev_clip_id is not None:
            try:
                return self.apply_video_transition(
                    clip_id=prev_clip_id,
                    effect=effect,
                    frames=frames,
                    edge="out",
                    align="center",
                )
            except Exception:
                pass

        # Fallback: selectie leegmaken, V1 exclusief targeten en playhead exact op het cut-frame zetten
        self.select_timeline(clips=[], add=False, toggle=False)
        self.set_targeting(track="V1", targeted=True)
        self.set_playhead(time_frame(cut_frame))
        return self.apply_video_transition(
            effect=effect,
            frames=frames,
            align="center",
        )

    def assemble_timeline(
        self,
        timeline: Dict[str, Any],
        assets_by_id: Dict[str, Dict[str, Any]],
        audio_path: Optional[Union[str, Path]] = None,
        *,
        vault_dir: Optional[Union[str, Path]] = None,
        project_name: Optional[str] = None,
        sequence_name: Optional[str] = None,
        new_project: bool = False,
        create_sequence: bool = True,
        width: int = 1920,
        height: int = 1080,
        fps: Optional[float] = None,
        include_v2: bool = False,
        hide_v2: bool = True,
        include_v3_flashes: bool = False,
        scale_to_frame: bool = True,
        overlay_clips: Optional[List[Dict[str, Any]]] = None,
        transition_effect: Optional[str] = "Cross Dissolve",
        transition_frames: int = 8,
        transition_mode: str = "all_cuts",
        add_markers: bool = True,
        import_timeout: float = 30.0,
    ) -> Dict[str, Any]:
        """Bouwt een complete beat-synced tijdlijn live op in FilmCraft.

        Zet optioneel een nieuw project en/of sequence op, importeert de benodigde
        videoclips en master-audiotrack via `import_media`, plaatst alle V1-cuts op
        exacte integer-frames (aansluitend op basis van de actieve sequence-FPS) en
        optionele V2/V3 overlay-clips, en voegt naar keuze video-overgangen toe.
        """
        from timeline_state import TimelineState

        if isinstance(timeline, TimelineState):
            timeline = timeline.to_director_timeline()
        elif isinstance(timeline, dict) and "segments" in timeline and "slots" not in timeline:
            timeline = TimelineState.from_dict(timeline).to_director_timeline()

        req_fps = float(fps or timeline.get("fps") or 24.0)
        if req_fps <= 0:
            req_fps = 24.0
        slots = list(timeline.get("slots") or [])
        v3_flashes = list(timeline.get("v3_flashes") or [])
        markers = list(timeline.get("markers") or [])
        base_offset_sec = max(0.0, float(timeline.get("audio_start_sec") or 0.0))
        tl_end_sec = float(
            timeline.get("audio_end_sec")
            or (slots[-1]["end_sec"] if slots else base_offset_sec)
        )
        total_dur_sec = max(1.0 / req_fps, tl_end_sec - base_offset_sec)
        warnings: List[str] = []

        # 1. Verzamel en valideer alle V1, V2/V3 en audio-bestanden
        v1_raw: List[Dict[str, Any]] = []
        v2_raw: List[Dict[str, Any]] = []
        v3_raw: List[Dict[str, Any]] = []
        has_v2_runner_ups = False
        import_paths: List[str] = []
        seen_paths: set = set()

        def _register_path(p: Optional[Path]) -> Optional[str]:
            if p is None:
                return None
            p_str = str(p.resolve())
            if p_str not in seen_paths:
                seen_paths.add(p_str)
                import_paths.append(p_str)
            return p_str

        for idx, slot in enumerate(slots):
            if slot.get("is_gap_placeholder"):
                warnings.append(f"Slot {idx + 1}: story gap-placeholder overgeslagen.")
                continue
            v1_fid = str(slot.get("v1_file_id") or "").strip()
            v1_asset = assets_by_id.get(v1_fid)
            v1_path = self._resolve_asset_path(v1_asset, vault_dir=vault_dir)
            if v1_path is None:
                raw_slot_src = str(slot.get("v1_source_path") or slot.get("source_path") or "").strip()
                if raw_slot_src:
                    cand_p = Path(raw_slot_src).expanduser()
                    if cand_p.exists():
                        v1_path = cand_p.resolve()
            v1_pstr = _register_path(v1_path)
            if not v1_pstr:
                warnings.append(
                    f"Slot {idx + 1}: bronbestand voor '{slot.get('v1_filename') or v1_fid}' niet gevonden."
                )
                continue

            v1_mtype = str(
                slot.get("v1_media_type") or (v1_asset or {}).get("media_type") or "video"
            ).strip().lower()
            start_sec = float(slot.get("start_sec") or 0.0)
            end_sec = float(slot.get("end_sec") or 0.0)
            v1_raw.append(
                {
                    "slot_idx": idx,
                    "path": v1_pstr,
                    "start_sec": start_sec,
                    "end_sec": end_sec,
                    "in_sec": max(0.0, float(slot.get("v1_in_sec") or 0.0)),
                    "is_still": v1_mtype in ("image", "still", "photo"),
                    "transition_in": str(slot.get("transition_in") or "cut").lower(),
                }
            )

            if include_v2:
                v2_fid = str(slot.get("v2_file_id") or "").strip()
                if v2_fid and v2_fid != v1_fid:
                    v2_asset = assets_by_id.get(v2_fid)
                    v2_pstr = _register_path(self._resolve_asset_path(v2_asset, vault_dir=vault_dir))
                    if v2_pstr:
                        v2_mtype = str(
                            slot.get("v2_media_type") or (v2_asset or {}).get("media_type") or "video"
                        ).strip().lower()
                        v2_raw.append(
                            {
                                "slot_idx": idx,
                                "path": v2_pstr,
                                "start_sec": start_sec,
                                "end_sec": end_sec,
                                "in_sec": max(0.0, float(slot.get("v2_in_sec") or 0.0)),
                                "is_still": v2_mtype in ("image", "still", "photo"),
                            }
                        )
                        has_v2_runner_ups = True

        if overlay_clips:
            for ov in overlay_clips:
                ov_asset = assets_by_id.get(str(ov.get("file_id") or "").strip())
                raw_ov_path = ov.get("path")
                ov_path = Path(raw_ov_path).expanduser() if raw_ov_path else self._resolve_asset_path(ov_asset, vault_dir=vault_dir)
                if ov_path and ov_path.exists():
                    ov_pstr = _register_path(ov_path)
                    if ov_pstr:
                        ov_start_sec = float(ov.get("start_sec") or 0.0)
                        ov_dur_sec = float(ov.get("duration_sec") or (2.0 / req_fps))
                        v2_raw.append(
                            {
                                "path": ov_pstr,
                                "start_sec": ov_start_sec,
                                "duration_sec": ov_dur_sec,
                                "in_sec": max(0.0, float(ov.get("in_sec") or 0.0)),
                                "is_still": bool(ov.get("is_still", False)),
                            }
                        )

        if include_v3_flashes and v3_flashes:
            target_flash_raw = v3_raw if v2_raw else v2_raw
            for vf in v3_flashes:
                vf_fid = str(vf.get("file_id") or "").strip()
                vf_asset = assets_by_id.get(vf_fid)
                vf_pstr = _register_path(self._resolve_asset_path(vf_asset, vault_dir=vault_dir))
                if not vf_pstr:
                    continue
                vf_mtype = str(vf.get("media_type") or (vf_asset or {}).get("media_type") or "image").strip().lower()
                target_flash_raw.append(
                    {
                        "path": vf_pstr,
                        "start_sec": float(vf.get("start_sec") or 0.0),
                        "duration_sec": float(vf.get("duration_sec") or (2.0 / req_fps)),
                        "in_sec": max(0.0, float(vf.get("in_sec") or 0.0)),
                        "is_still": vf_mtype in ("image", "still", "photo"),
                    }
                )

        audio_pstr: Optional[str] = None
        if audio_path:
            ap = Path(audio_path).expanduser()
            if ap.exists():
                audio_pstr = _register_path(ap)
            else:
                warnings.append(f"Audiobestand niet gevonden op schijf: {ap}")

        if not v1_raw:
            raise ValueError("Geen geldige V1-videoclips gevonden om naar FilmCraft te sturen.")

        # 2. Project & schone sequence opzetten (of actieve gebruiken) en echte FPS uitlezen
        eff_proj_name = (project_name or "AI_Music_Video_01").strip() or "AI_Music_Video_01"
        eff_seq_name = (sequence_name or eff_proj_name).strip() or "Beat_Montage"

        if new_project:
            self.new_project(name=eff_proj_name)

        existing_seqs = self.get_sequences()
        if create_sequence or not existing_seqs:
            self.new_sequence(
                name=eff_seq_name,
                width=int(width),
                height=int(height),
                fps=req_fps,
                video_tracks=3,
                audio_tracks=2,
            )
        else:
            active_seq = next((s for s in existing_seqs if s.get("active")), None)
            if active_seq is None and existing_seqs[0].get("item") is not None:
                self.open_sequence(int(existing_seqs[0]["item"]))

        seq_info = self.inspect_sequence()
        seq_id = seq_info.get("id")
        active_seq_name = str(seq_info.get("name") or eff_seq_name)
        seq_fps = self._extract_sequence_fps(seq_info, req_fps)
        seq_settings = seq_info.get("settings") if isinstance(seq_info, dict) else {}
        seq_w = int((seq_settings or {}).get("width") or width)
        seq_h = int((seq_settings or {}).get("height") or height)
        total_dur_sec = max(1.0 / seq_fps, tl_end_sec - base_offset_sec)

        # 2b. Reken alle start- en eindtijden om naar exacte aaneensluitende integer-frames op basis van sequence-FPS
        v1_plan: List[Dict[str, Any]] = []
        v1_slot_frames: Dict[int, Tuple[int, int]] = {}
        snap_tolerance_frames = max(2, int(round(0.15 * seq_fps)))
        for entry in v1_raw:
            rel_start = max(0.0, entry["start_sec"] - base_offset_sec)
            rel_end = max(rel_start + (1.0 / seq_fps), entry["end_sec"] - base_offset_sec)
            start_frame = int(round(rel_start * seq_fps))
            if v1_plan:
                prev = v1_plan[-1]
                prev_end = int(prev["end_frame"])
                if start_frame < prev_end or abs(start_frame - prev_end) <= snap_tolerance_frames:
                    start_frame = prev_end
            end_frame = max(start_frame + 1, int(round(rel_end * seq_fps)))
            dur_frames = end_frame - start_frame
            plan_item = {
                "slot_idx": entry["slot_idx"],
                "path": entry["path"],
                "start_frame": start_frame,
                "end_frame": end_frame,
                "dur_frames": dur_frames,
                "in_sec": entry["in_sec"],
                "is_still": entry["is_still"],
                "transition_in": entry["transition_in"],
            }
            v1_plan.append(plan_item)
            v1_slot_frames[entry["slot_idx"]] = (start_frame, dur_frames)

        def _convert_overlay_plan(raw_list: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
            out: List[Dict[str, Any]] = []
            for entry in raw_list:
                slot_idx = entry.get("slot_idx")
                if slot_idx is not None and slot_idx in v1_slot_frames:
                    s_frame, d_frames = v1_slot_frames[slot_idx]
                elif "end_sec" in entry:
                    r_start = max(0.0, entry["start_sec"] - base_offset_sec)
                    r_end = max(r_start + (1.0 / seq_fps), entry["end_sec"] - base_offset_sec)
                    s_frame = int(round(r_start * seq_fps))
                    d_frames = max(1, int(round(r_end * seq_fps)) - s_frame)
                else:
                    r_start = max(0.0, entry["start_sec"] - base_offset_sec)
                    r_dur = max(1.0 / seq_fps, float(entry.get("duration_sec") or (2.0 / seq_fps)))
                    s_frame = int(round(r_start * seq_fps))
                    d_frames = max(1, int(round(r_dur * seq_fps)))
                out.append(
                    {
                        "path": entry["path"],
                        "start_frame": s_frame,
                        "dur_frames": d_frames,
                        "in_sec": entry["in_sec"],
                        "is_still": entry["is_still"],
                    }
                )
            return out

        v2_plan = _convert_overlay_plan(v2_raw)
        v3_plan = _convert_overlay_plan(v3_raw)

        # 3. Media importeren in batches met ruimere socket-timeout
        pre_existing_ids: set = set()
        for row in self._collect_project_item_rows():
            iid = self._extract_item_id(row)
            if iid is not None:
                pre_existing_ids.add(iid)

        import_results: List[Any] = []
        old_timeout = self.timeout
        try:
            self.timeout = max(old_timeout, float(import_timeout))
            if self._sock is not None:
                self._sock.settimeout(self.timeout)
            chunk_size = 50
            for start_i in range(0, len(import_paths), chunk_size):
                chunk = import_paths[start_i : start_i + chunk_size]
                if chunk:
                    import_results.append(self.import_media(chunk))
        finally:
            self.timeout = old_timeout
            if self._sock is not None:
                self._sock.settimeout(old_timeout)

        path_to_id = self._resolve_imported_item_ids(import_paths, pre_existing_ids, import_results)

        # 4. Master-audiotrack plaatsen op A1
        audio_placed = False
        if audio_pstr and audio_pstr in path_to_id:
            try:
                self.place_clip(
                    item_id=path_to_id[audio_pstr],
                    track="A1",
                    at=time_frame(0),
                    insert=False,
                    source_in=time_seconds(base_offset_sec) if base_offset_sec > 0.0 else None,
                    duration=time_seconds(total_dur_sec),
                    video=False,
                    audio=True,
                )
                audio_placed = True
            except Exception as exc:
                warnings.append(f"Audiotrack plaatsen op A1 mislukt: {exc}")
        elif audio_pstr:
            warnings.append(f"Geïmporteerde audiotrack '{Path(audio_pstr).name}' niet teruggevonden in project.")

        # 5. Video 1 clips plaatsen op exacte integer-frames
        placed_v1: List[Tuple[Dict[str, Any], Optional[int]]] = []
        for plan in v1_plan:
            iid = path_to_id.get(plan["path"])
            if iid is None:
                warnings.append(f"Geïmporteerd V1-item '{Path(plan['path']).name}' niet gevonden.")
                continue
            src_in = None if plan["is_still"] else (time_seconds(plan["in_sec"]) if plan["in_sec"] > 0.0 else None)
            try:
                res = self.place_clip(
                    item_id=iid,
                    track="V1",
                    at=time_frame(plan["start_frame"]),
                    insert=False,
                    source_in=src_in,
                    duration=time_frame(plan["dur_frames"]),
                    video=True,
                    audio=False,
                    match_sequence=False,
                )
                placed_v1.append((plan, self._extract_placed_clip_id(res)))
            except Exception as exc:
                warnings.append(f"V1 clip '{Path(plan['path']).name}' op frame {plan['start_frame']} mislukt: {exc}")

        if not placed_v1:
            raise RuntimeError(
                "Geen enkele V1-clip kon op de tijdlijn geplaatst worden: "
                + ("; ".join(warnings) if warnings else "onbekende fout")
            )

        # 6. Optionele overlay-clips plaatsen op Video 2 (en eventueel Video 3)
        v2_placed_count = 0
        for plan in v2_plan:
            iid = path_to_id.get(plan["path"])
            if iid is None:
                continue
            src_in = None if plan["is_still"] else (time_seconds(plan["in_sec"]) if plan["in_sec"] > 0.0 else None)
            try:
                self.place_clip(
                    item_id=iid,
                    track="V2",
                    at=time_frame(plan["start_frame"]),
                    insert=False,
                    source_in=src_in,
                    duration=time_frame(plan["dur_frames"]),
                    video=True,
                    audio=False,
                    match_sequence=False,
                )
                v2_placed_count += 1
            except Exception as exc:
                warnings.append(f"V2 overlay '{Path(plan['path']).name}' overgeslagen: {exc}")

        v2_hidden = False
        if include_v2 and has_v2_runner_ups and v2_placed_count > 0 and hide_v2:
            try:
                self.set_track_settings(track="V2", enabled=False, muted=True)
                v2_hidden = True
            except Exception as exc:
                warnings.append(f"Kon track V2 niet verbergen: {exc}")

        v3_placed_count = 0
        for plan in v3_plan:
            iid = path_to_id.get(plan["path"])
            if iid is None:
                continue
            src_in = None if plan["is_still"] else (time_seconds(plan["in_sec"]) if plan["in_sec"] > 0.0 else None)
            try:
                self.place_clip(
                    item_id=iid,
                    track="V3",
                    at=time_frame(plan["start_frame"]),
                    insert=False,
                    source_in=src_in,
                    duration=time_frame(plan["dur_frames"]),
                    video=True,
                    audio=False,
                    match_sequence=False,
                )
                v3_placed_count += 1
            except Exception as exc:
                warnings.append(f"V3 flash '{Path(plan['path']).name}' overgeslagen: {exc}")

        # 6b. Inspecteer geplaatste sequence-clips en schaal alle video-clips schermvullend (cover)
        seq_after_place: Optional[Dict[str, Any]] = None
        try:
            seq_after_place = self.inspect_sequence()
        except Exception as exc:
            warnings.append(f"Sequence-inspectie na plaatsing mislukt: {exc}")

        scaled_count = 0
        if scale_to_frame and seq_after_place is not None:
            try:
                item_resolutions = self._collect_item_resolutions(
                    assets_by_id=assets_by_id,
                    path_to_id=path_to_id,
                )
                scaled_count, scale_warnings = self._scale_sequence_clips(seq_after_place, item_resolutions)
                warnings.extend(scale_warnings)
            except Exception as exc:
                warnings.append(f"Automatisch schalen mislukt: {exc}")

        # 7. Echte clip-ID's verifiëren via inspect_sequence() en overgangen op aansluitende cuts toepassen
        transitions_applied = 0
        eff_transition = (transition_effect or "").strip()
        if eff_transition and transition_mode != "none" and int(transition_frames) > 0 and len(placed_v1) > 1:
            try:
                reconciled_v1 = self._reconcile_v1_clips(placed_v1, seq_info=seq_after_place)
            except Exception as exc:
                warnings.append(f"Sequence-inspectie voor overgangen mislukt: {exc}")
                reconciled_v1 = [
                    {
                        "plan": p,
                        "clip_id": cid,
                        "start_frame": int(p["start_frame"]),
                        "end_frame": int(p["end_frame"]),
                        "dur_frames": int(p["dur_frames"]),
                    }
                    for p, cid in placed_v1
                ]

            try:
                self.set_targeting(track="V1", targeted=True)
                self.set_targeting(track="V2", targeted=False)
                self.set_targeting(track="V3", targeted=False)
            except Exception:
                pass

            for idx in range(1, len(reconciled_v1)):
                prev_entry = reconciled_v1[idx - 1]
                cur_entry = reconciled_v1[idx]
                cur_plan = cur_entry["plan"]
                if transition_mode == "dissolve_slots" and cur_plan.get("transition_in") != "dissolve":
                    continue
                if cur_entry["start_frame"] != prev_entry["end_frame"]:
                    continue
                max_fit = min(int(prev_entry["dur_frames"]), int(cur_entry["dur_frames"]))
                if max_fit < 2:
                    continue
                eff_frames = max(1, min(int(transition_frames), max_fit))
                try:
                    self._apply_cut_transition(
                        cur_clip_id=cur_entry["clip_id"],
                        prev_clip_id=prev_entry["clip_id"],
                        cut_frame=int(cur_entry["start_frame"]),
                        effect=eff_transition,
                        frames=eff_frames,
                    )
                    transitions_applied += 1
                except Exception as exc:
                    warnings.append(f"Overgang bij cut {idx} mislukt: {exc}")

        # 8. Optionele sectie-/beat-markers toevoegen
        markers_added = 0
        if add_markers and markers:
            for mk in markers:
                m_sec = float(mk.get("time_sec") or 0.0) - base_offset_sec
                if 0.0 <= m_sec <= total_dur_sec:
                    try:
                        self.add_marker(
                            at=time_frame(int(round(m_sec * seq_fps))),
                            name=str(mk.get("label") or mk.get("name") or ""),
                            color=mk.get("color"),
                            fps=seq_fps,
                        )
                        markers_added += 1
                    except Exception:
                        pass

        return {
            "ok": True,
            "project_name": eff_proj_name,
            "sequence_name": active_seq_name,
            "sequence_id": seq_id,
            "width": seq_w,
            "height": seq_h,
            "fps": seq_fps,
            "imported_count": len(path_to_id),
            "v1_placed_count": len(placed_v1),
            "v2_placed_count": v2_placed_count,
            "v2_hidden": v2_hidden,
            "v3_placed_count": v3_placed_count,
            "scaled_count": scaled_count,
            "audio_placed": audio_placed,
            "transitions_applied": transitions_applied,
            "markers_added": markers_added,
            "warnings": warnings,
        }


if __name__ == "__main__":
    with FilmCraftBridge() as fc:
        project = fc.inspect_project()
        sequences = fc.get_sequences()
        active_seq = fc.inspect_sequence()
        tracks = fc.get_sequence_tracks()
        items = fc.get_project_items()

        print("Project:", json.dumps({"name": project.get("name"), "activeSequence": project.get("activeSequence")}, indent=2))
        print("Sequences:", json.dumps(sequences, indent=2))
        print(
            "Actieve sequence & tracks:",
            json.dumps(
                {
                    "id": active_seq.get("id"),
                    "name": active_seq.get("name"),
                    "durationFrames": active_seq.get("durationFrames"),
                    "videoTracks": [{"id": t.get("id"), "name": t.get("name"), "items": len(t.get("items", []))} for t in tracks["video"]],
                    "audioTracks": [{"id": t.get("id"), "name": t.get("name"), "items": len(t.get("items", []))} for t in tracks["audio"]],
                },
                indent=2,
            ),
        )
        print("Project items:", json.dumps(items.get("rows", []), indent=2))
