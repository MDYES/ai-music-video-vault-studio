"""High-contrast subtle-psychedelic Obsidian Aurora UI theme & Plotly chart styling."""
from __future__ import annotations

from html import escape
from typing import Any

OBSIDIAN_AURORA_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;500;600;700&family=JetBrains+Mono:wght@400;600&display=swap');

:root {
    --bg-obsidian: #0a0914;
    --bg-surface: #131126;
    --bg-card: rgba(21, 19, 38, 0.90);
    --bg-input: #17152c;
    --border-subtle: rgba(167, 139, 250, 0.24);
    --border-glow: rgba(34, 211, 238, 0.55);
    --accent-violet: #8b5cf6;
    --accent-cyan: #22d3ee;
    --accent-magenta: #ec4899;
    --accent-amber: #f59e0b;
    --text-primary: #f6f4ff;
    --text-secondary: #d4cef2;
    --text-placeholder: #b8b0de;
}

@keyframes auroraBreath {
    0%   { background-position: 0% 50%; }
    50%  { background-position: 100% 50%; }
    100% { background-position: 0% 50%; }
}

/* Force crisp dark obsidian base & pure bright text globally */
html, body, .stApp {
    background-color: var(--bg-obsidian) !important;
    color: var(--text-primary) !important;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
}

.stApp {
    background-image:
        radial-gradient(circle at 12% 16%, rgba(139, 92, 246, 0.16) 0%, transparent 42%),
        radial-gradient(circle at 88% 20%, rgba(6, 182, 212, 0.12) 0%, transparent 44%),
        radial-gradient(circle at 50% 90%, rgba(236, 72, 153, 0.10) 0%, transparent 48%);
    background-attachment: fixed;
}

/* Eliminate faint/unreadable gray text anywhere in main view or sidebar */
.stApp p, .stApp li, .stApp span, .stApp div,
h1, h2, h3, h4, h5, h6,
label,
[data-testid="stWidgetLabel"] p,
[data-testid="stMarkdownContainer"],
[data-testid="stMarkdownContainer"] p,
[data-testid="stMetricValue"],
[data-testid="stExpander"] summary,
[data-testid="stExpander"] summary p,
[data-baseweb="tab"],
.stCheckbox label p,
.stRadio label p,
[data-testid="stToggle"] label p {
    color: var(--text-primary) !important;
}

[data-testid="stCaptionContainer"],
[data-testid="stCaptionContainer"] p,
[data-testid="stMetricLabel"],
[data-testid="stMetricLabel"] p,
.card-meta,
.aurora-subtitle {
    color: var(--text-secondary) !important;
    opacity: 1 !important;
}

/* Sidebar crystal-clear surface */
[data-testid="stSidebar"] {
    background: linear-gradient(180deg, #100e20 0%, #15112c 100%) !important;
    border-right: 1px solid rgba(167, 139, 250, 0.25) !important;
}

[data-testid="stSidebar"] * {
    color: var(--text-primary);
}

/* Glassmorphic media & panel cards with specular top highlight */
[data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--bg-card) !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: 14px !important;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.08), 0 8px 24px rgba(4, 3, 12, 0.45);
    backdrop-filter: blur(12px);
    transition: border-color 0.26s ease, box-shadow 0.26s ease, transform 0.22s ease;
}

[data-testid="stVerticalBlockBorderWrapper"]:hover {
    border-color: var(--border-glow) !important;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12), 0 10px 30px rgba(139, 92, 246, 0.20), 0 0 16px rgba(34, 211, 238, 0.12);
}

/* Inputs, textareas, selectboxes — dark high-contrast wells with crisp white text */
input, textarea,
[data-baseweb="input"] input,
[data-baseweb="textarea"] textarea,
[data-baseweb="select"] > div {
    background-color: var(--bg-input) !important;
    color: #ffffff !important;
    -webkit-text-fill-color: #ffffff !important;
    border-color: rgba(167, 139, 250, 0.36) !important;
    border-radius: 9px !important;
}

input::placeholder, textarea::placeholder {
    color: var(--text-placeholder) !important;
    -webkit-text-fill-color: var(--text-placeholder) !important;
    opacity: 0.9 !important;
}

input:focus, textarea:focus,
[data-baseweb="select"] > div:focus-within {
    border-color: var(--accent-cyan) !important;
    box-shadow: 0 0 0 2px rgba(34, 211, 238, 0.24) !important;
}

