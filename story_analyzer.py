"""Narrative & Storyboard analysis engine for scene beat decomposition, clip ordering, mismatch muting, and gap detection."""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import urllib.error
import urllib.request
from typing import Any

import db

DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
GAP_FIT_THRESHOLD = 0.45

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "de", "deze", "die", "dit",
    "een", "en", "for", "from", "het", "hij", "haar", "hem", "in", "into", "is", "it",
    "met", "naar", "niet", "of", "on", "op", "or", "over", "she", "that", "the", "their",
    "then", "there", "they", "this", "to", "uit", "van", "voor", "was", "wat", "we", "weer",
    "met", "zijn", "zij", "zo", "ze", "bij", "als", "dan", "nog", "ook", "maar", "want",
    "om", "door", "tot", "onder", "boven", "tussen", "waar", "wie", "hoe", "wordt", "werd",
    "scene", "scène", "clip", "shot", "video", "image", "still", "camera", "unknown",
}

# Lightweight NL <-> EN visual concept canonicalization for deterministic local matching.
_CONCEPT_MAP: dict[str, str] = {
    "nacht": "night", "nachtelijk": "night", "donker": "night", "midnight": "night", "dark": "night", "duister": "night",
    "dag": "day", "overdag": "day", "daglicht": "day", "zonnig": "day", "sunny": "day", "daylight": "day", "noon": "day",
    "zon": "sun", "sun": "sun", "sunrise": "sun", "sunset": "sunset", "zonsondergang": "sunset", "zonsopgang": "sunrise",
    "regen": "rain", "regent": "rain", "regenachtig": "rain", "nat": "rain", "rain": "rain", "rainy": "rain", "wet": "rain",
    "neon": "neon", "licht": "light", "lamp": "light", "glow": "light", "gloed": "light",
    "straat": "street", "steeg": "alley", "alley": "alley", "street": "street", "road": "road", "weg": "road",
    "stad": "city", "city": "city", "urban": "city", "dorp": "village",
    "bos": "forest", "forest": "forest", "woods": "forest", "bomen": "forest", "trees": "forest",
    "strand": "beach", "beach": "beach", "zee": "ocean", "ocean": "ocean", "water": "water", "meer": "lake",
    "kamer": "room", "slaapkamer": "bedroom", "keuken": "kitchen", "kantoor": "office", "bar": "bar", "café": "bar",
    "binnen": "indoor", "indoor": "indoor", "inside": "indoor", "buiten": "outdoor", "outdoor": "outdoor", "outside": "outdoor",
    "auto": "car", "wagen": "car", "car": "car", "rijden": "drive", "rijdt": "drive", "drive": "drive", "driving": "drive",
    "lopen": "walk", "loopt": "walk", "wandelen": "walk", "walk": "walk", "walking": "walk", "stappen": "walk",
    "rennen": "run", "rent": "run", "vluchten": "run", "run": "run", "running": "run", "sprint": "run",
    "kijken": "look", "kijkt": "look", "staart": "look", "stare": "look", "look": "look", "looking": "look",
    "spiegel": "mirror", "mirror": "mirror", "reflectie": "reflection", "reflection": "reflection",
    "deur": "door", "door": "door", "raam": "window", "window": "window", "trap": "stairs", "stairs": "stairs",
    "vuur": "fire", "vlam": "fire", "fire": "fire", "rook": "smoke", "mist": "fog", "fog": "fog", "nevel": "fog",
    "huilen": "cry", "huilt": "cry", "tranen": "cry", "cry": "cry", "tears": "cry",
    "lachen": "laugh", "lacht": "laugh", "glimlach": "smile", "smile": "smile", "laugh": "laugh",
    "dansen": "dance", "danst": "dance", "dance": "dance", "dancing": "dance",
    "zingen": "sing", "zingt": "sing", "sing": "sing", "singing": "sing", "microfoon": "microphone",
    "telefoon": "phone", "bellen": "phone", "phone": "phone", "call": "phone",
    "koffie": "coffee", "coffee": "coffee", "glas": "glass", "drink": "drink", "drinken": "drink",
    "schaduw": "shadow", "shadow": "shadow", "silhouet": "silhouette", "silhouette": "silhouette",
    "hand": "hand", "handen": "hand", "gezicht": "face", "ogen": "eyes", "eyes": "eyes",
    "vinden": "find", "vindt": "find", "ontdekken": "find", "find": "find", "discover": "find",
    "sleutel": "key", "key": "key", "brief": "letter", "letter": "letter", "foto": "photo", "photo": "photo",
    "trein": "train", "station": "station", "metro": "subway", "subway": "subway",
    "dak": "roof", "rooftop": "roof", "brug": "bridge", "bridge": "bridge",
    "man": "man", "vrouw": "woman", "woman": "woman", "meisje": "girl", "jongen": "boy",
}

