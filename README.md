# X-Voice

每隔 10 分钟自动抓取 Twitter/X **For You** 时间线及每条推文下的跟帖评论，将非中文内容自动翻译为简体中文，并通过 `edge-tts` 转换为语音在本地桌面播放，同时在终端/日志中实时输出中文内容。

## 功能特性

- **时间线与跟帖爬取**：基于 `twitter-cli`，支持 `for-you`（默认）和 `following` 时间线，并逐条抓取主推文下的跟帖评论。
- **预合成连续播报**：按「主推文 + 跟帖」分组预抓取、预翻译并预合成音频，播放本组期间后台同步准备下一组，主推文与跟帖全程无缝连续播放；每播完一条立即记入已读，支持断点续播。
- **自动中文翻译与同步输出**：非中文推文与跟帖默认自动翻译成简体中文（支持免费 Google 翻译，也支持配置 OpenAI 兼容 LLM 接口），播报的同时在标准输出打印层次化中文文本。
- **Firefox / Chromium Cookie 兼容**：自动读取环境变量或本机浏览器登录态，兼容新版 Firefox XDG（`~/.config/mozilla/firefox`）及 Flatpak 配置目录。
- **SQLite 增量去重**：在 `data/state.db` 中持久化已播报与已见推文/跟帖 ID，避免重复播报。
- **自动跳过推广广告**：在解析 X 原始响应时过滤带官方推广标记的主推文和跟帖，广告不占播报名额，也不触发翻译、语音合成或跟帖抓取。普通帖子中的未标记软广暂不自动识别。
- **语音友好文本清洗**：自动去除 `https://t.co/...` 短链、Emoji、HTML 实体、跟帖开头的 `@mention` 堆砌与 `#` 标签，支持转发与引用推文拼接。
- **默认代理与防重入锁**：默认使用 `http://localhost:10809` 代理访问 X、翻译服务与 `edge-tts`（含 `systemd --user` 后台服务）；通过 `fcntl.flock` 文件锁防止前一次播报未完成时定时任务并发重入。

---

## 环境要求

- Python `>= 3.10`
- 音频播放器：`ffplay`（来自 `ffmpeg`）、`mpv` 或 `mpg123`，按此顺序自动选择；Termux 推荐 `pkg install mpv`
- 网络代理：默认使用 `http://localhost:10809`（可通过 `.env` 或 `--proxy none` 关闭）
- 登录态：本机浏览器已登录 `x.com`，或在 `.env` 中手动填写 `TWITTER_AUTH_TOKEN` 与 `TWITTER_CT0`

---

## 快速开始

### 1. 安装依赖

**方式 A：使用 `uv`（推荐）**

```bash
uv sync
```

*(若本机尚未安装 `uv`，可执行 `curl -LsSf https://astral.sh/uv/install.sh | sh` 安装。)*

**方式 B：使用标准 `venv` + `pip`**

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .
```

**方式 C：全局安装或临时运行（`uv tool` / `uvx`）**

```bash
# 全局安装为命令行工具
uv tool install -e /home/urugang/codes/x-voicce

# 或不安装直接临时运行
uvx --from /home/urugang/codes/x-voicce x-voice --dry-run
```

### 2. 配置登录与参数（可选）

`twitter-cli` 会按以下顺序读取凭据：
1. 环境变量或 `.env` 中的 `TWITTER_AUTH_TOKEN` 与 `TWITTER_CT0`
2. 自动从本机浏览器提取 `x.com` Cookie（已适配 Firefox `~/.config/mozilla/firefox`、Flatpak Firefox 及 Chrome/Edge/Brave/Arc）

如需自定义抓取条数、代理、翻译接口或手动 Cookie，可放置 `.env` 文件，按以下优先级读取（先命中优先，外部环境变量优先级最高）：

1. 当前工作目录 `./.env`
2. 用户配置目录 `~/.config/x-voice/.env`（推荐用于 `uv tool install` / `uvx` 全局安装）
3. 项目根目录 `.env`（适用于仓库内运行或 `-e` 可编辑安装）

```bash
# 仓库内运行：
cp .env.example .env

# 或全局安装后统一放用户配置目录：
mkdir -p ~/.config/x-voice && cp .env.example ~/.config/x-voice/.env
```

状态数据库默认位于仓库 `./data/state.db`（非 `-e` 全局安装时自动使用 `~/.local/share/x-voice/state.db`，也可通过 `X_VOICE_DATA_DIR` 指定）。

检查认证状态：

```bash
uv run x-voice --check-auth
# 或 .venv/bin/x-voice --check-auth
```

### 3. 测试与运行

```bash
# 预览抓取、跟帖、翻译与音色选择结果（不合成音频、不写入已读库）
uv run x-voice --dry-run

# 执行一轮真实抓取、翻译并语音播报
uv run x-voice

