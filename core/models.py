"""Normalized domain data models for astrbot_plugin_osu."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

MODE_INT_TO_NAME: dict[int, str] = {
    0: "osu",
    1: "taiko",
    2: "catch",
    3: "mania",
}

MODE_NAME_TO_INT: dict[str, int] = {
    "osu": 0,
    "std": 0,
    "standard": 0,
    "taiko": 1,
    "catch": 2,
    "ctb": 2,
    "fruits": 2,
    "mania": 3,
}

MODE_DISPLAY: dict[str, str] = {
    "osu": "osu!std",
    "taiko": "osu!taiko",
    "catch": "osu!catch",
    "mania": "osu!mania",
}

SERVER_META: dict[str, dict[str, str]] = {
    "bancho": {"label": "● 官服", "pill_cls": "pill-server-bancho"},
    "sb": {"label": "● ppy.sb", "pill_cls": "pill-server-sb"},
    "gu": {"label": "● 咕哦服", "pill_cls": "pill-server-gu"},
}

STATUS_DISPLAY: dict[str, str] = {
    "ranked": "已上架",
    "approved": "已批准",
    "loved": "社区精选",
    "qualified": "待上架",
    "pending": "审核中",
    "wip": "制作中",
    "graveyard": "坟图",
}

# Classic osu! bitwise mod flags (used by bancho.py v1 private servers)
LEGACY_MOD_BITS: list[tuple[int, str]] = [
    (1 << 0, "NF"),
    (1 << 1, "EZ"),
    (1 << 2, "TD"),
    (1 << 3, "HD"),
    (1 << 4, "HR"),
    (1 << 5, "SD"),
    (1 << 6, "DT"),
    (1 << 7, "RX"),
    (1 << 8, "HT"),
    (1 << 9, "NC"),
    (1 << 10, "FL"),
    (1 << 11, "AT"),
    (1 << 12, "SO"),
    (1 << 13, "AP"),
    (1 << 14, "PF"),
    (1 << 15, "4K"),
    (1 << 16, "5K"),
    (1 << 17, "6K"),
    (1 << 18, "7K"),
    (1 << 19, "8K"),
    (1 << 20, "FI"),
    (1 << 21, "RD"),
    (1 << 22, "CN"),
    (1 << 23, "TP"),
    (1 << 24, "9K"),
    (1 << 25, "CO"),
    (1 << 26, "1K"),
    (1 << 27, "3K"),
    (1 << 28, "2K"),
    (1 << 29, "SV2"),
    (1 << 30, "MR"),
]


def normalize_mode(mode: str | int | None, default: str = "osu") -> str:
    if mode is None:
        return default
    if isinstance(mode, int):
        return MODE_INT_TO_NAME.get(mode, default)
    s = str(mode).strip().lower()
    if s.isdigit():
        return MODE_INT_TO_NAME.get(int(s), default)
    return MODE_INT_TO_NAME.get(MODE_NAME_TO_INT.get(s, -1), default)


def mode_to_int(mode: str) -> int:
    return MODE_NAME_TO_INT.get(normalize_mode(mode), 0)


def decode_legacy_mods(bits: int) -> list[str]:
    if not bits:
        return []
    mods: list[str] = []
    for flag, code in LEGACY_MOD_BITS:
        if bits & flag:
            mods.append(code)
    # NC implies DT bit; PF implies SD bit
    if "NC" in mods and "DT" in mods:
        mods.remove("DT")
    if "PF" in mods and "SD" in mods:
        mods.remove("SD")
    return mods


def format_duration(seconds: int | float) -> str:
    sec = max(0, int(round(seconds or 0)))
    m, s = divmod(sec, 60)
    if m >= 60:
        h, m = divmod(m, 60)
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def format_relative_time(iso_or_ts: str | int | float | None) -> str:
    if not iso_or_ts:
        return ""
    now = datetime.now(timezone.utc)
    dt: datetime | None = None
    if isinstance(iso_or_ts, (int, float)):
        try:
            dt = datetime.fromtimestamp(float(iso_or_ts), tz=timezone.utc)
        except Exception:
            return ""
    else:
        raw = str(iso_or_ts).strip()
        try:
            dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
        except Exception:
            return raw[:10]
    sec = max(0, int((now - dt).total_seconds()))
    if sec < 60:
        return "刚刚"
    if sec < 3600:
        return f"{sec // 60}分钟前"
    if sec < 86400:
        return f"{sec // 3600}小时前"
    if sec < 86400 * 30:
        return f"{sec // 86400}天前"
    if sec < 86400 * 365:
        return f"{sec // (86400 * 30)}月前"
    return f"{sec // (86400 * 365)}年前"


@dataclass
class ModEntry:
    acronym: str
    speed_change: float | None = None
    settings: dict[str, Any] = field(default_factory=dict)

    @property
    def sub_label(self) -> str:
        if self.speed_change is not None:
            return f"{self.speed_change:.2f}".rstrip("0").rstrip(".") + "x"
        if self.acronym in ("DT", "NC"):
            return "1.5x"
        if self.acronym in ("HT", "DC"):
            return "0.75x"
        return ""


@dataclass
class UserProfile:
    id: int
    username: str
    server: str = "bancho"
    mode: str = "osu"
    country_code: str = "CN"
    country_name: str = ""
    avatar_url: str = ""
    cover_url: str = ""
    join_date: str = ""
    global_rank: int | None = None
    country_rank: int | None = None
    peak_rank: int | None = None
    pp: float = 0.0
    accuracy: float = 0.0
    play_count: int = 0
    total_hits: int = 0
    play_time: int = 0
    level: int = 1
    level_progress: int = 0
    grade_counts: dict[str, int] = field(
        default_factory=lambda: {"ssh": 0, "ss": 0, "sh": 0, "s": 0, "a": 0}
    )
    rank_history: list[int] = field(default_factory=list)


@dataclass
class BeatmapDifficultyBrief:
    bid: int
    version: str
    stars: float
    mode: str = "osu"
    is_current: bool = False


@dataclass
class BeatmapInfo:
    bid: int
    sid: int
    title: str
    artist: str = ""
    version: str = ""
    creator: str = ""
    mode: str = "osu"
    status: str = "ranked"
    stars: float = 0.0
    cs: float = 4.0
    ar: float = 9.0
    od: float = 8.0
    hp: float = 5.0
    bpm: float = 180.0
    total_length: int = 0
    max_combo: int = 0
    count_circles: int = 0
    count_sliders: int = 0
    count_spinners: int = 0
    cover_url: str = ""
    fallback_cover_url: str = ""
    difficulties: list[BeatmapDifficultyBrief] = field(default_factory=list)

    @property
    def total_objects(self) -> int:
        return self.count_circles + self.count_sliders + self.count_spinners

    @property
    def status_cn(self) -> str:
        return STATUS_DISPLAY.get(self.status.lower(), self.status.upper() or "未知")


@dataclass
class ScoreRecord:
    score_id: int | None
    server: str
    mode: str
    beatmap: BeatmapInfo
    rank: str
    total_score: int
    accuracy: float  # 0..100 percentage
    max_combo: int
    passed: bool = True
    is_perfect: bool = False
    is_lazer: bool = True
    mods: list[ModEntry] = field(default_factory=list)
    pp: float | None = None
    weight_pct: float | None = None
    bp_index: int | None = None
    ended_at: str = ""
    # Normalized judgement counts
    n_geki: int = 0  # mania MAX
    n_300: int = 0
    n_katu: int = 0  # mania 200 / catch drop
    n_100: int = 0
    n_50: int = 0
    n_miss: int = 0
    # Optional player snapshot
    user_id: int | None = None
    username: str = ""

    @property
    def mod_acronyms(self) -> list[str]:
        return [m.acronym.upper() for m in self.mods]

    @property
    def is_fc(self) -> bool:
        if not self.passed or self.rank.upper() == "F":
            return False
        if self.is_perfect:
            return True
        if self.n_miss > 0:
            return False
        if self.beatmap.max_combo > 0:
            return self.max_combo >= max(1, self.beatmap.max_combo - 10)
        return self.n_miss == 0

    @property
    def rank_display(self) -> str:
        r = self.rank.upper()
        if not self.passed or r == "F":
            return "F"
        if r == "X":
            return "SS"
        if r == "XH":
            return "SSH"
        return r


@dataclass
class PpResult:
    stars: float = 0.0
    pp: float = 0.0
    pp_fc: float = 0.0
    pp_ss: float = 0.0
    pp_aim: float = 0.0
    pp_speed: float = 0.0
    pp_accuracy: float = 0.0
    cs: float = 4.0
    ar: float = 9.0
    od: float = 8.0
    hp: float = 5.0
    bpm: float = 180.0
    length_sec: int = 0
    max_combo: int = 0
    total_objects: int = 0
    clock_rate: float = 1.0
    strains: list[float] = field(default_factory=list)
    exact: bool = False


@dataclass
class MapSimResult:
    stars: float = 0.0
    cs: float = 4.0
    ar: float = 9.0
    od: float = 8.0
    hp: float = 5.0
    bpm: float = 180.0
    length_sec: int = 0
    max_combo: int = 0
    total_objects: int = 0
    pp_95: float = 0.0
    pp_98: float = 0.0
    pp_99: float = 0.0
    pp_100: float = 0.0
    strains: list[float] = field(default_factory=list)
    exact: bool = False


@dataclass
class MpSongItem:
    index: int
    bid: int
    sid: int
    title: str
    version: str
    creator: str
    stars: float
    mods: list[ModEntry]
    length_sec: int
    bpm: float
    cover_url: str
    fallback_cover_url: str = ""
    is_current: bool = False


@dataclass
class MpRoomInfo:
    room_id: int
    client: str  # "stb" | "lazer"
    name: str
    is_live: bool
    songs: list[MpSongItem] = field(default_factory=list)
    server: str = "bancho"
