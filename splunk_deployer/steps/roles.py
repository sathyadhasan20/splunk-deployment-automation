"""Phase 2, step 7: configure each Splunk role, in dependency order.

These are Splunk's standard CLI commands. Replace them here when the
engineer's own per-role commands are supplied.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from ..engine.orchestrator import HostCtx, Stage, StepFail, StepResult, changed, local_sha256, ok, skipped
from ..models import Project, Role
from .common import ensure_file, mgmt_uri, q, render, restart

FORWARD_APP = "sd_forward_to_indexers"
LICENCE_MARKER = ".splunk-deployer-licence"


def _done(ctx: HostCtx, did: list[str], nothing: str) -> StepResult:
    if not did:
        return skipped(nothing)
    if ctx.dry_run:
        return ok("Dry run: would " + ", ".join(did))
    return changed(", ".join(did).capitalize())


async def cluster_mode(ctx: HostCtx) -> str:
    r = await ctx.splunk("btool server list clustering", tag="cluster_mode")
    m = re.search(r"^mode\s*=\s*(\S+)", r.stdout, re.M)
    return m.group(1) if m else "disabled"


async def join_cluster(ctx: HostCtx, mode: str) -> bool:
    """Set this node's cluster mode. Returns True if it changed anything."""
    p, c = ctx.project, ctx.project.cluster
    if await cluster_mode(ctx) == mode:
        return False
    cm = p.one(Role.cluster_manager)
    if mode == "manager":
        args = (
            f"-mode manager -replication_factor {c.replication_factor} -search_factor {c.search_factor} "
            f"-secret {q(c.secret)} -cluster_label {q(c.label)}"
        )
    elif mode == "peer":
        args = f"-mode peer -manager_uri {mgmt_uri(p, cm)} -replication_port {c.replication_port} -secret {q(c.secret)}"
    else:
        args = f"-mode searchhead -manager_uri {mgmt_uri(p, cm)} -secret {q(c.secret)}"
    await ctx.splunk(
        f"edit cluster-config {args}", auth=True, check=f"Setting cluster mode '{mode}'",
        tag=f"set_cluster:{mode}", mutate=True,
    )
    return True


def _indexer_list(p: Project) -> str:
    return ",".join(f"{h.address}:{p.cluster.receiving_port}" for h in p.with_role(Role.indexer))


# ---- stages ---------------------------------------------------------------
async def license_manager(ctx: HostCtx) -> StepResult:
    lic = ctx.project.license_file.strip()
    if not lic:
        return skipped("No licence file given; the trial licence stays active")
    local = Path(lic)
    if not local.is_file():
        raise StepFail(f"The licence file {lic} does not exist on the machine running this tool.")
    # A marker next to the install records which licence file went in, so a second
    # run does not add the same licence again (Splunk rejects a duplicate).
    marker = f"{ctx.home}/{LICENCE_MARKER}"
    content = await local_sha256(ctx.rs, local) + "\n"
    have = await ctx.sh(f"sha256sum {q(marker)} 2>/dev/null | cut -d' ' -f1", tag=f"file_sha:{marker}", sudo=True)
    if have.out == hashlib.sha256(content.encode()).hexdigest():
        return skipped("This licence file is already installed")
    remote = "/tmp/" + re.split(r"[\\/]", lic)[-1]
    if ctx.dry_run:
        return ok(f"Dry run: would install the licence {local.name}")
    await ctx.put(local, remote)
    r = await ctx.splunk(f"add licenses {q(remote)}", auth=True, tag="add_license", mutate=True)
    await ctx.sh(f"rm -f {q(remote)}", mutate=True)
    duplicate = not r.ok and "already" in (r.stdout + r.stderr).lower()
    if not r.ok and not duplicate:
        raise StepFail("Installing the licence failed: " + (r.stderr or r.stdout).strip()[-300:])
    await ctx.write_file(marker, content, owner=ctx.user, mode="600")
    if duplicate:
        return skipped("The licence was already installed")
    await restart(ctx)
    return changed("Licence installed")


async def cluster_manager(ctx: HostCtx) -> StepResult:
    c = ctx.project.cluster
    if not await join_cluster(ctx, "manager"):
        return skipped("Already a cluster manager")
    await restart(ctx)
    return _done(ctx, [f"enabled cluster manager mode (RF {c.replication_factor}, SF {c.search_factor}, label {c.label})"], "")


async def indexer(ctx: HostCtx) -> StepResult:
    c = ctx.project.cluster
    did = []
    if await join_cluster(ctx, "peer"):
        did.append(f"joined the cluster as a peer (replication port {c.replication_port})")
    listening = await ctx.splunk("btool inputs list | grep -o 'splunktcp://[0-9][0-9]*'; true", tag="listen_state")
    if str(c.receiving_port) not in listening.stdout:
        await ctx.splunk(
            f"enable listen {c.receiving_port}", auth=True, check="Enabling the receiving port",
            tag="enable_listen", mutate=True,
        )
        did.append(f"enabled receiving on port {c.receiving_port}")
    if did:
        await restart(ctx)
    return _done(ctx, did, "Already a cluster peer and receiving")


