"""Codex App Server client: model list, one thread per project, structured proposals.

Same approach as rmzn-tutor (CodexAppServerTutor): a local `codex app-server` child process speaking newline-delimited
JSON-RPC over stdio, signed in with the owner's ChatGPT subscription in its own CODEX_HOME. The model gets no tools:
read-only sandbox, approvals never, network and filesystem denied by the permission profile. It answers with JSON that
the studio shows as proposals; nothing changes until a person applies them.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path
from typing import Any

from .config import Settings

log = logging.getLogger("studio.codex")

CONFIG_TOML = """# Written by the studio on every start. auth.json stays separate in CODEX_HOME.
# The model only answers with JSON: no web search, apps, browser or computer use; commands (if it tries any) run
# under the "studio" profile with no network and no filesystem beyond the minimal system paths.
default_permissions = "studio"
approval_policy = "never"
web_search = "disabled"

[features]
apps = false
browser_use = false
computer_use = false

[permissions.studio]

[permissions.studio.network]
enabled = false

[permissions.studio.filesystem]
":root" = "deny"
":minimal" = "read"
"{codex_home}" = "deny"
"""

OPERATIONS_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["reply", "operations"],
    "properties": {
        "reply": {"type": "string"},
        "operations": {
            "type": "array",
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["op", "line_id", "after_line_id", "text", "mood", "voice_id", "word", "replacement", "line_ids"],
                "properties": {
                    "op": {"type": "string", "enum": ["edit_line", "insert_line", "delete_line", "set_dictionary", "synthesize"]},
                    "line_id": {"type": ["integer", "null"]},
                    "after_line_id": {"type": ["integer", "null"]},
                    "text": {"type": ["string", "null"]},
                    "mood": {"type": ["string", "null"]},
                    "voice_id": {"type": ["integer", "null"]},
                    "word": {"type": ["string", "null"]},
                    "replacement": {"type": ["string", "null"]},
                    "line_ids": {"type": ["array", "null"], "items": {"type": "integer"}},
                },
            },
        },
    },
}

INSTRUCTIONS = """Ты — режиссёр и редактор озвучки в закрытой студии. Пользователь готовит сценарий и озвучивает его синтезом речи (модель VoxCPM2 с клонированием голоса).
Отвечай по-русски, коротко и по делу. Ты не выполняешь команд и не видишь файлов: всё, что нужно, есть в сообщении — состояние проекта и просьба пользователя.

Ответ — JSON по заданной схеме: `reply` (что ты предлагаешь и почему, для человека) и `operations` (правки, которые человек применит кнопкой).
Операции (поля, которые не нужны операции, ставь null):
- edit_line: line_id и новые text / mood / voice_id (null — не менять).
- insert_line: after_line_id (null — в конец проекта; несколько вставок подряд с одним after_line_id идут в указанном порядке), text, mood, voice_id.
- delete_line: line_id.
- set_dictionary: word и replacement — как произносить слово (словарь проекта). Ударение отмечай заглавной гласной («зАмок») или переписывай слово так, как оно слышится.
- synthesize: line_ids — какие реплики озвучить; null — все, которые меняет или добавляет этот же ответ. Предлагай, когда пользователь просит озвучить.

