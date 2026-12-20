"""Topology rules, requirement profiles, OS support matrix and the port matrix."""
from __future__ import annotations

from .models import ROLE_LABELS, Host, Project, Role, Threshold

# Defaults from Splunk's 10.0 reference hardware page. nproc reports logical
# CPUs, so 12 physical cores is checked as 24.
MGMT_ROLES = [
    Role.cluster_manager,
    Role.license_manager,
    Role.monitoring_console,
    Role.deployment_server,
    Role.heavy_forwarder,
]
PROFILES: dict[str, dict[Role, Threshold]] = {
    "production": {
        Role.indexer: Threshold(cpus=24, ram_gb=12, disk_gb=100),
        Role.search_head: Threshold(cpus=32, ram_gb=12, disk_gb=300),
        **{r: Threshold(cpus=24, ram_gb=12, disk_gb=50) for r in MGMT_ROLES},
    },
    "lab": {r: Threshold(cpus=2, ram_gb=4, disk_gb=20) for r in Role},
}

# Splunk Enterprise 10.0 support table (x86-64).
SUPPORTED_OS = {
    "rhel": ["8", "9", "10"],
    "ol": ["8", "9"],
    "rocky": ["8", "9"],
    "almalinux": ["8", "9"],
    "ubuntu": ["22.04", "24.04"],
    "amzn": ["2023"],
    "sles": ["15.6", "15.7"],
    "debian": ["11", "12"],
}
DEPRECATED_OS = {"ubuntu": ["20.04"], "amzn": ["2"], "sles": ["15.5"]}
MAJOR_ONLY = {"rhel", "ol", "rocky", "almalinux", "debian"}

# Order in which roles are configured in step 7.
ROLE_ORDER = [
    Role.license_manager,
    Role.cluster_manager,
    Role.indexer,
    Role.search_head,
    Role.monitoring_console,
    Role.deployment_server,
    Role.heavy_forwarder,
]


def os_support(os_id: str, version: str) -> str:
    """Return 'supported', 'deprecated' or 'unlisted'."""
    os_id = os_id.lower()
    v = version.split(".")[0] if os_id in MAJOR_ONLY else version
    if v in SUPPORTED_OS.get(os_id, []):
        return "supported"
    if v in DEPRECATED_OS.get(os_id, []):
        return "deprecated"
    return "unlisted"


def thresholds_for(project: Project) -> dict[Role, Threshold]:
    base = dict(PROFILES.get(project.profile, PROFILES["production"]))
    base.update(project.thresholds)
    return base


def required(project: Project, host: Host) -> Threshold:
    """A host with several roles must meet the largest requirement of each kind."""
    table = thresholds_for(project)
    picked = [table[r] for r in host.roles] or [Threshold(cpus=1, ram_gb=1, disk_gb=1)]
    return Threshold(
        cpus=max(t.cpus for t in picked),
        ram_gb=max(t.ram_gb for t in picked),
        disk_gb=max(t.disk_gb for t in picked),
    )


