# Splunk Deployer

[![Tests](https://github.com/sathyadhasan20/splunk-deployment-automation/actions/workflows/tests.yml/badge.svg)](https://github.com/sathyadhasan20/splunk-deployment-automation/actions/workflows/tests.yml)

A web tool that takes a list of Linux servers to a running, validated Splunk
Enterprise deployment over SSH. You enter the servers and their roles in a browser;
the tool checks them, installs Splunk, configures each role and shows every step
live, with a full log and a PDF report at the end.

![The deployment page: steps on the left, one row per server, live status in each cell](docs/images/deployment-run.jpg)

## Contents

- [What it does](#what-it-does)
- [Status](#status)
- [Requirements](#requirements)
- [Install](#install)
- [Start, upgrade, remove](#start-upgrade-remove)
- [How to use it](#how-to-use-it)
- [Terminal and reports](#terminal-and-reports)
- [Your data](#your-data)
- [Security](#security)
- [Troubleshooting](#troubleshooting)
- [Development](#development)

## What it does

| Phase | Steps | Touches the servers? |
|---|---|---|
| **0. Requirements and inventory** | Project, thresholds per role, servers and roles, cluster settings, logins, package | No |
| **1. Connection** | 1. Access check · 2. Prerequisite check · 3. Copy package to `/tmp` | Reads only, plus the package copy |
| **2. Deployment** | 4. Install · 5. Start · 6. Enable boot-start · 7. Configure roles · 8. Validate | Yes |

- **Roles:** indexer (cluster peer), cluster manager, search head, license manager,
  monitoring console, deployment server, heavy forwarder.
- **Checks before anything is installed:** operating system, CPU count and
  instruction sets, memory, free disk, file system, ports, clock, existing Splunk,
  and every network path the roles need between servers.
- **A gate between the phases:** deployment stays locked until every server has
  passed, or its warnings have been signed off with a written reason.
- **Safe to run again:** every step checks first. Finished work is left alone.
- **Dry run:** lists every command the deployment would run, and changes nothing.
- **One failed server does not stop the rest.** It is blocked; the others continue.
- **Logins per server:** one shared login, and an own login for any server that differs.
- **SSH terminal in the page**, to look into a server without leaving the tool.
- **Everything is recorded:** each command and its output, per server, with secrets
  masked. Every run has a report page, a PDF and a debug bundle.

## Status

Version 0.2.0. Read this before relying on it.

| Area | State |
|---|---|
| SSH access, sudo, checks, package copy, install, start, boot-start | Tested on real Oracle Linux 9 hosts with a stand-in package |
| Role configuration and validation (steps 7 and 8) | **Not yet run against real Splunk Enterprise.** Treat the first real run as a test, on a lab system |
| Running the tool on Windows | CI is set up to run the tests and the installer on Windows (see the badge above). A full deployment from Windows has not been done |

The details are in [CLAUDE.md](CLAUDE.md), section 2.

## Requirements

**The machine that runs the tool** (your laptop or a jump host):

- Windows, Linux or macOS, with Python 3.11 or later
- Network access to every server on its SSH port
- The Splunk Enterprise `.tgz` package for Linux, as a file on that machine

**The servers:**

- Linux on x86-64 with SSH
- A login that is root or can use `sudo`, by password or by SSH key
- Hardware and operating system that meet the thresholds you set in the project

Nothing is installed on the servers except Splunk itself.

## Install

This repository is private, so each option needs you to be signed in to GitHub.

### Option 1: from a release file (no git needed)

1. Open [Releases](https://github.com/sathyadhasan20/splunk-deployment-automation/releases)
   and download `splunk_deployer-<version>-py3-none-any.whl`.
2. Install it:

   **Windows (PowerShell)**

   ```powershell
   py -m venv "$HOME\.splunk-deployer\venv"
   & "$HOME\.splunk-deployer\venv\Scripts\python.exe" -m pip install "$HOME\Downloads\splunk_deployer-0.2.0-py3-none-any.whl"
   ```

   **Linux or macOS**

   ```bash
   python3 -m venv ~/.splunk-deployer/venv
   ~/.splunk-deployer/venv/bin/pip install ~/Downloads/splunk_deployer-0.2.0-py3-none-any.whl
   ```

### Option 2: straight from GitHub (needs git)

```bash
pipx install "git+https://github.com/sathyadhasan20/splunk-deployment-automation.git@v0.2.0"
```

No `pipx`? `python -m pip install --user pipx` adds it. Leave out `@v0.2.0` to get
the newest code on the main branch.

### Option 3: from a checkout, with the installer

```bash
git clone https://github.com/sathyadhasan20/splunk-deployment-automation.git
cd splunk-deployment-automation
bash scripts/install.sh            # Linux, macOS, WSL
```

```powershell
.\scripts\install.ps1              # Windows
```

Both installers make a private Python environment in `~/.splunk-deployer/venv`
and install nothing system-wide. They also accept a release file:
`bash scripts/install.sh path/to/file.whl`.

### A machine with no internet

On a connected machine with the same operating system and Python version:

```bash
pip download splunk_deployer-0.2.0-py3-none-any.whl -d bundle
```

Copy the `bundle` folder across, then:

```bash
pip install --no-index --find-links bundle splunk-deployer
```

## Start, upgrade, remove

Start it, and open the address it prints:

| Installed with | Command |
|---|---|
| Option 1, Windows | `& "$HOME\.splunk-deployer\venv\Scripts\splunk-deployer.exe" --open` |
| Option 1, Linux or macOS | `~/.splunk-deployer/venv/bin/splunk-deployer --open` |
| Option 2 | `splunk-deployer --open` |
| Option 3 | `splunk-deployer --open` (Linux) or `& "$HOME\.splunk-deployer\splunk-deployer.cmd" --open` (Windows) |

It listens on `http://localhost:8765` and only on your own machine. Stop it with Ctrl+C.

| Option | Meaning |
|---|---|
| `--port 8765` | Port to listen on |
| `--host 127.0.0.1` | Address to listen on. See [Security](#security) before changing it |
| `--data-dir DIR` | Where projects and logs are kept. Default: `.splunk-deployer` in your home folder |
| `--allow-host NAME` | A DNS name people will use to reach the tool |
| `--open` | Open the browser after starting |
| `--version` | Print the version |

**Upgrade:** install the newer release the same way. Your data is kept.
**Remove:** delete `~/.splunk-deployer/venv` (or `pipx uninstall splunk-deployer`).
Your projects and logs stay in `~/.splunk-deployer` until you delete that folder.

## How to use it

1. **New project.** Enter the project name, Splunk version, install path and the
   Splunk admin password.
2. **Requirements.** Pick the `production` profile (Splunk's reference hardware)
   or `lab` (small machines; CPU and memory misses become warnings), and adjust
   the numbers per role if the customer agreed others.
3. **Inventory.** Add each server with its address and roles, or paste a list:
   `address, name, role;role`.
4. **Cluster.** Label, replication factor, search factor, the cluster secret and the ports.
5. **Credentials.** Enter the shared login. For any server that differs, switch
   its row to "Own login" and enter its user, port, password or key, and sudo password.
6. **Package.** The path of the Splunk `.tgz` on the machine running the tool, and
   optionally its checksum and a licence file.
7. **Review.** The tool lists anything that would stop a run, and the order in
   which roles will be configured.
8. **Connection phase.** Run it. Open any amber or red cell to see why. Fix the
   server and re-run the failed ones, or sign off a warning with a reason.
9. **Deployment phase.** Try the dry run to read every command first, then start
   the deployment and confirm.
10. **Report.** Download the PDF for the customer and keep the debug bundle.

## Terminal and reports

The **SSH** button next to each server opens a shell on it from the page, using
the login the project holds for that server. If that login is refused, you can
type another one for that session only; it is not saved. Each session is listed
under Run history with a transcript of what the server printed. Keystrokes are
not recorded.

![A terminal on a server, opened from the deployment page](docs/images/terminal.jpg)

Each run has a **Report** (web page) and a **PDF** with the same content: overall
result, key facts, result by server and step, what needs attention, warnings
signed off, time per step, server facts, detail per server and every command run.

![The top of a deployment report](docs/images/report.jpg)

## Your data

Everything the tool keeps is in one folder, `~/.splunk-deployer` by default:

| Item | Content |
|---|---|
| `deployer.db` | Projects, runs, results, sign-offs. Secrets inside are encrypted |
| `vault.key` | The encryption key. Without it the stored secrets cannot be read |
| `runs/` | One folder per run: every event, and a transcript per server |
| `terminals/` | Terminal transcripts |

Back the folder up as a whole. To keep the key off the disk, set
`SPLUNK_DEPLOYER_PASSPHRASE` before starting; the key is then derived from it each time.

## Security

The tool has **no login of its own**. Anyone who can open the page can deploy and
open shells with the stored logins. So:

- It listens on your machine only, and answers only as `localhost` or an IP address.
- On a jump host, keep it that way and use a tunnel:
  `ssh -L 8765:127.0.0.1:8765 you@jump-host`, then open `http://localhost:8765`.
- `--host 0.0.0.0` exposes it to the network. Use it only where every user is trusted.

More in [SECURITY.md](SECURITY.md).

## Troubleshooting

| What you see | What to do |
|---|---|
| "is not an address this tool answers to" | Open it by IP address or `localhost`, or start it with `--allow-host <name>` |
| "SSH login was rejected" | Check the user and password or key on the Credentials tab. The terminal lets you try another login without saving it |
| "cannot use sudo" | Add the user to sudoers, or enter the sudo password for that login |
| "The SSH host key of ... changed" | If the server was rebuilt on purpose, open the red cell and choose "Accept the new host key". If not, stop and find out what is answering |
| A prerequisite warning you accept | Open the amber cell, give a reason, sign off |
| "does not exist on the machine running this tool" | The package, licence or key path is read on the machine that runs the tool, not on your browser's machine |
| A run was interrupted | Start it again. Finished work is detected and skipped |

For anything else, download the run's **Debug bundle**: it holds every command
and its output, with secrets removed.

## Development

```bash
git clone https://github.com/sathyadhasan20/splunk-deployment-automation.git
cd splunk-deployment-automation
python -m venv .venv && . .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest -q
splunk-deployer
```

[CLAUDE.md](CLAUDE.md) is the full technical guide: architecture, the workflow in
detail, the data model, the API, the rules for changes, and the plan. It is
written for AI assistants and human maintainers alike. Changes per version are in
[CHANGELOG.md](CHANGELOG.md).

**To release a version:** set `__version__` in `splunk_deployer/__init__.py`, add
a section to `CHANGELOG.md`, commit, then:

```bash
git tag v0.2.1 && git push origin v0.2.1
```

GitHub Actions builds the release file and attaches it to a new release.

## Third-party software

Python packages installed with the tool: FastAPI, Uvicorn, AsyncSSH, bcrypt,
Pydantic, cryptography, Jinja2 and ReportLab. The terminal uses
[xterm.js](https://xtermjs.org) (MIT licence), shipped in
`splunk_deployer/web/vendor/xterm` with its licence file.

Splunk is a trademark of Splunk LLC. This tool is not a Splunk product. You need
your own Splunk Enterprise package and licence.

## Licence

Private repository. No licence to copy or redistribute has been granted.
