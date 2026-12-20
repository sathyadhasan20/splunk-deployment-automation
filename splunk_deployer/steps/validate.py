"""Phase 2, step 8: prove the deployment works."""
from __future__ import annotations

import asyncio

from ..engine.orchestrator import HostCtx, Stage, StepFail, StepResult, ok, skipped, warn
from ..models import Project, Role
from .common import SERVICE

POLL_SECONDS = 10  # wait between two looks at something that needs time to settle
# A dry run installs nothing, so there is nothing to validate yet.
DRY = "Dry run: validation needs a real deployment, so it was skipped"


async def _poll(ctx: HostCtx, tries: int, probe) -> tuple[bool, str]:
    """Call probe until it reports success. A new cluster needs a little time to settle."""
    message = ""
    for attempt in range(tries):
        good, message = await probe()
        if good:
            return True, message
        if attempt < tries - 1:
            ctx.log(f"Not ready yet ({message}); checking again in {POLL_SECONDS}s")
            await asyncio.sleep(POLL_SECONDS)
    return False, message


async def service(ctx: HostCtx) -> StepResult:
    if ctx.dry_run:
        return skipped(DRY)
    status = await ctx.splunk("status", tag="splunk_status")
    if "splunkd is running" not in status.stdout:
        raise StepFail("splunkd is not running")
    active = await ctx.sh(f"systemctl is-active {SERVICE} 2>/dev/null; true", tag="is_active", sudo=True)
    if active.out != "active":
        return warn(f"splunkd is running, but {SERVICE}.service is '{active.out or 'not found'}' in systemd")
    return ok("splunkd running under systemd")


async def cluster(ctx: HostCtx) -> StepResult:
    if ctx.dry_run:
        return skipped(DRY)
    want = len(ctx.project.with_role(Role.indexer))

    async def probe() -> tuple[bool, str]:
        out = (await ctx.splunk("show cluster-status", auth=True, tag="cluster_status")).stdout
        up = sum(1 for line in out.splitlines() if line.split()[:2] == ["Status", "Up"])
        rf = "Replication factor met" in out
        sf = "Search factor met" in out
        problems = []
        if up < want:
            problems.append(f"{up} of {want} peers up")
        if not rf:
            problems.append("replication factor not met")
        if not sf:
            problems.append("search factor not met")
        return (not problems, ", ".join(problems) or f"{up} of {want} peers up, replication and search factor met")

    good, message = await _poll(ctx, 30, probe)
    if not good:
        raise StepFail("Cluster is not healthy: " + message)
    return ok("Cluster healthy: " + message)


async def forwarding(ctx: HostCtx) -> StepResult:
    if ctx.dry_run:
        return skipped(DRY)
    p = ctx.project
    targets = [f"{h.address}:{p.cluster.receiving_port}" for h in p.with_role(Role.indexer)]

    async def probe() -> tuple[bool, str]:
        out = (await ctx.splunk("list forward-server", auth=True, tag="forward_server")).stdout
        active = out.split("Configured but inactive")[0]
        missing = [t for t in targets if t not in active]
        return (not missing, "inactive: " + ", ".join(missing) if missing else f"{len(targets)} indexers active")

    good, message = await _poll(ctx, 6, probe)
    if not good:
        raise StepFail("Forwarding is not active to every indexer; " + message)
    return ok("Forwarding to " + message)


async def search(ctx: HostCtx) -> StepResult:
    if ctx.dry_run:
        return skipped(DRY)
    p = ctx.project
    want = len(p.hosts)

    async def probe() -> tuple[bool, str]:
        r = await ctx.splunk(
            "search 'index=_internal earliest=-15m | stats count by host' -maxout 0", auth=True,
            tag="internal_search", timeout=180,
        )
        rows = [l.split()[0] for l in r.stdout.splitlines()[2:] if l.strip()]
        return (len(rows) >= want, f"{len(rows)} of {want} servers found in the internal logs: {', '.join(rows) or 'none'}")

    good, message = await _poll(ctx, 6, probe)
    web = await ctx.sh(
        f"curl -sk -o /dev/null -w '%{{http_code}}' http://127.0.0.1:{p.cluster.web_port}/", tag="web_check"
    )
    if not web.out[:1] in ("2", "3"):
        raise StepFail(f"The web interface does not answer on port {p.cluster.web_port} (HTTP {web.out or 'no reply'}).")
    if not good:
        return warn("Web interface answers, but only " + message)
    return ok(f"Search works, {message.split(':')[0]}; web interface answers on port {p.cluster.web_port}")


def stages(p: Project) -> list[Stage]:
    return [
        Stage("Service", p.hosts, service),
        Stage("Cluster health", p.with_role(Role.cluster_manager), cluster),
        Stage("Forwarding", p.with_role(Role.heavy_forwarder), forwarding),
        Stage("Search and web", p.with_role(Role.search_head), search),
    ]
