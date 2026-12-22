# -*- coding: utf-8 -*-
"""Claude Code 子进程执行器（可被任意通道复用：TG bot / 飞书 bot / CLI ...）。

纯标准库。职责：
- 起 `claude -p --output-format stream-json` 子进程
- 流式把 assistant 的文字/工具调用回调出去
- 记住 session_id 支持追问（--resume）
- 用锁文件做**跨进程**互斥：多个通道 bot 不会同时跑两个 claude
"""
from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

TG_LIMIT = 4096
LOCK_DIR = Path(__file__).resolve().parent / "state"
LOCK_FILE = LOCK_DIR / "claude_task.lock"
LOCK_STALE_SEC = 900   # 锁超过 15 分钟视为僵尸残留


def truncate(text: str, limit: int = TG_LIMIT) -> str:
    if len(text) <= limit:
        return text
    return text[: limit - 20] + f"\n…(截断，共 {len(text)} 字符)"


class TaskBusy(Exception):
    """别的通道正在跑任务。"""


def _acquire_lock() -> bool:
    LOCK_DIR.mkdir(parents=True, exist_ok=True)
    if LOCK_FILE.exists():
        try:
            age = time.time() - LOCK_FILE.stat().st_mtime
            if age < LOCK_STALE_SEC:
                return False
        except OSError:
            pass
        try:
            LOCK_FILE.unlink()
        except OSError:
            pass
    try:
        fd = os.open(str(LOCK_FILE), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"{time.time():.0f}\n")
        return True
    except FileExistsError:
        return False
    except OSError:
        return True   # 锁文件建不了就别拦着任务


def _release_lock() -> None:
    try:
        LOCK_FILE.unlink()
    except OSError:
        pass


def lock_busy() -> bool:
    """别的通道正在跑任务（跨进程判断，所有通道共用一把锁）。"""
    if not LOCK_FILE.exists():
        return False
    try:
        return (time.time() - LOCK_FILE.stat().st_mtime) < LOCK_STALE_SEC
    except OSError:
        return False


class ClaudeRunner:
    """管理一个 claude -p 子进程，流式回传进度。"""

    def __init__(self, workdir: str | None = None, claude_bin: str = "claude"):
        self.process: subprocess.Popen | None = None
        self.session_id: str | None = None
        self.current_task: asyncio.Task | None = None
        self.last_message_text: str | None = None
        self.result_already_sent: bool = False
        self.workdir = workdir
        self.claude_bin = claude_bin

    @property
    def busy(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self):
        if self.busy:
            self.process.kill()
            return True
        return False

    async def run(self, message: str, send) -> str:
        """执行一条消息，send(text) 用于流式发送进度。返回最终文本。"""
        if not _acquire_lock():
            raise TaskBusy("另一个通道正在跑任务，稍等或先停掉它。")
        try:
            return await self._run_inner(message, send)
        finally:
            _release_lock()

    async def _run_inner(self, message: str, send) -> str:
        claude = shutil.which(self.claude_bin) or self.claude_bin
        # npm 安装的 claude 是 .cmd 脚本，必须经 cmd.exe 启动
        if claude.lower().endswith((".cmd", ".bat")):
            args = ["cmd.exe", "/c", claude]
        else:
            args = [claude]
        args += ["-p", message,
                 "--output-format", "stream-json", "--verbose",
                 "--dangerously-skip-permissions"]
        if self.session_id:
            args += ["--resume", self.session_id]

        env = {**dict(os.environ), "PYTHONIOENCODING": "utf-8"}
        # 避免被当作 Claude Code 嵌套会话
        for key in ("CLAUDECODE", "CLAUDE_CODE_ENTRYPOINT"):
            env.pop(key, None)
        self.process = subprocess.Popen(
            args, cwd=self.workdir or os.getcwd(), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        )
        try:
            final_text, returncode = await self._stream(send)
            self.result_already_sent = bool(
                final_text and self.last_message_text
                and final_text.strip() == self.last_message_text.strip()
            )
            if not final_text:
                if returncode == 0:
                    final_text = "(无输出)"
                else:
                    stderr = self.process.stderr.read().decode("utf-8", "replace")
                    final_text = f"❌ claude 退出码 {returncode}\n{stderr[-2000:]}"
            return final_text
        finally:
            self.process = None

    async def _stream(self, send):
        final_text = ""
        loop = asyncio.get_event_loop()
        proc = self.process

        async def read_lines():
            while True:
                line = await loop.run_in_executor(None, proc.stdout.readline)
                if not line:
                    return proc.poll()
                await handle_line(line.decode("utf-8", "replace"))

        async def handle_line(line: str):
            nonlocal final_text
            line = line.strip()
            if not line:
                return
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                return

            etype = event.get("type")
            if etype == "system" and event.get("subtype") == "init":
                self.session_id = event.get("session_id")
            elif etype == "assistant":
                msg_text_parts = []
                for block in event.get("message", {}).get("content", []):
                    if block.get("type") == "text" and block.get("text", "").strip():
                        msg_text_parts.append(block["text"])
                        await send(block["text"])
                    elif block.get("type") == "tool_use":
                        await send(self._tool_line(block))
                if msg_text_parts:
                    self.last_message_text = "".join(msg_text_parts)
            elif etype == "result":
                final_text = event.get("result") or final_text
                if event.get("is_error"):
                    final_text = "❌ " + final_text
                if event.get("session_id"):
                    self.session_id = event["session_id"]

        returncode = await read_lines()
        return final_text, returncode

    @staticmethod
    def _tool_line(block: dict) -> str:
        name = block.get("name", "?")
        inp = block.get("input", {})
        detail = (inp.get("command") or inp.get("file_path")
                  or inp.get("description") or inp.get("prompt") or "")
        detail = str(detail).replace("\n", " ")[:80]
        return f"🔧 {name} {detail}".strip()
