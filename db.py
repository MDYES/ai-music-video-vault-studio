"""SQLite database layer with safe zero-data-loss migrations for AI Video Vault."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import sqlite3
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TypeVar

import config
from media_utils import (
    get_media_thumbnail_b64,
    get_media_thumbnail_path,
    is_icloud_documents_path,
    resolve_media_path,
)

_T = TypeVar("_T")
_DB_WRITE_LOCK = threading.RLock()
_DB_MUTATION_VERSION: int = 0
_SQLITE_TIMEOUT_SEC = 30.0
_SQLITE_MAX_RETRIES = 5
_LOCAL_SAFE_DB_DIR = Path.home() / ".ai_music_video_vault"
_LOCAL_SAFE_DB_PATH = _LOCAL_SAFE_DB_DIR / "catalog.db"


def get_db_version() -> int:
    """Return a monotonic counter incremented after every committed SQLite write."""
    return _DB_MUTATION_VERSION


def _bump_db_version() -> int:
    global _DB_MUTATION_VERSION
    with _DB_WRITE_LOCK:
        _DB_MUTATION_VERSION += 1
        return _DB_MUTATION_VERSION

MEDIA_EXTRA_COLUMNS: dict[str, str] = {
    # Marc's ingest & original storyboard columns
    "file_hash": "TEXT",
    "parent_id": "TEXT",
    "scene_order": "INTEGER DEFAULT 999",
    "scene_label": "TEXT DEFAULT ''",
    "shot_type": "TEXT DEFAULT 'unknown'",
    "mood": "TEXT DEFAULT ''",
    # New analyzer & studio columns
    "auto_motion_energy": "REAL",
    "motion_curve_json": "TEXT DEFAULT '[]'",
    "best_in_sec": "REAL DEFAULT 0.0",
    "usable_start_sec": "REAL DEFAULT 0.0",
    "usable_end_sec": "REAL",
    "avg_brightness": "REAL",
    "dominant_color": "TEXT DEFAULT ''",
    "still_motion_preset": "TEXT DEFAULT 'auto'",
    "analyzed_at": "TEXT DEFAULT ''",
    "preview_muted": "INTEGER DEFAULT 0",
    "source_id": "TEXT DEFAULT ''",
    "source_url": "TEXT DEFAULT ''",
    "asset_origin": "TEXT DEFAULT ''",
    "actual_content_note": "TEXT DEFAULT ''",
    "is_plot_clip": "INTEGER DEFAULT 0",
}

SCENE_EXTRA_COLUMNS: dict[str, str] = {
    "mood_tags": "TEXT DEFAULT ''",
    "target_energy": "INTEGER DEFAULT 5",
    "updated_at": "TEXT DEFAULT ''",
}

SCENE_STORY_ANALYSIS_EXTRA_COLUMNS: dict[str, str] = {
    "content_hash": "TEXT DEFAULT ''",
    "storyboard_text": "TEXT DEFAULT ''",
    "scene_text": "TEXT DEFAULT ''",
    "beats_json": "TEXT DEFAULT '[]'",
    "assignments_json": "TEXT DEFAULT '[]'",
    "muted_json": "TEXT DEFAULT '[]'",
    "gaps_json": "TEXT DEFAULT '[]'",
    "updated_at": "TEXT DEFAULT ''",
}


def _ensure_scene_story_analysis_table(conn: sqlite3.Connection) -> bool:
    """Create scene_story_analysis if missing and add any missing columns safely."""
    did_ddl = False
    existing_tables = {
        r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
    }
    if "scene_story_analysis" not in existing_tables:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS scene_story_analysis (
                scene_key TEXT PRIMARY KEY,
                content_hash TEXT DEFAULT '',
                storyboard_text TEXT DEFAULT '',
                scene_text TEXT DEFAULT '',
                beats_json TEXT DEFAULT '[]',
                assignments_json TEXT DEFAULT '[]',
                muted_json TEXT DEFAULT '[]',
                gaps_json TEXT DEFAULT '[]',
                updated_at TEXT DEFAULT ''
            )
            """
        )
        did_ddl = True

    existing_cols = {
        row[1] for row in conn.execute("PRAGMA table_info(scene_story_analysis)").fetchall()
    }
    for col_name, col_def in SCENE_STORY_ANALYSIS_EXTRA_COLUMNS.items():
        if col_name not in existing_cols:
            conn.execute(f"ALTER TABLE scene_story_analysis ADD COLUMN {col_name} {col_def}")
            did_ddl = True
    return did_ddl


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cleanup_wal_sidecars(db_file: Path) -> None:
    """Remove leftover -wal/-shm sidecars that trigger iCloud Drive disk I/O errors on macOS."""
    for suffix in ("-wal", "-shm"):
        sidecar = Path(f"{db_file}{suffix}")
        try:
            if sidecar.exists():
                sidecar.unlink(missing_ok=True)
        except OSError:
            pass


def _migrate_db_to_local_if_needed(src_db: Path, local_db: Path) -> None:
    """One-time atomic migration of catalog.db from iCloud-synced Documents to ~/.ai_music_video_vault/catalog.db."""
    with _DB_WRITE_LOCK:
        try:
            if local_db.exists() and local_db.stat().st_size > 0:
                return
        except OSError:
            pass
        try:
            if not src_db.exists() or src_db.stat().st_size <= 0:
                return
        except OSError:
            return

        local_db.parent.mkdir(parents=True, exist_ok=True)
        tmp_db = local_db.with_suffix(".db.migrating")
        migrated = False
        src_conn: sqlite3.Connection | None = None
        dst_conn: sqlite3.Connection | None = None
        try:
            src_conn = sqlite3.connect(str(src_db), timeout=_SQLITE_TIMEOUT_SEC, check_same_thread=False)
            dst_conn = sqlite3.connect(str(tmp_db), timeout=_SQLITE_TIMEOUT_SEC, check_same_thread=False)
            src_conn.backup(dst_conn)
            dst_conn.commit()
            migrated = True
        except Exception:
            migrated = False
        finally:
            if dst_conn is not None:
                try:
                    dst_conn.close()
                except Exception:
                    pass
            if src_conn is not None:
                try:
                    src_conn.close()
                except Exception:
                    pass

        if not migrated:
            try:
                shutil.copy2(src_db, tmp_db)
                migrated = True
            except OSError:
                migrated = False

        if migrated and tmp_db.exists() and tmp_db.stat().st_size > 0:
            os.replace(tmp_db, local_db)
            _cleanup_wal_sidecars(local_db)
        else:
            try:
                tmp_db.unlink(missing_ok=True)
            except OSError:
                pass


def resolve_db_path(db_path: Path | None = None) -> Path:
    """Resolve the active SQLite file path, migrating out of iCloud-synced Documents automatically."""
    if db_path is not None:
        return Path(db_path)
    env_db = os.environ.get("AI_VAULT_DB_PATH", "").strip()
    if env_db:
        return Path(env_db).expanduser().resolve()
    if os.environ.get("AI_VAULT_DIR", "").strip():
        return config.DB_PATH
    if is_icloud_documents_path(config.DB_PATH):
        _migrate_db_to_local_if_needed(config.DB_PATH, _LOCAL_SAFE_DB_PATH)
        return _LOCAL_SAFE_DB_PATH
    return config.DB_PATH


def _configure_conn(conn: sqlite3.Connection) -> None:
    """Apply macOS / iCloud-safe PRAGMAs (DELETE journal mode avoids -wal/-shm sync conflicts)."""
    conn.row_factory = sqlite3.Row
    for pragma in (
        "PRAGMA busy_timeout = 30000",
        "PRAGMA journal_mode = DELETE",
        "PRAGMA synchronous = NORMAL",
        "PRAGMA temp_store = MEMORY",
    ):
        try:
            conn.execute(pragma)
        except sqlite3.OperationalError:
            pass


def _conn_db_file(conn: sqlite3.Connection) -> Path | None:
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        for r in rows:
            if r[1] == "main" and r[2]:
                return Path(r[2])
    except Exception:
        pass
    return None


def _is_retryable_sqlite_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc).lower()
    return any(
        tok in msg
        for tok in ("disk i/o", "locked", "busy", "ioerr", "protocol", "cantopen", "readonly")
    )