def validate(project: Project) -> list[dict]:
    """Check the inventory before any connection is attempted."""
    issues: list[dict] = []

    def err(msg: str) -> None:
        issues.append({"level": "error", "message": msg})

    def warn(msg: str) -> None:
        issues.append({"level": "warning", "message": msg})

    if not project.name.strip():
        err("Give the project a name.")
    if not project.splunk_home.startswith("/"):
        err("The install path must be an absolute Linux path, such as /opt/splunk.")
    if not project.hosts:
        err("Add at least one server to the inventory.")

    seen: set[str] = set()
    for h in project.hosts:
        if not h.address.strip():
            err("Every server needs a host name or IP address.")
        elif h.address in seen:
            err(f"{h.address} is listed more than once.")
        seen.add(h.address)
        if not h.roles:
            err(f"{h.label} has no role. Assign at least one.")
        if Role.indexer in h.roles and len(h.roles) > 1:
            err(f"{h.label}: an indexer cluster peer must not hold any other role.")
        if Role.heavy_forwarder in h.roles and len(h.roles) > 1:
            err(f"{h.label}: a heavy forwarder must not hold any other role.")
        if Role.search_head in h.roles and Role.cluster_manager in h.roles:
            err(f"{h.label}: the search head and the cluster manager must be separate servers.")

    count = {r: len(project.with_role(r)) for r in Role}
    c = project.cluster
    if project.hosts:
        if count[Role.cluster_manager] != 1:
            err(f"Exactly one cluster manager is required. The inventory has {count[Role.cluster_manager]}.")
        if count[Role.indexer] < c.replication_factor:
            err(
                f"Replication factor {c.replication_factor} needs at least {c.replication_factor} indexers. "
                f"The inventory has {count[Role.indexer]}."
            )
        if count[Role.search_head] < 1:
            err("At least one search head is required.")
        for r in (Role.license_manager, Role.monitoring_console, Role.deployment_server):
            if count[r] > 1:
                err(f"Only one {ROLE_LABELS[r].lower()} is allowed. The inventory has {count[r]}.")
        if count[Role.license_manager] == 0:
            warn("No license manager in the inventory. Each server keeps its own trial licence.")
        elif not project.license_file:
            warn("No licence file given. License peers are not configured until one is installed.")
        if count[Role.search_head] > 1:
            warn("Several search heads are set up as independent search heads. Search head clustering is not part of version one.")
    if c.search_factor > c.replication_factor:
        err("The search factor cannot be higher than the replication factor.")
    if not c.secret:
        err("Enter a cluster secret (pass4SymmKey).")
    if len(project.admin_password) < 8:
        err("The Splunk admin password must be at least 8 characters.")

    def login(cr, who: str = "") -> None:
        def say(text: str) -> None:
            err(f"{who}: {text[0].lower()}{text[1:]}" if who else text)

        if not cr.ssh_user.strip():
            say("Enter the SSH user name.")
        if cr.auth == "password" and not cr.password:
            say("Enter the SSH password, or switch to key login.")
        if cr.auth == "key" and not cr.key_path.strip():
            say("Enter the path to the SSH private key.")
        if not 1 <= cr.ssh_port <= 65535:
            say("The SSH port must be between 1 and 65535.")

    # The shared login is only needed if at least one server uses it.
    if not project.hosts or any(h.creds is None for h in project.hosts):
        login(project.creds)
    for h in project.hosts:
        if h.creds:
            login(h.creds, f"{h.label}, own login")
    if not project.package_path.strip():
        err("Enter the path to the Splunk .tgz package on this machine.")
    return issues


def port_matrix(project: Project) -> list[tuple[Host, Host, int, str]]:
    """Every (source, target, port) path that must be open, with its purpose."""
    c = project.cluster
    idx = project.with_role(Role.indexer)
    cm = project.one(Role.cluster_manager)
    lm = project.one(Role.license_manager)
    mc = project.one(Role.monitoring_console)
    ds = project.one(Role.deployment_server)
    paths: dict[tuple[str, str, int], tuple[Host, Host, int, str]] = {}

    def add(src: Host, dst: Host, port: int, why: str) -> None:
        if src.id != dst.id:
            paths.setdefault((src.id, dst.id, port), (src, dst, port, why))

    for h in project.hosts:
        if lm:
            add(h, lm, c.mgmt_port, "licence")
        if mc:
            add(mc, h, c.mgmt_port, "monitoring")
        if Role.indexer not in h.roles:
            for i in idx:
                add(h, i, c.receiving_port, "forwarding")
    if cm:
        for i in idx:
            add(i, cm, c.mgmt_port, "cluster")
            add(cm, i, c.mgmt_port, "cluster")
        for sh in project.with_role(Role.search_head):
            add(sh, cm, c.mgmt_port, "cluster")
    for a in idx:
        for b in idx:
            add(a, b, c.replication_port, "replication")
    for sh in project.with_role(Role.search_head):
        for i in idx:
            add(sh, i, c.mgmt_port, "search")
    if ds:
        for hf in project.with_role(Role.heavy_forwarder):
            add(hf, ds, c.mgmt_port, "deployment")
    return list(paths.values())


def plan(project: Project) -> list[dict]:
    """The role configuration order shown on the review screen."""
    return [
        {"role": r.value, "label": ROLE_LABELS[r], "hosts": [h.label for h in project.with_role(r)]}
        for r in ROLE_ORDER
        if project.with_role(r)
    ]
