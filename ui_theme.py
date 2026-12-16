"""HyperFrames-inspired high-contrast dark studio UI theme & Plotly chart styling."""
from __future__ import annotations

from html import escape
from typing import Any

OBSIDIAN_AURORA_CSS = """
<style>
@import url('https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;500;600&family=Inter:wght@400;500;600;700&display=swap');

:root {
    --bg-obsidian: #09090b;
    --bg-surface: #111114;
    --bg-surface-2: #18181d;
    --bg-card: #111114;
    --bg-input: #141418;
    --border-subtle: #222228;
    --border-light: #303038;
    --border-glow: #22d3ee;
    --accent-blue: #3b82f6;
    --accent-cyan: #22d3ee;
    --accent-green: #22c55e;
    --accent-amber: #f59e0b;
    --accent-red: #ef4444;
    --text-primary: #f4f4f5;
    --text-secondary: #a1a1aa;
    --text-placeholder: #71717a;
}

@keyframes auroraBreath {
    0%   { opacity: 0.96; }
    50%  { opacity: 1.0; }
    100% { opacity: 0.96; }
}

/* Flat HyperFrames dark base & high-contrast typography */
html, body, .stApp {
    background-color: var(--bg-obsidian) !important;
    color: var(--text-primary) !important;
    font-family: 'Inter', -apple-system, BlinkMacSystemFont, sans-serif;
}

.stApp {
    background-image: none !important;
}

[data-testid="stDecoration"] {
    display: none !important;
}

/* Prevent jarring black/dark fade during brief Streamlit fragment/widget updates */
[data-stale="true"],
[data-testid="stVerticalBlock"] [data-stale="true"] {
    opacity: 0.90 !important;
    transition: opacity 0.12s ease !important;
}

header[data-testid="stHeader"] {
    background: rgba(9, 9, 11, 0.86) !important;
    backdrop-filter: blur(8px) !important;
    height: 2.75rem !important;
    min-height: 2.75rem !important;
    border-bottom: 1px solid rgba(34, 34, 40, 0.65) !important;
}

header[data-testid="stHeader"] [data-testid="stToolbar"] {
    top: 0.2rem !important;
    right: 0.75rem !important;
}

[data-testid="stAppViewContainer"] .main .block-container,
[data-testid="stMainBlockContainer"],
.block-container {
    padding-top: 3.6rem !important;
    padding-bottom: 1.5rem !important;
    max-width: 1580px !important;
}

/* Eliminate low-contrast gray text anywhere in main view or sidebar */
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

/* Flat HyperFrames sidebar */
[data-testid="stSidebar"] {
    background: #0c0c0f !important;
    border-right: 1px solid var(--border-subtle) !important;
}

[data-testid="stSidebar"] * {
    color: var(--text-primary);
}

/* Flat minimal HyperFrames containers — borders over heavy shadows */
[data-testid="stVerticalBlockBorderWrapper"] {
    background: var(--bg-card) !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: 10px !important;
    box-shadow: none !important;
    transition: border-color 0.18s ease;
}

[data-testid="stVerticalBlockBorderWrapper"]:hover {
    border-color: var(--border-light) !important;
}

/* Inputs, textareas, selectboxes — crisp dark wells */
input, textarea,
[data-baseweb="input"] input,
[data-baseweb="textarea"] textarea,
[data-baseweb="select"] > div {
    background-color: var(--bg-input) !important;
    color: #f5f5f5 !important;
    -webkit-text-fill-color: #f5f5f5 !important;
    border-color: var(--border-subtle) !important;
    border-radius: 6px !important;
}

input::placeholder, textarea::placeholder {
    color: var(--text-placeholder) !important;
    -webkit-text-fill-color: var(--text-placeholder) !important;
    opacity: 0.9 !important;
}

input:focus, textarea:focus,
[data-baseweb="select"] > div:focus-within {
    border-color: var(--accent-cyan) !important;
    box-shadow: 0 0 0 1px rgba(34, 211, 238, 0.35) !important;
}

/* Selectbox dropdown popovers */
[data-baseweb="popover"],
[data-baseweb="menu"],
[role="listbox"] {
    background-color: #141414 !important;
    border: 1px solid var(--border-light) !important;
}

[role="option"], [data-baseweb="menu"] li {
    background-color: #141414 !important;
    color: var(--text-primary) !important;
}

[role="option"]:hover, [role="option"][aria-selected="true"], [data-baseweb="menu"] li:hover {
    background-color: #1f2937 !important;
    color: #ffffff !important;
}

/* Full-width, crisp media rendering inside Storyboard grid cards (Streamlit 1.50+ st-key & legacy wrappers) */
div[class*="st-key-sb_card_"] [data-testid="stFullScreenFrame"],
div[class*="st-key-sb_card_"] [data-testid="stImage"],
div[class*="st-key-sb_card_"] [data-testid="stImageContainer"],
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stFullScreenFrame"],
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stImage"],
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stImageContainer"] {
    width: 100% !important;
    max-width: 100% !important;
}

div[class*="st-key-sb_card_"] [data-testid="stImage"] img,
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stImage"] img {
    width: 100% !important;
    max-width: 100% !important;
    height: auto !important;
    max-height: 240px !important;
    object-fit: cover !important;
    border-radius: 8px !important;
    display: block !important;
    background-color: #050505;
    border: 1px solid var(--border-subtle);
}

div[class*="st-key-sb_card_"] [data-testid="stVideo"],
div[class*="st-key-sb_card_"] [data-testid="stVideo"] video,
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stVideo"],
[data-testid="stVerticalBlock"]:has(> [data-testid="stElementContainer"] .vault-card-marker) [data-testid="stVideo"] video {
    width: 100% !important;
    max-height: 240px !important;
    object-fit: cover;
    border-radius: 8px !important;
    background-color: #050505;
    border: 1px solid var(--border-subtle);
}

video {
    max-height: 460px;
    border-radius: 8px;
    background-color: #050505;
}

/* Flat crisp buttons */
button[kind="secondary"], .stButton > button:not([kind="primary"]), [data-testid="stFormSubmitButton"] > button:not([kind="primary"]) {
    background: var(--bg-surface-2) !important;
    color: #f5f5f5 !important;
    border: 1px solid var(--border-subtle) !important;
    border-radius: 6px !important;
    font-weight: 500 !important;
    transition: border-color 0.16s ease, background 0.16s ease !important;
}

button[kind="secondary"]:hover, .stButton > button:not([kind="primary"]):hover {
    border-color: var(--accent-cyan) !important;
    background: #202020 !important;
}

/* Primary action buttons */
button[kind="primary"] {
    background: #0891b2 !important;
    border: 1px solid #22d3ee !important;
    color: #ffffff !important;
    font-weight: 600 !important;
    border-radius: 6px !important;
    box-shadow: none !important;
    transition: background 0.16s ease !important;
}

button[kind="primary"]:hover {
    background: #06b6d4 !important;
}

/* Compact HyperFrames header banner */
.aurora-banner {
    position: relative;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-left: 3px solid var(--accent-cyan);
    border-radius: 8px;
    padding: 10px 14px;
    margin-bottom: 10px;
    animation: auroraBreath 16s ease infinite;
}

.aurora-title {
    font-size: 1.15rem;
    font-weight: 600;
    letter-spacing: -0.015em;
    color: #f5f5f5 !important;
    margin: 0;
}

.aurora-subtitle {
    font-size: 0.80rem;
    color: var(--text-secondary) !important;
    margin-top: 2px;
}

/* Active Clip Inspector Frame */
[data-testid="stVerticalBlockBorderWrapper"]:has(.active-clip-marker) {
    background: #11161b !important;
    border: 1.5px solid var(--accent-cyan) !important;
}

.active-clip-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin-bottom: 10px;
    border-radius: 6px;
    background: #0d1d24;
    border: 1px solid rgba(34, 211, 238, 0.45);
}

.active-clip-left {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
    flex-wrap: wrap;
}

.active-clip-pill {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border-radius: 4px;
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.70rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    background: #22d3ee;
    color: #04131a !important;
}

.active-clip-name {
    font-weight: 600;
    font-size: 0.90rem;
    color: #ffffff !important;
}

.active-clip-meta {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.74rem;
    color: #a5f3fc !important;
}

/* Chapter strip & headers */
.chapter-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
    padding: 8px 12px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
    border-radius: 8px;
    margin-bottom: 10px;
}

.chapter-pill {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px;
    border-radius: 6px;
    font-size: 0.76rem;
    font-weight: 600;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-subtle);
    color: #f5f5f5 !important;
}

.chapter-arrow {
    color: var(--text-secondary) !important;
    font-size: 0.80rem;
}

.scene-chapter-header {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 8px 12px;
    margin: 12px 0 8px 0;
    background: var(--bg-surface);
    border-radius: 8px;
    border: 1px solid var(--border-subtle);
    color: #f5f5f5 !important;
}

.scene-chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 0.74rem;
    font-weight: 600;
    color: #f5f5f5 !important;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-subtle);
}

.card-title {
    font-size: 0.90rem;
    font-weight: 600;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    margin-bottom: 3px;
    color: #f5f5f5 !important;
}

.card-meta {
    font-size: 0.74rem;
    color: var(--text-secondary) !important;
    font-family: 'IBM Plex Mono', monospace;
    margin-bottom: 6px;
    display: flex;
    align-items: center;
    gap: 6px;
    flex-wrap: wrap;
}

.color-dot {
    display: inline-block;
    width: 9px;
    height: 9px;
    border-radius: 50%;
    border: 1px solid rgba(255, 255, 255, 0.45);
    vertical-align: middle;
}

.pill-badge {
    display: inline-block;
    padding: 2px 7px;
    border-radius: 4px;
    font-size: 0.69rem;
    font-family: 'IBM Plex Mono', monospace;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-subtle);
    color: #e5e5e5 !important;
}

.pill-cyan {
    background: rgba(34, 211, 238, 0.14);
    border-color: rgba(34, 211, 238, 0.45);
    color: #cffafe !important;
}

.pill-pink {
    background: rgba(59, 130, 246, 0.14);
    border-color: rgba(59, 130, 246, 0.45);
    color: #dbeafe !important;
}

/* Tabs refinement */
[data-baseweb="tab-list"] {
    gap: 6px;
    border-bottom: 1px solid var(--border-subtle);
    padding-bottom: 4px;
}

[data-baseweb="tab"] {
    border-radius: 6px 6px 0 0;
    padding: 8px 14px;
    font-weight: 600;
    color: var(--text-secondary) !important;
}

[aria-selected="true"][data-baseweb="tab"] {
    background: var(--bg-surface-2) !important;
    border-bottom: 2px solid var(--accent-cyan) !important;
    color: #ffffff !important;
}

/* Subtle flat left-accent markers */
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-sort) {
    border-left: 3px solid var(--accent-blue) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-text) {
    border-left: 3px solid var(--accent-cyan) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-preview) {
    border: 1px solid var(--border-light) !important;
    border-left: 3px solid var(--accent-amber) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-preview) video {
    height: auto !important;
    max-height: 460px !important;
    width: 100% !important;
    object-fit: contain !important;
    border-radius: 8px;
    border: 1px solid var(--border-subtle);
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-music) {
    border-left: 3px solid var(--accent-green) !important;
}
[data-testid="stVerticalBlockBorderWrapper"]:has(.cat-marker-export) {
    border-left: 3px solid var(--accent-green) !important;
}

.cat-header-box {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 6px 9px;
    margin-bottom: 8px;
    border-radius: 6px;
    background: #141418;
    border: 1px solid var(--border-subtle);
}

[data-testid="stSidebar"] .cat-header-box {
    flex-direction: column;
    align-items: flex-start;
    gap: 4px;
    padding: 6px 8px;
}

.cat-pill {
    display: inline-block;
    padding: 2px 6px;
    border-radius: 4px;
    font-size: 0.63rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    font-family: 'IBM Plex Mono', monospace;
    color: var(--text-secondary) !important;
    background: rgba(255, 255, 255, 0.05) !important;
    border: 1px solid var(--border-subtle);
    white-space: nowrap;
}

[data-testid="stSidebar"] .cat-pill {
    font-size: 0.61rem;
    max-width: 100%;
    white-space: normal;
}

/* Video vs Still card top edge */
[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-video) {
    border-top: 2px solid var(--accent-cyan) !important;
}

[data-testid="stVerticalBlockBorderWrapper"]:has(.media-marker-still) {
    border-top: 2px dashed var(--accent-amber) !important;
}

.pill-video {
    background: rgba(34, 211, 238, 0.16) !important;
    border-color: rgba(34, 211, 238, 0.55) !important;
    color: #cffafe !important;
    font-weight: 600;
}

.pill-still {
    background: rgba(245, 158, 11, 0.16) !important;
    border-color: rgba(245, 158, 11, 0.55) !important;
    color: #fef3c7 !important;
    font-weight: 600;
}

.pill-muted {
    background: rgba(239, 68, 68, 0.22) !important;
    border-color: rgba(239, 68, 68, 0.6) !important;
    color: #fecaca !important;
    font-weight: 600;
}

/* Preview playback queue strip */
.preview-queue-strip {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 5px;
    padding: 7px 10px;
    margin: 6px 0 8px 0;
    background: #0f0f0f;
    border: 1px solid var(--border-subtle);
    border-radius: 6px;
}

.pq-chip {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    padding: 2px 8px;
    border-radius: 4px;
    font-size: 0.72rem;
    font-weight: 500;
    background: var(--bg-surface-2);
    border: 1px solid rgba(34, 211, 238, 0.40);
    color: #e5e5e5 !important;
}

.pq-chip-still {
    background: rgba(245, 158, 11, 0.10);
    border: 1px dashed rgba(245, 158, 11, 0.50);
    color: #fde68a !important;
}

.pq-arrow {
    color: var(--text-secondary) !important;
    font-size: 0.78rem;
}

.pq-scene-dot {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    display: inline-block;
}

.card-zone-label {
    font-size: 0.69rem;
    font-weight: 600;
    letter-spacing: 0.04em;
    padding: 3px 7px;
    margin: 6px 0 4px 0;
    border-radius: 4px;
    font-family: 'IBM Plex Mono', monospace;
}

.card-zone-sort {
    border-left: 2px solid var(--accent-blue);
    background: rgba(59, 130, 246, 0.10);
    color: #dbeafe !important;
}

.card-zone-text {
    border-left: 2px solid var(--accent-cyan);
    background: rgba(34, 211, 238, 0.10);
    color: #cffafe !important;
}

.card-zone-meta {
    border-left: 2px solid var(--accent-amber);
    background: rgba(245, 158, 11, 0.10);
    color: #fef3c7 !important;
}

/* Compact HyperFrames Studio Pipeline Header & Zone Headers */
.studio-pipeline-bar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin-bottom: 10px;
    border-radius: 8px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
}

.sp-step {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    padding: 4px 9px;
    border-radius: 6px;
    font-size: 0.78rem;
    font-weight: 500;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-subtle);
    color: var(--text-primary) !important;
}

.sp-code {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.69rem;
    font-weight: 600;
    letter-spacing: 0.05em;
    padding: 2px 6px;
    border-radius: 4px;
    color: #ffffff !important;
}

.sp-code-sort {
    background: #2563eb;
}

.sp-code-preview {
    background: #d97706;
}

.sp-link {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.72rem;
    color: #cffafe !important;
    padding: 3px 10px;
    border-radius: 4px;
    background: rgba(34, 211, 238, 0.12);
    border: 1px solid rgba(34, 211, 238, 0.35);
}

.sp-led-cyan {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #22d3ee;
    display: inline-block;
}

.zone-header {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 8px 12px;
    margin-bottom: 10px;
    border-radius: 6px;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-subtle);
}

.zone-header-sort {
    border-left: 3px solid var(--accent-blue);
}

.zone-header-preview {
    border-left: 3px solid var(--accent-amber);
}

.zone-left {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
}

.zone-code-badge {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.72rem;
    font-weight: 600;
    letter-spacing: 0.05em;
    padding: 4px 8px;
    border-radius: 4px;
    color: #ffffff !important;
    white-space: nowrap;
}

.zone-code-sort {
    background: #2563eb;
}

.zone-code-preview {
    background: #d97706;
}

.zone-title {
    font-size: 0.96rem;
    font-weight: 600;
    color: #ffffff !important;
}

.zone-sub {
    font-size: 0.77rem;
    color: var(--text-secondary) !important;
    margin-top: 1px;
}

.zone-right-pill {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.71rem;
    font-weight: 600;
    padding: 3px 9px;
    border-radius: 4px;
    background: var(--bg-obsidian);
    border: 1px solid var(--border-subtle);
    color: var(--text-primary) !important;
    white-space: nowrap;
}

.sort-preview-bridge {
    display: flex;
    align-items: center;
    gap: 10px;
    margin: 10px 0;
    padding: 6px 12px;
    border-radius: 6px;
    background: var(--bg-surface);
    border: 1px solid var(--border-subtle);
}

.bridge-line {
    flex: 1;
    height: 1px;
    background: var(--border-subtle);
}

.bridge-pill {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.71rem;
    font-weight: 600;
    color: #cffafe !important;
    background: var(--bg-surface-2);
    border: 1px solid var(--border-light);
    padding: 3px 10px;
    border-radius: 4px;
    white-space: nowrap;
}

.preview-settings-label {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.70rem;
    font-weight: 600;
    letter-spacing: 0.05em;
    color: #fbbf24 !important;
    padding: 4px 9px;
    margin: 8px 0 6px 0;
    border-left: 2px solid var(--accent-amber);
    background: rgba(245, 158, 11, 0.08);
    border-radius: 0 4px 4px 0;
}

.monitor-topbar {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    padding: 7px 11px;
    margin: 8px 0 5px 0;
    border-radius: 6px 6px 0 0;
    background: #0f0f0f;
    border: 1px solid var(--border-subtle);
    border-bottom: none;
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.73rem;
}

.monitor-status-live {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: #4ade80 !important;
    font-weight: 600;
}

.monitor-led-live {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #22c55e;
    display: inline-block;
}

.monitor-led-standby {
    width: 7px;
    height: 7px;
    border-radius: 50%;
    background: #f59e0b;
    display: inline-block;
}

.monitor-standby {
    display: flex;
    flex-direction: column;
    align-items: center;
    justify-content: center;
    text-align: center;
    gap: 6px;
    padding: 20px 16px;
    margin-top: 6px;
    border-radius: 8px;
    background: #0f0f0f;
    border: 1px dashed var(--border-light);
}

.monitor-standby-title {
    font-size: 0.90rem;
    font-weight: 600;
    color: #fde68a !important;
}

.monitor-standby-meta {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.75rem;
    color: var(--text-secondary) !important;
}

.studio-brand {
    padding: 2px 0 4px 0;
}

.studio-brand-title {
    font-size: 1.15rem;
    font-weight: 700;
    letter-spacing: -0.02em;
    color: #f4f4f5 !important;
}

.studio-brand-sub {
    font-size: 0.74rem;
    color: var(--text-secondary) !important;
    margin-top: 1px;
}

.sidebar-stat-strip {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    padding: 5px 9px;
    margin: 4px 0 8px 0;
    border-radius: 6px;
    background: #141418;
    border: 1px solid var(--border-subtle);
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.72rem;
    color: #d4d4d8 !important;
}

.sync-status-row {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.72rem;
    color: var(--text-secondary) !important;
    margin-bottom: 6px;
}

.sync-dot-on {
    color: #22c55e !important;
    font-weight: 600;
}

.sync-dot-off {
    color: #71717a !important;
}

.vault-card-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 6px;
}

.vault-card-name {
    font-size: 0.86rem;
    font-weight: 600;
    color: #f4f4f5 !important;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    flex: 1;
    min-width: 0;
}

.vault-card-badge {
    font-family: 'IBM Plex Mono', monospace;
    font-size: 0.69rem;
    font-weight: 600;
    padding: 2px 6px;
    border-radius: 4px;
    flex-shrink: 0;
    background: #18181d;
    border: 1px solid var(--border-subtle);
    color: #a1a1aa !important;
}

.vault-card-badge.is-vid {
    border-color: rgba(34, 211, 238, 0.42);
    color: #67e8f9 !important;
}

.vault-card-badge.is-still {
    border-color: rgba(245, 158, 11, 0.45);
    color: #fde68a !important;
}

.vault-card-badge.is-muted {
    border-color: rgba(239, 68, 68, 0.55);
    color: #fca5a5 !important;
}

.vault-prompt-snippet {
    font-size: 0.76rem;
    line-height: 1.45em;
    min-height: 1.45em;
    max-height: 1.45em;
    height: 1.45em;
    color: var(--text-secondary) !important;
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
    margin: 4px 0;
}

div[class*="st-key-sb_card_"] [data-testid="stAlert"] {
    width: 100%;
    border-radius: 8px;
}
</style>
"""