/* Selectbox dropdown menu popovers */
[data-baseweb="popover"],
[data-baseweb="menu"],
[role="listbox"] {
    background-color: #16142a !important;
    border: 1px solid rgba(167, 139, 250, 0.38) !important;
}

[role="option"], [data-baseweb="menu"] li {
    background-color: #16142a !important;
    color: var(--text-primary) !important;
}

[role="option"]:hover, [role="option"][aria-selected="true"], [data-baseweb="menu"] li:hover {
    background-color: rgba(139, 92, 246, 0.32) !important;
    color: #ffffff !important;
}

/* Uniform 16:9 media heights ONLY inside Storyboard grid cards; Preview players keep full cinema size */
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-video) [data-testid="stImage"] img,
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-still) [data-testid="stImage"] img,
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-video) video,
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-still) video {
    height: 205px !important;
    width: 100% !important;
    object-fit: cover !important;
    border-radius: 9px;
    background-color: #0e0c18;
    border: 1px solid rgba(255, 255, 255, 0.08);
}

video {
    max-height: 480px;
    border-radius: 10px;
    background-color: #0e0c18;
}

/* Secondary & default buttons — crisp dark indigo glass */
button[kind="secondary"], .stButton > button:not([kind="primary"]), [data-testid="stFormSubmitButton"] > button:not([kind="primary"]) {
    background: #1c1836 !important;
    color: #f6f4ff !important;
    border: 1px solid rgba(167, 139, 250, 0.42) !important;
    border-radius: 9px !important;
    font-weight: 500 !important;
    transition: all 0.2s ease !important;
}

button[kind="secondary"]:hover, .stButton > button:not([kind="primary"]):hover {
    border-color: var(--accent-cyan) !important;
    background: #252048 !important;
    box-shadow: 0 0 14px rgba(34, 211, 238, 0.20) !important;
}

/* Primary luminous aurora buttons */
button[kind="primary"] {
    background: linear-gradient(135deg, #7c3aed 0%, #2563eb 52%, #0891b2 100%) !important;
    background-size: 180% 180% !important;
    border: 1px solid rgba(196, 181, 253, 0.55) !important;
    color: #ffffff !important;
    font-weight: 600 !important;
    border-radius: 9px !important;
    box-shadow: 0 4px 18px rgba(124, 58, 237, 0.34) !important;
    transition: all 0.24s ease !important;
}

button[kind="primary"]:hover {
    box-shadow: 0 6px 24px rgba(34, 211, 238, 0.38), 0 0 18px rgba(236, 72, 153, 0.26) !important;
    transform: translateY(-1px);
}

/* Prismatic hairline studio banner */
.aurora-banner {
    position: relative;
    background: linear-gradient(125deg, rgba(124,58,237,0.22), rgba(6,182,212,0.14), rgba(236,72,153,0.16));
    background-size: 200% 200%;
    animation: auroraBreath 16s ease infinite;
    border: 1px solid rgba(167, 139, 250, 0.36);
    border-radius: 14px;
    padding: 15px 20px;
    margin-bottom: 14px;
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.12);
}

.aurora-banner::before {
    content: "";
    position: absolute;
    left: 16px;
    right: 16px;
    top: 0;
    height: 2px;
    background: linear-gradient(90deg, #8b5cf6, #22d3ee, #ec4899, #f59e0b);
    border-radius: 999px;
}

.aurora-title {
    font-size: 1.38rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: #f8f6ff !important;
    margin: 0;
}

.aurora-subtitle {
    font-size: 0.86rem;
    color: var(--text-secondary) !important;
    margin-top: 3px;
}

/* Chapter strip & headers */
.chapter-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 8px;
    padding: 10px 14px;
    background: rgba(20, 18, 38, 0.85);
    border: 1px solid rgba(167, 139, 250, 0.28);
    border-radius: 12px;
    margin-bottom: 12px;
}

.chapter-pill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    padding: 4px 11px;
    border-radius: 999px;
    font-size: 0.80rem;
    font-weight: 600;
    background: rgba(34, 30, 62, 0.95);
    border: 1px solid rgba(196, 181, 253, 0.35);
    color: #f6f4ff !important;
}

.chapter-arrow {
    color: #a5b4fc !important;
    font-size: 0.85rem;
    font-weight: 600;
}

