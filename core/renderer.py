"""Jinja2 view builders + lightweight lazy Playwright Chromium PNG renderer.

Preserves every finalized design detail:
- Day/Night auto theme (Asia/Shanghai 07:00-18:00 light-anime, otherwise dark-anime)
- White -> Black smooth difficulty star gradient with adaptive border & gold high-SR text
- Fused soft-geometric Rank SVG (XH/X/SH/S/A/B/C/D/F)
- 12-slot mutex Mod wall + Bancho RX PP-card top-right seal vs Private server RX normal PP
- Lazy Playwright pool with concurrency semaphore & idle auto-shutdown to save cloud RAM
"""

from __future__ import annotations

import asyncio
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .models import (
    BeatmapInfo,
    MODE_DISPLAY,
    MapSimResult,
    ModEntry,
    MpRoomInfo,
    PpResult,
    SERVER_META,
    ScoreRecord,
    UserProfile,
    format_duration,
    format_relative_time,
)

# ==============================================================================
# Default inline fallback SVG data URIs (when an avatar/cover/BG is missing)
# ==============================================================================
def _svg_data_uri(svg: str) -> str:
    return "data:image/svg+xml;charset=utf-8," + quote(svg.strip())


DEFAULT_USER_COVER_URI = _svg_data_uri(
    """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1000 266">
      <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#312e81"/><stop offset="52%" stop-color="#6d28d9"/><stop offset="100%" stop-color="#db2777"/>
      </linearGradient></defs>
      <rect width="1000" height="266" fill="url(#g)"/>
      <circle cx="820" cy="95" r="110" fill="none" stroke="#fff" stroke-opacity="0.18" stroke-width="2" stroke-dasharray="10 8"/>
    </svg>"""
)

DEFAULT_MAP_COVER_URI = _svg_data_uri(
    """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">
      <defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#1e1b4b"/><stop offset="50%" stop-color="#4c1d95"/><stop offset="100%" stop-color="#be185d"/>
      </linearGradient></defs>
      <rect width="1280" height="720" fill="url(#g)"/>
    </svg>"""
)

DEFAULT_AVATAR_URI = _svg_data_uri(
    """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200">
      <defs><linearGradient id="a" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0%" stop-color="#ff7eb6"/><stop offset="100%" stop-color="#60a5fa"/>
      </linearGradient></defs>
      <rect width="200" height="200" fill="url(#a)"/>
      <circle cx="100" cy="82" r="36" fill="#fff" fill-opacity="0.92"/>
      <path d="M38,190 C46,144 70,128 100,128 C130,128 154,144 162,190 Z" fill="#fff" fill-opacity="0.92"/>
    </svg>"""
)

# ==============================================================================
# Theme resolution (07:00 - 18:00 CST = light-anime, else dark-anime)
# ==============================================================================
TZ_SHANGHAI = timezone(timedelta(hours=8))


def resolve_theme(user_pref: str = "auto", global_mode: str = "auto") -> str:
    chosen = (user_pref or "auto").strip().lower()
    if chosen == "auto":
        chosen = (global_mode or "auto").strip().lower()
    if chosen in ("light", "light-anime"):
        return "light-anime"
    if chosen in ("dark", "dark-anime"):
        return "dark-anime"
    now_h = datetime.now(TZ_SHANGHAI).hour
    return "light-anime" if 7 <= now_h < 18 else "dark-anime"


# ==============================================================================
# Difficulty star white -> black smooth gradient
# ==============================================================================
DIFF_STOPS = [
    {"sr": 1.0,  "bg1": (252, 253, 255), "bg2": (236, 244, 255), "border": (152, 188, 228), "line": (14, 138, 224),  "fill": (56, 189, 248)},
    {"sr": 2.8,  "bg1": (228, 236, 248), "bg2": (192, 206, 228), "border": (110, 140, 184), "line": (37, 99, 235),   "fill": (59, 130, 246)},
    {"sr": 4.5,  "bg1": (122, 126, 160), "bg2": (78,  82,  116), "border": (148, 152, 198), "line": (255, 112, 174), "fill": (244, 114, 182)},
    {"sr": 6.2,  "bg1": (64,  54,  102), "bg2": (32,  26,  62),  "border": (168, 126, 224), "line": (255, 138, 196), "fill": (255, 102, 171)},
    {"sr": 8.0,  "bg1": (26,  23,  38),  "bg2": (11,  10,  18),  "border": (142, 128, 190), "line": (250, 204, 21),  "fill": (245, 158, 11)},
    {"sr": 10.0, "bg1": (10,  10,  14),  "bg2": (2,   2,   4),   "border": (234, 179, 8),   "line": (253, 224, 71),  "fill": (234, 179, 8)},
]


