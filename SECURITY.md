# Security

## What the tool holds

Splunk Deployer stores SSH logins, sudo passwords, the Splunk admin password and
the cluster secret for each project. With them it can run commands as root on
every server in the inventory.

## How it is protected

- **No login of its own.** Access is controlled by where it listens. By default
  that is this machine only (`127.0.0.1`).
- **Address check.** It answers only when addressed as `localhost`, by IP address,
  or by a name given with `--allow-host`. A web page elsewhere cannot reach it
  through a DNS name it controls.
- **Same-site WebSockets.** Live run events and the terminal refuse connections
  opened by a page from another site. The terminal also needs a one-time ticket.
- **Secrets encrypted on disk** with a key in the data folder, or with a key
  derived from `SPLUNK_DEPLOYER_PASSPHRASE` that is never written to disk.
- **Secrets masked** in every log, transcript, report and debug bundle.
- **SSH host keys pinned** on first contact. A changed key is refused.

## What you must do

- Keep it on `127.0.0.1`. On a jump host, reach it through an SSH tunnel:
  `ssh -L 8765:127.0.0.1:8765 you@jump-host`.
- If you start it with `--host 0.0.0.0`, anyone who can reach the port can deploy
  and open shells. Do that only on a network where every user is trusted.
- Protect the data folder (`~/.splunk-deployer`). It holds the encryption key.
- Use `SPLUNK_DEPLOYER_PASSPHRASE` on shared machines, so the key is not on disk.
- Delete a project when the engagement ends. That removes its stored logins.
  Run logs stay in the data folder until you delete them.

## Reporting a problem

Open a private issue in this repository, or contact the repository owner directly.
Do not include real customer addresses, logins or logs.
