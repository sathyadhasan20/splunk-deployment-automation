<p align="center">
  <img src="docs/images/banner.svg" alt="Splunk Deployer: deploy Splunk Enterprise to Linux servers over SSH, from your browser" width="100%">
</p>

<p align="center">
  <a href="https://github.com/sathyadhasan20/splunk-deployment-automation/actions/workflows/tests.yml"><img src="https://github.com/sathyadhasan20/splunk-deployment-automation/actions/workflows/tests.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/version-0.2.0-0b6b73" alt="Version 0.2.0">
  <img src="https://img.shields.io/badge/python-3.11%2B-3776ab" alt="Python 3.11 or later">
  <img src="https://img.shields.io/badge/runs%20on-Windows%20%7C%20Linux%20%7C%20macOS-566573" alt="Runs on Windows, Linux and macOS">
  <img src="https://img.shields.io/badge/Splunk%20Enterprise-10.0-1b7548" alt="Splunk Enterprise 10.0">
</p>

<p align="center">
  <a href="#what-is-splunk-deployer">Overview</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#walkthrough">Walkthrough</a> ·
  <a href="#installation">Installation</a> ·
  <a href="#reference">Reference</a> ·
  <a href="#security">Security</a> ·
  <a href="#troubleshooting">Troubleshooting</a>
</p>

<p align="center">
  <img src="docs/images/deployment-running.png" alt="A deployment in progress: steps on the left, one row per server, live status in every cell" width="100%">
</p>

---

## What is Splunk Deployer?

**Splunk Deployer installs and configures a distributed Splunk Enterprise environment
on Linux servers, from a web page.** You tell it which servers you have and which
role each one plays. It checks every server, installs Splunk, configures the cluster
and the forwarders, validates the result, and hands you a report.

It is built for Splunk engineers who deploy at customer sites and are tired of doing
the same manual steps, in the same order, on every server.

| Doing it by hand | With Splunk Deployer |
|---|---|
| Log in to each server and check CPU, memory, disk and ports one by one | One click checks every server and every network path between them |
| Copy the package and run the same install commands seven times | The package is copied in parallel, checksum verified, and installed everywhere |
| Remember the order: license manager, cluster manager, indexers, search head | Roles are configured in dependency order, automatically |
| Find out about a full disk or a closed port halfway through | Problems surface before anything is installed |
| Write up what was done afterwards | A PDF report and a full command log exist the moment the run ends |

### Highlights

| | |
|---|---|
| **Guided setup** | A seven-tab wizard for the project, requirement thresholds, servers and roles, cluster settings, logins and the package. Mistakes are listed before anything is contacted. |
| **Pre-flight checks** | Operating system, CPU count and instruction sets, memory, free disk, file system, clock, existing Splunk, free ports, and every network path the roles need. |
| **A gate before deployment** | Nothing is installed until every server passes, or an engineer signs off its warnings with a written reason. |
| **Live status** | A step timeline, a row per server, overall progress, and the command log, all updating as the run happens. |
| **Safe to repeat** | Every step checks first. Run it again after a failure and finished work is left alone. |
| **Dry run** | Lists every command the deployment would run, and changes nothing. |
| **Logins per server** | One shared login, plus an own login for any server that differs: password, key, port, sudo password. |
| **SSH terminal built in** | Open a shell on any server from the page to investigate a problem. Sessions are recorded. |
| **Reports** | Every run has a report page, a PDF for the customer, and a debug bundle with every command and its output. |
| **Secrets stay secret** | Encrypted on disk, never sent back to the browser, masked in every log and report. |

