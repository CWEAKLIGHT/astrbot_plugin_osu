"""Command and argument parser compatible with YumuBot / osu! chat habits.

Supports prefixes: `!`, `！`, `/`
Supports 8 main commands (+ help entry `osu` + `unbind`):
  bind, info, re, pr, bp, score, map, mp, osu
Supports universal modifiers anywhere in arguments:
  - Mode:   :0 / :1 / :2 / :3 / :osu / :taiko / :catch / :mania (also full-width `：`)
  - Server: &sb / &gu / &bancho
  - Mods:   +HDDT / +HR / +HD,DT / +DT(1.25)
  - Range:  11-20 / 3 / #3 / p2
  - Links:  osu.ppy.sh/b/..., /beatmapsets/...#osu/..., /s/..., /multiplayer/rooms/..., /community/matches/...
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .models import ModEntry, normalize_mode

COMMAND_ALIASES: dict[str, str] = {
    # Bind / unbind
    "bind": "bind",
    "link": "bind",
    "setuser": "bind",
    "ymbind": "bind",
    "unbind": "unbind",
    "ubind": "unbind",
    "unlink": "unbind",
    # Info
    "info": "info",
    "i": "info",
    "me": "info",
    "u": "info",
    "user": "info",
    "stat": "info",
    "stats": "info",
    "ymi": "info",
    "yminfo": "info",
    # Recent (include fails)
    "re": "re",
    "r": "re",
    "rs": "re",
    "recent": "re",
    "ymre": "re",
    "ymr": "re",
    # Pass recent (exclude fails)
    "pr": "pr",
    "p": "pr",
    "pass": "pr",
    "ympr": "pr",
    "ymp": "pr",
    # Best performance
    "bp": "bp",
    "b": "bp",
    "top": "bp",
    "best": "bp",
    "ymbp": "bp",
    "ymb": "bp",
    # Beatmap score
    "score": "score",
    "s": "score",
    "sc": "score",
    "ymscore": "score",
    "yms": "score",
    # Beatmap info & simulated PP
    "map": "map",
    "m": "map",
    "beatmap": "map",
    "bmap": "map",
    "ymm": "map",
    "ymmap": "map",
    # Multiplayer room peek
    "mp": "mp",
    "match": "mp",
    "room": "mp",
    "ymmp": "mp",
    # Gamemode quick switch
    "gamemode": "gamemode",
    "gm": "gamemode",
    "mode": "gamemode",
    "setmode": "gamemode",
    # Help & personal preferences
    "osu": "osu",
    "osuhelp": "osu",
    "ymhelp": "osu",
    "help": "osu",
}

SERVER_ALIASES: dict[str, str] = {
    "bancho": "bancho",
    "ppy": "bancho",
    "official": "bancho",
    "sb": "sb",
    "ppysb": "sb",
    "gu": "gu",
    "g0v0": "gu",
    "govo": "gu",
}

# Known 3-char mods so `+HDDTSV2` splits cleanly
THREE_CHAR_MODS = {"SV2"}

RE_CMD_HEAD = re.compile(r"^[!！/]([a-zA-Z]+)(.*)$", re.DOTALL)
RE_MODE_TOKEN = re.compile(r"^[:：](0|1|2|3|osu|std|standard|taiko|catch|ctb|fruits|mania)$", re.I)
RE_SERVER_TOKEN = re.compile(r"^&([a-zA-Z0-9_]+)$")
RE_MOD_SPEED = re.compile(r"^(DT|NC|HT|DC)\(([0-9]+(?:\.[0-9]+)?)\)$", re.I)
RE_RANGE_TOKEN = re.compile(r"^#?(\d{1,3})\s*[-~]\s*(\d{1,3})$")
RE_PAGE_TOKEN = re.compile(r"^p(\d{1,2})$", re.I)
RE_INDEX_TOKEN = re.compile(r"^#?(\d{1,3})$")

RE_OSU_BID_URL = re.compile(
    r"osu\.ppy\.sh/(?:beatmapsets/\d+#(?:osu|taiko|fruits|mania)/(\d+)|(?:b|beatmaps)/(\d+))",
    re.I,
)
RE_OSU_SID_URL = re.compile(r"osu\.ppy\.sh/(?:beatmapsets|s)/(\d+)", re.I)
RE_LAZER_ROOM_URL = re.compile(r"osu\.ppy\.sh/multiplayer/rooms/(\d+)", re.I)
RE_STB_MATCH_URL = re.compile(r"osu\.ppy\.sh/community/matches/(\d+)", re.I)


@dataclass
class ParsedCommand:
    cmd: str  # canonical command name
    raw_cmd: str
    args_text: str
    target_user: str | None = None
    mode: str | None = None
    server: str | None = None
    mods: list[ModEntry] = field(default_factory=list)
    index: int | None = None
    range_start: int | None = None
    range_end: int | None = None
    bid: int | None = None
    sid: int | None = None
    mp_id: int | None = None
    mp_kind: str | None = None  # "lazer" | "stb"
    sub_args: list[str] = field(default_factory=list)


def parse_mods_string(raw: str) -> list[ModEntry]:
    """Parse `+HDDT`, `+HD,DT(1.25)`, `+SV2HR` into ModEntry list."""
    text = raw.lstrip("+").strip()
    if not text:
        return []
    result: list[ModEntry] = []
    seen: set[str] = set()

    chunks = [c.strip() for c in re.split(r"[,;/\s]+", text) if c.strip()]
    for chunk in chunks:
        m_spd = RE_MOD_SPEED.match(chunk)
        if m_spd:
            code = m_spd.group(1).upper()
            spd = max(0.5, min(2.0, float(m_spd.group(2))))
            if code not in seen:
                result.append(ModEntry(acronym=code, speed_change=spd))
                seen.add(code)
            continue

        up = chunk.upper()
        if up == "NM" or up == "NONE":
            continue
        i = 0
        while i < len(up):
            # Support inline speed like DT(1.25) inside concatenated string
            rem = up[i:]
            m_inline = re.match(r"^(DT|NC|HT|DC)\(([0-9]+(?:\.[0-9]+)?)\)", rem)
            if m_inline:
                code = m_inline.group(1)
                spd = max(0.5, min(2.0, float(m_inline.group(2))))
                if code not in seen:
                    result.append(ModEntry(acronym=code, speed_change=spd))
                    seen.add(code)
                i += m_inline.end()
                continue
            matched_3 = next((t for t in THREE_CHAR_MODS if rem.startswith(t)), None)
            if matched_3:
                if matched_3 not in seen:
                    result.append(ModEntry(acronym=matched_3))
                    seen.add(matched_3)
                i += len(matched_3)
                continue
            code = up[i : i + 2]
            if len(code) == 2 and code.isalnum():
                if code not in seen:
                    result.append(ModEntry(acronym=code))
                    seen.add(code)
            i += 2
    return result


def parse_command(text: str) -> ParsedCommand | None:
    """Parse an incoming chat message. Returns None if not an osu! plugin command."""
    stripped = (text or "").strip()
    if not stripped:
        return None

    m = RE_CMD_HEAD.match(stripped)
    if not m:
        return None

    raw_cmd = m.group(1).lower()
    rest = m.group(2)

    # Keep `/help` free for AstrBot's built-in global help; only handle `!help` / `！help`
    if raw_cmd == "help" and stripped.startswith("/"):
        return None

    # Normalize full-width / half-width colon with optional spaces for mode modifiers:
    # e.g. `!bp: 3`, `!bp： 3`, `!bp : 3`, `!bp ： mania`, `!bp:3&sb`, `!bp&sb： 3` (never touches `https://`)
    mode_pat = r"(0|1|2|3|osu|std|standard|taiko|catch|ctb|fruits|mania)"
    rest = re.sub(rf"^[:：]\s*{mode_pat}(?=\s|&|$)", r" :\1 ", rest, flags=re.I)
    rest = re.sub(rf"(&[a-zA-Z0-9_]+)[:：]\s*{mode_pat}(?=\s|$)", r"\1 :\2 ", rest, flags=re.I)
    rest = re.sub(rf"(^|\s)[:：]\s*{mode_pat}(?=\s|&|$)", r"\1:\2 ", rest, flags=re.I)

    # Support compact attached suffixes right after command word:
    # e.g. `!bp:3`, `!pr&sb`, `!info:1&gu`
    attached_prefix = ""
    if rest and rest[0] in (":", "：", "&"):
        sp = re.split(r"\s+", rest, maxsplit=1)
        attached_prefix = sp[0]
        rest = sp[1] if len(sp) > 1 else ""
    elif rest and not rest[0].isspace():
        # Something like `!bp1` or `!re2`? Allow digits directly after short cmds (`re2`, `pr3`, `bp1`)
        if re.match(r"^\d{1,3}(\s|$)", rest) and raw_cmd in ("re", "r", "pr", "p", "bp", "b", "gm", "gamemode", "mode"):
            rest = " " + rest
        else:
            return None

    canonical = COMMAND_ALIASES.get(raw_cmd)
    if not canonical:
        return None

    # Split attached prefix like `:3&sb` into separate modifier tokens
    attached_tokens: list[str] = []
    if attached_prefix:
        attached_tokens = re.findall(r"[:：][^:：&\s]+|&[^:：&\s]+", attached_prefix)

    tokens = attached_tokens + [t for t in rest.strip().split() if t]
    parsed = ParsedCommand(cmd=canonical, raw_cmd=raw_cmd, args_text=rest.strip())

    leftover: list[str] = []
    for tok in tokens:
        # 1. Mode modifier
        m_mode = RE_MODE_TOKEN.match(tok)
        if m_mode:
            parsed.mode = normalize_mode(m_mode.group(1))
            continue

        # 2. Server modifier
        m_srv = RE_SERVER_TOKEN.match(tok)
        if m_srv:
            srv = SERVER_ALIASES.get(m_srv.group(1).lower())
            if srv:
                parsed.server = srv
                continue

        # 3. Mod modifier (+HDDT)
        if tok.startswith("+") and len(tok) >= 2:
            parsed.mods.extend(parse_mods_string(tok))
            continue

        # 4. Multiplayer room URLs
        m_lazer = RE_LAZER_ROOM_URL.search(tok)
        if m_lazer:
            parsed.mp_kind = "lazer"
            parsed.mp_id = int(m_lazer.group(1))
            continue
        m_stb = RE_STB_MATCH_URL.search(tok)
        if m_stb:
            parsed.mp_kind = "stb"
            parsed.mp_id = int(m_stb.group(1))
            continue

        # 5. Beatmap URLs
        m_bid_url = RE_OSU_BID_URL.search(tok)
        if m_bid_url:
            parsed.bid = int(m_bid_url.group(1) or m_bid_url.group(2))
            continue
        m_sid_url = RE_OSU_SID_URL.search(tok)
        if m_sid_url:
            parsed.sid = int(m_sid_url.group(1))
            continue

        # 6. Command-specific positional parsing
        if canonical == "mp":
            if tok.lower().startswith("lazer:") and tok[6:].isdigit():
                parsed.mp_kind = "lazer"
                parsed.mp_id = int(tok[6:])
                continue
            if tok.lstrip("#").isdigit() and parsed.mp_id is None:
                parsed.mp_kind = "stb"
                parsed.mp_id = int(tok.lstrip("#"))
                continue

        if canonical in ("map", "score"):
            if tok.lower().startswith("s/") and tok[2:].isdigit() and parsed.sid is None:
                parsed.sid = int(tok[2:])
                continue
            if tok.lstrip("#").isdigit() and parsed.bid is None:
                val = int(tok.lstrip("#"))
                # osu beatmap IDs are normally >= 40; smaller numbers in score might not be bid, still accept if first numeric
                parsed.bid = val
                continue

        if canonical in ("bp", "re", "pr"):
            m_rng = RE_RANGE_TOKEN.match(tok)
            if m_rng:
                s_i, e_i = int(m_rng.group(1)), int(m_rng.group(2))
                parsed.range_start = max(1, min(s_i, e_i))
                parsed.range_end = min(100, max(s_i, e_i))
                continue
            m_pg = RE_PAGE_TOKEN.match(tok)
            if m_pg and canonical == "bp":
                pg = max(1, min(10, int(m_pg.group(1))))
                parsed.range_start = (pg - 1) * 10 + 1
                parsed.range_end = pg * 10
                continue
            m_idx = RE_INDEX_TOKEN.match(tok)
            if m_idx and parsed.index is None:
                val = int(m_idx.group(1))
                if 1 <= val <= 100:
                    parsed.index = val
                    continue

        leftover.append(tok)

    parsed.sub_args = leftover
    if leftover and canonical in ("bind", "info", "re", "pr", "bp", "score"):
        parsed.target_user = " ".join(leftover).strip()

    return parsed
