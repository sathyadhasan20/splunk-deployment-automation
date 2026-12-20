"""Phase 1: access check, prerequisite check, package copy."""
from __future__ import annotations

from pathlib import Path

from ..engine.orchestrator import HostCtx, StepFail, StepResult, changed, local_sha256, ok, skipped, warn
from ..engine.transport import TransportError
from ..models import Role
from ..topology import os_support, port_matrix, required
from .common import q, remote_package

# ---- step 1 ---------------------------------------------------------------
async def access(ctx: HostCtx) -> StepResult:
    addr, port = ctx.host.address, ctx.project.creds_for(ctx.host).ssh_port
    ctx.log(f"Testing TCP {addr}:{port}")
    if not await ctx.transport.tcp_check():
        raise StepFail(f"Port {port} on {addr} is not reachable. Check the address, routing and firewall.")
    await ctx.connect()
    user = (await ctx.must("id -un", "Reading the login user", tag="whoami")).out
    try:
        mode = await ctx.transport.detect_sudo()
    except TransportError as e:
        raise StepFail(str(e))
    how = {"root": "logged in as root", "nopasswd": "sudo without password", "password": "sudo with password"}[mode]
    return ok(f"Login as {user}; {how}")


# ---- step 2 ---------------------------------------------------------------
FACTS = r"""
. /etc/os-release 2>/dev/null
echo "os_id=$ID"; echo "os_version=$VERSION_ID"; echo "os_name=$PRETTY_NAME"
echo "arch=$(uname -m)"; echo "kernel=$(uname -r)"
echo "cpus=$(nproc)"
echo "mem_kb=$(awk '/^MemTotal/{print $2}' /proc/meminfo)"
echo "cpu_flags=$(grep -m1 '^flags' /proc/cpuinfo | cut -d: -f2)"
p=__HOME__; while [ ! -d "$p" ]; do p=$(dirname "$p"); done
df -Pk "$p" | awk 'NR==2{print "home_free_kb="$4; print "home_mount="$6}'
echo "home_fs=$(df -PT "$p" | awk 'NR==2{print $2}')"
df -Pk /tmp | awk 'NR==2{print "tmp_free_kb="$4}'
echo "thp=$(cat /sys/kernel/mm/transparent_hugepage/enabled 2>/dev/null)"
echo "splunk_binary=$([ -x __HOME__/bin/splunk ] && echo yes || echo no)"
echo "splunk_marker=$([ -f __HOME__/.splunk-deployer ] && echo yes || echo no)"
echo "splunkd_running=$(pgrep -x splunkd >/dev/null 2>&1 && echo yes || echo no)"
echo "time_sync=$(timedatectl show -p NTPSynchronized --value 2>/dev/null)"
echo "selinux=$(getenforce 2>/dev/null)"
echo "firewalld=$(systemctl is-active firewalld 2>/dev/null)"
echo "systemd=$([ -d /run/systemd/system ] && echo yes || echo no)"
echo "listening=$(ss -ltnH 2>/dev/null | awk '{print $4}' | sed 's/.*://' | sort -un | tr '\n' ' ')"
"""

PORT_PROBE = (
    'for t in __TARGETS__; do h=${t%:*}; p=${t##*:}; '
    'out=$(timeout 4 bash -c "exec 3<>/dev/tcp/$h/$p" 2>&1); rc=$?; '
    'if [ $rc -eq 0 ]; then echo "$t open"; '
    'elif echo "$out" | grep -qi refused; then echo "$t reachable"; '
    'else echo "$t blocked"; fi; done'
)


def _num(facts: dict, key: str) -> float:
    try:
        return float(facts.get(key, "") or 0)
    except ValueError:
        return 0.0


