"""Fetch the terminal emulator used by the in-portal SSH terminal into web/vendor/xterm.

xterm.js (MIT licence) is shipped inside the tool so the terminal works at customer
sites with no internet. Run this again only to move to a newer version:

    python tools/fetch_xterm.py

Each package is taken from the npm registry at the pinned version below and checked
against the SHA-512 the registry publishes for it before anything is written.
"""
import base64
import hashlib
import io
import json
import tarfile
import urllib.request
from pathlib import Path

PACKAGES = {
    "@xterm/xterm": ("5.5.0", {"package/lib/xterm.js": "xterm.js", "package/css/xterm.css": "xterm.css", "package/LICENSE": "LICENSE"}),
    "@xterm/addon-fit": ("0.10.0", {"package/lib/addon-fit.js": "addon-fit.js"}),
}
TARGET = Path(__file__).resolve().parent.parent / "splunk_deployer" / "web" / "vendor" / "xterm"


def get(url: str) -> bytes:
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fetch-xterm"}), timeout=60) as r:
        return r.read()


def main() -> None:
    TARGET.mkdir(parents=True, exist_ok=True)
    versions = {}
    for name, (version, files) in PACKAGES.items():
        meta = json.loads(get(f"https://registry.npmjs.org/{name}/{version}"))
        algo, _, want = meta["dist"]["integrity"].partition("-")
        blob = get(meta["dist"]["tarball"])
        have = base64.b64encode(hashlib.new(algo, blob).digest()).decode()
        if have != want:
            raise SystemExit(f"{name}@{version}: checksum mismatch, nothing written")
        with tarfile.open(fileobj=io.BytesIO(blob), mode="r:gz") as tar:
            for member, out in files.items():
                data = tar.extractfile(member).read()
                (TARGET / out).write_bytes(data)
                print(f"{name}@{version}  {out}  {len(data):,} bytes")
        versions[name] = {"version": version, "licence": meta.get("license", ""), "integrity": meta["dist"]["integrity"]}
    (TARGET / "VERSIONS.json").write_text(json.dumps(versions, indent=2) + "\n")


if __name__ == "__main__":
    main()
