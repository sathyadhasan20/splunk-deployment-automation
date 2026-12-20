"""Phase 2, steps 4 to 6: install, start, enable boot-start."""
from __future__ import annotations

from ..engine.orchestrator import HostCtx, StepFail, StepResult, changed, ok, skipped, warn
from .common import MARKER, SERVICE, q, remote_package, wait_mgmt

THP_UNIT = """[Unit]
Description=Disable transparent huge pages (Splunk requirement)
DefaultDependencies=no
After=sysinit.target local-fs.target
Before=Splunkd.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/bin/sh -c 'echo never > /sys/kernel/mm/transparent_hugepage/enabled || true'
ExecStart=/bin/sh -c 'echo never > /sys/kernel/mm/transparent_hugepage/defrag || true'

[Install]
WantedBy=basic.target
"""

# Values from Splunk's system requirements page. The unit Splunk generates
# already sets LimitNOFILE=65536, which is above the 64000 minimum.
LIMITS_DROPIN = """[Service]
LimitNOFILE=65536
LimitNPROC=16000
LimitFSIZE=infinity
TasksMax=16000
"""


async def has_systemd(ctx: HostCtx) -> bool:
    r = await ctx.sh("[ -d /run/systemd/system ] && echo yes || echo no", tag="has_systemd")
    return r.out == "yes"


# ---- step 4 ---------------------------------------------------------------
async def install(ctx: HostCtx) -> StepResult:
    p, home, user = ctx.project, ctx.home, ctx.user
    pkg = remote_package(p)
    state = (await ctx.sh(
        f"[ -f {q(home)}/{MARKER} ] && echo marker; [ -x {q(home)}/bin/splunk ] && echo binary; true",
        tag="install_state", sudo=True,
    )).stdout.split()
    if "marker" in state:
        return skipped(f"Splunk is already installed in {home} by this tool")
    if "binary" in state:
        raise StepFail(f"{home} already holds a Splunk install this tool did not create. It will not be overwritten.")
    present = await ctx.sh(f"[ -f {q(pkg)} ] && echo yes || echo no", tag="pkg_present")
    if present.out != "yes":
        raise StepFail(f"{pkg} is not on the host. Run the connection phase first.")

    await ctx.must(
        f"getent group {q(user)} >/dev/null || groupadd -r {q(user)}; "
        f"id -u {q(user)} >/dev/null 2>&1 || useradd -r -m -g {q(user)} -s /bin/bash {q(user)}",
        "Creating the Splunk user", tag="create_user", sudo=True, mutate=True,
    )
    await ctx.must(
        f"mkdir -p {q(home)} && tar -xzf {q(pkg)} -C {q(home)} --strip-components=1 && mkdir -p {q(home)}/etc/system/local",
        "Unpacking the package", tag="untar", sudo=True, mutate=True, timeout=900,
    )
    await ctx.must(f"chown -R {q(user)}:{q(user)} {q(home)}", "Setting ownership", tag="chown", sudo=True, mutate=True)
    # Splunk reads this file on first start, creates the admin user and deletes the file.
    seed = f"[user_info]\nUSERNAME = {p.admin_user}\nPASSWORD = {p.admin_password}\n"
    await ctx.write_file(f"{home}/etc/system/local/user-seed.conf", seed, owner=user, mode="600")

    if await has_systemd(ctx):
        await ctx.write_file("/etc/systemd/system/disable-thp.service", THP_UNIT)
        thp = await ctx.sh(
            "systemctl daemon-reload && systemctl enable --now disable-thp.service",
            tag="thp", sudo=True, mutate=True,
        )
    else:
        thp = await ctx.sh(
            "echo never > /sys/kernel/mm/transparent_hugepage/enabled", tag="thp", sudo=True, mutate=True
        )
    await ctx.must(
        f"date -u +%FT%TZ > {q(home)}/{MARKER} && chown {q(user)}:{q(user)} {q(home)}/{MARKER}",
        "Writing the install marker", tag="marker", sudo=True, mutate=True,
    )
    if ctx.dry_run:
        return ok("Dry run: install commands listed, nothing changed")

    version = dict(
        line.split("=", 1) for line in (await ctx.sh(f"cat {q(home)}/etc/splunk.version", tag="version", sudo=True)).stdout.splitlines() if "=" in line
    ).get("VERSION", "unknown")
    notes = []
    if version != p.splunk_version:
        notes.append(f"package is version {version}, the project says {p.splunk_version}")
    if not thp.ok:
        notes.append("transparent huge pages could not be disabled")
    if notes:
        return warn(f"Installed Splunk {version} in {home}, but " + " and ".join(notes))
    return changed(f"Installed Splunk {version} in {home} as user {user}")