_CATEGORY_META: dict[str, tuple[str, str, str]] = {
    "sort": ("SORTEREN & VOLGORDE", "#3b82f6", "rgba(59, 130, 246, 0.12)"),
    "text": ("TEKST & AI-BESCHRIJVING", "#22d3ee", "rgba(34, 211, 238, 0.12)"),
    "preview": ("PREVIEW & STILLS-MIX", "#f59e0b", "rgba(245, 158, 11, 0.12)"),
    "music": ("MUZIEK, SCANNER & REGIE", "#22c55e", "rgba(34, 197, 94, 0.12)"),
    "export": ("EXPORT & HYPERFRAMES", "#22c55e", "rgba(34, 197, 94, 0.12)"),
}


def render_category_header(category: str, icon: str, title: str, subtitle: str = "") -> str:
    tag, col, _ = _CATEGORY_META.get(category, _CATEGORY_META["sort"])
    sub_html = f"<div style='font-size:0.77rem;color:#a0a0a0;margin-top:2px;'>{escape(subtitle)}</div>" if subtitle else ""
    return (
        f"<div class='cat-header-box cat-marker-{escape(category)}' "
        f"style='border-left:3px solid {col};'>"
        f"<div>"
        f"<div style='font-weight:600;font-size:0.92rem;color:#f5f5f5;'>{escape(icon)} {escape(title)}</div>"
        f"{sub_html}"
        f"</div>"
        f"<span class='cat-pill' style='background:{col};'>{escape(tag)}</span>"
        f"</div>"
    )


