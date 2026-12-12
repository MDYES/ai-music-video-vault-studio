"""Comprehensive end-to-end verification suite for AI Video Vault — Alchemist Studio."""
from __future__ import annotations

import ast
import importlib
import json
import os
import py_compile
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
import xml.etree.ElementTree as ET

import av
from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.generate_synthetic_vault import create_synthetic_vault  # noqa: E402


def _read_all_ui_sources() -> str:
    parts = [(PROJECT_ROOT / "studio_ui.py").read_text(encoding="utf-8")]
    ui_dir = PROJECT_ROOT / "ui"
    if ui_dir.is_dir():
        for p in sorted(ui_dir.glob("*.py")):
            parts.append(p.read_text(encoding="utf-8"))
    return "\n".join(parts)


class TestAlchemistStudioPipeline(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls._tmpdir = tempfile.TemporaryDirectory(prefix="vault_test_")
        cls.vault_dir = Path(cls._tmpdir.name)
        cls.paths = create_synthetic_vault(cls.vault_dir)

        os.environ["AI_VAULT_DIR"] = str(cls.vault_dir)
        import config
        importlib.reload(config)
        cls.config = config
        config.ensure_dirs()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            import media_server

            media_server.stop_media_server()
        except Exception:
            pass
        cls._tmpdir.cleanup()

    def test_01_db_migration_and_helpers(self) -> None:
        import db

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        self.assertEqual(len(assets), 8)

        # Verify all new columns exist after safe ALTER TABLE migration
        cols = {row[1] for row in conn.execute("PRAGMA table_info(media_assets)").fetchall()}
        for expected in (
            "auto_motion_energy",
            "motion_curve_json",
            "best_in_sec",
            "avg_brightness",
            "dominant_color",
            "still_motion_preset",
        ):
            self.assertIn(expected, cols)

        # Verify sidecar + catalog.json sync
        first = assets[0]
        db.sync_json_and_sidecar(conn, first["file_id"], "Bijgewerkte AI prompt", first["rel_path"])
        self.assertTrue(self.config.JSON_PATH.exists())
        sidecar = (self.vault_dir / first["rel_path"]).with_suffix(".txt")
        self.assertTrue(sidecar.exists())
        self.assertEqual(sidecar.read_text(encoding="utf-8"), "Bijgewerkte AI prompt")

        # Verify filtering, sorting & agent manifest export
        vids = db.filter_assets(assets, media_filter="video")
        self.assertEqual(len(vids), 5)
        sorted_by_ord = db.sort_assets(assets, db.SORT_OPTIONS[0])
        self.assertLessEqual(sorted_by_ord[0]["scene_order"], sorted_by_ord[-1]["scene_order"])

        manifest = db.export_agent_manifest(sorted_by_ord, db.SORT_OPTIONS[0])
        self.assertEqual(manifest["total_clips"], 8)
        self.assertTrue(self.config.MANIFEST_PATH.exists())
        conn.close()

    def test_02_still_motion_invariants_and_libavfilter(self) -> None:
        import still_motion

        for profile in still_motion.PROFILE_KEYS:
            for subtlety in (0.5, 1.0, 1.5):
                kfs = still_motion.compute_still_keyframes(profile, duration_sec=4.0, subtlety=subtlety)
                self.assertGreaterEqual(len(kfs), 2)
                for kf in kfs:
                    scale = kf["scale"]
                    max_shift = max(0.0, (scale - 1.0) * 50.0 * 0.90) + 1e-3
                    self.assertGreaterEqual(scale, 1.0)
                    self.assertLessEqual(abs(kf["pos_x"]), max_shift)
                    self.assertLessEqual(abs(kf["pos_y"]), max_shift)

            # Execute EVERY profile through real PyAV libavfilter zoompan graph
            zp_args = still_motion.build_zoompan_args(
                out_w=160, out_h=90, duration_sec=0.5, fps=24.0, profile_name=profile, subtlety=1.0
            )
            g = av.filter.Graph()
            src = g.add_buffer(width=320, height=180, format="rgb24", time_base="1/24")
            zp = g.add("zoompan", zp_args)
            fmt = g.add("format", "rgb24")
            sink = g.add("buffersink")
            src.link_to(zp)
            zp.link_to(fmt)
            fmt.link_to(sink)
            g.configure()

            vf = av.VideoFrame.from_image(Image.new("RGB", (320, 180), (60, 90, 140)))
            vf.pts = 0
            src.push(vf)
            src.push(None)
            pulled = []
            while True:
                try:
                    pulled.append(sink.pull())
                except (av.BlockingIOError, av.EOFError):
                    break
            self.assertEqual(len(pulled), 12, f"Profile {profile} rendered {len(pulled)} frames instead of 12")

    def test_03_audio_analyzer_beat_and_ambient(self) -> None:
        import audio_analyzer
        import db

        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
        self.assertAlmostEqual(beat_trk["duration_sec"], 16.0, delta=0.2)
        self.assertTrue(beat_trk["is_beat_driven"], f"Expected beat-driven track, got {beat_trk['beat_clarity']}")
        self.assertAlmostEqual(beat_trk["bpm"], 120.0, delta=4.5)
        self.assertGreaterEqual(len(beat_trk["beats"]), 20)
        self.assertGreaterEqual(len(beat_trk["sections"]), 3)
        self.assertTrue(all(0.0 <= p["v"] <= 10.0 for p in beat_trk["energy_curve"]))

        amb_trk = audio_analyzer.analyze_music_track(self.paths["ambient_wav"])
        self.assertAlmostEqual(amb_trk["duration_sec"], 16.0, delta=0.2)
        self.assertFalse(amb_trk["is_beat_driven"], f"Ambient drone misclassified as beat-driven ({amb_trk['beat_clarity']})")
        self.assertGreaterEqual(len(amb_trk["phrases"]), 2)

        conn = db.get_conn()
        db.save_music_track(conn, beat_trk)
        db.save_music_track(conn, amb_trk)
        saved = db.list_music_tracks(conn)
        self.assertEqual(len(saved), 2)
        conn.close()

    def test_04_video_and_still_analyzer(self) -> None:
        import db
        import video_analyzer

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        by_id = {}
        for a in assets:
            res = video_analyzer.analyze_media_asset(self.vault_dir / a["rel_path"], a["media_type"])
            self.assertNotIn("error", res, f"Analysis error on {a['filename']}: {res}")
            self.assertRegex(res["dominant_color"], r"^#[0-9a-f]{6}$")
            self.assertTrue(0.0 <= res["avg_brightness"] <= 1.0)
            db.update_asset_analysis(conn, a["file_id"], res)
            by_id[a["file_id"]] = res

        # Fast action video MUST score higher auto_motion_energy than slow calm forest video!
        self.assertGreater(
            by_id["vid_03"]["auto_motion_energy"],
            by_id["vid_01"]["auto_motion_energy"],
        )
        conn.close()

    def test_05_edit_engine_all_presets_and_constraints(self) -> None:
        import audio_analyzer
        import db
        import edit_engine

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
        amb_trk = audio_analyzer.analyze_music_track(self.paths["ambient_wav"])

        # Test all 5 presets for frame-exact contiguity and V2 runner-up diversity
        for preset_key in edit_engine.PRESETS:
            s = edit_engine.settings_from_preset(preset_key)
            trk = amb_trk if preset_key == "cinematic_projection" else beat_trk
            tl = edit_engine.generate_timeline(assets, trk, s)
            slots = tl["slots"]
            self.assertGreaterEqual(len(slots), 1)
            self.assertAlmostEqual(slots[0]["start_sec"], 0.0, places=4)
            self.assertAlmostEqual(slots[-1]["end_sec"], trk["duration_sec"], delta=0.1)
            for i in range(len(slots) - 1):
                self.assertAlmostEqual(slots[i]["end_sec"], slots[i + 1]["start_sec"], places=4)
            for sl in slots:
                self.assertNotEqual(sl["v1_file_id"], sl["v2_file_id"])

        # Strobe exploration must produce shorter average cut durations than cinematic projection
        tl_cine = edit_engine.generate_timeline(
            assets, beat_trk, edit_engine.settings_from_preset("cinematic_projection")
        )
        tl_strobe = edit_engine.generate_timeline(
            assets, beat_trk, edit_engine.settings_from_preset("psychedelic_strobe")
        )
        self.assertLess(tl_strobe["summary"]["avg_cut_sec"], tl_cine["summary"]["avg_cut_sec"])
        self.assertGreater(tl_strobe["summary"]["strobe_cuts"], 0)

        # Strict story_order_lock=100 must keep scene_order monotonic non-decreasing
        s_story = edit_engine.EditSettings(story_order_lock=100, music_adherence=60, strobe_bpm_exploration=0)
        tl_story = edit_engine.generate_timeline(assets, beat_trk, s_story)
        orders = [sl["v1_scene_order"] for sl in tl_story["slots"]]
        self.assertEqual(orders, sorted(orders))

        # A/B/C takes + swap_slot_with_v2 + locked slot preservation
        takes = edit_engine.generate_abc_takes(assets, beat_trk, edit_engine.settings_from_preset("alchemist_auto"))
        self.assertEqual(set(takes.keys()), {"A", "B", "C"})
        swapped = edit_engine.swap_slot_with_v2(takes["A"], 0)
        self.assertEqual(swapped["slots"][0]["v1_file_id"], takes["A"]["slots"][0]["v2_file_id"])
        self.assertTrue(swapped["slots"][0]["locked"])
        locked_map = {0: swapped["slots"][0]}
        regen = edit_engine.generate_timeline(assets, beat_trk, edit_engine.settings_from_preset("beat_locked"), locked_slots=locked_map)
        self.assertEqual(regen["slots"][0]["v1_file_id"], swapped["slots"][0]["v1_file_id"])
        conn.close()

    def test_06_fcpxml_exporter_complete(self) -> None:
        import audio_analyzer
        import db
        import edit_engine
        from exporters.fcpxml_exporter import export_fcpxml

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        assets_by_id = {a["file_id"]: a for a in assets}
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])

        # Use settings that include dissolves, stills, retimes, V2 runner-ups, V3 flashes, and markers
        settings = edit_engine.EditSettings(
            mode="narrative_arc",
            stills_ratio_target=45,
            cross_dissolve_calm=85,
            strobe_bpm_exploration=70,
            enable_v2_runner_ups=True,
            enable_v3_flashes=True,
        )
        tl = edit_engine.generate_timeline(assets, beat_trk, settings)
        xml_path = self.config.EXPORTS_DIR / "test_4k_master.fcpxml"
        export_fcpxml(
            timeline=tl,
            track=beat_trk,
            assets_by_id=assets_by_id,
            output_path=xml_path,
            project_name="Test 4K Master",
            format_key="yt_4k_24",
            include_v2=True,
            include_v3=True,
            include_markers=True,
            include_beat_markers=True,
        )

        raw = xml_path.read_text(encoding="utf-8")
        self.assertTrue(raw.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>'))
        root = ET.fromstring(raw.split("<!DOCTYPE fcpxml>\n", 1)[1])
        self.assertEqual(root.tag, "fcpxml")
        self.assertEqual(root.attrib["version"], "1.10")

        fmt = root.find("./resources/format")
        self.assertIsNotNone(fmt)
        self.assertEqual(fmt.attrib["width"], "3840")
        self.assertEqual(fmt.attrib["height"], "2160")

        # Verify accented/space filenames are percent-encoded into valid file:// URIs
        media_reps = [m.attrib["src"] for m in root.findall("./resources/asset/media-rep")]
        self.assertTrue(all(u.startswith("file:///") and " " not in u for u in media_reps))
        if any("Neon" in u for u in media_reps):
            self.assertTrue(any("%20" in u for u in media_reps))

        # Verify spine, V2 disabled clips, A1 audio track, markers, and Ken Burns keyframes
        spine = root.find("./library/event/project/sequence/spine")
        self.assertIsNotNone(spine)
        v2_clips = spine.findall(".//*[@lane='1']")
        self.assertGreater(len(v2_clips), 0)
        self.assertTrue(all(c.attrib.get("enabled") == "0" for c in v2_clips))
        a1_clips = spine.findall(".//*[@lane='-1']")
        self.assertEqual(len(a1_clips), 1)
        markers = spine.findall(".//marker")
        self.assertGreater(len(markers), 0)
        kfs = spine.findall(".//adjust-transform/param/keyframeAnimation/keyframe")
        self.assertGreater(len(kfs), 0)
        conn.close()

    def test_07_preview_renderer_real_mp4(self) -> None:
        import audio_analyzer
        import db
        import edit_engine
        import preview_renderer

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        assets_by_id = {a["file_id"]: a for a in assets}
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])

        # Force mix of video + stills + dissolves so PyAV/FFmpeg exercises every code path
        settings = edit_engine.EditSettings(
            mode="narrative_arc",
            stills_ratio_target=45,
            cross_dissolve_calm=75,
            pacing_min_sec=1.5,
            pacing_max_sec=3.0,
        )
        tl = edit_engine.generate_timeline(assets, beat_trk, settings)
        out_mp4 = self.config.CACHE_DIR / "test_timeline_preview.mp4"
        preview_renderer.render_timeline_preview(
            tl,
            beat_trk,
            assets_by_id,
            out_mp4,
            start_sec=0.0,
            end_sec=6.0,
            resolution=(320, 180),
            fps=24.0,
        )
        self.assertTrue(out_mp4.exists())
        self.assertGreater(out_mp4.stat().st_size, 5000)

        with av.open(str(out_mp4)) as container:
            vstreams = [s for s in container.streams if s.type == "video"]
            astreams = [s for s in container.streams if s.type == "audio"]
            self.assertEqual(len(vstreams), 1)
            self.assertEqual(len(astreams), 1)
            frames = sum(1 for _ in container.decode(vstreams[0]))
            self.assertGreater(frames, 48)

        # Also verify Tab 1 storyboard preview (no music needed)
        sb_mp4 = self.config.CACHE_DIR / "test_storyboard_preview.mp4"
        preview_renderer.render_storyboard_preview(
            assets[:3],
            sb_mp4,
            clip_sec=1.0,
            resolution=(320, 180),
            fps=24.0,
        )
        self.assertTrue(sb_mp4.exists())
        with av.open(str(sb_mp4)) as container:
            vstreams = [s for s in container.streams if s.type == "video"]
            self.assertEqual(len(vstreams), 1)
            frames = sum(1 for _ in container.decode(vstreams[0]))
            self.assertGreaterEqual(frames, 24)
        conn.close()

    def test_08_ui_compilation_and_theme(self) -> None:
        import ui_theme

        self.assertIn("auroraBreath", ui_theme.OBSIDIAN_AURORA_CSS)
        banner = ui_theme.render_banner("Test Title", "Test Subtitle")
        self.assertIn("Test Title", banner)

        py_files = [
            PROJECT_ROOT / "config.py",
            PROJECT_ROOT / "db.py",
            PROJECT_ROOT / "still_motion.py",
            PROJECT_ROOT / "audio_analyzer.py",
            PROJECT_ROOT / "video_analyzer.py",
            PROJECT_ROOT / "edit_engine.py",
            PROJECT_ROOT / "preview_renderer.py",
            PROJECT_ROOT / "ingest.py",
            PROJECT_ROOT / "mcp_importer.py",
            PROJECT_ROOT / "cloud_sync.py",
            PROJECT_ROOT / "media_server.py",
            PROJECT_ROOT / "hyperframes_bridge.py",
            PROJECT_ROOT / "ui_theme.py",
            PROJECT_ROOT / "drag_sorter.py",
            PROJECT_ROOT / "studio_ui.py",
            PROJECT_ROOT / "exporters" / "__init__.py",
            PROJECT_ROOT / "exporters" / "fcpxml_exporter.py",
            PROJECT_ROOT / "exporters" / "resolve_bridge.py",
            *sorted((PROJECT_ROOT / "ui").glob("*.py")),
        ]
        self.assertTrue((PROJECT_ROOT / "ui" / "__init__.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "tab_export.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "tab_music.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "state.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "sidebar.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "tab_storyboard.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "tab_scene_studio.py").exists())
        self.assertTrue((PROJECT_ROOT / "ui" / "tab_director.py").exists())
        for f in py_files:
            py_compile.compile(str(f), doraise=True)
            ast.parse(f.read_text(encoding="utf-8"), filename=str(f))

    def test_09_studio_ui_mock_runtime(self) -> None:
        """Execute studio_ui.main() across all 5 contextual pages under a lightweight mock Streamlit/Plotly harness."""
        import types

        class _Ctx:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def __getattr__(self, name):
                return self
            def __call__(self, *args, **kwargs):
                if name := kwargs.get("_return"):
                    return name
                return None

        class _MockSt(types.ModuleType):
            def __init__(self):
                super().__init__("streamlit")
                self.session_state = {}
                self.sidebar = self
                self.components = types.SimpleNamespace(
                    v1=types.SimpleNamespace(
                        declare_component=lambda *a, **kw: (lambda **k: None),
                        html=lambda *a, **kw: None,
                    )
                )

            def __enter__(self): return self
            def __exit__(self, *args): return False

            def set_page_config(self, **kwargs): pass
            def markdown(self, *a, **kw): pass
            def title(self, *a, **kw): pass
            def subheader(self, *a, **kw): pass
            def caption(self, *a, **kw): pass
            def info(self, *a, **kw): pass
            def success(self, *a, **kw): pass
            def warning(self, *a, **kw): pass
            def error(self, *a, **kw): pass
            def code(self, *a, **kw): pass
            def divider(self, *a, **kw): pass
            def metric(self, *a, **kw): pass
            def image(self, *a, **kw): pass
            def video(self, *a, **kw): pass
            def audio(self, *a, **kw): pass
            def plotly_chart(self, *a, **kw): pass
            def rerun(self): pass
            def spinner(self, *a, **kw): return _Ctx()
            def status(self, *a, **kw): return _Ctx()
            def container(self, *a, **kw): return _Ctx()
            def expander(self, *a, **kw): return _Ctx()
            def form(self, *a, **kw): return _Ctx()
            def progress(self, *a, **kw):
                obj = types.SimpleNamespace(progress=lambda *a, **k: None, empty=lambda: None)
                return obj
            def columns(self, spec, **kw):
                n = spec if isinstance(spec, int) else len(spec)
                return [self for _ in range(n)]
            def tabs(self, names):
                return [self for _ in names]
            def selectbox(self, label, options, index=0, **kw):
                opts = list(options)
                return opts[index] if opts else None
            def radio(self, label, options, index=0, **kw):
                opts = list(options)
                return opts[index] if opts else None
            def slider(self, label, min_value, max_value, value, *a, **kw):
                return value
            def number_input(self, label, min_value=0, max_value=999, value=0, *a, **kw):
                k = kw.get("key")
                if k and k in self.session_state:
                    return self.session_state[k]
                return value
            def checkbox(self, label, value=False, **kw):
                return value
            def toggle(self, label, value=False, **kw):
                return value
            def color_picker(self, label, value="#8b5cf6", **kw):
                return value
            def text_input(self, label, value="", **kw):
                return value
            def text_area(self, label, value="", **kw):
                return value
            def multiselect(self, label, options, default=None, **kw):
                return list(default) if default is not None else []
            def toast(self, *a, **kw):
                pass
            def button(self, *a, **kw):
                return False
            def form_submit_button(self, *a, **kw):
                return False
            def download_button(self, *a, **kw):
                return False
            def file_uploader(self, *a, **kw):
                return None

        class _MockFig:
            def add_vrect(self, *a, **kw): pass
            def add_trace(self, *a, **kw): pass
            def add_shape(self, *a, **kw): pass
            def update_layout(self, *a, **kw): pass
            def update_xaxes(self, *a, **kw): pass
            def update_yaxes(self, *a, **kw): pass

        mock_st = _MockSt()
        mock_plotly = types.ModuleType("plotly")
        mock_go = types.ModuleType("plotly.graph_objects")
        mock_go.Figure = lambda *a, **kw: _MockFig()
        mock_go.Scatter = lambda *a, **kw: ("scatter", kw)
        mock_plotly.graph_objects = mock_go

        orig_st = sys.modules.get("streamlit")
        orig_pl = sys.modules.get("plotly")
        orig_go = sys.modules.get("plotly.graph_objects")
        orig_ui_mods = {
            name: mod
            for name, mod in sys.modules.items()
            if name == "ui" or name.startswith("ui.")
        }
        for name in list(orig_ui_mods):
            sys.modules.pop(name, None)
        sys.modules["streamlit"] = mock_st
        sys.modules["plotly"] = mock_plotly
        sys.modules["plotly.graph_objects"] = mock_go

        try:
            import audio_analyzer
            import db
            import drag_sorter
            import edit_engine
            import studio_ui

            importlib.reload(drag_sorter)
            importlib.reload(studio_ui)
            conn = db.get_conn()
            assets = db.fetch_assets(conn)
            beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
            db.save_music_track(conn, beat_trk)
            conn.close()

            # Pre-seed an active take so all 5 pages exercise full rendering
            tl = edit_engine.generate_timeline(assets, beat_trk, edit_engine.settings_from_preset("alchemist_auto"))
            mock_st.session_state["takes"] = {"A": tl}
            mock_st.session_state["active_take_key"] = "A"
            mock_st.session_state["active_track_id"] = beat_trk["track_id"]

            for page_key in ("vault", "scene_studio", "music", "director", "export"):
                mock_st.session_state["active_page"] = page_key
                studio_ui.main()

            self.assertEqual(studio_ui._render_sidebar.__module__, "ui.sidebar")
            self.assertEqual(studio_ui._render_cloud_sync_panel.__module__, "ui.sidebar")
            self.assertEqual(studio_ui._render_scanner_controls.__module__, "ui.sidebar")
            self.assertEqual(studio_ui._render_tab_storyboard.__module__, "ui.tab_storyboard")
            self.assertEqual(studio_ui._render_grid_card.__module__, "ui.tab_storyboard")
            self.assertEqual(studio_ui._render_tab_scene_studio.__module__, "ui.tab_scene_studio")
            self.assertEqual(studio_ui._build_board_payload.__module__, "ui.tab_scene_studio")
            self.assertEqual(studio_ui._render_preview_queue_html.__module__, "ui.tab_scene_studio")
            self.assertEqual(studio_ui._render_tab_director.__module__, "ui.tab_director")
            self.assertEqual(studio_ui._plot_nle_timeline.__module__, "ui.tab_director")
            self.assertEqual(studio_ui._ensure_pool_analyzed.__module__, "ui.tab_director")

            fig_m = studio_ui._plot_music_dynamics(beat_trk)
            fig_n = studio_ui._plot_nle_timeline(tl, beat_trk)
            self.assertIsNotNone(fig_m)
            self.assertIsNotNone(fig_n)
        finally:
            for name in [n for n in list(sys.modules) if n == "ui" or n.startswith("ui.")]:
                sys.modules.pop(name, None)
            sys.modules.update(orig_ui_mods)
            for mod_name, orig in (("streamlit", orig_st), ("plotly", orig_pl), ("plotly.graph_objects", orig_go)):
                if orig is None:
                    sys.modules.pop(mod_name, None)
                else:
                    sys.modules[mod_name] = orig

    def test_10_ingest_downloads_and_inbox(self) -> None:
        """Verify bulletproof Downloads + 00_inbox ingest, identical mtime safety, dedup & audio routing."""
        import shutil
        import db
        import ingest
        from tests.generate_synthetic_vault import _write_test_mp4, _write_test_png, _write_wav_120bpm

        dl_dir = self.vault_dir / "_mock_downloads"
        dl_dir.mkdir(parents=True, exist_ok=True)
        inbox_sub = self.vault_dir / "00_inbox" / "archief_batch"
        inbox_sub.mkdir(parents=True, exist_ok=True)

        # 1. Create AI files with IDENTICAL mtime + .txt sidecars (tests zero file_id / dest collisions!)
        v1 = _write_test_mp4(dl_dir / "kling_20261204_Creation__1618_0.mp4", 2.0, (40, 100, 180), 1.5)
        (dl_dir / "kling_20261204_Creation__1618_0.txt").write_text("Tracking shot through neon mist @hero", encoding="utf-8")

        v2 = _write_test_mp4(dl_dir / "kling_20261204_Creation__1626_0.mp4", 2.0, (190, 50, 90), 3.0)
        (dl_dir / "kling_20261204_Creation__1626_0.txt").write_text("Push in close-up @hero", encoding="utf-8")

        p1 = _write_test_png(dl_dir / "kling_20261204_Creation__1618_0.png", (60, 160, 120), high_detail=True)
        (dl_dir / "kling_20261204_Creation__1618_0.txt").write_text("Still keyframe @hero", encoding="utf-8")

        # Duplicate of v1 in Downloads (same content, different AI filename)
        v1_dup = dl_dir / "veo_duplicate_clip.mp4"
        shutil.copyfile(v1, v1_dup)
        (dl_dir / "veo_duplicate_clip.txt").write_text("Duplicate sidecar", encoding="utf-8")

        # Non-AI file in Downloads MUST be ignored
        non_ai = _write_test_mp4(dl_dir / "vacation_family_movie.mp4", 1.5, (10, 10, 10), 0.1)

        # Force identical mtime across v1, v2, p1
        fixed_ts = 1764865000.0
        for fp in (v1, v2, p1):
            os.utime(fp, (fixed_ts, fixed_ts))

        # 2. Drop an archive clip + music stem into 00_inbox/archief_batch
        _write_test_png(inbox_sub / "oud_archief_frame.png", (120, 80, 200))
        _write_wav_120bpm(inbox_sub / "nieuwe_stem.wav", duration_sec=4.0)

        summary = ingest.run_ingest(downloads_dir=dl_dir, vault_dir=self.vault_dir, notify_mac=False)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(summary["ingested"], 4)     # v1, v2, p1, oud_archief_frame
        self.assertEqual(summary["duplicates"], 1)   # v1_dup removed cleanly
        self.assertEqual(summary["audio_moved"], 1)  # nieuwe_stem.wav -> 04_audio_stems

        # Verify Downloads cleaned of AI files + sidecars, while non-AI remained untouched
        self.assertFalse(v1.exists())
        self.assertFalse(v2.exists())
        self.assertFalse(p1.exists())
        self.assertFalse(v1_dup.exists())
        self.assertFalse((dl_dir / "kling_20261204_Creation__1618_0.txt").exists())
        self.assertTrue(non_ai.exists())

        # Verify audio stem moved into 04_audio_stems
        self.assertTrue((self.vault_dir / "04_audio_stems" / "nieuwe_stem.wav").exists())

        # Verify DB enrichment, auto_motion_energy, image resolution & archive description
        conn = db.get_conn()
        rows = db.fetch_assets(conn)
        by_name = {r["filename"]: r for r in rows}
        arch_rows = [r for r in rows if "oud_archief_frame" in r["filename"]]
        self.assertEqual(len(arch_rows), 1)
        self.assertTrue(arch_rows[0]["prompt"].startswith("[Archief-omschrijving:"))
        self.assertEqual(arch_rows[0]["resolution"], "640x360")
        self.assertRegex(arch_rows[0]["dominant_color"], r"^#[0-9a-f]{6}$")

        kling_vids = [r for r in rows if r["platform"] == "kling" and r["media_type"] == "video"]
        self.assertEqual(len(kling_vids), 2)
        self.assertTrue(all(r["auto_motion_energy"] is not None for r in kling_vids))
        self.assertTrue(all((self.vault_dir / r["rel_path"]).exists() for r in rows))
        self.assertTrue(all((self.vault_dir / r["rel_path"]).with_suffix(".txt").exists() for r in kling_vids))
        conn.close()

    def test_11_scene_collection_and_default_sorting(self) -> None:
        """Verify first-class scenes collection, cascade rename, higher-level reordering & default sort."""
        import audio_analyzer
        import db
        import edit_engine

        # 1. Verify explicit Streamlit dark theme config exists
        toml_path = PROJECT_ROOT / ".streamlit" / "config.toml"
        self.assertTrue(toml_path.exists())
        self.assertIn('base = "dark"', toml_path.read_text(encoding="utf-8"))

        conn = db.get_conn()
        scenes = db.list_scenes(conn)
        scene_names = [s["name"] for s in scenes]
        # Auto-seeded from synthetic vault's scene_label values
        self.assertIn("Scène 1 - Bos", scene_names)
        self.assertIn("Scène 4 - Outro", scene_names)

        # 2. Create a new scene & assign an asset via the 'Add scene' workflow
        new_sc = db.create_scene(conn, "Proloog - Droom", color="#22d3ee")
        db.assign_asset_scene(conn, "vid_02", "Proloog - Droom")
        assets = db.fetch_assets(conn)
        v2 = next(a for a in assets if a["file_id"] == "vid_02")
        self.assertEqual(v2["scene_label"], "Proloog - Droom")
        self.assertEqual(v2["scene_color"], "#22d3ee")

        # 3. Higher-level scene reordering: move 'Proloog - Droom' to position 0 (chapter_order = 10)
        ordered_ids = [new_sc["scene_id"]] + [s["scene_id"] for s in scenes if s["scene_id"] != new_sc["scene_id"]]
        db.reorder_scenes(conn, ordered_ids)

        # Default sort option MUST be Scene-Order ("Scène-volgorde (Hoofdstuk → Clip #)")
        self.assertEqual(db.SORT_OPTIONS[0], "Scène-volgorde (Hoofdstuk → Clip #)")
        assets_after = db.fetch_assets(conn)
        sorted_default = db.sort_assets(assets_after, db.SORT_OPTIONS[0])
        # Even though vid_02 has scene_order=20 > vid_01's 10, moving its chapter first puts vid_02 first!
        self.assertEqual(sorted_default[0]["file_id"], "vid_02")

        # Numeric clip-number sort (SORT_OPTIONS[1]) keeps pure scene_order priority
        sorted_numeric = db.sort_assets(assets_after, db.SORT_OPTIONS[1])
        vid_orders = [a["scene_order"] for a in sorted_numeric]
        self.assertEqual(vid_orders, sorted(vid_orders))

        # 4. Rename scene cascades cleanly to media_assets
        db.rename_scene(conn, new_sc["scene_id"], "Proloog - Ontwaken")
        assets_renamed = db.fetch_assets(conn)
        self.assertEqual(next(a for a in assets_renamed if a["file_id"] == "vid_02")["scene_label"], "Proloog - Ontwaken")

        # 5. Scene filter helper
        only_pro = db.filter_assets(assets_renamed, scene_filter="Proloog - Ontwaken")
        self.assertEqual([a["file_id"] for a in only_pro], ["vid_02"])

        # 6. edit_engine strictly respects higher-level chapter order when story_order_lock=100
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
        tl = edit_engine.generate_timeline(
            assets_renamed,
            beat_trk,
            edit_engine.EditSettings(story_order_lock=100, music_adherence=60, strobe_bpm_exploration=0),
        )
        self.assertEqual(tl["slots"][0]["v1_file_id"], "vid_02")
        conn.close()

    def test_12_scene_ai_descriptions_and_persistent_settings(self) -> None:
        """Verify iCloud-safe SQLite PRAGMAs, scene AI descriptions across JSON/manifest, and dual studio settings persistence."""
        import json
        import audio_analyzer
        import config
        import db

        # 1. PRAGMA temp_store == 2 (MEMORY) & journal_mode == 'memory' + 20 rapid open/query/close cycles
        conn = db.get_conn()
        temp_store = conn.execute("PRAGMA temp_store").fetchone()[0]
        journal_mode = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
        self.assertEqual(temp_store, 2)
        self.assertEqual(journal_mode, "memory")

        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
        db.save_music_track(conn, beat_trk)
        conn.close()

        for _ in range(20):
            c = db.get_conn()
            trks = db.list_music_tracks(c)
            ast = db.fetch_assets(c)
            scs = db.list_scenes(c)
            c.close()
            self.assertGreaterEqual(len(trks), 1)
            self.assertGreaterEqual(len(ast), 1)

        # 2. AI descriptions, mood_tags, target_energy -> DB, scenes.json, fetch_assets, agent_selection.json
        conn = db.get_conn()
        sc = db.create_scene(
            conn,
            "Bos Opening",
            color="#10b981",
            notes="Mystieke openingswandeling door regenachtig oerbos",
            mood_tags="mistig, 70s_film, organisch",
            target_energy=4,
        )
        db.update_scene_details(
            conn,
            sc["scene_id"],
            notes="Vernieuwde AI-regie: traag ritme in de mist vóór de eerste beat-drop",
            mood_tags="mistig, regen, kalm",
            target_energy=3,
        )
        assets = db.fetch_assets(conn)
        target_vid = assets[0]
        db.assign_asset_scene(conn, target_vid["file_id"], "Bos Opening")

        scenes_after = db.list_scenes(conn)
        self.assertTrue(config.SCENES_JSON_PATH.exists())
        scenes_json = json.loads(config.SCENES_JSON_PATH.read_text(encoding="utf-8"))
        matched_j = [s for s in scenes_json if s["name"] == "Bos Opening"]
        self.assertEqual(len(matched_j), 1)
        self.assertIn("beat-drop", matched_j[0]["notes"])
        self.assertEqual(matched_j[0]["mood_tags"], "mistig, regen, kalm")
        self.assertEqual(int(matched_j[0]["target_energy"]), 3)

        assets_after = db.fetch_assets(conn)
        reloaded_vid = next(a for a in assets_after if a["file_id"] == target_vid["file_id"])
        self.assertIn("beat-drop", reloaded_vid.get("scene_description", ""))
        self.assertEqual(reloaded_vid.get("scene_mood_tags"), "mistig, regen, kalm")
        self.assertEqual(int(reloaded_vid.get("scene_target_energy", 0)), 3)

        manifest = db.export_agent_manifest(assets_after, db.SORT_OPTIONS[0], scenes=scenes_after)
        self.assertIn("scenes", manifest)
        self.assertTrue(any(s["name"] == "Bos Opening" and "beat-drop" in s["description"] for s in manifest["scenes"]))
        m_clip = next(c for c in manifest["clips"] if c["file_id"] == target_vid["file_id"])
        self.assertIn("beat-drop", m_clip["scene_description"])

        # 3. Persistent studio settings -> SQLite + studio_settings.json + fallback hydration when SQLite empty
        payload = {
            "active_preset": "psychedelic_trip",
            "cols_per_row": 4,
            "export_format_key": "yt_4k_25",
            "project_name": "Kosmisch_Bos_Master",
            "active_scene_name": "Bos Opening",
            "settings_dict": {"music_adherence": 92, "strobe_bpm_exploration": 65},
        }
        stamp = db.save_studio_settings(conn, payload)
        self.assertTrue(bool(stamp))
        self.assertTrue(config.SETTINGS_JSON_PATH.exists())
        conn.close()

        conn2 = db.get_conn()
        loaded = db.load_studio_settings(conn2)
        self.assertEqual(loaded["active_preset"], "psychedelic_trip")
        self.assertEqual(loaded["cols_per_row"], 4)
        self.assertEqual(loaded["settings_dict"]["music_adherence"], 92)

        # Simulate code update / fresh DB table cleared while studio_settings.json survives
        conn2.execute("DELETE FROM studio_settings")
        conn2.commit()
        hydrated = db.load_studio_settings(conn2)
        self.assertEqual(hydrated["project_name"], "Kosmisch_Bos_Master")
        self.assertEqual(hydrated["export_format_key"], "yt_4k_25")
        conn2.close()

    def test_13_drag_board_stills_mix_and_thumbs(self) -> None:
        """Verify drag-board atomic layout (1,2,3 numbering), 0%..100% stills mix, cached thumbs, and DnD HTML component."""
        import json
        import audio_analyzer
        import config
        import db
        import edit_engine
        import preview_renderer
        import video_analyzer

        # 1. Atomic drag-and-drop board layout (1, 2, 3 numbering + cross-scene move)
        conn = db.get_conn()
        scenes = db.list_scenes(conn)
        self.assertGreaterEqual(len(scenes), 2)
        rev_ids = [s["scene_id"] for s in reversed(scenes)]
        assets = db.fetch_assets(conn)
        target_clip = assets[0]["file_id"]
        second_clip = assets[1]["file_id"]
        first_scene_name = scenes[-1]["name"]
        second_scene_name = scenes[0]["name"]

        db.apply_board_layout(
            conn,
            rev_ids,
            {
                first_scene_name: [target_clip, second_clip],
                second_scene_name: [],
            },
        )
        reordered_scenes = db.list_scenes(conn)
        self.assertEqual([s["scene_id"] for s in reordered_scenes], rev_ids)
        self.assertEqual([int(s["sort_order"]) for s in reordered_scenes], list(range(1, len(reordered_scenes) + 1)))

        refreshed = {a["file_id"]: a for a in db.fetch_assets(conn)}
        self.assertEqual(refreshed[target_clip]["scene_label"], first_scene_name)
        self.assertEqual(int(refreshed[target_clip]["scene_order"]), 1)
        self.assertEqual(refreshed[second_clip]["scene_label"], first_scene_name)
        self.assertEqual(int(refreshed[second_clip]["scene_order"]), 2)
        self.assertTrue(config.SCENES_JSON_PATH.exists())
        self.assertTrue(config.JSON_PATH.exists())

        # Default sort MUST always place movie clips before stills/images inside the same scene
        v_item = next(a for a in refreshed.values() if a["media_type"] == "video")
        i_item = next(a for a in refreshed.values() if a["media_type"] == "image")
        db.apply_board_layout(conn, rev_ids, {first_scene_name: [i_item["file_id"], v_item["file_id"]]})
        default_sorted = db.sort_assets(db.fetch_assets(conn), db.SORT_OPTIONS[0])
        in_first_sc = [a for a in default_sorted if a["scene_label"] == first_scene_name]
        types_order = [0 if a["media_type"] != "image" else 1 for a in in_first_sc]
        self.assertEqual(types_order, sorted(types_order))
        fids_in_sc = [a["file_id"] for a in in_first_sc]
        self.assertLess(fids_in_sc.index(v_item["file_id"]), fids_in_sc.index(i_item["file_id"]))
        conn.close()

        # 2. Preview Stills-Mix selector: 0% = 0 stills, 50% = partial stills, 100% = all stills
        all_list = list(refreshed.values())
        only_vids = preview_renderer.select_assets_for_preview(all_list, 0)
        self.assertGreater(len(only_vids), 0)
        self.assertEqual(sum(1 for a in only_vids if a["media_type"] == "image"), 0)

        half_mix = preview_renderer.select_assets_for_preview(all_list, 50)
        half_imgs = sum(1 for a in half_mix if a["media_type"] == "image")
        total_imgs = sum(1 for a in all_list if a["media_type"] == "image")
        self.assertGreaterEqual(half_imgs, 1)
        self.assertLessEqual(half_imgs, total_imgs)

        full_mix = preview_renderer.select_assets_for_preview(all_list, 100)
        self.assertEqual(len(full_mix), len(all_list))

        # 3. EditEngine: stills_ratio_target==0 with Strobe OFF uses 0 V1 stills; Strobe ON injects strobe stills into V1; 100 mixes equally
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])
        default_s = edit_engine.settings_from_preset("alchemist_auto")
        self.assertEqual(default_s.stills_ratio_target, 0)
        s_no_strobe = edit_engine.settings_from_preset("alchemist_auto")
        s_no_strobe.enable_v3_flashes = False
        tl_zero = edit_engine.generate_timeline(all_list, beat_trk, s_no_strobe)
        self.assertEqual(sum(1 for sl in tl_zero["slots"] if sl["v1_media_type"] == "image"), 0)

        tl_strobe_v1 = edit_engine.generate_timeline(all_list, beat_trk, default_s)
        self.assertGreater(sum(1 for sl in tl_strobe_v1["slots"] if sl["v1_media_type"] == "image"), 0)

        tl_eq = edit_engine.generate_timeline(
            all_list,
            beat_trk,
            edit_engine.EditSettings(stills_ratio_target=100, pacing_min_sec=0.8, pacing_max_sec=1.6),
        )
        eq_imgs = sum(1 for sl in tl_eq["slots"] if sl["v1_media_type"] == "image")
        eq_vids = sum(1 for sl in tl_eq["slots"] if sl["v1_media_type"] != "image")
        self.assertGreater(eq_imgs, 0)
        self.assertGreater(eq_vids, 0)

        # 4. Cached 16:9 JPEG base64 thumbnails (video + still), cache reuse, & non-cv2 fallback
        sample_vid = next(a for a in all_list if a["media_type"] == "video")
        sample_img = next(a for a in all_list if a["media_type"] == "image")
        b64_v1 = video_analyzer.get_or_create_thumbnail_b64(
            self.vault_dir / sample_vid["rel_path"], "video", sample_vid["file_id"]
        )
        b64_v2 = video_analyzer.get_or_create_thumbnail_b64(
            self.vault_dir / sample_vid["rel_path"], "video", sample_vid["file_id"]
        )
        b64_i1 = video_analyzer.get_or_create_thumbnail_b64(
            self.vault_dir / sample_img["rel_path"], "image", sample_img["file_id"]
        )
        self.assertTrue(b64_v1.startswith("data:image/jpeg;base64,"))
        self.assertEqual(b64_v1, b64_v2)
        self.assertTrue(b64_i1.startswith("data:image/jpeg;base64,"))
        self.assertTrue((config.THUMBS_CACHE_DIR / f"{sample_vid['file_id']}.jpg").exists())
        self.assertTrue((config.THUMBS_CACHE_DIR / f"{sample_img['file_id']}.jpg").exists())

        orig_cv2 = video_analyzer.HAS_CV2
        try:
            video_analyzer.HAS_CV2 = False
            b64_nocv2 = video_analyzer.get_or_create_thumbnail_b64(
                self.vault_dir / sample_vid["rel_path"], "video", f"{sample_vid['file_id']}_pyav"
            )
            self.assertTrue(b64_nocv2.startswith("data:image/jpeg;base64,"))
        finally:
            video_analyzer.HAS_CV2 = orig_cv2

        # 5. Native drag-and-drop Streamlit HTML component protocol & Pointer Events markers
        comp_html = PROJECT_ROOT / "components" / "drag_sorter" / "index.html"
        self.assertTrue(comp_html.exists())
        html_txt = comp_html.read_text(encoding="utf-8")
        for needle in (
            "streamlit:componentReady",
            "streamlit:render",
            "streamlit:setComponentValue",
            "streamlit:setFrameHeight",
            "pointerdown",
            "pointermove",
            "pointerup",
            "pointercancel",
            "tile-video",
            "tile-still",
            "beforeSnap = afterSnap;",
        ):
            self.assertIn(needle, html_txt)

    def test_14_scene_order_preview_mute_and_inline_desc(self) -> None:
        """Verify clip preview muting, strict Scene-Sorter preview ordering, MP4 render, and inline description icon UI."""
        import config
        import db
        import preview_renderer

        conn = db.get_conn()
        scenes = db.list_scenes(conn)
        self.assertGreaterEqual(len(scenes), 2)
        assets = db.fetch_assets(conn)
        vids = [a for a in assets if a["media_type"] != "image"]
        self.assertGreaterEqual(len(vids), 3)

        # Put scenes in explicit order [scA, scB, ...], assign vids[2] first in scA, vids[0] second (muted), vids[1] in scB
        sc_a, sc_b = scenes[0], scenes[1]
        ordered_sids = [sc_a["scene_id"], sc_b["scene_id"]] + [s["scene_id"] for s in scenes[2:]]
        db.apply_board_layout(
            conn,
            ordered_sids,
            {
                sc_a["name"]: [vids[2]["file_id"], vids[0]["file_id"]],
                sc_b["name"]: [vids[1]["file_id"]],
            },
            muted_ids=[vids[0]["file_id"]],
        )

        refreshed = {a["file_id"]: a for a in db.fetch_assets(conn)}
        self.assertTrue(refreshed[vids[0]["file_id"]]["preview_muted"])
        self.assertFalse(refreshed[vids[2]["file_id"]]["preview_muted"])
        self.assertFalse(refreshed[vids[1]["file_id"]]["preview_muted"])

        # Check persisted in catalog.json
        cat_json = json.loads(config.JSON_PATH.read_text(encoding="utf-8"))
        cat_map = {c["file_id"]: c for c in cat_json}
        self.assertEqual(int(cat_map[vids[0]["file_id"]]["preview_muted"]), 1)

        # Flip single clip mute toggle & batch unmute
        db.set_asset_preview_muted(conn, vids[2]["file_id"], True)
        db.set_assets_preview_muted_batch(conn, [vids[2]["file_id"]], False)

        fresh_scenes = db.list_scenes(conn)
        fresh_assets = db.fetch_assets(conn)
        ordered_active = db.order_assets_by_scene_sorter(
            fresh_assets,
            fresh_scenes,
            include_unassigned=False,
            exclude_muted=True,
        )
        ordered_ids = [a["file_id"] for a in ordered_active]
        # Muted vids[0] must be excluded; vids[2] (in sc_a) must strictly precede vids[1] (in sc_b)
        self.assertNotIn(vids[0]["file_id"], ordered_ids)
        self.assertLess(ordered_ids.index(vids[2]["file_id"]), ordered_ids.index(vids[1]["file_id"]))

        # Reverse scene order to [sc_b, sc_a, ...] and verify preview order flips automatically
        flipped_sids = [sc_b["scene_id"], sc_a["scene_id"]] + [s["scene_id"] for s in scenes[2:]]
        db.reorder_scenes(conn, flipped_sids)
        conn.close()

        conn2 = db.get_conn()
        flipped_ordered = db.order_assets_by_scene_sorter(
            db.fetch_assets(conn2),
            db.list_scenes(conn2),
            include_unassigned=False,
            exclude_muted=True,
        )
        conn2.close()
        flipped_ids = [a["file_id"] for a in flipped_ordered]
        self.assertNotIn(vids[0]["file_id"], flipped_ids)
        self.assertLess(flipped_ids.index(vids[1]["file_id"]), flipped_ids.index(vids[2]["file_id"]))

        # Preview selection & actual MP4 render skip muted clips cleanly
        pool = preview_renderer.select_assets_for_preview(
            [refreshed[vids[2]["file_id"]], refreshed[vids[0]["file_id"]], refreshed[vids[1]["file_id"]]],
            stills_weight_pct=0,
            exclude_muted=True,
        )
        self.assertEqual([a["file_id"] for a in pool], [vids[2]["file_id"], vids[1]["file_id"]])
        out_mp4 = config.CACHE_DIR / "test14_ordered_preview.mp4"
        preview_renderer.render_storyboard_preview(pool, out_mp4, clip_sec=0.8, exclude_muted=True)
        self.assertTrue(out_mp4.exists())
        self.assertGreater(out_mp4.stat().st_size, 1500)

        # Component HTML & UI markers for inline 📝 drawer, 🔇 mute button, and separate Preview Module
        html_txt = (PROJECT_ROOT / "components" / "drag_sorter" / "index.html").read_text(encoding="utf-8")
        for needle in (
            "desc-icon-btn",
            "scene-desc-drawer",
            "save_scene_meta",
            "clip-mute-btn",
            "tile-muted",
            "muted_ids",
        ):
            self.assertIn(needle, html_txt)

        ui_txt = _read_all_ui_sources()
        self.assertIn("render_hyperframes_nle_studio", ui_txt)
        self.assertIn("render_storyboard_preview", ui_txt)

        # Manual sorter order is preserved exactly (even a still placed BEFORE a video),
        # while unordered (999) clips keep the videos-first default.
        conn3 = db.get_conn()
        all3 = db.fetch_assets(conn3)
        stills3 = [a for a in all3 if a["media_type"] == "image"]
        vids3 = [a for a in all3 if a["media_type"] != "image"]
        scenes3 = db.list_scenes(conn3)
        if stills3 and len(vids3) >= 2:
            sc_first = scenes3[0]
            manual = [stills3[0]["file_id"], vids3[1]["file_id"], vids3[0]["file_id"]]
            db.apply_board_layout(
                conn3,
                [s["scene_id"] for s in scenes3],
                {sc_first["name"]: manual},
                muted_ids=[],
            )
            got = db.order_assets_by_scene_sorter(
                db.fetch_assets(conn3), db.list_scenes(conn3), scope_scene=sc_first["name"]
            )
            got_ids = [a["file_id"] for a in got]
            self.assertEqual(got_ids[: len(manual)], manual)

        synthetic = [
            {"file_id": "s1", "media_type": "image", "scene_label": "X", "scene_order": None, "created_at": "1", "filename": "a"},
            {"file_id": "v1", "media_type": "video", "scene_label": "X", "scene_order": None, "created_at": "2", "filename": "b"},
            {"file_id": "s0", "media_type": "image", "scene_label": "X", "scene_order": 1, "created_at": "3", "filename": "c"},
            {"file_id": "v0", "media_type": "video", "scene_label": "X", "scene_order": 2, "created_at": "4", "filename": "d"},
        ]
        syn_ids = [a["file_id"] for a in db.order_assets_by_scene_sorter(synthetic, [{"name": "X"}])]
        self.assertEqual(syn_ids, ["s0", "v0", "v1", "s1"])
        conn3.close()

        for needle in (
            "scene-active",
            "ACTIEF IN PREVIEW",
            "select_scene",
            "scheduleAutoSave",
            "active_scene_name",
            "192px",
            "preview_console",
            "console-mute-btn",
            "console-led",
            "inline-desc-input",
            "inline-name-input",
            "toggle_clip_mute",
            "preview_mute_toggle",
            "preview_solo_clip",
            "preview_mute_batch",
        ):
            self.assertIn(needle, html_txt)
        self.assertNotIn("pointer-events: none;\n  }\n\n  .thumb-box img", html_txt)

        for ui_needle in (
            '"board_tile_size": "large"',
            "render_hyperframes_nle_studio",
            "preview_solo_clip",
            "toggle_clip_mute",
            "save_clip_prompt",
            "Aantal stills",
        ):
            self.assertIn(ui_needle, ui_txt)

        ds_txt = (PROJECT_ROOT / "drag_sorter.py").read_text(encoding="utf-8")
        self.assertIn('tile_size: str = "large"', ds_txt)
        self.assertIn("active_scene_name", ds_txt)
        self.assertIn("render_hyperframes_nle_studio", ds_txt)
        self.assertIn("nle_studio", ds_txt)
        self.assertIn("def render_preview_mute_console", ds_txt)

    def test_15_preview_mute_no_gaps_and_max_stills(self) -> None:
        """Verify max_stills selection keeps SORT order and muting removes clips with zero empty gaps in rendered MP4."""
        import av

        import config
        import db
        import preview_renderer

        conn = db.get_conn()
        scenes = db.list_scenes(conn)
        assets = db.fetch_assets(conn)
        vids = [a for a in assets if a["media_type"] != "image"]
        stills = [a for a in assets if a["media_type"] == "image"]
        self.assertGreaterEqual(len(vids), 3)
        self.assertGreaterEqual(len(stills), 2)

        sc0 = scenes[0]
        sc_other = scenes[1]["name"] if len(scenes) > 1 else ""
        seq = [
            vids[0]["file_id"],
            stills[0]["file_id"],
            vids[1]["file_id"],
            stills[1]["file_id"],
            vids[2]["file_id"],
        ]
        seq_set = set(seq)
        rest_ids = [a["file_id"] for a in assets if a["file_id"] not in seq_set]
        db.apply_board_layout(
            conn,
            [s["scene_id"] for s in scenes],
            {sc0["name"]: seq, sc_other: rest_ids},
            muted_ids=[],
        )
        ordered = db.order_assets_by_scene_sorter(
            db.fetch_assets(conn), db.list_scenes(conn), scope_scene=sc0["name"], exclude_muted=False
        )

        # 1. Exact max_stills filtering keeps SORT order intact
        s0 = preview_renderer.select_assets_for_preview(ordered, exclude_muted=True, max_stills=0)
        self.assertEqual([a["file_id"] for a in s0], [vids[0]["file_id"], vids[1]["file_id"], vids[2]["file_id"]])

        s1 = preview_renderer.select_assets_for_preview(ordered, exclude_muted=True, max_stills=1)
        self.assertEqual([a["file_id"] for a in s1], [vids[0]["file_id"], stills[0]["file_id"], vids[1]["file_id"], vids[2]["file_id"]])

        s_all = preview_renderer.select_assets_for_preview(ordered, exclude_muted=True, max_stills=99)
        self.assertEqual([a["file_id"] for a in s_all[: len(seq)]], seq)

        # 2. Render 3 videos (clip_sec=1.0, fps=24) -> ~72 frames
        out_3 = config.CACHE_DIR / "test15_3vids.mp4"
        preview_renderer.render_storyboard_preview(
            ordered, out_3, clip_sec=1.0, fps=24.0, max_stills=0, exclude_muted=True
        )
        with av.open(str(out_3)) as container:
            vstream = next(s for s in container.streams if s.type == "video")
            frames_3 = sum(1 for _ in container.decode(vstream))
        self.assertGreaterEqual(frames_3, 64)
        self.assertLessEqual(frames_3, 80)

        # 3. Mute middle video -> render must have ~48 frames (zero gaps / black space!)
        db.set_asset_preview_muted(conn, vids[1]["file_id"], True)
        ordered_muted = db.order_assets_by_scene_sorter(
            db.fetch_assets(conn), db.list_scenes(conn), scope_scene=sc0["name"], exclude_muted=False
        )
        s0_muted = preview_renderer.select_assets_for_preview(ordered_muted, exclude_muted=True, max_stills=0)
        self.assertEqual([a["file_id"] for a in s0_muted], [vids[0]["file_id"], vids[2]["file_id"]])

        out_2 = config.CACHE_DIR / "test15_2vids_muted.mp4"
        preview_renderer.render_storyboard_preview(
            ordered_muted, out_2, clip_sec=1.0, fps=24.0, max_stills=0, exclude_muted=True
        )
        with av.open(str(out_2)) as container:
            vstream = next(s for s in container.streams if s.type == "video")
            frames_2 = sum(1 for _ in container.decode(vstream))
        self.assertGreaterEqual(frames_2, 40)
        self.assertLessEqual(frames_2, 56)
        self.assertLess(frames_2, frames_3 - 15)

        # 4. Mixed video + still render honors separate still_sec, max_stills=1, and still_motion_override
        out_mix = config.CACHE_DIR / "test15_mix_still.mp4"
        preview_renderer.render_storyboard_preview(
            ordered_muted,
            out_mix,
            clip_sec=1.0,
            still_sec=1.5,
            fps=24.0,
            max_stills=1,
            still_motion_override="horizon_pan_lr",
            exclude_muted=True,
        )
        with av.open(str(out_mix)) as container:
            vstream = next(s for s in container.streams if s.type == "video")
            frames_mix = sum(1 for _ in container.decode(vstream))
        self.assertGreaterEqual(frames_mix, 74)
        self.assertLessEqual(frames_mix, 96)

        db.set_asset_preview_muted(conn, vids[1]["file_id"], False)
        conn.close()

    def test_16_scan_clips_discovery_and_pyav_fallback(self) -> None:
        """Verify Scan Clips discovers untracked Vault files & 00_inbox items without duplicating, and PyAV fallback analyzes video."""
        import shutil
        import db
        import ingest
        import video_analyzer
        from tests.generate_synthetic_vault import _write_test_mp4, _write_test_png

        untracked_dir = self.vault_dir / "03_video_clips" / "uncategorized_broll"
        inbox_dir = self.vault_dir / "00_inbox"
        empty_dl = self.vault_dir / "_empty_scan_dl"
        empty_dl.mkdir(parents=True, exist_ok=True)

        v_untracked = _write_test_mp4(untracked_dir / "google_flow_untracked_01.mp4", 1.8, (30, 190, 210), 2.5)
        v_untracked.with_suffix(".txt").write_text("Neon highway dolly camera @tessa", encoding="utf-8")

        i_inbox = _write_test_png(inbox_dir / "kling_inbox_still.png", (190, 120, 40), high_detail=True)
        i_inbox.with_suffix(".txt").write_text("Atmospheric rain keyframe", encoding="utf-8")

        conn = db.get_conn()
        before_cnt = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
        conn.close()

        scan1 = ingest.run_full_scan(
            downloads_dir=empty_dl,
            vault_dir=self.vault_dir,
            notify_mac=False,
            include_local_mcp=False,
        )
        self.assertEqual(scan1["errors"], [])
        self.assertGreaterEqual(scan1["discovered"], 1)
        self.assertGreaterEqual(scan1["ingested"], 1)

        conn = db.get_conn()
        after_cnt = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
        self.assertEqual(after_cnt, before_cnt + 2)
        conn.close()

        # Running full scan a second time must add zero duplicates
        scan2 = ingest.run_full_scan(
            downloads_dir=empty_dl,
            vault_dir=self.vault_dir,
            notify_mac=False,
            include_local_mcp=False,
        )
        self.assertEqual(scan2["discovered"], 0)
        self.assertEqual(scan2["ingested"], 0)

        # Dropping identical bytes with a different name must be flagged as duplicate
        dup_inbox = inbox_dir / "google_flow_dup_copy.mp4"
        shutil.copyfile(v_untracked, dup_inbox)
        scan3 = ingest.run_full_scan(
            downloads_dir=empty_dl,
            vault_dir=self.vault_dir,
            notify_mac=False,
            include_local_mcp=False,
        )
        self.assertGreaterEqual(scan3["duplicates"], 1)
        self.assertFalse(dup_inbox.exists())

        conn = db.get_conn()
        row_cnt = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
        self.assertEqual(row_cnt, after_cnt)
        conn.close()

        # Verify analyze_media_asset succeeds cleanly via PyAV fallback when HAS_CV2=False
        orig_cv2 = video_analyzer.HAS_CV2
        try:
            video_analyzer.HAS_CV2 = False
            res = video_analyzer.analyze_media_asset(v_untracked, "video")
            self.assertNotIn("error", res)
            self.assertGreaterEqual(int(res.get("auto_motion_energy") or 0), 1)
            self.assertGreater(float(res.get("duration_sec") or 0.0), 0.5)
            self.assertEqual(res.get("resolution"), "320x180")
            self.assertRegex(str(res.get("dominant_color") or ""), r"^#[0-9a-f]{6}$")
        finally:
            video_analyzer.HAS_CV2 = orig_cv2

    def test_17_sorter_mini_preview_active_clip_and_conditional_still_motion(self) -> None:
        """Verify click-to-preview mini-preview generation/caching and conditional Still-beweging UI gating."""
        import db
        import video_analyzer

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        conn.close()
        vid = next(a for a in assets if a["media_type"] != "image")
        img = next(a for a in assets if a["media_type"] == "image")

        v_uri_1 = video_analyzer.get_or_create_mini_preview_b64(
            self.vault_dir / vid["rel_path"],
            "video",
            vid["file_id"],
            max_sec=2.0,
            width=320,
        )
        self.assertTrue(v_uri_1.startswith("data:video/mp4;base64,"))
        v_uri_2 = video_analyzer.get_or_create_mini_preview_b64(
            self.vault_dir / vid["rel_path"],
            "video",
            vid["file_id"],
            max_sec=2.0,
            width=320,
        )
        self.assertEqual(v_uri_1, v_uri_2)

        i_uri = video_analyzer.get_or_create_mini_preview_b64(
            self.vault_dir / img["rel_path"],
            "image",
            img["file_id"],
        )
        self.assertTrue(i_uri.startswith("data:image/jpeg;base64,"))

        html_txt = (PROJECT_ROOT / "components" / "drag_sorter" / "index.html").read_text(encoding="utf-8")
        for needle in ("tile-active", "cc-selected", "mini-preview-dock", "select_clip", "close_clip_preview", "nle-tl-track", "nle-row-hidden"):
            self.assertIn(needle, html_txt)

        ui_txt = _read_all_ui_sources()
        for needle in (
            "if avail_stills >= 1:",
            "if has_active_stills:",
            "if n_i > 0:",
            'int(s_dict.get("stills_ratio_target", 0)) > 0',
            "render_hyperframes_nle_studio",
            "media_url",
        ):
            self.assertIn(needle, ui_txt)

    def test_18_hyperframes_export_and_mcp_importer_dedup(self) -> None:
        """Verify HyperFrames export separates video vs still Ken Burns, and MCP importer enforces 3-layer deduplication + prompt enrichment."""
        import shutil
        import db
        import hyperframes_bridge
        import mcp_importer
        from tests.generate_synthetic_vault import _write_test_mp4, _write_test_png

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        vid = next(a for a in assets if a["media_type"] != "image")
        img = next(a for a in assets if a["media_type"] == "image")

        with tempfile.TemporaryDirectory(prefix="hf_export_") as hf_tmp:
            mix_dir = Path(hf_tmp) / "mixed"
            res_mix = hyperframes_bridge.export_hyperframes_project(
                [vid, img],
                mix_dir,
                vault_dir=self.vault_dir,
                project_name="TestMixHF",
                width=1280,
                height=720,
                fps=24,
                audio_src_path=self.paths["beat_wav"],
                still_sec=2.0,
            )
            mix_html = Path(res_mix["index_html"]).read_text(encoding="utf-8")
            self.assertTrue(Path(res_mix["manifest"]).exists())
            self.assertTrue(Path(res_mix["hyperframes_json"]).exists())
            self.assertTrue((mix_dir / "assets").exists())
            self.assertGreaterEqual(len(res_mix["compositions"]), 1)
            self.assertIn('data-composition-id="root"', mix_html)
            self.assertIn("data-composition-src", mix_html)
            self.assertIn('id="master-audio"', mix_html)

            comp_html = "\n".join(Path(p).read_text(encoding="utf-8") for p in res_mix["compositions"])
            for marker in (
                "<template",
                'class="clip',
                "data-start=",
                "data-duration=",
                "data-track-index=",
                "@keyframes hfStillMove_",
                "hf-still-media",
                "hf-video-media",
            ):
                self.assertIn(marker, comp_html)
            self.assertNotIn("requestAnimationFrame", comp_html)
            self.assertNotIn(".play(", comp_html)

            vid_dir = Path(hf_tmp) / "vid_only"
            res_vid = hyperframes_bridge.export_hyperframes_project(
                [vid],
                vid_dir,
                vault_dir=self.vault_dir,
                project_name="TestVidOnlyHF",
            )
            vid_comp_html = "\n".join(Path(p).read_text(encoding="utf-8") for p in res_vid["compositions"])
            self.assertNotIn("@keyframes hfStillMove_", vid_comp_html)

        # Normalize Kling Elements + Kling Task + Google Flow JSON
        raw_payload = [
            {
                "id": "el_999",
                "name": "tessa",
                "description": "Portrait reference @tessa",
                "resource": {"cover": "https://cdn.example.com/tessa_cover.png"},
            },
            {
                "task_id": "task_42",
                "prompt": "Wide cyberpunk rain shot",
                "videos": [{"url": "https://cdn.example.com/kling_42.mp4"}],
            },
            {
                "generation_id": "flow_88",
                "prompt": "Slow dolly shot over golden dunes",
                "video_url": "https://cdn.example.com/flow_88.mp4",
            },
        ]
        norm = mcp_importer.normalize_mcp_items(raw_payload)
        self.assertEqual(len(norm), 3)
        self.assertEqual(norm[0]["platform"], "kling")
        self.assertIn("kling:element:el_999", norm[0]["source_id"])
        self.assertEqual(norm[2]["platform"], "google_flow")

        # Test local MCP import + 3-layer deduplication + prompt enrichment
        mcp_src = self.vault_dir / "_mock_mcp_src"
        mcp_src.mkdir(parents=True, exist_ok=True)
        loc_vid = _write_test_mp4(mcp_src / "kling_mcp_clip_1.mp4", 1.5, (120, 40, 200), 2.0)
        loc_img = _write_test_png(mcp_src / "flow_mcp_still_1.png", (40, 200, 140), high_detail=True)

        items_first = [
            {
                "file_path": str(loc_vid),
                "source_id": "kling:task:test_1",
                "prompt": "",
                "platform": "kling",
                "media_type": "video",
            },
            {
                "file_path": str(loc_img),
                "source_id": "google_flow:gen:test_2",
                "prompt": "Flow golden horizon portrait",
                "platform": "google_flow",
                "media_type": "image",
            },
        ]
        before_n = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
        imp1 = mcp_importer.import_mcp_assets(conn, items_first, vault_dir=self.vault_dir)
        self.assertEqual(imp1["errors"], [])
        self.assertEqual(imp1["imported"], 2)
        after_n = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
        self.assertEqual(after_n, before_n + 2)

        # Verify source_id, asset_origin, and .txt prompt sidecar stored
        row_vid = db.find_asset_by_source_or_hash(conn, source_id="kling:task:test_1")
        row_img = db.find_asset_by_source_or_hash(conn, source_id="google_flow:gen:test_2")
        self.assertIsNotNone(row_vid)
        self.assertIsNotNone(row_img)
        self.assertEqual(row_vid["asset_origin"], "kling_mcp")
        self.assertEqual(row_img["asset_origin"], "google_flow_mcp")
        sidecar_img = (self.vault_dir / row_img["rel_path"]).with_suffix(".txt")
        self.assertEqual(sidecar_img.read_text(encoding="utf-8").strip(), "Flow golden horizon portrait")
        sidecar_vid = (self.vault_dir / row_vid["rel_path"]).with_suffix(".txt")

        # Layer 1 duplicate: same source_id -> zero new rows
        imp2 = mcp_importer.import_mcp_assets(conn, items_first, vault_dir=self.vault_dir)
        self.assertEqual(imp2["imported"], 0)
        self.assertEqual(imp2["duplicates"], 2)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0], after_n)

        # Layer 2 + Layer 3: different source_id, same SHA-256 content bytes, richer prompt -> dedup + prompt enrichment
        dup_copy = mcp_src / "renamed_duplicate_kling.mp4"
        shutil.copyfile(loc_vid, dup_copy)
        richer_prompt = "Ultra detailed cyberpunk wide lens tracking shot through misty alley @tessa"
        imp3 = mcp_importer.import_mcp_assets(
            conn,
            [
                {
                    "file_path": str(dup_copy),
                    "source_id": "kling:task:different_id_999",
                    "prompt": richer_prompt,
                    "platform": "kling",
                    "media_type": "video",
                }
            ],
            vault_dir=self.vault_dir,
        )
        self.assertEqual(imp3["imported"], 0)
        self.assertEqual(imp3["duplicates"], 1)
        self.assertEqual(imp3["prompts_enriched"], 1)
        self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0], after_n)

        updated_row = conn.execute(
            "SELECT prompt FROM media_assets WHERE file_id = ?", (row_vid["file_id"],)
        ).fetchone()
        self.assertEqual(updated_row[0], richer_prompt)
        self.assertEqual(sidecar_vid.read_text(encoding="utf-8").strip(), richer_prompt)

        # Existing non-empty prompt must be preserved if a later duplicate arrives with another prompt
        imp4 = mcp_importer.import_mcp_assets(
            conn,
            [
                {
                    "file_path": str(dup_copy),
                    "source_id": "kling:task:another_id_777",
                    "prompt": "Different prompt should not overwrite curated text",
                    "platform": "kling",
                    "media_type": "video",
                }
            ],
            vault_dir=self.vault_dir,
        )
        self.assertEqual(imp4["imported"], 0)
        self.assertEqual(imp4["duplicates"], 1)
        self.assertEqual(imp4["prompts_enriched"], 0)
        preserved_row = conn.execute(
            "SELECT prompt FROM media_assets WHERE file_id = ?", (row_vid["file_id"],)
        ).fetchone()
        self.assertEqual(preserved_row[0], richer_prompt)
        conn.close()

    def test_19_media_server_range_and_security(self) -> None:
        """Verify local media HTTP server enforces token auth, traversal blocks, and 206 Range streaming."""
        import http.client
        import urllib.error
        import urllib.parse
        import urllib.request
        import db
        import media_server

        conn = db.get_conn()
        assets = db.fetch_assets(conn)
        vid = next(a for a in assets if a["media_type"] != "image")
        conn.close()

        raw_bytes = (self.vault_dir / vid["rel_path"]).read_bytes()
        url = media_server.get_media_url(vid["rel_path"], vault_dir=self.vault_dir)
        self.assertTrue(url.startswith("http://127.0.0.1:"))
        self.assertIn("?t=", url)

        parsed = urllib.parse.urlparse(url)
        token = urllib.parse.parse_qs(parsed.query)["t"][0]

        # 200 OK full payload
        with urllib.request.urlopen(url, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.read(), raw_bytes)

        # 206 Partial Content with Range header
        range_req = urllib.request.Request(url, headers={"Range": "bytes=0-63"})
        with urllib.request.urlopen(range_req, timeout=5) as resp206:
            self.assertEqual(resp206.status, 206)
            chunk = resp206.read()
            self.assertEqual(len(chunk), 64)
            self.assertEqual(chunk, raw_bytes[:64])
            self.assertIn("bytes 0-63/", resp206.headers.get("Content-Range", ""))

        # 401 on wrong token
        bad_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?t=wrong_token_000"
        with self.assertRaises(urllib.error.HTTPError) as ctx401:
            urllib.request.urlopen(bad_url, timeout=5)
        self.assertEqual(ctx401.exception.code, 401)
        ctx401.exception.close()

        # 403 on raw ../ path traversal inside /media/
        hc = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        try:
            hc.request("GET", f"/media/../../etc/passwd?t={token}")
            resp403 = hc.getresponse()
            resp403.read()
            self.assertEqual(resp403.status, 403)
        finally:
            hc.close()

    def test_20_cloud_sync_zero_config_kling_and_flow(self) -> None:
        """Verify Kling & Flow extractors, pre-download catalog reconciliation (0 dup downloads), and zero-clutter UI."""
        import shutil
        import cloud_sync
        import db
        from tests.generate_synthetic_vault import _write_test_mp4, _write_test_png

        kling_payloads = [
            {
                "data": {
                    "elements": [
                        {
                            "id": "el_500",
                            "name": "CyberHero",
                            "description": "Character reference portrait @cyberhero",
                            "resource": {"cover": "https://cdn.example.com/kling_el_500.png"},
                        }
                    ],
                    "works": [
                        {
                            "task_id": "kling_work_101",
                            "prompt": "",
                            "resource": {"resource": "https://cdn.example.com/kling_101.mp4"},
                        }
                    ],
                }
            }
        ]
        kling_items = cloud_sync.extract_kling_assets_from_payloads(kling_payloads)
        self.assertGreaterEqual(len(kling_items), 2)

        flow_payloads = [
            {
                "generations": [
                    {
                        "generationId": "flow_gen_202",
                        "prompt": "Slow dolly shot over golden dunes",
                        "videoUrl": "https://cdn.example.com/flow_202.mp4",
                    }
                ]
            }
        ]
        flow_items = cloud_sync.extract_flow_assets_from_payloads(
            flow_payloads,
            dom_items=[
                {
                    "source_id": "google_flow:dom:flow_still_303",
                    "url": "https://cdn.example.com/flow_303.png",
                    "prompt": "Warm sunset desert frame",
                    "media_type": "image",
                }
            ],
        )
        self.assertGreaterEqual(len(flow_items), 1)

        with tempfile.TemporaryDirectory(prefix="cloud_sync_mock_") as tmp_dl:
            tmp_dir = Path(tmp_dl)
            src_mp4_kling = _write_test_mp4(tmp_dir / "src_kling.mp4", 1.2, (80, 120, 210), 1.5)
            src_mp4_flow = _write_test_mp4(tmp_dir / "src_flow.mp4", 1.2, (210, 140, 40), 2.5)
            src_png_el = _write_test_png(tmp_dir / "src_el.png", (50, 180, 140), high_detail=True)

            dl_calls = {"count": 0}

            def mock_downloader(url: str, dest_dir: Path, timeout_sec: int = 30, suffix: str = "") -> tuple[Path, str]:
                dl_calls["count"] += 1
                dest_dir.mkdir(parents=True, exist_ok=True)
                if ".png" in url or suffix == ".png":
                    out = dest_dir / f"dl_{dl_calls['count']}.png"
                    shutil.copyfile(src_png_el, out)
                    return out, "image"
                out = dest_dir / f"dl_{dl_calls['count']}.mp4"
                shutil.copyfile(src_mp4_kling if "kling" in url else src_mp4_flow, out)
                return out, "video"

            batch = [
                {
                    "source_id": "kling:task:sync_unique_101",
                    "source_url": "https://cdn.example.com/kling_sync_101.mp4",
                    "url": "https://cdn.example.com/kling_sync_101.mp4",
                    "prompt": "",
                    "platform": "kling",
                    "media_type": "video",
                },
                {
                    "source_id": "google_flow:gen:sync_unique_202",
                    "source_url": "https://cdn.example.com/flow_sync_202.mp4",
                    "url": "https://cdn.example.com/flow_sync_202.mp4",
                    "prompt": "Flow golden horizon motion shot",
                    "platform": "google_flow",
                    "media_type": "video",
                },
            ]

            conn = db.get_conn()
            before_count = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
            res1 = cloud_sync.reconcile_cloud_items(conn, batch, vault_dir=self.vault_dir, downloader=mock_downloader)
            self.assertEqual(dl_calls["count"], 2)
            self.assertEqual(res1["imported"], 2)
            after_count = conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0]
            self.assertEqual(after_count, before_count + 2)

            # Second sync with a newly filled prompt on item 1 MUST NOT re-download anything!
            batch2 = [
                {
                    "source_id": "kling:task:sync_unique_101",
                    "source_url": "https://cdn.example.com/kling_sync_101.mp4",
                    "url": "https://cdn.example.com/kling_sync_101.mp4",
                    "prompt": "Neon rain tracking shot @cyberhero",
                    "platform": "kling",
                    "media_type": "video",
                },
                batch[1],
            ]
            res2 = cloud_sync.reconcile_cloud_items(conn, batch2, vault_dir=self.vault_dir, downloader=mock_downloader)
            self.assertEqual(dl_calls["count"], 2)  # Zero new downloads!
            self.assertEqual(res2["imported"], 0)
            self.assertGreaterEqual(res2["prompts_enriched"], 1)
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM media_assets").fetchone()[0], after_count)

            row_enriched = db.find_asset_by_source_or_hash(conn, source_id="kling:task:sync_unique_101")
            self.assertIsNotNone(row_enriched)
            self.assertEqual(row_enriched["prompt"], "Neon rain tracking shot @cyberhero")
            sidecar_enriched = (self.vault_dir / row_enriched["rel_path"]).with_suffix(".txt")
            self.assertTrue(sidecar_enriched.exists())
            self.assertEqual(sidecar_enriched.read_text(encoding="utf-8").strip(), "Neon rain tracking shot @cyberhero")
            conn.close()

        self.assertIsInstance(cloud_sync.is_platform_connected("kling", vault_dir=self.vault_dir), bool)

        ui_txt = _read_all_ui_sources()
        for forbidden in ("mcp_json_up", "mcp_json_txt", "custom_mcp_dir_inp"):
            self.assertNotIn(forbidden, ui_txt)

    def test_21_nle_js_runtime_smoke_and_scene_recovery(self) -> None:
        """Verify NLE component executes without JS ReferenceError/DOM bugs and backup scene recovery restores lost scenes."""
        import shutil
        import subprocess
        import db

        html_path = PROJECT_ROOT / "components" / "drag_sorter" / "index.html"
        html_txt = html_path.read_text(encoding="utf-8")
        self.assertNotIn("sortVideosFirst)", html_txt)
        self.assertNotIn("root.insertBefore(drag.el, targetRow", html_txt)

        node_bin = shutil.which("node")
        if node_bin:
            node_smoke = r"""
const fs = require("fs");
const vm = require("vm");
const html = fs.readFileSync(process.argv[1], "utf8");
const m = html.match(/<script>([\s\S]*?)<\/script>/);
if (!m) throw new Error("Missing <script> block");

function makeClassList(el) {
  return {
    add(...cls) {
      const set = new Set((el.className || "").split(/\s+/).filter(Boolean));
      cls.forEach(c => c && set.add(c));
      el.className = Array.from(set).join(" ");
    },
    remove(...cls) {
      const rm = new Set(cls);
      el.className = (el.className || "").split(/\s+/).filter(c => c && !rm.has(c)).join(" ");
    },
    toggle(c, force) {
      const has = this.contains(c);
      const want = force === undefined ? !has : Boolean(force);
      if (want) this.add(c); else this.remove(c);
      return want;
    },
    contains(c) {
      return (el.className || "").split(/\s+/).includes(c);
    }
  };
}

function matchesSingle(el, sel) {
  sel = sel.trim();
  if (!sel) return false;
  let rem = sel;
  const attrs = [];
  rem = rem.replace(/\[([^\]=]+)(?:="([^"]*)")?\]/g, (_, k, v) => {
    attrs.push([k.trim(), v]);
    return "";
  });
  const parts = rem.split(/(?=[.#])/).filter(Boolean);
  for (const p of parts) {
    if (p.startsWith(".")) {
      if (!el.classList.contains(p.slice(1))) return false;
    } else if (p.startsWith("#")) {
      if (el.id !== p.slice(1)) return false;
    } else {
      if ((el.tagName || "").toUpperCase() !== p.toUpperCase()) return false;
    }
  }
  for (const [k, v] of attrs) {
    const camel = k.replace(/^data-/, "").replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
    const val = (k in el._attrs) ? el._attrs[k] : el.dataset[camel];
    if (v === undefined) {
      if (val === undefined || val === "") return false;
    } else if (String(val) !== String(v)) {
      return false;
    }
  }
  return true;
}

function matchesSelector(el, sel) {
  return String(sel).split(",").some(s => {
    const chain = s.trim().split(/\s+/).filter(Boolean);
    if (chain.length === 1) return matchesSingle(el, chain[0]);
    if (chain.length === 2) {
      if (!matchesSingle(el, chain[1])) return false;
      let cur = el.parentElement;
      while (cur) {
        if (matchesSingle(cur, chain[0])) return true;
        cur = cur.parentElement;
      }
      return false;
    }
    return matchesSingle(el, chain[chain.length - 1]);
  });
}

function makeEl(tag, id = "") {
  const el = {
    tagName: String(tag || "DIV").toUpperCase(),
    id,
    className: "",
    children: [],
    parentElement: null,
    dataset: {},
    _attrs: {},
    style: { setProperty() {} },
    _listeners: {},
    value: "",
    _innerHTML: "",
    _textContent: "",
    scrollHeight: 600,
    offsetLeft: 0,
    offsetWidth: 100,
    paused: true,
    muted: false,
    currentTime: 0,
    duration: 2.0,
    get childElementCount() { return this.children.length; },
    get nextSibling() {
      if (!this.parentElement) return null;
      const arr = this.parentElement.children;
      const idx = arr.indexOf(this);
      return idx >= 0 && idx + 1 < arr.length ? arr[idx + 1] : null;
    },
    get innerHTML() { return this._innerHTML; },
    set innerHTML(v) {
      this._innerHTML = String(v || "");
      if (v === "") this.children = [];
    },
    get textContent() { return this._textContent; },
    set textContent(v) { this._textContent = String(v || ""); },
    appendChild(child) {
      if (child.parentElement) child.parentElement.children = child.parentElement.children.filter(x => x !== child);
      child.parentElement = this;
      this.children.push(child);
      return child;
    },
    insertBefore(child, ref) {
      if (!ref) return this.appendChild(child);
      if (child.parentElement) child.parentElement.children = child.parentElement.children.filter(x => x !== child);
      child.parentElement = this;
      const idx = this.children.indexOf(ref);
      if (idx >= 0) this.children.splice(idx, 0, child);
      else this.children.push(child);
      return child;
    },
    remove() {
      if (this.parentElement) {
        this.parentElement.children = this.parentElement.children.filter(x => x !== this);
        this.parentElement = null;
      }
    },
    removeAttribute(k) { delete this._attrs[k]; },
    setAttribute(k, v) { this._attrs[k] = String(v); },
    getAttribute(k) { return this._attrs[k] || ""; },
    addEventListener(type, fn) {
      (this._listeners[type] = this._listeners[type] || []).push(fn);
    },
    click() {
      (this._listeners["click"] || []).forEach(fn => fn({ preventDefault(){}, stopPropagation(){}, target: this }));
    },
    closest(sel) {
      let cur = this;
      while (cur) {
        if (matchesSelector(cur, sel)) return cur;
        cur = cur.parentElement;
      }
      return null;
    },
    querySelectorAll(sel) {
      const res = [];
      (function walk(node) {
        for (const ch of node.children) {
          if (matchesSelector(ch, sel)) res.push(ch);
          walk(ch);
        }
      })(this);
      return res;
    },
    querySelector(sel) {
      return this.querySelectorAll(sel)[0] || null;
    },
    getBoundingClientRect() { return { left: 0, top: 0, width: 120, height: 80 }; },
    play() { this.paused = false; return Promise.resolve(); },
    pause() { this.paused = true; },
    load() {},
    focus() {},
    select() {}
  };
  el.classList = makeClassList(el);
  return el;
}

const rootEl = makeEl("DIV", "root");
rootEl.className = "board-wrap";
const bodyEl = makeEl("BODY");
bodyEl.appendChild(rootEl);
const docEl = makeEl("HTML");
docEl.appendChild(bodyEl);
const winListeners = {};
const posted = [];
const sandbox = {
  console,
  Math,
  Number,
  String,
  Boolean,
  Array,
  Object,
  JSON,
  Date,
  Set,
  Promise,
  requestAnimationFrame: () => 1,
  setTimeout: () => 1,
  clearTimeout: () => {},
  setInterval: () => 1,
  clearInterval: () => {},
  document: {
    documentElement: docEl,
    body: bodyEl,
    getElementById(id) { return id === "root" ? rootEl : null; },
    createElement(tag) { return makeEl(tag); },
    elementFromPoint() { return null; }
  },
  window: {
    parent: { postMessage(msg) { posted.push(msg); } },
    addEventListener(type, fn) { (winListeners[type] = winListeners[type] || []).push(fn); },
  }
};
sandbox.window.window = sandbox.window;
vm.runInNewContext(m[1], sandbox);

const msgHandler = (winListeners["message"] || [])[0];
if (!msgHandler) throw new Error("No message listener registered");

msgHandler({
  data: {
    type: "streamlit:render",
    args: {
      mode: "nle_studio",
      tile_size: "normal",
      active_scene_name: "Scene A",
      active_file_id: "vid1",
      clip_sec: 2.0,
      still_sec: 1.8,
      scenes: [
        { scene_id: "s1", name: "Scene A", color: "#22d3ee" },
        { scene_id: "s2", name: "Scene B", color: "#f59e0b" }
      ],
      clips_by_scene: {
        "Scene A": [
          { file_id: "vid1", filename: "clip1.mp4", media_type: "video", duration_sec: 2.5, media_url: "http://127.0.0.1/media/c1.mp4?t=x", preview_muted: false, thumb: "data:image/jpeg;base64,AA==" },
          { file_id: "img1", filename: "still1.png", media_type: "image", duration_sec: 0, media_url: "http://127.0.0.1/media/s1.png?t=x", preview_muted: false, thumb: "data:image/jpeg;base64,BB==" }
        ],
        "Scene B": [
          { file_id: "vid2", filename: "clip2.mp4", media_type: "video", duration_sec: 3.0, media_url: "http://127.0.0.1/media/c2.mp4?t=x", preview_muted: true, thumb: "" }
        ],
        "": []
      }
    }
  }
});

if (rootEl.innerHTML.includes("Studio-component kon niet laden")) {
  throw new Error("Render threw inside component: " + rootEl.innerHTML);
}
const pills = rootEl.querySelectorAll(".nle-pill");
const rows = rootEl.querySelectorAll(".scene-row");
const tiles = rootEl.querySelectorAll(".clip-tile");
const tlBlocks = rootEl.querySelectorAll(".nle-tl-block");
if (pills.length < 2 || rows.length < 2 || tiles.length !== 3 || tlBlocks.length !== 2) {
  throw new Error(`Unexpected NLE DOM counts: pills=${pills.length} rows=${rows.length} tiles=${tiles.length} tl=${tlBlocks.length}`);
}

const buttons = rootEl.querySelectorAll("button");
const vfBtn = buttons.find(b => b.textContent.includes("Video's eerst"));
const allBtn = buttons.find(b => b.textContent.includes("Alle scènes"));
if (!vfBtn || !allBtn) throw new Error("Missing NLE toolbar buttons");
vfBtn.click();
allBtn.click();
console.log("NLE_JS_SMOKE_OK");
"""
            proc = subprocess.run(
                [node_bin, "-e", node_smoke, str(html_path)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, msg=f"Node stderr={proc.stderr}\nstdout={proc.stdout}")
            self.assertIn("NLE_JS_SMOKE_OK", proc.stdout)

        # Backup recovery test (zero-data-loss restoration from _catalog/_backups)
        conn = db.get_conn()
        scenes_before = db.list_scenes(conn)
        self.assertGreaterEqual(len(scenes_before), 2)
        assets_before = db.fetch_assets(conn)
        target = next(a for a in assets_before if (a.get("scene_label") or "").strip())
        target_label = target["scene_label"]

        cat_dir = self.config.CATALOG_DIR
        bak_dir = cat_dir / "_backups" / "20261211_testbak"
        bak_dir.mkdir(parents=True, exist_ok=True)
        db.sync_scenes_json(conn)
        shutil.copyfile(self.config.SCENES_JSON_PATH, bak_dir / "scenes.json.bak")
        shutil.copyfile(self.config.DB_PATH, bak_dir / "catalog.db.bak")

        # Simulate emptied scenes + unassigned asset + wiped scenes.json
        conn.execute("DELETE FROM scenes")
        conn.execute("UPDATE media_assets SET scene_label = '' WHERE file_id = ?", (target["file_id"],))
        conn.commit()
        self.config.SCENES_JSON_PATH.write_text("[]", encoding="utf-8")

        insp = db.inspect_backup_scenes(conn, catalog_dir=cat_dir)
        self.assertTrue(insp["has_recoverable"])
        self.assertGreaterEqual(insp["recoverable_scenes"], len(scenes_before))
        self.assertGreaterEqual(insp["recoverable_assignments"], 1)

        rec = db.restore_scenes_from_backups(conn, catalog_dir=cat_dir)
        self.assertGreaterEqual(rec["restored_scenes"], len(scenes_before))
        self.assertGreaterEqual(rec["restored_assignments"], 1)

        restored_row = conn.execute(
            "SELECT scene_label FROM media_assets WHERE file_id = ?", (target["file_id"],)
        ).fetchone()
        self.assertEqual(restored_row[0], target_label)
        conn.close()

    def test_22_cloud_sync_subprocess_xssi_and_launcher_restart(self) -> None:
        """Verify XSSI/batchexecute JSON unwrapping, sentinel CLI output parsing, visible Cloud Sync UI, and port cleanup."""
        import cloud_sync

        xssi_raw = ")]}'\n\n" + json.dumps(
            {
                "generations": [
                    {
                        "generationId": "flow_xssi_99",
                        "prompt": "Ocean bioluminescence drone shot",
                        "videoUrl": "https://cdn.example.com/xssi_flow.mp4",
                    }
                ]
            }
        )
        parsed_xssi = cloud_sync._parse_json_response_text(xssi_raw)
        flow_extracted = cloud_sync.extract_flow_assets_from_payloads(parsed_xssi)
        self.assertEqual(len(flow_extracted), 1)
        self.assertEqual(flow_extracted[0]["prompt"], "Ocean bioluminescence drone shot")

        inner_payload = json.dumps(
            {
                "generations": [
                    {
                        "generationId": "batch_flow_77",
                        "prompt": "Emerald forest canopy",
                        "videoUrl": "https://cdn.example.com/batch_flow.mp4",
                    }
                ]
            }
        )
        batchexec_raw = ")]}'\n\n512\n" + json.dumps([["wrb.fr", "abc", inner_payload]])
        parsed_batch = cloud_sync._parse_json_response_text(batchexec_raw)
        batch_extracted = cloud_sync.extract_flow_assets_from_payloads(parsed_batch)
        self.assertEqual(len(batch_extracted), 1)
        self.assertEqual(batch_extracted[0]["prompt"], "Emerald forest canopy")

        noisy_stdout = (
            "[chromium] launching profile\n"
            + cloud_sync._JSON_SENTINEL
            + '{"status":"ok","imported":3,"found_remote":5}\n'
        )
        parsed_sub = cloud_sync._parse_subprocess_json_output(noisy_stdout, "")
        self.assertIsNotNone(parsed_sub)
        self.assertEqual(parsed_sub["imported"], 3)

        cmd_txt = (PROJECT_ROOT / "Open_Video-Vault.command").read_text(encoding="utf-8")
        inst_txt = (PROJECT_ROOT / "install_to_mac_vault.sh").read_text(encoding="utf-8")
        self.assertIn("lsof -ti", cmd_txt)
        self.assertIn("studio_ui.py", cmd_txt)
        self.assertIn("/opt/homebrew/opt/node", cmd_txt)
        self.assertIn("lsof -ti", inst_txt)
        self.assertIn("studio_ui.py", inst_txt)
        self.assertIn("$CATALOG_DIR/ui", inst_txt)
        self.assertIn("brew install node", inst_txt)

        ui_txt = _read_all_ui_sources()
        self.assertIn("_cloud_sync_feedback", ui_txt)
        self.assertNotIn('with st.expander("☁️ Auto-Sync (Kling & Google Flow)", expanded=False):', ui_txt)
        self.assertIn("npx hyperframes preview", ui_txt)
        self.assertNotIn("@heygen/hyperframes@latest studio", ui_txt)

        import hyperframes_bridge
        from unittest import mock

        rt = hyperframes_bridge.detect_hyperframes_runtime()
        self.assertIn("hyperframes_bin", rt)
        self.assertTrue(rt["ready"])
        self.assertGreaterEqual(rt["node_major"], 22)
        env = hyperframes_bridge._build_runtime_env(rt)
        self.assertIn(str(Path(rt["node_bin"]).parent), env["PATH"].split(os.pathsep))

        fake_rt = {
            "ready": True,
            "node_bin": "/opt/homebrew/opt/node@22/bin/node",
            "node_version": "v22.23.5",
            "node_major": 22,
            "npx_bin": "/opt/homebrew/opt/node@22/bin/npx",
            "hyperframes_bin": "",
            "ffmpeg_bin": "/opt/homebrew/bin/ffmpeg",
        }
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            tmp_proj = Path(td) / "hf_cli_test"
            tmp_proj.mkdir(parents=True, exist_ok=True)
            tmp_out = Path(td) / "hf_out.mp4"

            def fake_render_run(cmd, **kwargs):
                Path(cmd[cmd.index("--output") + 1]).write_bytes(b"mp4bytes")
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch.object(hyperframes_bridge, "detect_hyperframes_runtime", return_value=fake_rt):
                with mock.patch.object(hyperframes_bridge.subprocess, "run", side_effect=fake_render_run) as m_run:
                    ok_def, _ = hyperframes_bridge.render_with_hyperframes_cli(tmp_proj, tmp_out, quality="looks")
                    self.assertTrue(ok_def)
                    called_cmd = m_run.call_args.args[0]
                    self.assertNotIn("--quality", called_cmd)
                    self.assertIn("/opt/homebrew/opt/node@22/bin", m_run.call_args.kwargs["env"]["PATH"])

                    ok_std, _ = hyperframes_bridge.render_with_hyperframes_cli(tmp_proj, tmp_out, quality="standard")
                    self.assertTrue(ok_std)
                    self.assertIn("--quality", m_run.call_args.args[0])
                    self.assertIn("standard", m_run.call_args.args[0])

                # Also verify launch_hyperframes_studio detached Popen fallback when --background is unsupported
                bg_proc = mock.MagicMock()
                bg_proc.poll.return_value = None
                with mock.patch.object(
                    hyperframes_bridge.subprocess,
                    "run",
                    return_value=mock.MagicMock(returncode=2, stdout="", stderr="unknown option '--background'"),
                ):
                    with mock.patch.object(hyperframes_bridge.subprocess, "Popen", return_value=bg_proc) as m_popen:
                        ok_launch, launch_url = hyperframes_bridge.launch_hyperframes_studio(tmp_proj, port=3199)
                        self.assertTrue(ok_launch)
                        self.assertIn("http://localhost:3199/", launch_url)
                        self.assertTrue(m_popen.called)
                        self.assertNotIn("--background", m_popen.call_args.args[0])

    def test_23_cloud_sync_system_chrome_login_and_isolation(self) -> None:
        """Verify genuine Chrome 1-time login lifecycle, Chrome/Chromium profile isolation, needs_login fix, and zero stealth hacks."""
        import tempfile
        from unittest import mock
        import cloud_sync

        cs_txt = (PROJECT_ROOT / "cloud_sync.py").read_text(encoding="utf-8")
        for forbidden_hack in ("AutomationControlled", "ignore_default_args", "playwright_stealth", "navigator.webdriver"):
            self.assertNotIn(forbidden_hack, cs_txt)

        ui_txt = _read_all_ui_sources()
        for req_sym in ("start_chrome_login", "finish_chrome_login", "get_pending_chrome_login"):
            self.assertIn(req_sym, ui_txt)

        with tempfile.TemporaryDirectory() as td:
            v_dir = Path(td)
            # Failed login state (needs_login=True) MUST return False even if Default/ dir exists
            (cloud_sync._profile_dir("kling", vault_dir=v_dir) / "Default").mkdir(parents=True, exist_ok=True)
            cloud_sync.save_sync_state(
                {"platforms": {"kling": {"connected": False, "needs_login": True}}},
                vault_dir=v_dir,
            )
            self.assertFalse(cloud_sync.is_platform_connected("kling", vault_dir=v_dir))

            fake_chrome = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            fake_proc = mock.MagicMock()
            fake_proc.pid = 999999

            with mock.patch.object(cloud_sync, "find_system_chrome", return_value=fake_chrome):
                with mock.patch.object(cloud_sync.subprocess, "Popen", return_value=fake_proc) as m_popen:
                    sres = cloud_sync.start_chrome_login("kling", vault_dir=v_dir)

            self.assertTrue(sres["started"])
            self.assertEqual(sres["pid"], 999999)
            self.assertEqual(sres["browser_channel"], "chrome")
            popen_args = m_popen.call_args.args[0]
            self.assertEqual(popen_args[0], fake_chrome)
            expected_prof = cloud_sync._profile_dir("kling", vault_dir=v_dir, channel="chrome")
            self.assertNotEqual(str(expected_prof), str(cloud_sync._profile_dir("kling", vault_dir=v_dir)))
            self.assertIn(f"--user-data-dir={expected_prof}", popen_args)
            self.assertFalse(any("enable-automation" in str(a) or "webdriver" in str(a) for a in popen_args))

            pending = cloud_sync.get_pending_chrome_login("kling", vault_dir=v_dir)
            self.assertIsNotNone(pending)
            self.assertEqual(pending["pid"], 999999)

            cookies_file = expected_prof / "Default" / "Network" / "Cookies"
            cookies_file.parent.mkdir(parents=True, exist_ok=True)
            cookies_file.write_bytes(b"SQLite format 3\x00dummy")

            with mock.patch.object(cloud_sync, "_terminate_pid_gracefully") as m_term:
                fres = cloud_sync.finish_chrome_login("kling", vault_dir=v_dir)

            m_term.assert_called_once()
            self.assertTrue(fres["connected"])
            self.assertEqual(fres["browser_channel"], "chrome")
            self.assertIsNone(cloud_sync.get_pending_chrome_login("kling", vault_dir=v_dir))
            self.assertTrue(cloud_sync.is_platform_connected("kling", vault_dir=v_dir))
            self.assertEqual(cloud_sync._platform_channel("kling", vault_dir=v_dir), "chrome")

    def test_24_audio_32bit_float_24bit_wav_ffmpeg_and_venv_launcher(self) -> None:
        """Verify 24-bit PCM, 32-bit IEEE float, WAVE_FORMAT_EXTENSIBLE WAV, soundfile, PyAV, ffmpeg fallback, and .venv Desktop launcher."""
        import array
        import math
        import struct
        import wave
        from unittest import mock
        import audio_analyzer

        def _pack_wav_with_chunks(path: Path, fmt_tag: int, sr: int, n_ch: int, bits: int, payload: bytes, extensible: bool = False) -> None:
            junk_body = b"JUNK5"  # odd length (5 bytes) tests RIFF word-alignment padding
            byte_rate = sr * n_ch * (bits // 8)
            block_align = n_ch * (bits // 8)
            if extensible:
                guid_tail = b"\x00\x00\x00\x00\x10\x00\x80\x00\x00\xaa\x00\x38\x9b\x71"
                fmt_body = struct.pack(
                    "<HHIIHHHHIH",
                    0xFFFE,
                    n_ch,
                    sr,
                    byte_rate,
                    block_align,
                    bits,
                    22,
                    bits,
                    3 if n_ch == 2 else 4,
                    fmt_tag,
                ) + guid_tail
            else:
                fmt_body = struct.pack("<HHIIHH", fmt_tag, n_ch, sr, byte_rate, block_align, bits)

            chunks = (
                b"JUNK" + struct.pack("<I", len(junk_body)) + junk_body + (b"\x00" if len(junk_body) & 1 else b"")
                + b"fmt " + struct.pack("<I", len(fmt_body)) + fmt_body + (b"\x00" if len(fmt_body) & 1 else b"")
                + b"data" + struct.pack("<I", len(payload)) + payload + (b"\x00" if len(payload) & 1 else b"")
            )
            riff_hdr = b"RIFF" + struct.pack("<I", 4 + len(chunks)) + b"WAVE"
            path.write_bytes(riff_hdr + chunks)

        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            sr = 44100

            # 1. 32-bit IEEE float stereo WAV with 120 BPM kicks (6.0s)
            n_f32 = sr * 6
            f32_samples = array.array("f")
            beat_frames = int(0.5 * sr)
            for i in range(n_f32):
                pos = i % beat_frames
                env = math.exp(-pos / (0.045 * sr)) if pos < int(0.18 * sr) else 0.04
                val = env * (0.85 * math.sin(2.0 * math.pi * 65.0 * (i / sr)) + 0.25 * math.sin(2.0 * math.pi * 130.0 * (i / sr)))
                f32_samples.append(val)
                f32_samples.append(val * 0.9)
            wav_f32 = d / "host_of_the_night_f32.wav"
            _pack_wav_with_chunks(wav_f32, 3, sr, 2, 32, f32_samples.tobytes())

            # 2. 24-bit PCM stereo WAV (4.0s)
            n_24 = sr * 4
            buf24 = bytearray(n_24 * 2 * 3)
            for i in range(n_24):
                s = int(max(-1.0, min(1.0, 0.55 * math.sin(2.0 * math.pi * 110.0 * (i / sr)))) * 8388607)
                raw_s = s.to_bytes(3, "little", signed=True)
                off = i * 6
                buf24[off : off + 3] = raw_s
                buf24[off + 3 : off + 6] = raw_s
            wav_24 = d / "track_24bit.wav"
            _pack_wav_with_chunks(wav_24, 1, sr, 2, 24, bytes(buf24))

            # 3. WAVE_FORMAT_EXTENSIBLE 32-bit float WAV (3.0s)
            wav_ext = d / "track_ext_f32.wav"
            _pack_wav_with_chunks(wav_ext, 3, sr, 2, 32, f32_samples[: sr * 3 * 2].tobytes(), extensible=True)

            # A. Pure-Python stdlib path (HAS_LIBROSA=False, HAS_SOUNDFILE=False, HAS_PYAV=False)
            with mock.patch.multiple(audio_analyzer, HAS_LIBROSA=False, HAS_SOUNDFILE=False, HAS_PYAV=False):
                res_f32 = audio_analyzer.analyze_music_track(wav_f32)
                self.assertAlmostEqual(res_f32["duration_sec"], 6.0, delta=0.1)
                self.assertAlmostEqual(res_f32["bpm"], 120.0, delta=6.0)
                self.assertGreater(len(res_f32["energy_curve"]), 5)
                self.assertGreaterEqual(len(res_f32["sections"]), 3)

                res_24 = audio_analyzer.analyze_music_track(wav_24)
                self.assertAlmostEqual(res_24["duration_sec"], 4.0, delta=0.1)
                self.assertGreater(len(res_24["energy_curve"]), 4)

                res_ext = audio_analyzer.analyze_music_track(wav_ext)
                self.assertAlmostEqual(res_ext["duration_sec"], 3.0, delta=0.1)

            # B. PyAV path on 32-bit float WAV when stdlib WAV decoder is bypassed
            with mock.patch.multiple(audio_analyzer, HAS_LIBROSA=False, HAS_SOUNDFILE=False):
                with mock.patch.object(audio_analyzer, "_decode_wav_stdlib", return_value=None):
                    res_av = audio_analyzer.analyze_music_track(wav_f32)
                    self.assertAlmostEqual(res_av["duration_sec"], 6.0, delta=0.15)

            # C. Universal ffmpeg fallback when all Python decoders are unavailable/fail
            def fake_ffmpeg_run(cmd, **kwargs):
                out_wav = Path(cmd[-1])
                mono_pcm = array.array("h", (int(12000 * math.sin(2.0 * math.pi * 100.0 * (i / 11025))) for i in range(11025 * 3)))
                with wave.open(str(out_wav), "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(11025)
                    wf.writeframes(mono_pcm.tobytes())
                return mock.MagicMock(returncode=0, stdout="", stderr="")

            with mock.patch.multiple(audio_analyzer, HAS_LIBROSA=False, HAS_SOUNDFILE=False, HAS_PYAV=False):
                with mock.patch.object(audio_analyzer, "_decode_wav_stdlib", return_value=None):
                    with mock.patch.object(audio_analyzer, "_find_ffmpeg", return_value="/opt/homebrew/bin/ffmpeg"):
                        with mock.patch.object(audio_analyzer.subprocess, "run", side_effect=fake_ffmpeg_run) as m_ff:
                            res_ff = audio_analyzer.analyze_music_track(wav_f32)
                            self.assertAlmostEqual(res_ff["duration_sec"], 3.0, delta=0.1)
                            ff_cmd = m_ff.call_args.args[0]
                            self.assertIn("pcm_s16le", ff_cmd)
                            self.assertIn("-ac", ff_cmd)
                            self.assertIn("1", ff_cmd)

            # D. Optional soundfile path
            fake_sf = mock.MagicMock()
            fake_sf.read.return_value = ([[0.25, -0.25] for _ in range(11025 * 2)], 11025)
            with mock.patch.multiple(audio_analyzer, HAS_LIBROSA=False, HAS_SOUNDFILE=True, sf=fake_sf):
                res_sf = audio_analyzer.analyze_music_track(wav_f32)
                self.assertAlmostEqual(res_sf["duration_sec"], 2.0, delta=0.1)
                fake_sf.read.assert_called_once()

        # E. Verify Mac installer & Desktop launcher enforce .venv/bin/python + Desktop Open_Video_Vault.command
        inst_txt = (PROJECT_ROOT / "install_to_mac_vault.sh").read_text(encoding="utf-8")
        cmd_txt = (PROJECT_ROOT / "Open_Video-Vault.command").read_text(encoding="utf-8")
        self.assertIn('VENV_DIR="$CATALOG_DIR/.venv"', inst_txt)
        self.assertIn('VENV_PY="$VENV_DIR/bin/python"', inst_txt)
        self.assertIn("Open_Video_Vault.command", inst_txt)
        self.assertIn("soundfile", inst_txt)
        self.assertIn("librosa", inst_txt)
        self.assertIn('VENV_DIR="$CATALOG_DIR/.venv"', cmd_txt)
        self.assertIn('VENV_PY="$VENV_DIR/bin/python"', cmd_txt)
        self.assertIn("soundfile", cmd_txt)
        self.assertIn("librosa", cmd_txt)
        self.assertIn('"$VENV_PY" -m streamlit run', cmd_txt)

    def test_25_sorter_drop_indicator_notes_and_hyperframes_port_recovery(self) -> None:
        """Verify NLE sorter drop-indicator bar, 📝 Notitie drawer & header layout, and HyperFrames port 3173 recovery + clean lint markers."""
        from unittest import mock
        import hyperframes_bridge

        html_txt = (PROJECT_ROOT / "components" / "drag_sorter" / "index.html").read_text(encoding="utf-8")
        # 1. Explicit drop-indicator rules override NLE bin/timeline box-shadow resets
        for needle in (
            ".nle-bin-panel .clip-tile.drop-before",
            ".nle-bin-panel .clip-tile.drop-after",
            ".nle-tl-block.drop-before",
            ".nle-tl-block.drop-after",
            ".nle-scene-row.drop-scene-before",
            ".nle-scene-row.drop-scene-after",
            ".scene-right-wrap",
            "📝 Notitie",
        ):
            self.assertIn(needle, html_txt)

        # 2. In makeNleSceneRow, the scene notes drawer must be mounted directly after head (before clip grid)
        nle_fn_start = html_txt.index("function makeNleSceneRow(")
        nle_fn_end = html_txt.index("function renderNleStudio(", nle_fn_start)
        nle_fn = html_txt[nle_fn_start:nle_fn_end]
        self.assertLess(nle_fn.index("row.appendChild(drawer)"), nle_fn.index("row.appendChild(grid)"))

        # 3. HyperFrames export includes lint-clean attributes (data-no-timeline & data-hf-media-start-basis="local")
        with tempfile.TemporaryDirectory() as td:
            v_dir = Path(td) / "vault"
            (v_dir / "03_video_clips").mkdir(parents=True, exist_ok=True)
            (v_dir / "03_video_clips" / "c1.mp4").write_bytes(b"mp4")
            (v_dir / "03_video_clips" / "c2.mp4").write_bytes(b"mp4")
            out_dir = Path(td) / "hf_proj"
            res = hyperframes_bridge.export_hyperframes_project(
                [
                    {"file_id": "c1", "filename": "c1.mp4", "rel_path": "03_video_clips/c1.mp4", "media_type": "video", "duration_sec": 2.0, "scene_label": "Intro"},
                    {"file_id": "c2", "filename": "c2.mp4", "rel_path": "03_video_clips/c2.mp4", "media_type": "video", "duration_sec": 2.0, "scene_label": "Intro"},
                ],
                out_dir,
                vault_dir=v_dir,
                scenes=[{"scene_id": "s1", "name": "Intro", "color": "#22d3ee"}],
                project_name="port_test",
            )
            idx_html = Path(res["index_html"]).read_text(encoding="utf-8")
            comp_html = Path(res["compositions"][0]).read_text(encoding="utf-8")
            self.assertIn("data-no-timeline", idx_html)
            self.assertIn('data-hf-media-start-basis="local"', comp_html)

            # 4. Port 3173 busy -> stop stale hyperframes or fall back to free port cleanly
            fake_rt = {
                "ready": True,
                "node_bin": "/opt/homebrew/bin/node",
                "node_version": "v22.23.5",
                "node_major": 22,
                "npx_bin": "/opt/homebrew/bin/npx",
                "hyperframes_bin": "/opt/homebrew/bin/hyperframes",
                "ffmpeg_bin": "/opt/homebrew/bin/ffmpeg",
            }
            with mock.patch.object(hyperframes_bridge, "detect_hyperframes_runtime", return_value=fake_rt):
                # Case A: Port 3173 occupied by non-hyperframes process -> falls back to free port 3178
                with mock.patch.object(hyperframes_bridge, "_is_local_port_open", return_value=True):
                    with mock.patch.object(hyperframes_bridge, "_stop_stale_hyperframes_on_port", return_value=False) as m_stop:
                        with mock.patch.object(hyperframes_bridge, "_find_free_port", return_value=3178):
                            with mock.patch.object(
                                hyperframes_bridge.subprocess,
                                "run",
                                return_value=mock.MagicMock(returncode=0, stdout="http://localhost:3178/#project/hf_proj", stderr=""),
                            ) as m_run:
                                ok, url = hyperframes_bridge.launch_hyperframes_studio(out_dir, port=3173)
                                self.assertTrue(ok)
                                self.assertIn("3178", url)
                                m_stop.assert_called_once_with(3173)
                                self.assertIn("3178", m_run.call_args.args[0])

                # Case B: EADDRINUSE returned on first try -> retries on free port 3179
                with mock.patch.object(hyperframes_bridge, "_is_local_port_open", return_value=False):
                    with mock.patch.object(hyperframes_bridge, "_find_free_port", return_value=3179):
                        with mock.patch.object(
                            hyperframes_bridge.subprocess,
                            "run",
                            side_effect=[
                                mock.MagicMock(returncode=1, stdout="", stderr="Error: listen EADDRINUSE: address already in use :::3173"),
                                mock.MagicMock(returncode=0, stdout="http://localhost:3179/#project/hf_proj", stderr=""),
                            ],
                        ) as m_run2:
                            ok2, url2 = hyperframes_bridge.launch_hyperframes_studio(out_dir, port=3173)
                            self.assertTrue(ok2)
                            self.assertIn("3179", url2)
                            self.assertEqual(m_run2.call_count, 2)

    def test_26_header_clearance_timeline_audio_and_strobe_stills(self) -> None:
        """Verify top-nav header clearance CSS, non-overlapping NLE chart, synced audio playbar, and default-ON Strobe using all project stills."""
        import audio_analyzer
        import db
        import edit_engine
        import ui_theme
        from ui import tab_director

        # 1. Header clearance CSS keeps top navigation buttons clear below [data-testid="stHeader"]
        css = ui_theme.OBSIDIAN_AURORA_CSS
        self.assertIn('header[data-testid="stHeader"]', css)
        self.assertIn('[data-testid="stMainBlockContainer"]', css)
        self.assertIn("padding-top: 3.6rem !important;", css)

        # 2. Strobe toggle defaults ON in EditSettings, all presets, and ui/tab_director.py
        self.assertTrue(edit_engine.EditSettings().enable_v3_flashes)
        for p_key in edit_engine.PRESETS:
            self.assertTrue(edit_engine.settings_from_preset(p_key).enable_v3_flashes, f"Preset {p_key} should default strobe ON")

        dir_src = (PROJECT_ROOT / "ui" / "tab_director.py").read_text(encoding="utf-8")
        self.assertIn('st_col1.toggle(', dir_src)
        self.assertIn('s_dict.get("enable_v3_flashes", True)', dir_src)
        self.assertIn('config={"displayModeBar": False}', dir_src)
        self.assertIn('st.audio(str(audio_abs), start_time=audio_start, end_time=audio_end, autoplay=autoplay)', dir_src)
        self.assertIn('highlight_range=(work_s, work_e)', dir_src)

        # 3. Strobe ON uses ALL project stills even when clip source is video-only single scene, and raises stills_pct > 0
        conn = db.get_conn()
        all_assets = db.fetch_assets(conn)
        conn.close()
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])

        video_only_scene = [a for a in all_assets if a.get("media_type") != "image"]
        project_stills = [a for a in all_assets if a.get("media_type") == "image"]
        self.assertGreater(len(video_only_scene), 0)
        self.assertGreater(len(project_stills), 0)

        s_on = edit_engine.settings_from_preset("alchemist_auto")
        self.assertTrue(s_on.enable_v3_flashes)
        tl_on = edit_engine.generate_timeline(
            video_only_scene,
            beat_trk,
            s_on,
            project_stills=project_stills,
        )
        self.assertGreater(len(tl_on["v3_flashes"]), 0)
        still_ids = {a["file_id"] for a in project_stills}
        self.assertTrue(all(vf["file_id"] in still_ids for vf in tl_on["v3_flashes"]))
        self.assertTrue(all(vf["media_type"] == "image" for vf in tl_on["v3_flashes"]))
        self.assertGreater(tl_on["summary"]["stills_pct"], 0.0)

        # 4. Strobe OFF produces zero strobe flashes and keeps stills_pct at 0.0% when stills_ratio_target=0
        s_off = edit_engine.settings_from_preset("alchemist_auto")
        s_off.enable_v3_flashes = False
        tl_off = edit_engine.generate_timeline(
            video_only_scene,
            beat_trk,
            s_off,
            project_stills=project_stills,
        )
        self.assertEqual(tl_off["v3_flashes"], [])
        self.assertEqual(tl_off["summary"]["stills_pct"], 0.0)

        # 5. plot_nle_timeline renders non-overlapping legend below chart, clear track separation, Muziek line, and highlight zone
        fig = tab_director.plot_nle_timeline(
            tl_on,
            beat_trk,
            highlight_range=(2.0, 6.0),
            highlight_label="🎯 2. Drop (2.0–6.0s)",
        )
        self.assertIsNotNone(fig)
        self.assertGreaterEqual(int(fig.layout.height), 400)
        self.assertEqual(fig.layout.legend.orientation, "h")
        self.assertLess(float(fig.layout.legend.y), 0.0)
        self.assertEqual(list(fig.layout.yaxis.ticktext), ["V2 Runner-Up", "V1 Montage", "V3 Flashes", "Muziek"])
        trace_names = [tr.name for tr in fig.data if getattr(tr, "name", None)]
        self.assertIn("Muziek Energie", trace_names)
        self.assertIn("V3 Beat Flashes", trace_names)
        music_trace = next(tr for tr in fig.data if getattr(tr, "name", None) == "Muziek Energie")
        self.assertEqual(music_trace.fill, "tonexty")
        self.assertTrue(all(float(y) >= 4.85 for y in music_trace.y))
        vrect_shapes = [
            sh for sh in fig.layout.shapes
            if getattr(sh, "x0", None) == 2.0 and getattr(sh, "x1", None) == 6.0
        ]
        self.assertGreaterEqual(len(vrect_shapes), 1)

    def test_27_director_scene_scoped_stills_mute_and_tooltips(self) -> None:
        """Verify scene-scoped stills (no cross-scene leaks), consistent mute filtering for montage+Strobe, and help tooltips on all director controls."""
        import audio_analyzer
        import copy
        import db
        import edit_engine

        # 1. Verify every interactive widget in ui/tab_director.py has a non-empty help tooltip & 3 clear blocks exist
        dir_src = (PROJECT_ROOT / "ui" / "tab_director.py").read_text(encoding="utf-8")
        for block_title in ("1. Bron & Filter", "2. Stijl, Strobe & Stills", "3. Tijdlijn & Preview"):
            self.assertIn(block_title, dir_src)
        self.assertIn("Ook stills uit andere scènes gebruiken", dir_src)
        self.assertIn("bevat **0 eigen actieve stills**", dir_src)

        tree = ast.parse(dir_src)
        widget_methods = {"selectbox", "slider", "toggle", "checkbox", "radio", "number_input", "text_input", "button"}
        missing_help: list[str] = []
        widget_count = 0
        for node in ast.walk(tree):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in widget_methods:
                widget_count += 1
                has_help = any(kw.arg == "help" for kw in node.keywords)
                if not has_help:
                    missing_help.append(f"L{node.lineno}:{node.func.attr}")
        self.assertGreaterEqual(widget_count, 20)
        self.assertEqual(missing_help, [], f"Director widgets missing help tooltip: {missing_help}")

        # 2. Build a 2-scene test set: 'forrestlanding' (with 1 active still + 1 muted still) & 'other_scene' (with active still)
        conn = db.get_conn()
        base_assets = db.fetch_assets(conn)
        conn.close()
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])

        vids = [copy.deepcopy(a) for a in base_assets if a.get("media_type") != "image"]
        imgs = [copy.deepcopy(a) for a in base_assets if a.get("media_type") == "image"]
        self.assertGreaterEqual(len(vids), 2)
        self.assertGreaterEqual(len(imgs), 2)

        # Assign scene labels and mute flags
        for v in vids:
            v["scene_label"] = "forrestlanding"
            v["preview_muted"] = 0
        v_muted = copy.deepcopy(vids[0])
        v_muted["file_id"] = "vid_forrest_muted"
        v_muted["filename"] = "forrest_muted.mp4"
        v_muted["preview_muted"] = 1

        still_forrest_active = copy.deepcopy(imgs[0])
        still_forrest_active["file_id"] = "still_forrest_ok"
        still_forrest_active["filename"] = "forrest_still_ok.png"
        still_forrest_active["scene_label"] = "forrestlanding"
        still_forrest_active["preview_muted"] = 0

        still_forrest_muted = copy.deepcopy(imgs[1])
        still_forrest_muted["file_id"] = "still_forrest_muted"
        still_forrest_muted["filename"] = "forrest_still_muted.png"
        still_forrest_muted["scene_label"] = "forrestlanding"
        still_forrest_muted["preview_muted"] = 1

        still_other_scene = copy.deepcopy(imgs[0])
        still_other_scene["file_id"] = "still_other_scene"
        still_other_scene["filename"] = "neon_city_still.png"
        still_other_scene["scene_label"] = "neon_city"
        still_other_scene["preview_muted"] = 0

        still_other_muted = copy.deepcopy(imgs[1])
        still_other_muted["file_id"] = "still_other_muted"
        still_other_muted["filename"] = "neon_city_muted.png"
        still_other_muted["scene_label"] = "neon_city"
        still_other_muted["is_muted"] = True

        all_two_scenes = vids + [v_muted, still_forrest_active, still_forrest_muted, still_other_scene, still_other_muted]
        forrest_scoped = [a for a in all_two_scenes if a.get("scene_label") == "forrestlanding"]

        # Case A: Single scene 'forrestlanding' + exclude_muted=True + allow_cross_scene_stills=False
        pools_a = edit_engine.select_director_pools(
            scoped_assets=forrest_scoped,
            all_assets=all_two_scenes,
            scope_mode="scene",
            exclude_muted=True,
            allow_cross_scene_stills=False,
        )
        self.assertEqual([a["file_id"] for a in pools_a["strobe_stills"]], ["still_forrest_ok"])
        self.assertNotIn("vid_forrest_muted", [a["file_id"] for a in pools_a["active_pool"]])
        self.assertNotIn("still_forrest_muted", [a["file_id"] for a in pools_a["active_pool"]])

        s_mix = edit_engine.settings_from_preset("alchemist_auto")
        s_mix.stills_ratio_target = 50
        s_mix.enable_v3_flashes = True
        tl_a = edit_engine.generate_timeline(
            pools_a["active_pool"],
            beat_trk,
            s_mix,
            project_stills=pools_a["strobe_stills"],
            exclude_muted=True,
        )
        self.assertGreater(len(tl_a["v3_flashes"]), 0)
        self.assertTrue(all(vf["file_id"] == "still_forrest_ok" for vf in tl_a["v3_flashes"]))
        used_all_a = {sl["v1_file_id"] for sl in tl_a["slots"]} | {vf["file_id"] for vf in tl_a["v3_flashes"]}
        self.assertNotIn("still_other_scene", used_all_a)
        self.assertNotIn("still_forrest_muted", used_all_a)
        self.assertNotIn("vid_forrest_muted", used_all_a)

        # Case B: Single scene with 0 active own stills -> NO random cross-scene stills used
        forrest_no_active_stills = vids + [still_forrest_muted]
        pools_b = edit_engine.select_director_pools(
            scoped_assets=forrest_no_active_stills,
            all_assets=vids + [still_forrest_muted, still_other_scene],
            scope_mode="scene",
            exclude_muted=True,
            allow_cross_scene_stills=False,
        )
        self.assertEqual(pools_b["strobe_stills"], [])
        tl_b = edit_engine.generate_timeline(
            pools_b["active_pool"],
            beat_trk,
            edit_engine.settings_from_preset("alchemist_auto"),
            project_stills=pools_b["strobe_stills"],
            exclude_muted=True,
        )
        self.assertEqual(tl_b["v3_flashes"], [])
        self.assertEqual(tl_b["summary"]["stills_pct"], 0.0)

        # Case C: Explicit opt-in allow_cross_scene_stills=True includes non-muted other-scene stills but STILL excludes muted stills
        pools_c = edit_engine.select_director_pools(
            scoped_assets=forrest_scoped,
            all_assets=all_two_scenes,
            scope_mode="scene",
            exclude_muted=True,
            allow_cross_scene_stills=True,
        )
        strobe_ids_c = {a["file_id"] for a in pools_c["strobe_stills"]}
        self.assertEqual(strobe_ids_c, {"still_forrest_ok", "still_other_scene"})

    def test_28_audio_range_trimming_fair_variety_and_stale_preview(self) -> None:
        """Verify active audio range trimming across engine+FCPXML, fair least-used variety without repetition, single Preview button, autoplay, and stale preview detection."""
        import collections
        import copy
        import xml.etree.ElementTree as ET
        import audio_analyzer
        import db
        import edit_engine
        from exporters import export_fcpxml
        from ui import tab_director

        conn = db.get_conn()
        base_assets = db.fetch_assets(conn)
        conn.close()
        beat_trk = audio_analyzer.analyze_music_track(self.paths["beat_wav"])

        # 1. Audio range trimming [3.0, 7.5] excludes silent intro/outro from timeline AND rebases FCPXML audio start
        s_trim = edit_engine.settings_from_preset("alchemist_auto")
        s_trim.enable_v3_flashes = True
        tl_trim = edit_engine.generate_timeline(
            base_assets,
            beat_trk,
            s_trim,
            audio_start_sec=3.0,
            audio_end_sec=7.5,
        )
        self.assertGreaterEqual(tl_trim["audio_start_sec"], 2.95)
        self.assertLessEqual(tl_trim["audio_end_sec"], 7.55)
        self.assertAlmostEqual(tl_trim["duration_sec"], tl_trim["audio_end_sec"] - tl_trim["audio_start_sec"], delta=0.15)
        self.assertLess(tl_trim["duration_sec"], float(beat_trk["duration_sec"]) - 2.0)
        for sl in tl_trim["slots"]:
            self.assertGreaterEqual(float(sl["start_sec"]), 2.95)
            self.assertLessEqual(float(sl["end_sec"]), 7.55)
        for vf in tl_trim["v3_flashes"]:
            self.assertGreaterEqual(float(vf["start_sec"]), 2.95)
            self.assertLessEqual(float(vf["start_sec"]), 7.55)

        xml_path = self.vault_dir / "_catalog" / "exports" / "test_trimmed_range.fcpxml"
        export_fcpxml(
            timeline=tl_trim,
            track=beat_trk,
            assets_by_id={a["file_id"]: a for a in base_assets},
            output_path=xml_path,
            project_name="Trimmed_Test",
            format_key="yt_4k_24",
            include_v2=True,
            include_v3=True,
            include_markers=True,
        )
        root = ET.fromstring(xml_path.read_text(encoding="utf-8"))
        spine = root.find(".//spine")
        self.assertIsNotNone(spine)
        first_clip = list(spine)[0]
        self.assertEqual(first_clip.get("offset"), "0s")
        music_clips = [el for el in first_clip.findall("asset-clip") if el.get("lane") == "-1"]
        self.assertEqual(len(music_clips), 1)
        self.assertNotEqual(music_clips[0].get("start"), "0s")

        # 2. Fair spread without small-group repetition across a large pool (8 videos + 12 stills)
        v_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") != "image"))
        i_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") == "image"))
        palette = ["#ef4444", "#f97316", "#eab308", "#22c55e", "#14b8a6", "#3b82f6", "#8b5cf6", "#ec4899"]

        large_pool: list[dict] = []
        for idx in range(8):
            v = copy.deepcopy(v_proto)
            v["file_id"] = f"fair_vid_{idx:02d}"
            v["filename"] = f"fair_vid_{idx:02d}.mp4"
            v["scene_label"] = "forrestlanding"
            v["energy_score"] = 9.0 if idx < 2 else 3.0  # Strongly skewed scores to prove fairness beats small-group lock-in
            v["rating"] = 5 if idx < 2 else 2
            v["dominant_color"] = palette[idx % len(palette)]
            v["preview_muted"] = 0
            large_pool.append(v)

        stills_12: list[dict] = []
        for idx in range(12):
            im = copy.deepcopy(i_proto)
            im["file_id"] = f"fair_still_{idx:02d}"
            im["filename"] = f"fair_still_{idx:02d}.png"
            im["scene_label"] = "forrestlanding"
            im["energy_score"] = 9.5 if idx < 2 else 2.5  # Skewed scores on purpose
            im["rating"] = 5 if idx < 2 else 2
            im["mood"] = "neon intense" if idx < 2 else "calm forest"
            im["dominant_color"] = palette[idx % len(palette)]
            im["preview_muted"] = 0
            stills_12.append(im)
            large_pool.append(im)

        # Synthetic 32s high-energy beat track (128 BPM) -> generates > 30 cuts & > 20 strobe flashes
        syn_beats = [round(i * (60.0 / 128.0), 4) for i in range(68)]
        syn_track = {
            "track_id": "syn_fair_32s",
            "filename": "syn_fair_32s.wav",
            "abs_path": str(self.paths["beat_wav"]),
            "duration_sec": 32.0,
            "bpm": 128.0,
            "is_beat_driven": True,
            "beats": syn_beats,
            "downbeats": syn_beats[::4],
            "phrases": [0.0, 8.0, 16.0, 24.0],
            "energy_curve": [{"t": float(t), "v": 8.2 if 4 <= t <= 28 else 5.5} for t in range(33)],
            "percussive_curve": [{"t": float(t), "v": 8.0} for t in range(33)],
            "harmonic_curve": [{"t": float(t), "v": 6.5} for t in range(33)],
            "sections": [
                {"name": "Intro", "start": 0.0, "end": 4.0},
                {"name": "Drop", "start": 4.0, "end": 28.0},
                {"name": "Outro", "start": 28.0, "end": 32.0},
            ],
        }

        s_fair = edit_engine.settings_from_preset("psychedelic_strobe")
        s_fair.stills_ratio_target = 100
        s_fair.enable_v3_flashes = True
        s_fair.unique_clips_only = False
        s_fair.repetition_cooldown = 4

        tl_fair = edit_engine.generate_timeline(
            large_pool,
            syn_track,
            s_fair,
            project_stills=stills_12,
            exclude_muted=True,
            audio_start_sec=4.0,
            audio_end_sec=28.0,
        )
        self.assertGreaterEqual(len(tl_fair["slots"]), 20)
        v1_ids = [sl["v1_file_id"] for sl in tl_fair["slots"]]
        # No immediate back-to-back repeats
        for prev_id, cur_id in zip(v1_ids, v1_ids[1:]):
            self.assertNotEqual(prev_id, cur_id)
        # Every single one of the 20 assets must appear before any repeats (max - min <= 1)
        v1_counts = collections.Counter(v1_ids)
        all_pool_ids = [a["file_id"] for a in large_pool]
        counts_per_asset = [v1_counts.get(fid, 0) for fid in all_pool_ids]
        self.assertGreaterEqual(min(counts_per_asset), 1, f"All 20 assets should be used at least once; counts={v1_counts}")
        self.assertLessEqual(max(counts_per_asset) - min(counts_per_asset), 1, f"Unfair V1 spread: {v1_counts}")

        # V3 flashes must also rotate fairly across ALL 12 stills (max - min <= 1)
        self.assertGreaterEqual(len(tl_fair["v3_flashes"]), 12)
        v3_ids = [vf["file_id"] for vf in tl_fair["v3_flashes"]]
        for prev_f, cur_f in zip(v3_ids, v3_ids[1:]):
            self.assertNotEqual(prev_f, cur_f)
        v3_counts = collections.Counter(v3_ids)
        v3_per_still = [v3_counts.get(im["file_id"], 0) for im in stills_12]
        self.assertGreaterEqual(min(v3_per_still), 1, f"All 12 stills should flash at least once; counts={v3_counts}")
        self.assertLessEqual(max(v3_per_still) - min(v3_per_still), 1, f"Unfair V3 spread: {v3_counts}")

        # A/B/C takes all respect the golden range [4.0, 20.0] and produce distinct cuts
        takes_abc = edit_engine.generate_abc_takes(
            large_pool,
            syn_track,
            s_fair,
            project_stills=stills_12,
            exclude_muted=True,
            audio_start_sec=4.0,
            audio_end_sec=20.0,
        )
        for tk_key, tk_tl in takes_abc.items():
            self.assertGreaterEqual(tk_tl["audio_start_sec"], 3.95, f"Take {tk_key} start out of range")
            self.assertLessEqual(tk_tl["audio_end_sec"], 20.05, f"Take {tk_key} end out of range")
        seq_a = [sl["v1_file_id"] for sl in takes_abc["A"]["slots"]]
        seq_b = [sl["v1_file_id"] for sl in takes_abc["B"]["slots"]]
        seq_c = [sl["v1_file_id"] for sl in takes_abc["C"]["slots"]]
        self.assertNotEqual(seq_a, seq_b)
        self.assertNotEqual(seq_a, seq_c)

        # 3. UI checks: interactive chart drag-select, golden highlight, SINGLE Preview render call, autoplay, and stale signature
        dir_src = (PROJECT_ROOT / "ui" / "tab_director.py").read_text(encoding="utf-8")
        # Exactly ONE call to render_timeline_preview( in ui/tab_director.py (consolidated single Preview button)
        self.assertEqual(dir_src.count("render_timeline_preview("), 1)
        self.assertIn("▶ Preview Renderen & Afspelen", dir_src)
        self.assertIn('on_select="rerun"', dir_src)
        self.assertIn("_dir_chart_ver", dir_src)
        self.assertIn("autoplay=autoplay", dir_src)
        self.assertIn("preview_video_sig", dir_src)

        # extract_chart_selection_range parses Plotly box & points events
        self.assertEqual(
            tab_director.extract_chart_selection_range({"selection": {"box": [{"x": [5.2, 18.7]}]}}, 32.0),
            (5.2, 18.7),
        )
        self.assertEqual(
            tab_director.extract_chart_selection_range({"selection": {"points": [{"x": 12.0}, {"x": 6.5}]}}, 32.0),
            (6.5, 12.0),
        )

        # Golden range & horizontal select dragmode on plot_nle_timeline
        fig = tab_director.plot_nle_timeline(
            tl_fair,
            syn_track,
            highlight_range=(4.0, 28.0),
            highlight_label="🟡 Drop (4.0–28.0s)",
        )
        self.assertEqual(fig.layout.dragmode, "select")
        self.assertEqual(fig.layout.selectdirection, "h")
        golden_shapes = [
            sh for sh in fig.layout.shapes
            if getattr(sh, "x0", None) == 4.0 and getattr(sh, "x1", None) == 28.0
            and "245, 158, 11" in str(getattr(sh, "fillcolor", ""))
        ]
        self.assertGreaterEqual(len(golden_shapes), 1)

        # Preview signature changes on range, setting, or take change
        sig1 = tab_director.compute_director_preview_signature(
            tl_fair, 4.0, 28.0, s_fair, "Scène: forrestlanding", True, False, "A"
        )
        sig2 = tab_director.compute_director_preview_signature(
            tl_fair, 6.0, 28.0, s_fair, "Scène: forrestlanding", True, False, "A"
        )
        sig3 = tab_director.compute_director_preview_signature(
            tl_fair, 4.0, 28.0, s_fair, "Scène: forrestlanding", True, False, "B"
        )
        self.assertNotEqual(sig1, sig2)
        self.assertNotEqual(sig1, sig3)

    def test_29_drop_climax_full_pool_spread_stills_and_inpoint_shift(self) -> None:
        """Verify 15 videos + 10 stills (incl. duration=0, energy=0) across 40+ Drop/Climax slots use >=20 unique sources, multiple stills, shifted repeat in_points, and inspector stats."""
        import collections
        import copy
        import db
        import edit_engine
        from ui import tab_director

        conn = db.get_conn()
        base_assets = db.fetch_assets(conn)
        conn.close()

        v_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") != "image"))
        i_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") == "image"))
        palette = ["#ef4444", "#f97316", "#eab308", "#22c55e", "#14b8a6", "#3b82f6", "#8b5cf6", "#ec4899"]

        pool: list[dict] = []
        # 15 videos: 3 high-energy "favorites" + 12 calm videos (must NOT thin down to just 3!)
        for idx in range(15):
            v = copy.deepcopy(v_proto)
            v["file_id"] = f"drop_vid_{idx:02d}"
            v["filename"] = f"drop_vid_{idx:02d}.mp4"
            v["media_type"] = "video"
            v["duration_sec"] = 5.0
            v["usable_start_sec"] = 0.0
            v["usable_end_sec"] = 5.0
            v["best_in_sec"] = 0.50 if idx % 2 == 0 else 4.25
            v["motion_energy"] = 9.5 if idx < 3 else 1.5
            v["auto_motion_energy"] = 9.5 if idx < 3 else 1.5
            v["rating"] = 5 if idx < 3 else 2
            v["dominant_color"] = palette[idx % len(palette)]
            v["preview_muted"] = 0
            pool.append(v)

        # 10 stills: half with duration=0/None and energy=0 (must NEVER be pre-filtered out)
        stills_10: list[dict] = []
        for idx in range(10):
            im = copy.deepcopy(i_proto)
            im["file_id"] = f"drop_still_{idx:02d}"
            im["filename"] = f"drop_still_{idx:02d}.png"
            im["media_type"] = "image"
            im["duration_sec"] = 0.0 if idx < 5 else None
            im["motion_energy"] = 0.0 if idx < 5 else 2.0
            im["auto_motion_energy"] = 0.0 if idx < 5 else 2.0
            im["energy"] = 0.0 if idx < 5 else 2.0
            im["energy_score"] = 0.0 if idx < 5 else 2.0
            im["rating"] = 2
            im["dominant_color"] = palette[idx % len(palette)]
            im["preview_muted"] = 0
            stills_10.append(im)
            pool.append(im)

        # Synthetic 110s track with a 51.67..103.33s Drop / Climax zone (128 BPM -> >40 slots)
        beat_sec = 60.0 / 128.0
        syn_beats = [round(i * beat_sec, 4) for i in range(int(110.0 / beat_sec) + 1)]
        drop_track = {
            "track_id": "syn_drop_climax_110s",
            "filename": "syn_drop_climax_110s.wav",
            "abs_path": str(self.paths["beat_wav"]),
            "duration_sec": 110.0,
            "bpm": 128.0,
            "is_beat_driven": True,
            "beats": syn_beats,
            "downbeats": syn_beats[::4],
            "phrases": [float(t) for t in range(0, 112, 8)],
            "energy_curve": [{"t": float(t), "v": 9.0 if 51.0 <= t <= 104.0 else 4.0} for t in range(111)],
            "percussive_curve": [{"t": float(t), "v": 8.8 if 51.0 <= t <= 104.0 else 3.5} for t in range(111)],
            "harmonic_curve": [{"t": float(t), "v": 7.0} for t in range(111)],
            "sections": [
                {"name": "Intro", "start": 0.0, "end": 51.67},
                {"name": "Drop / Climax", "start": 51.67, "end": 103.33},
                {"name": "Outro", "start": 103.33, "end": 110.0},
            ],
        }

        settings = edit_engine.settings_from_preset("beat_locked")
        settings.stills_ratio_target = 35
        settings.enable_v3_flashes = True
        settings.unique_clips_only = False
        settings.repetition_cooldown = 3  # Engine must still enforce min cooldown = max(3, min(10, len(pool)//2)) = 10

        tl = edit_engine.generate_timeline(
            pool,
            drop_track,
            settings,
            project_stills=stills_10,
            exclude_muted=True,
            audio_start_sec=51.67,
            audio_end_sec=103.33,
        )
        slots = tl["slots"]
        self.assertGreaterEqual(len(slots), 40, f"Expected >=40 Drop/Climax slots, got {len(slots)}")

        # 1. At least 20 unique sources (in fact all 25: 15 videos + 10 stills) must be used before any repeat
        v1_ids = [s["v1_file_id"] for s in slots]
        first_25 = v1_ids[:25]
        self.assertEqual(len(set(first_25)), 25, "All 25 allowed assets (15 videos + 10 stills) must appear 1x before any 2nd use")
        unique_v1_videos = {s["v1_file_id"] for s in slots if s["v1_media_type"] != "image"}
        unique_v1_stills = {s["v1_file_id"] for s in slots if s["v1_media_type"] == "image"}
        self.assertGreaterEqual(len(unique_v1_videos | unique_v1_stills), 20)
        self.assertGreaterEqual(len(unique_v1_stills), 5)
        # Verify zero-duration / zero-energy stills were NOT excluded
        self.assertTrue(any(f"drop_still_0{k}" in unique_v1_stills for k in range(5)))

        # 2. Effective recency cooldown of 10 must be respected across all slots
        last_seen: dict[str, int] = {}
        for idx, fid in enumerate(v1_ids):
            if fid in last_seen:
                self.assertGreaterEqual(
                    idx - last_seen[fid],
                    10,
                    f"Asset {fid} repeated after only {idx - last_seen[fid]} slots (expected >=10)",
                )
            last_seen[fid] = idx

        # 3. Repeated videos MUST shift their in_point instead of repeating the exact same 0.50s / 4.25s slice
        in_points_by_vid: dict[str, list[float]] = collections.defaultdict(list)
        for s in slots:
            if s["v1_media_type"] != "image":
                in_points_by_vid[s["v1_file_id"]].append(float(s["v1_in_sec"]))
        repeated_vids = {fid: pts for fid, pts in in_points_by_vid.items() if len(pts) >= 2}
        self.assertGreater(len(repeated_vids), 0, "Expected at least one video to be reused over 40+ slots")
        for fid, pts in repeated_vids.items():
            self.assertNotAlmostEqual(
                pts[0],
                pts[1],
                places=2,
                msg=f"Repeated video {fid} kept identical in_point {pts[0]} on 2nd use ({pts})",
            )

        # 4. Shot-List Inspector diversity summary line reports exact available, muted & V1 used counts
        div_line = tab_director.format_shotlist_diversity_line(tl, pool_videos=15, pool_stills=10, muted_skipped=2)
        self.assertIn("Scène-pool: 15 video's + 10 stills actief (2 gemute overgeslagen)", div_line)
        self.assertIn("In hoofdlijn: 15 video's + 10 stills", div_line)
        self.assertIn(f"(van {len(slots)} slots)", div_line)
        dir_src = (PROJECT_ROOT / "ui" / "tab_director.py").read_text(encoding="utf-8")
        self.assertIn("format_shotlist_diversity_line(", dir_src)
        self.assertIn("(Still • Strobe)", dir_src)

    def test_30_strobe_stills_injected_directly_into_v1_slots(self) -> None:
        """Verify Strobe=ON injects 100% of non-muted scene stills directly into V1 slots (0.15-0.35s) with Ken Burns, contiguity, and preview render."""
        import copy
        import db
        import edit_engine
        import preview_renderer
        from still_motion import STILL_MOTION_PROFILES
        from ui import tab_director

        conn = db.get_conn()
        base_assets = db.fetch_assets(conn)
        conn.close()

        v_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") != "image"))
        i_proto = copy.deepcopy(next(a for a in base_assets if a.get("media_type") == "image"))

        # Exact user scenario: 3 active videos + 16 active stills + 2 muted stills in 'forrestlanding'
        scene_assets: list[dict] = []
        for idx in range(3):
            v = copy.deepcopy(v_proto)
            v["file_id"] = f"fl_vid_{idx:02d}"
            v["filename"] = f"fl_vid_{idx:02d}.mp4"
            v["scene_label"] = "forrestlanding"
            v["duration_sec"] = 5.0
            v["preview_muted"] = 0
            scene_assets.append(v)

        for idx in range(16):
            im = copy.deepcopy(i_proto)
            im["file_id"] = f"fl_still_{idx:02d}"
            im["filename"] = f"fl_still_{idx:02d}.png"
            im["scene_label"] = "forrestlanding"
            im["duration_sec"] = 0.0
            im["preview_muted"] = 0
            scene_assets.append(im)

        for idx in range(2):
            im_m = copy.deepcopy(i_proto)
            im_m["file_id"] = f"fl_still_muted_{idx:02d}"
            im_m["filename"] = f"fl_still_muted_{idx:02d}.png"
            im_m["scene_label"] = "forrestlanding"
            im_m["preview_muted"] = 1
            scene_assets.append(im_m)

        pools = edit_engine.select_director_pools(
            scoped_assets=scene_assets,
            all_assets=scene_assets,
            scope_mode="scene",
            exclude_muted=True,
            allow_cross_scene_stills=False,
        )
        self.assertEqual(pools["muted_skipped"], 2)
        self.assertEqual(len(pools["strobe_stills"]), 16)

        beat_sec = 60.0 / 128.0
        syn_beats = [round(i * beat_sec, 4) for i in range(int(110.0 / beat_sec) + 1)]
        drop_track = {
            "track_id": "syn_fl_strobe_110s",
            "filename": "syn_fl_strobe_110s.wav",
            "abs_path": str(self.paths["beat_wav"]),
            "duration_sec": 110.0,
            "bpm": 128.0,
            "is_beat_driven": True,
            "beats": syn_beats,
            "downbeats": syn_beats[::4],
            "phrases": [float(t) for t in range(0, 112, 8)],
            "energy_curve": [{"t": float(t), "v": 8.6 if 51.0 <= t <= 104.0 else 4.0} for t in range(111)],
            "percussive_curve": [{"t": float(t), "v": 8.2} for t in range(111)],
            "harmonic_curve": [{"t": float(t), "v": 6.5} for t in range(111)],
            "sections": [
                {"name": "Intro", "start": 0.0, "end": 51.67},
                {"name": "Drop / Climax", "start": 51.67, "end": 103.33},
                {"name": "Outro", "start": 103.33, "end": 110.0},
            ],
        }

        s_default = edit_engine.settings_from_preset("alchemist_auto")
        self.assertEqual(s_default.stills_ratio_target, 0)
        self.assertTrue(s_default.enable_v3_flashes)

        tl = edit_engine.generate_timeline(
            pools["active_pool"],
            drop_track,
            s_default,
            project_stills=pools["strobe_stills"],
            exclude_muted=True,
            audio_start_sec=51.67,
            audio_end_sec=103.33,
        )
        slots = tl["slots"]

        # 1. Contiguity & indexing across V1 slots
        self.assertGreater(len(slots), 20)
        for i in range(len(slots)):
            self.assertEqual(slots[i]["slot_idx"], i)
            self.assertGreater(slots[i]["duration_sec"], 0.0)
            if slots[i].get("v2_file_id"):
                self.assertNotEqual(slots[i]["v1_file_id"], slots[i]["v2_file_id"])
            if i + 1 < len(slots):
                self.assertAlmostEqual(slots[i]["end_sec"], slots[i + 1]["start_sec"], places=4)

        # 2. 100% of all 16 non-muted stills MUST be present directly in V1 slots (and 0 muted stills)
        v1_still_slots = [sl for sl in slots if sl["v1_media_type"] == "image"]
        v1_still_ids = {sl["v1_file_id"] for sl in v1_still_slots}
        expected_still_ids = {f"fl_still_{i:02d}" for i in range(16)}
        self.assertEqual(v1_still_ids, expected_still_ids)
        self.assertTrue(all(sl.get("is_strobe_still") for sl in v1_still_slots))
        for sl in v1_still_slots:
            self.assertGreaterEqual(sl["duration_sec"], 0.14)
            self.assertLessEqual(sl["duration_sec"], 0.36)
            self.assertIn(sl["v1_still_motion"], STILL_MOTION_PROFILES)

        all_used = {sl["v1_file_id"] for sl in slots} | {vf["file_id"] for vf in tl["v3_flashes"]}
        self.assertNotIn("fl_still_muted_00", all_used)
        self.assertNotIn("fl_still_muted_01", all_used)

        # 3. Shot-List Inspector summary line reflects 3 videos + 16 stills active (2 muted) & in V1 main timeline
        div_line = tab_director.format_shotlist_diversity_line(
            tl, pool_videos=3, pool_stills=16, muted_skipped=pools["muted_skipped"]
        )
        self.assertEqual(
            div_line,
            f"Scène-pool: 3 video's + 16 stills actief (2 gemute overgeslagen) • In hoofdlijn: 3 video's + 16 stills (van {len(slots)} slots)",
        )

        # 4. Real preview_renderer renders a short window containing V1 Strobe-Still cuts cleanly into MP4
        first_still_t = float(v1_still_slots[0]["start_sec"])
        win_start = max(51.67, first_still_t - 0.5)
        win_end = min(103.33, first_still_t + 1.5)
        short_trk = copy.deepcopy(drop_track)
        # Shift slot times into the real 16s synthetic beat_wav duration for audio muxing
        offset = win_start
        tl_render = copy.deepcopy(tl)
        tl_render["slots"] = []
        for sl in slots:
            if sl["end_sec"] > win_start and sl["start_sec"] < win_end:
                sc = copy.deepcopy(sl)
                sc["start_sec"] = round(max(0.0, sl["start_sec"] - offset), 4)
                sc["end_sec"] = round(min(win_end - offset, sl["end_sec"] - offset), 4)
                sc["duration_sec"] = round(sc["end_sec"] - sc["start_sec"], 4)
                if sc["duration_sec"] > 0.04:
                    tl_render["slots"].append(sc)
        short_trk["duration_sec"] = 16.0
        assets_by_id = {a["file_id"]: a for a in scene_assets}
        out_mp4 = self.config.CACHE_DIR / "test_v1_strobe_stills.mp4"
        preview_renderer.render_timeline_preview(
            tl_render,
            short_trk,
            assets_by_id,
            out_mp4,
            start_sec=0.0,
            end_sec=win_end - offset,
            resolution=(320, 180),
            fps=24.0,
        )
        self.assertTrue(out_mp4.exists())
        self.assertGreater(out_mp4.stat().st_size, 3000)

    def test_31_director_fragments_caching_pagination_and_stale_css(self) -> None:
        """Verify @st.fragment isolation, @st.cache_data audio/Plotly caching, 25-slot pagination, and anti-black-flash CSS."""
        import io
        import wave
        import ui_theme
        from ui import tab_director

        # 1. Anti-black-flash CSS rule in ui_theme.OBSIDIAN_AURORA_CSS
        self.assertIn('[data-stale="true"]', ui_theme.OBSIDIAN_AURORA_CSS)
        self.assertIn("opacity: 0.90 !important;", ui_theme.OBSIDIAN_AURORA_CSS)
        self.assertIn("transition: opacity 0.12s ease !important;", ui_theme.OBSIDIAN_AURORA_CSS)

        # 2. Fragment isolation, cache_data decorators, and Pre-Render Overzicht present in ui/tab_director.py
        dir_src = (Path(__file__).resolve().parent.parent / "ui" / "tab_director.py").read_text(encoding="utf-8")
        self.assertIn("@_st_fragment", dir_src)
        self.assertIn("@_st_cache_data", dir_src)
        self.assertIn("def _render_director_controls_fragment", dir_src)
        self.assertIn("def _render_shotlist_inspector_fragment", dir_src)
        self.assertIn("Pre-Render Overzicht", dir_src)
        self.assertEqual(tab_director.SHOTLIST_PAGE_SIZE, 25)

        # 3. Cached audio payload trimming for WAV ranges (start=2s, end=5s)
        wav_path = self.paths["beat_wav"]
        full_size = wav_path.stat().st_size
        full_bytes, full_mime, full_trimmed = tab_director._load_cached_audio_payload(
            track_id="trk_cache_test",
            abs_path_str=str(wav_path),
            file_mtime=round(wav_path.stat().st_mtime, 3),
            audio_start=0,
            audio_end=None,
        )
        self.assertEqual(full_mime, "audio/wav")
        self.assertFalse(full_trimmed)
        self.assertEqual(len(full_bytes), full_size)

        trim_bytes, trim_mime, is_trimmed = tab_director._load_cached_audio_payload(
            track_id="trk_cache_test",
            abs_path_str=str(wav_path),
            file_mtime=round(wav_path.stat().st_mtime, 3),
            audio_start=2,
            audio_end=5,
        )
        self.assertEqual(trim_mime, "audio/wav")
        self.assertTrue(is_trimmed)
        self.assertLess(len(trim_bytes), full_size)
        with wave.open(io.BytesIO(trim_bytes), "rb") as wf:
            dur = wf.getnframes() / float(wf.getframerate())
            self.assertAlmostEqual(dur, 3.0, delta=0.15)

        # 4. Lightweight timeline hash + cached Plotly figure generation
        mock_track = {
            "track_id": "trk_plot_cache",
            "duration_sec": 30.0,
            "bpm": 120.0,
            "energy_curve": [{"t": float(t), "v": 6.0} for t in range(31)],
            "sections": [{"name": "Drop", "start": 10.0, "end": 25.0}],
        }
        mock_tl_a = {
            "slots": [
                {
                    "slot_idx": 0,
                    "start_sec": 10.0,
                    "end_sec": 12.0,
                    "duration_sec": 2.0,
                    "v1_file_id": "v1",
                    "v1_filename": "clip_a.mp4",
                    "v1_media_type": "video",
                    "v1_in_sec": 0.0,
                    "v2_file_id": "v2",
                    "v2_filename": "clip_b.mp4",
                    "transition_in": "hard_cut",
                    "energy": 7.5,
                    "section_name": "Drop",
                }
            ],
            "v3_flashes": [],
        }
        mock_tl_b = {
            "slots": [dict(mock_tl_a["slots"][0], v1_file_id="v9", v1_filename="clip_z.mp4")],
            "v3_flashes": [],
        }
        h_a1 = tab_director._compute_timeline_chart_hash(mock_tl_a)
        h_a2 = tab_director._compute_timeline_chart_hash(mock_tl_a)
        h_b = tab_director._compute_timeline_chart_hash(mock_tl_b)
        self.assertEqual(h_a1, h_a2)
        self.assertNotEqual(h_a1, h_b)
        self.assertEqual(tab_director._compute_timeline_chart_hash(None), "empty")

        fig = tab_director._get_cached_nle_timeline(
            track_id="trk_plot_cache",
            work_s=10.0,
            work_e=25.0,
            timeline_hash=h_a1,
            highlight_label="🟡 Drop (10.0–25.0s)",
            _timeline=mock_tl_a,
            _track=mock_track,
        )
        self.assertIsNotNone(fig)
        self.assertGreaterEqual(len(fig.data), 2)

        # 5. Shot-List Inspector pagination: 138 slots -> 6 pages of 25 slots, clamping out-of-range page index
        slots_138 = [{"slot_idx": i} for i in range(138)]
        p0, c0, tot0, s0 = tab_director.paginate_slots(slots_138, 0, 25)
        self.assertEqual((len(p0), c0, tot0, s0), (25, 0, 6, 0))
        p5, c5, tot5, s5 = tab_director.paginate_slots(slots_138, 5, 25)
        self.assertEqual((len(p5), c5, tot5, s5), (13, 5, 6, 125))
        p_clamp, c_clamp, tot_clamp, _ = tab_director.paginate_slots(slots_138, 99, 25)
        self.assertEqual((len(p_clamp), c_clamp, tot_clamp), (13, 5, 6))
        p_neg, c_neg, _, _ = tab_director.paginate_slots(slots_138, -3, 25)
        self.assertEqual((len(p_neg), c_neg), (25, 0))
        p_empty, c_empty, tot_empty, s_empty = tab_director.paginate_slots([], 0, 25)
        self.assertEqual((len(p_empty), c_empty, tot_empty, s_empty), (0, 0, 1, 0))

    def test_32_scene_switch_wipes_state_and_renders_exclusively_new_scene(self) -> None:
        """Verify switching forrestlanding -> fallingclouds wipes stale takes/preview and rebuilds+renders 100% fallingclouds."""
        import copy
        import shutil
        import db
        import edit_engine
        import preview_renderer
        from ui import tab_director

        conn = db.get_conn()
        try:
            # Ensure both scenes exist in DB
            db.create_scene(conn, "forrestlanding")
            db.create_scene(conn, "fallingclouds")
            base_assets = db.fetch_assets(conn)
            v_proto = next(a for a in base_assets if a.get("media_type") != "image")
            i_proto = next(a for a in base_assets if a.get("media_type") == "image")

            cols = [r[1] for r in conn.execute("PRAGMA table_info(media_assets)").fetchall()]

            def _clone_to_scene(proto: dict, fid: str, fname: str, scene_name: str, muted: int = 0) -> None:
                src_p = self.vault_dir / proto["rel_path"]
                dst_rel = f"scenes/{scene_name}/{fname}"
                dst_p = self.vault_dir / dst_rel
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                if not dst_p.exists():
                    shutil.copyfile(src_p, dst_p)
                rec = copy.deepcopy(proto)
                rec["file_id"] = fid
                rec["filename"] = fname
                rec["rel_path"] = dst_rel
                rec["scene_label"] = scene_name
                rec["sort_order"] = 0
                rec["preview_muted"] = muted
                rec["analyzed_at"] = rec.get("analyzed_at") or "2026-12-12T16:00:00"
                insert_cols = [c for c in cols if c in rec]
                placeholders = ", ".join("?" for _ in insert_cols)
                col_list = ", ".join(insert_cols)
                conn.execute(
                    f"INSERT OR REPLACE INTO media_assets ({col_list}) VALUES ({placeholders})",
                    [rec[c] for c in insert_cols],
                )

            # Populate forrestlanding: 2 videos + 2 stills
            for idx in range(2):
                _clone_to_scene(v_proto, f"t32_fl_v{idx}", f"t32_fl_v{idx}.mp4", "forrestlanding")
                _clone_to_scene(i_proto, f"t32_fl_i{idx}", f"t32_fl_i{idx}.png", "forrestlanding")

            # Populate fallingclouds: 2 videos + 2 active stills + 1 muted still
            for idx in range(2):
                _clone_to_scene(v_proto, f"t32_fc_v{idx}", f"t32_fc_v{idx}.mp4", "fallingclouds")
                _clone_to_scene(i_proto, f"t32_fc_i{idx}", f"t32_fc_i{idx}.png", "fallingclouds")
            _clone_to_scene(i_proto, "t32_fc_muted", "t32_fc_muted.png", "fallingclouds", muted=1)
            conn.commit()

            track = {
                "track_id": "t32_scene_switch_trk",
                "filename": "beat_wav.wav",
                "abs_path": str(self.paths["beat_wav"]),
                "duration_sec": 16.0,
                "bpm": 124.0,
                "is_beat_driven": True,
                "beats": [round(i * 0.4839, 4) for i in range(34)],
                "downbeats": [round(i * 1.9355, 4) for i in range(9)],
                "phrases": [0.0, 8.0, 16.0],
                "energy_curve": [{"t": float(t), "v": 7.5} for t in range(17)],
                "percussive_curve": [{"t": float(t), "v": 7.0} for t in range(17)],
                "harmonic_curve": [{"t": float(t), "v": 6.0} for t in range(17)],
                "sections": [{"name": "Drop", "start": 0.0, "end": 16.0}],
            }

            # Step 1: Select forrestlanding, build timeline & render preview
            state: dict = {}
            changed_init = tab_director.sync_director_scene_state(
                state, "Scène: forrestlanding", "scene", "forrestlanding"
            )
            self.assertFalse(changed_init)
            self.assertEqual(state["director_last_scene"], "Scène: forrestlanding")

            s_fl = edit_engine.settings_from_preset("alchemist_auto")
            tl_fl, assets_fl, _, mode_fl, name_fl = tab_director.build_fresh_director_timeline(
                conn,
                "Scène: forrestlanding",
                track,
                s_fl,
                exclude_muted=True,
                allow_cross_scene_stills=False,
                audio_start_sec=0.0,
                audio_end_sec=4.0,
                analyze_missing=False,
            )
            self.assertEqual((mode_fl, name_fl), ("scene", "forrestlanding"))
            fl_ids = {sl["v1_file_id"] for sl in tl_fl["slots"]}
            self.assertTrue(fl_ids)
            self.assertTrue(all(assets_fl[fid]["scene_label"] == "forrestlanding" for fid in fl_ids))

            fl_hash = tab_director._compute_timeline_chart_hash(tl_fl)
            fl_mp4 = self.config.CACHE_DIR / tab_director.build_preview_video_filename(
                track["track_id"], "forrestlanding", fl_hash, take_key="A"
            )
            self.assertIn("forrestlanding", fl_mp4.name)
            self.assertIn(fl_hash, fl_mp4.name)
            preview_renderer.render_timeline_preview(
                tl_fl, track, assets_fl, fl_mp4, start_sec=0.0, end_sec=3.0, resolution=(320, 180), fps=24.0
            )
            self.assertTrue(fl_mp4.exists())

            # Simulate cached session_state from forrestlanding
            state["takes"] = {"A": tl_fl}
            state["active_take_key"] = "A"
            state["locked_slots"] = {0: next(iter(fl_ids))}
            state["preview_video_path"] = str(fl_mp4)
            state["preview_video_sig"] = "sig_forrestlanding"
            state["dir_cached_pool"] = ["stale_fl_pool"]

            # Step 2: Switch to fallingclouds -> MUST wipe takes, preview, locked_slots, cached pool immediately
            changed_sw = tab_director.sync_director_scene_state(
                state, "Scène: fallingclouds", "scene", "fallingclouds"
            )
            self.assertTrue(changed_sw)
            self.assertEqual(state["director_last_scene"], "Scène: fallingclouds")
            self.assertEqual(state["director_active_scene_name"], "fallingclouds")
            self.assertEqual(state["takes"], {})
            self.assertIsNone(state["preview_video_path"])
            self.assertEqual(state["preview_video_sig"], "")
            self.assertEqual(state["locked_slots"], {})
            self.assertIsNone(state["dir_cached_pool"])

            # Step 3: Adjust parameters/audio and build+render fresh timeline for fallingclouds
            s_fc = edit_engine.settings_from_preset("alchemist_auto")
            s_fc.min_clip_sec = 0.6
            s_fc.max_clip_sec = 1.6
            tl_fc, assets_fc, _, mode_fc, name_fc = tab_director.build_fresh_director_timeline(
                conn,
                "Scène: fallingclouds",
                track,
                s_fc,
                exclude_muted=True,
                allow_cross_scene_stills=False,
                audio_start_sec=2.0,
                audio_end_sec=8.0,
                analyze_missing=False,
            )
            self.assertEqual((mode_fc, name_fc), ("scene", "fallingclouds"))
            self.assertGreater(len(tl_fc["slots"]), 0)

            used_fc_ids = set()
            for sl in tl_fc["slots"]:
                used_fc_ids.add(sl["v1_file_id"])
                if sl.get("v2_file_id"):
                    used_fc_ids.add(sl["v2_file_id"])
            for vf in tl_fc.get("v3_flashes") or []:
                used_fc_ids.add(vf["file_id"])

            # 0 clips/stills from forrestlanding, 0 muted items, 100% from fallingclouds
            fl_leaks = [fid for fid in used_fc_ids if assets_fc[fid]["scene_label"] == "forrestlanding"]
            self.assertEqual(fl_leaks, [], f"Foreign forrestlanding media leaked: {fl_leaks}")
            self.assertNotIn("t32_fc_muted", used_fc_ids)
            self.assertTrue(
                all(assets_fc[fid]["scene_label"] == "fallingclouds" for fid in used_fc_ids),
                f"Expected 100% fallingclouds media, got: {[(fid, assets_fc[fid]['scene_label']) for fid in used_fc_ids]}",
            )

            # Unique MP4 filename with fallingclouds + timeline hash and real MP4 render
            fc_hash = tab_director._compute_timeline_chart_hash(tl_fc)
            fc_mp4 = self.config.CACHE_DIR / tab_director.build_preview_video_filename(
                track["track_id"], "fallingclouds", fc_hash, take_key="A"
            )
            self.assertIn("fallingclouds", fc_mp4.name)
            self.assertIn(fc_hash, fc_mp4.name)
            self.assertNotEqual(fl_mp4.name, fc_mp4.name)

            # Hard pre-render check passes for fallingclouds, FAILS if foreign scene clip is present
            self.assertTrue(
                edit_engine.validate_timeline_scene_membership(
                    tl_fc, assets_fc, "fallingclouds", allow_cross_scene_stills=False
                )
            )
            with self.assertRaises(ValueError):
                edit_engine.validate_timeline_scene_membership(
                    tl_fl, assets_fc, "fallingclouds", allow_cross_scene_stills=False
                )

            preview_renderer.render_timeline_preview(
                tl_fc, track, assets_fc, fc_mp4, start_sec=2.0, end_sec=5.0, resolution=(320, 180), fps=24.0
            )
            self.assertTrue(fc_mp4.exists())
            self.assertGreater(fc_mp4.stat().st_size, 3000)
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
