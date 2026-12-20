"""The eight steps, grouped into the two phases that run on servers."""
from __future__ import annotations

from ..engine.orchestrator import Stage, Step
from . import connection, install, roles, validate


def _all(name: str, fn):
    return lambda project: [Stage(name, project.hosts, fn)]


STEPS = [
    Step("access", 1, "Access check", _all("Access check", connection.access), connects=True),
    Step("prereq", 2, "Prerequisite check", _all("Prerequisite check", connection.prerequisites)),
    Step("transfer", 3, "Copy package", _all("Copy package", connection.copy_package)),
    Step("install", 4, "Install", _all("Install", install.install)),
    Step("start", 5, "Start", _all("Start", install.start)),
    Step("bootstart", 6, "Enable boot-start", _all("Enable boot-start", install.boot_start)),
    Step("roles", 7, "Configure roles", roles.stages, ordered=True),
    Step("validate", 8, "Validate", validate.stages),
]
PHASES = {"connection": STEPS[:3], "deployment": STEPS[3:]}
CONNECTION_STEPS = [s.id for s in PHASES["connection"]]
