"""Hardware / Teenage Engineering Dark Studio visual theme & status readout helpers."""
from __future__ import annotations

from html import escape
from typing import Any

import streamlit as st

TE_HARDWARE_STUDIO_CSS = """
<style>
:root {
    --te-bg: #111111;
    --te-sidebar: #16171B;
    --te-surface: #1B1C20;
    --te-surface-raised: #23252B;
    --te-input: #141519;
    --te-border: #2E3038;
    --te-border-btn: #383B45;
    --te-accent: #FF5500;
    --te-accent-hover: #E64D00;
    --te-accent-soft: rgba(255, 85, 0, 0.14);
    --te-ok: #22C55E;
    --te-warn: #F59E0B;
    --te-text: #F3F4F6;
    --te-text-muted: #9CA3AF;
    --te-mono: 'SF Mono', 'JetBrains Mono', 'IBM Plex Mono', ui-monospace, SFMono-Regular, Menlo, monospace;

    /* Sync legacy CSS variables from ui_theme.py so structural boxes stay unified */
    --bg-obsidian: #111111;
    --bg-surface: #1B1C20;
    --bg-surface-2: #23252B;
    --bg-card: #1B1C20;
    --bg-input: #141519;
    --border-subtle: #2E3038;
    --border-light: #383B45;
    --border-glow: #FF5500;
    --accent-cyan: #FF5500;
    --text-primary: #F3F4F6;
    --text-secondary: #9CA3AF;
}

/* 1. Matte chassis & compact viewport */
html, body, .stApp, [data-testid="stAppViewContainer"] {
    background-color: var(--te-bg) !important;
    color: var(--te-text) !important;
}

header[data-testid="stHeader"] {
    background: rgba(17, 17, 17, 0.94) !important;
    border-bottom: 1px solid var(--te-border) !important;
    height: 2.35rem !important;
    min-height: 2.35rem !important;
}

header[data-testid="stHeader"] [data-testid="stToolbar"] {
    top: 0.15rem !important;
    right: 0.65rem !important;
}

[data-testid="stAppViewContainer"] .main .block-container,
[data-testid="stMainBlockContainer"],
.block-container {
    padding-top: 2.55rem !important;
    padding-bottom: 1.25rem !important;
    padding-left: 1.4rem !important;
    padding-right: 1.4rem !important;
    max-width: 1640px !important;
}

[data-testid="stSidebar"] {
    background: var(--te-sidebar) !important;
    border-right: 1px solid var(--te-border) !important;
}

[data-testid="stSidebar"] [data-testid="stSidebarContent"] {
    padding-top: 1.1rem !important;
}

/* 2. Modules, cards & expanders (#1B1C20, crisp 4px radius, 1px solid #2E3038) */
[data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--te-surface) !important;
    border: 1px solid var(--te-border) !important;
    border-radius: 4px !important;
    box-shadow: none !important;
}

[data-testid="stVerticalBlockBorderWrapper"]:hover {
    border-color: var(--te-border-btn) !important;
}

[data-testid="stExpander"],
[data-testid="stExpander"] > details {
    background: var(--te-surface) !important;
    border: 1px solid var(--te-border) !important;
    border-radius: 4px !important;
}

[data-testid="stExpander"] summary {
    padding-top: 0.45rem !important;
    padding-bottom: 0.45rem !important;
    font-weight: 600 !important;
}

[data-testid="stExpander"] summary:hover {
    color: var(--te-accent) !important;
}

/* Structural headers from ui_theme.py aligned to Hardware TE palette */
.aurora-banner,
.cat-header-box,
.scene-chapter-header,
.chapter-strip {
    background: var(--te-surface) !important;
    border: 1px solid var(--te-border) !important;
    border-radius: 4px !important;
    animation: none !important;
}

.aurora-banner {
    border-left: 3px solid var(--te-accent) !important;
    padding: 8px 12px !important;
    margin-bottom: 8px !important;
}

.cat-header-box {
    border-left-width: 3px !important;
}

/* Inputs, textareas & selects */
input, textarea,
[data-baseweb="input"] input,
[data-baseweb="textarea"] textarea,
[data-baseweb="select"] > div {
    background-color: var(--te-input) !important;
    color: var(--te-text) !important;
    -webkit-text-fill-color: var(--te-text) !important;
    border: 1px solid var(--te-border) !important;
    border-radius: 4px !important;
}

input:focus, textarea:focus,
[data-baseweb="select"] > div:focus-within {
    border-color: var(--te-accent) !important;
    box-shadow: 0 0 0 1px rgba(255, 85, 0, 0.35) !important;
}

[data-baseweb="popover"],
[data-baseweb="menu"],
[role="listbox"] {
    background-color: var(--te-surface) !important;
    border: 1px solid var(--te-border-btn) !important;
    border-radius: 4px !important;
}

[role="option"]:hover,
[role="option"][aria-selected="true"],
[data-baseweb="menu"] li:hover {
    background-color: var(--te-surface-raised) !important;
    color: #FFFFFF !important;
}

/* 3. Tactile Teenage Engineering buttons */
button[kind="primary"],
button[data-testid="stBaseButton-primary"],
[data-testid="stFormSubmitButton"] > button[kind="primary"] {
    background: var(--te-accent) !important;
    border: 1px solid #FF6A1A !important;
    color: #FFFFFF !important;
    font-weight: 600 !important;
    border-radius: 4px !important;
    box-shadow: none !important;
    transition: background 0.12s ease, border-color 0.12s ease, transform 0.06s ease !important;
}

button[kind="primary"]:hover,
button[data-testid="stBaseButton-primary"]:hover,
[data-testid="stFormSubmitButton"] > button[kind="primary"]:hover {
    background: var(--te-accent-hover) !important;
    border-color: #FF7A33 !important;
    color: #FFFFFF !important;
}

button[kind="secondary"],
button[data-testid="stBaseButton-secondary"],
.stButton > button:not([kind="primary"]),
[data-testid="stDownloadButton"] > button,
[data-testid="stFormSubmitButton"] > button:not([kind="primary"]) {
    background: var(--te-surface-raised) !important;
    border: 1px solid var(--te-border-btn) !important;
    color: var(--te-text) !important;
    font-weight: 500 !important;
    border-radius: 4px !important;
    box-shadow: none !important;
    transition: background 0.12s ease, border-color 0.12s ease, transform 0.06s ease !important;
}

button[kind="secondary"]:hover,
button[data-testid="stBaseButton-secondary"]:hover,
.stButton > button:not([kind="primary"]):hover,
[data-testid="stDownloadButton"] > button:hover,
[data-testid="stFormSubmitButton"] > button:not([kind="primary"]):hover {
    border-color: var(--te-accent) !important;
    background: #2A2D35 !important;
    color: #FFFFFF !important;
}

.stButton > button:active,
[data-testid="stDownloadButton"] > button:active,
[data-testid="stFormSubmitButton"] > button:active {
    transform: translateY(1px) !important;
}

/* 4. Top Hardware Navigation Tabs & Native Tabs (2px signal-orange active underline) */
div[class*="st-key-topnav_"] button[kind="secondary"],
div[class*="st-key-topnav_"] button[data-testid="stBaseButton-secondary"] {
    background: var(--te-sidebar) !important;
    border: 1px solid var(--te-border) !important;
    border-bottom: 2px solid transparent !important;
    color: var(--te-text-muted) !important;
    border-radius: 4px !important;
    font-weight: 600 !important;
    font-size: 0.84rem !important;
    padding-top: 0.42rem !important;
    padding-bottom: 0.42rem !important;
}

div[class*="st-key-topnav_"] button[kind="secondary"]:hover,
div[class*="st-key-topnav_"] button[data-testid="stBaseButton-secondary"]:hover {
    background: var(--te-surface) !important;
    border-color: var(--te-border-btn) !important;
    border-bottom: 2px solid #525666 !important;
    color: var(--te-text) !important;
}

div[class*="st-key-topnav_"] button[kind="primary"],
div[class*="st-key-topnav_"] button[data-testid="stBaseButton-primary"] {
    background: var(--te-surface) !important;
    border: 1px solid var(--te-border-btn) !important;
    border-bottom: 2px solid var(--te-accent) !important;
    color: #FFFFFF !important;
    border-radius: 4px !important;
    font-weight: 700 !important;
    font-size: 0.84rem !important;
    padding-top: 0.42rem !important;
    padding-bottom: 0.42rem !important;
}

div[class*="st-key-topnav_"] button[kind="primary"]:hover,
div[class*="st-key-topnav_"] button[data-testid="stBaseButton-primary"]:hover {
    background: var(--te-surface-raised) !important;
    border-bottom: 2px solid var(--te-accent) !important;
}

[data-baseweb="tab-list"] {
    gap: 4px;
    border-bottom: 1px solid var(--te-border) !important;
    padding-bottom: 0 !important;
}

[data-baseweb="tab"] {
    background: transparent !important;
    border-radius: 4px 4px 0 0 !important;
    padding: 7px 14px !important;
    font-weight: 600 !important;
    color: var(--te-text-muted) !important;
}

[aria-selected="true"][data-baseweb="tab"] {
    background: var(--te-surface) !important;
    border-bottom: 2px solid var(--te-accent) !important;
    color: #FFFFFF !important;
}

/* Accent controls: sliders, checkboxes, radios, toggles */
input[type="checkbox"],
input[type="radio"],
input[type="range"] {
    accent-color: var(--te-accent) !important;
}

[data-testid="stSlider"] [role="slider"] {
    background-color: var(--te-accent) !important;
    border: 2px solid #FFFFFF !important;
    box-shadow: none !important;
}

[data-testid="stSlider"] [data-baseweb="slider"] > div > div > div {
    background-color: var(--te-accent) !important;
}

[data-baseweb="checkbox"] input:checked + div,
[data-baseweb="radio"] input:checked + div {
    border-color: var(--te-accent) !important;
    background-color: var(--te-accent) !important;
}

[data-testid="stToggle"] [data-baseweb="checkbox"] > div:first-child:has(input:checked) {
    background-color: var(--te-accent) !important;
}

/* 5. Monospace readouts (metrics, code, hardware status bar & LED pills) */
[data-testid="stMetric"] {
    background: var(--te-surface);
    border: 1px solid var(--te-border);
    border-radius: 4px;
    padding: 8px 10px;
}

[data-testid="stMetricLabel"],
[data-testid="stMetricLabel"] p {
    font-family: var(--te-mono) !important;
    font-size: 0.70rem !important;
    text-transform: uppercase;
    letter-spacing: 0.05em;
    color: var(--te-text-muted) !important;
}

[data-testid="stMetricValue"],
[data-testid="stMetricValue"] > div {
    font-family: var(--te-mono) !important;
    font-variant-numeric: tabular-nums !important;
    font-weight: 600 !important;
    color: var(--te-text) !important;
}

code, pre, [data-testid="stCode"], [data-testid="stCode"] code {
    font-family: var(--te-mono) !important;
    background-color: var(--te-input) !important;
    border-radius: 4px !important;
}

.te-status-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px 18px;
    background: var(--te-sidebar);
    border: 1px solid var(--te-border);
    border-left: 3px solid var(--te-accent);
    border-radius: 4px;
    padding: 6px 12px;
    margin-bottom: 8px;
}

.te-status-item {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    min-width: 0;
    font-size: 0.78rem;
}

.te-status-k {
    font-family: var(--te-mono);
    font-size: 0.68rem;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--te-text-muted) !important;
}

.te-status-v {
    font-family: var(--te-mono);
    font-size: 0.78rem;
    font-weight: 600;
    color: var(--te-text) !important;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    max-width: 280px;
}

.te-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 1px 7px;
    border-radius: 3px;
    font-family: var(--te-mono);
    font-size: 0.69rem;
    font-weight: 600;
    letter-spacing: 0.03em;
    font-variant-numeric: tabular-nums;
    background: var(--te-surface-raised);
    border: 1px solid var(--te-border-btn);
    color: var(--te-text) !important;
    white-space: nowrap;
}

.te-led {
    width: 6px;
    height: 6px;
    border-radius: 50%;
    background: var(--te-text-muted);
    display: inline-block;
    flex-shrink: 0;
}

.te-pill-accent {
    background: var(--te-accent-soft);
    border-color: rgba(255, 85, 0, 0.55);
    color: #FFB38A !important;
}
.te-pill-accent .te-led {
    background: var(--te-accent);
}

.te-pill-ok {
    background: rgba(34, 197, 94, 0.12);
    border-color: rgba(34, 197, 94, 0.45);
    color: #86EFAC !important;
}
.te-pill-ok .te-led {
    background: var(--te-ok);
}

.te-pill-warn {
    background: rgba(245, 158, 11, 0.12);
    border-color: rgba(245, 158, 11, 0.45);
    color: #FDE68A !important;
}
.te-pill-warn .te-led {
    background: var(--te-warn);
}

.te-pill-neutral .te-led {
    background: #6B7280;
}
</style>
"""


