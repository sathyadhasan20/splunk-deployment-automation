"""FastAPI application: REST API, live event stream and the web front end."""
from __future__ import annotations

import asyncio
import io
import ipaddress
import json
import os
import zipfile
from pathlib import Path

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__, report, topology
from .engine.orchestrator import GOOD, RunManager
from .models import ROLE_LABELS, Project, Role
from .steps import CONNECTION_STEPS, PHASES, STEPS
from .store import Store
from .terminal import TerminalManager
from .vault import Vault

WEB = Path(__file__).parent / "web"


def host_name(header: str) -> str:
    """The host part of a Host header or URL authority, without the port."""
    header = header.strip().lower()
    if header.startswith("["):  # IPv6 literal
        return header[1:].split("]")[0]
    return header.rsplit(":", 1)[0] if ":" in header else header


def host_allowed(header: str) -> bool:
    """Is this Host header one the tool answers to?

    The tool has no login, so it must not answer a web page that reaches it through a
    DNS name the page's owner controls. An IP address cannot be re-pointed that way,
    so any IP is accepted; names must be localhost or listed in SPLUNK_DEPLOYER_ALLOWED_HOSTS.
    """
    name = host_name(header)
    try:
        ipaddress.ip_address(name)
        return True
    except ValueError:
        pass
    extra = {h.strip().lower() for h in os.environ.get("SPLUNK_DEPLOYER_ALLOWED_HOSTS", "").split(",") if h.strip()}
    return name == "localhost" or name in extra


