"""Minimal MCP client over stdio (JSON-RPC 2.0, newline-delimited) for scripts that need no model.

Used for one-call reads in the connection preflight (gate 1), the testomat.io verification and later flow
exports from Proxyman (step 0, D3). The server process gets credentials only through its environment,
set by the calling wrapper; nothing is printed. Large answers stay on disk; callers filter fields (rule 51).
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import time

from scripts.common import HarnessError

PROTOCOL = "2025-06-18"


class StdioClient:
    def __init__(self, command: list[str], env: dict | None = None, cwd: str | None = None, timeout: float = 60,
                 popen=subprocess.Popen):
        self.timeout = timeout
        self.process = popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                             env=dict(os.environ, **(env or {})), cwd=cwd, text=True, bufsize=1)
        self._id = 0
        self._lines: queue.Queue = queue.Queue()
        self._reader = threading.Thread(target=self._pump, daemon=True)
        self._reader.start()

    def _pump(self) -> None:
        """Read stdout in a thread: a buffered reader may hold several lines that select() no longer sees."""
        try:
            for line in self.process.stdout:
                self._lines.put(line)
        except (OSError, ValueError):
            pass
        self._lines.put(None)

    def __enter__(self):
        self.request("initialize", {"protocolVersion": PROTOCOL, "capabilities": {},
                                    "clientInfo": {"name": "qa-harness", "version": "1"}})
        self.notify("notifications/initialized")
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self) -> None:
        try:
            self.process.stdin.close()
        except (BrokenPipeError, OSError, ValueError, AttributeError):
            pass  # the server already exited; nothing to flush
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        reader = getattr(self, "_reader", None)
        if reader is not None:
            reader.join(timeout=1)  # EOF once the server ended; a child of a wrapper may still hold the pipe
            if not reader.is_alive():
                self.process.stdout.close()  # closing under a blocked reader would wait for it

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, **({"params": params} if params else {})})

    def _send(self, message: dict) -> None:
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError):
            raise HarnessError("The MCP server closed its input (it may have failed to start)") from None

    def _readline(self, deadline: float) -> str:
        remaining = deadline - time.monotonic()
        try:
            line = self._lines.get(timeout=max(remaining, 0.001))
        except queue.Empty:
            raise HarnessError("The MCP server did not answer in time") from None
        if line is None:
            self._lines.put(None)
            raise HarnessError("The MCP server stopped before answering")
        return line

    def request(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        ident = self._id
        self._send({"jsonrpc": "2.0", "id": ident, "method": method, "params": params or {}})
        deadline = time.monotonic() + self.timeout
        while True:
            line = self._readline(deadline).strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError:
                continue  # servers may log to stdout before the protocol starts
            if message.get("id") != ident or "method" in message:
                continue  # notifications, server-side requests and other answers
            if "error" in message:
                raise HarnessError(f"MCP {method} failed: {message['error'].get('message', message['error'])}")
            return message.get("result") or {}

    def tools(self) -> list[dict]:
        return self.request("tools/list").get("tools", [])

    def call(self, name: str, arguments: dict | None = None) -> dict:
        """Call a tool; returns {'is_error', 'text', 'data'} where data is parsed JSON when the text is JSON."""
        result = self.request("tools/call", {"name": name, "arguments": arguments or {}})
        text = "\n".join(part.get("text", "") for part in result.get("content", []) if part.get("type") == "text")
        data = result.get("structuredContent")
        if data is None:
            try:
                data = json.loads(text) if text.strip()[:1] in "[{" else None
            except json.JSONDecodeError:
                data = None
        return {"is_error": bool(result.get("isError")), "text": text, "data": data}
