"""Unified multi-server osu! API client (Bancho v2 + public fallback + ppy.sb + g0v0).

Also manages bounded image download & base64 data-URI caching with `fullsize.jpg`
artwork preference so Playwright renders stay fast, offline-safe, and never crop covers.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import html as html_lib
import json
import os
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .models import (
    BeatmapDifficultyBrief,
    BeatmapInfo,
    ModEntry,
    MpRoomInfo,
    MpSongItem,
    ScoreRecord,
    UserProfile,
    decode_legacy_mods,
    mode_to_int,
    normalize_mode,
)

try:
    from PIL import Image

    HAS_PIL = True
except Exception:
    HAS_PIL = False


class OsuApiError(Exception):
    """User-friendly error raised when osu! API requests fail."""


def _beatmap_cover_urls(sid: int, covers: dict[str, Any] | None = None) -> tuple[str, str]:
    """Always prefer fullsize.jpg (16:9 full artwork), with card@2x/cover@2x fallback."""
    c = covers or {}
    fallback = c.get("card@2x") or c.get("cover@2x") or c.get("cover") or ""
    if sid and sid > 0:
        primary = f"https://assets.ppy.sh/beatmaps/{sid}/covers/fullsize.jpg"
        if not fallback:
            fallback = f"https://assets.ppy.sh/beatmaps/{sid}/covers/cover@2x.jpg"
        return primary, fallback
    return fallback, fallback


def _parse_mods_v2(raw_mods: Any) -> list[ModEntry]:
    if not raw_mods:
        return []
    out: list[ModEntry] = []
    if isinstance(raw_mods, int):
        return [ModEntry(acronym=m) for m in decode_legacy_mods(raw_mods)]
    for item in raw_mods:
        if isinstance(item, str):
            out.append(ModEntry(acronym=item.upper()))
        elif isinstance(item, dict):
            acr = str(item.get("acronym") or "").upper()
            if not acr:
                continue
            settings = item.get("settings") or {}
            spd = settings.get("speed_change")
            out.append(
                ModEntry(
                    acronym=acr,
                    speed_change=float(spd) if spd is not None else None,
                    settings=settings if isinstance(settings, dict) else {},
                )
            )
    return out


def _parse_beatmap_v2(bm: dict[str, Any], bms: dict[str, Any] | None = None) -> BeatmapInfo:
    bms = bms or bm.get("beatmapset") or {}
    bid = int(bm.get("id") or 0)
    sid = int(bm.get("beatmapset_id") or bms.get("id") or 0)
    cover, fallback = _beatmap_cover_urls(sid, bms.get("covers"))

    diffs: list[BeatmapDifficultyBrief] = []
    if isinstance(bms.get("beatmaps"), list):
        for d in sorted(bms["beatmaps"], key=lambda x: float(x.get("difficulty_rating") or 0)):
            d_bid = int(d.get("id") or 0)
            diffs.append(
                BeatmapDifficultyBrief(
                    bid=d_bid,
                    version=str(d.get("version") or ""),
                    stars=float(d.get("difficulty_rating") or 0.0),
                    mode=normalize_mode(d.get("mode") or d.get("mode_int")),
                    is_current=(d_bid == bid),
                )
            )

    return BeatmapInfo(
        bid=bid,
        sid=sid,
        title=str(bms.get("title_unicode") or bms.get("title") or bm.get("title") or f"Beatmap #{bid}"),
        artist=str(bms.get("artist_unicode") or bms.get("artist") or ""),
        version=str(bm.get("version") or ""),
        creator=str(bms.get("creator") or ""),
        mode=normalize_mode(bm.get("mode") or bm.get("mode_int")),
        status=str(bm.get("status") or bms.get("status") or "ranked"),
        stars=float(bm.get("difficulty_rating") or 0.0),
        cs=float(bm.get("cs") or 4.0),
        ar=float(bm.get("ar") or 9.0),
        od=float(bm.get("accuracy") or 8.0),
        hp=float(bm.get("drain") or 5.0),
        bpm=float(bm.get("bpm") or bms.get("bpm") or 180.0),
        total_length=int(bm.get("total_length") or 0),
        max_combo=int(bm.get("max_combo") or 0),
        count_circles=int(bm.get("count_circles") or 0),
        count_sliders=int(bm.get("count_sliders") or 0),
        count_spinners=int(bm.get("count_spinners") or 0),
        cover_url=cover,
        fallback_cover_url=fallback,
        difficulties=diffs,
    )


def _parse_user_v2(u: dict[str, Any], server: str, mode: str) -> UserProfile:
    st = u.get("statistics") or {}
    country = u.get("country") or {}
    cover_obj = u.get("cover") or {}
    rank_hist = (u.get("rank_history") or {}).get("data") or []
    grades = st.get("grade_counts") or {}
    lv = st.get("level") or {}
    peak = (u.get("rank_highest") or {}).get("rank")
    return UserProfile(
        id=int(u.get("id") or 0),
        username=str(u.get("username") or ""),
        server=server,
        mode=mode,
        country_code=str(u.get("country_code") or country.get("code") or "CN").upper(),
        country_name=str(country.get("name") or ""),
        avatar_url=str(u.get("avatar_url") or ""),
        cover_url=str(cover_obj.get("url") or cover_obj.get("custom_url") or u.get("cover_url") or ""),
        join_date=str(u.get("join_date") or "")[:7],
        global_rank=st.get("global_rank"),
        country_rank=st.get("country_rank"),
        peak_rank=int(peak) if peak else None,
        pp=float(st.get("pp") or 0.0),
        accuracy=float(st.get("hit_accuracy") or 0.0),
        play_count=int(st.get("play_count") or 0),
        total_hits=int(st.get("total_hits") or 0),
        play_time=int(st.get("play_time") or 0),
        level=int(lv.get("current") or 1),
        level_progress=int(lv.get("progress") or 0),
        grade_counts={
            "ssh": int(grades.get("ssh") or 0),
            "ss": int(grades.get("ss") or 0),
            "sh": int(grades.get("sh") or 0),
            "s": int(grades.get("s") or 0),
            "a": int(grades.get("a") or 0),
        },
        rank_history=[int(x) for x in rank_hist if isinstance(x, (int, float)) and x > 0],
    )


def _parse_score_v2(
    s: dict[str, Any],
    server: str,
    mode_hint: str = "osu",
    beatmap_override: BeatmapInfo | None = None,
    bp_index: int | None = None,
) -> ScoreRecord:
    bm = beatmap_override or _parse_beatmap_v2(s.get("beatmap") or {}, s.get("beatmapset"))
    mods = _parse_mods_v2(s.get("mods"))
    mod_codes = {m.acronym for m in mods}

    # Classic vs Lazer detection
    is_lazer = (s.get("build_id") is not None) and ("CL" not in mod_codes)
    if s.get("legacy_score_id") and "CL" in mod_codes:
        is_lazer = False

    if is_lazer:
        total_score = int(s.get("total_score") or s.get("score") or 0)
    else:
        total_score = int(
            s.get("classic_total_score")
            or s.get("legacy_total_score")
            or s.get("score")
            or s.get("total_score")
            or 0
        )

    stat = s.get("statistics") or {}
    # Support both new Lazer keys (great/ok/meh/miss/perfect/good) and legacy keys (count_300/...)
    n_geki = int(stat.get("perfect") or stat.get("count_geki") or 0)
    n_300 = int(stat.get("great") or stat.get("count_300") or 0)
    n_katu = int(stat.get("good") or stat.get("large_tick_hit") or stat.get("count_katu") or 0)
    n_100 = int(stat.get("ok") or stat.get("count_100") or 0)
    n_50 = int(stat.get("meh") or stat.get("small_tick_hit") or stat.get("count_50") or 0)
    n_miss = int(stat.get("miss") or stat.get("count_miss") or 0)

    acc_raw = float(s.get("accuracy") or 0.0)
    acc_pct = acc_raw * 100.0 if acc_raw <= 1.0001 else acc_raw

    passed = bool(s.get("passed", True))
    rank = str(s.get("rank") or ("F" if not passed else "D")).upper()
    if rank == "F":
        passed = False

    weight = s.get("weight") or {}
    weight_pct = float(weight.get("percentage")) if isinstance(weight, dict) and weight.get("percentage") is not None else None

    score_mode = normalize_mode(s.get("mode") or s.get("ruleset_id") or bm.mode or mode_hint)
    user_obj = s.get("user") or {}

    return ScoreRecord(
        score_id=s.get("id"),
        server=server,
        mode=score_mode,
        beatmap=bm,
        rank=rank,
        total_score=total_score,
        accuracy=acc_pct,
        max_combo=int(s.get("max_combo") or 0),
        passed=passed,
        is_perfect=bool(s.get("is_perfect_combo") or s.get("perfect")),
        is_lazer=is_lazer,
        mods=mods,
        pp=float(s["pp"]) if s.get("pp") is not None else None,
        weight_pct=weight_pct,
        bp_index=bp_index,
        ended_at=str(s.get("ended_at") or s.get("created_at") or ""),
        n_geki=n_geki,
        n_300=n_300,
        n_katu=n_katu,
        n_100=n_100,
        n_50=n_50,
        n_miss=n_miss,
        user_id=int(s.get("user_id") or user_obj.get("id") or 0) or None,
        username=str(user_obj.get("username") or ""),
    )


class OsuApiClient:
    def __init__(
        self,
        *,
        client_id: int = 0,
        client_secret: str = "",
        proxy: str = "",
        sb_api_base: str = "https://api.ppy.sb/v1",
        gu_api_base: str = "https://lazer-api.g0v0.top/api/v2",
        gu_token: str = "",
        img_cache_dir: Path,
        max_img_cache: int = 250,
    ):
        self.client_id = int(client_id or 0)
        self.client_secret = str(client_secret or "").strip()
        self.sb_api_base = sb_api_base.rstrip("/")
        self.gu_api_base = gu_api_base.rstrip("/")
        self.gu_token = gu_token.strip()

        self.img_cache_dir = Path(img_cache_dir)
        self.img_cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_img_cache = max(50, int(max_img_cache))

        client_kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(18.0, connect=10.0),
            "follow_redirects": True,
            "headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
                "Accept": "application/json",
            },
        }
        if proxy and proxy.strip():
            client_kwargs["proxy"] = proxy.strip()

        self.http = httpx.AsyncClient(**client_kwargs)
        self._token: str = ""
        self._token_exp: float = 0.0
        self._token_lock = asyncio.Lock()

    async def close(self) -> None:
        await self.http.aclose()

    @property
    def has_bancho_oauth(self) -> bool:
        return self.client_id > 0 and bool(self.client_secret)

    # ------------------------------------------------------------------ #
    # Bancho OAuth2 Client Credentials
    # ------------------------------------------------------------------ #
    async def _get_bancho_token(self) -> str:
        if not self.has_bancho_oauth:
            raise OsuApiError("未配置 osu! OAuth client_id / client_secret")
        if self._token and time.time() < self._token_exp - 120:
            return self._token
        async with self._token_lock:
            if self._token and time.time() < self._token_exp - 120:
                return self._token
            resp = await self.http.post(
                "https://osu.ppy.sh/oauth/token",
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "grant_type": "client_credentials",
                    "scope": "public",
                },
            )
            if resp.status_code != 200:
                raise OsuApiError(f"osu! OAuth 鉴权失败 (HTTP {resp.status_code})，请检查 client_id / client_secret")
            data = resp.json()
            self._token = data["access_token"]
            self._token_exp = time.time() + float(data.get("expires_in", 86400))
            return self._token

    async def _bancho_v2_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        token = await self._get_bancho_token()
        url = f"https://osu.ppy.sh/api/v2{path}"
        resp = await self.http.get(
            url,
            params=params,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "x-api-version": "20240529",
            },
        )
        if resp.status_code == 404:
            raise OsuApiError("未找到目标数据（404），请检查用户名或 ID 是否正确。")
        if resp.status_code == 401:
            self._token = ""
            raise OsuApiError("osu! API Token 失效，请稍后重试或检查密钥。")
        if resp.status_code != 200:
            raise OsuApiError(f"osu! API 请求失败 (HTTP {resp.status_code})")
        return resp.json()

    async def _bancho_public_json_script(self, url: str, script_id: str) -> dict[str, Any]:
        """Fallback when OAuth is not configured: extract embedded JSON from osu.ppy.sh page."""
        resp = await self.http.get(url, headers={"Accept": "text/html"})
        if resp.status_code == 404:
            raise OsuApiError("未找到目标玩家或谱面（404）。")
        if resp.status_code != 200:
            raise OsuApiError(f"访问 osu! 公开页面失败 (HTTP {resp.status_code})")
        pat = rf'<script[^>]*id="{re.escape(script_id)}"[^>]*>(.*?)</script>'
        m = re.search(pat, resp.text, re.S)
        if m:
            return json.loads(m.group(1))
        # Modern osu! profile pages embed JSON in `data-initial-data="..."`
        m2 = re.search(r'data-initial-data="([^"]+)"', resp.text)
        if m2:
            return json.loads(html_lib.unescape(m2.group(1)))
        raise OsuApiError("未能从公开页面解析数据，建议在插件配置中填写 osu! OAuth 密钥。")

    # ------------------------------------------------------------------ #
    # Public unified methods
    # ------------------------------------------------------------------ #
    async def get_user(self, identifier: str | int, mode: str = "osu", server: str = "bancho") -> UserProfile:
        mode = normalize_mode(mode)
        if server == "sb":
            return await self._sb_get_user(identifier, mode)
        if server == "gu":
            return await self._gu_get_user(identifier, mode)
        return await self._bancho_get_user(identifier, mode)

    async def get_user_scores(
        self,
        user_id: int,
        score_type: str,  # "best" | "recent"
        *,
        mode: str = "osu",
        server: str = "bancho",
        include_fails: bool = True,
        limit: int = 10,
        offset: int = 0,
        rx_pool: bool = False,
    ) -> list[ScoreRecord]:
        mode = normalize_mode(mode)
        if server == "sb":
            return await self._sb_get_scores(user_id, score_type, mode, limit=limit, offset=offset, include_fails=include_fails, rx_pool=rx_pool)
        if server == "gu":
            return await self._gu_get_scores(user_id, score_type, mode, include_fails=include_fails, limit=limit, offset=offset)
        return await self._bancho_get_scores(user_id, score_type, mode, include_fails=include_fails, limit=limit, offset=offset)

    async def get_beatmap(self, bid: int | None = None, sid: int | None = None) -> BeatmapInfo:
        if bid:
            return await self._bancho_get_beatmap(bid)
        if sid:
            return await self._bancho_get_beatmapset_default(sid)
        raise OsuApiError("请提供谱面 ID（bid）或谱面链接。")

    async def get_beatmap_user_scores(
        self,
        bid: int,
        user_id: int,
        *,
        mode: str = "osu",
        server: str = "bancho",
    ) -> list[ScoreRecord]:
        mode = normalize_mode(mode)
        bm = await self.get_beatmap(bid=bid)
        if server == "bancho":
            if not self.has_bancho_oauth:
                raise OsuApiError("查询指定谱面成绩（!score）需要在插件配置中填写 osu! OAuth client_id 和 client_secret。")
            data = await self._bancho_v2_get(
                f"/beatmaps/{bid}/scores/users/{user_id}/all",
                params={"mode": mode},
            )
            raw_scores = data.get("scores") or []
            return [_parse_score_v2(s, "bancho", mode, beatmap_override=bm) for s in raw_scores]
        if server == "gu":
            data = await self._gu_get(
                f"/beatmaps/{bid}/scores/users/{user_id}/all",
                params={"mode": mode},
            )
            raw_scores = data.get("scores") or []
            return [_parse_score_v2(s, "gu", mode, beatmap_override=bm) for s in raw_scores]
        if server == "sb":
            # bancho.py v1: filter best/recent or call get_map_scores if available
            scores = await self._sb_get_scores(user_id, "best", mode, limit=100)
            matched = [s for s in scores if s.beatmap.bid == bid]
            if matched:
                return matched
            rec = await self._sb_get_scores(user_id, "recent", mode, limit=50)
            return [s for s in rec if s.beatmap.bid == bid]
        return []

    async def get_mp_room(self, room_id: int, kind: str = "stb") -> MpRoomInfo:
        if not self.has_bancho_oauth:
            raise OsuApiError("视奸多人房间（!mp）需要在插件配置中填写 osu! OAuth client_id 和 client_secret。")
        if kind == "lazer":
            return await self._bancho_get_lazer_room(room_id)
        return await self._bancho_get_stb_match(room_id)

    # ------------------------------------------------------------------ #
    # Bancho implementation (API v2 + public fallback)
    # ------------------------------------------------------------------ #
    async def _bancho_get_user(self, identifier: str | int, mode: str) -> UserProfile:
        ident_str = str(identifier).strip()
        if self.has_bancho_oauth:
            key = ident_str if ident_str.isdigit() else f"@{quote(ident_str)}"
            data = await self._bancho_v2_get(f"/users/{key}/{mode}")
            return _parse_user_v2(data, "bancho", mode)

        # Public fallback
        url = f"https://osu.ppy.sh/users/{quote(ident_str)}/{mode}"
        payload = await self._bancho_public_json_script(url, "json-user")
        # Public page wraps under {"user": ...} or returns user directly
        user_obj = payload.get("user") if isinstance(payload, dict) and "user" in payload else payload
        return _parse_user_v2(user_obj, "bancho", mode)

    async def _bancho_get_scores(
        self,
        user_id: int,
        score_type: str,
        mode: str,
        *,
        include_fails: bool,
        limit: int,
        offset: int,
    ) -> list[ScoreRecord]:
        params: dict[str, Any] = {
            "mode": mode,
            "limit": limit,
            "offset": offset,
        }
        if score_type == "recent":
            params["include_fails"] = "1" if include_fails else "0"

        if self.has_bancho_oauth:
            rows = await self._bancho_v2_get(f"/users/{user_id}/scores/{score_type}", params=params)
        else:
            resp = await self.http.get(
                f"https://osu.ppy.sh/users/{user_id}/scores/{score_type}",
                params=params,
            )
            if resp.status_code != 200:
                raise OsuApiError(f"拉取成绩失败 (HTTP {resp.status_code})，建议配置 OAuth 密钥。")
            rows = resp.json()

        out: list[ScoreRecord] = []
        for idx, s in enumerate(rows or []):
            bp_i = (offset + idx + 1) if score_type == "best" else None
            out.append(_parse_score_v2(s, "bancho", mode, bp_index=bp_i))
        return out

    async def _bancho_get_beatmap(self, bid: int) -> BeatmapInfo:
        if self.has_bancho_oauth:
            bm = await self._bancho_v2_get(f"/beatmaps/{bid}")
            sid = int(bm.get("beatmapset_id") or (bm.get("beatmapset") or {}).get("id") or 0)
            bms = bm.get("beatmapset") or {}
            if sid > 0:
                try:
                    bms = await self._bancho_v2_get(f"/beatmapsets/{sid}")
                except Exception:
                    pass
            return _parse_beatmap_v2(bm, bms)

        bms = await self._bancho_public_json_script(f"https://osu.ppy.sh/b/{bid}", "json-beatmapset")
        target = next((x for x in bms.get("beatmaps") or [] if int(x.get("id") or 0) == bid), None)
        if not target:
            raise OsuApiError(f"未找到谱面 #{bid}")
        return _parse_beatmap_v2(target, bms)

    async def _bancho_get_beatmapset_default(self, sid: int) -> BeatmapInfo:
        if self.has_bancho_oauth:
            bms = await self._bancho_v2_get(f"/beatmapsets/{sid}")
        else:
            bms = await self._bancho_public_json_script(f"https://osu.ppy.sh/s/{sid}", "json-beatmapset")
        maps = bms.get("beatmaps") or []
        if not maps:
            raise OsuApiError(f"谱面集 s/{sid} 中没有难度。")
        # Pick highest star rating difficulty by default
        best_bm = max(maps, key=lambda x: float(x.get("difficulty_rating") or 0))
        return _parse_beatmap_v2(best_bm, bms)

    async def _bancho_get_stb_match(self, match_id: int) -> MpRoomInfo:
        data = await self._bancho_v2_get(f"/matches/{match_id}", params={"limit": 100})
        match = data.get("match") or {}
        events = list(data.get("events") or [])

        # Fetch up to 2 extra pages forward if match is long so latest games are always included
        latest_eid = data.get("latest_event_id")
        for _ in range(2):
            if not events:
                break
            last_id = events[-1].get("id")
            if latest_eid and last_id and int(last_id) >= int(latest_eid):
                break
            if len(events) < 90:
                break
            more = await self._bancho_v2_get(f"/matches/{match_id}", params={"after": last_id, "limit": 100})
            new_ev = more.get("events") or []
            if not new_ev:
                break
            events.extend(new_ev)

        games = [ev["game"] for ev in events if isinstance(ev, dict) and ev.get("game")]
        is_live = match.get("end_time") is None

        songs: list[MpSongItem] = []
        total_games = len(games)
        # Newest first so the currently playing / latest song appears top-left
        for rev_i, g in enumerate(reversed(games)):
            bm = g.get("beatmap") or {}
            bms = bm.get("beatmapset") or {}
            bid = int(bm.get("id") or 0)
            sid = int(bm.get("beatmapset_id") or bms.get("id") or 0)
            cover, fallback = _beatmap_cover_urls(sid, bms.get("covers"))
            mods = _parse_mods_v2(g.get("mods"))
            idx = total_games - rev_i
            is_now = (rev_i == 0) and (is_live or g.get("end_time") is None)
            songs.append(
                MpSongItem(
                    index=idx,
                    bid=bid,
                    sid=sid,
                    title=str(bms.get("title_unicode") or bms.get("title") or f"Beatmap #{bid}"),
                    version=str(bm.get("version") or ""),
                    creator=str(bms.get("creator") or ""),
                    stars=float(bm.get("difficulty_rating") or 0.0),
                    mods=mods,
                    length_sec=int(bm.get("total_length") or 0),
                    bpm=float(bm.get("bpm") or 0.0),
                    cover_url=cover,
                    fallback_cover_url=fallback,
                    is_current=is_now,
                )
            )
            if len(songs) >= 16:
                break

        return MpRoomInfo(
            room_id=int(match.get("id") or match_id),
            client="stb",
            name=str(match.get("name") or f"Match #{match_id}"),
            is_live=is_live,
            songs=songs,
            server="bancho",
        )

    async def _bancho_get_lazer_room(self, room_id: int) -> MpRoomInfo:
        data = await self._bancho_v2_get(f"/rooms/{room_id}")
        playlist = data.get("playlist") or []
        is_live = bool(data.get("active", data.get("ends_at") is None))

        songs: list[MpSongItem] = []
        current_marked = False
        for i, item in enumerate(playlist[:16], 1):
            bm = item.get("beatmap") or {}
            bms = bm.get("beatmapset") or {}
            bid = int(bm.get("id") or item.get("beatmap_id") or 0)
            sid = int(bm.get("beatmapset_id") or bms.get("id") or 0)
            cover, fallback = _beatmap_cover_urls(sid, bms.get("covers"))
            mods = _parse_mods_v2(item.get("required_mods"))
            expired = bool(item.get("expired", False))
            is_now = False
            if is_live and not expired and not current_marked:
                is_now = True
                current_marked = True
            songs.append(
                MpSongItem(
                    index=i,
                    bid=bid,
                    sid=sid,
                    title=str(bms.get("title_unicode") or bms.get("title") or f"Beatmap #{bid}"),
                    version=str(bm.get("version") or ""),
                    creator=str(bms.get("creator") or ""),
                    stars=float(bm.get("difficulty_rating") or 0.0),
                    mods=mods,
                    length_sec=int(bm.get("total_length") or 0),
                    bpm=float(bm.get("bpm") or 0.0),
                    cover_url=cover,
                    fallback_cover_url=fallback,
                    is_current=is_now,
                )
            )
        # If all items had no active flag, highlight the latest item when live
        if is_live and songs and not current_marked:
            songs[-1].is_current = True

        return MpRoomInfo(
            room_id=int(data.get("id") or room_id),
            client="lazer",
            name=str(data.get("name") or f"Lazer Room #{room_id}"),
            is_live=is_live,
            songs=songs,
            server="bancho",
        )

    # ------------------------------------------------------------------ #
    # Private Server: ppy.sb (bancho.py v1)
    # ------------------------------------------------------------------ #
    async def _sb_get(self, endpoint: str, params: dict[str, Any]) -> dict[str, Any]:
        url = f"{self.sb_api_base}/{endpoint.lstrip('/')}"
        try:
            resp = await self.http.get(url, params=params)
        except Exception as e:
            raise OsuApiError(f"连接 ppy.sb 私服失败：{e}")
        if resp.status_code != 200:
            raise OsuApiError(f"ppy.sb API 返回 HTTP {resp.status_code}")
        data = resp.json()
        if data.get("status") != "success":
            raise OsuApiError(f"ppy.sb 查询失败：{data.get('status') or '未找到数据'}")
        return data

    async def _sb_get_user(self, identifier: str | int, mode: str) -> UserProfile:
        ident = str(identifier).strip()
        params: dict[str, Any] = {"scope": "all"}
        if ident.isdigit():
            params["id"] = int(ident)
        else:
            params["name"] = ident
        data = await self._sb_get("get_player_info", params)
        player = data.get("player") or {}
        info = player.get("info") or {}
        stats_map = player.get("stats") or {}
        m_int = mode_to_int(mode)
        # Prefer vanilla mode; if RX stats have higher pp and vanilla is 0, fall back to RX (mode + 4)
        st = stats_map.get(str(m_int)) or {}
        rx_st = stats_map.get(str(m_int + 4)) or {}
        if float(st.get("pp") or 0) <= 0 and float(rx_st.get("pp") or 0) > 0:
            st = rx_st

        uid = int(info.get("id") or 0)
        return UserProfile(
            id=uid,
            username=str(info.get("name") or ident),
            server="sb",
            mode=mode,
            country_code=str(info.get("country") or "CN").upper(),
            avatar_url=f"https://a.ppy.sb/{uid}" if uid else "",
            cover_url="",
            join_date=str(info.get("creation_time") or "")[:7],
            global_rank=st.get("rank") or st.get("global_rank"),
            country_rank=st.get("country_rank"),
            pp=float(st.get("pp") or 0.0),
            accuracy=float(st.get("acc") or st.get("accuracy") or 0.0),
            play_count=int(st.get("plays") or st.get("playcount") or 0),
            total_hits=int(st.get("total_hits") or 0),
            play_time=int(st.get("playtime") or 0),
            level=int(st.get("level") or 1),
            level_progress=0,
            grade_counts={
                "ssh": int(st.get("xh_count") or 0),
                "ss": int(st.get("x_count") or 0),
                "sh": int(st.get("sh_count") or 0),
                "s": int(st.get("s_count") or 0),
                "a": int(st.get("a_count") or 0),
            },
        )

    async def _sb_get_scores(
        self,
        user_id: int,
        score_type: str,
        mode: str,
        *,
        limit: int = 10,
        offset: int = 0,
        include_fails: bool = True,
        rx_pool: bool = False,
    ) -> list[ScoreRecord]:
        m_int = mode_to_int(mode)
        if rx_pool and m_int in (0, 1, 2):
            m_int += 4
        params = {
            "id": user_id,
            "scope": score_type,
            "mode": m_int,
            "limit": min(100, offset + limit),
            "include_loved": 1,
            "include_failed": 1 if include_fails else 0,
        }
        data = await self._sb_get("get_player_scores", params)
        rows = (data.get("scores") or [])[offset : offset + limit]
        out: list[ScoreRecord] = []
        for idx, s in enumerate(rows):
            bm_raw = s.get("beatmap") or {}
            bid = int(bm_raw.get("id") or s.get("beatmap_id") or 0)
            sid = int(bm_raw.get("set_id") or 0)
            cover, fallback = _beatmap_cover_urls(sid)
            bm = BeatmapInfo(
                bid=bid,
                sid=sid,
                title=str(bm_raw.get("title") or f"Beatmap #{bid}"),
                artist=str(bm_raw.get("artist") or ""),
                version=str(bm_raw.get("version") or ""),
                creator=str(bm_raw.get("creator") or ""),
                mode=mode,
                status="ranked",
                stars=float(bm_raw.get("diff") or 0.0),
                cs=float(bm_raw.get("cs") or 4.0),
                ar=float(bm_raw.get("ar") or 9.0),
                od=float(bm_raw.get("od") or 8.0),
                hp=float(bm_raw.get("hp") or 5.0),
                bpm=float(bm_raw.get("bpm") or 180.0),
                total_length=int(bm_raw.get("total_length") or 0),
                max_combo=int(bm_raw.get("max_combo") or 0),
                cover_url=cover,
                fallback_cover_url=fallback,
            )
            mods = _parse_mods_v2(int(s.get("mods") or 0))
            grade = str(s.get("grade") or "D").upper()
            passed = grade != "F" and int(s.get("status", 1)) != 0
            out.append(
                ScoreRecord(
                    score_id=s.get("id"),
                    server="sb",
                    mode=mode,
                    beatmap=bm,
                    rank=grade,
                    total_score=int(s.get("score") or 0),
                    accuracy=float(s.get("acc") or 0.0),
                    max_combo=int(s.get("max_combo") or 0),
                    passed=passed,
                    is_perfect=bool(s.get("perfect")),
                    is_lazer=False,
                    mods=mods,
                    pp=float(s["pp"]) if s.get("pp") is not None else None,
                    bp_index=(offset + idx + 1) if score_type == "best" else None,
                    ended_at=str(s.get("play_time") or ""),
                    n_geki=int(s.get("ngeki") or 0),
                    n_300=int(s.get("n300") or 0),
                    n_katu=int(s.get("nkatu") or 0),
                    n_100=int(s.get("n100") or 0),
                    n_50=int(s.get("n50") or 0),
                    n_miss=int(s.get("nmiss") or s.get("misses") or 0),
                    user_id=user_id,
                )
            )
        return out

    # ------------------------------------------------------------------ #
    # Private Server: g0v0 (Lazer API v2 compatible)
    # ------------------------------------------------------------------ #
    async def _gu_get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        url = f"{self.gu_api_base}{path}"
        headers = {"Accept": "application/json"}
        if self.gu_token:
            headers["Authorization"] = f"Bearer {self.gu_token}"
        try:
            resp = await self.http.get(url, params=params, headers=headers)
        except Exception as e:
            raise OsuApiError(f"连接咕哦服 (g0v0) 失败：{e}")
        if resp.status_code == 404:
            raise OsuApiError("在咕哦服未找到目标数据（404）。")
        if resp.status_code != 200:
            raise OsuApiError(f"咕哦服 API 返回 HTTP {resp.status_code}")
        return resp.json()

    async def _gu_get_user(self, identifier: str | int, mode: str) -> UserProfile:
        ident = str(identifier).strip()
        key = ident if ident.isdigit() else f"@{quote(ident)}"
        data = await self._gu_get(f"/users/{key}/{mode}")
        return _parse_user_v2(data, "gu", mode)

    async def _gu_get_scores(
        self,
        user_id: int,
        score_type: str,
        mode: str,
        *,
        include_fails: bool,
        limit: int,
        offset: int,
    ) -> list[ScoreRecord]:
        params: dict[str, Any] = {"mode": mode, "limit": limit, "offset": offset}
        if score_type == "recent":
            params["include_fails"] = "1" if include_fails else "0"
        rows = await self._gu_get(f"/users/{user_id}/scores/{score_type}", params=params)
        return [
            _parse_score_v2(s, "gu", mode, bp_index=(offset + i + 1) if score_type == "best" else None)
            for i, s in enumerate(rows or [])
        ]

    # ------------------------------------------------------------------ #
    # Image caching & Data URI helpers (fullsize.jpg -> fallback)
    # ------------------------------------------------------------------ #
    def _prune_img_cache(self) -> None:
        files = list(self.img_cache_dir.glob("*"))
        if len(files) <= self.max_img_cache:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: len(files) - self.max_img_cache]:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    async def fetch_image_data_uri(
        self,
        url: str,
        fallback_url: str = "",
        max_width: int = 1280,
    ) -> str:
        """Download image with local LRU cache & aspect-preserving resize, return data URI."""
        candidates = [u for u in (url, fallback_url) if u]
        if not candidates:
            return ""

        for cand in candidates:
            key = hashlib.md5(f"{cand}:{max_width}".encode()).hexdigest()[:16]
            fp = self.img_cache_dir / f"{key}.jpg"
            if fp.exists() and fp.stat().st_size > 128:
                try:
                    os.utime(fp, None)
                    return "data:image/jpeg;base64," + base64.b64encode(fp.read_bytes()).decode("ascii")
                except OSError:
                    pass
            try:
                resp = await self.http.get(cand, timeout=10.0)
                if resp.status_code != 200 or len(resp.content) < 128:
                    continue
                raw = resp.content
                if HAS_PIL:
                    raw = await asyncio.to_thread(self._normalize_image_bytes, raw, max_width)
                fp.write_bytes(raw)
                self._prune_img_cache()
                return "data:image/jpeg;base64," + base64.b64encode(raw).decode("ascii")
            except Exception:
                continue
        return ""

    @staticmethod
    def _normalize_image_bytes(raw: bytes, max_width: int) -> bytes:
        im = Image.open(BytesIO(raw))
        if im.mode in ("RGBA", "LA", "P"):
            bg = Image.new("RGB", im.size, (20, 24, 43))
            im = im.convert("RGBA")
            bg.paste(im, mask=im.split()[-1])
            im = bg
        else:
            im = im.convert("RGB")
        if im.width > max_width:
            nh = max(1, round(im.height * max_width / im.width))
            im = im.resize((max_width, nh), Image.Resampling.LANCZOS)
        buf = BytesIO()
        im.save(buf, "JPEG", quality=88, optimize=True)
        return buf.getvalue()
