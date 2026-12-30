"""Exact PP, difficulty, attributes, and strain-curve calculation powered by rosu-pp-py.

Includes a bounded LRU disk cache for `.osu` beatmap files with mirror fallbacks
and graceful fallback estimation if a beatmap cannot be downloaded or parsed.
"""

from __future__ import annotations

import asyncio
import math
import os
import time
from pathlib import Path
from typing import Iterable

import httpx

from .models import (
    BeatmapInfo,
    MapSimResult,
    ModEntry,
    PpResult,
    ScoreRecord,
    mode_to_int,
    normalize_mode,
)

try:
    import rosu_pp_py as rosu  # type: ignore

    HAS_ROSU = True
except Exception:
    rosu = None
    HAS_ROSU = False

OSU_MIRRORS = (
    "https://osu.ppy.sh/osu/{bid}",
    "https://catboy.best/osu/{bid}",
    "https://osu.direct/api/osu/{bid}",
)

# Mods accepted safely by rosu-pp-py acronym parser (skip unsupported vanity/fun mods if needed)
ROSU_SAFE_MODS = {
    "NF", "EZ", "TD", "HD", "HR", "SD", "DT", "RX", "HT", "NC", "FL",
    "SO", "AP", "PF", "CL", "DC", "DA", "MR", "BL", "TC", "AC", "FI",
    "RD", "CO", "1K", "2K", "3K", "4K", "5K", "6K", "7K", "8K", "9K",
}


def _resample_strains(values: list[float], target_len: int = 42) -> list[float]:
    """Normalize and resample raw strain sections into target_len floats in [0.0, 1.0]."""
    if not values:
        return []
    n = len(values)
    vmax = max(values)
    if vmax <= 1e-6:
        return [0.05] * target_len

    out: list[float] = []
    if n <= target_len:
        # Linear interpolation up to target_len
        for i in range(target_len):
            pos = i * (n - 1) / max(1, target_len - 1)
            lo = int(math.floor(pos))
            hi = min(n - 1, lo + 1)
            frac = pos - lo
            v = values[lo] * (1.0 - frac) + values[hi] * frac
            out.append(max(0.0, min(1.0, v / vmax)))
    else:
        # Bucket peak-weighted average so sharp difficulty spikes stay visible
        step = n / target_len
        for i in range(target_len):
            s = int(i * step)
            e = max(s + 1, int((i + 1) * step))
            seg = values[s:e]
            peak = max(seg)
            avg = sum(seg) / len(seg)
            v = peak * 0.65 + avg * 0.35
            out.append(max(0.0, min(1.0, v / vmax)))
    return out


def _extract_combined_strains(st) -> list[float]:
    """Combine per-skill strain arrays returned by rosu_pp_py.Difficulty.strains()."""
    if st is None:
        return []
    if getattr(st, "aim", None):
        aim = list(st.aim)
        spd = list(getattr(st, "speed", []) or [])
        fl = list(getattr(st, "flashlight", []) or [])
        n = max(len(aim), len(spd), len(fl))
        combined = []
        for i in range(n):
            v = (aim[i] if i < len(aim) else 0.0) + (spd[i] if i < len(spd) else 0.0)
            if i < len(fl):
                v += fl[i] * 0.5
            combined.append(v)
        return combined
    if getattr(st, "stamina", None):
        stam = list(st.stamina)
        rhy = list(getattr(st, "rhythm", []) or [])
        col = list(getattr(st, "color", []) or [])
        n = max(len(stam), len(rhy), len(col))
        return [
            (stam[i] if i < len(stam) else 0.0)
            + (rhy[i] if i < len(rhy) else 0.0)
            + (col[i] if i < len(col) else 0.0)
            for i in range(n)
        ]
    if getattr(st, "movement", None):
        return list(st.movement)
    if getattr(st, "strains", None):
        return list(st.strains)
    return []