def _run_with_io_retry(
    conn: sqlite3.Connection,
    fn: Callable[[sqlite3.Connection], _T],
    *,
    is_write: bool = False,
) -> _T:
    """Execute a DB operation under a threading.RLock with up to 5 retries & fresh connection fallback."""
    with _DB_WRITE_LOCK:
        last_exc: Exception | None = None
        active_conn = conn
        opened_fresh: sqlite3.Connection | None = None
        try:
            for attempt in range(_SQLITE_MAX_RETRIES):
                try:
                    res = fn(active_conn)
                    if is_write:
                        if active_conn.in_transaction:
                            active_conn.commit()
                        _bump_db_version()
                    return res
                except sqlite3.OperationalError as exc:
                    if not _is_retryable_sqlite_error(exc):
                        raise
                    last_exc = exc
                    try:
                        if active_conn.in_transaction:
                            active_conn.rollback()
                    except sqlite3.Error:
                        pass
                    if attempt + 1 >= _SQLITE_MAX_RETRIES:
                        break
                    time.sleep(0.08 * (attempt + 1))
                    db_file = _conn_db_file(active_conn) or resolve_db_path()
                    if opened_fresh is not None:
                        try:
                            opened_fresh.close()
                        except Exception:
                            pass
                    opened_fresh = sqlite3.connect(
                        str(db_file),
                        timeout=_SQLITE_TIMEOUT_SEC,
                        check_same_thread=False,
                    )
                    _configure_conn(opened_fresh)
                    active_conn = opened_fresh
            assert last_exc is not None
            raise last_exc
        finally:
            if opened_fresh is not None:
                try:
                    if opened_fresh.in_transaction:
                        opened_fresh.rollback()
                except sqlite3.Error:
                    pass
                try:
                    opened_fresh.close()
                except Exception:
                    pass


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    """Open SQLite connection with macOS/iCloud-safe PRAGMAs and safely apply schema migrations."""
    target = resolve_db_path(db_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with _DB_WRITE_LOCK:
        conn = sqlite3.connect(str(target), timeout=_SQLITE_TIMEOUT_SEC, check_same_thread=False)
        _configure_conn(conn)

        def _init_schema(cn: sqlite3.Connection) -> None:
            c = cn.cursor()
            existing_tables = {
                r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            did_ddl = False

            # Core media_assets table (matches Marc's original + ingest.py schema)
            if "media_assets" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS media_assets (
                        file_id TEXT PRIMARY KEY,
                        file_hash TEXT,
                        filename TEXT,
                        rel_path TEXT,
                        media_type TEXT,
                        platform TEXT DEFAULT 'vault',
                        prompt TEXT DEFAULT '',
                        parent_id TEXT,
                        duration_sec REAL DEFAULT 0.0,
                        fps REAL DEFAULT 24.0,
                        resolution TEXT DEFAULT '',
                        motion_energy INTEGER DEFAULT 5,
                        camera_move TEXT DEFAULT 'unknown',
                        tags TEXT DEFAULT '',
                        rating INTEGER DEFAULT 3,
                        created_at TEXT DEFAULT '',
                        scene_order INTEGER DEFAULT 999,
                        scene_label TEXT DEFAULT '',
                        shot_type TEXT DEFAULT 'unknown',
                        mood TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            existing_cols = {row[1] for row in c.execute("PRAGMA table_info(media_assets)").fetchall()}
            for col_name, col_def in MEDIA_EXTRA_COLUMNS.items():
                if col_name not in existing_cols:
                    c.execute(f"ALTER TABLE media_assets ADD COLUMN {col_name} {col_def}")
                    did_ddl = True

            existing_indexes = {
                r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()
            }
            if "idx_media_assets_file_hash" not in existing_indexes:
                c.execute(
                    """
                    CREATE UNIQUE INDEX IF NOT EXISTS idx_media_assets_file_hash
                    ON media_assets(file_hash)
                    WHERE file_hash IS NOT NULL
                    """
                )
                did_ddl = True
            if "idx_media_assets_source_id" not in existing_indexes:
                c.execute(
                    """
                    CREATE INDEX IF NOT EXISTS idx_media_assets_source_id
                    ON media_assets(source_id)
                    WHERE source_id IS NOT NULL AND source_id != ''
                    """
                )
                did_ddl = True

            if "music_tracks" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS music_tracks (
                        track_id TEXT PRIMARY KEY,
                        filename TEXT,
                        abs_path TEXT,
                        duration_sec REAL,
                        bpm REAL,
                        is_beat_driven INTEGER DEFAULT 1,
                        beat_clarity REAL DEFAULT 0.5,
                        beats_json TEXT DEFAULT '[]',
                        downbeats_json TEXT DEFAULT '[]',
                        phrases_json TEXT DEFAULT '[]',
                        energy_curve_json TEXT DEFAULT '[]',
                        percussive_curve_json TEXT DEFAULT '[]',
                        harmonic_curve_json TEXT DEFAULT '[]',
                        sections_json TEXT DEFAULT '[]',
                        analyzed_at TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            if "edit_projects" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS edit_projects (
                        project_id TEXT PRIMARY KEY,
                        name TEXT,
                        track_id TEXT,
                        fps REAL DEFAULT 24.0,
                        width INTEGER DEFAULT 3840,
                        height INTEGER DEFAULT 2160,
                        settings_json TEXT DEFAULT '{}',
                        timeline_json TEXT DEFAULT '{}',
                        takes_json TEXT DEFAULT '{}',
                        created_at TEXT DEFAULT '',
                        updated_at TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            if "scenes" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS scenes (
                        scene_id TEXT PRIMARY KEY,
                        name TEXT UNIQUE NOT NULL,
                        sort_order INTEGER DEFAULT 10,
                        color TEXT DEFAULT '#8b5cf6',
                        notes TEXT DEFAULT '',
                        mood_tags TEXT DEFAULT '',
                        target_energy INTEGER DEFAULT 5,
                        created_at TEXT DEFAULT '',
                        updated_at TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            scene_cols = {row[1] for row in c.execute("PRAGMA table_info(scenes)").fetchall()}
            for col_name, col_def in SCENE_EXTRA_COLUMNS.items():
                if col_name not in scene_cols:
                    c.execute(f"ALTER TABLE scenes ADD COLUMN {col_name} {col_def}")
                    did_ddl = True

            if "studio_settings" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS studio_settings (
                        key TEXT PRIMARY KEY,
                        value_json TEXT NOT NULL,
                        updated_at TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            if "ignored_remote_assets" not in existing_tables:
                c.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ignored_remote_assets (
                        remote_key TEXT PRIMARY KEY,
                        source TEXT DEFAULT '',
                        created_at TEXT DEFAULT ''
                    )
                    """
                )
                did_ddl = True

            if _ensure_scene_story_analysis_table(cn):
                did_ddl = True

            if did_ddl or cn.in_transaction:
                cn.commit()

        _run_with_io_retry(conn, _init_schema)
        return conn


SCENE_COLORS = [
    "#8b5cf6",
    "#06b6d4",
    "#ec4899",
    "#10b981",
    "#f59e0b",
    "#6366f1",
    "#14b8a6",
    "#f43f5e",
    "#a855f7",
    "#38bdf8",
]


def _make_scene_id(name: str) -> str:
    slug = "".join(ch if ch.isalnum() else "_" for ch in name.lower()).strip("_")[:24] or "scene"
    short_hash = str(uuid.uuid5(uuid.NAMESPACE_DNS, name.strip().lower())).split("-")[0]
    return f"sc_{slug}_{short_hash}"


def _atomic_write_json(target: Path, payload: Any) -> None:
    """Write JSON atomically via temp file so iCloud sync or concurrent readers never observe partial JSON."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(f"{target.suffix}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, indent=2, ensure_ascii=False)
        os.replace(tmp_path, target)
    except OSError:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        # Fallback direct write (non-fatal if iCloud transiently locks the JSON mirror)
        try:
            with open(target, "w", encoding="utf-8") as f:
                json.dump(payload, f, indent=2, ensure_ascii=False)
        except OSError:
            pass


def sync_scenes_json(conn: sqlite3.Connection, scenes_path: Path | None = None) -> None:
    """Export the ordered scenes collection with AI descriptions to _catalog/scenes.json."""
    target = Path(scenes_path) if scenes_path is not None else config.SCENES_JSON_PATH
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM scenes ORDER BY sort_order ASC, name ASC").fetchall(),
    )
    _atomic_write_json(target, [dict(r) for r in rows])


def sync_scenes_from_assets(conn: sqlite3.Connection) -> None:
    """Auto-seed the scenes collection from any non-empty scene_label already present in media_assets."""
    def _do(cn: sqlite3.Connection) -> bool:
        existing_rows = cn.execute("SELECT scene_id, name, sort_order FROM scenes").fetchall()
        existing_names = {r["name"]: r for r in existing_rows}
        max_order = max((int(r["sort_order"] or 0) for r in existing_rows), default=0)

        asset_scenes = cn.execute(
            """
            SELECT TRIM(scene_label) AS lbl, MIN(COALESCE(scene_order, 999)) AS min_ord
            FROM media_assets
            WHERE scene_label IS NOT NULL AND TRIM(scene_label) != ''
            GROUP BY TRIM(scene_label)
            ORDER BY min_ord ASC, lbl ASC
            """
        ).fetchall()

        inserted = False
        color_idx = len(existing_rows)
        now = utc_now_iso()
        for row in asset_scenes:
            lbl = row["lbl"]
            if lbl and lbl not in existing_names:
                max_order += 1
                col = SCENE_COLORS[color_idx % len(SCENE_COLORS)]
                color_idx += 1
                cn.execute(
                    """
                    INSERT OR IGNORE INTO scenes (scene_id, name, sort_order, color, notes, mood_tags, target_energy, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', '', 5, ?, ?)
                    """,
                    (_make_scene_id(lbl), lbl, max_order, col, now, now),
                )
                existing_names[lbl] = {"name": lbl, "sort_order": max_order}
                inserted = True
        if inserted:
            cn.commit()
        return inserted

    if _run_with_io_retry(conn, _do, is_write=True):
        sync_scenes_json(conn)


def _collect_backup_scene_data(catalog_dir: Path | None = None) -> tuple[list[dict[str, Any]], list[dict[str, Any]], str]:
    """Read recoverable scene definitions and clip-scene links from scenes.json / _backups."""
    cat_dir = Path(catalog_dir) if catalog_dir is not None else config.CATALOG_DIR
    scenes_by_name: dict[str, dict[str, Any]] = {}
    assigns_by_fid: dict[str, dict[str, Any]] = {}
    sources_used: list[str] = []

    json_candidates: list[Path] = []
    scenes_json = cat_dir / "scenes.json"
    if scenes_json.exists():
        json_candidates.append(scenes_json)
    backups_root = cat_dir / "_backups"
    if backups_root.exists():
        json_candidates.extend(sorted(backups_root.glob("*/scenes.json.bak"), reverse=True))

    for jp in json_candidates:
        try:
            raw = json.loads(jp.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(raw, list) and raw:
            added_here = False
            for sc in raw:
                if not isinstance(sc, dict):
                    continue
                nm = str(sc.get("name") or "").strip()
                if nm and nm not in scenes_by_name:
                    scenes_by_name[nm] = dict(sc)
                    added_here = True
            if added_here:
                sources_used.append(jp.name)

    db_candidates: list[Path] = []
    if backups_root.exists():
        db_candidates.extend(sorted(backups_root.glob("*/catalog.db.bak"), reverse=True))

    for db_bak in db_candidates:
        b_conn: sqlite3.Connection | None = None
        try:
            b_conn = sqlite3.connect(f"file:{db_bak.resolve()}?mode=ro", uri=True, timeout=5.0)
            b_conn.row_factory = sqlite3.Row
            tables = {r[0] for r in b_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
            used_db = False
            if "scenes" in tables:
                for row in b_conn.execute("SELECT * FROM scenes ORDER BY sort_order ASC, name ASC").fetchall():
                    d = dict(row)
                    nm = str(d.get("name") or "").strip()
                    if nm and nm not in scenes_by_name:
                        scenes_by_name[nm] = d
                        used_db = True
            if "media_assets" in tables:
                cols = {r[1] for r in b_conn.execute("PRAGMA table_info(media_assets)").fetchall()}
                if "scene_label" in cols:
                    sel_cols = ["file_id", "scene_label"]
                    sel_cols.append("file_hash" if "file_hash" in cols else "'' AS file_hash")
                    sel_cols.append("scene_order" if "scene_order" in cols else "999 AS scene_order")
                    q = f"SELECT {', '.join(sel_cols)} FROM media_assets WHERE TRIM(COALESCE(scene_label, '')) != ''"
                    for row in b_conn.execute(q).fetchall():
                        d = dict(row)
                        fid = str(d.get("file_id") or "").strip()
                        lbl = str(d.get("scene_label") or "").strip()
                        if fid and lbl and fid not in assigns_by_fid:
                            assigns_by_fid[fid] = d
                            used_db = True
                            if lbl not in scenes_by_name:
                                scenes_by_name[lbl] = {"name": lbl}
            if used_db:
                sources_used.append(f"{db_bak.parent.name}/{db_bak.name}")
        except Exception:
            continue
        finally:
            if b_conn is not None:
                try:
                    b_conn.close()
                except Exception:
                    pass

    ordered_scenes = sorted(
        scenes_by_name.values(),
        key=lambda s: (int(s.get("sort_order") if s.get("sort_order") is not None else 999999), str(s.get("name") or "")),
    )
    src_label = sources_used[0] if sources_used else ""
    return ordered_scenes, list(assigns_by_fid.values()), src_label


def inspect_backup_scenes(conn: sqlite3.Connection, catalog_dir: Path | None = None) -> dict[str, Any]:
    """Report how many missing scenes or unassigned clip-scene links exist in local backups."""
    bak_scenes, bak_assigns, src_label = _collect_backup_scene_data(catalog_dir=catalog_dir)
    if not bak_scenes and not bak_assigns:
        return {"has_recoverable": False, "recoverable_scenes": 0, "recoverable_assignments": 0, "source": ""}

    cur_scene_names = {
        str(r["name"] or "").strip()
        for r in _run_with_io_retry(conn, lambda cn: cn.execute("SELECT name FROM scenes").fetchall())
    }
    missing_scenes = sum(
        1 for sc in bak_scenes if str(sc.get("name") or "").strip() and str(sc.get("name") or "").strip() not in cur_scene_names
    )

    by_fid: dict[str, dict[str, Any]] = {}
    by_hash: dict[str, dict[str, Any]] = {}
    for a in bak_assigns:
        fid = str(a.get("file_id") or "").strip()
        fh = str(a.get("file_hash") or "").strip()
        if fid and fid not in by_fid:
            by_fid[fid] = a
        if fh and fh not in by_hash:
            by_hash[fh] = a

    missing_assigns = 0
    if by_fid or by_hash:
        cur_unassigned = _run_with_io_retry(
            conn,
            lambda cn: cn.execute(
                "SELECT file_id, file_hash FROM media_assets WHERE TRIM(COALESCE(scene_label, '')) = ''"
            ).fetchall(),
        )
        for row in cur_unassigned:
            fid = str(row["file_id"] or "").strip()
            fh = str(row["file_hash"] or "").strip()
            if (fid and fid in by_fid) or (fh and fh in by_hash):
                missing_assigns += 1

    return {
        "has_recoverable": bool(missing_scenes > 0 or missing_assigns > 0),
        "recoverable_scenes": int(missing_scenes),
        "recoverable_assignments": int(missing_assigns),
        "source": src_label,
    }


def restore_scenes_from_backups(conn: sqlite3.Connection, catalog_dir: Path | None = None) -> dict[str, Any]:
    """Strictly additive zero-data-loss restoration of missing scenes & clip assignments from backups."""
    cat_dir = Path(catalog_dir) if catalog_dir is not None else config.CATALOG_DIR
    bak_scenes, bak_assigns, src_label = _collect_backup_scene_data(catalog_dir=cat_dir)
    if not bak_scenes and not bak_assigns:
        return {"restored_scenes": 0, "restored_assignments": 0, "source": ""}

    by_fid: dict[str, dict[str, Any]] = {}
    by_hash: dict[str, dict[str, Any]] = {}
    for a in bak_assigns:
        fid = str(a.get("file_id") or "").strip()
        fh = str(a.get("file_hash") or "").strip()
        if fid and fid not in by_fid:
            by_fid[fid] = a
        if fh and fh not in by_hash:
            by_hash[fh] = a

    def _do(cn: sqlite3.Connection) -> tuple[int, int]:
        existing_rows = cn.execute("SELECT name, sort_order FROM scenes").fetchall()
        existing_names = {str(r["name"] or "").strip() for r in existing_rows}
        max_order = max((int(r["sort_order"] or 0) for r in existing_rows), default=0)
        now = utc_now_iso()
        res_scenes = 0

        for idx, sc in enumerate(bak_scenes, start=1):
            nm = str(sc.get("name") or "").strip()
            if not nm or nm in existing_names:
                continue
            sid = str(sc.get("scene_id") or "").strip() or _make_scene_id(nm)
            raw_ord = sc.get("sort_order")
            s_ord = int(raw_ord) if raw_ord is not None else (max_order + idx)
            col = str(sc.get("color") or "").strip()
            if not col.startswith("#"):
                col = SCENE_COLORS[(len(existing_names) + res_scenes) % len(SCENE_COLORS)]
            notes = str(sc.get("notes") or "")
            m_tags = str(sc.get("mood_tags") or "")
            t_eng = int(sc.get("target_energy") if sc.get("target_energy") is not None else 5)
            c_at = str(sc.get("created_at") or now)
            u_at = str(sc.get("updated_at") or now)
            cur = cn.execute(
                """
                INSERT OR IGNORE INTO scenes (scene_id, name, sort_order, color, notes, mood_tags, target_energy, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, nm, s_ord, col, notes, m_tags, max(1, min(10, t_eng)), c_at, u_at),
            )
            if cur.rowcount and cur.rowcount > 0:
                existing_names.add(nm)
                res_scenes += 1

        res_assigns = 0
        if by_fid or by_hash:
            cur_unassigned = cn.execute(
                "SELECT file_id, file_hash, scene_order FROM media_assets WHERE TRIM(COALESCE(scene_label, '')) = ''"
            ).fetchall()
            for row in cur_unassigned:
                fid = str(row["file_id"] or "").strip()
                fh = str(row["file_hash"] or "").strip()
                match = by_fid.get(fid) or (by_hash.get(fh) if fh else None)
                if not match:
                    continue
                lbl = str(match.get("scene_label") or "").strip()
                if not lbl:
                    continue
                if lbl not in existing_names:
                    max_order += 1
                    col = SCENE_COLORS[len(existing_names) % len(SCENE_COLORS)]
                    cur2 = cn.execute(
                        """
                        INSERT OR IGNORE INTO scenes (scene_id, name, sort_order, color, notes, mood_tags, target_energy, created_at, updated_at)
                        VALUES (?, ?, ?, ?, '', '', 5, ?, ?)
                        """,
                        (_make_scene_id(lbl), lbl, max_order, col, now, now),
                    )
                    existing_names.add(lbl)
                    if cur2.rowcount and cur2.rowcount > 0:
                        res_scenes += 1
                cur_ord = row["scene_order"]
                bak_ord = match.get("scene_order")
                if (cur_ord is None or int(cur_ord) >= 999) and bak_ord is not None and int(bak_ord) < 999:
                    cn.execute(
                        "UPDATE media_assets SET scene_label = ?, scene_order = ? WHERE file_id = ?",
                        (lbl, int(bak_ord), row["file_id"]),
                    )
                else:
                    cn.execute(
                        "UPDATE media_assets SET scene_label = ? WHERE file_id = ?",
                        (lbl, row["file_id"]),
                    )
                res_assigns += 1

        if res_scenes or res_assigns:
            cn.commit()
        return res_scenes, res_assigns

    restored_scenes, restored_assigns = _run_with_io_retry(conn, _do, is_write=True)
    if restored_scenes or restored_assigns:
        scenes_out = (cat_dir / "scenes.json") if catalog_dir is not None else config.SCENES_JSON_PATH
        json_out = (cat_dir / "catalog.json") if catalog_dir is not None else config.JSON_PATH
        sync_scenes_json(conn, scenes_path=scenes_out)
        sync_json_and_sidecar(conn, vault_dir=cat_dir.parent if catalog_dir is not None else None, json_path=json_out)

    return {
        "restored_scenes": int(restored_scenes),
        "restored_assignments": int(restored_assigns),
        "source": src_label,
    }


def list_scenes(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """Return ordered scene chapters from the scenes collection (synced with media_assets)."""
    sync_scenes_from_assets(conn)
    try:
        cnt_row = _run_with_io_retry(conn, lambda cn: cn.execute("SELECT COUNT(*) FROM scenes").fetchone())
        if (cnt_row[0] if cnt_row else 0) == 0:
            restore_scenes_from_backups(conn)
    except Exception:
        pass
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM scenes ORDER BY sort_order ASC, name ASC").fetchall(),
    )
    out = []
    for r in rows:
        d = dict(r)
        if d.get("target_energy") is None:
            d["target_energy"] = 5
        if d.get("mood_tags") is None:
            d["mood_tags"] = ""
        if d.get("notes") is None:
            d["notes"] = ""
        out.append(d)
    return out


def create_scene(
    conn: sqlite3.Connection,
    name: str,
    color: str | None = None,
    notes: str = "",
    mood_tags: str = "",
    target_energy: int = 5,
) -> dict[str, Any]:
    """Create a scene chapter cleanly (idempotent if name already exists)."""
    clean = (name or "").strip()
    if not clean:
        raise ValueError("Scène-naam mag niet leeg zijn.")
    sync_scenes_from_assets(conn)

    def _do(cn: sqlite3.Connection) -> tuple[dict[str, Any], bool]:
        existing = cn.execute("SELECT * FROM scenes WHERE name = ?", (clean,)).fetchone()
        if existing:
            return dict(existing), False

        rows = cn.execute("SELECT sort_order FROM scenes").fetchall()
        max_order = max((int(r["sort_order"] or 0) for r in rows), default=0)
        chosen_color = color if (color and color.startswith("#")) else SCENE_COLORS[len(rows) % len(SCENE_COLORS)]
        scene_id = _make_scene_id(clean)
        now = utc_now_iso()
        cn.execute(
            """
            INSERT OR IGNORE INTO scenes (scene_id, name, sort_order, color, notes, mood_tags, target_energy, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (scene_id, clean, max_order + 1, chosen_color, notes.strip(), mood_tags.strip(), int(target_energy), now, now),
        )
        cn.commit()
        row = cn.execute("SELECT * FROM scenes WHERE name = ?", (clean,)).fetchone()
        return (dict(row) if row else {"scene_id": scene_id, "name": clean}), True

    result, created = _run_with_io_retry(conn, _do, is_write=True)
    if created:
        sync_scenes_json(conn)
    return result


def update_scene_details(
    conn: sqlite3.Connection,
    scene_id: str,
    name: str | None = None,
    sort_order: int | None = None,
    color: str | None = None,
    notes: str | None = None,
    mood_tags: str | None = None,
    target_energy: int | None = None,
) -> None:
    """Update a scene's AI description, mood tags, target energy, color, sort order, or name atomically."""
    def _do(cn: sqlite3.Connection) -> tuple[bool, bool]:
        row = cn.execute("SELECT * FROM scenes WHERE scene_id = ?", (scene_id,)).fetchone()
        if not row:
            return False, False
        old_name = row["name"]
        new_name = (name if name is not None else old_name).strip() or old_name
        merged_into_existing = False
        target_sid = scene_id

        if new_name != old_name:
            clash = cn.execute("SELECT scene_id FROM scenes WHERE name = ? AND scene_id != ?", (new_name, scene_id)).fetchone()
            if clash:
                cn.execute("UPDATE media_assets SET scene_label = ? WHERE TRIM(scene_label) = ?", (new_name, old_name))
                cn.execute("DELETE FROM scenes WHERE scene_id = ?", (scene_id,))
                target_sid = clash["scene_id"]
                merged_into_existing = True
            else:
                cn.execute("UPDATE media_assets SET scene_label = ? WHERE TRIM(scene_label) = ?", (new_name, old_name))

        fields: dict[str, Any] = {"updated_at": utc_now_iso()}
        if not merged_into_existing:
            fields["name"] = new_name
        if sort_order is not None:
            fields["sort_order"] = int(sort_order)
        if color is not None and color.startswith("#"):
            fields["color"] = color
        if notes is not None:
            fields["notes"] = notes.strip()
        if mood_tags is not None:
            fields["mood_tags"] = mood_tags.strip()
        if target_energy is not None:
            fields["target_energy"] = max(1, min(10, int(target_energy)))

        assignments = ", ".join(f"{k} = ?" for k in fields)
        cn.execute(f"UPDATE scenes SET {assignments} WHERE scene_id = ?", list(fields.values()) + [target_sid])
        cn.commit()
        return True, (new_name != old_name)

    updated, renamed = _run_with_io_retry(conn, _do, is_write=True)
    if updated:
        sync_scenes_json(conn)
        if renamed:
            sync_json_and_sidecar(conn)


def reorder_scenes(conn: sqlite3.Connection, ordered_scene_ids: list[str]) -> None:
    """Assign clean 1, 2, 3... sort_order to scenes in the higher-level chapter sequence."""
    now = utc_now_iso()
    def _do(cn: sqlite3.Connection) -> None:
        for idx, sid in enumerate(ordered_scene_ids, start=1):
            cn.execute(
                "UPDATE scenes SET sort_order = ?, updated_at = ? WHERE scene_id = ?",
                (idx, now, sid),
            )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_scenes_json(conn)


def apply_board_layout(
    conn: sqlite3.Connection,
    ordered_scene_ids: list[str],
    clips_by_scene: dict[str, list[str]],
    muted_ids: list[str] | set[str] | None = None,
) -> None:
    """Atomically apply visual drag-board scene order (1, 2, 3...), per-scene clip order, and optional mute flags."""
    now = utc_now_iso()
    muted_set = set(muted_ids) if muted_ids is not None else None

    def _do(cn: sqlite3.Connection) -> None:
        for idx, sid in enumerate(ordered_scene_ids, start=1):
            cn.execute(
                "UPDATE scenes SET sort_order = ?, updated_at = ? WHERE scene_id = ?",
                (idx, now, sid),
            )
        for scene_name, file_ids in clips_by_scene.items():
            clean_lbl = (scene_name or "").strip()
            for pos, fid in enumerate(file_ids, start=1):
                if muted_set is not None:
                    cn.execute(
                        "UPDATE media_assets SET scene_label = ?, scene_order = ?, preview_muted = ? WHERE file_id = ?",
                        (clean_lbl, pos, 1 if fid in muted_set else 0, fid),
                    )
                else:
                    cn.execute(
                        "UPDATE media_assets SET scene_label = ?, scene_order = ? WHERE file_id = ?",
                        (clean_lbl, pos, fid),
                    )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_scenes_json(conn)
    sync_json_and_sidecar(conn)


def set_asset_preview_muted(conn: sqlite3.Connection, file_id: str, muted: bool) -> None:
    """Persist mute-for-preview toggle for a single asset."""
    val = 1 if muted else 0

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute("UPDATE media_assets SET preview_muted = ? WHERE file_id = ?", (val, file_id))
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_json_and_sidecar(conn)


def set_asset_plot_clip(conn: sqlite3.Connection, file_id: str, is_plot_clip: bool) -> None:
    """Persist Plot-clip protection flag for a single asset so beat-matcher keeps longer narrative duration."""
    val = 1 if is_plot_clip else 0

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute("UPDATE media_assets SET is_plot_clip = ? WHERE file_id = ?", (val, file_id))
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_json_and_sidecar(conn)


def set_assets_preview_muted_batch(conn: sqlite3.Connection, file_ids: list[str], muted: bool) -> None:
    """Bulk update preview_muted flag for a list of assets."""
    if not file_ids:
        return
    val = 1 if muted else 0

    def _do(cn: sqlite3.Connection) -> None:
        for fid in file_ids:
            cn.execute("UPDATE media_assets SET preview_muted = ? WHERE file_id = ?", (val, fid))
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_json_and_sidecar(conn)


def update_scene_sort_order(conn: sqlite3.Connection, scene_id: str, new_order: int) -> None:
    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(
            "UPDATE scenes SET sort_order = ?, updated_at = ? WHERE scene_id = ?",
            (int(new_order), utc_now_iso(), scene_id),
        )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_scenes_json(conn)


def update_scene_color(conn: sqlite3.Connection, scene_id: str, color: str) -> None:
    update_scene_details(conn, scene_id, color=color)


def rename_scene(conn: sqlite3.Connection, scene_id: str, new_name: str) -> None:
    """Rename a scene in the collection AND cascade to all linked media_assets + catalog.json."""
    update_scene_details(conn, scene_id, name=new_name)


def delete_scene(conn: sqlite3.Connection, scene_id: str, clear_assets: bool = False) -> None:
    """Remove a scene from the collection (optionally clearing scene_label on its clips)."""
    def _do(cn: sqlite3.Connection) -> bool:
        row = cn.execute("SELECT name FROM scenes WHERE scene_id = ?", (scene_id,)).fetchone()
        if not row:
            return False
        old_name = row["name"]
        cn.execute("DELETE FROM scenes WHERE scene_id = ?", (scene_id,))
        if clear_assets:
            cn.execute("UPDATE media_assets SET scene_label = '' WHERE TRIM(scene_label) = ?", (old_name,))
        cn.commit()
        return True

    if _run_with_io_retry(conn, _do, is_write=True):
        sync_scenes_json(conn)
        if clear_assets:
            sync_json_and_sidecar(conn)


def assign_asset_scene(conn: sqlite3.Connection, file_id: str, scene_label: str) -> None:
    """Atomically assign an asset to a scene (creating it if needed), commit immediately, and sync JSON."""
    clean = (scene_label or "").strip()

    def _do(cn: sqlite3.Connection) -> bool:
        created_scene = False
        if clean:
            existing = cn.execute("SELECT scene_id FROM scenes WHERE name = ?", (clean,)).fetchone()
            if not existing:
                rows = cn.execute("SELECT sort_order FROM scenes").fetchall()
                max_order = max((int(r["sort_order"] or 0) for r in rows), default=0)
                chosen_color = SCENE_COLORS[len(rows) % len(SCENE_COLORS)]
                now = utc_now_iso()
                cn.execute(
                    """
                    INSERT OR IGNORE INTO scenes (scene_id, name, sort_order, color, notes, mood_tags, target_energy, created_at, updated_at)
                    VALUES (?, ?, ?, ?, '', '', 5, ?, ?)
                    """,
                    (_make_scene_id(clean), clean, max_order + 1, chosen_color, now, now),
                )
                created_scene = True
        cn.execute("UPDATE media_assets SET scene_label = ? WHERE file_id = ?", (clean, file_id))
        cn.commit()
        return created_scene

    created_new = _run_with_io_retry(conn, _do, is_write=True)
    if created_new:
        sync_scenes_json(conn)
    sync_json_and_sidecar(conn)


def update_asset_fields(
    conn: sqlite3.Connection,
    file_id: str,
    fields: dict[str, Any],
    *,
    sync_json: bool = True,
    new_prompt: str | None = None,
    rel_path: str | None = None,
) -> None:
    """Safely update one or more columns on a single media_assets row with lock + retry + commit."""
    if not file_id or not fields:
        return
    allowed_cols = {
        "prompt",
        "scene_order",
        "scene_label",
        "shot_type",
        "camera_move",
        "rating",
        "motion_energy",
        "mood",
        "tags",
        "still_motion_preset",
        "is_plot_clip",
        "preview_muted",
        "actual_content_note",
    }
    clean_fields = {k: v for k, v in fields.items() if k in allowed_cols}
    if not clean_fields:
        return

    assignments = ", ".join(f"{k} = ?" for k in clean_fields)
    values = list(clean_fields.values()) + [file_id]

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(f"UPDATE media_assets SET {assignments} WHERE file_id = ?", values)
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    if sync_json:
        sync_json_and_sidecar(conn, file_id=file_id if new_prompt is not None else None, new_prompt=new_prompt, rel_path=rel_path)


def delete_media_asset(conn: sqlite3.Connection, file_id: str) -> bool:
    """Safely delete a single asset record from media_assets by file_id."""
    clean_id = (file_id or "").strip()
    if not clean_id:
        return False
    _ensure_busy_timeout(conn)

    def _do(cn: sqlite3.Connection) -> bool:
        cur = cn.execute("DELETE FROM media_assets WHERE file_id = ?", (clean_id,))
        cn.commit()
        return int(cur.rowcount or 0) > 0

    return bool(_run_with_io_retry(conn, _do, is_write=True))


def sync_json_and_sidecar(
    conn: sqlite3.Connection,
    file_id: str | None = None,
    new_prompt: str | None = None,
    rel_path: str | None = None,
    vault_dir: Path | None = None,
    json_path: Path | None = None,
) -> None:
    """Sync catalog.json and optional .txt sidecar file (100% compatible with original studio_ui)."""
    v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
    j_path = Path(json_path) if json_path is not None else config.JSON_PATH

    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM media_assets ORDER BY scene_order ASC, created_at DESC").fetchall(),
    )
    _atomic_write_json(j_path, [dict(r) for r in rows])

    if file_id and rel_path and new_prompt is not None:
        try:
            sidecar = (v_dir / rel_path).with_suffix(".txt")
            sidecar.parent.mkdir(parents=True, exist_ok=True)
            sidecar.write_text(new_prompt.strip(), encoding="utf-8")
        except OSError:
            pass


def _decode_asset_row(
    row: sqlite3.Row | dict[str, Any],
    scenes_by_name: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    d = dict(row)
    try:
        d["motion_curve"] = json.loads(d.get("motion_curve_json") or "[]")
    except (json.JSONDecodeError, TypeError):
        d["motion_curve"] = []
    if d.get("rating") is None:
        d["rating"] = 3
    if d.get("motion_energy") is None:
        d["motion_energy"] = 5
    if d.get("scene_order") is None:
        d["scene_order"] = 999
    if d.get("duration_sec") is None:
        d["duration_sec"] = 0.0
    if d.get("fps") is None:
        d["fps"] = 24.0
    lbl = (d.get("scene_label") or "").strip()
    d["scene_label"] = lbl
    sc = (scenes_by_name or {}).get(lbl)
    d["chapter_order"] = int(sc["sort_order"]) if sc and sc.get("sort_order") is not None else 999999
    d["scene_color"] = sc["color"] if sc else ""
    d["scene_description"] = (sc.get("notes") or "") if sc else ""
    d["scene_mood_tags"] = (sc.get("mood_tags") or "") if sc else ""
    d["scene_target_energy"] = int(sc["target_energy"]) if sc and sc.get("target_energy") is not None else 5
    d["preview_muted"] = bool(int(d.get("preview_muted") or 0))
    d["is_plot_clip"] = bool(int(d.get("is_plot_clip") or 0))
    d["actual_content_note"] = str(d.get("actual_content_note") or "")
    return d


def fetch_assets(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    scenes = list_scenes(conn)
    scenes_by_name = {s["name"]: s for s in scenes}
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM media_assets").fetchall(),
    )
    return [_decode_asset_row(r, scenes_by_name=scenes_by_name) for r in rows]


def update_asset_analysis(conn: sqlite3.Connection, file_id: str, analysis: dict[str, Any]) -> None:
    motion_curve_json = json.dumps(analysis.get("motion_curve", []))
    now = utc_now_iso()
    fields: dict[str, Any] = {
        "auto_motion_energy": analysis.get("auto_motion_energy"),
        "motion_curve_json": motion_curve_json,
        "best_in_sec": analysis.get("best_in_sec", 0.0),
        "usable_start_sec": analysis.get("usable_start_sec", 0.0),
        "usable_end_sec": analysis.get("usable_end_sec"),
        "avg_brightness": analysis.get("avg_brightness"),
        "dominant_color": analysis.get("dominant_color", ""),
        "analyzed_at": now,
    }
    if analysis.get("duration_sec") is not None and analysis["duration_sec"] > 0:
        fields["duration_sec"] = float(analysis["duration_sec"])
    if analysis.get("fps") is not None and analysis["fps"] > 0:
        fields["fps"] = float(analysis["fps"])
    if analysis.get("resolution"):
        fields["resolution"] = analysis["resolution"]

    assignments = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [file_id]

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(f"UPDATE media_assets SET {assignments} WHERE file_id = ?", values)
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)


def find_asset_by_source_or_hash(
    conn: sqlite3.Connection,
    file_hash: str = "",
    source_id: str = "",
    source_url: str = "",
) -> dict[str, Any] | None:
    """Locate an existing asset by file_hash, source_id, or source_url (zero-duplicate lookup)."""
    fh = (file_hash or "").strip()
    sid = (source_id or "").strip()
    surl = (source_url or "").strip()

    def _lookup(cn: sqlite3.Connection) -> sqlite3.Row | None:
        if fh:
            row = cn.execute("SELECT * FROM media_assets WHERE file_hash = ? LIMIT 1", (fh,)).fetchone()
            if row is not None:
                return row
        if sid:
            row = cn.execute("SELECT * FROM media_assets WHERE source_id = ? LIMIT 1", (sid,)).fetchone()
            if row is not None:
                return row
        if surl:
            row = cn.execute("SELECT * FROM media_assets WHERE source_url = ? LIMIT 1", (surl,)).fetchone()
            if row is not None:
                return row
        return None

    row = _run_with_io_retry(conn, _lookup)
    if row is None:
        return None
    scenes_by_name = {s["name"]: s for s in list_scenes(conn)}
    return _decode_asset_row(row, scenes_by_name=scenes_by_name)


def enrich_asset_prompt_if_better(
    conn: sqlite3.Connection,
    file_id: str,
    new_prompt: str,
    source_id: str = "",
    source_url: str = "",
    tags: str = "",
    vault_dir: Path | None = None,
) -> bool:
    """Enrich an existing asset's prompt/sidecar/source metadata without duplicating the row."""
    clean_new_prompt = (new_prompt or "").strip()
    clean_sid = (source_id or "").strip()
    clean_surl = (source_url or "").strip()
    clean_tags = (tags or "").strip()

    def _get(cn: sqlite3.Connection) -> sqlite3.Row | None:
        return cn.execute("SELECT * FROM media_assets WHERE file_id = ?", (file_id,)).fetchone()

    row = _run_with_io_retry(conn, _get)
    if row is None:
        return False

    cur_prompt = (row["prompt"] or "").strip()
    cur_sid = (row["source_id"] or "").strip() if "source_id" in row.keys() else ""
    cur_surl = (row["source_url"] or "").strip() if "source_url" in row.keys() else ""
    cur_tags = (row["tags"] or "").strip()
    rel_path = (row["rel_path"] or "").strip()

    updates: dict[str, Any] = {}
    prompt_enriched = False
    is_weak_existing = (not cur_prompt) or cur_prompt.startswith("[Archief-omschrijving:")
    if clean_new_prompt and is_weak_existing:
        if (not cur_prompt) or (not clean_new_prompt.startswith("[Archief-omschrijving:")):
            updates["prompt"] = clean_new_prompt
            prompt_enriched = True

    if clean_sid and not cur_sid:
        updates["source_id"] = clean_sid
    if clean_surl and not cur_surl:
        updates["source_url"] = clean_surl

    if clean_tags:
        existing_list = [t.strip() for t in cur_tags.split(",") if t.strip()]
        seen_lower = {t.lower() for t in existing_list}
        merged = list(existing_list)
        for t in clean_tags.split(","):
            ts = t.strip()
            if ts and ts.lower() not in seen_lower:
                merged.append(ts)
                seen_lower.add(ts.lower())
        merged_str = ", ".join(merged)
        if merged_str != cur_tags:
            updates["tags"] = merged_str

    if not updates:
        return False

    assignments = ", ".join(f"{k} = ?" for k in updates)
    values = list(updates.values()) + [file_id]

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(f"UPDATE media_assets SET {assignments} WHERE file_id = ?", values)
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_json_and_sidecar(
        conn,
        file_id=file_id if prompt_enriched else None,
        new_prompt=clean_new_prompt if prompt_enriched else None,
        rel_path=rel_path if prompt_enriched else None,
        vault_dir=vault_dir,
    )
    return prompt_enriched



def update_asset_order_batch(conn: sqlite3.Connection, ordered_file_ids: list[str]) -> None:
    """Assign clean 1, 2, 3... scene_order values for a sorted list of file_ids."""
    def _do(cn: sqlite3.Connection) -> None:
        for idx, fid in enumerate(ordered_file_ids, start=1):
            cn.execute(
                "UPDATE media_assets SET scene_order = ? WHERE file_id = ?",
                (idx, fid),
            )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    sync_json_and_sidecar(conn)


def _decode_track_row(row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
    d = dict(row)
    for key, col in (
        ("beats", "beats_json"),
        ("downbeats", "downbeats_json"),
        ("phrases", "phrases_json"),
        ("energy_curve", "energy_curve_json"),
        ("percussive_curve", "percussive_curve_json"),
        ("harmonic_curve", "harmonic_curve_json"),
        ("sections", "sections_json"),
    ):
        try:
            d[key] = json.loads(d.get(col) or "[]")
        except (json.JSONDecodeError, TypeError):
            d[key] = []
    d["is_beat_driven"] = bool(d.get("is_beat_driven", 1))
    return d


def save_music_track(conn: sqlite3.Connection, track: dict[str, Any]) -> str:
    track_id = track.get("track_id") or str(uuid.uuid4())[:12]
    params = (
        track_id,
        track["filename"],
        track["abs_path"],
        float(track["duration_sec"]),
        float(track["bpm"]),
        1 if track.get("is_beat_driven", True) else 0,
        float(track.get("beat_clarity", 0.5)),
        json.dumps(track.get("beats", [])),
        json.dumps(track.get("downbeats", [])),
        json.dumps(track.get("phrases", [])),
        json.dumps(track.get("energy_curve", [])),
        json.dumps(track.get("percussive_curve", [])),
        json.dumps(track.get("harmonic_curve", [])),
        json.dumps(track.get("sections", [])),
        track.get("analyzed_at") or utc_now_iso(),
    )

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(
            """
            INSERT INTO music_tracks (
                track_id, filename, abs_path, duration_sec, bpm, is_beat_driven, beat_clarity,
                beats_json, downbeats_json, phrases_json, energy_curve_json,
                percussive_curve_json, harmonic_curve_json, sections_json, analyzed_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(track_id) DO UPDATE SET
                filename=excluded.filename,
                abs_path=excluded.abs_path,
                duration_sec=excluded.duration_sec,
                bpm=excluded.bpm,
                is_beat_driven=excluded.is_beat_driven,
                beat_clarity=excluded.beat_clarity,
                beats_json=excluded.beats_json,
                downbeats_json=excluded.downbeats_json,
                phrases_json=excluded.phrases_json,
                energy_curve_json=excluded.energy_curve_json,
                percussive_curve_json=excluded.percussive_curve_json,
                harmonic_curve_json=excluded.harmonic_curve_json,
                sections_json=excluded.sections_json,
                analyzed_at=excluded.analyzed_at
            """,
            params,
        )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    return track_id


def list_music_tracks(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM music_tracks").fetchall(),
    )
    tracks = [_decode_track_row(r) for r in rows]
    tracks.sort(key=lambda t: str(t.get("analyzed_at") or ""), reverse=True)
    return tracks


def get_music_track(conn: sqlite3.Connection, track_id: str) -> dict[str, Any] | None:
    row = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM music_tracks WHERE track_id = ?", (track_id,)).fetchone(),
    )
    return _decode_track_row(row) if row else None


def update_track_sections(conn: sqlite3.Connection, track_id: str, sections: list[dict[str, Any]]) -> None:
    payload = json.dumps(sections, ensure_ascii=False)

    def _do(cn: sqlite3.Connection) -> None:
        cn.execute(
            "UPDATE music_tracks SET sections_json = ? WHERE track_id = ?",
            (payload, track_id),
        )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)


def _json_sanitize_keys(value: Any) -> Any:
    """Recursively coerce dict keys to JSON-compatible primitives and sets/tuples to lists."""
    if isinstance(value, dict):
        return {
            (k if isinstance(k, (str, int, float, bool)) or k is None else str(k)): _json_sanitize_keys(v)
            for k, v in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [_json_sanitize_keys(v) for v in value]
    return value


def _safe_json_dumps(value: Any, fallback: Any = None) -> str:
    """Serialize any dict/list/object safely to a JSON string using default=str."""
    payload = ({} if fallback is None else fallback) if value is None else value
    if isinstance(payload, str):
        try:
            parsed = json.loads(payload)
            if isinstance(parsed, (dict, list)):
                payload = parsed
        except (json.JSONDecodeError, TypeError):
            pass
    try:
        return json.dumps(payload, ensure_ascii=False, default=str)
    except TypeError:
        return json.dumps(_json_sanitize_keys(payload), ensure_ascii=False, default=str)


def _safe_sqlite_scalar(value: Any) -> str | int | float | None:
    """Ensure every SQLite bind parameter is a basic Python scalar (str, int, float, or None)."""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value)
    if type(value) is str or type(value) is int or type(value) is float:
        return value
    if isinstance(value, int):
        return int(value)
    if isinstance(value, float):
        return float(value)
    if isinstance(value, (dict, list, tuple, set)):
        return _safe_json_dumps(value)
    return str(value)


def _safe_float(value: Any, default: float) -> float:
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        out = float(value)
        if out != out or out in (float("inf"), float("-inf")):
            return float(default)
        return out
    except (TypeError, ValueError):
        return float(default)


def _safe_int(value: Any, default: int) -> int:
    if value is None or isinstance(value, bool):
        return int(default)
    try:
        f = float(value)
        if f != f or f in (float("inf"), float("-inf")):
            return int(default)
        return int(round(f))
    except (TypeError, ValueError):
        return int(default)


def _ensure_busy_timeout(conn: sqlite3.Connection, min_ms: int = 30000) -> None:
    """Ensure connection has at least ``min_ms`` SQLite busy_timeout without acquiring DB locks."""
    try:
        row = conn.execute("PRAGMA busy_timeout").fetchone()
        cur_ms = int(row[0]) if row and row[0] is not None else 0
        if cur_ms < min_ms:
            conn.execute(f"PRAGMA busy_timeout = {int(min_ms)}")
    except sqlite3.OperationalError:
        pass


def save_edit_project(
    conn: sqlite3.Connection | dict[str, Any] | None = None,
    project: dict[str, Any] | None = None,
    *,
    db_path: Path | None = None,
) -> str:
    """Save or update an edit project safely, reusing an existing connection when provided."""
    if isinstance(conn, dict):
        if project is None:
            project = conn
            conn = None
        elif isinstance(project, sqlite3.Connection):
            conn, project = project, conn

    if not isinstance(project, dict):
        raise ValueError("save_edit_project requires a project dict")

    raw_pid = project.get("project_id")
    project_id = str(raw_pid).strip() if raw_pid not in (None, "") else ""
    if not project_id:
        project_id = str(uuid.uuid4())[:12]

    now = utc_now_iso()
    raw_created = project.get("created_at")
    created_at = str(raw_created).strip() if raw_created not in (None, "") else now
    if not created_at:
        created_at = now

    raw_name = project.get("name")
    name = str(raw_name).strip() if raw_name not in (None, "") else "Untitled Montage"
    if not name:
        name = "Untitled Montage"

    raw_track_id = project.get("track_id")
    track_id = "" if raw_track_id is None else str(raw_track_id)

    fps = _safe_float(project.get("fps"), 24.0)
    width = _safe_int(project.get("width"), 3840)
    height = _safe_int(project.get("height"), 2160)

    settings_json = _safe_json_dumps(project.get("settings"), {})
    timeline_json = _safe_json_dumps(project.get("timeline"), {})
    takes_json = _safe_json_dumps(project.get("takes"), {})

    sql = """
        INSERT INTO edit_projects (
            project_id, name, track_id, fps, width, height,
            settings_json, timeline_json, takes_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(project_id) DO UPDATE SET
            name=excluded.name,
            track_id=excluded.track_id,
            fps=excluded.fps,
            width=excluded.width,
            height=excluded.height,
            settings_json=excluded.settings_json,
            timeline_json=excluded.timeline_json,
            takes_json=excluded.takes_json,
            updated_at=excluded.updated_at
        """
    params = tuple(
        _safe_sqlite_scalar(v)
        for v in (
            project_id,
            name,
            track_id,
            fps,
            width,
            height,
            settings_json,
            timeline_json,
            takes_json,
            created_at,
            now,
        )
    )

    own_conn: sqlite3.Connection | None = None
    try:
        if conn is None:
            target = resolve_db_path(db_path)
            target.parent.mkdir(parents=True, exist_ok=True)
            own_conn = sqlite3.connect(str(target), timeout=_SQLITE_TIMEOUT_SEC, check_same_thread=False)
            _configure_conn(own_conn)
            active_conn = own_conn
        else:
            active_conn = conn
            _ensure_busy_timeout(active_conn, min_ms=30000)

        def _do_save_project(cn: sqlite3.Connection) -> str:
            has_table = cn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='edit_projects'"
            ).fetchone()
            if not has_table:
                cn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS edit_projects (
                        project_id TEXT PRIMARY KEY,
                        name TEXT,
                        track_id TEXT,
                        fps REAL DEFAULT 24.0,
                        width INTEGER DEFAULT 3840,
                        height INTEGER DEFAULT 2160,
                        settings_json TEXT DEFAULT '{}',
                        timeline_json TEXT DEFAULT '{}',
                        takes_json TEXT DEFAULT '{}',
                        created_at TEXT DEFAULT '',
                        updated_at TEXT DEFAULT ''
                    )
                    """
                )
            cn.execute(sql, params)
            cn.commit()
            return project_id

        return _run_with_io_retry(active_conn, _do_save_project, is_write=True)
    finally:
        if own_conn is not None:
            try:
                own_conn.close()
            except Exception:
                pass


def list_edit_projects(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT * FROM edit_projects ORDER BY updated_at DESC").fetchall(),
    )
    out = []
    for r in rows:
        d = dict(r)
        for key, col in (("settings", "settings_json"), ("timeline", "timeline_json"), ("takes", "takes_json")):
            try:
                d[key] = json.loads(d.get(col) or "{}")
            except (json.JSONDecodeError, TypeError):
                d[key] = {}
        out.append(d)
    return out


def load_studio_settings(
    conn: sqlite3.Connection,
    settings_path: Path | None = None,
) -> dict[str, Any]:
    """Load persisted studio settings from SQLite, falling back to _catalog/studio_settings.json if empty."""
    rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute("SELECT key, value_json, updated_at FROM studio_settings").fetchall(),
    )
    out: dict[str, Any] = {}
    for r in rows:
        try:
            out[r["key"]] = json.loads(r["value_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    j_path = Path(settings_path) if settings_path is not None else config.SETTINGS_JSON_PATH
    if not out and j_path.exists():
        try:
            raw = json.loads(j_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                out = raw
                save_studio_settings(conn, out, settings_path=j_path)
        except Exception:
            pass
    return out


def save_studio_settings(
    conn: sqlite3.Connection,
    data: dict[str, Any],
    settings_path: Path | None = None,
) -> str:
    """Persist studio settings atomically to both SQLite studio_settings and _catalog/studio_settings.json."""
    now_utc = utc_now_iso()
    local_stamp = datetime.now().strftime("%H:%M:%S")
    payload = dict(data)
    payload["last_saved_at"] = local_stamp

    def _do(cn: sqlite3.Connection) -> None:
        for k, v in payload.items():
            cn.execute(
                """
                INSERT INTO studio_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json=excluded.value_json,
                    updated_at=excluded.updated_at
                """,
                (str(k), json.dumps(v, ensure_ascii=False), now_utc),
            )
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)

    j_path = Path(settings_path) if settings_path is not None else config.SETTINGS_JSON_PATH
    _atomic_write_json(j_path, payload)

    return local_stamp


def _decode_story_json_list(raw_val: Any) -> list[Any]:
    if isinstance(raw_val, list):
        return raw_val
    try:
        parsed = json.loads(raw_val or "[]")
        return parsed if isinstance(parsed, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def get_scene_story_analysis(
    conn: sqlite3.Connection,
    scene_key: str,
) -> dict[str, Any] | None:
    """Fetch persisted story analysis record for ``scene_key``, reusing ``conn`` safely."""
    clean_key = str(scene_key or "").strip()
    if not clean_key:
        return None
    _ensure_busy_timeout(conn, min_ms=5000)

    def _do(cn: sqlite3.Connection) -> sqlite3.Row | None:
        try:
            return cn.execute(
                "SELECT * FROM scene_story_analysis WHERE scene_key = ?",
                (clean_key,),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            if "no such table" in str(exc).lower():
                return None
            raise

    row = _run_with_io_retry(conn, _do)
    if row is None:
        return None
    d = dict(row)
    d["content_hash"] = str(d.get("content_hash") or "")
    d["storyboard_text"] = str(d.get("storyboard_text") or "")
    d["scene_text"] = str(d.get("scene_text") or "")
    d["beats_json"] = str(d.get("beats_json") or "[]")
    d["assignments_json"] = str(d.get("assignments_json") or "[]")
    d["muted_json"] = str(d.get("muted_json") or "[]")
    d["gaps_json"] = str(d.get("gaps_json") or "[]")
    d["updated_at"] = str(d.get("updated_at") or "")
    d["beats"] = _decode_story_json_list(d["beats_json"])
    d["assignments"] = _decode_story_json_list(d["assignments_json"])
    d["muted"] = _decode_story_json_list(d["muted_json"])
    d["gaps"] = _decode_story_json_list(d["gaps_json"])
    return d


def save_scene_story_analysis(
    conn: sqlite3.Connection,
    record: dict[str, Any],
) -> str:
    """Insert or update a scene story analysis record safely, reusing ``conn``."""
    if not isinstance(record, dict):
        raise ValueError("save_scene_story_analysis requires a record dict")
    scene_key = str(record.get("scene_key") or "").strip()
    if not scene_key:
        raise ValueError("save_scene_story_analysis requires a non-empty scene_key")

    _ensure_busy_timeout(conn, min_ms=5000)
    content_hash = str(record.get("content_hash") or "")
    storyboard_text = str(record.get("storyboard_text") or "")
    scene_text = str(record.get("scene_text") or "")
    updated_at = str(record.get("updated_at") or "").strip() or utc_now_iso()

    def _serialize_list(list_key: str, json_key: str) -> str:
        if list_key in record and record[list_key] is not None:
            val = record[list_key]
            if isinstance(val, str):
                return _safe_json_dumps(_decode_story_json_list(val), [])
            return _safe_json_dumps(val if isinstance(val, list) else [], [])
        raw_json = record.get(json_key)
        if isinstance(raw_json, str):
            return _safe_json_dumps(_decode_story_json_list(raw_json), [])
        return _safe_json_dumps(raw_json if isinstance(raw_json, list) else [], [])

    beats_json = _serialize_list("beats", "beats_json")
    assignments_json = _serialize_list("assignments", "assignments_json")
    muted_json = _serialize_list("muted", "muted_json")
    gaps_json = _serialize_list("gaps", "gaps_json")

    sql = """
        INSERT INTO scene_story_analysis (
            scene_key, content_hash, storyboard_text, scene_text,
            beats_json, assignments_json, muted_json, gaps_json, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(scene_key) DO UPDATE SET
            content_hash=excluded.content_hash,
            storyboard_text=excluded.storyboard_text,
            scene_text=excluded.scene_text,
            beats_json=excluded.beats_json,
            assignments_json=excluded.assignments_json,
            muted_json=excluded.muted_json,
            gaps_json=excluded.gaps_json,
            updated_at=excluded.updated_at
    """
    params = tuple(
        _safe_sqlite_scalar(v)
        for v in (
            scene_key,
            content_hash,
            storyboard_text,
            scene_text,
            beats_json,
            assignments_json,
            muted_json,
            gaps_json,
            updated_at,
        )
    )

    def _do(cn: sqlite3.Connection) -> None:
        _ensure_scene_story_analysis_table(cn)
        cn.execute(sql, params)
        cn.commit()

    _run_with_io_retry(conn, _do, is_write=True)
    return scene_key


SORT_OPTIONS = [
    "Scène-volgorde (Hoofdstuk → Clip #)",
    "Clip-nummer volgorde (Volgorde # laag → hoog)",
    "Datum (Nieuwste eerst)",
    "Datum (Oudste eerst)",
    "Waardering (Sterren hoog → laag)",
    "Energie (Hoog → laag)",
    "Energie (Laag → hoog)",
    "Duur (Langste eerst)",
    "Bestandsnaam (A → Z)",
]


def filter_assets(
    assets: list[dict[str, Any]],
    media_filter: str = "Alles",
    min_rating: int = 1,
    shot_filter: str = "Alle",
    scene_filter: str = "Alle",
    only_incomplete: bool = False,
    only_storyboarded: bool = False,
    search_query: str = "",
) -> list[dict[str, Any]]:
    """Filter media assets cleanly including scene chapter filtering."""
    q = (search_query or "").lower().strip()
    filtered = []
    for a in assets:
        if media_filter != "Alles" and a.get("media_type") != media_filter:
            continue
        if (a.get("rating") or 3) < min_rating:
            continue
        if shot_filter != "Alle" and (a.get("shot_type") or "unknown") != shot_filter:
            continue
        lbl = (a.get("scene_label") or "").strip()
        if scene_filter == "Niet ingedeeld":
            if lbl:
                continue
        elif scene_filter != "Alle" and lbl != scene_filter:
            continue
        if only_storyboarded and (a.get("scene_order") if a.get("scene_order") is not None else 999) >= 999:
            continue
        prompt_val = (a.get("prompt") or "").strip()
        if only_incomplete and prompt_val and not prompt_val.startswith("[Archief-omschrijving:"):
            continue
        haystack = (
            f"{a.get('filename', '')} {prompt_val} {a.get('tags', '')} "
            f"{a.get('camera_move', '')} {lbl} {a.get('mood', '')}"
        ).lower()
        if q and q not in haystack:
            continue
        filtered.append(a)
    return filtered


def sort_assets(assets: list[dict[str, Any]], sort_option: str) -> list[dict[str, Any]]:
    """Sort media assets by Scene Chapter order (default), numeric clip order, or metadata."""
    items = list(assets)
    if sort_option == "Scène-volgorde (Hoofdstuk → Clip #)":
        items.sort(
            key=lambda x: (
                x.get("chapter_order") if x.get("chapter_order") is not None else 999999,
                0 if x.get("media_type") != "image" else 1,
                x.get("scene_order") if x.get("scene_order") is not None else 999,
                x.get("created_at") or "",
                x.get("filename") or "",
            )
        )
    elif sort_option in (
        "Clip-nummer volgorde (Volgorde # laag → hoog)",
        "Storyboard volgorde (Scène nr. laag → hoog)",
    ):
        items.sort(
            key=lambda x: (
                x.get("scene_order") if x.get("scene_order") is not None else 999,
                x.get("created_at") or "",
            )
        )
    elif sort_option == "Datum (Nieuwste eerst)":
        items.sort(key=lambda x: x.get("created_at") or "", reverse=True)
    elif sort_option == "Datum (Oudste eerst)":
        items.sort(key=lambda x: x.get("created_at") or "")
    elif sort_option == "Waardering (Sterren hoog → laag)":
        items.sort(key=lambda x: (x.get("rating") or 3, x.get("motion_energy") or 5), reverse=True)
    elif sort_option == "Energie (Hoog → laag)":
        items.sort(key=lambda x: (x.get("motion_energy") or 5, x.get("rating") or 3), reverse=True)
    elif sort_option == "Energie (Laag → hoog)":
        items.sort(key=lambda x: (x.get("motion_energy") or 5, x.get("rating") or 3))
    elif sort_option == "Duur (Langste eerst)":
        items.sort(key=lambda x: x.get("duration_sec") or 0.0, reverse=True)
    elif sort_option == "Bestandsnaam (A → Z)":
        items.sort(key=lambda x: x.get("filename") or "")
    return items


def order_assets_by_scene_sorter(
    assets: list[dict[str, Any]],
    scenes: list[dict[str, Any]],
    scope_scene: str | None = None,
    include_unassigned: bool = False,
    exclude_muted: bool = False,
) -> list[dict[str, Any]]:
    """Return assets in exact Scene-Sorter order (Scene 1->2->3... then videos-first + clip #)."""
    scene_rank = {sc["name"]: idx for idx, sc in enumerate(scenes, start=1)}
    selected: list[dict[str, Any]] = []
    for a in assets:
        lbl = (a.get("scene_label") or "").strip()
        if scope_scene is not None:
            if lbl != scope_scene:
                continue
        elif not include_unassigned and scenes and lbl not in scene_rank:
            continue
        if exclude_muted and bool(a.get("preview_muted")):
            continue
        selected.append(a)

    def _sc_ord(a: dict[str, Any]) -> int:
        try:
            v = a.get("scene_order")
            return int(v) if v is not None else 999
        except (TypeError, ValueError):
            return 999

    def _key(a: dict[str, Any]) -> tuple:
        sc_ord = _sc_ord(a)
        is_manual = 0 if sc_ord < 999 else 1
        return (
            scene_rank.get((a.get("scene_label") or "").strip(), 999999),
            is_manual,
            sc_ord if sc_ord < 999 else 999,
            0 if a.get("media_type") != "image" else 1,
            str(a.get("created_at") or ""),
            str(a.get("filename") or ""),
        )

    selected.sort(key=_key)
    return selected


def export_agent_manifest(
    filtered_assets: list[dict[str, Any]],
    sort_option: str,
    vault_dir: Path | None = None,
    manifest_path: Path | None = None,
    scenes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Write _catalog/agent_selection.json including scenes AI descriptions, chapter_order, and clips."""
    v_dir = Path(vault_dir) if vault_dir is not None else config.VAULT_DIR
    m_path = Path(manifest_path) if manifest_path is not None else config.MANIFEST_PATH
    m_path.parent.mkdir(parents=True, exist_ok=True)

    scene_blocks = []
    if scenes:
        for sc in scenes:
            scene_blocks.append(
                {
                    "scene_id": sc.get("scene_id", ""),
                    "sort_order": sc.get("sort_order", 999),
                    "name": sc.get("name", ""),
                    "description": sc.get("notes", ""),
                    "mood_tags": sc.get("mood_tags", ""),
                    "target_energy": sc.get("target_energy", 5),
                    "color": sc.get("color", ""),
                }
            )
    else:
        seen_sc: dict[str, dict[str, Any]] = {}
        for c in filtered_assets:
            lbl = (c.get("scene_label") or "").strip()
            if lbl and lbl not in seen_sc:
                seen_sc[lbl] = {
                    "sort_order": c.get("chapter_order", 999999),
                    "name": lbl,
                    "description": c.get("scene_description", ""),
                    "mood_tags": c.get("scene_mood_tags", ""),
                    "target_energy": c.get("scene_target_energy", 5),
                    "color": c.get("scene_color", ""),
                }
        scene_blocks = sorted(seen_sc.values(), key=lambda s: (s["sort_order"], s["name"]))

    manifest = {
        "total_clips": len(filtered_assets),
        "sorted_by": sort_option,
        "vault_root": str(v_dir),
        "scenes": scene_blocks,
        "clips": [
            {
                "chapter_order": c.get("chapter_order", 999999),
                "scene_order": c.get("scene_order", 999),
                "scene_label": c.get("scene_label", ""),
                "scene_description": c.get("scene_description", ""),
                "scene_mood_tags": c.get("scene_mood_tags", ""),
                "scene_target_energy": c.get("scene_target_energy", 5),
                "preview_muted": bool(c.get("preview_muted")),
                "file_id": c["file_id"],
                "abs_path": str(v_dir / c["rel_path"]),
                "media_type": c["media_type"],
                "shot_type": c.get("shot_type", "unknown"),
                "camera_move": c.get("camera_move", "unknown"),
                "mood": c.get("mood", ""),
                "duration_sec": c.get("duration_sec"),
                "fps": c.get("fps"),
                "resolution": c.get("resolution"),
                "rating": c.get("rating"),
                "motion_energy": c.get("motion_energy"),
                "auto_motion_energy": c.get("auto_motion_energy"),
                "dominant_color": c.get("dominant_color", ""),
                "still_motion_preset": c.get("still_motion_preset", "auto"),
                "tags": c.get("tags", ""),
                "prompt": c.get("prompt", ""),
            }
            for c in filtered_assets
        ],
    }
    with open(m_path, "w", encoding="utf-8") as f:
        json.dump(manifest, f, indent=2, ensure_ascii=False)
    return manifest


_KLING_OFFICIAL_ELEMENT_ID_RE = re.compile(r"(?:^|:)o_\d+$", re.IGNORECASE)
_KLING_OFFICIAL_FILENAME_RE = re.compile(r"^kling_o_\d+(?:_|\.)", re.IGNORECASE)
_SLOP_URL_RE = re.compile(
    r"(?:/ai_portal/|/kling/element/|/login/[^/]*\.(?:mp4|mov|webm|m4v|jpg|jpeg|png|webp)|"
    r"gstatic\.com/aitestkitchen/website/flow/landing_page|/website/flow/|/landing_page/|"
    r"/(?:showcase|gallery|featured|explore|examples?|samples?|marketing|promo|demo)/|"
    r"skill[-_](?:danjia[-_]|phase\d+[-_])?covers|/kling-web/assets/|home-background|home-title)",
    re.IGNORECASE,
)


def _decode_kling_kimg_payload(url: str) -> str:
    """Decode base64 path segments inside Kling /kimg/<b64>.origin URLs to expose hidden preset paths like kling/element/."""
    raw = (url or "").strip()
    if "/kimg/" not in raw.lower():
        return ""
    try:
        path = urllib.parse.urlsplit(raw).path or ""
        seg = path.split("/kimg/", 1)[1].split("/", 1)[0].split(".", 1)[0]
        if not seg:
            return ""
        pad = "=" * (-len(seg) % 4)
        decoded = base64.urlsafe_b64decode(seg + pad)
        return decoded.decode("utf-8", errors="ignore")
    except Exception:
        return ""


def _extract_numeric_work_id(source_id: str = "", filename: str = "") -> int:
    sid = (source_id or "").strip()
    if sid:
        tail = sid.rsplit(":", 1)[-1].strip()
        if tail.isdigit():
            try:
                return int(tail)
            except ValueError:
                pass
    m = re.search(r"kling_(\d{9,})", filename or "", re.IGNORECASE)
    if m:
        try:
            return int(m.group(1))
        except ValueError:
            pass
    return 0


def is_cloud_sync_asset(asset: dict[str, Any]) -> bool:
    """Return True if a media_assets row originated from Kling or Google Flow cloud sync (never local archive)."""
    plat = str(asset.get("platform") or "").strip().lower()
    origin = str(asset.get("asset_origin") or "").strip().lower()
    sid = str(asset.get("source_id") or "").strip().lower()
    if plat in ("kling", "google_flow", "flow"):
        return True
    if origin in ("kling_mcp", "google_flow", "cloud_sync"):
        return True
    if sid.startswith(("kling:", "google_flow:")):
        return True
    return False


def is_cloud_sync_slop_asset(asset: dict[str, Any]) -> bool:
    """Return True if a cloud-sync asset matches known slop/preset/showcase/unlinked patterns."""
    if not is_cloud_sync_asset(asset):
        return False
    fname = str(asset.get("filename") or "").strip()
    sid = str(asset.get("source_id") or "").strip()
    surl = str(asset.get("source_url") or "").strip()
    prompt = str(asset.get("prompt") or "").strip()

    if "kling_dom_" in fname.lower() or "kling_dom_" in sid.lower() or ":dom:" in sid.lower():
        return True
    if _KLING_OFFICIAL_ELEMENT_ID_RE.search(sid) or _KLING_OFFICIAL_FILENAME_RE.match(fname):
        return True
    if surl and _SLOP_URL_RE.search(surl):
        return True
    decoded_kimg = _decode_kling_kimg_payload(surl)
    if decoded_kimg and ("kling/element/" in decoded_kimg.lower() or "ai_portal/" in decoded_kimg.lower()):
        return True

    # Missing prompt AND missing personal workId/project linkage
    tail = sid.rsplit(":", 1)[-1].strip() if sid else ""
    has_personal_link = bool(sid and tail and tail != "0" and not _KLING_OFFICIAL_ELEMENT_ID_RE.search(sid))
    if not prompt and not has_personal_link:
        return True
    return False


def extract_asset_remote_keys(asset: dict[str, Any]) -> list[str]:
    """Extract canonical remote_key identifiers (source_id, workId, clean source_url) for ignore-list blocking."""
    keys: list[str] = []
    seen: set[str] = set()

    def _add(val: str) -> None:
        clean = (val or "").strip()
        if clean and clean not in seen:
            seen.add(clean)
            keys.append(clean)

    sid = str(asset.get("source_id") or "").strip()
    if sid:
        _add(sid)
        tail = sid.rsplit(":", 1)[-1].strip()
        if len(tail) >= 3 and tail not in ("work", "still", "dom"):
            _add(tail)

    for id_k in ("work_id", "material_id"):
        iv = str(asset.get(id_k) or "").strip()
        if iv:
            _add(iv)

    surl = str(asset.get("source_url") or asset.get("url") or "").strip()
    if surl:
        _add(surl)
        clean_url = surl.split("?", 1)[0].strip()
        if clean_url and clean_url != surl:
            _add(clean_url)

    return keys


def add_ignored_remote_assets(
    conn: sqlite3.Connection,
    entries: list[tuple[str, str]],
) -> int:
    """Insert (remote_key, source) pairs into ignored_remote_assets so future syncs skip them."""
    clean_entries = [
        (str(k).strip(), str(src or "").strip())
        for k, src in (entries or [])
        if str(k or "").strip()
    ]
    if not clean_entries:
        return 0
    now = utc_now_iso()

    def _do(cn: sqlite3.Connection) -> int:
        cn.execute(
            """
            CREATE TABLE IF NOT EXISTS ignored_remote_assets (
                remote_key TEXT PRIMARY KEY,
                source TEXT DEFAULT '',
                created_at TEXT DEFAULT ''
            )
            """
        )
        added = 0
        for rkey, src in clean_entries:
            cur = cn.execute(
                """
                INSERT OR IGNORE INTO ignored_remote_assets (remote_key, source, created_at)
                VALUES (?, ?, ?)
                """,
                (rkey, src, now),
            )
            if cur.rowcount and cur.rowcount > 0:
                added += 1
        cn.commit()
        return added

    return _run_with_io_retry(conn, _do, is_write=True)


def load_ignored_remote_keys(conn: sqlite3.Connection) -> set[str]:
    """Return all blocked remote_key strings stored in ignored_remote_assets."""
    def _do(cn: sqlite3.Connection) -> set[str]:
        try:
            rows = cn.execute("SELECT remote_key FROM ignored_remote_assets").fetchall()
            return {str(r[0]).strip() for r in rows if r and str(r[0] or "").strip()}
        except sqlite3.OperationalError:
            return set()

    return _run_with_io_retry(conn, _do)


def is_remote_asset_ignored(
    conn: sqlite3.Connection,
    candidate_keys: list[str] | set[str],
    ignored_cache: set[str] | None = None,
) -> bool:
    """Return True if any candidate remote key (source_id, workId, URL) is blocked in ignored_remote_assets."""
    keys = {str(k).strip() for k in (candidate_keys or []) if str(k or "").strip()}
    if not keys:
        return False
    blocked = ignored_cache if ignored_cache is not None else load_ignored_remote_keys(conn)
    return bool(keys & blocked)


def cleanup_uncategorized_cloud_sync_assets(
    conn: sqlite3.Connection,
    vault_dir: Path | None = None,
    keep_per_platform: int = 15,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Safely remove slop & older cloud-sync items ONLY in 'Niet ingedeeld' (never touching assigned scenes),
    delete their disk files, and record their remote keys in ignored_remote_assets."""
    v_dir = Path(vault_dir).expanduser().resolve() if vault_dir is not None else config.VAULT_DIR.resolve()
    keep_n = max(0, int(keep_per_platform))

    uncat_rows = _run_with_io_retry(
        conn,
        lambda cn: cn.execute(
            "SELECT * FROM media_assets WHERE scene_label IS NULL OR TRIM(scene_label) = ''"
        ).fetchall(),
    )
    uncat_dicts = [dict(r) for r in uncat_rows]

    slop_items: list[dict[str, Any]] = []
    valid_by_platform: dict[str, list[dict[str, Any]]] = {}

    for row in uncat_dicts:
        if not is_cloud_sync_asset(row):
            continue
        if is_cloud_sync_slop_asset(row):
            slop_items.append(row)
            continue
        plat = str(row.get("platform") or "").strip().lower()
        plat_key = "google_flow" if plat in ("google_flow", "flow") or str(row.get("source_id") or "").startswith("google_flow:") else "kling"
        valid_by_platform.setdefault(plat_key, []).append(row)

    kept_items: list[dict[str, Any]] = []
    old_items: list[dict[str, Any]] = []

    for plat_key, items in valid_by_platform.items():
        if plat_key == "kling":
            # Kling workIds are strictly monotonic Snowflake IDs (higher = newer generation)
            items.sort(
                key=lambda r: (
                    _extract_numeric_work_id(str(r.get("source_id") or ""), str(r.get("filename") or "")),
                    str(r.get("created_at") or ""),
                    str(r.get("file_id") or ""),
                ),
                reverse=True,
            )
        else:
            items.sort(
                key=lambda r: (
                    str(r.get("created_at") or ""),
                    str(r.get("file_id") or ""),
                ),
                reverse=True,
            )
        kept_items.extend(items[:keep_n])
        old_items.extend(items[keep_n:])

    to_remove = slop_items + old_items
    removed_filenames = [str(r.get("filename") or r.get("file_id") or "") for r in to_remove]
    kept_filenames = [str(r.get("filename") or r.get("file_id") or "") for r in kept_items]
    ignore_entries: list[tuple[str, str]] = []
    for r in to_remove:
        plat = str(r.get("platform") or "").strip().lower() or "cloud_sync"
        for rk in extract_asset_remote_keys(r):
            ignore_entries.append((rk, plat))

    ignored_added = 0
    files_deleted = 0
    if not dry_run and to_remove:
        ignored_added = add_ignored_remote_assets(conn, ignore_entries)
        file_ids = [str(r["file_id"]) for r in to_remove if r.get("file_id")]

        def _delete_rows(cn: sqlite3.Connection) -> None:
            for fid in file_ids:
                cn.execute("DELETE FROM media_assets WHERE file_id = ? AND (scene_label IS NULL OR TRIM(scene_label) = '')", (fid,))
            cn.commit()

        _run_with_io_retry(conn, _delete_rows, is_write=True)

        for r in to_remove:
            rel_p = str(r.get("rel_path") or "").strip()
            if not rel_p:
                continue
            try:
                abs_p = (v_dir / rel_p).resolve()
                # Safety guard: ONLY delete files strictly inside the Vault directory
                if v_dir in abs_p.parents or abs_p == v_dir:
                    if abs_p.is_file():
                        abs_p.unlink()
                        files_deleted += 1
                    sidecar = abs_p.with_suffix(".txt")
                    if sidecar.is_file():
                        sidecar.unlink()
            except OSError:
                pass

        sync_json_and_sidecar(conn, vault_dir=v_dir, json_path=v_dir / "_catalog" / "catalog.json")

    return {
        "kept_count": len(kept_items),
        "removed_count": len(to_remove),
        "removed_slop_count": len(slop_items),
        "removed_old_count": len(old_items),
        "ignored_keys_added": ignored_added,
        "files_deleted": files_deleted,
        "removed_filenames": removed_filenames,
        "kept_filenames": kept_filenames,
    }

