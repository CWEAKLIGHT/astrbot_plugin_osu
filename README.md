# astrbot_plugin_osu · 轻量高颜值 osu! 查分插件

专为 AstrBot 4.x 打造的纯 Python 轻量 osu! 查分插件（零 Java / Bun / PostgreSQL 负担），采用自研柔美通透二次元玻璃 UI（日间 `07:00–18:00` 晴空学园亮色、夜间 `18:00–07:00` 夜色星穹暗色自动切换），并内置 `rosu-pp-py` 实时精准计算 PP 与真实谱面难度曲线。

## 5 套面板一览

1. **单次成绩结算大卡（`!re` / `!pr` / `!score` / `!bp <序号>`）**：融合几何 Rank S–F 徽章、满连占比、CS/AR/OD/HP/BPM 五维胶囊、16:9 完整曲绘预览、真实 `rosu-pp-py` 难度曲线（白→黑随星级渐变）、12 格互斥动态替换 Mod 素描暗幕墙、官服 RX 右上角 PP 封印 / 私服 RX 正常计 PP、Bad/Miss 为 0 鎏金显示。
2. **玩家个人档案卡（`!info`）**：清晰玩家主页背景横幅、6 项中文 KPI、90 天排名趋势曲线、左上贴标 5 档评级盒、Top 3 同行 `PP / ACC`。
3. **BP 最佳成绩双列画廊（`!bp` / `!bp 11-20`）**：全貌玩家背景横幅、Top 10 完整 16:9 曲绘、纯字母评级 | 竖线 | 纯大号 PP。
4. **谱面信息与模拟 PP 预测卡（`!map`）**：左侧全貌曲绘与真实难度曲线、右侧四项基础胶囊 → 开启 Mod → 95%/98%/99%/100% 精准模拟 PP → 大号四维进度条 → 同谱面集全部难度与 `#bid`（多难度自动向下延伸）。
5. **多人房间开歌视奸卡（`!mp`）**：极简清爽只看房间开了哪些歌，自动区分 **STB（房间 ID）** 与 **LAZER（房间链接）**，当前正在开的歌高亮标记。

## 8 个核心指令

仅支持中英文叹号 **`!`** / **`！`** 前缀（不占用 `/` 前缀，避免与其他 AstrBot 插件冲突）：

| 指令 | 常用别名 | 功能说明 | 示例 |
| :--- | :--- | :--- | :--- |
| `!bind` | `!unbind` | 绑定 / 解绑账号 | `!bind CweakLIghT`、`!bind xxx &sb` |
| `!info` | `!i`、`!me`、`!ymi` | 玩家档案卡 | `!info`、`!info @群友` |
| `!re` | `!r`、`!rs` | 最近成绩（含 Fail） | `!re`、`!re 2` |
| `!pr` | `!p`、`!ympr` | 最近通关（仅 Pass） | `!pr`、`!pr 3` |
| `!bp` | `!b`、`!ymbp` | Top 10 画廊 / 单条大卡 | `!bp`、`!bp 1`、`!bp 11-20`、`!bp p2` |
| `!score` | `!s` | 指定谱面个人成绩 | `!score 2316176 +HR` |
| `!map` | `!m`、`!ymm` | 谱面信息 + 模拟 PP + 全难度 ID | `!map 339055 +HDDT` |
| `!mp` | `!match`、`!room` | 视奸多人房开歌列表 | `!mp 116845234`（STB） / `!mp <Lazer链接>` |
| `!gamemode` | `!gm`、`!mode` | 切换默认游戏模式 | `!gamemode 0` / `!gm 3` / `!gm mania` |
| `!osu` | `!help`、`!osuhelp` | 帮助图片卡与主题设置 | `!help` / `!osu theme auto/light/dark` |

**通用修饰后缀**：
- 模式：`:0`/`:osu`、`:1`/`:taiko`、`:2`/`:catch`、`:3`/`:mania`
- 私服：`&sb`（ppy.sb）、`&gu`（g0v0 咕哦服）

## 获取 osu! API v2 密钥（约 30 秒）

1. 登录 [osu! 账户设置](https://osu.ppy.sh/home/account/edit#oauth)，滚动到最下方 **OAuth** 区域。
2. 点击 **新 OAuth 应用**，应用名任填，回调 URL 填 `http://localhost/` 即可（本插件使用 `client_credentials` 模式，**无需启动回调服务**）。
3. 复制生成的 **Client ID** 和 **Client Secret**，填入 AstrBot 管理面板 → 插件设置 → `astrbot_plugin_osu` 即可。

## 云服务器部署

将本插件目录（无需包含 `design/` 设计稿文件夹）放入云端 `/opt/astrbot/src/data/plugins/astrbot_plugin_osu`，安装依赖并重启即可：

```bash
source /opt/astrbot/venv/bin/activate
pip install -i https://pypi.tuna.tsinghua.edu.cn/simple -r /opt/astrbot/src/data/plugins/astrbot_plugin_osu/requirements.txt
systemctl restart astrbot
```

Playwright Chromium 默认闲置 300 秒自动关闭释放内存，缓存均有数量上限，非常适合低内存/小磁盘云服务器长期运行。