> [!IMPORTANT]
> **Project status, version 0.2.0.** SSH access, checks, package copy, install, start
> and boot-start are tested on real Oracle Linux 9 hosts. The Splunk role
> configuration and validation commands have **not yet been run against real Splunk
> Enterprise**. Treat your first real deployment as a test, on a lab system.
> See [Status and roadmap](#status-and-roadmap).

---

## How it works

<p align="center">
  <img src="docs/images/workflow.svg" alt="Workflow: phase 0 in the browser, phase 1 connection, a gate, phase 2 deployment, then a report" width="100%">
</p>

| # | Step | What happens | Changes the server? |
|---|---|---|---|
| 1 | **Access check** | TCP reachability, SSH login, host key pinned, sudo method detected | No |
| 2 | **Prerequisite check** | System facts compared with your thresholds; network paths probed | No |
| 3 | **Copy package** | The Splunk `.tgz` goes to `/tmp` over SFTP; SHA-256 verified | Only `/tmp` |
| | **Gate** | Every server must pass, or have its warnings signed off | |
| 4 | **Install** | Creates the `splunk` user, unpacks, seeds the admin password, disables THP | Yes |
| 5 | **Start** | First start with licence acceptance; waits for the management port | Yes |
| 6 | **Enable boot-start** | systemd unit as the non-root user, with Splunk's recommended limits | Yes |
| 7 | **Configure roles** | License manager, cluster manager, indexers, search head, monitoring console, forwarders, in that order | Yes |
| 8 | **Validate** | Service state, cluster health, forwarding, search and web interface | No |

A server that fails a step is blocked for the steps after it. The other servers carry on.

## Architecture

<p align="center">
  <img src="docs/images/architecture.svg" alt="Architecture: browser, one Splunk Deployer process with its modules, customer servers over SSH, and a data folder" width="100%">
</p>

| Part | What it does |
|---|---|
| **Web page** | Plain HTML, CSS and JavaScript served by the tool itself. No build step, no internet needed. |
| **API** | REST for projects and runs; WebSocket for live events and the terminal. Answers only to `localhost`, IP addresses and names you allow. |
| **Run engine** | Runs the steps in order, up to eight servers in parallel, and enforces the gate, dry run and blocking rules. |
| **Steps 1 to 8** | Each one checks, applies, then verifies, so it is safe to run twice. |
| **SSH transport** | AsyncSSH. Logs in, becomes root through sudo, runs commands, copies files, pins host keys. |
| **Store and vault** | One SQLite file. Secrets are encrypted before they are written and masked wherever text is shown. |
| **Terminal and reports** | A recorded SSH shell in the page; reports as web page, PDF and JSON. |

Nothing is installed on the servers except Splunk itself. The full technical guide,
with the data model, API and design decisions, is in [CLAUDE.md](CLAUDE.md).

---

## Quick start

You need Python 3.11 or later and the Splunk Enterprise `.tgz` for Linux.

**1. Install** (private repository: sign in to GitHub first)

```bash
pipx install "git+https://github.com/sathyadhasan20/splunk-deployment-automation.git@v0.2.0"
```

No git on the machine? Download the `.whl` from
[Releases](https://github.com/sathyadhasan20/splunk-deployment-automation/releases)
and see [Installation](#installation).

**2. Start**

```bash
splunk-deployer --open
```

**3. Deploy.** In the browser at `http://localhost:8765`: create a project, add your
servers, run the connection phase, then start the deployment. The
[walkthrough](#walkthrough) shows every screen.

---

## Walkthrough

From an empty page to a running, validated deployment. The screenshots come from a
real run against seven test servers on `10.20.30.11` to `10.20.30.17`.

### Step 1. Create the project

Choose **New project** and enter the project name, the Splunk version, the install
path and the Splunk admin password. Splunk will run as the `splunk` user, not root.

![The Project tab of the setup wizard](docs/images/setup-project.png)

### Step 2. Set the requirements

Pick a profile: `production` uses Splunk's reference hardware, `lab` suits small
machines. Then adjust CPU, memory and free disk per role if the customer agreed
other numbers. Every server is measured against these in the connection phase.

![The Requirements tab: thresholds per role](docs/images/setup-requirements.png)

### Step 3. Add the servers and their roles

Add each server with its address, a short name and one or more roles. Click a role
to switch it on or off. To add many servers at once, paste a list in the form
`address, name, role;role`.

![The Inventory tab: seven servers with their roles](docs/images/setup-inventory.png)

### Step 4. Enter the logins

Enter the shared SSH login once. For any server that differs, switch its row to
**Own login** and give it its own user, port, password or private key, and sudo
password. Passwords are stored encrypted and are never shown again.

![The Credentials tab: five servers on the shared login, two with their own](docs/images/setup-logins.png)

On the **Cluster** tab set the cluster label, replication factor, search factor and
secret. On the **Package** tab give the path of the Splunk `.tgz` on the machine
running the tool, and optionally its checksum and a licence file.

### Step 5. Review

The Review tab lists anything that would stop a run, shows the order in which the
roles will be configured, and confirms which login and which requirements apply to
each server. Nothing has been contacted yet.

![The Review tab: setup is valid, role order, login and requirement per server](docs/images/setup-review.png)

### Step 6. Run the connection phase

Open **Connection** and choose **Run connection phase**. The tool logs in to every
server, checks it, and copies the package. Each cell updates live, and the copy
shows its progress per server. Nothing is installed in this phase.

![Connection phase in progress: access and checks done, package copy at 39 percent](docs/images/connection-running.png)

### Step 7. Review warnings and sign off

Open any amber or red cell to see exactly what was measured and which rule it was
compared with. A failure has to be fixed on the server. A warning can be accepted:
write the reason and choose **Sign off**. The reason is kept in the run record and
printed in the report.

![A prerequisite result opened: two warnings to sign off, with every check and its measured value](docs/images/connection-signoff.png)

### Step 8. Start the deployment

Open **Deployment**. It stays locked until every server has passed or been signed
off. Use **Dry run** to read every command first, then **Start deployment** and confirm.

![The confirmation asked before a deployment starts](docs/images/deployment-confirm.png)

The run view shows each step as it happens. Roles are configured in dependency
order: here the cluster manager is done, and the indexers are joining the cluster.

![Deployment in progress at step 7, configure roles](docs/images/deployment-running.png)

### Step 9. Read the result

When the run ends, every cell shows what happened on that server in that step.
Open a cell for the details, and use the live log underneath to read the exact
commands and their output. Passwords and secrets appear as `****`.

![A finished deployment: every step changed on every server, one validation warning to review](docs/images/deployment-finished.png)

![The detail of one server's role configuration, with the command log below](docs/images/deployment-detail-log.png)

### Step 10. Troubleshoot from the page

The **SSH** button beside each server opens a shell on it, using the login the
project holds. If that login is refused, you can type another one for that session
only. Each session is listed under Run history with a transcript of what the server
printed. Keystrokes are not recorded.

![An SSH terminal on the cluster manager, opened from the deployment page](docs/images/terminal.png)

### Step 11. Hand over the report

Every run has a **Report** page and a **PDF** with the same content: the overall
result, key facts, the result by server and step, what needs attention, the
warnings that were signed off, time per step, server facts, detail per server and
every command that was run.

<table>
  <tr>
    <td width="56%"><img src="docs/images/report-page.png" alt="The report as a web page"></td>
    <td width="44%"><img src="docs/images/report-pdf.png" alt="The same report as a PDF"></td>
  </tr>
  <tr>
    <td align="center"><sub>Report page</sub></td>
    <td align="center"><sub>PDF</sub></td>
  </tr>
</table>

**Run history** keeps every run and every terminal session, each with its report,
PDF and debug bundle.

![Run history: runs with their reports, and terminal sessions with transcripts](docs/images/run-history.png)

---

## Installation

**On the machine that runs the tool** (your laptop or a jump host): Windows, Linux
or macOS with Python 3.11 or later, and network access to every server's SSH port.

**On the servers:** Linux on x86-64 with SSH, and a login that is root or can use
`sudo`. Nothing else. No agent is installed.

This repository is private, so sign in to GitHub before any of the options below.

<details open>
<summary><b>Option 1: from a release file (no git needed)</b></summary>

<br>

1. Open [Releases](https://github.com/sathyadhasan20/splunk-deployment-automation/releases)
   and download `splunk_deployer-0.2.0-py3-none-any.whl`.
2. Install it into its own environment.

**Windows (PowerShell)**

```powershell
py -m venv "$HOME\.splunk-deployer\venv"
& "$HOME\.splunk-deployer\venv\Scripts\python.exe" -m pip install "$HOME\Downloads\splunk_deployer-0.2.0-py3-none-any.whl"
& "$HOME\.splunk-deployer\venv\Scripts\splunk-deployer.exe" --open
```

**Linux or macOS**

```bash
python3 -m venv ~/.splunk-deployer/venv
~/.splunk-deployer/venv/bin/pip install ~/Downloads/splunk_deployer-0.2.0-py3-none-any.whl
~/.splunk-deployer/venv/bin/splunk-deployer --open
```

</details>

<details>
<summary><b>Option 2: straight from GitHub with pipx</b></summary>

<br>

```bash
pipx install "git+https://github.com/sathyadhasan20/splunk-deployment-automation.git@v0.2.0"
splunk-deployer --open
```

No `pipx`? `python -m pip install --user pipx` adds it. Leave out `@v0.2.0` to get
the newest code on the main branch.

</details>

<details>
<summary><b>Option 3: from a checkout, with the installer script</b></summary>

<br>

```bash
git clone https://github.com/sathyadhasan20/splunk-deployment-automation.git
cd splunk-deployment-automation
bash scripts/install.sh            # Linux, macOS, WSL
```

```powershell
.\scripts\install.ps1              # Windows
```

Both scripts make a private Python environment in `~/.splunk-deployer/venv` and
install nothing system-wide. They also accept a release file:
`bash scripts/install.sh path/to/file.whl`.

</details>

<details>
<summary><b>A machine with no internet</b></summary>

<br>

On a connected machine with the same operating system and Python version:

```bash
pip download splunk_deployer-0.2.0-py3-none-any.whl -d bundle
```

Copy the `bundle` folder across, then:

```bash
pip install --no-index --find-links bundle splunk-deployer
```

</details>

<details>
<summary><b>Run it as a service on a Linux jump host</b></summary>

<br>

`packaging/splunk-deployer.service` is a systemd user unit that keeps the tool
running. The steps are at the top of that file. Reach it from your own computer
through an SSH tunnel:

```bash
ssh -L 8765:127.0.0.1:8765 you@jump-host
```

</details>

**Upgrade:** install the newer release the same way; your data is kept.
**Remove:** delete `~/.splunk-deployer/venv`, or run `pipx uninstall splunk-deployer`.

---

## Reference

### Command line

```text
splunk-deployer [--host ADDR] [--port N] [--data-dir DIR] [--allow-host NAME] [--open] [--version]
```

| Option | Default | Meaning |
|---|---|---|
| `--host` | `127.0.0.1` | Address to listen on. Read [Security](#security) before changing it |
| `--port` | `8765` | Port to listen on |
| `--data-dir` | `~/.splunk-deployer` | Where projects, logs and the encryption key are kept |
| `--allow-host` | none | A DNS name people will use to reach the tool. Repeat for several |
| `--open` | off | Open the browser after starting |
| `--version` | | Print the version and exit |

### Environment variables

| Variable | Meaning |
|---|---|
| `SPLUNK_DEPLOYER_DATA` | Data folder, if `--data-dir` is not given |
| `SPLUNK_DEPLOYER_PASSPHRASE` | Derive the encryption key from this passphrase instead of keeping a key file |
| `SPLUNK_DEPLOYER_ALLOWED_HOSTS` | Comma-separated DNS names the tool answers to |

### Supported roles

| Role | What the tool configures |
|---|---|
| Indexer | Joins the indexer cluster as a peer; enables receiving on port 9997 |
| Cluster manager | Manager mode with your replication factor, search factor and label |
| Search head | Attached to the indexer cluster |
| License manager | Installs your licence file; other servers are pointed at it |
| Monitoring console | Attached to the cluster and given every other server as a search peer |
| Deployment server | Heavy forwarders are pointed at it |
| Heavy forwarder | `outputs.conf` to the indexers, in the app you name |

Search head clusters, multisite clusters and SmartStore are not built yet.

### What the prerequisite check looks at

<details>
<summary>Show the full list</summary>

<br>

| Check | Rule | If it is not met |
|---|---|---|
| Operating system | On Splunk's support list for the version | Warning or failure, your choice |
| Architecture | x86-64 | Failure |
| CPU instruction sets | AVX, SSE4.2 and AES-NI present | Failure |
| Logical CPUs | At least your threshold for the server's roles | Failure (`production`) or warning (`lab`) |
| Memory | At least your threshold | Failure (`production`) or warning (`lab`) |
| Free disk on the install mount | At least your threshold | Failure |
| Free disk on `/tmp` | Twice the size of the package | Failure |
| File system | ext3, ext4, XFS or btrfs | Warning |
| Existing Splunk | None, or one this tool installed | Failure: the tool never overwrites a foreign install |
| Splunk ports | 8089 and 8000 free, plus 9997 and 9887 on indexers | Failure |
| Clock | Synchronised | Warning |
| systemd | Present | Warning (falls back to init.d) |
| Network paths | Every path the roles need between servers is not blocked | Failure |
| Transparent huge pages, SELinux, firewalld | Reported for information | |

</details>

### Your data

Everything the tool keeps is in one folder, `~/.splunk-deployer` by default.

| Item | Content |
|---|---|
| `deployer.db` | Projects, runs, results, sign-offs. Secrets inside are encrypted |
| `vault.key` | The encryption key. Without it the stored secrets cannot be read |
| `runs/` | One folder per run: every event, and a transcript per server |
| `terminals/` | Terminal transcripts |

Back the folder up as a whole.

---

## Security

The tool has **no login of its own**. Anyone who can open the page can deploy and
open shells with the stored logins. It protects you in these ways:

- It listens on your machine only, and answers only as `localhost` or an IP address.
- A page from another website cannot change anything in it, watch a run, or open a terminal.
- Secrets are encrypted on disk and masked in every log, report and bundle.
- SSH host keys are remembered on first contact. A changed key is refused until you accept it.

What you should do:

- Keep it on `127.0.0.1`. On a jump host, use an SSH tunnel rather than exposing the port.
- Use `--host 0.0.0.0` only on a network where every user is trusted.
- Delete a project when the engagement ends. That removes its stored logins.

More in [SECURITY.md](SECURITY.md).

## Troubleshooting

| What you see | What to do |
|---|---|
| "is not an address this tool answers to" | Open it by IP address or `localhost`, or start it with `--allow-host <name>` |
| "SSH login was rejected" | Check the user and password or key on the Credentials tab. The terminal lets you try another login without saving it |
| "cannot use sudo" | Add the user to sudoers, or enter the sudo password for that login |
| "The SSH host key of ... changed" | If the server was rebuilt on purpose, open the red cell and choose **Accept the new host key**. If not, stop and find out what is answering |
| A prerequisite warning you accept | Open the amber cell, write the reason, choose **Sign off** |
| "does not exist on the machine running this tool" | The package, licence and key paths are read on the machine that runs the tool, not on the machine your browser is on |
| A run was interrupted | Start it again. Finished work is detected and skipped |
| Something else | Download the run's **Debug bundle**: every command and its output, with secrets removed |

---

## Status and roadmap

| Area | State |
|---|---|
| SSH access, sudo, checks, package copy, install, start, boot-start | Tested on real Oracle Linux 9 hosts, with a stand-in package in place of Splunk |
| Role configuration and validation (steps 7 and 8) | Not yet run against real Splunk Enterprise |
| Running the tool on Windows | Automated tests and the installer are set up to run on Windows in CI. A full deployment from Windows has not been done |

Planned next, in order:

1. A full run against real Splunk Enterprise 10.0, and any corrections it calls for.
2. Automatic switch of the monitoring console to distributed mode.
3. Search head clustering and multisite indexer clusters.
4. TLS certificates for Splunk Web and the management port.
5. Upgrade of an existing installation, and an uninstall action.
6. A login for the tool itself.

## For developers

```bash
git clone https://github.com/sathyadhasan20/splunk-deployment-automation.git
cd splunk-deployment-automation
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q
splunk-deployer
```

| Path | Content |
|---|---|
| `splunk_deployer/main.py` | The API and the deployment gate |
| `splunk_deployer/engine/` | The run engine and the SSH transport |
| `splunk_deployer/steps/` | The eight steps |
| `splunk_deployer/web/` | The page |
| `tests/` | Tests that need no server |
| [CLAUDE.md](CLAUDE.md) | The full technical guide, for AI assistants and human maintainers |
| [CHANGELOG.md](CHANGELOG.md) | Changes per version |

**To release a version:** set `__version__` in `splunk_deployer/__init__.py`, add a
section to `CHANGELOG.md`, commit, then push a tag such as `v0.2.1`. GitHub Actions
builds the release file and attaches it to a new release.

## Credits and licence

Built with FastAPI, Uvicorn, AsyncSSH, Pydantic, cryptography, Jinja2 and ReportLab.
The terminal uses [xterm.js](https://xtermjs.org) (MIT licence), shipped in
`splunk_deployer/web/vendor/xterm` with its licence file.

Splunk is a trademark of Splunk LLC. This tool is not a Splunk product. You need
your own Splunk Enterprise package and licence.

This is a private repository. No licence to copy or redistribute has been granted.
