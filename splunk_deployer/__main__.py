"""Command line entry point:  splunk-deployer [--port 8765] [--host 127.0.0.1] [--data-dir DIR] [--allow-host NAME] [--open]"""
from __future__ import annotations

import argparse
import os
import threading
import webbrowser

import uvicorn

from . import __version__
from .main import default_data_dir


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="splunk-deployer",
        description="Web tool that deploys Splunk Enterprise to Linux servers over SSH.",
    )
    parser.add_argument("--version", action="version", version=f"splunk-deployer {__version__}")
    # The tool holds server credentials and has no login of its own, so it
    # listens on this machine only unless told otherwise.
    parser.add_argument("--host", default="127.0.0.1", help="Address to listen on. Default: 127.0.0.1 (this machine only).")
    parser.add_argument("--port", type=int, default=8765, help="Port to listen on. Default: 8765.")
    parser.add_argument(
        "--data-dir", metavar="DIR",
        help="Folder for projects, run logs and the encryption key. "
             "Default: the SPLUNK_DEPLOYER_DATA variable, or .splunk-deployer in your home folder.",
    )
    parser.add_argument(
        "--allow-host", action="append", default=[], metavar="NAME",
        help="A DNS name people will type to reach the tool, for example jump01.example.com. "
             "IP addresses and localhost always work. Repeat for several names.",
    )
    parser.add_argument("--open", action="store_true", help="Open the tool in the default browser after starting.")
    args = parser.parse_args()

    if args.data_dir:
        os.environ["SPLUNK_DEPLOYER_DATA"] = args.data_dir
    if args.allow_host:
        known = [h for h in os.environ.get("SPLUNK_DEPLOYER_ALLOWED_HOSTS", "").split(",") if h.strip()]
        os.environ["SPLUNK_DEPLOYER_ALLOWED_HOSTS"] = ",".join(known + args.allow_host)

    shown = "localhost" if args.host in ("127.0.0.1", "0.0.0.0", "::", "::1") else args.host
    url = f"http://{shown}:{args.port}"
    print(f"Splunk Deployer {__version__}")
    print(f"  Open:  {url}")
    print(f"  Data:  {default_data_dir().resolve()}")
    if args.host not in ("127.0.0.1", "::1", "localhost"):
        print("  Note:  the tool has no login of its own. Anyone who can reach this address can use it.")
    print("  Stop:  Ctrl+C")
    if args.open:
        threading.Timer(1.5, webbrowser.open, args=(url,)).start()
    uvicorn.run("splunk_deployer.main:create_app", factory=True, host=args.host, port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