# ---- step 5 ---------------------------------------------------------------
async def run_state(ctx: HostCtx) -> list[str]:
    pid = f"{ctx.home}/var/run/splunk/splunkd.pid"
    r = await ctx.sh(
        f"systemctl cat {SERVICE}.service >/dev/null 2>&1 && echo unit; "
        f"[ -f {q(pid)} ] && kill -0 $(head -1 {q(pid)}) 2>/dev/null && echo running; true",
        tag="run_state", sudo=True,
    )
    return r.stdout.split()


async def start(ctx: HostCtx) -> StepResult:
    state = await run_state(ctx)
    if "running" in state:
        return skipped("splunkd is already running")
    if "unit" in state:
        await ctx.must(f"systemctl start {SERVICE}", "Starting Splunk", tag="systemd_start", sudo=True, mutate=True, timeout=600)
    else:
        await ctx.splunk(
            "start --accept-license --answer-yes --no-prompt", check="First start of Splunk",
            tag="start", mutate=True, timeout=900,
        )
    if ctx.dry_run:
        return ok("Dry run: start command listed, nothing changed")
    await wait_mgmt(ctx)
    return changed(f"splunkd is running; management port {ctx.project.cluster.mgmt_port} is listening")


# ---- step 6 ---------------------------------------------------------------
async def boot_start(ctx: HostCtx) -> StepResult:
    home, user = ctx.home, ctx.user
    r = await ctx.sh(
        f"systemctl is-enabled {SERVICE} 2>/dev/null; systemctl is-active {SERVICE} 2>/dev/null; true",
        tag="boot_state", sudo=True,
    )
    state = r.stdout.split()
    if "enabled" in state and "active" in state:
        return skipped(f"{SERVICE}.service is already enabled and active")
    if "enabled" in state:
        await ctx.must(f"systemctl start {SERVICE}", "Starting Splunk", tag="systemd_start", sudo=True, mutate=True, timeout=600)
        await wait_mgmt(ctx)
        return changed(f"{SERVICE}.service was enabled but stopped; started it")

    if not await has_systemd(ctx):
        # No systemd on this host: fall back to an init.d script.
        await ctx.must(
            f"{q(home)}/bin/splunk enable boot-start -user {q(user)} --accept-license --answer-yes --no-prompt",
            "Enabling boot-start (init.d)", tag="enable_initd", sudo=True, mutate=True,
        )
        return warn("This host has no systemd. Boot-start uses an init.d script instead; check it after a reboot.")

    # The unit can only be created while Splunk is stopped.
    await ctx.splunk("stop", check="Stopping Splunk", tag="stop", mutate=True, timeout=600)
    await ctx.must(
        f"{q(home)}/bin/splunk enable boot-start -systemd-managed 1 -user {q(user)} -group {q(user)} "
        "--accept-license --answer-yes --no-prompt",
        "Enabling boot-start", tag="enable_boot", sudo=True, mutate=True,
    )
    await ctx.must(f"mkdir -p /etc/systemd/system/{SERVICE}.service.d", "Creating the unit drop-in folder", sudo=True, mutate=True)
    await ctx.write_file(f"/etc/systemd/system/{SERVICE}.service.d/10-limits.conf", LIMITS_DROPIN)
    await ctx.must(
        f"systemctl daemon-reload && systemctl start {SERVICE}", "Starting Splunk under systemd",
        tag="systemd_start", sudo=True, mutate=True, timeout=600,
    )
    if ctx.dry_run:
        return ok("Dry run: boot-start commands listed, nothing changed")
    await wait_mgmt(ctx)
    check = (await ctx.sh(
        f"systemctl is-enabled {SERVICE} 2>/dev/null; systemctl is-active {SERVICE} 2>/dev/null; true",
        tag="boot_state", sudo=True,
    )).stdout.split()
    if "enabled" not in check or "active" not in check:
        raise StepFail(f"{SERVICE}.service is not enabled and active after setup (systemd reports: {' '.join(check) or 'nothing'}).")
    return changed(f"{SERVICE}.service enabled; Splunk now runs under systemd as {user}")
