"""Unit tests & verification script for TimelineState, Plot-clip/Story-lock, and Kdenlive MLT XML round-trip."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

from edit_engine import EditSettings, generate_timeline
from exporters.fcpxml_exporter import export_fcpxml
from mlt_bridge import (
    apply_scoped_effect_to_timeline,
    build_melt_render_command,
    compute_audio_reactive_keyframes,
    detect_kdenlive_melt,
    export_timeline_to_mlt,
    import_mlt_to_timeline,
    render_mlt_proxy_preview,
)
from timeline_state import ClipEffect, EffectScope, OverlaySegment, TimelineSegment, TimelineState


class TestMltBridgeAndTimelineState(unittest.TestCase):
    """Verify non-destructive TimelineState, MLT XML export/import, spaces in macOS paths, and Director constraints."""

    def _build_sample_state(self) -> TimelineState:
        plot_clip_path = "/Users/marc/Documents/ai_music_video_vault/03_video_clips/Scene 1 - Tessa & Mike (Plot).mp4"
        broll_clip_path = "/Users/marc/Documents/ai_music_video_vault/03_video_clips/Neon Street Rain 02.mp4"
        overlay_path = "/Users/marc/Documents/ai_music_video_vault/05_exports/HyperFrames Overlay Transparent.png"
        audio_path = "/Users/marc/Documents/ai_music_video_vault/04_audio_stems/Neon Nights Master 120bpm.mp3"

        seg_plot = TimelineSegment(
            segment_id="seg_000",
            slot_idx=0,
            file_id="clip_plot_15s",
            filename="Scene 1 - Tessa & Mike (Plot).mp4",
            media_type="video",
            source_path=plot_clip_path,
            source_duration=15.0,
            in_point=3.0,
            out_point=8.0,
            timeline_start=0.0,
            timeline_end=5.0,
            duration_sec=5.0,
            story_order=1,
            is_plot_clip=True,
            section_name="Verse 1",
            effects=[
                ClipEffect(
                    effect_type="golden_hour_glow",
                    intensity=0.70,
                    start_offset=0.5,
                    end_offset=3.5,
                    beat_sync=False,
                ),
                ClipEffect(
                    effect_type="strobe_vhs_70s",
                    intensity=0.80,
                    start_offset=3.5,
                    end_offset=5.0,
                    beat_sync=True,
                ),
            ],
        )

        seg_broll = TimelineSegment(
            segment_id="seg_001",
            slot_idx=1,
            file_id="clip_broll_10s",
            filename="Neon Street Rain 02.mp4",
            media_type="video",
            source_path=broll_clip_path,
            source_duration=10.0,
            in_point=1.0,
            out_point=3.0,
            timeline_start=5.0,
            timeline_end=7.0,
            duration_sec=2.0,
            story_order=2,
            is_plot_clip=False,
            section_name="Drop",
            effects=[
                ClipEffect(
                    effect_type="rainbow_psychedelic",
                    intensity=0.65,
                    start_offset=0.0,
                    end_offset=None,
                    beat_sync=True,
                ),
            ],
        )

        ov = OverlaySegment(
            overlay_id="ov_hf_001",
            file_id="hf_overlay_01",
            filename="HyperFrames Overlay Transparent.png",
            source_path=overlay_path,
            media_type="image",
            source_duration=7.0,
            in_point=0.0,
            out_point=2.0,
            timeline_start=2.0,
            duration_sec=2.0,
            opacity=0.85,
            kind="hyperframes_overlay",
        )

        return TimelineState(
            project_name="Tessa & Mike — Test Project",
            take_key="A",
            fps=24.0,
            width=1920,
            height=1080,
            bpm=120.0,
            beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5, 6.0, 6.5],
            audio_path=audio_path,
            audio_filename="Neon Nights Master 120bpm.mp3",
            audio_duration=180.0,
            audio_start_sec=0.0,
            audio_end_sec=7.0,
            track_id="trk_test_120",
            strict_story_lock=True,
            segments=[seg_plot, seg_broll],
            overlays=[ov],
        )

    def test_mlt_export_structure_and_roundtrip(self) -> None:
        state = self._build_sample_state()

        with tempfile.TemporaryDirectory() as tmpdir:
            mlt_path = Path(tmpdir) / "Tessa & Mike Test.mlt"
            written = export_timeline_to_mlt(state, mlt_path, include_overlays=True)
            self.assertTrue(written.exists())

            # 1. Validate XML structure
            tree = ET.parse(str(written))
            root = tree.getroot()
            self.assertEqual(root.tag, "mlt")
            self.assertEqual(root.get("root"), "/")

            profile = root.find("profile")
            self.assertIsNotNone(profile)
            assert profile is not None
            self.assertEqual(profile.get("width"), "1920")
            self.assertEqual(profile.get("height"), "1080")
            self.assertEqual(profile.get("frame_rate_num"), "24")

            # Producers keep FULL original clip lengths (15.0s = 360 frames for plot clip)
            producers = {p.get("id"): p for p in root.findall("producer")}
            plot_prod = producers["producer_v_0"]
            plot_props = {p.get("name"): (p.text or "") for p in plot_prod.findall("property")}
            self.assertEqual(plot_props["length"], "360")
            self.assertIn("Scene 1 - Tessa & Mike (Plot).mp4", plot_props["resource"])
            self.assertEqual(plot_props["vault:is_plot_clip"], "1")

            # Playlist V1 contains non-destructive partial entries + real MLT filters
            pl_v1 = root.find("playlist[@id='playlist_video_v1']")
            self.assertIsNotNone(pl_v1)
            assert pl_v1 is not None
            entries = pl_v1.findall("entry")
            self.assertEqual(len(entries), 2)
            self.assertEqual(entries[0].get("in"), "00:00:03.000")
            self.assertEqual(entries[0].get("out"), "00:00:07.958")

            seg0_services = [
                (f.find("property[@name='mlt_service']").text or "")
                for f in entries[0].findall("filter")
                if f.find("property[@name='mlt_service']") is not None
            ]
            self.assertIn("frei0r.glow", seg0_services)
            self.assertIn("avfilter.colorbalance", seg0_services)
            self.assertIn("frei0r.oldfilm", seg0_services)
            self.assertIn("avfilter.noise", seg0_services)
            self.assertIn("brightness", seg0_services)

            seg1_services = [
                (f.find("property[@name='mlt_service']").text or "")
                for f in entries[1].findall("filter")
                if f.find("property[@name='mlt_service']") is not None
            ]
            self.assertIn("avfilter.hue", seg1_services)
            self.assertIn("avfilter.rgbashift", seg1_services)

            # Overlay track V2 present and wired into tractor <multitrack> with black_track at index 0
            pl_ov = root.find("playlist[@id='playlist_overlay_v2']")
            self.assertIsNotNone(pl_ov)
            tractor = root.find("tractor[@id='main_tractor']")
            self.assertIsNotNone(tractor)
            assert tractor is not None
            multitrack = tractor.find("multitrack")
            self.assertIsNotNone(multitrack)
            assert multitrack is not None
            track_els = multitrack.findall("track")
            track_producers = [t.get("producer") for t in track_els]
            self.assertEqual(track_producers[0], "black_track")
            self.assertIn("playlist_video_v1", track_producers)
            self.assertIn("playlist_overlay_v2", track_producers)
            self.assertIn("playlist_audio_a1", track_producers)
            for tk in track_els:
                if tk.get("producer") in ("playlist_video_v1", "playlist_overlay_v2"):
                    self.assertNotEqual(tk.get("hide"), "video")

            # 2. Parse back into TimelineState and verify non-destructive fidelity
            parsed = import_mlt_to_timeline(written, base_state=state)
            self.assertEqual(len(parsed.segments), 2)
            self.assertTrue(parsed.strict_story_lock)

            p0 = parsed.segments[0]
            self.assertEqual(p0.file_id, "clip_plot_15s")
            self.assertEqual(p0.source_path, state.segments[0].source_path)
            self.assertAlmostEqual(p0.source_duration, 15.0, places=2)
            self.assertAlmostEqual(p0.in_point, 3.0, places=2)
            self.assertAlmostEqual(p0.out_point, 8.0, places=2)
            self.assertTrue(p0.is_plot_clip)
            self.assertEqual(p0.story_order, 1)
            self.assertEqual([fx.effect_type for fx in p0.effects], ["golden_hour_glow", "strobe_vhs_70s"])
            self.assertAlmostEqual(p0.effects[0].start_offset, 0.5, places=2)
            self.assertAlmostEqual(p0.effects[0].end_offset or 0.0, 3.5, places=2)
            self.assertTrue(p0.effects[1].beat_sync)

            p1 = parsed.segments[1]
            self.assertEqual(p1.file_id, "clip_broll_10s")
            self.assertAlmostEqual(p1.in_point, 1.0, places=2)
            self.assertAlmostEqual(p1.out_point, 3.0, places=2)
            self.assertEqual([fx.effect_type for fx in p1.effects], ["rainbow_psychedelic"])
            self.assertEqual(len(parsed.overlays), 1)
            self.assertAlmostEqual(parsed.overlays[0].timeline_start, 2.0, places=2)

            # 3. Simulate manual Kdenlive edit (extend 15s plot clip to 12.0s & add a filter) + FCPXML export
            entries[0].set("out", "00:00:11.958")  # Extended non-destructively from 8s -> 12s!
            custom_flt = ET.SubElement(entries[0], "filter", id="filter_kdenlive_vignette")
            p_svc = ET.SubElement(custom_flt, "property", name="mlt_service")
            p_svc.text = "frei0r.vignette"
            edited_mlt = Path(tmpdir) / "Tessa & Mike Edited.mlt"
            tree.write(str(edited_mlt), encoding="utf-8", xml_declaration=True)

            reparsed = import_mlt_to_timeline(edited_mlt, base_state=state)
            self.assertAlmostEqual(reparsed.segments[0].out_point, 12.0, places=2)
            self.assertAlmostEqual(reparsed.segments[0].duration_sec, 9.0, places=2)
            self.assertIn("frei0r.vignette", [fx.effect_type for fx in reparsed.segments[0].effects])

            # Ensure edited TimelineState exports cleanly to DaVinci Resolve Free FCPXML
            fcpxml_out = Path(tmpdir) / "Resolve Export.fcpxml"
            export_fcpxml(
                timeline=reparsed,
                track={"filename": state.audio_filename, "abs_path": state.audio_path, "duration_sec": 180.0},
                assets_by_id={},
                output_path=fcpxml_out,
                project_name=reparsed.project_name,
            )
            self.assertTrue(fcpxml_out.exists())
            fcp_root = ET.parse(str(fcpxml_out)).getroot()
            self.assertEqual(fcp_root.tag, "fcpxml")

    def test_plot_clip_protection_and_hard_story_lock(self) -> None:
        assets = [
            {
                "file_id": "a1",
                "filename": "01_intro.mp4",
                "rel_path": "03_video_clips/01_intro.mp4",
                "media_type": "video",
                "duration_sec": 10.0,
                "scene_order": 1,
                "chapter_order": 1,
                "motion_energy": 6,
                "is_plot_clip": False,
            },
            {
                "file_id": "a2_plot",
                "filename": "02_key_plot.mp4",
                "rel_path": "03_video_clips/02_key_plot.mp4",
                "media_type": "video",
                "duration_sec": 15.0,
                "scene_order": 2,
                "chapter_order": 1,
                "motion_energy": 7,
                "is_plot_clip": True,
            },
            {
                "file_id": "a3",
                "filename": "03_outro.mp4",
                "rel_path": "03_video_clips/03_outro.mp4",
                "media_type": "video",
                "duration_sec": 10.0,
                "scene_order": 3,
                "chapter_order": 1,
                "motion_energy": 8,
                "is_plot_clip": False,
            },
        ]
        stills = [
            {
                "file_id": "st_atmos",
                "filename": "atmos_still.png",
                "rel_path": "02_stills_keyframes/atmos_still.png",
                "media_type": "image",
                "duration_sec": 0.0,
                "scene_order": 99,
                "motion_energy": 9,
            }
        ]
        track = {
            "track_id": "trk_1",
            "filename": "beat.mp3",
            "abs_path": "/tmp/beat.mp3",
            "duration_sec": 16.0,
            "bpm": 120.0,
            "is_beat_driven": True,
            "beats": [i * 0.5 for i in range(33)],
            "downbeats": [i * 2.0 for i in range(9)],
            "phrases": [0.0, 4.0, 8.0, 12.0, 16.0],
            "energy_curve": [{"t": i * 0.5, "v": 7.5} for i in range(33)],
            "sections": [{"name": "Drop", "start": 0.0, "end": 16.0}],
        }
        settings = EditSettings(
            mode="beat_locked",
            fps=24.0,
            music_adherence=95,
            story_order_lock=100,
            strict_story_lock=True,
            strobe_bpm_exploration=80,
            enable_v3_flashes=True,
            plot_clip_min_sec=4.0,
        )

        tl = generate_timeline(assets, track, settings, project_stills=stills)
        slots = tl["slots"]
        self.assertTrue(len(slots) >= 3)

        # 1. Hard story lock: strictly monotonic story_order & zero inserted atmosphere stills
        orders = [int(s["story_order"]) for s in slots]
        self.assertEqual(orders, sorted(orders))
        self.assertNotIn("st_atmos", [s["v1_file_id"] for s in slots])
        self.assertEqual(tl["v3_flashes"], [])

        # 2. Plot-clip protection: 15s plot clip is never chopped to a single 0.5s/1.0s beat
        plot_slots = [s for s in slots if s["v1_file_id"] == "a2_plot"]
        self.assertTrue(plot_slots)
        self.assertGreaterEqual(plot_slots[0]["duration_sec"], 3.5)
        self.assertAlmostEqual(plot_slots[0]["source_duration"], 15.0, places=2)

    def test_melt_command_handles_macos_spaces(self) -> None:
        cmd = build_melt_render_command(
            "/Users/marc/Documents/My Project/cut 01.mlt",
            "/Users/marc/Documents/My Project/preview 480p.mpg",
            melt_bin="/Applications/kdenlive.app/Contents/MacOS/melt",
            width=854,
            height=480,
            fps=25.0,
            in_frame=24,
            out_frame=120,
        )
        self.assertEqual(cmd[0], "/Applications/kdenlive.app/Contents/MacOS/melt")
        self.assertIn("in=24", cmd)
        self.assertIn("out=120", cmd)
        # Always forced to .mp4 (never .mpg) with explicit video + audio codec params
        self.assertTrue(any(arg.startswith("avformat:") and arg.endswith("preview 480p.mp4") for arg in cmd))
        self.assertIn("vcodec=libx264", cmd)
        self.assertIn("pix_fmt=yuv420p", cmd)
        self.assertIn("crf=23", cmd)
        self.assertIn("preset=veryfast", cmd)
        self.assertIn("s=854x480", cmd)
        self.assertIn("r=25", cmd)
        self.assertIn("acodec=aac", cmd)
        self.assertIn("ab=128k", cmd)

    def test_mlt_xml_validity_main_bin_absolute_paths_and_track_order(self) -> None:
        """Verify root='/', non-empty main_bin, absolute resource paths, intact avformat indices & multitrack order."""
        with tempfile.TemporaryDirectory() as tmpdir:
            vault = Path(tmpdir)
            state = TimelineState(
                project_name="Relative Path Check",
                take_key="A",
                fps=25.0,
                width=1920,
                height=1080,
                audio_path="04_audio_stems/track.mp3",
                audio_filename="track.mp3",
                audio_duration=10.0,
                audio_start_sec=0.0,
                audio_end_sec=4.0,
                segments=[
                    TimelineSegment(
                        segment_id="seg_000",
                        slot_idx=0,
                        file_id="vid_rel",
                        filename="clip_a.mp4",
                        media_type="video",
                        source_path="03_video_clips/clip_a.mp4",
                        source_duration=5.0,
                        in_point=0.0,
                        out_point=2.0,
                        timeline_start=0.0,
                        timeline_end=2.0,
                        duration_sec=2.0,
                    ),
                    TimelineSegment(
                        segment_id="seg_001",
                        slot_idx=1,
                        file_id="img_rel",
                        filename="still_b.png",
                        media_type="image",
                        source_path="02_stills_keyframes/still_b.png",
                        source_duration=5.0,
                        in_point=0.0,
                        out_point=2.0,
                        timeline_start=2.0,
                        timeline_end=4.0,
                        duration_sec=2.0,
                    ),
                ],
            )
            mlt_file = vault / "05_exports" / "check.mlt"
            export_timeline_to_mlt(state, mlt_file, vault_dir=vault)

            root = ET.parse(str(mlt_file)).getroot()
            self.assertEqual(root.get("root"), "/")

            main_bin = root.find("playlist[@id='main_bin']")
            self.assertIsNotNone(main_bin)
            assert main_bin is not None
            bin_entries = [e.get("producer") for e in main_bin.findall("entry")]
            self.assertGreaterEqual(len(bin_entries), 3)

            producers = {p.get("id"): p for p in root.findall("producer")}
            for pid in bin_entries:
                self.assertIn(pid, producers)
                props = {p.get("name"): (p.text or "") for p in producers[pid].findall("property")}
                self.assertTrue(
                    os.path.isabs(props["resource"]),
                    f"Resource path must be absolute, got: {props['resource']!r}",
                )
                if props.get("vault:media_type") == "video":
                    self.assertEqual(props.get("mlt_service"), "avformat")
                    self.assertIn("video_index", props)
                    self.assertIn("audio_index", props)
                    self.assertNotEqual(props.get("video_index"), "-1")
                elif props.get("vault:media_type") == "image":
                    self.assertIn(props.get("mlt_service"), ("qimage", "avformat"))

            tractor = root.find("tractor[@id='main_tractor']")
            self.assertIsNotNone(tractor)
            assert tractor is not None
            multitrack = tractor.find("multitrack")
            self.assertIsNotNone(multitrack)
            assert multitrack is not None
            tracks = multitrack.findall("track")
            self.assertEqual(tracks[0].get("producer"), "black_track")
            v1_idx = next(i for i, t in enumerate(tracks) if t.get("producer") == "playlist_video_v1")
            self.assertGreater(v1_idx, 0)
            self.assertNotEqual(tracks[v1_idx].get("hide"), "video")

            comp_v1 = tractor.find("transition[@id='transition_comp_v1']")
            self.assertIsNotNone(comp_v1)
            assert comp_v1 is not None
            comp_props = {p.get("name"): (p.text or "") for p in comp_v1.findall("property")}
            self.assertEqual(comp_props.get("a_track"), "0")
            self.assertEqual(comp_props.get("b_track"), str(v1_idx))
            self.assertIn(comp_props.get("mlt_service"), ("frei0r.cairoblend", "qtblend"))

    def test_melt_proxy_render_produces_valid_h264_and_audio_mp4(self) -> None:
        """End-to-end verification: render a real 480p .mp4 via `melt` and check h264 video + audio + non-black frames."""
        det = detect_kdenlive_melt()
        ffmpeg_bin = shutil.which("ffmpeg") or (
            "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else None
        )
        ffprobe_bin = shutil.which("ffprobe") or (
            "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else None
        )
        if not det.get("available") or not ffmpeg_bin or not ffprobe_bin:
            self.skipTest("Vereist `melt`, `ffmpeg` en `ffprobe` voor live 480p test-render.")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src_vid = tmp / "color_bars.mp4"
            src_aud = tmp / "tone.wav"
            mlt_out = tmp / "render_verify.mlt"
            mp4_out = tmp / "proxy_480p.mp4"

            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1.5",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src_vid),
                ],
                check=True,
                timeout=30,
            )
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "sine=frequency=440:duration=1.5",
                    str(src_aud),
                ],
                check=True,
                timeout=30,
            )

            state = TimelineState(
                project_name="Melt Verify",
                take_key="A",
                fps=25.0,
                width=854,
                height=480,
                audio_path=str(src_aud.resolve()),
                audio_filename=src_aud.name,
                audio_duration=1.5,
                audio_start_sec=0.0,
                audio_end_sec=1.2,
                segments=[
                    TimelineSegment(
                        segment_id="seg_000",
                        slot_idx=0,
                        file_id="vid_color",
                        filename=src_vid.name,
                        media_type="video",
                        source_path=str(src_vid.resolve()),
                        source_duration=1.5,
                        in_point=0.0,
                        out_point=1.2,
                        timeline_start=0.0,
                        timeline_end=1.2,
                        duration_sec=1.2,
                    )
                ],
            )
            export_timeline_to_mlt(state, mlt_out)

            # Verify XML main_bin & absolute paths before rendering
            root = ET.parse(str(mlt_out)).getroot()
            main_bin = root.find("playlist[@id='main_bin']")
            self.assertIsNotNone(main_bin)
            assert main_bin is not None
            self.assertGreaterEqual(len(main_bin.findall("entry")), 2)

            res = render_mlt_proxy_preview(
                mlt_out,
                mp4_out,
                fps=25.0,
                width=854,
                height=480,
                melt_bin=det.get("melt_path"),
                timeout_sec=120,
            )
            self.assertTrue(res.get("ok"), msg=f"melt render failed: {res}")
            rendered = Path(res["output_mp4"])
            self.assertTrue(rendered.exists() and rendered.stat().st_size > 1000)

            probe_raw = subprocess.check_output(
                [
                    ffprobe_bin, "-v", "error",
                    "-show_entries", "stream=codec_type,codec_name,width,height",
                    "-of", "json", str(rendered),
                ],
                timeout=15,
            )
            streams = (json.loads(probe_raw.decode("utf-8")) or {}).get("streams") or []
            v_streams = [s for s in streams if s.get("codec_type") == "video"]
            a_streams = [s for s in streams if s.get("codec_type") == "audio"]
            self.assertTrue(v_streams, f"Geen videostream gevonden in {rendered}: {streams}")
            self.assertEqual(v_streams[0].get("codec_name"), "h264")
            self.assertTrue(a_streams, f"Geen audiostream gevonden in {rendered}: {streams}")

            # Verify rendered video frame is NOT black
            frame_jpg = tmp / "mid_frame.jpg"
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-ss", "0.5", "-i", str(rendered), "-frames:v", "1", str(frame_jpg),
                ],
                check=True,
                timeout=15,
            )
            self.assertTrue(frame_jpg.exists())
            from PIL import Image
            with Image.open(frame_jpg) as img:
                gray = img.convert("L").tobytes()
                mean_luma = sum(gray) / max(1, len(gray))
            self.assertGreater(mean_luma, 5.0, f"Gerenderde frame lijkt zwart (mean_luma={mean_luma:.2f})")

    def _assert_valid_mlt_keyframes(
        self,
        kf_str: str,
        *,
        min_points: int = 3,
        expect_variation: bool = True,
    ) -> list[tuple[int, float]]:
        parts = [p.strip() for p in (kf_str or "").split(";") if p.strip()]
        self.assertGreaterEqual(
            len(parts),
            min_points,
            f"Verwacht minstens {min_points} MLT-keyframes, kreeg: {kf_str!r}",
        )
        parsed: list[tuple[int, float]] = []
        pattern = re.compile(r"^(\d+)=(-?\d+(?:\.\d+)?)$")
        for part in parts:
            m = pattern.match(part)
            self.assertIsNotNone(m, f"Ongeldig MLT-keyframe formaat: {part!r} in {kf_str!r}")
            assert m is not None
            parsed.append((int(m.group(1)), float(m.group(2))))
        frames = [fr for fr, _ in parsed]
        self.assertEqual(frames, sorted(frames), f"Keyframe-frames niet oplopend: {kf_str!r}")
        self.assertEqual(len(frames), len(set(frames)), f"Dubbele keyframe-frames: {kf_str!r}")
        if expect_variation:
            vals = [v for _, v in parsed]
            self.assertGreater(
                max(vals) - min(vals),
                1e-4,
                f"Verwacht variatie tussen basiswaarde en beat-pieken in keyframes: {kf_str!r}",
            )
        return parsed

    def test_effect_scopes_and_mlt_roundtrip(self) -> None:
        """Verify all 4 EffectScope modes, audio-reactive MLT keyframes, and export/import round-trip."""
        state = TimelineState(
            project_name="EffectScope Roundtrip",
            take_key="A",
            fps=25.0,
            width=1920,
            height=1080,
            bpm=120.0,
            beats=[0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 4.5, 5.0, 5.5],
            energy_curve=[
                {"t": 0.0, "v": 1.5},
                {"t": 0.5, "v": 2.0},
                {"t": 1.0, "v": 9.2},
                {"t": 1.5, "v": 1.8},
                {"t": 2.0, "v": 8.6},
                {"t": 2.5, "v": 2.2},
                {"t": 3.0, "v": 9.8},
                {"t": 3.5, "v": 1.2},
                {"t": 4.0, "v": 8.9},
                {"t": 4.5, "v": 2.0},
                {"t": 5.0, "v": 9.5},
                {"t": 5.5, "v": 1.5},
            ],
            audio_path="/Users/marc/Documents/ai_music_video_vault/04_audio_stems/beat_120.mp3",
            audio_filename="beat_120.mp3",
            audio_duration=60.0,
            audio_start_sec=0.0,
            audio_end_sec=6.0,
            segments=[
                TimelineSegment(
                    segment_id="seg_000",
                    slot_idx=0,
                    file_id="f_tulip_1",
                    filename="tulpen_01.mp4",
                    media_type="video",
                    source_path="/Users/marc/Documents/ai_music_video_vault/03_video_clips/tulpen_01.mp4",
                    source_duration=8.0,
                    in_point=0.0,
                    out_point=2.0,
                    timeline_start=0.0,
                    timeline_end=2.0,
                    duration_sec=2.0,
                    scene_label="Tulpenveld",
                ),
                TimelineSegment(
                    segment_id="seg_001",
                    slot_idx=1,
                    file_id="f_tv_1",
                    filename="tv_scene_01.mp4",
                    media_type="video",
                    source_path="/Users/marc/Documents/ai_music_video_vault/03_video_clips/tv_scene_01.mp4",
                    source_duration=8.0,
                    in_point=0.0,
                    out_point=2.0,
                    timeline_start=2.0,
                    timeline_end=4.0,
                    duration_sec=2.0,
                    scene_label="TV-scène",
                ),
                TimelineSegment(
                    segment_id="seg_002",
                    slot_idx=2,
                    file_id="f_tulip_2",
                    filename="tulpen_02.mp4",
                    media_type="video",
                    source_path="/Users/marc/Documents/ai_music_video_vault/03_video_clips/tulpen_02.mp4",
                    source_duration=8.0,
                    in_point=0.0,
                    out_point=2.0,
                    timeline_start=4.0,
                    timeline_end=6.0,
                    duration_sec=2.0,
                    scene_label="Tulpenveld",
                ),
            ],
        )

        # 1. Per gekozen clip (explicit index 1)
        c_clip = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(effect_type="strobe_vhs_70s", intensity=0.70, scope=EffectScope.CLIP_OR_RANGE.value),
            segment_indices=[1],
        )
        self.assertEqual(c_clip, 1)

        # 2. Per audio-segment (0.5s – 2.5s overlaps seg 0 and seg 1)
        c_range = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(
                effect_type="golden_hour_glow",
                intensity=0.60,
                scope=EffectScope.CLIP_OR_RANGE.value,
                timeline_start=0.5,
                timeline_end=2.5,
            ),
        )
        self.assertEqual(c_range, 2)

        # 3. Per scène ("Tulpenveld" -> seg 0 & seg 2 only)
        c_scene = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(
                effect_type="golden_hour_glow",
                intensity=0.75,
                scope=EffectScope.SCENE.value,
                scene_label="Tulpenveld",
            ),
        )
        self.assertEqual(c_scene, 2)

        # 4. Totaal (gehele film)
        c_glob = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(
                effect_type="golden_hour_glow",
                intensity=0.50,
                max_intensity=0.50,
                scope=EffectScope.GLOBAL.value,
            ),
        )
        self.assertEqual(c_glob, 1)

        # 5. Op geleide van beats / intensiteit (audio-reactief)
        c_react_rb = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(
                effect_type="rainbow_psychedelic",
                intensity=0.85,
                max_intensity=0.85,
                threshold=0.45,
                beat_sync=True,
                scope=EffectScope.AUDIO_REACTIVE.value,
            ),
        )
        c_react_st = apply_scoped_effect_to_timeline(
            state,
            ClipEffect(
                effect_type="strobe_vhs_70s",
                intensity=0.80,
                max_intensity=0.80,
                threshold=0.50,
                beat_sync=True,
                scope=EffectScope.AUDIO_REACTIVE.value,
            ),
        )
        self.assertEqual(c_react_rb, 1)
        self.assertEqual(c_react_st, 1)

        # Direct helper check: negative peak_scale stays negative on peaks
        neg_kf = compute_audio_reactive_keyframes(
            state,
            start_frame=0,
            end_frame=149,
            fps=25.0,
            threshold=0.45,
            max_intensity=0.85,
            base_value=0.0,
            peak_scale=-16.0,
            integer_values=True,
        )
        neg_pts = self._assert_valid_mlt_keyframes(neg_kf, min_points=4)
        self.assertLess(min(v for _, v in neg_pts), 0.0)

        with tempfile.TemporaryDirectory() as tmpdir:
            mlt_path = Path(tmpdir) / "effect_scopes.mlt"
            export_timeline_to_mlt(state, mlt_path)

            root = ET.parse(str(mlt_path)).getroot()
            pl_v1 = root.find("playlist[@id='playlist_video_v1']")
            self.assertIsNotNone(pl_v1)
            assert pl_v1 is not None

            entries = pl_v1.findall("entry")
            self.assertEqual(len(entries), 3)

            # Scene-scoped filter present on entries 0 and 2, NOT on entry 1
            for idx, should_have_scene_fx in ((0, True), (1, False), (2, True)):
                entry_scopes = [
                    (f.find("property[@name='vault:effect_scope']").text or "")
                    for f in entries[idx].findall("filter")
                    if f.find("property[@name='vault:effect_scope']") is not None
                ]
                if should_have_scene_fx:
                    self.assertIn(EffectScope.SCENE.value, entry_scopes)
                else:
                    self.assertNotIn(EffectScope.SCENE.value, entry_scopes)

            # Track-wide filters directly on playlist_video_v1
            track_filters = pl_v1.findall("filter")
            self.assertGreaterEqual(len(track_filters), 5)

            reactive_hue_props: dict[str, str] = {}
            reactive_rgb_props: dict[str, str] = {}
            reactive_strobe_props: dict[str, str] = {}
            for flt in track_filters:
                props = {str(p.get("name")): (p.text or "").strip() for p in flt.findall("property")}
                if props.get("vault:effect_scope") != EffectScope.AUDIO_REACTIVE.value:
                    continue
                svc = props.get("mlt_service")
                if svc == "avfilter.hue":
                    reactive_hue_props = props
                elif svc == "avfilter.rgbashift":
                    reactive_rgb_props = props
                elif svc == "brightness":
                    reactive_strobe_props = props

            self.assertTrue(reactive_hue_props, "Geen audio-reactief avfilter.hue filter in playlist_video_v1")
            self._assert_valid_mlt_keyframes(reactive_hue_props.get("av.h", ""), min_points=4)
            self._assert_valid_mlt_keyframes(reactive_hue_props.get("av.s", ""), min_points=4)

            self.assertTrue(reactive_rgb_props, "Geen audio-reactief avfilter.rgbashift filter in playlist_video_v1")
            self._assert_valid_mlt_keyframes(reactive_rgb_props.get("av.rh", ""), min_points=4)
            bh_pts = self._assert_valid_mlt_keyframes(reactive_rgb_props.get("av.bh", ""), min_points=4)
            self.assertLess(min(v for _, v in bh_pts), 0.0)

            self.assertTrue(reactive_strobe_props, "Geen audio-reactief brightness-strobe filter in playlist_video_v1")
            self._assert_valid_mlt_keyframes(reactive_strobe_props.get("level", ""), min_points=4)

            # Round-trip back into TimelineState
            reimported = import_mlt_to_timeline(mlt_path, base_state=state)
            self.assertEqual([s.scene_label for s in reimported.segments], ["Tulpenveld", "TV-scène", "Tulpenveld"])
            self.assertEqual(len(reimported.global_effects), 3)
            self.assertEqual(
                [g.scope for g in reimported.global_effects],
                [
                    EffectScope.GLOBAL.value,
                    EffectScope.AUDIO_REACTIVE.value,
                    EffectScope.AUDIO_REACTIVE.value,
                ],
            )
            self.assertAlmostEqual(reimported.global_effects[1].threshold, 0.45, places=2)
            self.assertAlmostEqual(reimported.global_effects[1].max_intensity, 0.85, places=2)
            self.assertEqual(
                [fx.scope for fx in reimported.segments[2].effects],
                [EffectScope.SCENE.value],
            )
            self.assertEqual(reimported.segments[2].effects[0].scene_label, "Tulpenveld")

    def test_audio_reactive_keyframes_melt_render(self) -> None:
        """Verify audio-reactive MLT keyframe strings are written to XML and rendered without errors by `melt`."""
        det = detect_kdenlive_melt()
        ffmpeg_bin = shutil.which("ffmpeg") or (
            "/opt/homebrew/bin/ffmpeg" if Path("/opt/homebrew/bin/ffmpeg").exists() else None
        )
        ffprobe_bin = shutil.which("ffprobe") or (
            "/opt/homebrew/bin/ffprobe" if Path("/opt/homebrew/bin/ffprobe").exists() else None
        )
        if not det.get("available") or not ffmpeg_bin or not ffprobe_bin:
            self.skipTest("Vereist `melt`, `ffmpeg` en `ffprobe` voor live audio-reactieve keyframe render-test.")

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            src_vid = tmp / "bars_reactive.mp4"
            src_aud = tmp / "pulse_audio.wav"
            mlt_out = tmp / "audio_reactive_verify.mlt"
            mp4_out = tmp / "audio_reactive_480p.mp4"

            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=25:duration=1.6",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(src_vid),
                ],
                check=True,
                timeout=30,
            )
            # Pulsed amplitude sine wave so RMS energy varies clearly across beats
            subprocess.run(
                [
                    ffmpeg_bin, "-y", "-hide_banner", "-loglevel", "error",
                    "-f", "lavfi",
                    "-i", "aevalsrc='(0.15+0.85*pow(sin(2*PI*2*t),4))*sin(2*PI*220*t)':s=16000:d=1.6",
                    str(src_aud),
                ],
                check=True,
                timeout=30,
            )

            state = TimelineState(
                project_name="Audio Reactive Melt Check",
                take_key="A",
                fps=25.0,
                width=854,
                height=480,
                bpm=120.0,
                beats=[0.0, 0.25, 0.5, 0.75, 1.0, 1.25],
                energy_curve=[],  # Force RMS extraction from real WAV
                audio_path=str(src_aud.resolve()),
                audio_filename=src_aud.name,
                audio_duration=1.6,
                audio_start_sec=0.0,
                audio_end_sec=1.5,
                segments=[
                    TimelineSegment(
                        segment_id="seg_000",
                        slot_idx=0,
                        file_id="vid_reactive",
                        filename=src_vid.name,
                        media_type="video",
                        source_path=str(src_vid.resolve()),
                        source_duration=1.6,
                        in_point=0.0,
                        out_point=1.5,
                        timeline_start=0.0,
                        timeline_end=1.5,
                        duration_sec=1.5,
                        scene_label="Studio",
                    )
                ],
            )
            apply_scoped_effect_to_timeline(
                state,
                ClipEffect(
                    effect_type="golden_hour_glow",
                    intensity=0.80,
                    max_intensity=0.80,
                    threshold=0.35,
                    beat_sync=True,
                    scope=EffectScope.AUDIO_REACTIVE.value,
                ),
            )
            apply_scoped_effect_to_timeline(
                state,
                ClipEffect(
                    effect_type="strobe_vhs_70s",
                    intensity=0.75,
                    max_intensity=0.75,
                    threshold=0.40,
                    beat_sync=True,
                    scope=EffectScope.AUDIO_REACTIVE.value,
                ),
            )

            export_timeline_to_mlt(state, mlt_out)

            root = ET.parse(str(mlt_out)).getroot()
            pl_v1 = root.find("playlist[@id='playlist_video_v1']")
            self.assertIsNotNone(pl_v1)
            assert pl_v1 is not None

            glow_kf = ""
            strobe_kf = ""
            for flt in pl_v1.findall("filter"):
                props = {str(p.get("name")): (p.text or "").strip() for p in flt.findall("property")}
                if props.get("mlt_service") == "frei0r.glow":
                    glow_kf = props.get("0", "")
                elif props.get("mlt_service") == "brightness":
                    strobe_kf = props.get("level", "")

            self._assert_valid_mlt_keyframes(glow_kf, min_points=4)
            self._assert_valid_mlt_keyframes(strobe_kf, min_points=4)

            res = render_mlt_proxy_preview(
                mlt_out,
                mp4_out,
                fps=25.0,
                width=854,
                height=480,
                melt_bin=det.get("melt_path"),
                timeout_sec=120,
            )
            self.assertTrue(res.get("ok"), msg=f"Audio-reactieve melt render faalde: {res}")
            rendered = Path(res["output_mp4"])
            self.assertTrue(rendered.exists() and rendered.stat().st_size > 1000)

            probe_raw = subprocess.check_output(
                [
                    ffprobe_bin, "-v", "error",
                    "-show_entries", "stream=codec_type,codec_name",
                    "-of", "json", str(rendered),
                ],
                timeout=15,
            )
            streams = (json.loads(probe_raw.decode("utf-8")) or {}).get("streams") or []
            self.assertTrue(any(s.get("codec_type") == "video" and s.get("codec_name") == "h264" for s in streams))
            self.assertTrue(any(s.get("codec_type") == "audio" for s in streams))


if __name__ == "__main__":
    unittest.main(verbosity=2)
