"""Helpers shared by the steps."""
from __future__ import annotations

import hashlib
import re
import shlex
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from ..engine.orchestrator import HostCtx, StepFail
from ..models import Host, Project

q = shlex.quote
MARKER = ".splunk-deployer"
SERVICE = "Splunkd"

_templates = Environment(
    loader=FileSystemLoader(Path(__file__).parent.parent / "conf_templates"),
    undefined=StrictUndefined,
    keep_trailing_newline=True,
)


def render(template: str, **values) -> str:
    return _templates.get_template(template).render(**values)


def package_name(project: Project) -> str:
    """File name of the package, whichever OS the path was typed on."""
    name = re.split(r"[\\/]", project.package_path.strip())[-1]
    return name or f"splunk-{project.splunk_version}-linux-amd64.tgz"


def remote_package(project: Project) -> str:
    return f"/tmp/{package_name(project)}"


def mgmt_uri(project: Project, host: Host) -> str:
    return f"https://{host.address}:{project.cluster.mgmt_port}"


async def wait_mgmt(ctx: HostCtx, seconds: int = 120) -> None:
    """Wait until splunkd listens on the management port."""
    if ctx.dry_run:
        return
    port = ctx.project.cluster.mgmt_port
    tries = max(1, seconds // 2)
    r = await ctx.sh(
        f"for i in $(seq {tries}); do ss -ltn | grep -q ':{port} ' && echo up && break; sleep 2; done",
        tag="mgmt_port", sudo=True, timeout=seconds + 30,
    )
    if "up" not in r.stdout:
        raise StepFail(
            f"splunkd did not open management port {port} within {seconds}s. "
            f"Check {ctx.home}/var/log/splunk/splunkd.log on the host."
        )


async def restart(ctx: HostCtx) -> None:
    cmd = (
        f"if systemctl cat {SERVICE}.service >/dev/null 2>&1; then systemctl restart {SERVICE}; "
        f"else runuser -s /bin/sh -l {ctx.user} -c {q(ctx.home + '/bin/splunk restart')}; fi"
    )
    await ctx.must(cmd, "Splunk restart", tag="restart", sudo=True, mutate=True, timeout=900)
    await wait_mgmt(ctx)


async def ensure_file(ctx: HostCtx, path: str, content: str) -> bool:
    """Write a Splunk-owned config file if its content differs. Returns True if written."""
    want = hashlib.sha256(content.encode()).hexdigest()
    r = await ctx.sh(f"sha256sum {q(path)} 2>/dev/null | cut -d' ' -f1", tag=f"file_sha:{path}", sudo=True)
    if r.out == want:
        return False
    folder = path.rsplit("/", 1)[0]
    await ctx.must(f"mkdir -p {q(folder)}", "Creating the config folder", as_user=ctx.user, mutate=True)
    await ctx.write_file(path, content, owner=ctx.user, mode="600")
    return True