def apply_studio_theme(st_module: Any = None) -> None:
    """Inject the Teenage Engineering Hardware Dark Studio CSS theme."""
    target = st_module if st_module is not None else st
    target.markdown(TE_HARDWARE_STUDIO_CSS, unsafe_allow_html=True)


def render_status_pill(label: str, tone: str = "neutral") -> str:
    """Render a compact monospace hardware status pill with an LED dot."""
    safe_tone = tone if tone in ("neutral", "accent", "ok", "warn") else "neutral"
    return (
        f"<span class='te-pill te-pill-{safe_tone}'>"
        f"<span class='te-led'></span>{escape(str(label or ''))}"
        f"</span>"
    )


def render_hardware_status_bar(
    project_name: str,
    active_track: dict[str, Any] | None,
    all_assets: list[dict[str, Any]],
    *,
    active_take_key: str = "",
) -> str:
    """Render a single-row compact hardware readout strip above navigation tabs."""
    clean_proj = str(project_name or "AI_Music_Video_01").strip() or "AI_Music_Video_01"
    take_pill = render_status_pill(f"TAKE {active_take_key}", tone="accent") if active_take_key else ""

    if isinstance(active_track, dict) and active_track.get("filename"):
        trk_name = str(active_track.get("filename") or "")
        if len(trk_name) > 32:
            trk_name = trk_name[:29].rstrip() + "..."
        bpm_val = float(active_track.get("bpm") or 0.0)
        bpm_pill = render_status_pill(f"{bpm_val:.1f} BPM", tone="accent") if bpm_val > 0 else render_status_pill("NO BPM", tone="warn")
        audio_html = (
            f"<span class='te-status-v' title='{escape(str(active_track.get('filename') or ''), quote=True)}'>{escape(trk_name)}</span>"
            f"{bpm_pill}"
        )
    else:
        audio_html = render_status_pill("GEEN TRACK", tone="warn")

    total_cnt = len(all_assets)
    muted_cnt = sum(1 for a in all_assets if a.get("preview_muted") or a.get("is_muted"))
    active_cnt = max(0, total_cnt - muted_cnt)
    vault_pills = (
        render_status_pill(f"{total_cnt} CLIPS", tone="neutral")
        + render_status_pill(f"{active_cnt} ACTIEF", tone="ok" if active_cnt > 0 else "warn")
        + (render_status_pill(f"{muted_cnt} GEMUTE", tone="warn") if muted_cnt > 0 else "")
    )

    return (
        "<div class='te-status-bar'>"
        "<div class='te-status-item'>"
        "<span class='te-status-k'>REGIEPROJECT</span>"
        f"<span class='te-status-v' title='{escape(clean_proj, quote=True)}'>{escape(clean_proj)}</span>"
        f"{take_pill}"
        "</div>"
        "<div class='te-status-item'>"
        "<span class='te-status-k'>AUDIO &amp; TEMPO</span>"
        f"{audio_html}"
        "</div>"
        "<div class='te-status-item'>"
        "<span class='te-status-k'>VAULT &amp; ACTIEF</span>"
        f"{vault_pills}"
        "</div>"
        "</div>"
    )