async def search_head(ctx: HostCtx) -> StepResult:
    if not await join_cluster(ctx, "searchhead"):
        return skipped("Already attached to the indexer cluster")
    await restart(ctx)
    return _done(ctx, ["attached to the indexer cluster as a search head"], "")


async def monitoring_console(ctx: HostCtx) -> StepResult:
    p, host = ctx.project, ctx.host
    did = []
    restart_needed = False
    # The console must search the indexers. A cluster manager or search head already can.
    if not {Role.cluster_manager, Role.search_head} & set(host.roles):
        if await join_cluster(ctx, "searchhead"):
            did.append("attached to the indexer cluster")
            restart_needed = True
    if restart_needed:
        await restart(ctx)
    existing = (await ctx.splunk("list search-server", auth=True, tag="search_peers")).stdout
    creds = f"-remoteUsername {q(p.admin_user)} -remotePassword {q(p.admin_password)}"
    added = 0
    for other in p.hosts:
        target = f"{other.address}:{p.cluster.mgmt_port}"
        if other.id == host.id or Role.indexer in other.roles or target in existing:
            continue
        await ctx.splunk(
            f"add search-server https://{target} {creds}", auth=True,
            check=f"Adding {other.label} as a search peer", tag=f"add_search_peer:{target}", mutate=True,
        )
        added += 1
    if added:
        did.append(f"added {added} search peers")
    note = "Open Settings > Monitoring Console > General setup and switch to distributed mode to finish."
    if not did:
        return skipped("Search peers already in place. " + note)
    result = _done(ctx, did, "")
    result.summary += ". " + note
    return result


async def deployment_server(ctx: HostCtx) -> StepResult:
    return skipped("Nothing to change on the server; forwarders are pointed at it in their own stage")


async def heavy_forwarder(ctx: HostCtx) -> StepResult:
    p = ctx.project
    did = []
    path = f"{ctx.home}/etc/apps/{p.hf_app_name}/local/outputs.conf"
    if await ensure_file(ctx, path, render("hf_outputs.conf.j2", servers=_indexer_list(p))):
        did.append(f"wrote outputs.conf in the {p.hf_app_name} app")
    ds = p.one(Role.deployment_server)
    if ds:
        target = f"{ds.address}:{p.cluster.mgmt_port}"
        current = await ctx.splunk(
            "btool deploymentclient list target-broker:deploymentServer | grep targetUri; true", tag="deploy_poll_state"
        )
        if target not in current.stdout:
            await ctx.splunk(
                f"set deploy-poll {target}", auth=True, check="Pointing at the deployment server",
                tag=f"set_deploy_poll:{target}", mutate=True,
            )
            did.append(f"set the deployment server to {target}")
    if did:
        await restart(ctx)
    return _done(ctx, did, "Forwarding and deployment client already configured")


async def all_nodes(ctx: HostCtx) -> StepResult:
    """Licence peering and forwarding of internal logs to the indexers."""
    p, host = ctx.project, ctx.host
    did = []
    lm = p.one(Role.license_manager)
    if lm and p.license_file.strip() and lm.id != host.id:
        uri = mgmt_uri(p, lm)
        current = await ctx.splunk("btool server list license | grep manager_uri; true", tag="license_state")
        if uri not in current.stdout:
            await ctx.splunk(
                f"edit licenser-localpeer -manager_uri {uri}", auth=True, check="Pointing at the license manager",
                tag=f"set_license_peer:{uri}", mutate=True,
            )
            did.append("set the license manager")
    if not {Role.indexer, Role.heavy_forwarder} & set(host.roles):
        path = f"{ctx.home}/etc/apps/{FORWARD_APP}/local/outputs.conf"
        if await ensure_file(ctx, path, render("forward_outputs.conf.j2", servers=_indexer_list(p))):
            did.append("forwarding internal logs to the indexers")
    if did:
        await restart(ctx)
    return _done(ctx, did, "Nothing to change")


def stages(p: Project) -> list[Stage]:
    return [
        Stage("License manager", p.with_role(Role.license_manager), license_manager),
        Stage("Cluster manager", p.with_role(Role.cluster_manager), cluster_manager),
        Stage("Indexers", p.with_role(Role.indexer), indexer),
        Stage("Search head", p.with_role(Role.search_head), search_head),
        Stage("Monitoring console", p.with_role(Role.monitoring_console), monitoring_console),
        Stage("Deployment server", p.with_role(Role.deployment_server), deployment_server),
        Stage("Heavy forwarders", p.with_role(Role.heavy_forwarder), heavy_forwarder),
        Stage("Licence and log forwarding", p.hosts, all_nodes),
    ]