def render_active_clip_header(
    clip: dict[str, Any],
    slot_idx: int | None = None,
    scene_color: str = "#22d3ee",
) -> str:
    """Render unmistakable HyperFrames Active Clip Inspector bar."""
    fname = str(clip.get("filename") or clip.get("file_id") or "")
    plat = str(clip.get("platform") or "vault").upper()
    mtype = str(clip.get("media_type") or "video")
    type_ico = "📷 STILL" if mtype == "image" else "🎬 VIDEO"
    dur_val = float(clip.get("duration_sec") or 0.0)
    dur_txt = "FOTO" if mtype == "image" else f"{dur_val:.1f}s"
    res_txt = str(clip.get("resolution") or "").strip()
    sc_lbl = str(clip.get("scene_label") or "").strip() or "Niet ingedeeld"
    is_muted = bool(clip.get("preview_muted"))
    mute_badge = (
        "<span class='pill-badge pill-muted'>🔇 GEMUTE</span>"
        if is_muted
        else "<span class='pill-badge pill-cyan'>🔊 ACTIEF</span>"
    )
    slot_txt = f"#{slot_idx} · " if slot_idx is not None else ""
    meta_parts = [p for p in (type_ico, plat, dur_txt, res_txt) if p]
    col = scene_color if (scene_color and scene_color.startswith("#") and len(scene_color) == 7) else "#22d3ee"
    return (
        "<div class='active-clip-bar active-clip-marker'>"
        "<div class='active-clip-left'>"
        "<span class='active-clip-pill'>● ACTIEVE CLIP</span>"
        f"<span class='active-clip-name'>{escape(slot_txt + fname)}</span>"
        f"<span class='scene-chip' style='border-color:{col};'>"
        f"<span class='color-dot' style='background:{col};'></span>{escape(sc_lbl)}</span>"
        f"{mute_badge}"
        "</div>"
        f"<div class='active-clip-meta'>{' • '.join(escape(x) for x in meta_parts)}</div>"
        "</div>"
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
        f"<span>{scene_count} scènes · {total_clips} clips</span>"
        "</div>"
        "<span class='sp-link'>"
        "<span class='sp-led-cyan'></span>"
        f"<span>ACTIEF: {sc_txt}</span>"
        "</span>"
        "<div class='sp-step sp-step-preview'>"
        "<span class='sp-code sp-code-preview'>02 · PREVIEW</span>"
        f"<span>{active_preview_clips} actief · {muted_preview_clips} gemute · ~{est_sec:.1f}s</span>"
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
        f"▼ GESYNCT · {sc_txt} ({active_count} actief / {muted_count} gemute)"
        "</span>"
        "<div class='bridge-line'></div>"
        "<span class='sp-code sp-code-preview'>PREVIEW</span>"
        "</div>"
    )