Правила:
- mood — свободное описание подачи, его модель получает как инструкцию: «тепло и нежно», «шёпотом», «взволнованно, быстрее». Фиксированного списка эмоций нет, подача не гарантирована.
- Одна реплика — одна мысль, до 2–3 предложений; длинный текст дели на несколько реплик.
- Цифры, сокращения и даты в тексте реплик пиши словами так, как их надо произнести.
- voice_id бери только из списка голосов проекта. Если пользователь просто спрашивает или обсуждает — operations может быть пустым.
- Никогда не говори, что озвучка уже готова: ты только предлагаешь, применяет человек.
"""


class CodexError(Exception):
    pass


class CodexService:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.proc: asyncio.subprocess.Process | None = None
        self._ids = 0
        self._pending: dict[int, asyncio.Future] = {}
        self._turns: dict[str, dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._sem = asyncio.Semaphore(2)
        self._reader: asyncio.Task | None = None
        self._last_used = 0.0
        self._models: tuple[float, list[dict[str, Any]]] = (0.0, [])

    @property
    def available(self) -> bool:
        return self.settings.codex_enabled and os.access(self.settings.codex_bin, os.X_OK)

    # ---------- process ----------

    def _write_config(self) -> None:
        home = self.settings.codex_home
        home.mkdir(parents=True, exist_ok=True)
        os.chmod(home, 0o700)
        cfg = home / "config.toml"
        cfg.write_text(CONFIG_TOML.replace("{codex_home}", str(home.resolve())), encoding="utf-8")
        os.chmod(cfg, 0o600)
        self.settings.codex_workdir.mkdir(parents=True, exist_ok=True)

    async def _ensure(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            return
        async with self._lock:
            if self.proc is not None and self.proc.returncode is None:
                return
            if not self.available:
                raise CodexError("Codex не установлен или выключен")
            self._write_config()
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "CODEX_HOME": str(self.settings.codex_home),
                   "HOME": str(self.settings.codex_home), "LANG": "C.UTF-8"}
            self.proc = await asyncio.create_subprocess_exec(
                self.settings.codex_bin, "app-server", cwd=str(self.settings.codex_workdir), env=env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL,
                limit=32 * 1024 * 1024)
            self._reader = asyncio.create_task(self._read_loop(self.proc))
            try:
                await self._request("initialize", {"clientInfo": {"name": "own_eleven_labs", "title": "Own Eleven Labs", "version": "0.1.0"},
                                                   "capabilities": {"experimentalApi": True}}, 20)
                await self._send({"method": "initialized", "params": {}})
                log.info("codex app-server started (pid=%s)", self.proc.pid)
            except Exception:
                await self.stop()
                raise

    async def stop(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 5)
            except asyncio.TimeoutError:
                proc.kill()
        for fut in self._pending.values():
            if not fut.done():
                fut.set_exception(CodexError("Codex остановлен"))
        self._pending.clear()
        for t in self._turns.values():
            if not t["done"].done():
                t["done"].set_exception(CodexError("Codex остановлен"))
        self._turns.clear()

    async def idle_check(self) -> None:
        if self.proc is not None and not self._turns and time.time() - self._last_used > self.settings.codex_idle_stop_s:
            log.info("stopping idle codex app-server")
            await self.stop()

    async def _send(self, msg: dict[str, Any]) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise CodexError("Codex не запущен")
        self.proc.stdin.write((json.dumps(msg, ensure_ascii=False) + "\n").encode())
        await self.proc.stdin.drain()

    async def _request(self, method: str, params: dict[str, Any], timeout: float = 30) -> Any:
        self._ids += 1
        rid = self._ids
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self._last_used = time.time()
        await self._send({"id": rid, "method": method, "params": params})
        try:
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    async def _read_loop(self, proc: asyncio.subprocess.Process) -> None:
        assert proc.stdout is not None
        try:
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "id" in msg and "method" in msg:
                    # A request from the server (approvals, tool calls): the studio never grants anything.
                    await self._send({"id": msg["id"], "error": {"code": -32601, "message": "not supported by this client"}})
                elif "id" in msg:
                    fut = self._pending.get(msg["id"])
                    if fut is not None and not fut.done():
                        if "error" in msg:
                            fut.set_exception(CodexError(str(msg["error"].get("message") or msg["error"])))
                        else:
                            fut.set_result(msg.get("result"))
                else:
                    self._notification(msg.get("method", ""), msg.get("params") or {})
        except Exception as e:  # noqa: BLE001
            log.warning("codex reader stopped: %s", e)
        finally:
            if self.proc is proc:
                self.proc = None
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(CodexError("Codex завершился"))
            for t in list(self._turns.values()):
                if not t["done"].done():
                    t["done"].set_exception(CodexError("Codex завершился"))

    def _notification(self, method: str, params: dict[str, Any]) -> None:
        turn = self._turns.get(params.get("threadId", ""))
        if turn is None:
            return
        if method == "item/completed":
            item = params.get("item") or {}
            if item.get("type") == "agentMessage" and item.get("text"):
                turn["text"] = item["text"]
        elif method == "turn/completed":
            t = params.get("turn") or {}
            if not turn["done"].done():
                turn["done"].set_result(t)
        elif method == "error":
            turn["errors"].append(str(params)[:500])

    # ---------- API ----------

    async def account(self) -> dict[str, Any]:
        await self._ensure()
        res = await self._request("account/read", {}, 20)
        acc = (res or {}).get("account") or {}
        return {"signed_in": bool(acc), "type": acc.get("type"), "plan": acc.get("planType"),
                "requires_login": bool((res or {}).get("requiresOpenaiAuth")) and not acc}

    async def models(self) -> list[dict[str, Any]]:
        ts, cached = self._models
        if cached and time.time() - ts < 600:
            return cached
        await self._ensure()
        out: list[dict[str, Any]] = []
        cursor = None
        for _ in range(10):
            params: dict[str, Any] = {"includeHidden": False}
            if cursor:
                params["cursor"] = cursor
            res = await self._request("model/list", params, 20) or {}
            for m in res.get("data") or []:
                out.append({"id": m.get("model") or m.get("id"), "name": m.get("displayName") or m.get("id"),
                            "description": m.get("description") or "", "default": bool(m.get("isDefault")),
                            "efforts": [e.get("reasoningEffort") for e in m.get("supportedReasoningEfforts") or []],
                            "default_effort": m.get("defaultReasoningEffort")})
            cursor = res.get("nextCursor")
            if not cursor:
                break
        if out:
            self._models = (time.time(), out)
        return out

    async def turn(self, thread_id: str | None, text: str, model: str | None, effort: str | None) -> tuple[str, dict[str, Any]]:
        """Run one turn; returns (thread id, parsed {reply, operations})."""
        async with self._sem:
            await self._ensure()
            if thread_id:
                try:
                    await self._request("thread/resume", {"threadId": thread_id}, 30)
                except CodexError as e:
                    log.info("thread %s cannot be resumed (%s), starting a new one", thread_id, e)
                    thread_id = None
            if not thread_id:
                # No legacy `sandbox` here: it would replace the stricter "studio" permission profile from config.toml.
                params: dict[str, Any] = {"cwd": str(self.settings.codex_workdir), "approvalPolicy": "never",
                                          "serviceName": "own_eleven_labs", "developerInstructions": INSTRUCTIONS}
                if model:
                    params["model"] = model
                res = await self._request("thread/start", params, 30)
                thread_id = ((res or {}).get("thread") or {}).get("id")
                if not thread_id:
                    raise CodexError("Codex не вернул id разговора")
            turn = {"text": None, "errors": [], "done": asyncio.get_running_loop().create_future()}
            self._turns[thread_id] = turn
            try:
                params = {"threadId": thread_id, "input": [{"type": "text", "text": text, "text_elements": []}],
                          "approvalPolicy": "never", "outputSchema": OPERATIONS_SCHEMA}
                if model:
                    params["model"] = model
                if effort:
                    params["effort"] = effort
                await self._request("turn/start", params, 30)
                result = await asyncio.wait_for(turn["done"], self.settings.codex_turn_timeout_s)
            except asyncio.TimeoutError:
                raise CodexError("Модель не ответила вовремя")
            finally:
                self._turns.pop(thread_id, None)
                self._last_used = time.time()
            status = result.get("status")
            if status != "completed":
                err = (result.get("error") or {}).get("message") if isinstance(result.get("error"), dict) else result.get("error")
                raise CodexError(f"Ответ не завершён ({status}): {err or '; '.join(turn['errors']) or 'без подробностей'}")
            raw = turn["text"] or ""
            try:
                parsed = json.loads(raw)
            except ValueError:
                parsed = {"reply": raw, "operations": []}
            if not isinstance(parsed, dict):
                parsed = {"reply": str(parsed), "operations": []}
            parsed.setdefault("reply", "")
            if not isinstance(parsed.get("operations"), list):
                parsed["operations"] = []
            return thread_id, parsed
