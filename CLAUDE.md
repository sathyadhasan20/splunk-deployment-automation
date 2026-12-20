# Splunk Deployer: guide for AI assistants and maintainers

This file is the full briefing for anyone, human or AI, who picks this project up
with no other context. Read it before changing code. The user-facing guide is
[README.md](README.md).

## 1. What this is

Splunk Deployer is a web tool that installs and configures a distributed Splunk
Enterprise deployment on Linux servers over SSH. A Splunk engineer runs it on a
laptop or a jump host, enters the customer's servers and their roles, and the tool
does the rest with live status, full logs and a report.

It replaces a manual and Ansible-based procedure. The owner's reference deployment
is Splunk Enterprise 10.0.3 with two indexers in a cluster, a cluster manager, a
search head, a license manager and two heavy forwarders.

The tool is written in Python. There is no Ansible, no agent on the servers and no
build step for the web page.

## 2. Status: what is proven and what is not

Be exact about this when you report to the owner. Do not describe anything below
as working with real Splunk until someone has run it against real Splunk.

| Area | State |
|---|---|
| SSH login by password, by key, by passphrase-protected key | Proven on real Oracle Linux 9 hosts (containers with sshd, sudo, systemd) |
| sudo with password, without password, as root | Proven on the same hosts |
| Fact collection, network path probes, package copy with checksum | Proven on the same hosts |
| Install as the `splunk` user, first start, boot-start under systemd | Proven on the same hosts **with a stand-in Splunk package** |
| Role configuration commands (section 8) | **Not proven.** Sent to a stand-in that accepts them. Never run against real Splunk |
| Validation parsing of `show cluster-status`, `list forward-server`, `search` output | **Not proven** against real Splunk output |
| Terminal, reports, PDF, per-server logins, sign-offs, secret masking | Proven on the same hosts and in the tests |
| Running the tool itself on Windows | CI is set up to run the tests and the installer on Windows; check the Actions tab for the current result. A real deployment from a Windows machine has not been done |
| Oracle Linux 10 targets | Not on Splunk's 10.0 support list. The tool warns and asks for a sign-off |

The first job on a real customer or lab system is to run both phases against real
Splunk and fix whatever the role and validation steps get wrong.

## 3. Run it and test it

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
splunk-deployer --open                             # http://localhost:8765
python -m pytest -q                                # the repository's tests
```

Options: `--host`, `--port`, `--data-dir`, `--allow-host NAME`, `--open`, `--version`.

Environment variables:

| Variable | Meaning |
|---|---|
| `SPLUNK_DEPLOYER_DATA` | Data folder. Default: `.splunk-deployer` in the home folder |
| `SPLUNK_DEPLOYER_PASSPHRASE` | If set, the encryption key is derived from it and never written to disk |
| `SPLUNK_DEPLOYER_ALLOWED_HOSTS` | Comma-separated DNS names the tool answers to, besides `localhost` and IP addresses |

## 4. The workflow

The work is split into a setup phase in the browser and two phases that touch
servers. Deployment cannot start until the connection phase has passed.

```mermaid
flowchart TD
    subgraph P0["Phase 0: Requirements and inventory (browser only)"]
        A[Project, version, install path] --> B[Requirement thresholds per role]
        B --> C[Inventory: servers and roles]
        C --> D[Cluster settings and secret]
        D --> E[Logins: shared and per server]
        E --> F[Package and licence file]
        F --> G[Review: rules checked, role order shown]
    end
    subgraph P1["Phase 1: Connection (installs nothing)"]
        S1[1. Access check] --> S2[2. Prerequisite check] --> S3[3. Copy package to /tmp]
    end
    subgraph P2["Phase 2: Deployment"]
        S4[4. Install] --> S5[5. Start] --> S6[6. Enable boot-start] --> S7[7. Configure roles] --> S8[8. Validate]
    end
    G --> S1
    S3 --> GATE{Every server passed,<br/>or its warnings are signed off?}
    GATE -- no --> FIX[Fix the server or sign off with a reason] --> S1
    GATE -- yes, and the engineer confirms --> S4
    S8 --> R[Report page, PDF, debug bundle]
