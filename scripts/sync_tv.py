"""Install newly signed home builds on one paired TV when Karaoke is closed.

Run from a user LaunchAgent with a private JSON config path as its argument.
Required keys are apk, adb, tools (SDK build-tools directory), device (ADB
endpoint), serial, signer (SHA-256 of the paired APK certificate) and package.
Set timeout_seconds in the config if a command needs longer than 120 seconds.
The LaunchAgent's WatchPaths points to the local APK. StartInterval controls
retry frequency. A successful hash is remembered next to the private config.
"""

import hashlib
import json
import logging
import re
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("karaoke.tv")


def installed(dump):
    match = re.search(r"\bversionCode=(\d+)\b", dump)
    if not match:
        raise ValueError("The paired app is missing. Install the local version on the TV first.")
    return int(match[1])


def update(config, run):
    """Only a newer build of this app, signed by our local key, on the expected TV."""
    apk = config["apk"]
    tools = Path(config["tools"])
    certificate = run(str(tools / "apksigner"), "verify", "--print-certs", apk)
    signers = re.findall(r"certificate SHA-256 digest: ([0-9a-fA-F]+)", certificate)
    if {s.lower() for s in signers} != {config["signer"].lower()}:
        raise ValueError("Wrong APK signing certificate. Rebuild with your local key.")
    package = config["package"]
    info = run(str(tools / "aapt"), "dump", "badging", apk)
    match = re.search(r"package: name='([^']+)' versionCode='(\d+)'", info)
    if not match or match[1] != package:
        raise ValueError("Wrong Android package. Use the paired home build.")
    version = int(match[2])
    adb, device = config["adb"], config["device"]
    run(adb, "connect", device)

    def tv(*args):
        return run(adb, "-s", device, *args)

    if not config["serial"] or tv("shell", "getprop", "ro.serialno").strip() != config["serial"]:
        raise ValueError("TV identity mismatch. Check the saved address and pairing.")
    current = installed(tv("shell", "dumpsys", "package", package))
    if current >= version:
        return "TV is up to date"
    activity = tv("shell", "dumpsys", "activity", "activities")
    foreground = [line for line in activity.splitlines() if "ResumedActivity" in line]
    if not foreground or any(package in line for line in foreground):
        raise ValueError("Waiting until Karaoke is closed and the TV is available.")
    if "Success" not in tv("install", "--user", "0", "-r", apk):
        raise ValueError("TV installation failed. Check free space and the app signature.")
    if installed(tv("shell", "dumpsys", "package", package)) != version:
        raise ValueError("TV installation could not be verified. Check the installed version.")
    return "TV updated"


def main(path):
    state = path.with_suffix(".status")
    cfg = json.loads(path.read_text())
    digest = hashlib.sha256(Path(cfg["apk"]).read_bytes()).hexdigest()
    if state.exists() and state.read_text() == digest:
        return

    def run(*args):
        return subprocess.run(args, capture_output=True, text=True, check=True,
                              timeout=cfg.get("timeout_seconds", 120)).stdout

    result = update(cfg, run)
    state.write_text(digest)
    print(result)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    try:
        main(Path(sys.argv[1]))
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, ValueError) as exc:
        reason = str(exc) if type(exc) is ValueError else (
            "TV update pending. Check the local build, connection and pairing.")
        log.error("%s Will retry at the next check.", reason,
                  extra={"cause": type(exc).__name__, "fallback": True})
        sys.exit(1)
