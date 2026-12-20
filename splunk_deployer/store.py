"""SQLite storage for projects, runs, results, events and sign-offs."""
from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
from pathlib import Path

from .models import Project, secret_slots
from .vault import Vault

SCHEMA = """
create table if not exists projects(id text primary key, name text, data text, updated real);
create table if not exists runs(id text primary key, project_id text, phase text, status text,
    dry_run int, revision int, hosts text, started real, finished real);
create table if not exists results(run_id text, step text, host_id text, status text, summary text,
    detail text, finished real, primary key(run_id, step, host_id));
create table if not exists events(id integer primary key autoincrement, run_id text, ts real, type text, data text);
create index if not exists events_run on events(run_id, id);
create table if not exists signoffs(project_id text, revision int, host_id text, step text, reason text, ts real,
    primary key(project_id, revision, host_id, step));
create table if not exists known_hosts(project_id text, address text, fingerprint text,
    primary key(project_id, address));
create table if not exists terminals(id text primary key, project_id text, host_id text, address text,
    user text, one_off int, started real, finished real);
"""


class Store:
    def __init__(self, data_dir: Path, vault: Vault):
        self.vault = vault
        self._lock = threading.Lock()
        self._db = sqlite3.connect(data_dir / "deployer.db", check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.executescript(SCHEMA)
            try:  # added after 0.1.0: which warnings a sign-off covers
                self._db.execute("alter table signoffs add column covers text default '[]'")
            except sqlite3.OperationalError:
                pass  # the column is already there
            # A run still marked running belongs to a server process that has gone.
            self._db.execute("update runs set status='interrupted', finished=? where status='running'", (time.time(),))
            self._db.execute("update terminals set finished=? where finished is null", (time.time(),))
            self._db.commit()

    def _exec(self, sql: str, args: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, args)
            self._db.commit()
            return cur

    def _rows(self, sql: str, args: tuple = ()) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self._db.execute(sql, args).fetchall()]

    # ---- projects -------------------------------------------------------
    def list_projects(self) -> list[dict]:
        out = []
        for row in self._rows("select id, data, updated from projects order by updated desc"):
            d = json.loads(row["data"])
            last = self._rows(
                "select phase, status, started from runs where project_id=? order by started desc limit 1", (row["id"],)
            )
            out.append(
                {
                    "id": row["id"],
                    "name": d.get("name", ""),
                    "customer": d.get("customer", ""),
                    "environment": d.get("environment", ""),
                    "splunk_version": d.get("splunk_version", ""),
                    "hosts": len(d.get("hosts", [])),
                    "updated": row["updated"],
                    "last_run": last[0] if last else None,
                }
            )
        return out

    def get_project(self, project_id: str) -> Project | None:
        rows = self._rows("select data from projects where id=?", (project_id,))
        if not rows:
            return None
        d = json.loads(rows[0]["data"])
        for _, holder, key in secret_slots(d):
            holder[key] = self.vault.decrypt(holder.get(key, ""))
        return Project.model_validate(d)

    def save_project(self, incoming: dict) -> Project:
        """Create or update. A blank secret in an update keeps the stored one."""
        existing = self.get_project(incoming.get("id", "")) if incoming.get("id") else None
        if existing:
            # Secrets are matched by name, so a server's own login keeps its stored secrets
            # when the server list is reordered, and loses them when it goes back to the shared login.
            stored = {name: holder.get(key, "") for name, holder, key in secret_slots(existing.model_dump(mode="json"))}
            for name, holder, key in secret_slots(incoming):
                if not holder.get(key):
                    holder[key] = stored.get(name, "")
            incoming["revision"] = existing.revision + 1
        else:
            incoming["id"] = incoming.get("id") or uuid.uuid4().hex[:12]
            incoming["revision"] = 1
        project = Project.model_validate(incoming)
        d = project.model_dump(mode="json")
        for _, holder, key in secret_slots(d):
            holder[key] = self.vault.encrypt(holder.get(key, ""))
        self._exec(
            "insert into projects(id, name, data, updated) values(?,?,?,?) "
            "on conflict(id) do update set name=excluded.name, data=excluded.data, updated=excluded.updated",
            (project.id, project.name, json.dumps(d), time.time()),
        )
        return project

    def delete_project(self, project_id: str) -> None:
        self._exec("delete from projects where id=?", (project_id,))

    @staticmethod
    def public(project: Project) -> dict:
        """Project as sent to the browser: secrets blanked, with flags saying which are set."""
        d = project.model_dump(mode="json")
        d["secrets_set"] = {}
        for name, holder, key in secret_slots(d):
            d["secrets_set"][name] = bool(holder.get(key))
            holder[key] = ""
        return d

    # ---- runs -----------------------------------------------------------
    def create_run(self, project: Project, phase: str, dry_run: bool, host_ids: list[str]) -> str:
        run_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
        self._exec(
            "insert into runs(id, project_id, phase, status, dry_run, revision, hosts, started) values(?,?,?,?,?,?,?,?)",
            (run_id, project.id, phase, "running", int(dry_run), project.revision, json.dumps(host_ids), time.time()),
        )
        return run_id

    def finish_run(self, run_id: str, status: str) -> None:
        self._exec("update runs set status=?, finished=? where id=?", (status, time.time(), run_id))

    def get_run(self, run_id: str) -> dict | None:
        rows = self._rows("select * from runs where id=?", (run_id,))
        if not rows:
            return None
        run = rows[0]
        run["hosts"] = json.loads(run["hosts"] or "[]")
        run["results"] = self.results(run_id)
        return run

    def list_runs(self, project_id: str) -> list[dict]:
        return self._rows("select * from runs where project_id=? order by started desc", (project_id,))

    def put_result(self, run_id: str, step: str, host_id: str, status: str, summary: str, detail: dict) -> None:
        self._exec(
            "insert into results(run_id, step, host_id, status, summary, detail, finished) values(?,?,?,?,?,?,?) "
            "on conflict(run_id, step, host_id) do update set status=excluded.status, summary=excluded.summary, "
            "detail=excluded.detail, finished=excluded.finished",
            (run_id, step, host_id, status, summary, json.dumps(detail), time.time()),
        )

    def results(self, run_id: str) -> list[dict]:
        rows = self._rows("select * from results where run_id=?", (run_id,))
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
        return rows

    def latest_connection_results(self, project: Project) -> dict[tuple[str, str], dict]:
        """Newest real (not dry-run) connection result per host and step for the current revision."""
        rows = self._rows(
            "select r.* from results r join runs u on u.id = r.run_id "
            "where u.project_id=? and u.revision=? and u.dry_run=0 and u.phase='connection' order by r.finished asc",
            (project.id, project.revision),
        )
        latest: dict[tuple[str, str], dict] = {}
        for r in rows:
            r["detail"] = json.loads(r["detail"] or "{}")
            latest[(r["host_id"], r["step"])] = r
        return latest

    # ---- events ---------------------------------------------------------
    def add_event(self, run_id: str, type_: str, data: dict) -> dict:
        ts = time.time()
        cur = self._exec(
            "insert into events(run_id, ts, type, data) values(?,?,?,?)", (run_id, ts, type_, json.dumps(data))
        )
        return {"id": cur.lastrowid, "ts": ts, "type": type_, **data}

    def events(self, run_id: str, after: int = 0) -> list[dict]:
        rows = self._rows("select id, ts, type, data from events where run_id=? and id>? order by id", (run_id, after))
        return [{"id": r["id"], "ts": r["ts"], "type": r["type"], **json.loads(r["data"])} for r in rows]

    # ---- sign-offs and host keys ---------------------------------------
    def sign_off(self, project: Project, host_id: str, step: str, reason: str, covers: list[str]) -> None:
        """Record that the listed warnings on one host and step were accepted."""
        self._exec(
            "insert or replace into signoffs(project_id, revision, host_id, step, reason, ts, covers) values(?,?,?,?,?,?,?)",
            (project.id, project.revision, host_id, step, reason, time.time(), json.dumps(covers)),
        )

    def signoffs(self, project: Project) -> dict[tuple[str, str], dict]:
        rows = self._rows(
            "select * from signoffs where project_id=? and revision=?", (project.id, project.revision)
        )
        for r in rows:
            r["covers"] = json.loads(r.get("covers") or "[]")
        return {(r["host_id"], r["step"]): r for r in rows}

    # ---- terminal sessions ---------------------------------------------
    def add_terminal(self, session_id: str, project_id: str, host_id: str, address: str, user: str, one_off: bool) -> None:
        self._exec(
            "insert into terminals(id, project_id, host_id, address, user, one_off, started) values(?,?,?,?,?,?,?)",
            (session_id, project_id, host_id, address, user, int(one_off), time.time()),
        )

    def finish_terminal(self, session_id: str) -> None:
        self._exec("update terminals set finished=? where id=?", (time.time(), session_id))

    def list_terminals(self, project_id: str) -> list[dict]:
        return self._rows("select * from terminals where project_id=? order by started desc", (project_id,))

    def get_terminal(self, session_id: str) -> dict | None:
        rows = self._rows("select * from terminals where id=?", (session_id,))
        return rows[0] if rows else None

    def known_host(self, project_id: str, address: str) -> str | None:
        rows = self._rows(
            "select fingerprint from known_hosts where project_id=? and address=?", (project_id, address)
        )
        return rows[0]["fingerprint"] if rows else None

    def forget_host(self, project_id: str, address: str) -> bool:
        """Drop the stored SSH host key of one server, so its next connection pins the key it presents then."""
        cur = self._exec("delete from known_hosts where project_id=? and address=?", (project_id, address))
        return cur.rowcount > 0

    def remember_host(self, project_id: str, address: str, fingerprint: str) -> None:
        self._exec(
            "insert or replace into known_hosts(project_id, address, fingerprint) values(?,?,?)",
            (project_id, address, fingerprint),
        )
