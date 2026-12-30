"""astrbot_plugin_osu — 轻量高颜值 osu! 查分插件 (AstrBot 4.x)

8 个核心主指令（仅支持中英文 ! / ！ 前缀 + YumuBot 兼容别名）：
  1. !bind   — 绑定 osu! 账号（支持默认模式与私服）
  2. !info   — 玩家个人档案卡（Panel 02）
  3. !re     — 最近游玩成绩大卡，含 Fail（Panel 01）
  4. !pr     — 最近通关成绩大卡，不含 Fail（Panel 01）
  5. !bp     — Top 10 BP 画廊（Panel 03）或 !bp <序号> 单条成绩大卡（Panel 01）
  6. !score  — 指定谱面个人最好成绩（Panel 01）
  7. !map    — 谱面信息、模拟 PP 预测与同谱面集全部难度 ID（Panel 04）
  8. !mp     — 视奸多人房间开歌列表（STB 提供房间 ID，Lazer 提供房间链接，Panel 05）
  +  !osu    — 指令速查与个人主题/默认模式偏好

作者: Cweak
版本: v1.0.0
"""

from __future__ import annotations

import asyncio
import os
import tempfile
import uuid
from pathlib import Path
from typing import Any

import astrbot.api.message_components as Comp
from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star, register

from .core.models import (
    MODE_DISPLAY,
    ModEntry,
    SERVER_META,
    ScoreRecord,
    UserProfile,
    normalize_mode,
)
from .core.osu_api import OsuApiClient, OsuApiError
from .core.parser import ParsedCommand, parse_command
from .core.pp_calc import BeatmapPpCalculator
from .core.renderer import PanelRenderer, resolve_theme
from .core.storage import OsuStorage

PLUGIN_DIR = Path(__file__).resolve().parent


def _resolve_data_dir() -> Path:
    try:
        from astrbot.api.star import StarTools

        return Path(StarTools.get_data_dir("astrbot_plugin_osu"))
    except Exception:
        pass
    try:
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path

        return Path(get_astrbot_data_path()) / "plugin_data" / "astrbot_plugin_osu"
    except Exception:
        return PLUGIN_DIR / "data"


HELP_TEXT = """【osu! 查分插件 · 指令速查】
支持前缀：! / ！（帮助可用 !help 或 !osu）

1. !bind <用户名/UID> [:模式] [&sb|&gu]   绑定账号（!unbind 解绑）
2. !info [玩家/@群友]                     玩家个人档案卡
3. !re [玩家/@群友] [序号 | 1-10]         最近成绩（含 Fail）
4. !pr [玩家/@群友] [序号 | 1-10]         最近通关（仅 Pass）
5. !bp [玩家/@群友] [序号 | 11-20 | p2]   BP 画廊 / 单条成绩大卡
6. !score [bid/链接] [玩家] [+Mod]        指定谱面成绩（省略 bid 用上一张）
7. !map [bid/链接] [+HDDT]                谱面信息、模拟 PP 与全难度 ID
8. !mp [STB房间ID | Lazer房间链接]        视奸多人房开歌列表

通用后缀（可任意组合）：
· 切模式：:0 (std) / :1 (taiko) / :2 (catch) / :3 (mania)，或 !gamemode 0~3（短名 !gm）
· 切私服：&sb (ppy.sb) / &gu (咕哦服)，不写默认官服
· 切主题：!osu theme auto（日间亮/夜间暗）| light | dark"""


