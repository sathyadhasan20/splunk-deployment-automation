# Changelog

## 0.2.0

First packaged release.

- **Setup:** project, requirement thresholds per role, inventory with roles,
  cluster settings, package and licence file, and a review that checks the
  inventory rules before anything is contacted.
- **Logins per server:** a shared login plus an optional own login for any
  server (user, port, password or key with passphrase, sudo password).
- **Connection phase:** access check, prerequisite check and package copy with
  checksum verification. Deployment stays locked until every server passes or
  its warnings are signed off with a reason.
- **Deployment phase:** install as a non-root user, first start, boot-start under
  systemd, role configuration in dependency order, and validation.
- **Live view:** step timeline, server grid, overall progress and command log,
  updated as the run happens. Dry run lists every command without changing anything.
- **SSH terminal in the page** for troubleshooting a server, with a recorded transcript.
- **Reports:** web page, PDF and JSON for every run, plus a debug bundle.
- **Safety:** secrets encrypted on disk and masked in all output, SSH host keys
  pinned on first contact (a rebuilt server's new key can be accepted from the
  page), the tool answers only to localhost, IP addresses and allowed names, and
  refuses changes that come from a page on another site.
- **Packaging:** `splunk-deployer` command, installers for Linux and Windows,
  tests on both in CI, and a release workflow that builds the installable file.

Not yet proven against real Splunk Enterprise: the role configuration and
validation steps. See CLAUDE.md, section 2.