class HostGuard:
    """Refuses requests whose Host is not allowed, and sockets or changes that come from another site's page."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            return await self.app(scope, receive, send)
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
        host, origin = headers.get("host", ""), headers.get("origin", "")
        reason = ""
        if not host_allowed(host):
            reason = (f"'{host_name(host)}' is not an address this tool answers to. Use the machine's IP address, "
                      "or start the tool with --allow-host <name>.")
        elif origin and origin.split("://", 1)[-1].lower() != host.lower():
            # A page from another site may not open a socket here or change anything. Plain reads are
            # left alone: the browser does not let that page see the answer.
            if scope["type"] == "websocket":
                reason = "This connection was opened by a page from another site."
            elif scope.get("method", "GET") not in ("GET", "HEAD", "OPTIONS"):
                reason = "This request came from a page on another site."
        if not reason:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            await receive()
            return await send({"type": "websocket.close", "code": 1008, "reason": reason[:120]})
        body = json.dumps({"detail": reason}).encode()
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


def default_data_dir() -> Path:
    """Where projects, logs and the encryption key live: SPLUNK_DEPLOYER_DATA, or .splunk-deployer in the home folder."""
    return Path(os.environ.get("SPLUNK_DEPLOYER_DATA") or Path.home() / ".splunk-deployer")


def create_app(data_dir: Path | None = None, transport_factory=None) -> FastAPI:
    """Build the application. transport_factory is for tests; the product always uses SSH."""
    data_dir = Path(data_dir or default_data_dir()).resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    vault = Vault(data_dir)
    store = Store(data_dir, vault)
    manager = RunManager(store, data_dir, transport_factory)
    terminals = TerminalManager(store, data_dir)
    app = FastAPI(title="Splunk Deployer", version=__version__)
    app.add_middleware(HostGuard)
    app.state.store, app.state.manager = store, manager

    def project_or_404(project_id: str) -> Project:
        project = store.get_project(project_id)
        if not project:
            raise HTTPException(404, "Project not found")
        return project

    def warned(result: dict) -> list[str]:
        """What a warning result warns about: the ids of its warned checks, or its summary."""
        ids = sorted(c["id"] for c in result["detail"].get("checks", []) if c.get("status") == "warn")
        return ids or [result["summary"]]

    def gate(project: Project) -> dict:
        """Deployment may start only when every host passed the connection phase or was signed off."""
        latest = store.latest_connection_results(project)
        signed = store.signoffs(project)
        hosts = []
        for h in project.hosts:
            steps = {}
            for step in CONNECTION_STEPS:
                r = latest.get((h.id, step))
                accepted = signed.get((h.id, step))
                if not r:
                    state = "not_run"
                elif r["status"] in GOOD:
                    state = "ok"
                elif r["status"] == "warn":
                    # A sign-off covers only the warnings shown when it was given. A new warning needs a new one.
                    state = "signed" if accepted and set(warned(r)) <= set(accepted["covers"]) else "needs_signoff"
                else:
                    state = "failed"
                steps[step] = {
                    "state": state,
                    "summary": r["summary"] if r else "",
                    "reason": accepted["reason"] if accepted and state == "signed" else "",
                }
            states = {s["state"] for s in steps.values()}
            overall = next((s for s in ("failed", "not_run", "needs_signoff") if s in states), "ready")
            hosts.append({"host_id": h.id, "state": overall, "steps": steps})
        return {"open": bool(hosts) and all(h["state"] == "ready" for h in hosts), "hosts": hosts}

    # ---- meta -----------------------------------------------------------
    @app.get("/api/meta")
    def meta() -> dict:
        return {
            "version": __version__,
            "vault": vault.mode,
            "roles": [{"id": r.value, "label": ROLE_LABELS[r]} for r in Role],
            "profiles": {
                name: {r.value: t.model_dump() for r, t in table.items()} for name, table in topology.PROFILES.items()
            },
            "steps": [
                {"id": s.id, "number": s.number, "title": s.title, "phase": "connection" if s in PHASES["connection"] else "deployment"}
                for s in STEPS
            ],
        }

    # ---- projects -------------------------------------------------------
    @app.get("/api/projects")
    def list_projects() -> list[dict]:
        return store.list_projects()

    @app.post("/api/projects")
    def save_project(body: dict = Body(...)) -> dict:
        body.pop("secrets_set", None)
        try:
            return store.public(store.save_project(body))
        except ValueError as e:
            raise HTTPException(422, str(e))

    @app.get("/api/projects/{project_id}")
    def get_project(project_id: str) -> dict:
        return store.public(project_or_404(project_id))

    @app.delete("/api/projects/{project_id}")
    def delete_project(project_id: str) -> dict:
        if manager.active_run(project_id):
            raise HTTPException(409, "A run is in progress for this project. Cancel it first.")
        store.delete_project(project_id)
        return {"deleted": True}

    @app.get("/api/projects/{project_id}/review")
    def review(project_id: str) -> dict:
        project = project_or_404(project_id)
        return {
            "issues": topology.validate(project),
            "plan": topology.plan(project),
            "paths": [
                {"from": s.label, "to": d.label, "port": port, "purpose": why}
                for s, d, port, why in topology.port_matrix(project)
            ],
            "requirements": {h.id: topology.required(project, h).model_dump() for h in project.hosts},
        }

    @app.get("/api/projects/{project_id}/gate")
    def get_gate(project_id: str) -> dict:
        return gate(project_or_404(project_id))

    @app.post("/api/projects/{project_id}/signoff")
    def sign_off(project_id: str, body: dict = Body(...)) -> dict:
        project = project_or_404(project_id)
        reason = str(body.get("reason", "")).strip()
        if len(reason) < 5:
            raise HTTPException(422, "Give a reason for accepting this warning (at least 5 characters).")
        result = store.latest_connection_results(project).get((body.get("host_id"), body.get("step")))
        if not result or result["status"] != "warn":
            raise HTTPException(400, "There is no warning to sign off for this server and step.")
        store.sign_off(project, result["host_id"], result["step"], reason, warned(result))
        return gate(project)

    # ---- runs -----------------------------------------------------------
    @app.post("/api/projects/{project_id}/runs")
    async def start_run(project_id: str, body: dict = Body(...)) -> dict:
        project = project_or_404(project_id)
        phase, dry_run = body.get("phase"), bool(body.get("dry_run"))
        if phase not in PHASES:
            raise HTTPException(422, "phase must be 'connection' or 'deployment'")
        errors = [i["message"] for i in topology.validate(project) if i["level"] == "error"]
        if errors:
            raise HTTPException(400, "Fix the setup first: " + " ".join(errors))
        if manager.active_run(project_id):
            raise HTTPException(409, "A run is already in progress for this project.")
        host_ids = None
        if phase == "connection" and body.get("only_failed"):
            host_ids = [h["host_id"] for h in gate(project)["hosts"] if h["state"] in ("failed", "not_run")]
            if not host_ids:
                raise HTTPException(400, "No failed hosts to re-run.")
        if phase == "deployment" and not dry_run:
            if not gate(project)["open"]:
                raise HTTPException(400, "Every host must pass the connection phase, or be signed off, before deployment.")
            if not body.get("confirm"):
                raise HTTPException(400, "Deployment needs an explicit confirmation.")
        return {"run_id": manager.start(project, phase, dry_run, host_ids)}

    @app.get("/api/projects/{project_id}/runs")
    def list_runs(project_id: str) -> list[dict]:
        return store.list_runs(project_id)

    def run_or_404(run_id: str) -> dict:
        run = store.get_run(run_id)
        if not run:
            raise HTTPException(404, "Run not found")
        return run

    @app.get("/api/runs/{run_id}")
    def get_run(run_id: str) -> dict:
        return run_or_404(run_id)

    @app.get("/api/runs/{run_id}/events")
    def get_events(run_id: str, after: int = 0) -> list[dict]:
        return store.events(run_id, after)

    @app.post("/api/runs/{run_id}/cancel")
    def cancel_run(run_id: str) -> dict:
        return {"cancelled": manager.cancel(run_id)}

    @app.websocket("/ws/runs/{run_id}")
    async def run_stream(ws: WebSocket, run_id: str, after: int = 0) -> None:
        await ws.accept()
        queue = manager.subscribe(run_id)
        try:
            last = after
            for event in store.events(run_id, after):
                await ws.send_json(event)
                last = event["id"]
            run = store.get_run(run_id)
            if run and run["status"] != "running" and queue.empty():
                await ws.close()
                return
            while True:
                event = await queue.get()
                if event["id"] <= last:
                    continue
                await ws.send_json(event)
                last = event["id"]
                if event["type"] == "run_finished":
                    await ws.close()
                    return
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            manager.unsubscribe(run_id, queue)

    @app.get("/api/runs/{run_id}/bundle")
    def bundle(run_id: str) -> Response:
        """Zip of everything needed to debug a run. Secrets are not included."""
        run = run_or_404(run_id)
        project = store.get_project(run["project_id"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("run.json", json.dumps(run, indent=2))
            if project:
                z.writestr("project.json", json.dumps(store.public(project), indent=2))
            run_dir = manager.runs_dir / run_id
            if run_dir.is_dir():
                for f in sorted(run_dir.iterdir()):
                    z.write(f, f"logs/{f.name}")
        headers = {"Content-Disposition": f'attachment; filename="splunk-deployer-{run_id}.zip"'}
        return Response(buf.getvalue(), media_type="application/zip", headers=headers)

    def report_data(run_id: str) -> dict:
        run = run_or_404(run_id)
        project = store.get_project(run["project_id"])
        # Sign-offs and server facts belong to one setup revision; an older run does not borrow newer ones.
        current = bool(project) and run["revision"] == project.revision
        return report.build(
            run, project, store.events(run_id),
            store.signoffs(project) if current else {}, store.latest_connection_results(project) if current else {},
        )

    @app.get("/api/runs/{run_id}/report", response_class=HTMLResponse)
    def report_page(run_id: str) -> str:
        return report.render_html(report_data(run_id))

    @app.get("/api/runs/{run_id}/report.json")
    def report_json(run_id: str) -> dict:
        return report_data(run_id)

    @app.get("/api/runs/{run_id}/report.pdf")
    def report_pdf(run_id: str) -> Response:
        data = report_data(run_id)
        name = f"splunk-{data['phase'].lower()}-report-{run_id}.pdf"
        return Response(report.render_pdf(data), media_type="application/pdf",
                        headers={"Content-Disposition": f'inline; filename="{name}"'})
    @app.post("/api/projects/{project_id}/hosts/{host_id}/forget-key")
    def forget_host_key(project_id: str, host_id: str) -> dict:
        """Accept that a server was rebuilt: forget its SSH host key, so the next connection stores the new one."""
        project = project_or_404(project_id)
        host = next((h for h in project.hosts if h.id == host_id), None)
        if not host:
            raise HTTPException(404, "Server not found in this project")
        return {"forgotten": store.forget_host(project.id, host.address)}

    # ---- terminal -------------------------------------------------------
    @app.post("/api/projects/{project_id}/hosts/{host_id}/terminal")
    def terminal_ticket(project_id: str, host_id: str, body: dict = Body(default={})) -> dict:
        """Ask for a one-time ticket to open a terminal on one server."""
        project = project_or_404(project_id)
        host = next((h for h in project.hosts if h.id == host_id), None)
        if not host:
            raise HTTPException(404, "Server not found in this project")
        login = body.get("login") if isinstance(body.get("login"), dict) else None
        if not login and not project.creds_for(host).ssh_user.strip():
            raise HTTPException(400, f"No login is set for {host.label}. Enter one on the Credentials tab.")
        try:
            cols, rows = int(body.get("cols") or 120), int(body.get("rows") or 30)
        except (TypeError, ValueError):
            raise HTTPException(422, "cols and rows must be numbers")
        return {"ticket": terminals.issue(project, host, cols, rows, login)}

    @app.websocket("/ws/terminal")
    async def terminal_socket(ws: WebSocket) -> None:
        await ws.accept()
        try:
            # The ticket comes as the first message, not in the address, so it never lands in a log or history.
            try:
                first = json.loads(await asyncio.wait_for(ws.receive_text(), 10))
                found = terminals.redeem(str(first.get("ticket", "")))
            except (asyncio.TimeoutError, ValueError, AttributeError):
                found = None
            if not found:
                await ws.send_text(json.dumps({"type": "status", "state": "error", "message": "This terminal link has expired. Open the terminal again."}))
            else:
                await terminals.serve(ws, found)
            await ws.close()
        except (WebSocketDisconnect, RuntimeError):
            pass

    @app.get("/api/projects/{project_id}/terminals")
    def list_terminals(project_id: str) -> list[dict]:
        return store.list_terminals(project_id)

    @app.get("/api/terminals/{session_id}/log", response_class=PlainTextResponse)
    def terminal_log(session_id: str) -> str:
        session = store.get_terminal(session_id)
        path = terminals.log_path(session_id)
        if not session or not path.is_file():
            raise HTTPException(404, "Terminal session not found")
        return path.read_text(encoding="utf-8", errors="replace")

    # ---- front end ------------------------------------------------------
    @app.get("/")
    def index() -> FileResponse:
        return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})

    class FreshStatic(StaticFiles):
        """Makes the browser check for a newer script or stylesheet on every load, so an upgrade shows at once."""

        async def get_response(self, path, scope):
            response = await super().get_response(path, scope)
            response.headers["Cache-Control"] = "no-cache"
            return response

    app.mount("/static", FreshStatic(directory=WEB), name="static")
    return app
