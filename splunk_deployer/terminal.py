"""Interactive SSH terminal in the browser, for troubleshooting a server from the portal.

The browser first asks for a ticket (an ordinary JSON request), then opens a WebSocket
with it. The ticket is good for one connection and for half a minute, so a WebSocket
opened by some other web page has nothing to present.

Every session is recorded: who logged in to which server and when, and what the
server printed. Keystrokes are not recorded, because they can be passwords.
"""
from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

import asyncssh
from fastapi import WebSocket, WebSocketDisconnect

from .engine.transport import SSHTransport, TransportError
from .models import Credentials, Host, Project
from .store import Store
from .vault import Masker

TICKET_SECONDS = 30
MAX_SESSIONS = 8
# Escape sequences (colours, cursor moves, window titles) are dropped from the saved transcript.
ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


@dataclass
class Ticket:
    project: Project
    host: Host
    creds: Credentials
    one_off: bool          # the login was typed for this session and is not the stored one
    cols: int
    rows: int
    expires: float


class Transcript:
    """Writes what the server printed, as plain text, with known secrets masked."""

    def __init__(self, path: Path, masker: Masker, header: str):
        self.file = path.open("w", encoding="utf-8")
        self.masker = masker
        self.pending = ""
        self.file.write(header)

    def feed(self, data: bytes) -> None:
        self.pending += data.decode("utf-8", errors="replace")
        # Whole lines only, so a secret is not split across two writes and missed by the masker.
        done, sep, rest = self.pending.rpartition("\n")
        if sep:
            self.pending = rest
            self.file.write(self.masker(ANSI.sub("", done.replace("\r", ""))) + "\n")
            self.file.flush()

    def close(self, footer: str) -> None:
        if self.pending:
            self.file.write(self.masker(ANSI.sub("", self.pending.replace("\r", ""))) + "\n")
        self.file.write(footer)
        self.file.close()


class TerminalManager:
    def __init__(self, store: Store, data_dir: Path):
        self.store = store
        self.dir = data_dir / "terminals"
        self.dir.mkdir(parents=True, exist_ok=True)
        self.tickets: dict[str, Ticket] = {}
        self.active = 0

    def issue(self, project: Project, host: Host, cols: int, rows: int, login: dict | None) -> str:
        """Make a one-time ticket. login, if given, is a user name and password typed for this session only."""
        creds, one_off = project.creds_for(host), False
        if login and str(login.get("ssh_user", "")).strip():
            creds = Credentials(
                ssh_user=str(login["ssh_user"]).strip(), ssh_port=int(login.get("ssh_port") or creds.ssh_port),
                auth="password", password=str(login.get("password", "")),
            )
            one_off = True
        now = time.time()
        self.tickets = {k: t for k, t in self.tickets.items() if t.expires > now}
        token = secrets.token_urlsafe(32)
        self.tickets[token] = Ticket(project, host, creds, one_off, max(20, min(cols, 400)), max(5, min(rows, 200)), now + TICKET_SECONDS)
        return token

    def redeem(self, token: str) -> Ticket | None:
        ticket = self.tickets.pop(token, None)
        return ticket if ticket and ticket.expires > time.time() else None

    def log_path(self, session_id: str) -> Path:
        return self.dir / f"{session_id}.log"

    async def serve(self, ws: WebSocket, t: Ticket) -> None:
        """Run one terminal session over an accepted WebSocket."""
        async def status(state: str, message: str = "", **more) -> None:
            await ws.send_text(json.dumps({"type": "status", "state": state, "message": message, **more}))

        if self.active >= MAX_SESSIONS:
            await status("error", f"{MAX_SESSIONS} terminal sessions are already open. Close one first.")
            return
        project, host, creds = t.project, t.host, t.creds
        transport = SSHTransport(host, creds)
        await status("connecting", f"Connecting to {host.address} as {creds.ssh_user}")
        try:
            await transport.connect()
        except TransportError as e:
            # can_retry tells the page to offer a login form for this session.
            await status("error", str(e), can_retry=True)
            return
        known = self.store.known_host(project.id, host.address)
        if known is None:
            self.store.remember_host(project.id, host.address, transport.fingerprint)
        elif known != transport.fingerprint:
            await transport.close()
            await status("error", f"The SSH host key of {host.address} changed since the first connection "
                                  f"(was {known}, now {transport.fingerprint}). Not connecting.")
            return

        session_id = time.strftime("%Y%m%d-%H%M%S-") + secrets.token_hex(3)
        started = time.time()
        self.store.add_terminal(session_id, project.id, host.id, host.address, creds.ssh_user, t.one_off)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(started))
        transcript = Transcript(
            self.log_path(session_id), Masker(project.secrets() + [creds.password]),
            f"# Terminal session {session_id}\n# Server: {host.label} ({host.address})\n# Login: {creds.ssh_user}"
            f"{' (typed for this session, not the stored login)' if t.one_off else ''}\n# Started: {stamp}\n"
            "# Output only. Keystrokes are not recorded.\n\n",
        )
        self.active += 1
        process = None
        try:
            process = await transport.conn.create_process(
                term_type="xterm-256color", term_size=(t.cols, t.rows), encoding=None
            )
            await status("ready", f"Connected to {host.label} as {creds.ssh_user}", session=session_id)

            async def to_browser() -> None:
                while True:
                    data = await process.stdout.read(8192)
                    if not data:
                        return
                    transcript.feed(data)
                    await ws.send_bytes(data)

            async def from_browser() -> None:
                while True:
                    msg = json.loads(await ws.receive_text())
                    if msg.get("t") == "i":
                        process.stdin.write(str(msg.get("d", "")).encode())
                    elif msg.get("t") == "r":
                        process.change_terminal_size(max(20, min(int(msg["c"]), 400)), max(5, min(int(msg["r"]), 200)))

            tasks = [asyncio.create_task(to_browser()), asyncio.create_task(from_browser())]
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            ended_by_server = tasks[0] in done
            for task in done:
                error = task.exception()
                if error and not isinstance(error, (WebSocketDisconnect, RuntimeError, asyncssh.Error, OSError)):
                    raise error
            if ended_by_server:
                try:
                    await status("closed", "The session ended on the server.")
                except (WebSocketDisconnect, RuntimeError):
                    pass
        except (asyncssh.Error, OSError) as e:
            try:
                await status("error", f"The session failed: {e}")
            except (WebSocketDisconnect, RuntimeError):
                pass
        finally:
            self.active -= 1
            if process:
                process.close()
            await transport.close()
            ended = time.time()
            transcript.close(f"\n# Ended: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ended))} "
                             f"({int(ended - started)}s)\n")
            self.store.finish_terminal(session_id)