def _lerp_rgb(a: tuple[int, int, int], b: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    return (
        round(a[0] + (b[0] - a[0]) * t),
        round(a[1] + (b[1] - a[1]) * t),
        round(a[2] + (b[2] - a[2]) * t),
    )


def _rgb(c: tuple[int, int, int], alpha: float = 1.0) -> str:
    if alpha >= 1.0:
        return f"rgb({c[0]}, {c[1]}, {c[2]})"
    return f"rgba({c[0]}, {c[1]}, {c[2]}, {alpha:.2f})"


def compute_diff_style(stars: float) -> dict[str, str]:
    sr = max(0.5, min(12.0, float(stars or 0.0)))
    s0 = DIFF_STOPS[0]
    s1 = DIFF_STOPS[-1]
    t = 0.0
    if sr <= DIFF_STOPS[0]["sr"]:
        s0 = s1 = DIFF_STOPS[0]
        t = 0.0
    elif sr >= DIFF_STOPS[-1]["sr"]:
        s0 = s1 = DIFF_STOPS[-1]
        t = 1.0
    else:
        for i in range(len(DIFF_STOPS) - 1):
            if DIFF_STOPS[i]["sr"] <= sr <= DIFF_STOPS[i + 1]["sr"]:
                s0, s1 = DIFF_STOPS[i], DIFF_STOPS[i + 1]
                t = (sr - s0["sr"]) / (s1["sr"] - s0["sr"])
                break

    bg1 = _lerp_rgb(s0["bg1"], s1["bg1"], t)
    bg2 = _lerp_rgb(s0["bg2"], s1["bg2"], t)
    bd = _lerp_rgb(s0["border"], s1["border"], t)
    ln = _lerp_rgb(s0["line"], s1["line"], t)
    fl = _lerp_rgb(s0["fill"], s1["fill"], t)

    avg_lum = ((bg1[0] + bg2[0]) * 0.299 + (bg1[1] + bg2[1]) * 0.587 + (bg1[2] + bg2[2]) * 0.114) / 2.0
    is_light = avg_lum > 155

    return {
        "bg": f"linear-gradient(135deg, {_rgb(bg1)} 0%, {_rgb(bg2)} 100%)",
        "border": _rgb(bd, 0.85 if is_light else 0.78),
        "star_border": _rgb(bd, 0.90 if is_light else 0.85),
        "text": "#1e2438" if is_light else "#f8fafc",
        "star_text": "#1e2438" if is_light else ("#fde047" if sr >= 8.0 else "#ffffff"),
        "star_shadow": _rgb(bg2, 0.22 if is_light else 0.42),
        "line": _rgb(ln),
        "fill": _rgb(fl),
        "stop_top_opacity": "0.42" if is_light else "0.62",
    }


# ==============================================================================
# SVG helpers: strains curve, 90d rank chart, fused geo rank badge, flags
# ==============================================================================
def build_strain_svg_paths(strains: list[float], width: int, height: int) -> tuple[str, str]:
    """Convert normalized [0..1] strain samples into SVG (area_d, line_d)."""
    if not strains:
        # Gentle fallback wave when .osu is unavailable
        strains = [0.12, 0.24, 0.36, 0.29, 0.48, 0.68, 0.45, 0.60, 0.41, 0.72, 0.84, 0.61, 0.78, 0.52, 0.69, 0.88, 0.75, 0.60, 0.82, 0.67, 0.78, 0.57, 0.31, 0.15]

    n = len(strains)
    pad_top = 6.0
    pad_bot = 6.0
    usable_h = max(10.0, height - pad_top - pad_bot)
    pts: list[tuple[float, float]] = []
    for i, val in enumerate(strains):
        x = (i / max(1, n - 1)) * width
        y = pad_top + (1.0 - max(0.0, min(1.0, val))) * usable_h
        pts.append((round(x, 1), round(y, 1)))

    line_d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    area_d = f"{line_d} L{width},{height} L0,{height} Z"
    return area_d, line_d


def build_rank_history_svg(history: list[int]) -> dict[str, Any]:
    if not history or len(history) < 2:
        return {
            "area": "M0,82 L540,82 L540,130 L0,130 Z",
            "line": "M0,82 L540,82",
            "last_x": 540,
            "last_y": 82,
            "range_text": "暂无近 90 天排名记录",
            "delta_text": "近 90 天无记录",
            "delta_color": "#7f8ca8",
        }
    rmin = min(history)
    rmax = max(history)
    span = max(1, rmax - rmin)
    pts = []
    n = len(history)
    for i, val in enumerate(history):
        x = 4.0 + (i / max(1, n - 1)) * 526.0
        y = 18.0 + ((val - rmin) / span) * 96.0
        pts.append((round(x, 1), round(y, 1)))
    line_d = "M" + " L".join(f"{x},{y}" for x, y in pts)
    area_d = f"{line_d} L{pts[-1][0]},130 L4.0,130 Z"
    delta = history[0] - history[-1]
    if delta >= 0:
        d_txt = f"▲ +{delta:,} (近90天)"
        d_col = "#10b981"
    else:
        d_txt = f"▼ {delta:,} (近90天)"
        d_col = "#f43f5e"
    return {
        "area": area_d,
        "line": line_d,
        "last_x": pts[-1][0],
        "last_y": pts[-1][1],
        "range_text": f"最高 #{rmin:,} · 最低 #{rmax:,}",
        "delta_text": d_txt,
        "delta_color": d_col,
    }


def build_fused_geo_rank_svg(grade: str, is_dark: bool) -> str:
    g = (grade or "S").upper()
    if g == "SS":
        g = "X"
    elif g == "SSH":
        g = "XH"

    palettes = {
        "S": {
            "label": "S",
            "offset": "rgba(255, 196, 54, 0.28)" if is_dark else "#fde68a",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(251, 191, 36, 0.14)" if is_dark else "#fff7db",
            "border": "#fbbf24" if is_dark else "#232a42",
            "diamond": "#ff4d7d",
            "bar": "#3b82f6",
            "top": "#fde047" if is_dark else "#f59e0b",
            "bot": "#f97316" if is_dark else "#ea580c",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(245, 158, 11, 0.24)",
        },
        "SH": {
            "label": "S",
            "offset": "rgba(96, 165, 250, 0.28)" if is_dark else "#dbeafe",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(148, 163, 184, 0.14)" if is_dark else "#f1f5f9",
            "border": "#cbd5e1" if is_dark else "#232a42",
            "diamond": "#38bdf8",
            "bar": "#94a3b8" if is_dark else "#232a42",
            "top": "#f8fafc" if is_dark else "#334155",
            "bot": "#94a3b8" if is_dark else "#1e293b",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(56, 189, 248, 0.26)",
        },
        "X": {
            "label": "SS",
            "offset": "rgba(250, 204, 21, 0.30)" if is_dark else "#fef08a",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(250, 204, 21, 0.16)" if is_dark else "#fefce8",
            "border": "#facc15" if is_dark else "#232a42",
            "diamond": "#ff4d7d",
            "bar": "#f59e0b",
            "top": "#fef08a" if is_dark else "#f59e0b",
            "bot": "#f59e0b" if is_dark else "#d97706",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(245, 158, 11, 0.28)",
        },
        "XH": {
            "label": "SS",
            "offset": "rgba(56, 189, 248, 0.30)" if is_dark else "#e0f2fe",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(56, 189, 248, 0.15)" if is_dark else "#f0f9ff",
            "border": "#e2e8f0" if is_dark else "#232a42",
            "diamond": "#ff5e9c",
            "bar": "#38bdf8",
            "top": "#ffffff" if is_dark else "#334155",
            "bot": "#7dd3fc" if is_dark else "#0284c7",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(56, 189, 248, 0.25)",
        },
        "A": {
            "label": "A",
            "offset": "rgba(52, 211, 153, 0.28)" if is_dark else "#bbf7d0",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(16, 185, 129, 0.14)" if is_dark else "#ecfdf5",
            "border": "#34d399" if is_dark else "#232a42",
            "diamond": "#38bdf8",
            "bar": "#10b981",
            "top": "#6ee7b7" if is_dark else "#10b981",
            "bot": "#10b981" if is_dark else "#059669",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(16, 185, 129, 0.24)",
        },
        "B": {
            "label": "B",
            "offset": "rgba(59, 130, 246, 0.28)" if is_dark else "#bfdbfe",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(59, 130, 246, 0.15)" if is_dark else "#eff6ff",
            "border": "#60a5fa" if is_dark else "#232a42",
            "diamond": "#818cf8",
            "bar": "#2563eb",
            "top": "#60a5fa" if is_dark else "#3b82f6",
            "bot": "#3b82f6" if is_dark else "#1d4ed8",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(37, 99, 235, 0.24)",
        },
        "C": {
            "label": "C",
            "offset": "rgba(192, 132, 252, 0.28)" if is_dark else "#e9d5ff",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(168, 85, 247, 0.15)" if is_dark else "#faf5ff",
            "border": "#c084fc" if is_dark else "#232a42",
            "diamond": "#f472b6",
            "bar": "#9333ea",
            "top": "#d8b4fe" if is_dark else "#a855f7",
            "bot": "#a855f7" if is_dark else "#7e22ce",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(147, 51, 234, 0.24)",
        },
        "D": {
            "label": "D",
            "offset": "rgba(251, 113, 133, 0.28)" if is_dark else "#fecdd3",
            "bg": "#1c223b" if is_dark else "#ffffff",
            "slice": "rgba(244, 63, 94, 0.15)" if is_dark else "#fff1f2",
            "border": "#fb7185" if is_dark else "#232a42",
            "diamond": "#fb923c",
            "bar": "#e11d48",
            "top": "#fda4af" if is_dark else "#f43f5e",
            "bot": "#f43f5e" if is_dark else "#be123c",
            "shadow": "rgba(0,0,0,0.45)" if is_dark else "rgba(225, 29, 72, 0.24)",
        },
        "F": {
            "label": "F",
            "offset": "rgba(190, 18, 60, 0.34)" if is_dark else "#fca5a5",
            "bg": "#191522" if is_dark else "#f8f4f5",
            "slice": "rgba(225, 29, 72, 0.16)" if is_dark else "#fee2e2",
            "border": "#e11d48" if is_dark else "#3f1d28",
            "diamond": "#991b1b",
            "bar": "#991b1b",
            "top": "#fb7185" if is_dark else "#dc2626",
            "bot": "#be123c" if is_dark else "#7f1d1d",
            "shadow": "rgba(0,0,0,0.55)" if is_dark else "rgba(153, 27, 27, 0.26)",
        },
    }
    p = palettes.get(g, palettes["S"])
    fz = 54 if len(p["label"]) > 1 else 80
    return f"""<svg viewBox="0 0 144 144" xmlns="http://www.w3.org/2000/svg">
      <defs>
        <linearGradient id="geoLet" x1="0%" y1="0%" x2="0%" y2="100%">
          <stop offset="0%" stop-color="{p['top']}"/>
          <stop offset="100%" stop-color="{p['bot']}"/>
        </linearGradient>
        <clipPath id="geoClip"><rect x="12" y="18" width="110" height="110" rx="18"/></clipPath>
      </defs>
      <rect x="20" y="26" width="110" height="110" rx="18" fill="{p['offset']}"/>
      <g clip-path="url(#geoClip)">
        <rect x="12" y="18" width="110" height="110" fill="{p['bg']}"/>
        <polygon points="12,18 96,18 46,128 12,128" fill="{p['slice']}"/>
        <rect x="12" y="120" width="110" height="8" fill="{p['bar']}"/>
      </g>
      <rect x="12" y="18" width="110" height="110" rx="18" fill="none" stroke="{p['border']}" stroke-width="3"/>
      <rect x="108" y="8" width="24" height="24" rx="5" transform="rotate(45 120 20)" fill="{p['diamond']}" stroke="{p['bg']}" stroke-width="2.5"/>
      <text x="69" y="100" text-anchor="middle" font-family="Bahnschrift, 'Arial Black', 'Segoe UI', sans-serif" font-size="{fz}" font-weight="900" letter-spacing="-2" fill="{p['shadow']}">{p['label']}</text>
      <text x="67" y="97" text-anchor="middle" font-family="Bahnschrift, 'Arial Black', 'Segoe UI', sans-serif" font-size="{fz}" font-weight="900" letter-spacing="-2" fill="url(#geoLet)">{p['label']}</text>
    </svg>"""


def build_flag_svg(country_code: str) -> str:
    cc = (country_code or "CN").upper()[:2]
    if cc == "CN":
        return """<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg">
          <rect width="30" height="20" fill="#de2910"/>
          <g fill="#ffde00">
            <polygon points="5,2.2 5.7,4.4 8,4.4 6.1,5.7 6.8,7.9 5,6.6 3.2,7.9 3.9,5.7 2,4.4 4.3,4.4"/>
            <polygon points="10,1.6 10.3,2.5 11.2,2.5 10.5,3 10.7,3.9 10,3.4 9.3,3.9 9.5,3 8.8,2.5 9.7,2.5"/>
            <polygon points="12,3.7 12.3,4.6 13.2,4.6 12.5,5.1 12.7,6 12,5.5 11.3,6 11.5,5.1 10.8,4.6 11.7,4.6"/>
            <polygon points="12,6.8 12.3,7.7 13.2,7.7 12.5,8.2 12.7,9.1 12,8.6 11.3,9.1 11.5,8.2 10.8,7.7 11.7,7.7"/>
            <polygon points="10,8.9 10.3,9.8 11.2,9.8 10.5,10.3 10.7,11.2 10,10.7 9.3,11.2 9.5,10.3 8.8,9.8 9.7,9.8"/>
          </g>
        </svg>"""
    if cc == "JP":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="20" fill="#ffffff"/><circle cx="15" cy="10" r="5.8" fill="#bc002d"/></svg>'
    if cc == "US":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="20" fill="#b22234"/><g fill="#fff"><rect y="2" width="30" height="1.6"/><rect y="5.2" width="30" height="1.6"/><rect y="8.4" width="30" height="1.6"/><rect y="11.6" width="30" height="1.6"/><rect y="14.8" width="30" height="1.6"/><rect y="18" width="30" height="1.6"/></g><rect width="13" height="10.8" fill="#3c3b6e"/></svg>'
    if cc == "KR":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="20" fill="#fff"/><circle cx="15" cy="10" r="4.8" fill="#cd2e3a"/><path d="M10.2,10 A4.8,4.8 0 0,0 19.8,10 A2.4,2.4 0 0,0 15,10 A2.4,2.4 0 0,1 10.2,10 Z" fill="#0047a0"/></svg>'
    if cc == "DE":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="6.7" fill="#000"/><rect y="6.7" width="30" height="6.7" fill="#dd0000"/><rect y="13.4" width="30" height="6.6" fill="#ffce00"/></svg>'
    if cc == "FR":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="10" height="20" fill="#002395"/><rect x="10" width="10" height="20" fill="#fff"/><rect x="20" width="10" height="20" fill="#ed2939"/></svg>'
    if cc == "RU":
        return '<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="6.7" fill="#fff"/><rect y="6.7" width="30" height="6.7" fill="#0039a6"/><rect y="13.4" width="30" height="6.6" fill="#d52b1e"/></svg>'
    return f'<svg viewBox="0 0 30 20" xmlns="http://www.w3.org/2000/svg"><rect width="30" height="20" fill="#334155"/><text x="15" y="13.5" text-anchor="middle" fill="#fff" font-family="Bahnschrift, sans-serif" font-size="9.5" font-weight="800">{cc}</text></svg>'


# ==============================================================================
# 12-slot Mutex Mod Wall + Bancho vs Private Server RX rule
# ==============================================================================
MOD_MUTEX_TARGETS: dict[str, list[str]] = {
    "DC": ["HT", "NC", "DT"],
    "DA": ["EZ", "HR"],
    "MR": ["HR", "SO", "CL"],
    "TC": ["HD", "FL"],
    "BL": ["FL", "HD"],
    "FI": ["HD", "FL"],
    "AC": ["PF", "SD", "NF"],
    "AP": ["SO", "NF", "SD", "PF", "RX"],
    "RX": ["SO", "NF", "SD", "PF", "CL"],
    "SV2": ["CL", "SO"],
    "TD": ["SO", "CL"],
    "TP": ["SO", "CL"],
    "AT": ["NF", "SD", "PF", "SO"],
    "CN": ["NF", "SD", "PF", "SO"],
    "RD": ["HR", "SO", "CL"],
    "CO": ["SO", "CL"],
}
FALLBACK_REPLACE_ORDER = ["SO", "PF", "SD", "NF", "FL", "EZ", "HT", "NC", "CL", "AP", "HR", "HD", "DT"]


def resolve_mod_wall_slots(mods: list[ModEntry], server: str) -> tuple[list[dict[str, Any]], bool]:
    is_bancho = server == "bancho"
    base_codes = (
        ["EZ", "NF", "HT", "HR", "SD", "PF", "DT", "NC", "HD", "FL", "SO", "CL"]
        if is_bancho
        else ["EZ", "NF", "HT", "HR", "SD", "PF", "DT", "NC", "HD", "FL", "RX", "AP"]
    )
    mod_map = {m.acronym.upper(): m for m in mods}
    is_bancho_rx = is_bancho and ("RX" in mod_map)

    wall_active = {code for code in mod_map if not (is_bancho and code == "RX")}
    slots = [{"code": c, "active": c in wall_active, "sub": mod_map[c].sub_label if c in mod_map else ""} for c in base_codes]
    base_set = set(base_codes)
    extra_active = [c for c in mod_map if c in wall_active and c not in base_set]

    occupied: set[int] = set()
    for extra in extra_active:
        target_idx = -1
        for cand in MOD_MUTEX_TARGETS.get(extra, []):
            for i, sl in enumerate(slots):
                if sl["code"] == cand and not sl["active"] and i not in occupied:
                    target_idx = i
                    break
            if target_idx != -1:
                break
        if target_idx == -1:
            for cand in FALLBACK_REPLACE_ORDER:
                for i, sl in enumerate(slots):
                    if sl["code"] == cand and not sl["active"] and i not in occupied:
                        target_idx = i
                        break
                if target_idx != -1:
                    break
        if target_idx == -1:
            for i, sl in enumerate(slots):
                if not sl["active"] and i not in occupied:
                    target_idx = i
                    break
        if target_idx != -1:
            slots[target_idx] = {
                "code": extra,
                "active": True,
                "sub": mod_map[extra].sub_label,
            }
            occupied.add(target_idx)

    return slots, is_bancho_rx


# ==============================================================================
# Judgement rows per mode (with gold zero on bad/miss)
# ==============================================================================
def build_judgements(score: ScoreRecord) -> tuple[list[dict[str, Any]], int]:
    m = score.mode
    if m == "mania":
        raw = [
            ("MAX", score.n_geki, "#38bdf8", False),
            ("300", score.n_300, "#facc15", False),
            ("200", score.n_katu, "#34d399", False),
            ("100", score.n_100, "#60a5fa", False),
            ("50", score.n_50, "#c084fc", True),
            ("MISS", score.n_miss, "#f43f5e", True),
        ]
    elif m == "taiko":
        raw = [
            ("GREAT", score.n_300, "#38bdf8", False),
            ("OK", score.n_100, "#34d399", False),
            ("MISS", score.n_miss, "#f43f5e", True),
        ]
    elif m == "catch":
        raw = [
            ("FRUIT", score.n_300, "#38bdf8", False),
            ("DROP", score.n_100, "#34d399", False),
            ("DRPLT", score.n_50, "#fbbf24", False),
            ("MISS", score.n_miss, "#f43f5e", True),
        ]
    else:
        raw = [
            ("300", score.n_300, "#38bdf8", False),
            ("100", score.n_100, "#34d399", False),
            ("50", score.n_50, "#fbbf24", True),
            ("MISS", score.n_miss, "#f43f5e", True),
        ]

    total = sum(v for _, v, _, _ in raw)
    denom = max(1, total)
    rows = []
    for name, val, color, bad_or_miss in raw:
        pct = max(3.0, (val / denom) * 100.0) if val > 0 else 0.0
        rows.append(
            {
                "name": name,
                "val": val,
                "val_text": f"{val:,}",
                "color": color,
                "pct": f"{pct:.1f}",
                "zero_gold": bad_or_miss and val == 0,
            }
        )
    return rows, total


def _fmt_num(val: float) -> str:
    s = f"{val:.1f}"
    return s[:-2] if s.endswith(".0") else s


# ==============================================================================
# Playwright async renderer with lazy launch & idle auto-close
# ==============================================================================
class PanelRenderer:
    def __init__(
        self,
        templates_dir: Path,
        *,
        device_scale_factor: float = 2.0,
        idle_timeout_sec: int = 300,
        max_concurrency: int = 2,
    ):
        self.env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
        )
        self.scale = max(1.0, min(3.0, float(device_scale_factor)))
        self.idle_timeout_sec = max(30, int(idle_timeout_sec))
        self._sem = asyncio.Semaphore(max(1, int(max_concurrency)))
        self._lock = asyncio.Lock()
        self._pw_mgr = None
        self._pw = None
        self._browser = None
        self._last_used = 0.0
        self._idle_task: asyncio.Task | None = None

    async def _ensure_browser(self):
        async with self._lock:
            if self._browser is not None and self._browser.is_connected():
                self._last_used = time.monotonic()
                return self._browser

            from playwright.async_api import async_playwright

            if self._pw is None:
                self._pw_mgr = async_playwright()
                self._pw = await self._pw_mgr.start()

            launch_args = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"]
            last_err: Exception | None = None
            for channel in (None, "msedge", "chrome"):
                try:
                    kwargs: dict[str, Any] = {"headless": True, "args": launch_args}
                    if channel:
                        kwargs["channel"] = channel
                    self._browser = await self._pw.chromium.launch(**kwargs)
                    break
                except Exception as e:
                    last_err = e
                    continue
            if self._browser is None:
                raise RuntimeError(f"无法启动 Playwright Chromium（已尝试默认/Edge/Chrome）：{last_err}")

            self._last_used = time.monotonic()
            if self._idle_task is None or self._idle_task.done():
                self._idle_task = asyncio.create_task(self._idle_reaper())
            return self._browser

    async def _idle_reaper(self) -> None:
        try:
            while True:
                await asyncio.sleep(30)
                if self._browser is None:
                    return
                if time.monotonic() - self._last_used >= self.idle_timeout_sec:
                    await self.close()
                    return
        except asyncio.CancelledError:
            return

    async def close(self) -> None:
        async with self._lock:
            if self._idle_task and not self._idle_task.done():
                self._idle_task.cancel()
            self._idle_task = None
            if self._browser is not None:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._pw is not None:
                try:
                    await self._pw.stop()
                except Exception:
                    pass
                self._pw = None
                self._pw_mgr = None

    async def render_html_to_png(self, html: str, selector: str = ".osu-card") -> bytes:
        async with self._sem:
            browser = await self._ensure_browser()
            context = await browser.new_context(
                viewport={"width": 1120, "height": 1200},
                device_scale_factor=self.scale,
            )
            try:
                page = await context.new_page()
                await page.set_content(html, wait_until="load", timeout=15000)
                card = page.locator(selector).first
                png = await card.screenshot(type="png", omit_background=True)
                self._last_used = time.monotonic()
                return png
            finally:
                await context.close()

    # ------------------------------------------------------------------ #
    # High-level render methods for all 5 panels
    # ------------------------------------------------------------------ #
    async def render_score_card(
        self,
        score: ScoreRecord,
        user: UserProfile,
        pp_res: PpResult,
        *,
        map_uri: str,
        user_avatar_uri: str,
        user_cover_uri: str,
        theme: str,
    ) -> bytes:
        is_dark = theme == "dark-anime"
        srv = SERVER_META.get(score.server, SERVER_META["bancho"])
        bm = score.beatmap

        diff = compute_diff_style(pp_res.stars or bm.stars)
        strain_area, strain_line = build_strain_svg_paths(pp_res.strains, 360, 72)
        mod_slots, is_bancho_rx = resolve_mod_wall_slots(score.mods, score.server)
        judgements, judge_total = build_judgements(score)

        is_failed = (not score.passed) or score.rank.upper() == "F"
        rank_grade = "F" if is_failed else score.rank.upper()
        max_c = pp_res.max_combo or bm.max_combo
        combo_pct = min(100.0, (score.max_combo / max_c) * 100.0) if max_c > 0 else 100.0
        true_fc = (
            (not is_failed)
            and score.n_miss == 0
            and (
                score.is_perfect
                or (max_c > 0 and score.max_combo >= max(1, max_c - 10))
                or (max_c <= 0 and rank_grade in ("X", "XH", "S", "SH"))
            )
        )

        if is_failed:
            pct = 0
            if pp_res.total_objects > 0:
                pct = min(99, round(judge_total / pp_res.total_objects * 100))
            status_tag_cls = "is-fail"
            status_tag_text = f"未通关 · {pct}%" if pct > 0 else "未通关"
        elif true_fc:
            status_tag_cls = ""
            status_tag_text = "全连 FC"
        else:
            status_tag_cls = "is-pass"
            status_tag_text = "已通关"

        pp_val = max(0.0, pp_res.pp)
        pp_int = f"{int(pp_val)}"
        pp_dec = f"{pp_val - int(pp_val):.2f}"[1:]

        aim = max(0.0, pp_res.pp_aim)
        spd = max(0.0, pp_res.pp_speed)
        acc = max(0.0, pp_res.pp_accuracy)
        s_sum = max(1e-3, aim + spd + acc)
        split = {
            "aim": f"{aim:.1f}",
            "spd": f"{spd:.1f}",
            "acc": f"{acc:.1f}",
            "aim_pct": f"{aim / s_sum * 100:.1f}",
            "spd_pct": f"{spd / s_sum * 100:.1f}",
            "acc_pct": f"{acc / s_sum * 100:.1f}",
        }

        bp_badge = f"BP #{score.bp_index}" if score.bp_index else ""
        attr_buff = {
            "cs": abs(pp_res.cs - bm.cs) >= 0.1,
            "ar": abs(pp_res.ar - bm.ar) >= 0.1,
            "od": abs(pp_res.od - bm.od) >= 0.1,
            "hp": abs(pp_res.hp - bm.hp) >= 0.1,
            "bpm": abs(pp_res.bpm - bm.bpm) >= 1.0,
        }

        ctx = {
            "theme": theme,
            "bg_uri": map_uri or DEFAULT_MAP_COVER_URI,
            "map_uri": map_uri or DEFAULT_MAP_COVER_URI,
            "server_label": srv["label"],
            "server_pill_cls": srv["pill_cls"],
            "mode_label": MODE_DISPLAY.get(score.mode, "osu!std"),
            "status_cn": bm.status_cn,
            "title": bm.title,
            "stars_text": f"{(pp_res.stars or bm.stars):.2f}",
            "is_lazer": score.is_lazer,
            "diff": diff,
            "rank_svg": build_fused_geo_rank_svg(rank_grade, is_dark),
            "score_text": f"{score.total_score:,}",
            "status_tag_cls": status_tag_cls,
            "status_tag_text": status_tag_text,
            "acc_text": f"{score.accuracy:.2f}",
            "combo_text": f"{score.max_combo:,}",
            "max_combo_text": f"{max_c:,}" if max_c > 0 else "",
            "combo_pct_text": f"{combo_pct:.1f}",
            "attr": {
                "cs": _fmt_num(pp_res.cs),
                "ar": _fmt_num(pp_res.ar),
                "od": _fmt_num(pp_res.od),
                "hp": _fmt_num(pp_res.hp),
                "bpm": str(int(round(pp_res.bpm))),
            },
            "attr_buff": attr_buff,
            "strain_area": strain_area,
            "strain_line": strain_line,
            "is_failed": is_failed,
            "is_bancho_rx": is_bancho_rx,
            "pp_int": pp_int,
            "pp_dec": pp_dec,
            "pp_fc": f"{pp_res.pp_fc:.1f}",
            "pp_ss": f"{pp_res.pp_ss:.1f}",
            "bp_badge": bp_badge,
            "split": split,
            "judgements": judgements,
            "judge_total": f"{judge_total:,}",
            "user_cover_uri": user_cover_uri or DEFAULT_USER_COVER_URI,
            "user_avatar_uri": user_avatar_uri or DEFAULT_AVATAR_URI,
            "user_pp_text": f"{round(user.pp):,}",
            "user_acc_text": f"{user.accuracy:.2f}%",
            "username": user.username or score.username or "Player",
            "flag_svg": build_flag_svg(user.country_code),
            "mod_slots": mod_slots,
        }
        html = self.env.get_template("score.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardScore")

    async def render_info_card(
        self,
        user: UserProfile,
        top3_scores: list[ScoreRecord],
        *,
        avatar_uri: str,
        cover_uri: str,
        top3_cover_uris: list[str],
        theme: str,
    ) -> bytes:
        srv = SERVER_META.get(user.server, SERVER_META["bancho"])
        rh = build_rank_history_svg(user.rank_history)

        pt_h = user.play_time // 3600
        pt_d, rem_h = divmod(pt_h, 24)
        hits_w = user.total_hits / 10000.0
        hits_text = f"总击打 {hits_w:.1f}万" if user.total_hits >= 10000 else f"总击打 {user.total_hits:,}"

        top3_view = []
        for idx, s in enumerate(top3_scores[:3]):
            mods_str = "".join(s.mod_acronyms) or "NM"
            top3_view.append(
                {
                    "title": s.beatmap.title,
                    "diff": s.beatmap.version,
                    "star": f"{s.beatmap.stars:.2f}",
                    "mods_str": mods_str,
                    "pp": str(round(s.pp or 0)),
                    "acc": f"{s.accuracy:.2f}%",
                    "cover_uri": top3_cover_uris[idx] if idx < len(top3_cover_uris) and top3_cover_uris[idx] else DEFAULT_MAP_COVER_URI,
                }
            )

        ctx = {
            "theme": theme,
            "server_label": srv["label"],
            "server_pill_cls": srv["pill_cls"],
            "mode_label": MODE_DISPLAY.get(user.mode, "osu!std"),
            "avatar_uri": avatar_uri or DEFAULT_AVATAR_URI,
            "cover_uri": cover_uri or DEFAULT_USER_COVER_URI,
            "username": user.username,
            "flag_svg": build_flag_svg(user.country_code),
            "uid": user.id,
            "peak_rank": f"#{user.peak_rank:,}" if user.peak_rank else "",
            "join_date": user.join_date,
            "level": user.level,
            "level_progress": max(0, min(100, user.level_progress)),
            "global_rank": f"#{user.global_rank:,}" if user.global_rank else "未上榜",
            "country_rank": f"#{user.country_rank:,}" if user.country_rank else "—",
            "country_label": user.country_name or user.country_code,
            "rank_delta_text": rh["delta_text"],
            "rank_delta_color": rh["delta_color"],
            "pp_text": f"{round(user.pp):,}",
            "acc_text": f"{user.accuracy:.2f}%",
            "play_count": f"{user.play_count:,}",
            "total_hits_text": hits_text,
            "play_time_h": f"{pt_h}h",
            "play_time_sub": f"{pt_d}天 {rem_h:02d}时",
            "rank_range_text": rh["range_text"],
            "rank_area": rh["area"],
            "rank_line": rh["line"],
            "rank_last_x": rh["last_x"],
            "rank_last_y": rh["last_y"],
            "grades": user.grade_counts,
            "top3": top3_view,
        }
        html = self.env.get_template("info.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardInfo")

    async def render_bp_card(
        self,
        user: UserProfile,
        scores: list[ScoreRecord],
        *,
        avatar_uri: str,
        cover_uri: str,
        item_cover_uris: list[str],
        range_start: int = 1,
        theme: str,
    ) -> bytes:
        srv = SERVER_META.get(user.server, SERVER_META["bancho"])
        n = max(1, len(scores))
        avg_pp = sum(float(s.pp or 0.0) for s in scores) / n
        avg_acc = sum(float(s.accuracy or 0.0) for s in scores) / n

        items = []
        for i, s in enumerate(scores):
            rank_idx = s.bp_index or (range_start + i)
            idx_cls = f"top{rank_idx}" if rank_idx <= 3 else ""
            raw_r = s.rank.upper()
            rank_cls = raw_r if raw_r in ("X", "XH", "S", "SH", "A", "B", "C", "D") else "D"
            items.append(
                {
                    "idx": rank_idx,
                    "idx_cls": idx_cls,
                    "title": s.beatmap.title,
                    "diff": s.beatmap.version,
                    "star": f"{s.beatmap.stars:.2f}",
                    "mods": s.mod_acronyms[:4],
                    "acc": f"{s.accuracy:.2f}%",
                    "combo": f"{s.max_combo:,}x",
                    "time": format_relative_time(s.ended_at),
                    "rank_cls": rank_cls,
                    "rank_disp": s.rank_display,
                    "pp": str(round(s.pp or 0)),
                    "cover_uri": item_cover_uris[i] if i < len(item_cover_uris) and item_cover_uris[i] else DEFAULT_MAP_COVER_URI,
                }
            )

        end_idx = range_start + len(scores) - 1
        range_badge = f"BP #{range_start}–{end_idx}" if range_start > 1 else ""
        avg_label = "前十均分" if range_start == 1 and len(scores) <= 10 else "本页均分"

        ctx = {
            "theme": theme,
            "server_label": srv["label"],
            "server_pill_cls": srv["pill_cls"],
            "mode_label": MODE_DISPLAY.get(user.mode, "osu!std"),
            "range_badge": range_badge,
            "avatar_uri": avatar_uri or DEFAULT_AVATAR_URI,
            "cover_uri": cover_uri or DEFAULT_USER_COVER_URI,
            "username": user.username,
            "user_pp_text": f"{round(user.pp):,}",
            "avg_label": avg_label,
            "avg_pp_text": f"{avg_pp:.1f}",
            "avg_acc_text": f"{avg_acc:.2f}%",
            "items": items,
        }
        html = self.env.get_template("bp.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardBp")

    async def render_map_card(
        self,
        bm: BeatmapInfo,
        sim: MapSimResult,
        mods: list[ModEntry],
        *,
        cover_uri: str,
        mode: str,
        theme: str,
    ) -> bytes:
        diff = compute_diff_style(sim.stars or bm.stars)
        strain_area, strain_line = build_strain_svg_paths(sim.strains, 340, 58)

        def _attr_row(name: str, base_v: float, mod_v: float, max_v: float, bar_bg: str, hi_color: str) -> dict[str, Any]:
            changed = abs(mod_v - base_v) >= 0.1
            val_text = f"{_fmt_num(base_v)} → {_fmt_num(mod_v)}" if changed else _fmt_num(mod_v)
            pct = min(100.0, max(2.0, (mod_v / max_v) * 100.0))
            return {
                "name": name,
                "pct": f"{pct:.0f}",
                "bar_bg": bar_bg,
                "val_text": val_text,
                "val_color": hi_color if changed else "",
            }

        attr_rows = [
            _attr_row("CS", bm.cs, sim.cs, 10.0, "linear-gradient(90deg,#38bdf8,#6366f1)", "#38bdf8"),
            _attr_row("AR", bm.ar, sim.ar, 11.0, "linear-gradient(90deg,#fb7185,#ff5e9c)", "var(--accent)"),
            _attr_row("OD", bm.od, sim.od, 11.0, "linear-gradient(90deg,#f59e0b,#f97316)", "#f59e0b"),
            _attr_row("HP", bm.hp, sim.hp, 10.0, "linear-gradient(90deg,#34d399,#10b981)", "#10b981"),
        ]

        diffs_view = []
        for d in bm.difficulties:
            diffs_view.append(
                {
                    "bid": d.bid,
                    "version": d.version,
                    "stars_text": f"{d.stars:.2f}",
                    "is_current": d.is_current or (d.bid == bm.bid),
                    "style": compute_diff_style(d.stars),
                }
            )

        ctx = {
            "theme": theme,
            "cover_uri": cover_uri or DEFAULT_MAP_COVER_URI,
            "status_cn": bm.status_cn,
            "stars_text": f"{(sim.stars or bm.stars):.2f}",
            "diff": diff,
            "strain_area": strain_area,
            "strain_line": strain_line,
            "mode_label": MODE_DISPLAY.get(mode, "osu!std"),
            "bid": bm.bid,
            "sid": bm.sid,
            "title": bm.title,
            "version": bm.version,
            "creator": bm.creator,
            "bpm_text": str(int(round(sim.bpm or bm.bpm))),
            "len_text": format_duration(sim.length_sec or bm.total_length),
            "max_combo_text": f"{(sim.max_combo or bm.max_combo):,}x" if (sim.max_combo or bm.max_combo) > 0 else "—",
            "total_objects": f"{(sim.total_objects or bm.total_objects):,}",
            "active_mods": [{"code": m.acronym.upper(), "sub": m.sub_label} for m in mods],
            "pp_95": str(round(sim.pp_95)),
            "pp_98": str(round(sim.pp_98)),
            "pp_99": str(round(sim.pp_99)),
            "pp_100": str(round(sim.pp_100)),
            "attr_rows": attr_rows,
            "diffs": diffs_view,
        }
        html = self.env.get_template("map.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardMap")

    async def render_mp_card(
        self,
        room: MpRoomInfo,
        *,
        song_cover_uris: list[str],
        theme: str,
    ) -> bytes:
        songs_view = []
        for i, s in enumerate(room.songs):
            c_uri = song_cover_uris[i] if i < len(song_cover_uris) and song_cover_uris[i] else DEFAULT_MAP_COVER_URI
            songs_view.append(
                {
                    "index": s.index,
                    "bid": s.bid,
                    "title": s.title,
                    "version": s.version,
                    "creator": s.creator,
                    "stars_text": f"{s.stars:.2f}",
                    "style": compute_diff_style(s.stars),
                    "mods": [m.acronym.upper() for m in s.mods[:4]],
                    "len_text": format_duration(s.length_sec) if s.length_sec > 0 else "",
                    "bpm_text": str(int(round(s.bpm))) if s.bpm > 0 else "",
                    "cover_uri": c_uri,
                    "is_current": s.is_current,
                }
            )

        hero_uri = songs_view[0]["cover_uri"] if songs_view else DEFAULT_MAP_COVER_URI
        ctx = {
            "theme": theme,
            "hero_cover_uri": hero_uri,
            "is_lazer": room.client == "lazer",
            "room_id": room.room_id,
            "is_live": room.is_live,
            "room_name": room.name,
            "songs": songs_view,
        }
        html = self.env.get_template("mp.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardMp")

    async def render_help_card(self, *, theme: str) -> bytes:
        commands = [
            {
                "name": "!bind",
                "short": "账号绑定",
                "aliases": "!unbind",
                "panel": "文字回执",
                "desc": "绑定 osu! 账号，支持指定默认模式与私服",
                "example": "!bind CweakLIghT  ·  !bind 用户名 &sb",
                "accent": "#0284c7",
                "bg": "linear-gradient(135deg, #38bdf8, #0284c7)",
                "glow": "rgba(56, 189, 248, 0.45)",
            },
            {
                "name": "!info",
                "short": "!i · !me",
                "aliases": "!ymi",
                "panel": "玩家档案",
                "desc": "玩家背景横幅、6 项 KPI、90 天趋势与 Top 3",
                "example": "!info  ·  !info @群友  ·  !info 用户名",
                "accent": "#ec4899",
                "bg": "linear-gradient(135deg, #ff5e9c, #db2777)",
                "glow": "rgba(255, 94, 156, 0.48)",
            },
            {
                "name": "!re",
                "short": "!r · !rs",
                "aliases": "含 Fail",
                "panel": "单成绩卡",
                "desc": "查询最近游玩记录（含 Fail，可查第 N 把）",
                "example": "!re  ·  !re 2  ·  !re @群友",
                "accent": "#e11d48",
                "bg": "linear-gradient(135deg, #fb7185, #e11d48)",
                "glow": "rgba(251, 113, 133, 0.45)",
            },
            {
                "name": "!pr",
                "short": "!p · !ympr",
                "aliases": "仅 Pass",
                "panel": "单成绩卡",
                "desc": "查询最近通关 Pass 成绩（自动过滤 Fail）",
                "example": "!pr  ·  !pr 3  ·  !pr 用户名",
                "accent": "#059669",
                "bg": "linear-gradient(135deg, #34d399, #059669)",
                "glow": "rgba(52, 211, 153, 0.45)",
            },
            {
                "name": "!bp",
                "short": "!b · !ymbp",
                "aliases": "画廊/单条",
                "panel": "BP 榜单",
                "desc": "默认 Top 10 画廊；带单号看大卡，带区间翻页",
                "example": "!bp  ·  !bp 1  ·  !bp 11-20  ·  !bp p2",
                "accent": "#d97706",
                "bg": "linear-gradient(135deg, #fbbf24, #d97706)",
                "glow": "rgba(251, 191, 36, 0.48)",
            },
            {
                "name": "!score",
                "short": "!s · !sc",
                "aliases": "单图查分",
                "panel": "单成绩卡",
                "desc": "查询指定谱面最好成绩，可附 +Mod 精准筛选",
                "example": "!score 2316176  ·  !s 339055 +HDDT",
                "accent": "#6366f1",
                "bg": "linear-gradient(135deg, #8b5cf6, #4f46e5)",
                "glow": "rgba(139, 92, 246, 0.48)",
            },
            {
                "name": "!map",
                "short": "!m · !ymm",
                "aliases": "模拟 PP",
                "panel": "谱面预测",
                "desc": "模拟 95~100% PP、真实难度曲线与全难度 ID",
                "example": "!map 339055 +HDDT  ·  !map 谱面链接",
                "accent": "#0ea5e9",
                "bg": "linear-gradient(135deg, #22d3ee, #0284c7)",
                "glow": "rgba(34, 211, 238, 0.45)",
            },
            {
                "name": "!mp",
                "short": "!match",
                "aliases": "!room",
                "panel": "多人视奸",
                "desc": "视奸多人房开歌（STB 填 ID，Lazer 填链接）",
                "example": "!mp 116845234  ·  !mp Lazer房间链接",
                "accent": "#9333ea",
                "bg": "linear-gradient(135deg, #e879f9, #9333ea)",
                "glow": "rgba(232, 121, 249, 0.45)",
            },
        ]
        ctx = {
            "theme": theme,
            "commands": commands,
        }
        html = self.env.get_template("help.html").render(**ctx)
        return await self.render_html_to_png(html, "#cardHelp")