```

The eight steps (`splunk_deployer/steps/__init__.py`):

| # | Id | What it does | Module |
|---|---|---|---|
| 1 | `access` | TCP check, SSH login, pin the host key, find out how to become root | `steps/connection.py` |
| 2 | `prereq` | Collect facts, compare with thresholds, probe network paths | `steps/connection.py` |
| 3 | `transfer` | Copy the package to `/tmp` over SFTP, verify SHA-256 | `steps/connection.py` |
| 4 | `install` | Create the user, unpack, seed the admin password, disable THP, write a marker | `steps/install.py` |
| 5 | `start` | First start with licence acceptance, wait for the management port | `steps/install.py` |
| 6 | `bootstart` | Stop, `enable boot-start` under systemd, limits drop-in, start again | `steps/install.py` |
| 7 | `roles` | Configure each role, in dependency order | `steps/roles.py` |
| 8 | `validate` | Service, cluster health, forwarding, search and web | `steps/validate.py` |

## 5. Architecture

```mermaid
flowchart LR
    B[Browser<br/>web/index.html, app.js, styles.css<br/>xterm.js for the terminal] -- REST --> API
    B <-- WebSocket: run events --> API
    B <-- WebSocket: terminal --> API
    subgraph APP["Python process (FastAPI + Uvicorn)"]
        API[main.py<br/>routes, gate, HostGuard] --> RM[engine/orchestrator.py<br/>RunManager, HostCtx]
        API --> TM[terminal.py<br/>TerminalManager]
        API --> REP[report.py<br/>HTML and PDF]
        RM --> ST[steps/*<br/>the eight steps]
        ST --> TOPO[topology.py<br/>rules, thresholds, ports]
        RM --> TR[engine/transport.py<br/>SSHTransport, asyncssh]
        TM --> TR
        API --> STORE[store.py<br/>SQLite]
        RM --> STORE
        STORE --> V[vault.py<br/>Fernet, Masker]
    end
    TR -- SSH and SFTP --> SRV[(Customer servers)]
    STORE --> D[(Data folder:<br/>deployer.db, vault.key,<br/>runs/, terminals/)]
```

One Python process serves the page, runs deployments and keeps the data. Nothing is
installed on the servers besides Splunk and the small files listed in section 7.

### Repository map

```
splunk_deployer/
  __main__.py          Command line: options, then starts Uvicorn
  main.py              FastAPI app: every route, the deployment gate, HostGuard
  models.py            Pydantic models: Project, Host, Credentials, Cluster, Role; secret_slots()
  topology.py          Inventory rules, requirement profiles, OS support table, port matrix, role order
  store.py             SQLite: projects, runs, results, events, sign-offs, host keys, terminal sessions
  vault.py             Vault (encrypts stored secrets) and Masker (hides secrets in text)
  terminal.py          In-browser SSH terminal: tickets, sessions, transcripts
  report.py            Run report: build() makes the data, render_html() and render_pdf() lay it out
  engine/
    transport.py       SSHTransport: connect, sudo detection, run, SFTP put, write_file
    orchestrator.py    Step, Stage, StepResult, HostCtx, RunManager
  steps/
    __init__.py        STEPS, PHASES, CONNECTION_STEPS
    common.py          Shared helpers: wait_mgmt, restart, ensure_file, render
    connection.py      Steps 1 to 3
    install.py         Steps 4 to 6
    roles.py           Step 7, one function per role
    validate.py        Step 8
  conf_templates/      Jinja2 templates for outputs.conf
  web/                 The page. vendor/xterm is the terminal emulator (MIT), shipped for offline use
tests/                 Tests that need no server (section 12)
tools/fetch_xterm.py   Re-fetches the pinned xterm.js files, with checksum verification
docs/images/           README banner, diagrams (hand-written SVG) and screenshots
scripts/               install.sh and install.ps1
packaging/             Optional systemd user unit
.github/workflows/     tests.yml (Linux and Windows), release.yml (builds the wheel on a version tag)
```

## 6. Core concepts

### Project

One customer environment (`models.Project`): name, Splunk version, install path
(`/opt/splunk`), OS user (`splunk`), admin user and password, package path,
optional checksum and licence file, requirement profile and overrides, cluster
settings, the shared login, and the list of hosts.

Each `Host` has an id, an address, a display name, one or more roles and an
optional `creds`. `creds = None` means the shared login. Always resolve a login
with `project.creds_for(host)`; never read `project.creds` directly in a step.

Roles (`models.Role`): `indexer`, `cluster_manager`, `search_head`,
`license_manager`, `monitoring_console`, `deployment_server`, `heavy_forwarder`.

### Revision

Every save bumps `project.revision`. Connection results, sign-offs and the gate
belong to one revision, so any change to the setup makes the connection phase run
again. This is deliberate: a change of address, login or threshold invalidates
what was checked.

### Steps, stages and results

A `Step` has one or more `Stage`s. A stage is a function run on a set of hosts in
parallel (at most 8 at a time). Step 7 has one stage per role and is `ordered`: a
failed stage blocks the stages after it. A stage function receives a `HostCtx`
and returns a `StepResult` or raises `StepFail`.

Result statuses, from best to worst: `skipped` (already in place, shown as "no
change"), `ok`, `changed`, `warn`, `blocked`, `fail`. Run statuses: `running`,
`passed`, `warning`, `failed`, `cancelled`, `interrupted`.

Rules the engine enforces:

- A host that fails a step is `blocked` for every later step. Other hosts continue.
- Every step is written as check, then apply, then verify. A second run finds the
  work done and reports `skipped`. Keep this property in anything you add.
- `ctx.sh(..., mutate=True)` marks a command that changes the server. In a dry run
  such commands are printed and not executed. Read-only commands always run.
- Step 8 is skipped in a dry run, because nothing was installed.

### The gate and sign-offs

Deployment starts only when every host's newest connection results are good, or
are warnings that an engineer signed off with a reason, and the request carries
`confirm: true`. A sign-off records which warned checks it covers. A later run
with an extra warning on that host needs a new sign-off. See `gate()` in `main.py`.

### Secrets

Secret fields: the admin password, the cluster secret, and `password`,
`key_passphrase`, `sudo_password` of the shared login and of each host's own login.
`models.secret_slots()` enumerates them all. They are:

- encrypted in SQLite with Fernet (`vault.Vault`);
- never sent to the browser: `Store.public()` blanks them and adds `secrets_set` flags;
- kept when a save arrives with a blank value, matched by name so reordering hosts is safe;
- dropped for a host that goes back to the shared login;
- replaced with `****` in every event, transcript, report and bundle (`vault.Masker`).

If you add a secret field, add it to `SECRET_PATHS` or `CRED_SECRETS` in `models.py`
and to `Project.secrets()`. Nothing else needs to change.

### Host keys

The first connection to an address stores its SSH host key fingerprint. A later
connection with a different key is refused, in runs and in the terminal. When a
server was rebuilt on purpose, the engineer accepts the new key from the failed
access cell (`POST .../hosts/{host}/forget-key`), and the next connection pins it.

### Events and logs

Every command, its output, each status change and each progress tick is an event:
stored in SQLite, appended to `runs/<run id>/events.jsonl`, and pushed to browsers
over `/ws/runs/<run id>`. Each host also gets a readable transcript
`runs/<run id>/<address>.log`. The debug bundle zips these with the run record.

## 7. What each step does on a server

Commands are run as the login user, as root through sudo, or as the Splunk user
through `runuser`. `HostCtx.splunk()` runs the Splunk CLI as the Splunk user.

**1. Access.** TCP connect to the SSH port, log in, compare the host key, then
find the sudo mode: root login, `sudo -n`, or `sudo -S` with the sudo or SSH password.

**2. Prerequisites.** One script (`FACTS` in `connection.py`) reads OS, kernel,
CPU count and flags, memory, free disk on the install mount and `/tmp`, file
system, THP, existing Splunk, time sync, SELinux, firewalld, systemd and listening
ports. Checks: OS on Splunk's list, AVX/SSE4.2/AES present, CPUs, memory, disk,
no foreign Splunk install, ports free, clock synchronised. Then every network path
from `topology.port_matrix()` is probed with `bash /dev/tcp`; "refused" counts as
reachable, a timeout as blocked. In the `lab` profile CPU and memory misses are
warnings; in `production` they fail.

**3. Copy package.** SHA-256 of the local file, compare with the remote file, SFTP
upload with progress, verify again. An optional checksum from the Splunk download
page is verified first.

**4. Install.** Refuses a Splunk install it did not create. Creates the group and
user, unpacks with `tar --strip-components=1`, `chown`, writes `user-seed.conf`
(mode 600; Splunk consumes it on first start), installs a `disable-thp.service`
unit, and writes the marker file `<home>/.splunk-deployer`.

**5. Start.** `splunk start --accept-license --answer-yes --no-prompt` as the
Splunk user, then waits for the management port (8089).

**6. Boot-start.** `splunk stop`, then as root `splunk enable boot-start
-systemd-managed 1 -user splunk -group splunk`, a drop-in
`Splunkd.service.d/10-limits.conf` (NOFILE 65536, NPROC 16000, FSIZE infinity,
TasksMax 16000), `daemon-reload`, `systemctl start Splunkd`. Falls back to init.d
with a warning where there is no systemd.

**Files the tool leaves on a server:** the Splunk install, the package in `/tmp`,
`/etc/systemd/system/disable-thp.service`, the `Splunkd` unit and its drop-in,
`<home>/.splunk-deployer`, `<home>/.splunk-deployer-licence`, and the
`outputs.conf` files from step 7.

## 8. Role configuration (step 7): unverified against real Splunk

Order: license manager, cluster manager, indexers, search head, monitoring
console, deployment server, heavy forwarders, then a last stage on every host.

| Role | Commands |
|---|---|
| License manager | `splunk add licenses <file>`, restart. A marker with the file's hash prevents a second install |
| Cluster manager | `splunk edit cluster-config -mode manager -replication_factor N -search_factor N -secret S -cluster_label L`, restart |
| Indexer | `splunk edit cluster-config -mode peer -manager_uri https://cm:8089 -replication_port 9887 -secret S`, `splunk enable listen 9997`, restart |
| Search head | `splunk edit cluster-config -mode searchhead -manager_uri https://cm:8089 -secret S`, restart |
| Monitoring console | Attach as a search head if needed, then `splunk add search-server` for every non-indexer. Distributed mode itself is a manual step in the Splunk UI |
| Deployment server | Nothing on the server. Forwarders are pointed at it |
| Heavy forwarder | `etc/apps/<app>/local/outputs.conf` from `hf_outputs.conf.j2` (app name defaults to `mss`), `splunk set deploy-poll ds:8089`, restart |
| Every host | `splunk edit licenser-localpeer -manager_uri https://lm:8089` when a licence file was given; non-indexers forward their internal logs to the indexers |

Known doubts: `edit licenser-localpeer` was written from memory; the text Splunk
prints for a duplicate licence is assumed to contain "already"; the output formats
parsed in step 8 are assumed. The owner intends to supply their own per-role
commands to replace these. `roles.py` is the only file to change for that.

## 9. Storage

Everything is in the data folder:

```
deployer.db            SQLite
vault.key              Encryption key (absent when a passphrase is used; then vault.salt)
runs/<run id>/         events.jsonl and one transcript per server
terminals/<id>.log     Terminal transcripts
```

Tables: `projects` (JSON document with encrypted secrets), `runs`, `results`
(one row per run, step and host, with `detail` JSON holding `parts` and `checks`),
`events`, `signoffs` (with `covers`), `known_hosts`, `terminals`. Schema changes
are applied in `Store.__init__` with `create table if not exists` and guarded
`alter table`. Keep new changes backward compatible in the same way.

Losing `vault.key` makes the stored secrets unreadable. Back up the data folder
as one unit.

## 10. API

| Method and path | Purpose |
|---|---|
| `GET /api/meta` | Version, roles, requirement profiles, step list |
| `GET, POST /api/projects` | List, create or update |
| `GET, DELETE /api/projects/{id}` | Read (secrets blanked), delete |
| `GET /api/projects/{id}/review` | Setup problems, role order, network paths, requirement per server |
| `GET /api/projects/{id}/gate` | Per-server state and whether deployment may start |
| `POST /api/projects/{id}/signoff` | Accept a connection warning: `host_id`, `step`, `reason` |
| `POST /api/projects/{id}/runs` | Start a run: `phase`, `dry_run`, `confirm`, `only_failed` |
| `GET /api/projects/{id}/runs` | Run history |
| `GET /api/runs/{id}` | Run with results |
| `GET /api/runs/{id}/events` | Events, optionally `?after=<id>` |
| `POST /api/runs/{id}/cancel` | Cancel |
| `WS /ws/runs/{id}?after=` | Live events |
| `GET /api/runs/{id}/report`, `.json`, `.pdf` | Report as page, data, PDF |
| `GET /api/runs/{id}/bundle` | Debug bundle (zip) |
| `POST /api/projects/{id}/hosts/{host}/forget-key` | Forget a server's pinned SSH host key |
| `POST /api/projects/{id}/hosts/{host}/terminal` | One-time terminal ticket |
| `WS /ws/terminal` | Terminal. First message: `{"ticket": "..."}` |
| `GET /api/projects/{id}/terminals` | Terminal sessions |
| `GET /api/terminals/{id}/log` | Terminal transcript |

## 11. Front end, terminal, reports

**Front end.** `web/app.js` is one plain JavaScript file with hash routing:
`#/`, `#/new`, `#/p/<id>/setup|connection|deployment|history[/<run id>]`. The run
view builds its DOM once and patches it as events arrive, so CSS transitions play
on real status changes. All motion is disabled under `prefers-reduced-motion`.
Colours and spacing are CSS variables in `styles.css`, with a dark theme through
`prefers-color-scheme`. There is no framework and no build step; keep it so.

**Terminal.** The page asks for a ticket (valid 30 seconds, one use), opens the
WebSocket and sends the ticket as the first message. The server opens an SSH
session with a PTY and relays bytes. If the stored login is refused, the page
offers a user name and password for that session only; these are never stored.
Each session is recorded in `terminals` with an output-only transcript. Keystrokes
are not recorded because they can be passwords.

**Reports.** `report.build()` returns one plain dictionary; both renderers read
only that. Add a section by adding data in `build()` and laying it out in both
`render_html()` and `render_pdf()`. The PDF uses ReportLab's built-in fonts, so
text is limited to the Windows-1252 character set (`clean()` handles this).

## 12. Security model

The tool has **no login of its own**. Whoever can open the page can run
deployments and open root-capable shells with the stored logins. The protections are:

- It listens on `127.0.0.1` unless started with `--host`.
- `HostGuard` (in `main.py`) answers only when the `Host` header is `localhost`, an
  IP address, or a name passed with `--allow-host`. This blocks DNS rebinding.
- `HostGuard` refuses a WebSocket, and any request other than a plain read, whose
  `Origin` is another site.
- The terminal needs a one-time ticket that only a same-origin request can get.
- Secrets are encrypted at rest and masked in all output.
- SSH host keys are pinned on first contact.

Do not weaken any of these to make a feature easier. If the tool ever needs to be
reached by several people over a network, add real authentication first.

## 13. Tests

`tests/` needs no server and no network:

- `test_topology.py`: inventory rules, OS table, thresholds, port matrix, logins,
  vault and masker.
- `test_api.py`: project storage and secrets, per-server logins, review, the gate
  and sign-off rules, reports and PDF, the debug bundle, the address guard, the
  terminal's ticket and origin rules. Where it needs run results it stores them
  with the `record()` helper, the way the engine does after a run.

**What these tests do not cover:** the orchestrator running steps, the steps
themselves, and the SSH transport. The owner decided that this repository carries
no simulated servers. End-to-end tests with fake servers, and a Docker rig of
real SSH hosts with a stand-in Splunk package, exist as a separate development kit
kept outside the repository. If the owner gives you that kit, it plugs in through
one seam: `create_app(data_dir, transport_factory=...)`. The `tag` argument on
`ctx.sh()` and `ctx.splunk()` names each command so such a transport can tell
commands apart; the SSH transport ignores it. Do not add simulated servers, sample
projects or demo modes to this repository.

CI (`.github/workflows/tests.yml`) runs the tests on Linux and Windows and checks
both installers.

## 14. Rules for changes

1. **No simulation in this repository.** No demo mode, fake hosts or sample data in
   the product or its tests.
2. **Keep every step idempotent**: check, apply, verify. A second run must report
   `skipped` where nothing needs doing.
3. **Mark mutating commands** with `mutate=True`, so dry runs stay safe.
4. **Never log a secret.** Pass text through the run's `masker` if you emit it by
   hand. Never put a secret in a URL.
5. **Never overwrite a Splunk install the tool did not create.** The marker file
   is the proof of ownership.
6. **Messages are for an engineer on site.** Say what was found and what to do, in
   plain words: "The private key file X does not exist on the machine running this
   tool." Raise `StepFail` with such a message instead of letting an exception
   surface as "Unexpected error".
7. **Wording.** Use "server" in the interface ("host" is fine in code), "licence"
   for the noun, and Splunk's current role names (cluster manager, not master).
8. **Schema changes stay backward compatible** (section 9).
9. **Update this file, the README and CHANGELOG.md** with any change in behaviour.
10. **Be exact about verification.** Say which of real Splunk, real SSH hosts, or
    tests only, a change was checked against.

### Recipes

- **Add a prerequisite check:** read the fact in `FACTS`, add an `add(id, label,
  value, rule, status)` call in `prerequisites()`. A `warn` needs a sign-off; a
  `fail` blocks the host.
- **Change how a role is configured:** edit its function in `steps/roles.py`.
  Check the current state first and return `skipped` when it is already right.
- **Add a role:** add it to `models.Role` and `ROLE_LABELS`, to the profiles,
  `ROLE_ORDER`, `validate()` and `port_matrix()` in `topology.py`, and add a stage
  in `roles.stages()`.
- **Release:** bump `__version__` in `splunk_deployer/__init__.py`, add a section
  to `CHANGELOG.md`, commit, then tag `vX.Y.Z` and push the tag. The release
  workflow builds the wheel and attaches it to a GitHub release.

## 15. Decisions and why

| Decision | Reason |
|---|---|
| Pure-Python SSH engine (asyncssh), not Ansible | An Ansible control node does not run on Windows, password SSH needs `sshpass`, and the tool needs per-command live status and logs |
| FastAPI, SQLite, plain JavaScript | One process, one file database, no build step: easy to install at a customer site |
| Run Splunk as a non-root user under systemd | Running as root is deprecated in Splunk 10.0 |
| Admin password through `user-seed.conf` | Works before the first start; Splunk deletes the file after reading it. The value is plain text in a mode-600 file for a few seconds |
| Connection phase separate from deployment, with a gate | Problems are found before anything is installed |
| Unlisted OS is a warning by default (`unlisted_os`) | The owner's targets include Oracle Linux 10, which Splunk 10.0 does not list |
| Sign-offs tied to the exact warnings | An old sign-off must not cover a new problem |
| xterm.js shipped inside the package | Customer sites often have no internet |
| No simulated servers in the repository | Owner's decision: the production repository holds only real behaviour |

## 16. Plan: what is not built yet

In rough priority order:

1. Run against real Splunk 10.0.x and correct steps 7 and 8.
2. Replace the role commands with the owner's own, once supplied.
3. Confirm the target OS list with the owner (Oracle Linux 9 or 10).
4. Switch the monitoring console to distributed mode automatically.
5. Remove the package from `/tmp` after a successful install (optional setting).
6. Search head clustering, multisite indexer clusters, a deployer, SmartStore.
7. TLS certificates for Splunk Web and the management port.
8. Upgrade of an existing Splunk install, and an uninstall or rollback action.
9. A login for the tool itself, then multi-user use.
10. Export of an Ansible inventory and variables from a project.

Known small gaps: a stored sudo password cannot be blanked without switching the
server's login mode; a per-server SSH port other than 22 has not been tried on a
real host; full-screen programs in the terminal (`vi`, `top`) have not been tried.

## 17. Splunk facts this tool relies on

From Splunk's 10.0 documentation, checked in December 2026:

- Supported Linux (x86-64): RHEL 8/9/10, Oracle Linux 8/9, Rocky and AlmaLinux 8/9,
  Ubuntu 22.04/24.04 (20.04 deprecated), Amazon Linux 2023, SLES 15 SP6/SP7,
  Debian 11/12.
- The CPU must support AVX, SSE4.2 and AES-NI (the KV store needs them).
- Reference hardware: indexer 12 physical cores and 12 GB RAM; search head 16 cores
  and 12 GB. `nproc` counts logical CPUs, so the production profile checks 24 and 32.
- Limits: open files 64000, processes 16000, file size unlimited, TasksMax 16000.
- File systems: ext3, ext4, XFS, btrfs.
- Ports: 8089 management, 9997 receiving, 9887 replication, 8000 web.

Sources:

- https://help.splunk.com/en/splunk-enterprise/administer/install-and-upgrade/10.0/plan-your-splunk-enterprise-installation/system-requirements-for-use-of-splunk-enterprise-on-premises
- https://help.splunk.com/en/splunk-enterprise/get-started/deployment-capacity-manual/10.0/performance-reference/reference-hardware
- https://help.splunk.com/en/splunk-enterprise/administer/admin-manual/10.0/start-splunk-enterprise-and-perform-initial-tasks/run-splunk-enterprise-as-a-systemd-service
- https://help.splunk.com/en/splunk-enterprise/administer/install-and-upgrade/10.0/install-splunk-enterprise-on-linux-or-macos/run-splunk-enterprise-as-a-different-or-non-root-user
- https://help.splunk.com/en/data-management/manage-splunk-enterprise-indexers/10.0/configure-the-indexer-cluster/configure-and-manage-the-indexer-cluster-with-the-cli