.scene-chapter-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 10px 16px;
    margin: 14px 0 10px 0;
    background: linear-gradient(90deg, rgba(139, 92, 246, 0.18), rgba(19, 17, 38, 0.88));
    border-radius: 10px;
    border: 1px solid rgba(167, 139, 250, 0.26);
    color: #f6f4ff !important;
}

.scene-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 10px;
    border-radius: 999px;
    font-size: 0.76rem;
    font-weight: 600;
    color: #f6f4ff !important;
    background: rgba(28, 24, 54, 0.95);
    border: 1px solid rgba(167, 139, 250, 0.42);
}

.card-title {
    font-size: 0.94rem;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    margin-bottom: 3px;
    color: #f8f6ff !important;
}

.card-meta {
    font-size: 0.76rem;
    color: var(--text-secondary) !important;
    font-family: 'JetBrains Mono', monospace;
    margin-bottom: 8px;
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
}

.color-dot {
    display: inline-block;
    width: 10px;
    height: 10px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, 0.55);
    vertical-align: middle;
}

.pill-badge {
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    font-size: 0.71rem;
    font-family: 'JetBrains Mono', monospace;
    background: rgba(139, 92, 246, 0.28);
    border: 1px solid rgba(196, 181, 253, 0.45);
    color: #f3e8ff !important;
}

.pill-cyan {
    background: rgba(6, 182, 212, 0.24);
    border-color: rgba(34, 211, 238, 0.48);
    color: #cffafe !important;
}

.pill-pink {
    background: rgba(236, 72, 153, 0.24);
    border-color: rgba(244, 114, 182, 0.48);
    color: #fce7f3 !important;
}

/* Tabs refinement */
[data-baseweb="tab-list"] {
    gap: 8px;
    border-bottom: 1px solid rgba(167, 139, 250, 0.28);
    padding-bottom: 4px;
}

[data-baseweb="tab"] {
    border-radius: 9px 9px 0 0;
    padding: 9px 16px;
    font-weight: 600;
    color: var(--text-secondary) !important;
}

[aria-selected="true"][data-baseweb="tab"] {
    background: rgba(139, 92, 246, 0.24) !important;
    border-bottom: 2px solid #22d3ee !important;
    color: #ffffff !important;
}

/* Color-coded category containers & section headers */
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-sort) {
    border-left: 5px solid #8b5cf6 !important;
    background: linear-gradient(180deg, rgba(139, 92, 246, 0.10) 0%, rgba(20, 18, 38, 0.92) 100%) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-text) {
    border-left: 5px solid #06b6d4 !important;
    background: linear-gradient(180deg, rgba(6, 182, 212, 0.10) 0%, rgba(16, 22, 40, 0.92) 100%) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-preview) {
    border: 1.5px solid rgba(245, 158, 11, 0.55) !important;
    border-left: 6px solid #f59e0b !important;
    background: linear-gradient(180deg, rgba(245, 158, 11, 0.14) 0%, rgba(22, 16, 32, 0.96) 100%) !important;
    box-shadow: 0 12px 34px rgba(0, 0, 0, 0.52), 0 0 22px rgba(245, 158, 11, 0.14) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-preview) video {
    height: auto !important;
    max-height: 480px !important;
    width: 100% !important;
    object-fit: contain !important;
    border-radius: 10px;
    border: 1px solid rgba(245, 158, 11, 0.42);
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-music) {
    border-left: 5px solid #ec4899 !important;
    background: linear-gradient(180deg, rgba(236, 72, 153, 0.10) 0%, rgba(26, 16, 38, 0.92) 100%) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-export) {
    border-left: 5px solid #10b981 !important;
    background: linear-gradient(180deg, rgba(16, 185, 129, 0.10) 0%, rgba(15, 25, 36, 0.92) 100%) !important;
}

.cat-header-box {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin-bottom: 10px;
    border-radius: 9px;
}

[data-testid="stSidebar"] .cat-header-box {
    flex-direction: column;
    align-items: flex-start;
    gap: 6px;
    padding: 8px 10px;
}

.cat-pill {
    display: inline-block;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 0.70rem;
    font-weight: 700;
    letter-spacing: 0.05em;
    font-family: 'JetBrains Mono', monospace;
    color: #ffffff !important;
    white-space: nowrap;
}

[data-testid="stSidebar"] .cat-pill {
    font-size: 0.65rem;
    max-width: 100%;
    white-space: normal;
}

