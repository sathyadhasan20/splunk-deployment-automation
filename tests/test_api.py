"""The HTTP API: projects and their secrets, the deployment gate, sign-offs, reports,
the terminal's access rules and the address guard.

No server is contacted. Where a test needs run results, it stores them the way the
engine does after a run and then reads them back through the API.
"""
import io
import json
import re
import zipfile

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from splunk_deployer.main import create_app, default_data_dir

SECRETS = ("Admin-Passw0rd-1", "cluster-secret-77", "Shared-Passw0rd-1")
ROLES = ["indexer", "indexer", "cluster_manager", "search_head", "license_manager", "heavy_forwarder"]
NAMES = ["idx1", "idx2", "cm1", "sh1", "lm1", "hf1"]
CONNECTION = ("access", "prereq", "transfer")
DEPLOYMENT = ("install", "start", "bootstart", "roles", "validate")


@pytest.fixture()
def client(tmp_path):
    with TestClient(create_app(tmp_path), base_url="http://localhost") as c:
        c.data_dir = tmp_path
        yield c


def new_project(client, **over) -> dict:
    body = {
        "name": "Six servers", "customer": "Example customer", "environment": "lab", "profile": "lab",
        "hosts": [{"id": f"h{i + 1}", "address": f"10.0.0.{i + 1}", "name": NAMES[i], "roles": [r]} for i, r in enumerate(ROLES)],
        "admin_password": SECRETS[0], "cluster": {"secret": SECRETS[1]},
        "creds": {"ssh_user": "deploy", "password": SECRETS[2]}, "package_path": "/srv/splunk-10.0.3-linux-amd64.tgz",
    }
    body.update(over)
    r = client.post("/api/projects", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def record(client, pid: str, phase: str, special: dict | None = None, status: str = "passed") -> str:
    """Store a finished run. special maps (host id, step) to (status, summary, detail)."""
    store = client.app.state.store
    project = store.get_project(pid)
    ids = [h.id for h in project.hosts]
    run_id = store.create_run(project, phase, False, ids)
    store.add_event(run_id, "run_started", {"phase": phase})
    for step in CONNECTION if phase == "connection" else DEPLOYMENT:
        store.add_event(run_id, "step_started", {"step": step})
        for h in ids:
            result, summary, detail = (special or {}).get((h, step), ("ok", "Done", {}))
            store.add_event(run_id, "cmd", {"step": step, "host": h, "command": f"[root] check {step} -auth admin:****"})
            store.add_event(run_id, "out", {"step": step, "host": h, "exit": 0, "duration": 0.1, "stdout": "", "stderr": ""})
            store.put_result(run_id, step, h, result, summary, detail)
        store.add_event(run_id, "step_finished", {"step": step})
    store.finish_run(run_id, status)
    return run_id


def clock_warning(extra: list[dict] | None = None) -> tuple[str, str, dict]:
    checks = [
        {"id": "os", "label": "Operating system", "value": "Oracle Linux Server 9.5", "rule": "On the support list", "status": "pass"},
        {"id": "cpus", "label": "Logical CPUs", "value": "8", "rule": "at least 2", "status": "pass"},
        {"id": "time", "label": "Clock synchronised", "value": "no", "rule": "yes", "status": "warn"},
    ] + (extra or [])
    return "warn", "2 passed, 1 to sign off: Clock synchronised (no)", {"checks": checks}


def test_project_secrets_are_encrypted_and_never_returned(client):
    project = new_project(client)
    assert project["admin_password"] == "" and project["creds"]["password"] == "" and project["cluster"]["secret"] == ""
    assert project["secrets_set"]["admin_password"] and project["secrets_set"]["creds.password"]
    raw = (client.data_dir / "deployer.db").read_bytes()
    for secret in SECRETS:
        assert secret.encode() not in raw
    # A later save with blank secrets keeps the stored ones.
    project["customer"] = "Renamed"
    again = client.post("/api/projects", json=project).json()
    assert again["revision"] == 2 and again["secrets_set"]["cluster.secret"]
    assert client.app.state.store.get_project(project["id"]).admin_password == SECRETS[0]
    assert [p["name"] for p in client.get("/api/projects").json()] == ["Six servers"]
    assert client.delete(f"/api/projects/{project['id']}").json() == {"deleted": True}
    assert client.get(f"/api/projects/{project['id']}").status_code == 404


def test_each_server_can_have_its_own_login(client):
    project = new_project(client)
    assert project["hosts"][0]["creds"] is None, "servers start on the shared login"
    project["hosts"][0]["creds"] = {
        "ssh_user": "idxadmin", "ssh_port": 2222, "auth": "password", "password": "Own-Passw0rd-1", "sudo_password": "Own-Sud0-22",
    }
    saved = client.post("/api/projects", json=project).json()
    own = saved["hosts"][0]["creds"]
    assert (own["ssh_user"], own["ssh_port"]) == ("idxadmin", 2222)
    assert own["password"] == "" and own["sudo_password"] == "", "secrets are never sent back"
    flags = saved["secrets_set"]
    assert flags["hosts.h1.creds.password"] and flags["hosts.h1.creds.sudo_password"] and not flags["hosts.h1.creds.key_passphrase"]
    raw = (client.data_dir / "deployer.db").read_bytes()
    assert b"Own-Passw0rd-1" not in raw and b"Own-Sud0-22" not in raw, "own-login secrets are encrypted on disk"

    # Blank secrets in a later save keep the stored ones, also when the server list is reordered.
    saved["hosts"].reverse()
    again = client.post("/api/projects", json=saved).json()
    assert again["secrets_set"]["hosts.h1.creds.password"]
    stored = client.app.state.store.get_project(project["id"])
    assert stored.creds_for(stored.hosts[-1]).password == "Own-Passw0rd-1"
    assert stored.creds_for(stored.hosts[0]).ssh_user == "deploy"

    # Back on the shared login, the stored own-login secrets are dropped.
    again["hosts"][-1]["creds"] = None
    shared = client.post("/api/projects", json=again).json()
    assert "hosts.h1.creds.password" not in shared["secrets_set"]
    shared["hosts"][-1]["creds"] = {"ssh_user": "idxadmin"}
    assert not client.post("/api/projects", json=shared).json()["secrets_set"]["hosts.h1.creds.password"]


def test_review_lists_problems_plan_and_requirements(client):
    project = new_project(client, creds={"ssh_user": ""})
    review = client.get(f"/api/projects/{project['id']}/review").json()
    assert "Enter the SSH user name." in [i["message"] for i in review["issues"] if i["level"] == "error"]
    assert [p["role"] for p in review["plan"]][:3] == ["license_manager", "cluster_manager", "indexer"]
    assert review["requirements"]["h1"] == {"cpus": 2, "ram_gb": 4.0, "disk_gb": 20.0}
    assert {"from": "hf1", "to": "idx1", "port": 9997, "purpose": "forwarding"} in review["paths"]
    # A run does not start while the setup has errors.
    refused = client.post(f"/api/projects/{project['id']}/runs", json={"phase": "connection"})
    assert refused.status_code == 400 and "SSH user name" in refused.json()["detail"]
    assert client.post(f"/api/projects/{project['id']}/runs", json={"phase": "nonsense"}).status_code == 422


def test_deployment_waits_for_the_connection_phase_and_signoffs(client):
    pid = new_project(client)["id"]
    deploy = lambda **body: client.post(f"/api/projects/{pid}/runs", json={"phase": "deployment", **body})  # noqa: E731
    signoff = lambda host, reason="accepted for the lab": client.post(  # noqa: E731
        f"/api/projects/{pid}/signoff", json={"host_id": host, "step": "prereq", "reason": reason})
    state = lambda: {h["host_id"]: h["state"] for h in client.get(f"/api/projects/{pid}/gate").json()["hosts"]}  # noqa: E731

    assert set(state().values()) == {"not_run"}
    assert deploy(confirm=True).status_code == 400, "nothing has passed the connection phase yet"

    record(client, pid, "connection", {("h5", "prereq"): clock_warning()}, "warning")
    assert state()["h5"] == "needs_signoff" and state()["h1"] == "ready"
    assert deploy(confirm=True).status_code == 400
    assert signoff("h5", "").status_code == 422, "a sign-off needs a reason"
    assert signoff("h1").status_code == 400, "h1 has no warning to sign off"
    assert signoff("h5").json()["open"]

    # The same warning on a later run stays signed off. A new warning on that server does not.
    record(client, pid, "connection", {("h5", "prereq"): clock_warning()}, "warning")
    assert client.get(f"/api/projects/{pid}/gate").json()["open"]
    overlay = {"id": "fs", "label": "File system", "value": "overlay", "rule": "ext4 or XFS", "status": "warn"}
    record(client, pid, "connection", {("h5", "prereq"): clock_warning([overlay])}, "warning")
    assert state()["h5"] == "needs_signoff"
    assert signoff("h5").json()["open"]
    assert deploy().status_code == 400 and "confirmation" in deploy().json()["detail"]

    # A failed server closes the gate, and so does any change to the setup.
    record(client, pid, "connection", {("h2", "access"): ("fail", "Port 22 on 10.0.0.2 is not reachable.", {})}, "failed")
    assert state()["h2"] == "failed"
    record(client, pid, "connection", {("h5", "prereq"): clock_warning([overlay])}, "warning")
    assert client.get(f"/api/projects/{pid}/gate").json()["open"]
    project = client.get(f"/api/projects/{pid}").json()
    project["customer"] = "Changed"
    client.post("/api/projects", json=project)
    assert set(state().values()) == {"not_run"}, "results belong to one setup revision"


def test_report_as_page_data_and_pdf(client):
    pid = new_project(client)["id"]
    connection = record(client, pid, "connection", {("h5", "prereq"): clock_warning()}, "warning")
    client.post(f"/api/projects/{pid}/signoff", json={"host_id": "h5", "step": "prereq", "reason": "NTP is fixed tonight"})
    parts = {"parts": [{"stage": "Service", "status": "ok", "summary": "splunkd running under systemd"},
                       {"stage": "Search and web", "status": "warn", "summary": "Only 5 of 6 servers found in the internal logs"}]}
    deployment = record(client, pid, "deployment", {
        ("h4", "validate"): ("warn", "Service: splunkd running under systemd; Search and web: only 5 of 6 servers found", parts),
        ("h1", "install"): ("changed", "Installed Splunk 10.0.3 in /opt/splunk as user splunk", {}),
    }, "warning")

    data = client.get(f"/api/runs/{connection}/report.json").json()
    assert data["title"] == "Connection report" and data["status"] == "warning"
    assert [(a["server"], a["status"]) for a in data["attention"]] == [("lm1", "warn")]
    assert data["facts"] == [{"server": "lm1", "values": ["Oracle Linux Server 9.5", "8", "-", "-", "-"]}]
    assert data["signoffs"][0]["reason"] == "NTP is fixed tonight"
    assert all(s["seconds"] is not None for s in data["steps"])
    assert len(data["servers"][0]["commands"]) == 3 and data["servers"][0]["login"] == "deploy (shared login)"

    data = client.get(f"/api/runs/{deployment}/report.json").json()
    assert data["title"] == "Deployment report"
    assert data["headline"] == "All 6 servers completed. 1 result carries a warning to review."
    assert data["facts"], "a deployment report takes the server facts from the connection phase"
    totals = {label: n for label, n, _ in data["totals"]}
    assert (totals["Servers"], totals["Changes made"], totals["Warnings"], totals["Failed or blocked"]) == (6, 1, 1, 0)
    for secret in SECRETS:
        assert secret not in json.dumps(data)

    page = client.get(f"/api/runs/{deployment}/report").text
    for heading in ("Deployment report", "Result by server and step", "Needs attention", "Warnings signed off", "Time per step",
                    "Server facts", "Detail per server"):
        assert heading in page, heading
    pdf = client.get(f"/api/runs/{deployment}/report.pdf")
    assert pdf.headers["content-type"] == "application/pdf" and pdf.content.startswith(b"%PDF")
    assert len(re.findall(rb"/Type\s*/Page\b", pdf.content)) >= 2
    assert client.get(f"/api/runs/{connection}/report.pdf").content.startswith(b"%PDF")
    assert client.get("/api/runs/nope/report.pdf").status_code == 404

    # The debug bundle carries the run record and the project without its secrets.
    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/runs/{deployment}/bundle").content)) as z:
        assert {"run.json", "project.json"} <= set(z.namelist())
        everything = b"".join(z.read(n) for n in z.namelist()).decode()
    for secret in SECRETS:
        assert secret not in everything
    assert [r["phase"] for r in client.get(f"/api/projects/{pid}/runs").json()] == ["deployment", "connection"]


def test_only_allowed_addresses_are_answered(client, monkeypatch):
    # The tool has no login, so it answers only to localhost, IP addresses and names the operator allowed.
    assert client.get("/api/meta").status_code == 200
    assert client.get("/api/meta", headers={"host": "10.20.30.40:8765"}).status_code == 200
    assert client.get("/api/meta", headers={"host": "[::1]:8765"}).status_code == 200
    refused = client.get("/api/meta", headers={"host": "evil.example:8765"})
    assert refused.status_code == 403 and "--allow-host" in refused.json()["detail"]
    # A page from another site cannot change anything, even where a request needs no body.
    pid = new_project(client)["id"]
    cross = client.post(f"/api/projects/{pid}/hosts/h1/forget-key", headers={"origin": "http://evil.example"})
    assert cross.status_code == 403 and "another site" in cross.json()["detail"]
    assert client.post(f"/api/projects/{pid}/hosts/h1/forget-key", headers={"origin": "http://localhost"}).status_code == 200
    monkeypatch.setenv("SPLUNK_DEPLOYER_ALLOWED_HOSTS", "jump01.example.com")
    assert client.get("/api/meta", headers={"host": "jump01.example.com:8765"}).status_code == 200


def test_terminal_needs_a_ticket_and_the_same_site(client):
    pid = new_project(client)["id"]
    assert client.post(f"/api/projects/{pid}/hosts/nope/terminal", json={}).status_code == 404
    assert client.post(f"/api/projects/{pid}/hosts/h1/terminal", json={"cols": "wide"}).status_code == 422
    assert len(client.post(f"/api/projects/{pid}/hosts/h1/terminal", json={}).json()["ticket"]) > 30

    # Without a valid ticket the socket says so and closes.
    with client.websocket_connect("/ws/terminal", headers={"host": "localhost"}) as ws:
        ws.send_json({"ticket": "made-up"})
        message = ws.receive_json()
        assert message["state"] == "error" and "expired" in message["message"]

    # A socket opened by a page from another site is refused before it is accepted.
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect("/ws/terminal", headers={"host": "localhost", "origin": "http://evil.example"}):
            pass
    assert refused.value.code == 1008 and "another site" in refused.value.reason
    with client.websocket_connect("/ws/terminal", headers={"host": "localhost", "origin": "http://localhost"}) as ws:
        ws.send_json({"ticket": "made-up"})
        assert ws.receive_json()["state"] == "error", "the tool's own page is accepted"
    assert client.get(f"/api/projects/{pid}/terminals").json() == []
    assert client.get("/api/terminals/nope/log").status_code == 404


def test_a_rebuilt_server_can_have_its_host_key_forgotten(client):
    pid = new_project(client)["id"]
    store = client.app.state.store
    store.remember_host(pid, "10.0.0.1", "SHA256:old-key")
    assert store.known_host(pid, "10.0.0.1") == "SHA256:old-key"
    assert client.post(f"/api/projects/{pid}/hosts/h1/forget-key", json={}).json() == {"forgotten": True}
    assert store.known_host(pid, "10.0.0.1") is None
    assert client.post(f"/api/projects/{pid}/hosts/h1/forget-key", json={}).json() == {"forgotten": False}
    assert client.post(f"/api/projects/{pid}/hosts/nope/forget-key", json={}).status_code == 404


def test_data_folder_default(monkeypatch, tmp_path):
    monkeypatch.delenv("SPLUNK_DEPLOYER_DATA", raising=False)
    assert default_data_dir().name == ".splunk-deployer"
    monkeypatch.setenv("SPLUNK_DEPLOYER_DATA", str(tmp_path / "elsewhere"))
    assert default_data_dir() == tmp_path / "elsewhere"
