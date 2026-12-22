# -*- coding: utf-8 -*-
"""claude-teleop：Telegram 远程控制 Claude Code。

手机发消息 -> 本机 `claude -p` 无头执行 -> 结果流式回传 Telegram。
仅响应 config.json 中白名单用户。
"""
import asyncio
import json
import logging
import os
import shutil
import sys
import threading
import time
from pathlib import Path

BASE_DIR = Path(__file__).parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from claude_runner import ClaudeRunner, TaskBusy, lock_busy, truncate  # noqa: E402

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

CONFIG_PATH = BASE_DIR / "config.json"
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    handlers=[
        logging.FileHandler(BASE_DIR / "bot.log", encoding="utf-8"),
        logging.StreamHandler(sys.stdout),
    ],
)
log = logging.getLogger("claude-teleop")

with open(CONFIG_PATH, encoding="utf-8") as f:
    CONFIG = json.load(f)

ALLOWED = set(CONFIG["allowed_user_ids"])
PROXY = CONFIG.get("proxy")
WORKDIR = CONFIG.get("workdir", str(BASE_DIR))
CLAUDE_BIN = CONFIG.get("claude_bin", "claude")

runner = ClaudeRunner(workdir=WORKDIR, claude_bin=CLAUDE_BIN)


def authorized(update: Update) -> bool:
    return update.effective_user is not None and update.effective_user.id in ALLOWED


async def cmd_start(update: Update, _: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        return
    await update.message.reply_text(
        "claude-teleop 已就绪。\n"
        "直接发消息 = 让 Claude 执行（支持追问）\n"
        "/new 开新会话  /status 状态  /stop 终止当前任务"
    )


async def cmd_new(update: Update, _: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        return
    runner.session_id = None
    await update.message.reply_text("已开新会话，下条消息独立执行。")


async def cmd_status(update: Update, _: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        return
    state = "有任务在跑 ⏳" if runner.busy else "空闲"
    sess = runner.session_id or "无（新会话）"
    await update.message.reply_text(f"状态：{state}\n会话：{sess}")


async def cmd_stop(update: Update, _: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        return
    if runner.stop():
        await update.message.reply_text("已终止当前任务。")
    else:
        await update.message.reply_text("当前没有在跑的任务。")


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """图片消息：存到 inbox/ 目录，回传本地路径供 Claude 会话使用。"""
    if not authorized(update):
        return
    msg = update.message
    inbox = BASE_DIR / "inbox"
    inbox.mkdir(exist_ok=True)
    dest = inbox / f"tg-{time.strftime('%Y%m%d-%H%M%S')}.jpg"
    try:
        photo = msg.photo[-1]  # 最大尺寸
        file = await context.bot.get_file(photo.file_id)
        await file.download_to_drive(str(dest))
        log.info("收到图片: %s", dest)
        await msg.reply_text(f"图片已保存：{dest}")
    except Exception as e:
        log.exception("图片保存失败")
        await msg.reply_text(f"❌ 图片保存失败：{e}")


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not authorized(update):
        log.info("拒绝未授权用户 %s", update.effective_user and update.effective_user.id)
        return
    if runner.busy or lock_busy():
        await update.message.reply_text("有任务还在跑（任一通道），先 /stop 或等它结束。")
        return

    message = update.message.text
    chat_id = update.effective_chat.id
    log.info("收到指令: %s", message[:200])

    async def send(text: str):
        try:
            await context.bot.send_message(chat_id=chat_id, text=truncate(text))
        except Exception as e:
            log.error("发送失败: %s", e)

    await context.bot.send_chat_action(chat_id=chat_id, action=ChatAction.TYPING)
    started_note = await update.message.reply_text("⏳ 收到，开始执行…")

    async def work():
        try:
            result = await runner.run(message, send)
            await started_note.delete()
            if not runner.result_already_sent:
                await context.bot.send_message(chat_id=chat_id, text=truncate(result))
        except TaskBusy as e:
            await started_note.edit_text(f"⚠️ {e}")
        except Exception as e:
            log.exception("任务异常")
            await context.bot.send_message(chat_id=chat_id, text=f"❌ 执行异常：{e}")

    runner.current_task = asyncio.create_task(work())


def watchdog(max_idle: int = 300):
    """看门狗：健康时日志每 ~10 秒必有一条 getUpdates 记录。

    日志超过 max_idle 秒无更新 = 事件循环/轮询协程卡死（代理断连时
    python-telegram-bot 会静默挂死且不抛异常），强制退出进程，
    由外层 run_forever.bat 守护循环自动拉起。
    """
    log_path = BASE_DIR / "bot.log"
    while True:
        time.sleep(60)
        try:
            idle = time.time() - log_path.stat().st_mtime
        except OSError:
            continue
        if idle > max_idle:
            log.error("watchdog：%d 秒无日志输出，判定卡死，强制重启", idle)
            os._exit(1)


def build_app():
    token = CONFIG["bot_token"]
    builder = Application.builder().token(token)
    if PROXY:
        builder = builder.proxy(PROXY).get_updates_proxy(PROXY)
    app = builder.build()

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("new", cmd_new))
    app.add_handler(CommandHandler("status", cmd_status))
    app.add_handler(CommandHandler("stop", cmd_stop))
    app.add_handler(MessageHandler(filters.PHOTO, on_photo))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, on_message))
    return app


def main():
    if "PUT_YOUR" in CONFIG["bot_token"]:
        print("请先复制 config.example.json 为 config.json，填入 bot_token 和 allowed_user_ids")
        sys.exit(1)

    threading.Thread(target=watchdog, daemon=True).start()

    while True:
        app = build_app()
        log.info("bot 启动，workdir=%s，proxy=%s", WORKDIR, PROXY)
        try:
            app.run_polling(drop_pending_updates=True)
            break  # 正常退出（如 Ctrl+C）
        except Exception as e:
            # 崩溃后事件循环等状态已被污染，进程内重启会复用已关闭的 loop
            # （RuntimeError: Event loop is closed 无限循环）。
            # 必须整进程退出，由 run_forever.bat 用干净状态重新拉起。
            log.error("bot 崩溃：%r，5 秒后退出进程，由守护脚本重启", e)
            for h in log.handlers:
                h.flush()
            time.sleep(5)
            os._exit(1)


if __name__ == "__main__":
    if not (BASE_DIR / "config.json").exists():
        print("找不到 config.json —— 复制 config.example.json 为 config.json 并填好配置")
        sys.exit(1)
    if shutil.which(CLAUDE_BIN) is None:
        print(f"找不到 {CLAUDE_BIN}，请确认 claude CLI 在 PATH 中（claude --version 能跑通）")
        sys.exit(1)
    main()