_TIME_GROUPS = {
    "night": {"night"},
    "day": {"day", "sun"},
}

_SETTING_GROUPS = {
    "urban_street": {"street", "alley", "city", "subway", "station", "bridge", "roof"},
    "nature_forest": {"forest"},
    "coastal_beach": {"beach", "ocean"},
    "interior": {"room", "bedroom", "kitchen", "office", "bar"},
}

_CAMERA_PROGRESSION = {
    "establishing": 0,
    "wide": 1,
    "medium": 2,
    "tracking": 3,
    "over_shoulder": 4,
    "close_up": 5,
    "extreme_close_up": 6,
    "insert": 6,
    "pov": 4,
}


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "").strip())


def compute_story_content_hash(
    storyboard_text: str,
    scene_text: str,
    assets: list[dict[str, Any]],
) -> str:
    """Compute a deterministic SHA-256 hash for cache invalidation."""
    norm_assets = []
    for a in assets or []:
        norm_assets.append(
            (
                str(a.get("file_id") or "").strip(),
                str(a.get("actual_content_note") or "").strip(),
                str(a.get("prompt") or "").strip(),
                str(a.get("shot_type") or "").strip(),
                str(a.get("camera_move") or "").strip(),
                str(a.get("tags") or "").strip(),
            )
        )
    norm_assets.sort(key=lambda item: item[0])
    payload = {
        "storyboard_text": str(storyboard_text or "").strip(),
        "scene_text": str(scene_text or "").strip(),
        "assets": norm_assets,
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def build_asset_story_text(asset: dict[str, Any]) -> str:
    """Build descriptive text for an asset, prioritizing ``actual_content_note`` over ``prompt``."""
    note = _clean_text(asset.get("actual_content_note"))
    prompt = _clean_text(asset.get("prompt"))
    shot_type = _clean_text(asset.get("shot_type"))
    camera_move = _clean_text(asset.get("camera_move"))
    tags = _clean_text(asset.get("tags"))
    filename = _clean_text(asset.get("filename"))

    parts: list[str] = []
    if note:
        parts.append(note)
    elif prompt:
        parts.append(prompt)

    meta_parts: list[str] = []
    if shot_type and shot_type.lower() != "unknown":
        meta_parts.append(f"shot:{shot_type}")
    if camera_move and camera_move.lower() != "unknown":
        meta_parts.append(f"camera:{camera_move}")
    if tags:
        meta_parts.append(f"tags:{tags}")
    if not note and not prompt and filename:
        meta_parts.append(f"file:{filename}")
    elif not note and filename:
        stem = os.path.splitext(filename)[0].replace("_", " ").replace("-", " ")
        if stem:
            meta_parts.append(stem)

    if meta_parts:
        parts.append(" | ".join(meta_parts))
    return " ".join(parts).strip()


def _tokenize_concepts(text: str) -> set[str]:
    tokens = re.findall(r"[a-zA-ZÀ-ÿ0-9_]{2,}", (text or "").lower())
    out: set[str] = set()
    for tok in tokens:
        if tok in _STOPWORDS:
            continue
        mapped = _CONCEPT_MAP.get(tok)
        out.add(mapped if mapped else tok)
        if len(tok) > 4 and tok.endswith(("en", "ing", "ed", "es")):
            stem = tok[:-2] if tok.endswith(("en", "ed", "es")) else tok[:-3]
            if len(stem) >= 3 and stem not in _STOPWORDS:
                out.add(_CONCEPT_MAP.get(stem, stem))
    return out


def _extract_named_characters(scene_text: str, storyboard_text: str) -> list[str]:
    """Extract likely character proper names from scene/storyboard text."""
    combined = f"{storyboard_text or ''} {scene_text or ''}"
    ignore_caps = {
        "De", "Het", "Een", "In", "Op", "Naar", "Van", "Met", "Daarna", "Vervolgens",
        "Plotseling", "Eindelijk", "Scène", "Scene", "Storyboard", "Act", "Intro",
        "Outro", "Night", "Day", "Neon", "Rain", "Camera", "Close", "Wide", "Kling",
        "The", "And", "Then", "Suddenly", "Finally", "Meanwhile", "Exterior", "Interior",
    }
    counts: dict[str, int] = {}
    for m in re.finditer(r"\b([A-ZÀ-Ý][a-zà-ÿ]{2,18})\b", combined):
        word = m.group(1)
        if word in ignore_caps:
            continue
        counts[word] = counts.get(word, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return [name for name, _ in ordered[:4]]


def _infer_expected_camera(beat_idx: int, total_beats: int, text: str, raw_shot: str = "") -> str:
    low = (text or "").lower()
    if any(k in low for k in ("establishing", "wide", "overzicht", "horizon", "skyline", "straat", "street", "alley", "bos", "forest", "strand", "beach")):
        return "wide"
    if any(k in low for k in ("close-up", "closeup", "close up", "gezicht", "ogen", "eyes", "hand", "sleutel", "key", "tranen", "tears", "detail", "insert", "brief", "letter", "spiegel", "mirror")):
        return "close_up"
    if any(k in low for k in ("ren", "run", "rijd", "drive", "volg", "follow", "track", "loopt", "walk", "achtervolg")):
        return "tracking"
    if raw_shot and raw_shot.lower() != "unknown":
        return raw_shot.lower()
    if beat_idx == 1:
        return "wide"
    if beat_idx == total_beats:
        return "close_up"
    return "medium"


def _split_scene_into_beats(scene_text: str, storyboard_text: str) -> list[dict[str, Any]]:
    """Split scene narrative into 3..6 chronological beats."""
    text = (scene_text or "").strip()
    if not text:
        text = (storyboard_text or "").strip()

    raw_clauses: list[str] = []
    if text:
        # Split on newlines, numbered list markers, sentence boundaries, and strong narrative connectors.
        lines = [ln.strip(" -*\t") for ln in re.split(r"[\r\n]+", text) if ln.strip(" -*\t")]
        for ln in lines:
            ln = re.sub(r"^\d+[\.\)\:]\s*", "", ln).strip()
            sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", ln) if s.strip()]
            for sent in sentences:
                sub = re.split(
                    r"\s*(?:,|;)\s+(?=(?:daarna|vervolgens|plotseling|ineens|uiteindelijk|eindelijk|dan|en dan|then|suddenly|finally|next|afterwards)\b)",
                    sent,
                    flags=re.IGNORECASE,
                )
                for chunk in sub:
                    c = chunk.strip(" ,;")
                    if c:
                        raw_clauses.append(c)

    if not raw_clauses:
        raw_clauses = [
            "Opening en setting van de scène neerzetten",
            "Kernhandeling en emotionele spanning opbouwen",
            "Climax en visuele afronding van het moment",
        ]

    # Merge if > 6 clauses
    while len(raw_clauses) > 6:
        # Merge shortest adjacent pair
        best_i = 0
        best_len = 10**9
        for i in range(len(raw_clauses) - 1):
            comb_len = len(raw_clauses[i]) + len(raw_clauses[i + 1])
            if comb_len < best_len:
                best_len = comb_len
                best_i = i
        merged = f"{raw_clauses[best_i].rstrip('.')} {raw_clauses[best_i + 1]}".strip()
        raw_clauses[best_i : best_i + 2] = [merged]

    # Expand if < 3 clauses
    if len(raw_clauses) == 1:
        base = raw_clauses[0]
        parts = [p.strip() for p in re.split(r"\s+(?:en|and|,)\s+", base) if len(p.strip()) >= 6]
        if len(parts) >= 3:
            raw_clauses = parts[:6]
        elif len(parts) == 2:
            raw_clauses = [parts[0], parts[1], f"Emotionele reactie en nasleep van: {parts[1]}"]
        else:
            raw_clauses = [
                f"Intro & setting: {base}",
                f"Kernactie: {base}",
                f"Reactie & climax: {base}",
            ]
    elif len(raw_clauses) == 2:
        raw_clauses = [
            raw_clauses[0],
            f"Overgang & spanningsopbouw richting: {raw_clauses[1]}",
            raw_clauses[1],
        ]

    total = len(raw_clauses)
    beats: list[dict[str, Any]] = []
    for idx, clause in enumerate(raw_clauses, start=1):
        words = [w.strip(".,!?:;\"'()") for w in clause.split() if w.strip(".,!?:;\"'()")]
        title = " ".join(words[:5]) if words else f"Beat {idx}"
        if len(title) > 48:
            title = title[:45].rstrip() + "..."
        beats.append(
            {
                "beat_idx": idx,
                "title": title,
                "summary": clause,
                "expected_camera": _infer_expected_camera(idx, total, clause),
            }
        )
    return beats


def _extract_scene_setting_hint(scene_text: str, storyboard_text: str) -> str:
    combined = f"{scene_text or ''} {storyboard_text or ''}".strip()
    if not combined:
        return "atmospheric cinematic location"
    concepts = _tokenize_concepts(combined)
    cues: list[str] = []
    if "rain" in concepts:
        cues.append("rain-slicked")
    if "night" in concepts:
        cues.append("nighttime")
    elif "day" in concepts or "sun" in concepts:
        cues.append("sunlit")
    if "neon" in concepts:
        cues.append("neon-lit")
    for loc in ("alley", "street", "city", "forest", "beach", "room", "kitchen", "bar", "office", "station", "bridge", "car"):
        if loc in concepts:
            cues.append(loc)
    if cues:
        return " ".join(dict.fromkeys(cues))
    first_line = _clean_text(scene_text or storyboard_text).split(".")[0]
    return first_line[:90] if first_line else "atmospheric cinematic location"


def _build_retro_kling_prompt(
    beat: dict[str, Any],
    scene_text: str,
    storyboard_text: str,
    characters: list[str],
) -> str:
    action = _clean_text(beat.get("summary") or beat.get("title") or "key narrative moment")
    cam = _clean_text(beat.get("expected_camera") or "medium").replace("_", " ")
    setting_hint = _extract_scene_setting_hint(scene_text, storyboard_text)
    char_clause = f"featuring {', '.join(characters[:2])}, " if characters else ""
    return (
        f"1970s/80s 35mm anamorphic cinema {cam} shot {char_clause}"
        f"set in a {setting_hint} environment: {action}. "
        "Warm vintage tungsten practical lights, subtle halation, rich organic film grain, slow tactile camera movement."
    )


def _detect_context_groups(concepts: set[str]) -> tuple[set[str], set[str]]:
    times = {k for k, vals in _TIME_GROUPS.items() if concepts & vals}
    settings = {k for k, vals in _SETTING_GROUPS.items() if concepts & vals}
    return times, settings


def _analyze_scene_story_local(
    scene_text: str,
    storyboard_text: str,
    assets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Deterministic offline narrative analyzer fallback."""
    beats = _split_scene_into_beats(scene_text, storyboard_text)
    characters = _extract_named_characters(scene_text, storyboard_text)
    char_lowers = {c.lower() for c in characters}

    scene_concepts = _tokenize_concepts(f"{scene_text or ''} {storyboard_text or ''}")
    scene_times, scene_settings = _detect_context_groups(scene_concepts)
    beat_concepts = [_tokenize_concepts(f"{b['title']} {b['summary']}") for b in beats]

    assignments: list[dict[str, Any]] = []
    muted: list[dict[str, Any]] = []

    for asset in assets or []:
        fid = str(asset.get("file_id") or "").strip()
        if not fid:
            continue
        desc = build_asset_story_text(asset)
        a_concepts = _tokenize_concepts(desc)
        a_times, a_settings = _detect_context_groups(a_concepts)
        a_chars = {c for c in char_lowers if c in desc.lower()}

        # Compute fit against each beat
        beat_scores: list[tuple[int, float, list[str]]] = []
        for b, b_con in zip(beats, beat_concepts):
            b_idx = int(b["beat_idx"])
            overlap = sorted(a_concepts & b_con)
            scene_overlap = sorted(a_concepts & scene_concepts)

            # Weight beat-specific overlap strongly; require meaningful overlap to exceed 0.45
            beat_denom = max(2, min(6, len(b_con)))
            beat_ratio = min(1.0, len(overlap) / float(beat_denom))
            scene_ratio = min(1.0, len(scene_overlap) / float(max(3, min(8, len(scene_concepts)))))

            score = 0.14 + 0.58 * beat_ratio + 0.22 * scene_ratio
            if a_chars:
                b_chars = {c for c in char_lowers if c in b["summary"].lower()}
                if a_chars & b_chars:
                    score += 0.14
                else:
                    score += 0.05

            shot_raw = str(asset.get("shot_type") or "unknown").strip().lower()
            if shot_raw != "unknown" and shot_raw == b["expected_camera"]:
                score += 0.08

            # Mild penalty if clip contradicts scene setting/time
            time_conflict = bool(scene_times and a_times and not (scene_times & a_times))
            setting_conflict = bool(scene_settings and a_settings and not (scene_settings & a_settings))
            if time_conflict:
                score -= 0.25
            if setting_conflict:
                score -= 0.25

            # Without direct beat keyword/character overlap, keep below gap threshold
            if not overlap and not (a_chars & {c for c in char_lowers if c in b["summary"].lower()}):
                score = min(score, 0.36)

            score = round(max(0.05, min(0.98, score)), 3)
            beat_scores.append((b_idx, score, overlap))

        beat_scores.sort(key=lambda item: (-item[1], item[0]))
        best_beat_idx, best_score, best_overlap = beat_scores[0]

        time_conflict = bool(scene_times and a_times and not (scene_times & a_times))
        setting_conflict = bool(scene_settings and a_settings and not (scene_settings & a_settings))
        overall_overlap = a_concepts & scene_concepts

        # Detect clear content clash for muting
        clash_reasons: list[str] = []
        if time_conflict:
            clash_reasons.append(f"tijdstip botst met scène ({', '.join(sorted(a_times))} vs {', '.join(sorted(scene_times))})")
        if setting_conflict:
            clash_reasons.append(f"locatie botst met scène ({', '.join(sorted(a_settings))} vs {', '.join(sorted(scene_settings))})")

        if clash_reasons and len(overall_overlap) <= 1:
            muted.append(
                {
                    "file_id": fid,
                    "reason": "Inhoud botst met scènetekst: " + "; ".join(clash_reasons),
                    "_score": best_score,
                    "_best_beat_idx": best_beat_idx,
                }
            )
            continue

        shot_val = str(asset.get("shot_type") or "").strip().lower()
        if not shot_val or shot_val == "unknown":
            shot_val = beats[best_beat_idx - 1]["expected_camera"]

        if best_overlap:
            reason = f"Matcht beat {best_beat_idx} op: {', '.join(best_overlap[:4])}."
        elif overall_overlap:
            reason = f"Algemene scène-overlap ({', '.join(sorted(overall_overlap)[:3])}); toegewezen aan beat {best_beat_idx}."
        else:
            reason = f"Zwakke inhoudsmatch; behouden bij beat {best_beat_idx} met lage fit-score."

        assignments.append(
            {
                "file_id": fid,
                "beat_idx": best_beat_idx,
                "camera_type": shot_val,
                "fit_score": best_score,
                "reason": reason,
            }
        )

    # Gaps will be populated/verified in _normalize_and_enforce_story_result
    return {
        "beats": beats,
        "assignments": assignments,
        "muted": muted,
        "gaps": [],
    }


def _resolve_gemini_api_key(conn: sqlite3.Connection | None) -> str:
    for env_key in ("GEMINI_API_KEY", "GOOGLE_API_KEY"):
        val = (os.environ.get(env_key) or "").strip()
        if val:
            return val
    if conn is not None:
        try:
            settings = db.load_studio_settings(conn)
            for key_name in ("gemini_api_key", "google_api_key", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
                val = str(settings.get(key_name) or "").strip()
                if val:
                    return val
        except Exception:
            pass
    return ""


def _build_gemini_prompt(
    scene_key: str,
    scene_text: str,
    storyboard_text: str,
    assets: list[dict[str, Any]],
) -> str:
    clip_lines = []
    for a in assets:
        fid = str(a.get("file_id") or "").strip()
        desc = build_asset_story_text(a)
        clip_lines.append(
            {
                "file_id": fid,
                "filename": str(a.get("filename") or ""),
                "media_type": str(a.get("media_type") or "video"),
                "shot_type": str(a.get("shot_type") or "unknown"),
                "camera_move": str(a.get("camera_move") or "unknown"),
                "description": desc,
            }
        )
    schema_hint = {
        "beats": [
            {"beat_idx": 1, "title": "string", "summary": "string", "expected_camera": "wide|medium|close_up|tracking|insert"}
        ],
        "assignments": [
            {"file_id": "string", "beat_idx": 1, "camera_type": "string", "fit_score": 0.85, "reason": "string"}
        ],
        "muted": [
            {"file_id": "string", "reason": "string"}
        ],
        "gaps": [
            {
                "after_beat_idx": 1,
                "missing_action": "string",
                "suggested_kling_prompt": "1970s/80s 35mm film prompt with characters and setting",
                "suggested_duration_sec": 5,
            }
        ],
    }
    return (
        "Je bent een senior filmregisseur en monteur. Analyseer het overkoepelende storyboard, "
        "de specifieke scènetekst en de beschikbare clips/stills.\n"
        "Retourneer UITSLUITEND geldig JSON volgens het gevraagde schema.\n\n"
        "Regels:\n"
        "1. `beats`: 3 tot 6 chronologische oorzaak-gevolg verhaalstappen (`beat_idx` 1..N).\n"
        "2. `assignments`: plaats elke actieve clip bij het best passende `beat_idx` met `fit_score` (0.0-1.0) en `camera_type`.\n"
        "3. `muted`: clips die inhoudelijk botsen met locatie, tijdstip, handeling of personage uit `scene_text`. "
        "BELANGRIJK: mute nooit meer dan 60% van de pool en houd altijd minimaal 4-5 clips actief (geef twijfelgevallen een lagere fit_score i.p.v. mute).\n"
        "4. `gaps`: voor elke beat uit `scene_text` zonder geschikte clip (hoogste fit_score < 0.45), formuleer een concrete `suggested_kling_prompt` "
        "in een 1970s/80s filmstijl met de personages en setting uit `scene_text` en `storyboard_text`.\n\n"
        f"Scene Key: {scene_key}\n"
        f"Storyboard Text:\n{storyboard_text or '(leeg)'}\n\n"
        f"Scene Text:\n{scene_text or '(leeg)'}\n\n"
        f"Assets:\n{json.dumps(clip_lines, ensure_ascii=False)}\n\n"
        f"Expected JSON shape:\n{json.dumps(schema_hint, ensure_ascii=False)}"
    )


def _call_gemini_story_analysis(
    api_key: str,
    scene_key: str,
    scene_text: str,
    storyboard_text: str,
    assets: list[dict[str, Any]],
) -> dict[str, Any]:
    """Call Gemini API with JSON response_mime_type."""
    prompt_text = _build_gemini_prompt(scene_key, scene_text, storyboard_text, assets)
    model_name = (os.environ.get("GEMINI_STORY_MODEL") or DEFAULT_GEMINI_MODEL).strip()

    # 1. Try official google-genai SDK if installed
    try:
        from google import genai  # type: ignore
        from google.genai import types  # type: ignore

        client = genai.Client(api_key=api_key)
        resp = client.models.generate_content(
            model=model_name,
            contents=prompt_text,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                temperature=0.2,
            ),
        )
        raw_txt = getattr(resp, "text", "") or ""
        if raw_txt.strip():
            parsed = json.loads(raw_txt)
            if isinstance(parsed, dict):
                return parsed
    except ImportError:
        pass

    # 2. Stdlib REST fallback (no extra SDK required)
    endpoint = (
        f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent"
        f"?key={api_key}"
    )
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt_text}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "temperature": 0.2,
            },
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    candidates = data.get("candidates") or []
    parts = (((candidates[0] or {}).get("content") or {}).get("parts") or []) if candidates else []
    text_out = str((parts[0] or {}).get("text") or "").strip() if parts else ""
    if not text_out:
        raise ValueError("Empty Gemini JSON response")
    parsed = json.loads(text_out)
    if not isinstance(parsed, dict):
        raise ValueError("Gemini response is not a JSON object")
    return parsed


def _normalize_and_enforce_story_result(
    raw_result: dict[str, Any],
    scene_text: str,
    storyboard_text: str,
    assets: list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Normalize schema keys, enforce 3..6 beats, 60% / 4-5 active mute safety cap, chronological order, and gaps."""
    asset_map: dict[str, dict[str, Any]] = {}
    asset_order: list[str] = []
    for a in assets or []:
        fid = str(a.get("file_id") or "").strip()
        if fid and fid not in asset_map:
            asset_map[fid] = a
            asset_order.append(fid)

    # 1. Normalize beats (strictly 3..6 contiguous beats)
    raw_beats = raw_result.get("beats") if isinstance(raw_result.get("beats"), list) else []
    fallback_beats = _split_scene_into_beats(scene_text, storyboard_text)
    norm_beats: list[dict[str, Any]] = []
    for item in raw_beats[:6]:
        if not isinstance(item, dict):
            continue
        title = _clean_text(item.get("title") or "")
        summary = _clean_text(item.get("summary") or title)
        if not title and not summary:
            continue
        idx = len(norm_beats) + 1
        expected_cam = _clean_text(item.get("expected_camera") or "") or _infer_expected_camera(
            idx, max(3, min(6, len(raw_beats) or 3)), summary
        )
        norm_beats.append(
            {
                "beat_idx": idx,
                "title": title or f"Beat {idx}",
                "summary": summary or title or f"Beat {idx}",
                "expected_camera": expected_cam,
            }
        )
    while len(norm_beats) < 3:
        fb = fallback_beats[min(len(norm_beats), len(fallback_beats) - 1)]
        idx = len(norm_beats) + 1
        norm_beats.append(
            {
                "beat_idx": idx,
                "title": fb["title"],
                "summary": fb["summary"],
                "expected_camera": fb["expected_camera"],
            }
        )
    num_beats = len(norm_beats)

    # 2. Parse assignments and muted per known file_id
    assign_by_id: dict[str, dict[str, Any]] = {}
    for item in raw_result.get("assignments") or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get("file_id") or "").strip()
        if fid not in asset_map or fid in assign_by_id:
            continue
        try:
            b_idx = int(item.get("beat_idx") or 1)
        except (TypeError, ValueError):
            b_idx = 1
        b_idx = max(1, min(num_beats, b_idx))
        try:
            fit = float(item.get("fit_score") if item.get("fit_score") is not None else 0.5)
        except (TypeError, ValueError):
            fit = 0.5
        fit = round(max(0.0, min(1.0, fit)), 3)
        cam = _clean_text(item.get("camera_type") or "")
        if not cam or cam.lower() == "unknown":
            cam = str(asset_map[fid].get("shot_type") or "").strip().lower()
            if not cam or cam == "unknown":
                cam = norm_beats[b_idx - 1]["expected_camera"]
        assign_by_id[fid] = {
            "file_id": fid,
            "beat_idx": b_idx,
            "camera_type": cam,
            "fit_score": fit,
            "reason": _clean_text(item.get("reason") or f"Toegewezen aan beat {b_idx}."),
        }

    mute_by_id: dict[str, dict[str, Any]] = {}
    for item in raw_result.get("muted") or []:
        if not isinstance(item, dict):
            continue
        fid = str(item.get("file_id") or "").strip()
        if fid not in asset_map or fid in mute_by_id:
            continue
        # If Gemini put it in both, muted overrides unless safety cap demotes it
        assign_by_id.pop(fid, None)
        mute_by_id[fid] = {
            "file_id": fid,
            "reason": _clean_text(item.get("reason") or "Inhoud botst met scènetekst."),
            "_score": float(item.get("_score") if item.get("_score") is not None else 0.2),
            "_best_beat_idx": int(item.get("_best_beat_idx") or 1),
        }

    # Ensure every asset in input is accounted for
    for fid in asset_order:
        if fid not in assign_by_id and fid not in mute_by_id:
            shot_val = str(asset_map[fid].get("shot_type") or "medium").strip().lower()
            if shot_val == "unknown" or not shot_val:
                shot_val = norm_beats[0]["expected_camera"]
            assign_by_id[fid] = {
                "file_id": fid,
                "beat_idx": 1,
                "camera_type": shot_val,
                "fit_score": 0.35,
                "reason": "Standaard behouden in scènepool met lage prioriteit.",
            }

    # 3. Enforce mute safety limit:
    #    - Never mute more than 60% of the pool
    #    - Always keep at least 4-5 usable clips active (min(n, 5), or 4 when n == 5)
    n_total = len(asset_order)
    if n_total > 0:
        min_active = 4 if n_total == 5 else min(n_total, 5)
        max_muted = min(int(math.floor(n_total * 0.60)), max(0, n_total - min_active))
    else:
        max_muted = 0

    muted_list = list(mute_by_id.values())
    if len(muted_list) > max_muted:
        # Keep the strongest/clearest mutes (lowest fit score) up to max_muted; demote the rest
        muted_list.sort(
            key=lambda m: (
                float(m.get("_score", 0.2)),
                -len(str(m.get("reason") or "")),
                m["file_id"],
            )
        )
        kept_mutes = muted_list[:max_muted]
        demoted = muted_list[max_muted:]
        for item in demoted:
            fid = item["file_id"]
            b_idx = max(1, min(num_beats, int(item.get("_best_beat_idx") or 1)))
            low_fit = round(min(0.35, max(0.08, float(item.get("_score", 0.2)))), 3)
            shot_val = str(asset_map[fid].get("shot_type") or "").strip().lower()
            if not shot_val or shot_val == "unknown":
                shot_val = norm_beats[b_idx - 1]["expected_camera"]
            assign_by_id[fid] = {
                "file_id": fid,
                "beat_idx": b_idx,
                "camera_type": shot_val,
                "fit_score": low_fit,
                "reason": f"Behouden door mute-veiligheidsregel (lage fit-score): {item['reason']}",
            }
        muted_list = kept_mutes

    final_muted = [
        {"file_id": m["file_id"], "reason": _clean_text(m["reason"])}
        for m in muted_list
    ]

    # 4. Sort assignments chronologically by beat_idx -> fit_score desc -> camera progression -> scene_order
    def _assign_sort_key(a: dict[str, Any]) -> tuple[int, float, int, int, str]:
        fid = a["file_id"]
        src = asset_map.get(fid, {})
        cam_rank = _CAMERA_PROGRESSION.get(str(a.get("camera_type") or "").lower(), 3)
        try:
            sc_order = int(src.get("scene_order") if src.get("scene_order") is not None else 999)
        except (TypeError, ValueError):
            sc_order = 999
        return (int(a["beat_idx"]), -float(a["fit_score"]), cam_rank, sc_order, fid)

    final_assignments = sorted(assign_by_id.values(), key=_assign_sort_key)

    # 5. Compute/validate gaps: every beat with max fit_score < 0.45 must have a concrete 70s/80s Kling prompt
    best_fit_per_beat: dict[int, float] = {b["beat_idx"]: 0.0 for b in norm_beats}
    for a in final_assignments:
        b_i = int(a["beat_idx"])
        best_fit_per_beat[b_i] = max(best_fit_per_beat.get(b_i, 0.0), float(a["fit_score"]))

    characters = _extract_named_characters(scene_text, storyboard_text)
    raw_gaps_by_beat: dict[int, dict[str, Any]] = {}
    for g in raw_result.get("gaps") or []:
        if not isinstance(g, dict):
            continue
        try:
            after_idx = int(g.get("after_beat_idx") if g.get("after_beat_idx") is not None else 0)
        except (TypeError, ValueError):
            after_idx = 0
        after_idx = max(0, min(num_beats - 1, after_idx))
        target_beat_idx = min(num_beats, after_idx + 1)
        raw_gaps_by_beat.setdefault(target_beat_idx, g)

    final_gaps: list[dict[str, Any]] = []
    for beat in norm_beats:
        b_idx = int(beat["beat_idx"])
        if best_fit_per_beat.get(b_idx, 0.0) < GAP_FIT_THRESHOLD:
            existing_gap = raw_gaps_by_beat.get(b_idx, {})
            missing_action = _clean_text(existing_gap.get("missing_action") or beat["summary"])
            kling_prompt = _clean_text(existing_gap.get("suggested_kling_prompt") or "")
            if not kling_prompt or not any(tok in kling_prompt.lower() for tok in ("1970", "1980", "70s", "80s", "35mm")):
                kling_prompt = _build_retro_kling_prompt(beat, scene_text, storyboard_text, characters)
            try:
                dur = int(round(float(existing_gap.get("suggested_duration_sec") or 5)))
            except (TypeError, ValueError):
                dur = 5
            dur = 10 if dur >= 8 else 5
            final_gaps.append(
                {
                    "after_beat_idx": max(0, b_idx - 1),
                    "missing_action": missing_action,
                    "suggested_kling_prompt": kling_prompt,
                    "suggested_duration_sec": dur,
                }
            )

    return {
        "beats": norm_beats,
        "assignments": final_assignments,
        "muted": final_muted,
        "gaps": final_gaps,
    }


def analyze_scene_story(
    conn: sqlite3.Connection | None,
    scene_key: str,
    scene_text: str,
    storyboard_text: str,
    assets: list[dict[str, Any]],
    force: bool = False,
) -> dict[str, Any]:
    """Analyze a scene's narrative against its clips, caching results in ``scene_story_analysis``."""
    clean_key = str(scene_key or "").strip() or "default_scene"
    clean_scene_text = str(scene_text or "")
    clean_storyboard_text = str(storyboard_text or "")
    content_hash = compute_story_content_hash(clean_storyboard_text, clean_scene_text, assets)

    if not force and conn is not None:
        cached_row = db.get_scene_story_analysis(conn, clean_key)
        if cached_row and str(cached_row.get("content_hash") or "") == content_hash:
            return {
                "scene_key": clean_key,
                "content_hash": content_hash,
                "beats": cached_row.get("beats", []),
                "assignments": cached_row.get("assignments", []),
                "muted": cached_row.get("muted", []),
                "gaps": cached_row.get("gaps", []),
                "cached": True,
                "engine": "cache",
                "updated_at": cached_row.get("updated_at", ""),
            }

    api_key = _resolve_gemini_api_key(conn)
    engine_used = "local_fallback"
    raw_result: dict[str, Any] | None = None
    if api_key:
        try:
            raw_result = _call_gemini_story_analysis(
                api_key=api_key,
                scene_key=clean_key,
                scene_text=clean_scene_text,
                storyboard_text=clean_storyboard_text,
                assets=assets,
            )
            engine_used = "gemini"
        except Exception:
            raw_result = None

    if raw_result is None:
        raw_result = _analyze_scene_story_local(clean_scene_text, clean_storyboard_text, assets)
        engine_used = "local_fallback"

    normalized = _normalize_and_enforce_story_result(
        raw_result=raw_result,
        scene_text=clean_scene_text,
        storyboard_text=clean_storyboard_text,
        assets=assets,
    )

    updated_at = db.utc_now_iso()
    if conn is not None:
        db.save_scene_story_analysis(
            conn,
            {
                "scene_key": clean_key,
                "content_hash": content_hash,
                "storyboard_text": clean_storyboard_text,
                "scene_text": clean_scene_text,
                "beats": normalized["beats"],
                "assignments": normalized["assignments"],
                "muted": normalized["muted"],
                "gaps": normalized["gaps"],
                "updated_at": updated_at,
            },
        )

    return {
        "scene_key": clean_key,
        "content_hash": content_hash,
        "beats": normalized["beats"],
        "assignments": normalized["assignments"],
        "muted": normalized["muted"],
        "gaps": normalized["gaps"],
        "cached": False,
        "engine": engine_used,
        "updated_at": updated_at,
    }
