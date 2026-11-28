# X-Voice

每隔 10 分钟抓取 Twitter/X **For You** 时间线，自动清洗推文内容并使用 `edge-tts` 转换为中/英文语音，在本地桌面音频输出播放。

## 功能特性

- **For You 时间线与跟帖爬取**：基于 `twitter-cli`，自动读取本机浏览器 Cookie（或 `.env` 中的 `TWITTER_AUTH_TOKEN` / `TWITTER_CT0`），抓取每条推文及推文下的跟帖评论（默认每条最多 5 条跟帖，可通过 `X_VOICE_MAX_REPLIES` 或 `--max-replies` 调整）。
- **增量去重**：使用 SQLite（`data/state.db`）记录已处理推文与跟帖 ID，避免重复播报。
- **语音友好清洗**：自动去除 `https://t.co/...` 短链、Emoji、折叠换行、转换 `@mention` 和 `#hashtag`、截断超长推文，并支持转发/引用拼接。
- **自动中文翻译与同步输出**：非中文推文及跟帖默认自动翻译成简体中文（支持免费 Google 翻译或配置 OpenAI 兼容 LLM 接口），播报的同时在标准输出打印中文内容。
- **防重入文件锁**：通过 `fcntl.flock` 确保若某轮播报未结束，下一轮 10 分钟定时触发不会并发抢麦。

## 快速开始

### 1. 安装（已完成 `.venv` 初始化时可跳过）

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -e .
```

需要本机已安装 `ffplay`（来自 `ffmpeg`）或 `mpg123` 作为音频播放器。

### 2. 配置登录凭据

`twitter-cli` 会优先从环境变量读取 `TWITTER_AUTH_TOKEN` 与 `TWITTER_CT0`；若未设置，会自动尝试从本机浏览器（Chrome / Firefox / Edge / Brave 等）提取 `x.com` 会话 Cookie。

如果需要手动配置，复制示例文件并填写：

```bash
cp .env.example .env
```

检查认证状态：

```bash
.venv/bin/x-voice --check-auth
```

### 3. 测试运行

预览清洗与音色结果（不发声、不记录已读）：

```bash
.venv/bin/x-voice --dry-run
```

真实运行一轮（抓取 For You 并播报）：

```bash
.venv/bin/x-voice
```

### 4. 开启每 10 分钟自动播报

**方式 A：使用 `systemd --user` 定时器（推荐）**

```bash
bash scripts/install_systemd.sh
```

常用运维命令：

```bash
systemctl --user list-timers x-voice.timer      # 查看下次触发时间
journalctl --user -u x-voice.service -f         # 查看运行日志
systemctl --user disable --now x-voice.timer    # 暂停定时播报
```

**方式 B：直接以后台循环模式运行**

```bash
.venv/bin/x-voice --daemon
```

## 运行单元测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```