# 若不使用代理（直连）
uv run x-voice --proxy none
```

### 4. 开启每 10 分钟自动播报

**方式 A：使用 `systemd --user` 定时器（推荐）**

```bash
bash scripts/install_systemd.sh
```

常用运维命令：

```bash
systemctl --user list-timers x-voice.timer      # 查看下次触发时间
journalctl --user -u x-voice.service -f         # 实时查看播报中文内容与运行日志
systemctl --user disable --now x-voice.timer    # 暂停定时播报
```

**方式 B：直接以后台循环模式运行**

```bash
uv run x-voice --daemon
# 或 .venv/bin/x-voice --daemon
```

---

## 命令行参数

| 参数 | 说明 |
| :--- | :--- |
| `--daemon` | 常驻循环模式，每隔 `X_VOICE_INTERVAL_SECONDS`（默认 600 秒）运行一轮 |
| `--feed-type {for-you,following}` | 覆盖时间线类型（默认 `for-you`） |
| `--count N` | 覆盖单次从时间线抓取的推文数量 |
| `--max-speak N` | 覆盖单轮最多播报的新主推文条数 |
| `--max-replies N` | 覆盖每条主推文最多播报的跟帖条数（`0` 表示不播跟帖） |
| `--no-replies` | 跳过跟帖爬取与播报 |
| `--no-translate` | 关闭非中文推文的自动中文翻译 |
| `--proxy URL\|none` | 覆盖网络代理地址（默认 `http://localhost:10809`，传 `none` 直连） |
| `--dry-run` | 仅打印将要播报的文本与音色，不合成播放音频 |
| `--mark-seen` | 配合 `--dry-run` 使用，预览同时写入 SQLite 已读记录 |
| `--input-json PATH` | 从本地 JSON 文件加载推文用于离线调试 |
| `--check-auth` | 检查当前 X 登录认证状态并退出 |
| `-v`, `--verbose` | 输出调试日志 |

---

## 环境变量配置（`.env`）

| 变量名 | 程序默认值 | `.env.example` 示例 | 说明 |
| :--- | :--- | :--- | :--- |
| `TWITTER_AUTH_TOKEN` | 无 | 注释 | 手动指定 X `auth_token` Cookie |
| `TWITTER_CT0` | 无 | 注释 | 手动指定 X `ct0` CSRF Cookie |
| `X_VOICE_FEED_TYPE` | `for-you` | `for-you` | 时间线类型：`for-you` 或 `following` |
| `X_VOICE_FETCH_COUNT` | `20` | `20` | 每次拉取时间线的最大条数 |
| `X_VOICE_MAX_SPEAK` | `8` | `20` | 单轮最多播报的主推文条数（超出部分标为已见不积压） |
| `X_VOICE_MAX_CHARS` | `500` | `10000` | 单条正文截断字符数（引用推文上限为一半且不低于 120） |
| `X_VOICE_SKIP_RETWEETS` | `false` | `false` | 是否跳过纯转发推文 |
| `X_VOICE_INCLUDE_REPLIES` | `true` | `true` | 是否爬取每条主推文下的跟帖评论 |
| `X_VOICE_MAX_REPLIES` | `5` | `5` | 每条主推文最多播报的跟帖条数 |
| `X_VOICE_VOICE_ZH` | `zh-CN-XiaoxiaoNeural` | `zh-CN-XiaoxiaoNeural` | 中文 TTS 音色 |
| `X_VOICE_VOICE_EN` | `en-US-AriaNeural` | `en-US-AriaNeural` | 英文 TTS 音色（关闭翻译或回退原文时使用） |
| `X_VOICE_VOICE_JA` | `ja-JP-NanamiNeural` | `ja-JP-NanamiNeural` | 日文 TTS 音色（关闭翻译或回退原文时使用） |
| `X_VOICE_RATE` | `+10%` | `+10%` | TTS 语速 |
| `X_VOICE_TRANSLATE` | `true` | `true` | 是否将非中文内容自动翻译为简体中文 |
| `X_VOICE_TRANSLATE_PROVIDER` | `auto` | `auto` | `auto`（有 LLM Key 走 OpenAI；否则优先 Google，429 时自动回退 MyMemory）/ `google` / `mymemory` / `openai` / `none` |
| `X_VOICE_MYMEMORY_EMAILS` | 空 | 注释 | 可选：MyMemory 联系邮箱（支持逗号分隔多个），额度提升至 ~5 万字符/天并在耗尽/429 时自动轮换下一个（也支持单数 `X_VOICE_MYMEMORY_EMAIL`） |
| `X_VOICE_LLM_BASE_URL` | `https://api.openai.com/v1` | 注释 | OpenAI 兼容接口 Base URL（如 DeepSeek / Ollama） |
| `X_VOICE_LLM_API_KEY` | 空 | 注释 | OpenAI 兼容接口密钥（也读取 `OPENAI_API_KEY`） |
| `X_VOICE_LLM_MODEL` | `gpt-4o-mini` | 注释 | OpenAI 兼容模型名称 |
| `X_VOICE_PROXY` | 自动探测 `http://localhost:10809`（未监听则直连） | `http://localhost:10809` | HTTP/HTTPS 代理地址；未配置且本地 `10809` 未监听时自动直连，设 `none` 或留空可强制直连 |
| `X_VOICE_INTERVAL_SECONDS` | `600` | `600` | `--daemon` 模式的轮询间隔（秒） |
| `X_VOICE_JITTER_SECONDS` | `15` | `15` | `--daemon` 模式的随机抖动上限（秒） |
| `X_VOICE_DATA_DIR` | `./data` | 未设置 | SQLite 状态库与锁文件目录 |
| `X_VOICE_TWITTER_BIN` | 自动探测 | 未设置 | 手动指定 `twitter` 可执行文件路径 |

