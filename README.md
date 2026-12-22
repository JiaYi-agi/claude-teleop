# claude-teleop

**Teleoperate your Claude Code from anywhere.** 用 Telegram 远程遥控家里/公司电脑上的 Claude Code：手机发一句话 → 本机 `claude -p` 无头执行 → 过程和结果流式回传到聊天窗口。出门在外也能让电脑干活。

两个文件（`bot.py` + `claude_runner.py`，共 ~500 行），已在一个生产环境连续稳定运行数月，每天被真实使用。

## ✨ 特性

- 💬 **一句话触发**：直接发自然语言消息，Claude 在你配置的 `workdir` 里执行（读写文件、跑脚本、调 git 都行）
- 🔄 **追问不断片**：自动记住 `session_id`，后续消息带 `--resume`，像聊天一样迭代同一个任务
- 📡 **流式进度**：基于 `--output-format stream-json`，Claude 的每段回复和 🔧 工具调用（`Bash xxx` / `Edit xxx`）实时推到 Telegram，不是干等一个最终结果
- 🔐 **白名单鉴权**：只响应 `allowed_user_ids` 里的用户，其他人发消息直接忽略
- 🔒 **跨进程任务锁**：TG / 飞书 / 任何通道共享一把文件锁，任何时刻只有**一个** claude 在跑；锁 15 分钟未释放自动视为僵尸并回收
- 🐕 **看门狗**：按日志新鲜度检测事件循环卡死（见下方踩坑 #2），300 秒无日志强制杀进程
- 🔁 **崩溃自愈**：任何崩溃都以 `os._exit(1)` 整进程退出，由守护脚本 5 秒后干净拉起（见踩坑 #1）
- 🖼️ **图片收发**：收到图片自动存 `inbox/` 并回传路径，可以直接在消息里让 Claude 处理这张图
- 🧩 **执行器可复用**：`ClaudeRunner` 不绑定 Telegram，接飞书 / 企业微信 / 自己的 CLI 都只要写一个薄壳

## 📐 架构

```
手机 Telegram ──▶ bot.py（轮询/白名单/看门狗）
                     │ 跨进程锁 state/claude_task.lock
                     ▼
              claude_runner.py ──▶ claude -p --output-format stream-json
                     │                 （子进程，cwd=workdir）
                     ▼
              流式回传：文字段落 + 🔧工具调用 ──▶ Telegram
```

## 🚀 快速开始

### 前置条件

- Python 3.10+
- [Claude Code CLI](https://docs.claude.com/en/docs/claude-code/overview) 已安装且登录可用（`claude --version` 能跑通）
- 一台能长期开机的机器（Windows / Linux / macOS 均可，守护脚本示例是 Windows 的）

### 1. 找 @BotFather 建一个 Bot，拿 token

发送 `/newbot`，拿到 `123456789:AA...` 格式的 token。再给 **@userinfobot** 发条消息，拿自己的数字 user id。

### 2. 安装

```bash
git clone https://github.com/JiaYi-agi/claude-teleop.git
cd claude-teleop
python -m venv venv
venv\Scripts\pip install -r requirements.txt   # Windows
# Linux/macOS: venv/bin/pip install -r requirements.txt
```

### 3. 配置

```bash
cp config.example.json config.json
```

| 字段 | 说明 |
|---|---|
| `bot_token` | BotFather 给的 token |
| `allowed_user_ids` | **必填**。只有列表里的 user id 能触发执行 |
| `proxy` | 可选。如 `"socks5://127.0.0.1:10809"`，不需要就填 `null` |
| `workdir` | claude 启动时的工作目录，默认 bot 目录本身 |
| `claude_bin` | claude 可执行文件名，默认 `"claude"` |

### 4. 跑起来

```bash
venv\Scripts\python bot.py      # 前台跑，先验证通
```

验证：给 bot 发 `/status`，再发一句"帮我看下这个目录里有什么"。

### 5. 挂后台（二选一）

```bat
:: 方式 A：守护窗口（崩溃自动拉起）
run_forever.bat
```

```powershell
# 方式 B：开机自启（登录后启动，无窗口）
powershell -ExecutionPolicy Bypass -File register_task.ps1
```

生产环境建议 B + 手动跑一个 A 兜底，两者共享同一把锁，不会跑重。

## 🕹 日常用法

| 操作 | 效果 |
|---|---|
| 直接发文字 | 触发 Claude 执行（首条消息开新会话） |
| 连续发消息 | 自动 `--resume`，在同一会话里追问 |
| `/new` | 丢弃当前会话，下条消息重新开始 |
| `/stop` | 杀掉正在跑的 claude 子进程 |
| `/status` | 看忙闲和当前会话 |
| 发图片 | 存到 `inbox/`，回传路径，接着用文字让它处理 |

## ⚠️ 安全须知

- **`--dangerously-skip-permissions` 是默认开启的**（无人值守必须，否则每个工具调用都会卡在确认上）。这意味着 bot 能不确认就执行任意命令——所以：
  - `allowed_user_ids` 必须配置，永远不要跑在公开可触发的状态
  - `workdir` 放在专用目录，不要指向含敏感凭据的根目录
  - 这套东西的定位是**个人机器、个人使用**
- **token 不要提交**：`config.json` 已含真实凭据，确保它在你自己的 `.gitignore` 里（本仓库不包含 `config.json`）
- 异常情况全部以**整进程退出**收场，由守护拉起——宁可短暂下线，不带着脏状态硬撑

## 🧨 踩坑实录（生产数月换来的）

**1. 崩溃后必须整进程退出，禁止进程内重启。**
python-telegram-bot 的 `Application` 崩过一次后，事件循环等状态已被污染；进程内重建会撞上 `RuntimeError: Event loop is closed` 无限崩。正确姿势：任何异常 `os._exit(1)`，让外层守护脚本用干净状态拉起。

**2. 代理断连 → 轮询协程静默挂死，且不抛任何异常。**
走代理的部署里，代理一断，PTB 的 `getUpdates` 协程可能无声卡住：不报错、不重试、进程看着活着，但消息永远收不到。看门狗的解法：健康时日志每 ~10 秒必有一条 getUpdates 记录，**按日志文件的 mtime 判断新鲜度**，超过阈值即杀。不看日志内容、不 ping 网络——日志 mtime 是最不会骗人的信号。

**3. npm 装的 claude 是 `.cmd` 脚本，`subprocess` 直接起会失败。**
Windows 上要经 `cmd.exe /c` 启动（代码里已处理）。

**4. 在 Claude Code 会话里调试时，子进程会被识别成嵌套会话。**
清掉 `CLAUDECODE` / `CLAUDE_CODE_ENTRYPOINT` 环境变量再起子进程（代码里已处理）。

**5. 流式回传要防"最后复读一遍"。**
`result` 事件的最终文本经常和最后一段 assistant 文字相同，直接发会重复刷屏。执行器对比后置位 `result_already_sent`，bot 侧跳过重复发送。

## 📟 生产实战记录

2026-12-22 一次真实事故，三层防护全链路自证：

开机时守护脚本先于代理就绪拉起 bot → 启动崩溃循环 5 次（自动恢复）→ 起来后代理瞬断一次 → 轮询协程按踩坑 #2 的方式静默挂死 → 看门狗 333 秒判定日志无更新，强杀 → 守护脚本干净拉起，恢复正常轮询。**全程零人工干预**；重启期间的积压消息按防呆设计主动丢弃，不会带着陈旧指令醒来。

## License

[MIT](LICENSE)
