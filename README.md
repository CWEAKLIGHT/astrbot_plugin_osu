# astrbot_plugin_osu — Agent Integration Spec

## 1. Metadata & Runtime Requirements

- **Plugin ID / Directory**: `astrbot_plugin_osu`
- **Repository**: `https://github.com/CWEAKLIGHT/astrbot_plugin_osu`
- **AstrBot Version**: `>= 4.9.2` (verified on `4.26.7`)
- **Python**: `>= 3.10` (verified on `3.12`)
- **Python Dependencies** (`requirements.txt`):
  - `httpx>=0.27.0`
  - `jinja2>=3.1.0`
  - `rosu-pp-py>=4.0.0` (prebuilt wheel, ~500 KB, no Rust toolchain needed on standard x86_64/win_amd64)
  - `pillow>=10.0.0`
  - `playwright>=1.45.0`
- **System Dependency**: Chromium for Playwright (`playwright install chromium` + `playwright install-deps chromium` on Linux). Fallback channels on desktop: `msedge`, `chrome`.
- **Runtime Data Path**: `<astrbot_data>/plugin_data/astrbot_plugin_osu/`
  - `osu.db` (SQLite WAL: bindings, user prefs, per-session last beatmap/room)
  - `cache_osu/` (LRU bounded `.osu` beatmap cache)
  - `cache_img/` (LRU bounded resized JPEG cache)
  - `tmp/` (transient PNG output, auto-deleted after 60s)
- **Resource Policy**: Playwright launches lazily on demand, limits concurrency to `2`, and closes Chromium automatically after `browser_idle_seconds` (default `300s`). No external DB or daemon required.

## 2. Installation

### Option A: AstrBot Web UI
Install from GitHub URL: `https://github.com/CWEAKLIGHT/astrbot_plugin_osu`

### Option B: CLI Deployment
```bash
cd /opt/astrbot/src/data/plugins
git clone https://github.com/CWEAKLIGHT/astrbot_plugin_osu.git astrbot_plugin_osu

/opt/astrbot/venv/bin/pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r astrbot_plugin_osu/requirements.txt

# Only if Chromium is not already installed for Playwright:
/opt/astrbot/venv/bin/playwright install chromium
# Root required for missing Linux shared libs:
# /opt/astrbot/venv/bin/playwright install-deps chromium

systemctl restart astrbot
```

Update later:
```bash
cd /opt/astrbot/src/data/plugins/astrbot_plugin_osu && git pull && systemctl restart astrbot
```

## 3. Configuration (`_conf_schema.json`)

Config file location (managed by AstrBot): `<astrbot_data>/config/astrbot_plugin_osu_config.json`.

| Key | Type | Default | Required | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `client_id` | `int` | `0` | Recommended | osu! OAuth2 `client_credentials` app ID (`https://osu.ppy.sh/home/account/edit#oauth`, any callback URL, no callback server required). |
| `client_secret` | `string` | `""` | Recommended | osu! OAuth2 client secret. If omitted: `!info`/`!bp`/`!re`/`!pr`/`!map` fall back to public web JSON; `!score` and `!mp` require OAuth. |
| `theme_mode` | `string` | `"auto"` | No | `"auto"` (`07:00-18:00` Asia/Shanghai light, otherwise dark) \| `"light"` \| `"dark"`. |
| `proxy` | `string` | `""` | No | Optional HTTP/SOCKS proxy URL (e.g. `http://127.0.0.1:7890`) for reaching `osu.ppy.sh`. |
| `device_scale_factor` | `float` | `2.0` | No | Screenshot DPR (`1.0`–`3.0`). |
| `browser_idle_seconds` | `int` | `300` | No | Idle seconds before closing Playwright Chromium. |
| `sb_api_base` | `string` | `"https://api.ppy.sb/v1"` | No | `ppy.sb` bancho.py v1 base URL (`&sb`). |
| `gu_api_base` | `string` | `"https://lazer-api.g0v0.top/api/v2"` | No | `g0v0` API v2 base URL (`&gu`). |
| `gu_token` | `string` | `""` | No | Optional Bearer token for `g0v0`. |
| `max_osu_cache` | `int` | `500` | No | Max cached `.osu` files. |
| `max_img_cache` | `int` | `250` | No | Max cached images. |

## 4. Command Contract

- **Trigger Prefix**: Strictly `!` or `！` (EN/CN exclamation mark). Slash `/` is ignored so AstrBot built-ins and other plugins are unaffected.
- **Event Behavior**: Listens via `@filter.event_message_type(ALL)`. When a command matches, calls `event.stop_event()` so the message is not forwarded to LLMs. Extracts `@mention` via `Comp.At`.

| Command | Aliases | Arguments | Output |
| :--- | :--- | :--- | :--- |
| `!bind` | `!link`, `!setuser`, `!ymbind` | `<username\|uid> [:mode] [&sb\|&gu]` | Text |
| `!unbind` | `!ubind`, `!unlink` | `[&sb\|&gu]` | Text |
| `!gamemode` | `!gm`, `!mode`, `!setmode` | `<0\|1\|2\|3\|osu\|taiko\|catch\|mania> [&srv]` | Text |
| `!info` | `!i`, `!me`, `!u`, `!user`, `!stat`, `!ymi` | `[user\|@at] [:mode] [&srv]` | PNG |
| `!re` | `!r`, `!rs`, `!recent`, `!ymre` | `[user\|@at] [idx\|start-end\|pN] [:mode] [&srv]` | PNG (includes fails; single card or range gallery) |
| `!pr` | `!p`, `!pass`, `!ympr` | `[user\|@at] [idx\|start-end\|pN] [:mode] [&srv]` | PNG (passes only; single card or range gallery) |
| `!bp` | `!b`, `!top`, `!best`, `!ymbp` | `[user\|@at] [idx\|start-end\|pN] [:mode] [&srv]` | PNG (single card if `idx`, gallery otherwise) |
| `!score` | `!s`, `!sc`, `!ymscore` | `[bid\|url] [user\|@at] [+Mods] [:mode] [&srv]` | PNG (reuses session last `bid` if omitted) |
| `!map` | `!m`, `!beatmap`, `!ymm` | `[bid\|sid\|url] [+Mods] [:mode]` | PNG (reuses session last `bid` if omitted) |
| `!mp` | `!match`, `!room`, `!ymmp` | `[stb_match_id \| lazer_room_url]` | PNG (reuses session last room if omitted) |
| `!help` | `!osu`, `!osuhelp`, `!ymhelp` | `[]` \| `theme <auto\|light\|dark>` \| `mode <0-3>` | PNG (no args) / Text (subcommands) |

- **Modifiers**:
  - Mode: `:0`..`:3` / `:osu`..`:mania` (supports both `:` and `：` with optional spaces).
  - Server: `&bancho` (default), `&sb`, `&gu`.
  - Mods: `+HDDT`, `+DT(1.25)`, `+SV2HR`.

## 5. Verification & Troubleshooting

- **Log prefix**: `[astrbot_plugin_osu]`
- **Check load status**: `journalctl -u astrbot -n 100 --no-pager | grep -i astrbot_plugin_osu`
- **Smoke test in chat**: send `!help` (renders local PNG with zero network dependency) → `!bind <uid>` → `!info`.
- **Network timeout to `osu.ppy.sh`**: set `proxy` in plugin config.
- **Playwright launch error**: verify Chromium exists in `/opt/astrbot/venv` (`playwright install chromium`) and system libs are present (`playwright install-deps chromium`).
