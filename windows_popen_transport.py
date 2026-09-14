"""Windows Claude SDK transport that avoids asyncio's named-pipe launcher.

Microsoft Store Python can fail in ``asyncio.create_subprocess_exec`` with
``WinError 5`` while creating an overlapped named pipe.  Ordinary
``subprocess.Popen`` uses anonymous pipes and works under the same account.
This adapter retains the Claude Agent SDK protocol while moving blocking pipe
operations onto worker threads.
"""

from __future__ import annotations

import asyncio
from contextlib import suppress
import json
import os
from pathlib import Path
from subprocess import PIPE, Popen, TimeoutExpired
import threading
from typing import Any, AsyncIterator

from claude_agent_sdk import _version
from claude_agent_sdk._errors import CLIConnectionError, CLIJSONDecodeError, ProcessError
from claude_agent_sdk._internal.transport.subprocess_cli import SubprocessCLITransport


_DEBUG_PATH = Path(__file__).parent / "quant_model_sources" / ".research_debug" / "windows_transport.jsonl"


def _debug(event: str, **details: Any) -> None:
    try:
        _DEBUG_PATH.parent.mkdir(parents=True, exist_ok=True)
        with _DEBUG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps({"event": event, **details}) + "\n")
    except OSError:
        pass


class WindowsPopenTransport(SubprocessCLITransport):
    """Run the bundled Claude CLI with Popen instead of asyncio named pipes."""

    def __init__(self, prompt: str, options: Any):
        super().__init__(prompt=prompt, options=options)
        self._popen: Popen[str] | None = None
        self._io_lock = asyncio.Lock()
        self._stderr_lines: list[str] = []
        self._stderr_thread: threading.Thread | None = None

    async def connect(self) -> None:
        if self._popen is not None:
            return
        if self._cli_path is None:
            self._cli_path = await asyncio.to_thread(self._find_cli)
        self._reject_windows_batch_cli(self._cli_path)
        cmd = self._build_command()
        inherited = {key: value for key, value in os.environ.items()
                     if key != "CLAUDECODE"}
        process_env = {
            **inherited,
            "CLAUDE_CODE_ENTRYPOINT": "sdk-py",
            **self._options.env,
            "CLAUDE_AGENT_SDK_VERSION": _version.__version__,
        }
        if self._cwd:
            process_env["PWD"] = self._cwd
        creationflags = getattr(__import__("subprocess"), "CREATE_NO_WINDOW", 0)
        try:
            self._popen = await asyncio.to_thread(
                Popen,
                cmd,
                stdin=PIPE,
                stdout=PIPE,
                stderr=PIPE,
                cwd=self._cwd,
                env=process_env,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
            )
            _debug("connected", pid=self._popen.pid)
            if self._popen.stderr is not None:
                process = self._popen

                def drain_stderr() -> None:
                    assert process.stderr is not None
                    for line in process.stderr:
                        clean = line.rstrip()
                        if clean:
                            self._stderr_lines.append(clean)
                            _debug("stderr")
                            if self._options.stderr:
                                self._options.stderr(clean)

                self._stderr_thread = threading.Thread(
                    target=drain_stderr, name="claude-stderr", daemon=True,
                )
                self._stderr_thread.start()
            self._ready = True
        except Exception as exc:
            raise CLIConnectionError(
                f"Failed to start Claude Code with Windows Popen transport: {exc}"
            ) from exc

    async def write(self, data: str) -> None:
        async with self._io_lock:
            process = self._popen
            if not self._ready or process is None or process.stdin is None:
                raise CLIConnectionError("Windows Popen transport is not writable")
            if process.poll() is not None:
                raise CLIConnectionError(
                    f"Claude Code exited with code {process.returncode}"
                )
            await asyncio.to_thread(process.stdin.write, data)
            await asyncio.to_thread(process.stdin.flush)
            try:
                frame = json.loads(data)
                _debug("write", type=frame.get("type"), subtype=frame.get("subtype"))
            except (TypeError, json.JSONDecodeError):
                _debug("write", type="unparsed")

    def read_messages(self) -> AsyncIterator[dict[str, Any]]:
        return self._read_messages_impl()

    async def _read_messages_impl(self) -> AsyncIterator[dict[str, Any]]:
        process = self._popen
        if process is None or process.stdout is None:
            raise CLIConnectionError("Windows Popen transport is not connected")
        while True:
            line = await asyncio.to_thread(process.stdout.readline)
            if not line:
                break
            if len(line) > self._max_buffer_size:
                raise CLIJSONDecodeError(
                    line[:200],
                    ValueError(f"message length {len(line)}"),
                )
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                raise CLIJSONDecodeError(line, exc) from exc
            if isinstance(message, dict):
                _debug("read", type=message.get("type"), subtype=message.get("subtype"))
                yield message
        returncode = await asyncio.to_thread(process.wait)
        if returncode:
            raise ProcessError(
                f"Command failed with exit code {returncode}",
                exit_code=returncode,
                stderr="\n".join(self._stderr_lines[-20:]),
            )

    async def end_input(self) -> None:
        async with self._io_lock:
            process = self._popen
            if process is not None and process.stdin is not None:
                with suppress(Exception):
                    await asyncio.to_thread(process.stdin.close)

    async def close(self) -> None:
        process = self._popen
        self._ready = False
        if process is None:
            return
        await self.end_input()
        try:
            await asyncio.to_thread(process.wait, 5)
        except TimeoutExpired:
            with suppress(Exception):
                process.terminate()
            try:
                await asyncio.to_thread(process.wait, 5)
            except TimeoutExpired:
                with suppress(Exception):
                    process.kill()
                with suppress(Exception):
                    await asyncio.to_thread(process.wait, 5)
        self._popen = None
        self._stderr_thread = None
        _debug("closed", returncode=process.returncode)

    def is_ready(self) -> bool:
        return bool(
            self._ready and self._popen is not None and self._popen.poll() is None
        )
