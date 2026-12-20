"""SSH transport: runs commands and copies files on one host."""
from __future__ import annotations

import asyncio
import secrets
import shlex
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import asyncssh

from ..models import Credentials, Host


@dataclass
class CmdResult:
    command: str
    exit_code: int
    stdout: str
    stderr: str
    duration: float

    @property
    def ok(self) -> bool:
        return self.exit_code == 0

    @property
    def out(self) -> str:
        return self.stdout.strip()


class TransportError(Exception):
    """A connection-level failure, with a message fit to show the operator."""


class SSHTransport:
    def __init__(self, host: Host, creds: Credentials):
        self.host = host
        self.creds = creds
        self.conn: asyncssh.SSHClientConnection | None = None
        self.fingerprint = ""
        self.sudo_mode = ""  # root | nopasswd | password

    async def tcp_check(self, timeout: float = 6) -> bool:
        try:
            _, writer = await asyncio.wait_for(
                asyncio.open_connection(self.host.address, self.creds.ssh_port), timeout
            )
            writer.close()
            return True
        except (OSError, asyncio.TimeoutError):
            return False

    def _load_key(self) -> asyncssh.SSHKey:
        """Read the private key from this machine, turning each way it can fail into a clear message."""
        c = self.creds
        path = Path(c.key_path).expanduser()
        if not path.is_file():
            raise TransportError(f"The private key file {c.key_path} does not exist on the machine running this tool.")
        try:
            return asyncssh.read_private_key(str(path), c.key_passphrase or None)
        except asyncssh.KeyEncryptionError as e:
            if "bcrypt" in str(e).lower():
                raise TransportError("This key is protected by a passphrase, and reading it needs the 'bcrypt' package. "
                                     "Install it with: pip install bcrypt")
            if c.key_passphrase:
                raise TransportError(f"The passphrase for the private key {c.key_path} is wrong.")
            raise TransportError(f"The private key {c.key_path} is protected by a passphrase. Enter it in the credentials.")
        except (asyncssh.KeyImportError, OSError, ValueError) as e:
            raise TransportError(f"The file {c.key_path} could not be read as an SSH private key: {e}")

    async def connect(self) -> None:
        if self.conn:
            return
        c = self.creds
        opts: dict = dict(
            host=self.host.address,
            port=c.ssh_port,
            username=c.ssh_user,
            known_hosts=None,  # host keys are pinned by the orchestrator on first contact
            connect_timeout=20,
            keepalive_interval=30,
            agent_path=None,
        )
        if c.auth == "key":
            opts["client_keys"] = [self._load_key()]
        else:
            opts["password"] = c.password
            opts["client_keys"] = None
        try:
            self.conn = await asyncssh.connect(**opts)
        except asyncssh.PermissionDenied:
            how = "key" if c.auth == "key" else "password"
            raise TransportError(f"SSH login was rejected for user '{c.ssh_user}'. Check the user name and {how}.")
        except (asyncssh.Error, OSError, asyncio.TimeoutError) as e:
            raise TransportError(f"Could not open an SSH session to {self.host.address}:{c.ssh_port}: {e}")
        self.fingerprint = self.conn.get_server_host_key().get_fingerprint()

    async def detect_sudo(self) -> str:
        """Work out how this user becomes root. Raises if it cannot."""
        if self.sudo_mode:
            return self.sudo_mode
        if self.creds.ssh_user == "root":
            self.sudo_mode = "root"
            return self.sudo_mode
        r = await self._raw("sudo -n true", None, 30)
        if r.ok:
            self.sudo_mode = "nopasswd"
            return self.sudo_mode
        password = self.creds.sudo_password or self.creds.password
        if password:
            r = await self._raw("sudo -S -p '' true", password + "\n", 30)
            if r.ok:
                self.sudo_mode = "password"
                return self.sudo_mode
        raise TransportError(
            f"User '{self.creds.ssh_user}' cannot use sudo on {self.host.address}. "
            "Add the user to sudoers or supply the sudo password."
        )

    def _wrap(self, cmd: str, sudo: bool, as_user: str | None) -> tuple[str, str | None]:
        if as_user:
            cmd = f"runuser -s /bin/sh -l {as_user} -c {shlex.quote(cmd)}"
            sudo = True
        if not sudo or self.sudo_mode == "root":
            return cmd, None
        if self.sudo_mode == "password":
            password = self.creds.sudo_password or self.creds.password
            return f"sudo -S -p '' sh -c {shlex.quote(cmd)}", password + "\n"
        return f"sudo -n sh -c {shlex.quote(cmd)}", None

    async def _raw(self, full: str, stdin: str | None, timeout: float) -> CmdResult:
        assert self.conn, "not connected"
        start = time.monotonic()
        try:
            r = await asyncio.wait_for(self.conn.run(full, input=stdin, check=False), timeout)
            code = r.exit_status if r.exit_status is not None else -1
            out, err = str(r.stdout or ""), str(r.stderr or "")
        except asyncio.TimeoutError:
            code, out, err = 124, "", f"Timed out after {int(timeout)}s"
        except (asyncssh.Error, OSError) as e:
            code, out, err = 255, "", f"SSH error: {e}"
        return CmdResult(full, code, out, err, time.monotonic() - start)

    async def run(
        self, cmd: str, *, tag: str = "", sudo: bool = False, as_user: str | None = None,
        timeout: float = 300,
    ) -> CmdResult:
        if (sudo or as_user) and not self.sudo_mode:
            await self.detect_sudo()
        full, stdin = self._wrap(cmd, sudo, as_user)
        result = await self._raw(full, stdin, timeout)
        result.command = cmd
        return result

    async def put(self, local: Path, remote: str, progress: Callable[[int, int], None]) -> None:
        assert self.conn, "not connected"
        async with self.conn.start_sftp_client() as sftp:
            await sftp.put(
                str(local), remote, progress_handler=lambda _s, _d, done, total: progress(done, total)
            )

    async def write_file(self, remote: str, content: str, *, owner: str | None = None, mode: str = "644") -> CmdResult:
        """Write a file as root (or as owner) by way of a private temp file."""
        assert self.conn, "not connected"
        tmp = f"/tmp/.sd-{secrets.token_hex(8)}"
        async with self.conn.start_sftp_client() as sftp:
            async with sftp.open(tmp, "w", attrs=asyncssh.SFTPAttrs(permissions=0o600)) as f:
                await f.write(content)
        own = f"-o {owner} -g {owner} " if owner else ""
        q = shlex.quote
        return await self.run(f"install -m {mode} {own}{q(tmp)} {q(remote)}; rc=$?; rm -f {q(tmp)}; exit $rc", sudo=True)

    async def close(self) -> None:
        if self.conn:
            self.conn.close()
            self.conn = None