/* Unmistakable Video vs Still card identification */
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-video) {
    border-top: 3px solid #22d3ee !important;
}

[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-still) {
    border-top: 3px dashed #f59e0b !important;
    border-color: rgba(245, 158, 11, 0.45) !important;
}

.pill-video {
    background: #0891b2 !important;
    border-color: #67e8f9 !important;
    color: #ffffff !important;
    font-weight: 700;
}

.pill-still {
    background: #d97706 !important;
    border-color: #fde68a !important;
    color: #ffffff !important;
    font-weight: 700;
}

.pill-muted {
    background: rgba(185, 28, 28, 0.85) !important;
    border-color: #fca5a5 !important;
    color: #ffffff !important;
    font-weight: 700;
}

/* Preview playback queue strip inside Preview Module */
.preview-queue-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 8px 11px;
    margin: 8px 0 10px 0;
    background: rgba(12, 10, 24, 0.76);
    border: 1px solid rgba(245, 158, 11, 0.34);
    border-radius: 10px;
}

.pq-chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 3px 9px;
    border-radius: 999px;
    font-size: 0.75rem;
    font-weight: 600;
    background: rgba(8, 145, 178, 0.24);
    border: 1px solid rgba(34, 211, 238, 0.55);
    color: #ecfeff !important;
}

.pq-chip-still {
    background: rgba(217, 119, 6, 0.24);
    border: 1px dashed rgba(245, 158, 11, 0.65);
    color: #fef3c7 !important;
}

.pq-arrow {
    color: #fbbf24 !important;
    font-size: 0.82rem;
    font-weight: 700;
}

.pq-scene-dot {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    display: inline-block;
    border: 1px solid rgba(255, 255, 255, 0.55);
}

.card-zone-label {
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    padding: 3px 8px;
    margin: 6px 0 4px 0;
    border-radius: 6px;
    font-family: 'JetBrains Mono', monospace;
}

.card-zone-sort {
    border-left: 3px solid #8b5cf6;
    background: rgba(139, 92, 246, 0.16);
    color: #e9d5ff !important;
}

.card-zone-text {
    border-left: 3px solid #06b6d4;
    background: rgba(6, 182, 212, 0.16);
    color: #cffafe !important;
}

.card-zone-meta {
    border-left: 3px solid #f59e0b;
    background: rgba(245, 158, 11, 0.15);
    color: #fef3c7 !important;
}

/* Pro NLE Scène-Studio: Pipeline Header, SORT vs PREVIEW Bridge & Broadcast Monitor */
.studio-pipeline-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 10px 16px;
    margin-bottom: 12px;
    border-radius: 12px;
    background: rgba(13, 14, 28, 0.94);
    border: 1px solid rgba(148, 163, 184, 0.24);
    box-shadow: inset 0 1px 0 rgba(255, 255, 255, 0.06), 0 6px 20px rgba(0, 0, 0, 0.42);
}

.sp-step {
    display: inline-flex;
    align-items: center;
    gap: 9px;
    padding: 6px 12px;
    border-radius: 9px;
    font-size: 0.80rem;
    font-weight: 600;
}

.sp-step-sort {
    background: rgba(139, 92, 246, 0.14);
    border: 1px solid rgba(139, 92, 246, 0.48);
    color: #ede9fe !important;
}

.sp-step-preview {
    background: rgba(245, 158, 11, 0.14);
    border: 1px solid rgba(245, 158, 11, 0.50);
    color: #fef3c7 !important;
}

.sp-code {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.06em;
    padding: 2px 7px;
    border-radius: 5px;
    color: #ffffff !important;
}

.sp-code-sort {
    background: #7c3aed;
}

.sp-code-preview {
    background: #d97706;
}

.sp-link {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.74rem;
    color: #67e8f9 !important;
    padding: 4px 11px;
    border-radius: 999px;
    background: rgba(6, 182, 212, 0.12);
    border: 1px solid rgba(34, 211, 238, 0.36);
}

.sp-led-cyan {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #22d3ee;
    box-shadow: 0 0 8px #22d3ee;
    display: inline-block;
}

.zone-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    padding: 11px 14px;
    margin-bottom: 12px;
    border-radius: 10px;
    border: 1px solid rgba(255, 255, 255, 0.08);
}

.zone-header-sort {
    border-left: 4px solid #8b5cf6;
    background: linear-gradient(90deg, rgba(139, 92, 246, 0.18), rgba(20, 18, 38, 0.85));
}

