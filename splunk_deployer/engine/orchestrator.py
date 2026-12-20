"""Runs steps in order across hosts, records every result and emits live events."""
from __future__ import annotations

import asyncio
import hashlib
import json
import shlex
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Awaitable, Callable

from ..models import Host, Project
from ..store import Store
from ..vault import Masker
from .transport import CmdResult, SSHTransport, TransportError

# Worst status wins when a host has several parts in one step.
RANK = {"skipped": 0, "ok": 1, "changed": 2, "warn": 3, "blocked": 4, "fail": 5}
GOOD = ("ok", "changed", "skipped")
MAX_PARALLEL = 8
MAX_OUTPUT = 8000


@dataclass
class StepResult:
    status: str
    summary: str
    checks: list[dict] = field(default_factory=list)


class StepFail(Exception):
    def __init__(self, summary: str, checks: list[dict] | None = None):
        super().__init__(summary)
        self.summary = summary
        self.checks = checks or []


def ok(summary: str, checks: list[dict] | None = None) -> StepResult:
    return StepResult("ok", summary, checks or [])


def changed(summary: str) -> StepResult:
    return StepResult("changed", summary)


def skipped(summary: str) -> StepResult:
    return StepResult("skipped", summary)


def warn(summary: str, checks: list[dict] | None = None) -> StepResult:
    return StepResult("warn", summary, checks or [])


@dataclass
class Stage:
    name: str
    hosts: list[Host]
    fn: Callable[["HostCtx"], Awaitable[StepResult]]


@dataclass
class Step:
    id: str
    number: int
    title: str
    stages: Callable[[Project], list[Stage]]
    ordered: bool = False   # a failed stage blocks the stages after it
    connects: bool = False  # the step opens the SSH session itself


@dataclass
class RunState:
    run_id: str
    project: Project
    phase: str
    dry_run: bool
    run_dir: Path
    masker: Masker
    transports: dict[str, SSHTransport] = field(default_factory=dict)
    cache: dict = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)


class HostCtx:
    """What a step sees: one host, with helpers that log everything they do."""

    def __init__(self, manager: "RunManager", rs: RunState, step: Step, host: Host):
        self.manager, self.rs, self.step, self.host = manager, rs, step, host
        self.project = rs.project
        self.dry_run = rs.dry_run
        self.transport = manager.transport_for(rs, host)
        self.home = rs.project.splunk_home
        self.user = rs.project.splunk_user

    def log(self, line: str) -> None:
        self.manager.log(self.rs, self.step, self.host, line)

    async def connect(self) -> None:
        """Open the SSH session and pin the host key on first contact."""
        t = self.transport
        try:
            await t.connect()
        except TransportError as e:
            raise StepFail(str(e))
        store, pid, addr = self.manager.store, self.project.id, self.host.address
        known = store.known_host(pid, addr)
        if known is None:
            store.remember_host(pid, addr, t.fingerprint)
        elif known != t.fingerprint:
            raise StepFail(
                f"The SSH host key of {addr} changed since the first connection "
                f"(was {known}, now {t.fingerprint}). Confirm the server was rebuilt before continuing."
            )

    async def sh(
        self, cmd: str, *, tag: str = "", sudo: bool = False, as_user: str | None = None,
        mutate: bool = False, timeout: float = 300,
    ) -> CmdResult:
        """Run a command. With mutate=True it is only printed during a dry run.

        tag is a short name for the command. The SSH transport ignores it; a test double
        can use it to tell commands apart without parsing shell text.
        """
        who = f"[{as_user}] " if as_user else ("[root] " if sudo else "")
        shown = self.rs.masker(who + cmd)
        if mutate and self.dry_run:
            self.manager.emit(self.rs, "cmd", step=self.step.id, host=self.host.id, command="(dry run) " + shown)
            self.manager.transcript(self.rs, self.host, self.step, f"(dry run, not executed) $ {shown}")
            return CmdResult(cmd, 0, "", "", 0)
        self.manager.emit(self.rs, "cmd", step=self.step.id, host=self.host.id, command=shown)
        try:
            r = await self.transport.run(cmd, tag=tag, sudo=sudo, as_user=as_user, timeout=timeout)
        except TransportError as e:
            raise StepFail(str(e))
        out, err = self.rs.masker(r.stdout), self.rs.masker(r.stderr)
        self.manager.emit(
            self.rs, "out", step=self.step.id, host=self.host.id, exit=r.exit_code,
            duration=round(r.duration, 2), stdout=out[-MAX_OUTPUT:], stderr=err[-MAX_OUTPUT:],
        )
        body = "".join(x if x.endswith("\n") else x + "\n" for x in (out, err) if x)
        self.manager.transcript(self.rs, self.host, self.step, f"$ {shown}\n{body}[exit {r.exit_code} in {r.duration:.1f}s]")
        return r

    async def must(self, cmd: str, what: str, **kw) -> CmdResult:
        """Run a command that has to succeed; fail the step with a clear message if not."""
        r = await self.sh(cmd, **kw)
        if not r.ok:
            detail = self.rs.masker((r.stderr or r.stdout).strip().splitlines()[-1] if (r.stderr or r.stdout).strip() else "")
            raise StepFail(f"{what} failed (exit {r.exit_code}){': ' + detail if detail else ''}")
        return r

    async def splunk(self, args: str, *, auth: bool = False, check: str | None = None, **kw) -> CmdResult:
        """Run the Splunk CLI as the Splunk user."""
        cmd = f"{self.home}/bin/splunk {args}"
        if auth:
            cmd += " -auth " + shlex.quote(f"{self.project.admin_user}:{self.project.admin_password}")
        if check:
            return await self.must(cmd, check, as_user=self.user, **kw)
        return await self.sh(cmd, as_user=self.user, **kw)

    async def write_file(self, remote: str, content: str, *, owner: str | None = None, mode: str = "644") -> None:
        shown = f"[root] write {remote} ({len(content)} bytes, mode {mode})"
        if self.dry_run:
            self.manager.emit(self.rs, "cmd", step=self.step.id, host=self.host.id, command="(dry run) " + shown)
            return
        self.manager.emit(self.rs, "cmd", step=self.step.id, host=self.host.id, command=shown)
        r = await self.transport.write_file(remote, content, owner=owner, mode=mode)
        self.manager.transcript(self.rs, self.host, self.step, f"$ {shown}\n[exit {r.exit_code}]")
        if not r.ok:
            raise StepFail(f"Could not write {remote}: {self.rs.masker(r.stderr.strip())}")

    async def put(self, local: Path, remote: str) -> None:
        last = {"pct": -1}

        def progress(done: int, total: int) -> None:
            pct = int(done * 100 / total) if total else 100
            if pct >= last["pct"] + 5 or pct == 100 and last["pct"] != 100:
                last["pct"] = pct
                self.manager.emit(self.rs, "progress", step=self.step.id, host=self.host.id, pct=pct)

        self.manager.emit(self.rs, "cmd", step=self.step.id, host=self.host.id, command=f"sftp put {local.name} -> {remote}")
        start = time.monotonic()
        try:
            await self.transport.put(local, remote, progress)
        except Exception as e:  # asyncssh raises several SFTP error types
            raise StepFail(f"Copy to {remote} failed: {e}")
        self.manager.transcript(
            self.rs, self.host, self.step, f"$ sftp put {local} -> {remote}\n[done in {time.monotonic() - start:.1f}s]"
        )