def _prepare_rosu_mods(mods: Iterable[ModEntry], is_lazer: bool) -> tuple[str, float | None]:
    """Build acronym string + optional custom clock_rate for rosu-pp-py."""
    codes: list[str] = []
    clock_rate: float | None = None
    seen: set[str] = set()
    for m in mods:
        code = m.acronym.upper()
        if m.speed_change is not None:
            clock_rate = float(m.speed_change)
        if code in ROSU_SAFE_MODS and code not in seen:
            codes.append(code)
            seen.add(code)
    if not is_lazer and "CL" not in seen:
        codes.append("CL")
    return "".join(codes), clock_rate


class BeatmapPpCalculator:
    def __init__(
        self,
        cache_dir: Path,
        http_client: httpx.AsyncClient,
        max_cache_files: int = 500,
    ):
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.http = http_client
        self.max_cache_files = max(50, int(max_cache_files))
        self._dl_locks: dict[int, asyncio.Lock] = {}

    def _osu_path(self, bid: int) -> Path:
        return self.cache_dir / f"{int(bid)}.osu"

    def _prune_cache(self) -> None:
        files = list(self.cache_dir.glob("*.osu"))
        if len(files) <= self.max_cache_files:
            return
        files.sort(key=lambda p: p.stat().st_mtime)
        for p in files[: len(files) - self.max_cache_files]:
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    async def get_osu_bytes(self, bid: int) -> bytes | None:
        if bid <= 0:
            return None
        fp = self._osu_path(bid)
        if fp.exists() and fp.stat().st_size > 64:
            try:
                os.utime(fp, None)
                return fp.read_bytes()
            except OSError:
                pass

        lock = self._dl_locks.setdefault(bid, asyncio.Lock())
        async with lock:
            if fp.exists() and fp.stat().st_size > 64:
                return fp.read_bytes()
            for tpl in OSU_MIRRORS:
                url = tpl.format(bid=bid)
                try:
                    resp = await self.http.get(url, timeout=12.0, follow_redirects=True)
                    if resp.status_code == 200 and b"[HitObjects]" in resp.content:
                        fp.write_bytes(resp.content)
                        self._prune_cache()
                        return resp.content
                except Exception:
                    continue
        return None

    async def calc_score(self, score: ScoreRecord) -> PpResult:
        """Compute exact PP, Aim/Speed/Acc, If-FC, SS, modded attrs, and strain curve."""
        bm_info = score.beatmap
        raw = await self.get_osu_bytes(bm_info.bid) if HAS_ROSU else None
        if not raw or not HAS_ROSU:
            return self._fallback_score_pp(score)
        try:
            return await asyncio.to_thread(self._calc_score_sync, raw, score)
        except Exception:
            return self._fallback_score_pp(score)

    def _calc_score_sync(self, raw: bytes, score: ScoreRecord) -> PpResult:
        bm = rosu.Beatmap(bytes=raw)
        target_mode = normalize_mode(score.mode)
        mode_map = {
            "osu": rosu.GameMode.Osu,
            "taiko": rosu.GameMode.Taiko,
            "catch": rosu.GameMode.Catch,
            "mania": rosu.GameMode.Mania,
        }
        desired_gm = mode_map.get(target_mode, rosu.GameMode.Osu)
        if bm.mode != desired_gm:
            try:
                bm.convert(desired_gm)
            except Exception:
                pass

        mods_str, clock_rate = _prepare_rosu_mods(score.mods, score.is_lazer)
        diff_kwargs: dict = {"mods": mods_str, "lazer": score.is_lazer}
        if clock_rate is not None:
            diff_kwargs["clock_rate"] = clock_rate

        diff = rosu.Difficulty(**diff_kwargs)
        da = diff.calculate(bm)
        st = diff.strains(bm)
        strains = _resample_strains(_extract_combined_strains(st), 42)

        attr_kwargs: dict = {"map": bm, "mods": mods_str}
        if clock_rate is not None:
            attr_kwargs["clock_rate"] = clock_rate
        ba = rosu.BeatmapAttributesBuilder(**attr_kwargs).build()

        # Actual play performance
        perf_kwargs: dict = {
            "mods": mods_str,
            "lazer": score.is_lazer,
            "combo": score.max_combo,
            "n300": score.n_300,
            "n100": score.n_100,
            "n50": score.n_50,
            "misses": score.n_miss,
        }
        if clock_rate is not None:
            perf_kwargs["clock_rate"] = clock_rate
        if target_mode == "mania":
            perf_kwargs["n_geki"] = score.n_geki
            perf_kwargs["n_katu"] = score.n_katu
        elif target_mode == "catch":
            perf_kwargs["n_katu"] = score.n_katu

        if score.passed:
            pa = rosu.Performance(**perf_kwargs).calculate(da)
        else:
            # For failed plays, calculate passed-objects partial PP with passed_objects
            passed_objs = max(1, score.n_300 + score.n_100 + score.n_50 + score.n_miss)
            if target_mode == "mania":
                passed_objs += score.n_geki + score.n_katu
            perf_kwargs["passed_objects"] = passed_objs
            pa = rosu.Performance(**perf_kwargs).calculate(bm)

        # If-FC PP (0 misses, full combo, convert misses into 300s)
        fc_kwargs: dict = {
            "mods": mods_str,
            "lazer": score.is_lazer,
            "n300": score.n_300 + score.n_miss,
            "n100": score.n_100,
            "n50": score.n_50,
            "misses": 0,
        }
        if clock_rate is not None:
            fc_kwargs["clock_rate"] = clock_rate
        if target_mode == "mania":
            fc_kwargs["n_geki"] = score.n_geki
            fc_kwargs["n_katu"] = score.n_katu
        elif target_mode == "catch":
            fc_kwargs["n_katu"] = score.n_katu
        pa_fc = rosu.Performance(**fc_kwargs).calculate(da)

        # SS PP (100% accuracy full combo)
        ss_kwargs: dict = {"mods": mods_str, "lazer": score.is_lazer, "accuracy": 100.0}
        if clock_rate is not None:
            ss_kwargs["clock_rate"] = clock_rate
        pa_ss = rosu.Performance(**ss_kwargs).calculate(da)

        eff_clock = float(ba.clock_rate or 1.0)
        base_bpm = score.beatmap.bpm if score.beatmap.bpm > 0 else float(bm.bpm or 180.0)
        mod_bpm = base_bpm * eff_clock
        base_len = score.beatmap.total_length or 0
        mod_len = int(round(base_len / eff_clock)) if base_len > 0 else 0

        # Prefer authoritative API pp when available (especially private server RX)
        api_pp = float(score.pp) if score.pp is not None and score.pp > 0 else None
        calc_pp = float(pa.pp or 0.0)
        final_pp = api_pp if api_pp is not None else calc_pp

        # Skill breakdown & reference PP (align gently with API pp if pp rework version differs slightly)
        raw_aim = float(getattr(pa, "pp_aim", 0.0) or getattr(pa, "pp_difficulty", 0.0) or 0.0)
        raw_spd = float(getattr(pa, "pp_speed", 0.0) or 0.0)
        raw_acc = float(getattr(pa, "pp_accuracy", 0.0) or 0.0)
        fc_pp = float(pa_fc.pp or final_pp)
        ss_pp = float(pa_ss.pp or final_pp)
        if api_pp is not None and calc_pp > 1e-3:
            ratio = api_pp / calc_pp
            raw_aim *= ratio
            raw_spd *= ratio
            raw_acc *= ratio
            fc_pp *= ratio
            ss_pp *= ratio

        total_objs = int(
            getattr(da, "n_objects", 0)
            or bm.n_objects
            or score.beatmap.total_objects
            or (score.n_300 + score.n_100 + score.n_50 + score.n_miss)
        )

        return PpResult(
            stars=float(da.stars or score.beatmap.stars),
            pp=final_pp,
            pp_fc=max(final_pp, fc_pp),
            pp_ss=max(final_pp, fc_pp, ss_pp),
            pp_aim=raw_aim,
            pp_speed=raw_spd,
            pp_accuracy=raw_acc,
            cs=round(float(ba.cs), 1),
            ar=round(float(ba.ar), 1),
            od=round(float(ba.od), 1),
            hp=round(float(ba.hp), 1),
            bpm=round(mod_bpm, 1),
            length_sec=mod_len,
            max_combo=int(da.max_combo or score.beatmap.max_combo or score.max_combo),
            total_objects=total_objs,
            clock_rate=eff_clock,
            strains=strains,
            exact=True,
        )

    async def simulate_map(
        self,
        beatmap: BeatmapInfo,
        mods: list[ModEntry],
        mode: str | None = None,
        is_lazer: bool = True,
    ) -> MapSimResult:
        """Compute exact modded attributes, strain curve, and 95/98/99/100% FC PP."""
        raw = await self.get_osu_bytes(beatmap.bid) if HAS_ROSU else None
        if not raw or not HAS_ROSU:
            return self._fallback_map_sim(beatmap, mods)
        try:
            return await asyncio.to_thread(
                self._simulate_map_sync, raw, beatmap, mods, mode or beatmap.mode, is_lazer
            )
        except Exception:
            return self._fallback_map_sim(beatmap, mods)

    def _simulate_map_sync(
        self,
        raw: bytes,
        beatmap: BeatmapInfo,
        mods: list[ModEntry],
        mode: str,
        is_lazer: bool,
    ) -> MapSimResult:
        bm = rosu.Beatmap(bytes=raw)
        target_mode = normalize_mode(mode)
        mode_map = {
            "osu": rosu.GameMode.Osu,
            "taiko": rosu.GameMode.Taiko,
            "catch": rosu.GameMode.Catch,
            "mania": rosu.GameMode.Mania,
        }
        desired_gm = mode_map.get(target_mode, rosu.GameMode.Osu)
        if bm.mode != desired_gm:
            try:
                bm.convert(desired_gm)
            except Exception:
                pass

        mods_str, clock_rate = _prepare_rosu_mods(mods, is_lazer)
        diff_kwargs: dict = {"mods": mods_str, "lazer": is_lazer}
        if clock_rate is not None:
            diff_kwargs["clock_rate"] = clock_rate

        diff = rosu.Difficulty(**diff_kwargs)
        da = diff.calculate(bm)
        st = diff.strains(bm)
        strains = _resample_strains(_extract_combined_strains(st), 42)

        attr_kwargs: dict = {"map": bm, "mods": mods_str}
        if clock_rate is not None:
            attr_kwargs["clock_rate"] = clock_rate
        ba = rosu.BeatmapAttributesBuilder(**attr_kwargs).build()

        def _pp_at(acc: float) -> float:
            pk: dict = {"mods": mods_str, "lazer": is_lazer, "accuracy": acc}
            if clock_rate is not None:
                pk["clock_rate"] = clock_rate
            return float(rosu.Performance(**pk).calculate(da).pp or 0.0)

        eff_clock = float(ba.clock_rate or 1.0)
        base_bpm = beatmap.bpm if beatmap.bpm > 0 else float(bm.bpm or 180.0)
        mod_bpm = base_bpm * eff_clock
        mod_len = int(round(beatmap.total_length / eff_clock)) if beatmap.total_length > 0 else 0
        total_objs = int(getattr(da, "n_objects", 0) or bm.n_objects or beatmap.total_objects)

        return MapSimResult(
            stars=float(da.stars or beatmap.stars),
            cs=round(float(ba.cs), 1),
            ar=round(float(ba.ar), 1),
            od=round(float(ba.od), 1),
            hp=round(float(ba.hp), 1),
            bpm=round(mod_bpm, 1),
            length_sec=mod_len,
            max_combo=int(da.max_combo or beatmap.max_combo),
            total_objects=total_objs,
            pp_95=_pp_at(95.0),
            pp_98=_pp_at(98.0),
            pp_99=_pp_at(99.0),
            pp_100=_pp_at(100.0),
            strains=strains,
            exact=True,
        )

    # ------------------------------------------------------------------ #
    # Fallback estimation when .osu cannot be downloaded
    # ------------------------------------------------------------------ #
    @staticmethod
    def _estimate_modded_attrs(bm: BeatmapInfo, mods: list[ModEntry]) -> tuple[float, float, float, float, float, int]:
        codes = {m.acronym.upper() for m in mods}
        cs, ar, od, hp = bm.cs, bm.ar, bm.od, bm.hp
        bpm, length = bm.bpm or 180.0, bm.total_length or 0
        if "HR" in codes:
            cs = min(10.0, round(cs * 1.3, 1))
            ar = min(10.0, round(ar * 1.4, 1))
            od = min(10.0, round(od * 1.4, 1))
            hp = min(10.0, round(hp * 1.4, 1))
        elif "EZ" in codes:
            cs = round(cs * 0.5, 1)
            ar = round(ar * 0.5, 1)
            od = round(od * 0.5, 1)
            hp = round(hp * 0.5, 1)

        rate = 1.0
        for m in mods:
            if m.speed_change is not None:
                rate = m.speed_change
        if rate == 1.0:
            if "DT" in codes or "NC" in codes:
                rate = 1.5
            elif "HT" in codes or "DC" in codes:
                rate = 0.75

        if abs(rate - 1.0) > 1e-3:
            bpm = round(bpm * rate, 1)
            length = int(round(length / rate)) if length > 0 else 0
            if rate > 1.0:
                ar = min(11.0, round((ar * 2 + 13) / 3, 1)) if ar > 5 else round((ar * 2 + 11) / 3, 1)
                od = min(11.0, round((od * 2 + 13.3) / 3, 1))
            else:
                ar = max(0.0, round(ar * 0.75, 1))
                od = max(0.0, round(od * 0.75, 1))

        return round(cs, 1), round(ar, 1), round(od, 1), round(hp, 1), round(bpm, 1), length

    def _fallback_score_pp(self, score: ScoreRecord) -> PpResult:
        bm = score.beatmap
        cs, ar, od, hp, bpm, length = self._estimate_modded_attrs(bm, score.mods)
        pp_val = float(score.pp or 0.0)
        fc_est = pp_val if score.n_miss == 0 else pp_val * (1.0 + min(0.85, score.n_miss * 0.07))
        ss_est = max(fc_est * 1.12, pp_val * 1.14)
        return PpResult(
            stars=bm.stars,
            pp=pp_val,
            pp_fc=fc_est,
            pp_ss=ss_est,
            pp_aim=pp_val * 0.48,
            pp_speed=pp_val * 0.31,
            pp_accuracy=pp_val * 0.21,
            cs=cs,
            ar=ar,
            od=od,
            hp=hp,
            bpm=bpm,
            length_sec=length,
            max_combo=bm.max_combo or score.max_combo,
            total_objects=bm.total_objects or (score.n_300 + score.n_100 + score.n_50 + score.n_miss),
            strains=[],
            exact=False,
        )

    def _fallback_map_sim(self, bm: BeatmapInfo, mods: list[ModEntry]) -> MapSimResult:
        cs, ar, od, hp, bpm, length = self._estimate_modded_attrs(bm, mods)
        sr = max(0.5, bm.stars)
        base_ss = max(15.0, (sr ** 2.75) * 2.15)
        return MapSimResult(
            stars=sr,
            cs=cs,
            ar=ar,
            od=od,
            hp=hp,
            bpm=bpm,
            length_sec=length,
            max_combo=bm.max_combo,
            total_objects=bm.total_objects,
            pp_95=base_ss * 0.72,
            pp_98=base_ss * 0.84,
            pp_99=base_ss * 0.91,
            pp_100=base_ss,
            strains=[],
            exact=False,
        )