.zone-header-preview {
    border-left: 4px solid #f59e0b;
    background: linear-gradient(90deg, rgba(245, 158, 11, 0.18), rgba(22, 16, 32, 0.88));
}

.zone-left {
    display: flex;
    align-items: center;
    gap: 12px;
    min-width: 0;
}

.zone-code-badge {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.76rem;
    font-weight: 700;
    letter-spacing: 0.07em;
    padding: 5px 10px;
    border-radius: 7px;
    color: #ffffff !important;
    white-space: nowrap;
}

.zone-code-sort {
    background: linear-gradient(135deg, #7c3aed, #0891b2);
    box-shadow: 0 2px 10px rgba(124, 58, 237, 0.36);
}

.zone-code-preview {
    background: linear-gradient(135deg, #d97706, #ea580c);
    box-shadow: 0 2px 10px rgba(217, 119, 6, 0.36);
}

.zone-title {
    font-size: 1.02rem;
    font-weight: 700;
    color: #ffffff !important;
    letter-spacing: -0.01em;
}

.zone-sub {
    font-size: 0.80rem;
    color: #d4cef2 !important;
    margin-top: 2px;
}

.zone-right-pill {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.73rem;
    font-weight: 700;
    padding: 4px 11px;
    border-radius: 999px;
    background: rgba(10, 9, 20, 0.75);
    border: 1px solid rgba(255, 255, 255, 0.18);
    color: #f8f6ff !important;
    white-space: nowrap;
}

.sort-preview-bridge {
    display: flex;
    align-items: center;
    gap: 12px;
    margin: 14px 4px;
    padding: 8px 14px;
    border-radius: 10px;
    background: linear-gradient(90deg, rgba(139, 92, 246, 0.12), rgba(34, 211, 238, 0.14), rgba(245, 158, 11, 0.14));
    border: 1px solid rgba(34, 211, 238, 0.32);
}

.bridge-line {
    flex: 1;
    height: 1px;
    background: linear-gradient(90deg, rgba(139, 92, 246, 0.6), rgba(34, 211, 238, 0.8), rgba(245, 158, 11, 0.6));
}

.bridge-pill {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.73rem;
    font-weight: 700;
    letter-spacing: 0.04em;
    color: #ecfeff !important;
    background: rgba(11, 14, 28, 0.92);
    border: 1px solid rgba(34, 211, 238, 0.48);
    padding: 4px 12px;
    border-radius: 999px;
    white-space: nowrap;
}

.preview-settings-label {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.72rem;
    font-weight: 700;
    letter-spacing: 0.07em;
    color: #fbbf24 !important;
    padding: 5px 10px;
    margin: 10px 0 8px 0;
    border-left: 3px solid #f59e0b;
    background: rgba(245, 158, 11, 0.10);
    border-radius: 0 6px 6px 0;
}

.monitor-topbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin: 10px 0 6px 0;
    border-radius: 9px 9px 0 0;
    background: #0c0e1c;
    border: 1px solid rgba(245, 158, 11, 0.42);
    border-bottom: none;
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.75rem;
}

.monitor-status-live {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: #6ee7b7 !important;
    font-weight: 700;
}

.monitor-led-live {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #10b981;
    box-shadow: 0 0 9px #10b981;
    display: inline-block;
}

.monitor-led-standby {
    width: 8px;
    height: 8px;
    border-radius: 50%;
    background: #f59e0b;
    box-shadow: 0 0 9px #f59e0b;
    display: inline-block;
}

.monitor-standby {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 8px;
    padding: 28px 20px;
    margin-top: 8px;
    border-radius: 10px;
    background: radial-gradient(circle at center, rgba(245, 158, 11, 0.08) 0%, rgba(9, 10, 20, 0.96) 72%);
    border: 1px dashed rgba(245, 158, 11, 0.45);
}

.monitor-standby-title {
    font-size: 0.95rem;
    font-weight: 700;
    color: #fef3c7 !important;
}

.monitor-standby-meta {
    font-family: 'JetBrains Mono', monospace;
    font-size: 0.78rem;
    color: #d4cef2 !important;
}
</style>
"""

_CATEGORY_META: dict[str, tuple[str, str, str]] = {
    "sort": ("SORTEREN & VOLGORDE", "#8b5cf6", "rgba(139, 92, 246, 0.16)"),
    "text": ("TEKST & AI-BESCHRIJVING", "#06b6d4", "rgba(6, 182, 212, 0.16)"),
    "preview": ("PREVIEW & STILLS-MIX", "#f59e0b", "rgba(245, 158, 11, 0.16)"),
    "music": ("MUZIEK, SCANNER & REGIE", "#ec4899", "rgba(236, 72, 153, 0.16)"),
    "export": ("EXPORT & OPSLAAN", "#10b981", "rgba(16, 185, 129, 0.16)"),
}


def render_category_header(category: str, icon: str, title: str, subtitle: str = "") -> str:
    tag, col, bg = _CATEGORY_META.get(category, _CATEGORY_META["sort"])
    sub_html = f"<div style='font-size:0.79rem;color:#d4cef2;margin-top:2px;'>{escape(subtitle)}</div>" if subtitle else ""
    return (
        f"<div class='cat-header-box cat-marker-{escape(category)}' "
        f"style='border-left:4px solid {col};background:{bg};'>"
        f"<div>"
        f"<div style='font-weight:700;font-size:0.96rem;color:#ffffff;'>{escape(icon)} {escape(title)}</div>"
        f"{sub_html}"
        f"</div>"
        f"<span class='cat-pill' style='background:{col};'>{escape(tag)}</span>"
        f"</div>"
    )


def render_zone_header(
    zone_code: str,
    zone_kind: str,
    title: str,
    subtitle: str = "",
    right_badge: str = "",
) -> str:
    kind = "preview" if zone_kind == "preview" else "sort"
    sub_html = f"<div class='zone-sub'>{escape(subtitle)}</div>" if subtitle else ""
    right_html = f"<span class='zone-right-pill'>{escape(right_badge)}</span>" if right_badge else ""
    return (
        f"<div class='zone-header zone-header-{kind} cat-marker-{kind}'>"
        f"<div class='zone-left'>"
        f"<span class='zone-code-badge zone-code-{kind}'>{escape(zone_code)}</span>"
        f"<div>"
        f"<div class='zone-title'>{escape(title)}</div>"
        f"{sub_html}"
        f"</div>"
        f"</div>"
        f"{right_html}"
        f"</div>"
    )


def render_studio_pipeline_bar(
    scene_count: int,
    total_clips: int,
    active_scene_label: str,
    active_preview_clips: int,
    muted_preview_clips: int,
    est_sec: float,
) -> str:
    sc_txt = escape(active_scene_label or "Alle Scènes")
    return (
        "<div class='studio-pipeline-bar'>"
        "<div class='sp-step sp-step-sort'>"
        "<span class='sp-code sp-code-sort'>01 · SORT</span>"
        f"<span>{scene_count} scènes · {total_clips} clips ordenen, benoemen &amp; beschrijven</span>"
        "</div>"
        "<span class='sp-link'>"
        "<span class='sp-led-cyan'></span>"
        f"<span>ACTIEF: {sc_txt}</span>"
        "</span>"
        "<div class='sp-step sp-step-preview'>"
        "<span class='sp-code sp-code-preview'>02 · PREVIEW</span>"
        f"<span>{active_preview_clips} klaar · {muted_preview_clips} gemute · ~{est_sec:.1f}s</span>"
        "</div>"
        "</div>"
    )


def render_sort_preview_bridge(
    active_scene_label: str,
    active_count: int,
    muted_count: int,
) -> str:
    sc_txt = escape(active_scene_label or "Alle Scènes")
    return (
        "<div class='sort-preview-bridge'>"
        "<span class='sp-code sp-code-sort'>SORT</span>"
        "<div class='bridge-line'></div>"
        "<span class='bridge-pill'>"
        f"▼ LIVE GESYNCT MET PREVIEW · {sc_txt} ({active_count} actief / {muted_count} gemute)"
        "</span>"
        "<div class='bridge-line'></div>"
        "<span class='sp-code sp-code-preview'>PREVIEW</span>"
        "</div>"
    )


def inject_theme(st_module: Any) -> None:
    """Inject the high-contrast Obsidian Aurora theme CSS into Streamlit."""
    st_module.markdown(OBSIDIAN_AURORA_CSS, unsafe_allow_html=True)


def render_banner(title: str, subtitle: str) -> str:
    return (
        f"<div class='aurora-banner'>"
        f"<div class='aurora-title'>{escape(title)}</div>"
        f"<div class='aurora-subtitle'>{escape(subtitle)}</div>"
        f"</div>"
    )


def render_scene_chip(name: str, color: str = "#8b5cf6") -> str:
    if not name or not name.strip():
        return "<span class='scene-chip' style='border-color:rgba(212,206,242,0.28);color:#d4cef2;'>⚪ Geen scène</span>"
    col = color if (color and color.startswith("#") and len(color) == 7) else "#8b5cf6"
    return (
        f"<span class='scene-chip' style='border-color:{col};'>"
        f"<span class='color-dot' style='background:{col};'></span>"
        f"{escape(name.strip())}"
        f"</span>"
    )


def render_chapter_strip(scenes: list[dict[str, Any]], counts_by_name: dict[str, int]) -> str:
    if not scenes:
        return (
            "<div class='chapter-strip'>"
            "<span style='color:#d4cef2;font-size:0.84rem;'>Nog geen scènes in je collectie — gebruik <b>Add scene</b> op een clip of voeg hieronder een nieuw hoofdstuk toe.</span>"
            "</div>"
        )
    parts: list[str] = ["<div class='chapter-strip'>"]
    for idx, sc in enumerate(scenes, start=1):
        name = sc["name"]
        col = sc.get("color") or "#8b5cf6"
        cnt = counts_by_name.get(name, 0)
        parts.append(
            f"<span class='chapter-pill' style='border-color:{col};'>"
            f"<span class='color-dot' style='background:{col};'></span>"
            f"<span>{idx}. {escape(name)}</span>"
            f"<span style='color:#d4cef2;font-size:0.74rem;'>({cnt})</span>"
            f"</span>"
        )
        if idx < len(scenes):
            parts.append("<span class='chapter-arrow'>→</span>")
    unassigned = counts_by_name.get("", 0)
    if unassigned > 0:
        parts.append(
            f"<span class='chapter-arrow'>•</span>"
            f"<span class='chapter-pill' style='border-style:dashed;border-color:rgba(212,206,242,0.38);'>"
            f"Niet ingedeeld ({unassigned})</span>"
        )
    parts.append("</div>")
    return "".join(parts)


def render_chapter_header(
    chapter_idx: int | None,
    name: str,
    color: str,
    clip_count: int,
    total_dur_sec: float,
) -> str:
    col = color if (color and color.startswith("#") and len(color) == 7) else "#8b5cf6"
    prefix = f"{chapter_idx}. " if chapter_idx is not None else ""
    return (
        f"<div class='scene-chapter-header' style='border-left:4px solid {col};'>"
        f"<div style='display:flex;align-items:center;gap:10px;font-weight:700;font-size:1.0rem;color:#f8f6ff;'>"
        f"<span class='color-dot' style='background:{col};width:12px;height:12px;'></span>"
        f"<span>{escape(prefix + name)}</span>"
        f"</div>"
        f"<div style='font-size:0.82rem;color:#d4cef2;font-family:\"JetBrains Mono\",monospace;'>"
        f"{clip_count} clips • {round(total_dur_sec, 1)}s video"
        f"</div>"
        f"</div>"
    )


def style_psychedelic_figure(fig: Any, title: str = "", height: int = 340) -> Any:
    """Apply crisp high-contrast Obsidian Aurora styling to a Plotly figure."""
    fig.update_layout(
        title=dict(text=title, font=dict(color="#f6f4ff", size=14)),
        height=height,
        margin=dict(l=42, r=20, t=42 if title else 20, b=36),
        paper_bgcolor="rgba(16, 14, 32, 0.92)",
        plot_bgcolor="rgba(10, 9, 20, 0.96)",
        font=dict(color="#e5e0ff", family="Inter, sans-serif", size=11),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f6f4ff"),
        ),
        xaxis=dict(
            gridcolor="rgba(167, 139, 250, 0.16)",
            zerolinecolor="rgba(167, 139, 250, 0.28)",
            tickfont=dict(color="#d4cef2"),
            title_font=dict(color="#f6f4ff"),
        ),
        yaxis=dict(
            gridcolor="rgba(167, 139, 250, 0.16)",
            zerolinecolor="rgba(167, 139, 250, 0.28)",
            tickfont=dict(color="#d4cef2"),
            title_font=dict(color="#f6f4ff"),
        ),
    )
    return fig
