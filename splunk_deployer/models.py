"""Data models: what an engineer enters in the setup wizard."""
from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field


class Role(str, Enum):
    indexer = "indexer"
    cluster_manager = "cluster_manager"
    search_head = "search_head"
    license_manager = "license_manager"
    monitoring_console = "monitoring_console"
    deployment_server = "deployment_server"
    heavy_forwarder = "heavy_forwarder"


ROLE_LABELS = {
    Role.indexer: "Indexer",
    Role.cluster_manager: "Cluster manager",
    Role.search_head: "Search head",
    Role.license_manager: "License manager",
    Role.monitoring_console: "Monitoring console",
    Role.deployment_server: "Deployment server",
    Role.heavy_forwarder: "Heavy forwarder",
}


class Threshold(BaseModel):
    cpus: int = Field(ge=1, description="Logical CPUs (vCPU) as reported by nproc")
    ram_gb: float = Field(gt=0)
    disk_gb: float = Field(gt=0, description="Free space on the install mount")


class Credentials(BaseModel):
    ssh_user: str = ""
    ssh_port: int = 22
    auth: Literal["password", "key"] = "password"
    password: str = ""
    key_path: str = ""
    key_passphrase: str = ""
    sudo_password: str = ""  # blank = same as the SSH password


# Credential fields that are secret. Used for the shared login and for each server's own login.
CRED_SECRETS = ("password", "key_passphrase", "sudo_password")


class Host(BaseModel):
    id: str
    address: str
    name: str = ""
    roles: list[Role] = []
    creds: Credentials | None = None  # this server's own login; None = use the project's shared login

    @property
    def label(self) -> str:
        return self.name or self.address


class Cluster(BaseModel):
    label: str = "idx_cluster"
    replication_factor: int = Field(default=2, ge=1)
    search_factor: int = Field(default=2, ge=1)
    secret: str = ""
    mgmt_port: int = 8089
    receiving_port: int = 9997
    replication_port: int = 9887
    web_port: int = 8000


class Project(BaseModel):
    id: str = ""
    name: str = ""
    customer: str = ""
    environment: str = "production"
    splunk_version: str = "10.0.3"
    splunk_home: str = "/opt/splunk"
    splunk_user: str = "splunk"
    admin_user: str = "admin"
    admin_password: str = ""
    package_path: str = ""
    package_checksum: str = ""
    license_file: str = ""
    hf_app_name: str = "mss"
    profile: str = "production"
    thresholds: dict[Role, Threshold] = {}
    unlisted_os: Literal["warn", "block"] = "warn"
    cluster: Cluster = Cluster()
    creds: Credentials = Credentials()
    hosts: list[Host] = []
    revision: int = 0

    def with_role(self, role: Role) -> list[Host]:
        return [h for h in self.hosts if role in h.roles]

    def one(self, role: Role) -> Host | None:
        found = self.with_role(role)
        return found[0] if found else None

    def creds_for(self, host: Host) -> Credentials:
        """The login to use for one server: its own if it has one, otherwise the shared login."""
        return host.creds or self.creds

    def secrets(self) -> list[str]:
        logins = [self.creds] + [h.creds for h in self.hosts if h.creds]
        return [self.admin_password, self.cluster.secret] + [getattr(c, f) for c in logins for f in CRED_SECRETS]


# Fields that are encrypted at rest and never sent back to the browser.
# Each server's own login adds the CRED_SECRETS fields under hosts[].creds; see secret_slots.
SECRET_PATHS: list[tuple[str, ...]] = [
    ("admin_password",),
    ("cluster", "secret"),
    *(("creds", f) for f in CRED_SECRETS),
]


def secret_slots(data: dict) -> list[tuple[str, dict, str]]:
    """Every secret in a project dict as (name, holder, key), so callers can read or replace it.

    The name is stable across edits: the fixed fields by path, a server's own login by server id.
    """
    slots = []
    for path in SECRET_PATHS:
        holder = data
        for key in path[:-1]:
            holder = holder.setdefault(key, {})
        slots.append((".".join(path), holder, path[-1]))
    for host in data.get("hosts") or []:
        if isinstance(host, dict) and isinstance(host.get("creds"), dict):
            slots += [(f"hosts.{host.get('id')}.creds.{f}", host["creds"], f) for f in CRED_SECRETS]
    return slots