@register(
    "astrbot_plugin_osu",
    "Cweak",
    "轻量高颜值 osu! 查分插件：5 套日夜双主题通透玻璃面板 + rosu-pp-py 精准算 PP 与真实难度曲线 + 多人房开歌视奸。",
    "v1.0.0",
    "https://github.com/CWEAKLIGHT/astrbot_plugin_osu",
)
class OsuLookupPlugin(Star):
    def __init__(self, context: Context, config: AstrBotConfig | None = None):
        super().__init__(context)
        self.config = config or {}

        self.data_dir = _resolve_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.tmp_dir = self.data_dir / "tmp"
        self.tmp_dir.mkdir(parents=True, exist_ok=True)

        self.theme_mode: str = str(self.config.get("theme_mode", "auto") or "auto")

        self.storage = OsuStorage(self.data_dir / "osu.db")
        self.api = OsuApiClient(
            client_id=int(self.config.get("client_id", 0) or 0),
            client_secret=str(self.config.get("client_secret", "") or ""),
            proxy=str(self.config.get("proxy", "") or ""),
            sb_api_base=str(self.config.get("sb_api_base", "https://api.ppy.sb/v1") or "https://api.ppy.sb/v1"),
            gu_api_base=str(self.config.get("gu_api_base", "https://lazer-api.g0v0.top/api/v2") or "https://lazer-api.g0v0.top/api/v2"),
            gu_token=str(self.config.get("gu_token", "") or ""),
            img_cache_dir=self.data_dir / "cache_img",
            max_img_cache=int(self.config.get("max_img_cache", 250) or 250),
        )
        self.pp_calc = BeatmapPpCalculator(
            cache_dir=self.data_dir / "cache_osu",
            http_client=self.api.http,
            max_cache_files=int(self.config.get("max_osu_cache", 500) or 500),
        )
        self.renderer = PanelRenderer(
            templates_dir=PLUGIN_DIR / "templates",
            device_scale_factor=float(self.config.get("device_scale_factor", 2.0) or 2.0),
            idle_timeout_sec=int(self.config.get("browser_idle_seconds", 300) or 300),
            max_concurrency=2,
        )
        self._temp_files: set[Path] = set()

    async def terminate(self):
        """Gracefully close Playwright Chromium, HTTP client, and temporary PNGs."""
        try:
            await self.renderer.close()
        except Exception as e:
            logger.warning(f"[astrbot_plugin_osu] 关闭浏览器异常: {e}")
        try:
            await self.api.close()
        except Exception as e:
            logger.warning(f"[astrbot_plugin_osu] 关闭 HTTP 客户端异常: {e}")
        for fp in list(self._temp_files):
            try:
                fp.unlink(missing_ok=True)
            except OSError:
                pass
        self._temp_files.clear()

    # ------------------------------------------------------------------ #
    # Event helper utilities
    # ------------------------------------------------------------------ #
    @staticmethod
    def _sender_key(event: AstrMessageEvent) -> str:
        uid = str(event.get_sender_id() or "").strip()
        try:
            plat = str(event.get_platform_name() or "").strip()
        except Exception:
            plat = ""
        return f"{plat}:{uid}" if plat else uid

    @staticmethod
    def _session_key(event: AstrMessageEvent) -> str:
        try:
            sid = str(event.unified_msg_origin or "").strip()
            if sid:
                return sid
        except Exception:
            pass
        return str(event.get_sender_id() or "default")

    @staticmethod
    def _extract_at_target(event: AstrMessageEvent) -> str | None:
        """Extract first mentioned QQ/user id from At components (excluding bot self)."""
        self_id = ""
        try:
            self_id = str(event.get_self_id() or "")
        except Exception:
            pass
        try:
            msgs = event.get_messages() or []
        except Exception:
            msgs = []
        try:
            plat = str(event.get_platform_name() or "").strip()
        except Exception:
            plat = ""
        for seg in msgs:
            if isinstance(seg, Comp.At):
                qq = str(getattr(seg, "qq", "") or "").strip()
                if qq and qq != "all" and qq != self_id:
                    return f"{plat}:{qq}" if plat else qq
        return None

    @staticmethod
    def _extract_plain_text(event: AstrMessageEvent) -> str:
        """Build clean plain text excluding @mentions so `!info @friend` parses cleanly."""
        try:
            msgs = event.get_messages() or []
            parts = []
            for seg in msgs:
                if isinstance(seg, Comp.Plain):
                    parts.append(str(getattr(seg, "text", "") or ""))
            joined = "".join(parts).strip()
            if joined:
                return joined
        except Exception:
            pass
        return str(event.message_str or "").strip()

    def _save_temp_png(self, png_bytes: bytes) -> str:
        fp = self.tmp_dir / f"osu_{uuid.uuid4().hex[:12]}.png"
        fp.write_bytes(png_bytes)
        self._temp_files.add(fp)
        asyncio.create_task(self._delayed_delete(fp, 60.0))
        return str(fp)

    async def _delayed_delete(self, fp: Path, delay: float) -> None:
        await asyncio.sleep(delay)
        try:
            fp.unlink(missing_ok=True)
        except OSError:
            pass
        self._temp_files.discard(fp)

    def _pick_theme(self, user_key: str) -> str:
        prefs = self.storage.get_prefs(user_key)
        return resolve_theme(prefs.theme, self.theme_mode)

    def _resolve_server_and_mode(
        self,
        parsed: ParsedCommand,
        user_key: str,
        at_key: str | None = None,
    ) -> tuple[str, str]:
        owner_key = at_key or user_key
        prefs = self.storage.get_prefs(owner_key)
        server = parsed.server or prefs.default_server or "bancho"
        binding = self.storage.get_binding(owner_key, server)
        mode = parsed.mode or (binding.default_mode if binding else prefs.default_mode) or "osu"
        return server, normalize_mode(mode)

    async def _resolve_target_user(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        at_key: str | None,
        server: str,
        mode: str,
    ) -> UserProfile:
        if parsed.target_user:
            return await self.api.get_user(parsed.target_user, mode=mode, server=server)
        lookup_key = at_key or sender_key
        binding = self.storage.get_binding(lookup_key, server)
        if not binding:
            srv_name = SERVER_META.get(server, {}).get("label", server)
            if at_key:
                raise OsuApiError(f"对方还没有绑定 {srv_name} 账号，可以直接在指令后输入对方用户名查询。")
            raise OsuApiError(f"你还没有绑定 {srv_name} 账号，请先发送 `!bind <你的osu用户名或UID>` 绑定。")
        return await self.api.get_user(binding.osu_id, mode=mode, server=server)

    # ------------------------------------------------------------------ #
    # Main unified command listener (supports !, ！, /)
    # ------------------------------------------------------------------ #
    @filter.event_message_type(filter.EventMessageType.ALL)
    async def on_message(self, event: AstrMessageEvent):
        text = self._extract_plain_text(event)
        parsed = parse_command(text)
        if parsed is None:
            return

        # Claim this command immediately so it never falls through to LLM
        event.stop_event()

        sender_key = self._sender_key(event)
        session_key = self._session_key(event)
        at_key = self._extract_at_target(event)
        theme = self._pick_theme(sender_key)

        try:
            if parsed.cmd == "osu":
                reply_txt = self._handle_osu_meta(parsed, sender_key)
                if reply_txt is not None:
                    yield event.plain_result(reply_txt)
                    return
                try:
                    png = await self.renderer.render_help_card(theme=theme)
                    img_path = self._save_temp_png(png)
                    yield event.chain_result([Comp.Image.fromFileSystem(img_path)])
                except Exception as e:
                    logger.warning(f"[astrbot_plugin_osu] 帮助图渲染降级为文本: {e}")
                    yield event.plain_result(HELP_TEXT)
                return

            if parsed.cmd == "gamemode":
                yield event.plain_result(self._handle_gamemode(parsed, sender_key))
                return

            if parsed.cmd == "bind":
                msg = await self._handle_bind(parsed, sender_key)
                yield event.plain_result(msg)
                return

            if parsed.cmd == "unbind":
                count = self.storage.delete_binding(sender_key, parsed.server)
                if count > 0:
                    scope = SERVER_META[parsed.server]["label"] if parsed.server else "全部服务器"
                    yield event.plain_result(f"已解除 {scope} 的 osu! 账号绑定。")
                else:
                    yield event.plain_result("你当前还没有绑定记录。")
                return

            if parsed.cmd == "info":
                png = await self._handle_info(parsed, sender_key, at_key, theme)
            elif parsed.cmd in ("re", "pr"):
                png = await self._handle_recent(parsed, sender_key, at_key, session_key, theme)
            elif parsed.cmd == "bp":
                png = await self._handle_bp(parsed, sender_key, at_key, session_key, theme)
            elif parsed.cmd == "score":
                png = await self._handle_score(parsed, sender_key, at_key, session_key, theme)
            elif parsed.cmd == "map":
                png = await self._handle_map(parsed, sender_key, session_key, theme)
            elif parsed.cmd == "mp":
                png = await self._handle_mp(parsed, session_key, theme)
            else:
                return

            img_path = self._save_temp_png(png)
            yield event.chain_result([Comp.Image.fromFileSystem(img_path)])

        except OsuApiError as e:
            yield event.plain_result(str(e))
        except Exception as e:
            logger.exception(f"[astrbot_plugin_osu] 处理指令 `{text}` 出错")
            yield event.plain_result(f"查分时出了点小状况：{e}")

    # ------------------------------------------------------------------ #
    # Command handlers
    # ------------------------------------------------------------------ #
    def _handle_osu_meta(self, parsed: ParsedCommand, sender_key: str) -> str | None:
        args = [a.lower() for a in parsed.sub_args]
        if len(args) >= 2 and args[0] in ("theme", "主题"):
            val = args[1]
            if val in ("auto", "自动"):
                self.storage.update_prefs(sender_key, theme="auto")
                return "已切换为【日夜自动主题】（07:00–18:00 晴空学园，其余时段夜色星穹）。"
            if val in ("light", "day", "亮", "晴空"):
                self.storage.update_prefs(sender_key, theme="light")
                return "已固定你的个人主题为【晴空学园（亮色）】。"
            if val in ("dark", "night", "暗", "夜色"):
                self.storage.update_prefs(sender_key, theme="dark")
                return "已固定你的个人主题为【夜色星穹（暗色）】。"
            return "可选主题：auto（日夜自动） / light（晴空学园） / dark（夜色星穹）"

        if len(args) >= 2 and args[0] in ("mode", "模式", "gamemode", "gm"):
            mode = normalize_mode(args[1], default="")
            if not mode:
                return "无效模式，请使用 0(std) / 1(taiko) / 2(catch) / 3(mania) 或 osu / taiko / catch / mania。"
            self.storage.set_default_mode(sender_key, mode, server=parsed.server)
            return f"已将你的默认查询模式切换为 **{MODE_DISPLAY.get(mode, mode)}**。"

        return None

    def _handle_gamemode(self, parsed: ParsedCommand, sender_key: str) -> str:
        raw_target = parsed.mode
        if not raw_target and parsed.sub_args:
            raw_target = normalize_mode(parsed.sub_args[0], default="")
        if not raw_target:
            prefs = self.storage.get_prefs(sender_key)
            cur_label = MODE_DISPLAY.get(prefs.default_mode, prefs.default_mode)
            return (
                f"当前默认模式：{cur_label}\n"
                f"切换用法：`!gamemode <0|1|2|3>`（短指令 `!gm`）\n"
                f"· 0 / osu / std → osu!std\n"
                f"· 1 / taiko → osu!taiko\n"
                f"· 2 / catch / ctb → osu!catch\n"
                f"· 3 / mania → osu!mania"
            )
        self.storage.set_default_mode(sender_key, raw_target, server=parsed.server)
        label = MODE_DISPLAY.get(raw_target, raw_target)
        scope = f"（{SERVER_META[parsed.server]['label']}）" if parsed.server else ""
        return f"已切换默认游戏模式为 {label}{scope}！"

    async def _handle_bind(self, parsed: ParsedCommand, sender_key: str) -> str:
        if not parsed.target_user:
            return "用法：`!bind <你的osu用户名或UID>`（可附 `:0~:3` 设默认模式，或 `&sb` / `&gu` 绑定私服）"
        server = parsed.server or "bancho"
        mode = parsed.mode or "osu"
        user = await self.api.get_user(parsed.target_user, mode=mode, server=server)
        self.storage.set_binding(sender_key, server, user.id, user.username, default_mode=mode)
        self.storage.update_prefs(sender_key, default_server=server, default_mode=mode)
        srv_label = SERVER_META.get(server, {}).get("label", server)
        mode_label = MODE_DISPLAY.get(mode, mode)
        rank_str = f"#{user.global_rank:,}" if user.global_rank else "未上榜"
        return (
            f"绑定成功！\n"
            f"玩家：{user.username} (UID {user.id})\n"
            f"服务器：{srv_label} · 模式：{mode_label}\n"
            f"当前 PP：{user.pp:,.1f}pp · 全球排名：{rank_str}"
        )

    async def _handle_info(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        at_key: str | None,
        theme: str,
    ) -> bytes:
        server, mode = self._resolve_server_and_mode(parsed, sender_key, at_key)
        user = await self._resolve_target_user(parsed, sender_key, at_key, server, mode)
        top3 = await self.api.get_user_scores(user.id, "best", mode=mode, server=server, limit=3)

        avatar_task = self.api.fetch_image_data_uri(user.avatar_url, max_width=256)
        cover_task = self.api.fetch_image_data_uri(user.cover_url, max_width=1280)
        bg_tasks = [
            self.api.fetch_image_data_uri(s.beatmap.cover_url, s.beatmap.fallback_cover_url, max_width=480)
            for s in top3
        ]
        results = await asyncio.gather(avatar_task, cover_task, *bg_tasks)
        avatar_uri, cover_uri = results[0], results[1]
        top3_uris = list(results[2:])

        return await self.renderer.render_info_card(
            user,
            top3,
            avatar_uri=avatar_uri,
            cover_uri=cover_uri,
            top3_cover_uris=top3_uris,
            theme=theme,
        )

    async def _render_single_score(
        self,
        score: ScoreRecord,
        user: UserProfile,
        session_key: str,
        theme: str,
    ) -> bytes:
        if score.beatmap.bid > 0:
            self.storage.set_last_bid(session_key, score.beatmap.bid)

        pp_task = self.pp_calc.calc_score(score)
        map_task = self.api.fetch_image_data_uri(
            score.beatmap.cover_url, score.beatmap.fallback_cover_url, max_width=1280
        )
        av_task = self.api.fetch_image_data_uri(user.avatar_url, max_width=256)
        cov_task = self.api.fetch_image_data_uri(user.cover_url, max_width=1080)

        pp_res, map_uri, av_uri, cov_uri = await asyncio.gather(pp_task, map_task, av_task, cov_task)
        return await self.renderer.render_score_card(
            score,
            user,
            pp_res,
            map_uri=map_uri,
            user_avatar_uri=av_uri,
            user_cover_uri=cov_uri,
            theme=theme,
        )

    async def _handle_recent(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        at_key: str | None,
        session_key: str,
        theme: str,
    ) -> bytes:
        server, mode = self._resolve_server_and_mode(parsed, sender_key, at_key)
        user = await self._resolve_target_user(parsed, sender_key, at_key, server, mode)
        include_fails = parsed.cmd == "re"
        rx_pool = server == "sb" and any(m.acronym.upper() == "RX" for m in parsed.mods)
        label = "最近游玩" if include_fails else "最近通关"

        # Range gallery mode (e.g. `!re 1-10`, `!pr 1-5`, `!re p2`) -> Panel 03 gallery
        if parsed.range_start is not None:
            start = parsed.range_start
            end = parsed.range_end or (start + 9)
            count = max(1, min(20, end - start + 1))

            scores = await self.api.get_user_scores(
                user.id,
                "recent",
                mode=mode,
                server=server,
                include_fails=include_fails,
                limit=count,
                offset=start - 1,
                rx_pool=rx_pool,
            )
            if not scores:
                raise OsuApiError(f"{user.username} 在过去 24 小时内没有找到 #{start}–{end} 区间的{label}记录。")

            if scores[0].beatmap.bid > 0:
                self.storage.set_last_bid(session_key, scores[0].beatmap.bid)

            av_task = self.api.fetch_image_data_uri(user.avatar_url, max_width=256)
            cov_task = self.api.fetch_image_data_uri(user.cover_url, max_width=1280)
            bg_tasks = [
                self.api.fetch_image_data_uri(s.beatmap.cover_url, s.beatmap.fallback_cover_url, max_width=480)
                for s in scores
            ]
            res = await asyncio.gather(av_task, cov_task, *bg_tasks)
            return await self.renderer.render_bp_card(
                user,
                scores,
                avatar_uri=res[0],
                cover_uri=res[1],
                item_cover_uris=list(res[2:]),
                range_start=start,
                gallery_kind=parsed.cmd,
                theme=theme,
            )

        idx = max(1, parsed.index or 1)
        scores = await self.api.get_user_scores(
            user.id,
            "recent",
            mode=mode,
            server=server,
            include_fails=include_fails,
            limit=idx,
            offset=0,
            rx_pool=rx_pool,
        )
        if not scores or len(scores) < idx:
            raise OsuApiError(f"{user.username} 在过去 24 小时内没有找到第 {idx} 条{label}记录。")

        target_score = scores[idx - 1]
        # Check if this recent score is inside user's Top 100 BP to display BP #x badge
        if target_score.passed and target_score.pp and target_score.score_id:
            try:
                best_list = await self.api.get_user_scores(
                    user.id, "best", mode=mode, server=server, limit=100, rx_pool=rx_pool
                )
                for pos, b in enumerate(best_list, 1):
                    if b.score_id == target_score.score_id or (
                        b.beatmap.bid == target_score.beatmap.bid
                        and b.total_score == target_score.total_score
                    ):
                        target_score.bp_index = pos
                        break
            except Exception:
                pass

        return await self._render_single_score(target_score, user, session_key, theme)

    async def _handle_bp(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        at_key: str | None,
        session_key: str,
        theme: str,
    ) -> bytes:
        server, mode = self._resolve_server_and_mode(parsed, sender_key, at_key)
        user = await self._resolve_target_user(parsed, sender_key, at_key, server, mode)
        rx_pool = server == "sb" and any(m.acronym.upper() == "RX" for m in parsed.mods)

        # Single BP item -> render Panel 01 Score Card
        if parsed.index is not None and parsed.range_start is None:
            idx = max(1, min(100, parsed.index))
            scores = await self.api.get_user_scores(
                user.id, "best", mode=mode, server=server, limit=1, offset=idx - 1, rx_pool=rx_pool
            )
            if not scores:
                raise OsuApiError(f"{user.username} 没有找到第 #{idx} 条 BP 记录。")
            sc = scores[0]
            sc.bp_index = idx
            return await self._render_single_score(sc, user, session_key, theme)

        # BP Gallery (default Top 10, or range like 11-20) -> Panel 03
        start = parsed.range_start or 1
        end = parsed.range_end or (start + 9)
        count = max(1, min(20, end - start + 1))

        scores = await self.api.get_user_scores(
            user.id, "best", mode=mode, server=server, limit=count, offset=start - 1, rx_pool=rx_pool
        )
        if not scores:
            raise OsuApiError(f"{user.username} 暂无最佳成绩记录。")

        av_task = self.api.fetch_image_data_uri(user.avatar_url, max_width=256)
        cov_task = self.api.fetch_image_data_uri(user.cover_url, max_width=1280)
        bg_tasks = [
            self.api.fetch_image_data_uri(s.beatmap.cover_url, s.beatmap.fallback_cover_url, max_width=480)
            for s in scores
        ]
        res = await asyncio.gather(av_task, cov_task, *bg_tasks)
        return await self.renderer.render_bp_card(
            user,
            scores,
            avatar_uri=res[0],
            cover_uri=res[1],
            item_cover_uris=list(res[2:]),
            range_start=start,
            theme=theme,
        )

    async def _handle_score(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        at_key: str | None,
        session_key: str,
        theme: str,
    ) -> bytes:
        server, mode = self._resolve_server_and_mode(parsed, sender_key, at_key)
        bid = parsed.bid
        if not bid:
            bid = self.storage.get_session(session_key).last_bid
        if not bid:
            raise OsuApiError("请提供谱面 ID 或链接（例如 `!score 2316176`），或先查一张谱面再直接发 `!score`。")

        user = await self._resolve_target_user(parsed, sender_key, at_key, server, mode)
        scores = await self.api.get_beatmap_user_scores(bid, user.id, mode=mode, server=server)
        if not scores:
            raise OsuApiError(f"{user.username} 在谱面 #{bid} 上没有查到已提交的成绩。")

        chosen = scores[0]
        if parsed.mods:
            want = {m.acronym.upper() for m in parsed.mods}
            matched = [s for s in scores if want.issubset(set(s.mod_acronyms))]
            if not matched:
                mod_str = "".join(m.acronym for m in parsed.mods)
                raise OsuApiError(f"{user.username} 在谱面 #{bid} 上没有开启 +{mod_str} 的成绩。")
            chosen = matched[0]

        return await self._render_single_score(chosen, user, session_key, theme)

    async def _handle_map(
        self,
        parsed: ParsedCommand,
        sender_key: str,
        session_key: str,
        theme: str,
    ) -> bytes:
        bid = parsed.bid
        sid = parsed.sid
        if not bid and not sid:
            bid = self.storage.get_session(session_key).last_bid
        if not bid and not sid:
            raise OsuApiError("请提供谱面 ID 或链接，例如 `!map 339055 +HDDT`。")

        bm = await self.api.get_beatmap(bid=bid, sid=sid)
        self.storage.set_last_bid(session_key, bm.bid)

        mode = parsed.mode or bm.mode or "osu"
        mods: list[ModEntry] = parsed.mods or []
        is_lazer = "CL" not in {m.acronym.upper() for m in mods}

        sim_task = self.pp_calc.simulate_map(bm, mods, mode=mode, is_lazer=is_lazer)
        cov_task = self.api.fetch_image_data_uri(bm.cover_url, bm.fallback_cover_url, max_width=1280)
        sim, cover_uri = await asyncio.gather(sim_task, cov_task)

        return await self.renderer.render_map_card(
            bm,
            sim,
            mods,
            cover_uri=cover_uri,
            mode=mode,
            theme=theme,
        )

    async def _handle_mp(
        self,
        parsed: ParsedCommand,
        session_key: str,
        theme: str,
    ) -> bytes:
        mp_id = parsed.mp_id
        mp_kind = parsed.mp_kind
        if not mp_id:
            sess = self.storage.get_session(session_key)
            mp_id = sess.last_mp_id
            mp_kind = sess.last_mp_kind or "stb"
        if not mp_id:
            raise OsuApiError(
                "请提供房间参数：\n"
                "· Stable 房提供房间 ID：`!mp 116845234`\n"
                "· Lazer 房提供房间链接：`!mp https://osu.ppy.sh/multiplayer/rooms/123456`"
            )

        room = await self.api.get_mp_room(mp_id, kind=mp_kind or "stb")
        self.storage.set_last_mp(session_key, room.client, room.room_id)

        cover_tasks = [
            self.api.fetch_image_data_uri(s.cover_url, s.fallback_cover_url, max_width=640)
            for s in room.songs
        ]
        cover_uris = list(await asyncio.gather(*cover_tasks)) if cover_tasks else []

        return await self.renderer.render_mp_card(
            room,
            song_cover_uris=cover_uris,
            theme=theme,
        )