class RunManager:
    def __init__(self, store: Store, data_dir: Path, transport_factory: Callable[[Project, Host], SSHTransport] | None = None):
        self.store = store
        # How a run reaches a server. Always SSH in the product; tests may pass another factory.
        self.transport_factory = transport_factory or (lambda project, host: SSHTransport(host, project.creds_for(host)))
        self.runs_dir = data_dir / "runs"
        self.runs_dir.mkdir(parents=True, exist_ok=True)
        self.tasks: dict[str, asyncio.Task] = {}
        self.subscribers: dict[str, set[asyncio.Queue]] = {}

    # ---- events and logs ------------------------------------------------
    def emit(self, rs: RunState, type_: str, **data) -> None:
        event = self.store.add_event(rs.run_id, type_, data)
        with (rs.run_dir / "events.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(event) + "\n")
        for q in self.subscribers.get(rs.run_id, ()):
            q.put_nowait(event)

    def log(self, rs: RunState, step: Step, host: Host, line: str) -> None:
        line = rs.masker(line)
        self.emit(rs, "log", step=step.id, host=host.id, line=line)
        self.transcript(rs, host, step, line)

    def transcript(self, rs: RunState, host: Host, step: Step, text: str) -> None:
        safe = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in host.address)
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        with (rs.run_dir / f"{safe}.log").open("a", encoding="utf-8") as f:
            f.write(f"{stamp} [{step.number} {step.id}] {text}\n")

    def subscribe(self, run_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subscribers.setdefault(run_id, set()).add(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        self.subscribers.get(run_id, set()).discard(q)

    # ---- run control ----------------------------------------------------
    def transport_for(self, rs: RunState, host: Host):
        if host.id not in rs.transports:
            rs.transports[host.id] = self.transport_factory(rs.project, host)
        return rs.transports[host.id]

    def active_run(self, project_id: str) -> str | None:
        for run_id, task in self.tasks.items():
            if not task.done() and task.get_name() == project_id:
                return run_id
        return None

    def start(self, project: Project, phase: str, dry_run: bool, host_ids: list[str] | None) -> str:
        from ..steps import PHASES  # late import: steps import this module

        ids = host_ids or [h.id for h in project.hosts]
        run_id = self.store.create_run(project, phase, dry_run, ids)
        run_dir = self.runs_dir / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        rs = RunState(run_id, project, phase, dry_run, run_dir, Masker(project.secrets()))
        self.tasks[run_id] = asyncio.create_task(self._execute(rs, PHASES[phase], set(ids)), name=project.id)
        return run_id

    def cancel(self, run_id: str) -> bool:
        task = self.tasks.get(run_id)
        if task and not task.done():
            task.cancel()
            return True
        return False

    async def _execute(self, rs: RunState, steps: list[Step], host_ids: set[str]) -> None:
        project = rs.project
        blocked: dict[str, str] = {}
        agg: dict[tuple[str, str], dict] = {}
        sem = asyncio.Semaphore(MAX_PARALLEL)
        status = "failed"
        self.emit(rs, "run_started", phase=rs.phase, dry_run=rs.dry_run, steps=[s.id for s in steps])
        try:
            for step in steps:
                self.emit(rs, "step_started", step=step.id)
                broken = ""
                for stage in step.stages(project):
                    targets = [h for h in stage.hosts if h.id in host_ids]
                    if not targets:
                        continue

                    async def one(h: Host, stage=stage, broken=broken) -> tuple[Host, StepResult]:
                        if h.id in blocked:
                            return h, StepResult("blocked", blocked[h.id])
                        if broken:
                            return h, StepResult("blocked", f"Not run: '{broken}' did not complete")
                        async with sem:
                            return h, await self._run_host(rs, step, stage, h)

                    pairs = await asyncio.gather(*(one(h) for h in targets))
                    for h, res in pairs:
                        self._record(rs, agg, step, stage, h, res)
                        if res.status == "fail":
                            blocked.setdefault(h.id, f"Not run: step {step.number} ({step.title}) failed on this host")
                    if step.ordered and not broken and any(r.status in ("fail", "blocked") for _, r in pairs):
                        broken = stage.name
                self.emit(rs, "step_finished", step=step.id)
            statuses = {e["status"] for e in agg.values()}
            status = "failed" if statuses & {"fail", "blocked"} else "warning" if "warn" in statuses else "passed"
        except asyncio.CancelledError:
            status = "cancelled"
        except Exception:
            self.emit(rs, "log", step="", host="", line="Run stopped by an internal error:\n" + traceback.format_exc())
        finally:
            for t in rs.transports.values():
                try:
                    await t.close()
                except Exception:
                    pass
            self.store.finish_run(rs.run_id, status)
            self.emit(rs, "run_finished", status=status)

    async def _run_host(self, rs: RunState, step: Step, stage: Stage, host: Host) -> StepResult:
        ctx = HostCtx(self, rs, step, host)
        self.emit(rs, "host_status", step=step.id, host=host.id, status="running", summary=stage.name)
        try:
            if not step.connects:
                await ctx.connect()
            return await stage.fn(ctx)
        except StepFail as e:
            return StepResult("fail", e.summary, e.checks)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            ctx.log(traceback.format_exc())
            return StepResult("fail", f"Unexpected error: {e}")

    def _record(self, rs: RunState, agg: dict, step: Step, stage: Stage, host: Host, res: StepResult) -> None:
        entry = agg.setdefault((step.id, host.id), {"status": "skipped", "parts": [], "checks": []})
        entry["parts"].append({"stage": stage.name, "status": res.status, "summary": res.summary})
        entry["checks"].extend(res.checks)
        if RANK[res.status] >= RANK[entry["status"]]:
            entry["status"] = res.status
        parts = entry["parts"]
        summary = parts[0]["summary"] if len(parts) == 1 else "; ".join(f"{p['stage']}: {p['summary']}" for p in parts)
        summary = rs.masker(summary)
        detail = {"parts": parts, "checks": entry["checks"]}
        self.store.put_result(rs.run_id, step.id, host.id, entry["status"], summary, detail)
        self.emit(rs, "host_status", step=step.id, host=host.id, status=entry["status"], summary=summary, detail=detail)
        self.transcript(rs, host, step, f"== {stage.name}: {res.status.upper()} - {rs.masker(res.summary)}")


async def local_sha256(rs: RunState, path: Path, algo: str = "sha256") -> str:
    """Checksum of a local file, computed once per run."""
    key = (algo, str(path))
    async with rs.lock:
        if key not in rs.cache:

            def digest() -> str:
                h = hashlib.new(algo)
                with path.open("rb") as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        h.update(chunk)
                return h.hexdigest()

            rs.cache[key] = await asyncio.to_thread(digest)
        return rs.cache[key]