async def prerequisites(ctx: HostCtx) -> StepResult:
    p, host = ctx.project, ctx.host
    r = await ctx.must(FACTS.replace("__HOME__", q(p.splunk_home)), "Collecting system facts", tag="facts", sudo=True)
    facts = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
    need = required(p, host)
    ours = facts.get("splunk_marker") == "yes"
    checks: list[dict] = []

    def add(id_: str, label: str, value: str, rule: str, status: str) -> None:
        checks.append({"id": id_, "label": label, "value": value, "rule": rule, "status": status})

    # Operating system
    os_name = facts.get("os_name") or facts.get("os_id", "unknown")
    arch = facts.get("arch", "")
    if arch != "x86_64":
        add("os", "Operating system", f"{os_name} ({arch})", "Linux on x86-64", "fail")
    else:
        support = os_support(facts.get("os_id", ""), facts.get("os_version", ""))
        status = {"supported": "pass", "deprecated": "warn"}.get(support, "fail" if p.unlisted_os == "block" else "warn")
        rule = {
            "supported": f"On Splunk's {p.splunk_version[:4]} support list",
            "deprecated": "Supported, but Splunk may remove support in a later release",
        }.get(support, "Not on Splunk's support list for this version")
        add("os", "Operating system", f"{os_name}, kernel {facts.get('kernel', '?')}", rule, status)

    # CPU and memory
    flags = set(facts.get("cpu_flags", "").split())
    missing = sorted({"avx", "sse4_2", "aes"} - flags)
    add("cpu_flags", "CPU instruction sets", "missing " + ", ".join(missing) if missing else "avx, sse4_2, aes present",
        "AVX, SSE4.2 and AES-NI are required by Splunk 10", "fail" if missing else "pass")
    soft = "warn" if p.profile == "lab" else "fail"
    cpus = int(_num(facts, "cpus"))
    add("cpus", "Logical CPUs", str(cpus), f"at least {need.cpus}", "pass" if cpus >= need.cpus else soft)
    ram = _num(facts, "mem_kb") / 1048576
    # MemTotal is a little under the nominal size, so allow 7 percent.
    add("ram", "Memory", f"{ram:.1f} GB", f"at least {need.ram_gb:g} GB", "pass" if ram >= need.ram_gb * 0.93 else soft)

    # Disk
    free = _num(facts, "home_free_kb") / 1048576
    add("disk", f"Free disk on {facts.get('home_mount', '?')}", f"{free:.0f} GB", f"at least {need.disk_gb:g} GB",
        "pass" if ours or free >= need.disk_gb else "fail")
    local = Path(p.package_path)
    size = local.stat().st_size if local.is_file() else 0
    if size and not ours:
        tmp_free, want = _num(facts, "tmp_free_kb") / 1048576, 2 * size / 1073741824
        add("tmp", "Free disk on /tmp", f"{tmp_free:.1f} GB", f"at least {want:.1f} GB (twice the package)",
            "pass" if tmp_free >= want else "fail")
    fs = facts.get("home_fs", "")
    add("fs", "File system", fs or "unknown", "ext3, ext4, XFS or btrfs", "pass" if fs in ("ext3", "ext4", "xfs", "btrfs") else "warn")

    # Existing installation and ports in use
    if ours:
        add("existing", "Existing Splunk", "Installed earlier by this tool", "none, or our own install", "pass")
    elif facts.get("splunk_binary") == "yes":
        add("existing", "Existing Splunk", f"Found at {p.splunk_home}", "none: the tool never overwrites an install", "fail")
    elif facts.get("splunkd_running") == "yes":
        add("existing", "Existing Splunk", "A splunkd process is running from another path", "none", "fail")
    else:
        add("existing", "Existing Splunk", "None", "none", "pass")
    if not ours:
        c = p.cluster
        wanted = {c.mgmt_port, c.web_port}
        if Role.indexer in host.roles:
            wanted |= {c.receiving_port, c.replication_port}
        busy = sorted(wanted & {int(x) for x in facts.get("listening", "").split() if x.isdigit()})
        add("ports_free", "Splunk ports free", "in use: " + ", ".join(map(str, busy)) if busy else "free",
            "ports " + ", ".join(map(str, sorted(wanted))) + " not in use", "fail" if busy else "pass")

    # Operating system settings
    thp = facts.get("thp", "")
    add("thp", "Transparent huge pages", thp or "not present", "disabled (fixed during install)", "pass" if "[never]" in thp or not thp else "info")
    add("systemd", "systemd", facts.get("systemd", "no"), "present, for boot-start", "pass" if facts.get("systemd") == "yes" else "warn")
    sync = facts.get("time_sync", "")
    add("time", "Clock synchronised", sync or "unknown", "yes", "pass" if sync == "yes" else "warn")
    add("selinux", "SELinux", facts.get("selinux") or "not installed", "reported only", "info")
    add("firewalld", "firewalld", facts.get("firewalld") or "not installed", "reported only", "info")

    # Paths this host must be able to open
    paths = [(dst, port, why) for src, dst, port, why in port_matrix(p) if src.id == host.id]
    if paths:
        targets = " ".join(f"{dst.address}:{port}" for dst, port, _ in paths)
        probe = await ctx.sh(
            PORT_PROBE.replace("__TARGETS__", targets), tag="ports", timeout=30 + 5 * len(paths),
        )
        seen = dict(line.rsplit(" ", 1) for line in probe.stdout.splitlines() if " " in line)
        for dst, port, why in paths:
            state = seen.get(f"{dst.address}:{port}", "unknown")
            add(f"path_{dst.address}_{port}", f"Reach {dst.label}:{port} ({why})", state,
                "not blocked by a firewall", "pass" if state in ("open", "reachable") else "fail")

    fails = [c for c in checks if c["status"] == "fail"]
    warns = [c for c in checks if c["status"] == "warn"]
    passed = sum(1 for c in checks if c["status"] == "pass")
    if fails:
        raise StepFail(f"{len(fails)} failed: " + "; ".join(f"{c['label']} ({c['value']})" for c in fails), checks)
    if warns:
        return warn(f"{passed} passed, {len(warns)} to sign off: " + "; ".join(f"{c['label']} ({c['value']})" for c in warns), checks)
    return ok(f"{passed} checks passed", checks)


# ---- step 3 ---------------------------------------------------------------
async def copy_package(ctx: HostCtx) -> StepResult:
    p = ctx.project
    remote = remote_package(p)
    local = Path(p.package_path)
    if not local.is_file():
        raise StepFail(f"The package {p.package_path} does not exist on the machine running this tool.")
    expected = p.package_checksum.strip().lower()
    if expected:
        algo = {64: "sha256", 128: "sha512"}.get(len(expected))
        if not algo:
            raise StepFail("The package checksum must be a SHA-256 or SHA-512 value.")
        if await local_sha256(ctx.rs, local, algo) != expected:
            raise StepFail("The package does not match the checksum entered in the project. Download it again.")
    want = await local_sha256(ctx.rs, local)

    async def remote_sha() -> str:
        return (await ctx.sh(f"sha256sum {q(remote)} 2>/dev/null | cut -d' ' -f1", tag="remote_sha")).out

    if await remote_sha() == want:
        return skipped(f"{remote} already present, checksum matches")
    if ctx.dry_run:
        return ok(f"Dry run: would copy {local.name} to {remote}")
    await ctx.put(local, remote)
    if await remote_sha() != want:
        await ctx.sh(f"rm -f {q(remote)}", mutate=True)
        raise StepFail(f"Checksum mismatch after copying to {remote}. The partial file was removed; run the step again.")
    return changed(f"Copied to {remote}, checksum verified")