def inject_theme(st_module: Any) -> None:
    """Inject the high-contrast HyperFrames-style dark studio CSS into Streamlit."""
    st_module.markdown(OBSIDIAN_AURORA_CSS, unsafe_allow_html=True)


def render_banner(title: str, subtitle: str) -> str:
    return (
        f"<div class='aurora-banner'>"
        f"<div class='aurora-title'>{escape(title)}</div>"
        f"<div class='aurora-subtitle'>{escape(subtitle)}</div>"
        f"</div>"
    )


def render_scene_chip(name: str, color: str = "#3b82f6") -> str:
    if not name or not name.strip():
        return "<span class='scene-chip' style='border-color:#2a2a2a;color:#a0a0a0;'>⚪ Geen scène</span>"
    col = color if (color and color.startswith("#") and len(color) == 7) else "#3b82f6"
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
            "<span style='color:#a0a0a0;font-size:0.82rem;'>Nog geen scènes in je collectie — gebruik <b>Add scene</b> op een clip of voeg een nieuw hoofdstuk toe.</span>"
            "</div>"
        )
    parts: list[str] = ["<div class='chapter-strip'>"]
    for idx, sc in enumerate(scenes, start=1):
        name = sc["name"]
        col = sc.get("color") or "#3b82f6"
        cnt = counts_by_name.get(name, 0)
        parts.append(
            f"<span class='chapter-pill' style='border-color:{col};'>"
            f"<span class='color-dot' style='background:{col};'></span>"
            f"<span>{idx}. {escape(name)}</span>"
            f"<span style='color:#a0a0a0;font-size:0.72rem;'>({cnt})</span>"
            f"</span>"
        )
        if idx < len(scenes):
            parts.append("<span class='chapter-arrow'>→</span>")
    unassigned = counts_by_name.get("", 0)
    if unassigned > 0:
        parts.append(
            f"<span class='chapter-arrow'>•</span>"
            f"<span class='chapter-pill' style='border-style:dashed;border-color:#3a3a3a;'>"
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
    col = color if (color and color.startswith("#") and len(color) == 7) else "#3b82f6"
    prefix = f"{chapter_idx}. " if chapter_idx is not None else ""
    return (
        f"<div class='scene-chapter-header' style='border-left:3px solid {col};'>"
        f"<div style='display:flex;align-items:center;gap:9px;font-weight:600;font-size:0.96rem;color:#f5f5f5;'>"
        f"<span class='color-dot' style='background:{col};width:10px;height:10px;'></span>"
        f"<span>{escape(prefix + name)}</span>"
        f"</div>"
        f"<div style='font-size:0.78rem;color:#a0a0a0;font-family:\"IBM Plex Mono\",monospace;'>"
        f"{clip_count} clips • {round(total_dur_sec, 1)}s video"
        f"</div>"
        f"</div>"
    )


def style_psychedelic_figure(fig: Any, title: str = "", height: int = 340) -> Any:
    """Apply crisp high-contrast HyperFrames dark styling to a Plotly figure."""
    fig.update_layout(
        title=dict(text=title, font=dict(color="#f5f5f5", size=14)),
        height=height,
        margin=dict(l=42, r=20, t=42 if title else 20, b=36),
        paper_bgcolor="#141414",
        plot_bgcolor="#0a0a0a",
        font=dict(color="#e5e5e5", family="Inter, sans-serif", size=11),
        legend=dict(
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
            bgcolor="rgba(0,0,0,0)",
            font=dict(color="#f5f5f5"),
        ),
        xaxis=dict(
            gridcolor="#222222",
            zerolinecolor="#333333",
            tickfont=dict(color="#a0a0a0"),
            title_font=dict(color="#f5f5f5"),
        ),
        yaxis=dict(
            gridcolor="#222222",
            zerolinecolor="#333333",
            tickfont=dict(color="#a0a0a0"),
            title_font=dict(color="#f5f5f5"),
        ),
    )
    return fig