---

## 项目结构

```text
x-voicce/
├── pyproject.toml              # 项目元信息、依赖与 x-voice 入口定义
├── .env.example                # 环境变量模板
├── scripts/
│   └── install_systemd.sh      # 安装并启动用户级 systemd 10 分钟定时器
├── systemd/
│   ├── x-voice.service         # systemd oneshot 服务模板
│   └── x-voice.timer           # 每 10 分钟触发的 timer 配置
├── src/x_voice/
│   ├── config.py               # .env 与环境变量解析（含默认代理与二进制探测）
│   ├── fetcher.py              # twitter-cli 调用、XDG Firefox Cookie 提取与代理注入
│   ├── store.py                # SQLite 已见/已播推文与跟帖去重存储
│   ├── translator.py           # 非中文内容简体中文翻译（Google / OpenAI 兼容）
│   ├── formatter.py            # 文本清洗、语种检测、主推文与跟帖播报脚本构建
│   ├── tts.py                  # edge-tts 合成、本地音频播放与中文内容同步输出
│   └── runner.py               # 文件锁防重入、单次执行、daemon 循环与 CLI 入口
└── tests/                      # 单元测试（unittest）
```

---

## 运行单元测试

```bash
uv run python -W error::ResourceWarning -m unittest discover -s tests -v
# 或
.venv/bin/python -W error::ResourceWarning -m unittest discover -s tests -v
```

---

## 常见问题

1. **提示 `No Twitter cookies found`**：
   - 确认本机浏览器已登录 `x.com`；Firefox 若使用多 Profile 或自定义目录，可在 `.env` 手动配置 `TWITTER_AUTH_TOKEN` 和 `TWITTER_CT0`（从浏览器开发者工具 Application/Storage → Cookies 复制）。
2. **抓取或 TTS 报连接超时 / 无法访问**：
   - 检查本地 `10809` 代理是否已启动；如代理端口不同或无需代理，在 `.env` 修改 `X_VOICE_PROXY` 或使用 `--proxy none`。
3. **后台 `systemd` 运行无声音**：
   - 确认本机桌面音频服务（PipeWire/PulseAudio）正常且已安装 `ffplay` 或 `mpg123`；可通过 `journalctl --user -u x-voice.service -n 50` 查看详细日志。
4. **翻译出现 `HTTP Error 429: Too Many Requests`**：
   - Google 免费翻译接口正在限流，可能与代理出口 IP 的共享流量有关。程序将 Google 请求间隔保持在至少 1 秒；收到 429 后暂停请求至少 60 秒（服务端 `Retry-After` 更长时遵守该时间），期间保留原文播报，冷却后自动尝试恢复翻译。
   - 若需要持续中文翻译，在 `.env` 中配置 `X_VOICE_TRANSLATE_PROVIDER=openai`、`X_VOICE_LLM_BASE_URL`、`X_VOICE_LLM_API_KEY` 和 `X_VOICE_LLM_MODEL`，使用已有的 OpenAI 兼容翻译服务。`--no-translate` 可直接关闭翻译、播报原文。
5. **播放报 `out123 error 3: failure loading driver`**：
   - 这是 `mpg123` 无法加载音频输出驱动。在 Termux 中执行 `pkg install mpv` 后重新运行，程序会优先使用支持 Android 音频输出的 `mpv`，并等待每条音频播放结束后再播下一条。
6. **广告过滤范围**：
   - 默认抓取会请求排除推广内容，并在 `twitter-cli` 丢弃广告元数据前再次过滤。`--input-json` 也支持 `isPromoted`、`is_promoted`、`promotedMetadata` 等明确标记。不会仅凭正文中出现「广告」或产品名称就跳过帖子。
   - 若设置了 `X_VOICE_TWITTER_BIN`，会使用该自定义程序；它需要在输出 JSON 中保留广告标记，程序才能识别并跳过。
