"""Mac Studio release coordinator. See scripts/dorna-updates.md for setup and recovery."""

import base64
import hashlib
import json
import logging
import os
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

SOURCE = "smart-voices"
CONSUMERS = {"readly": "dorna.json", "karaoke": "karaoke/static/dorna.json"}
ZIP = "dorna-android-arm64.zip"
RECORD = "dorna.json"
DMG = "smart-voices-macos-arm64.dmg"
HOME = Path.home() / "Library/Application Support"
ROOT = HOME / "Dorna Updates"
APP = Path("/Applications/Smart Voices.app")
EXEC = Path("Contents/MacOS/smart-voices")
MODELS = {"pocket-farsi-v2": "pocket-farsi-v2.onnx", "tiny-ava-v2": "tiny-ava-v2.onnx"}


class Waiting(Exception):
    """A normal pending deployment. Retry next time without replacing anything."""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def version(tag):
    require(re.fullmatch(r"v\d+\.\d+\.\d+", tag), "Invalid release tag")
    return tuple(map(int, tag[1:].split(".")))


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path, record):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
    tmp.replace(path)


def run(*cmd, cwd=ROOT, body=None):
    # Never include arguments, response bodies, signing data or device IDs in error reports.
    proc = subprocess.run(
        cmd, cwd=cwd, text=True, input=body, capture_output=True, timeout=CFG["timeout"]
    )
    if proc.returncode:
        raise RuntimeError(f"{Path(cmd[0]).name} returned {proc.returncode}")
    return proc.stdout.strip()


def api(repo, url, body=None):
    args = ["gh", "api", f"repos/saostad/{repo}/{url}"]
    if body is not None:
        args.extend(["--method", "PUT", "--input", "-"])
    return json.loads(run(*args, body=json.dumps(body) if body is not None else None))


def release(repo):
    info = api(repo, "releases/latest")
    version(info["tag_name"])
    sha = info["target_commitish"]
    require(re.fullmatch("[0-9a-f]{40}", sha), "Release must target a commit")
    check(repo, sha)
    return info


def check(repo, sha):
    jobs = api(repo, f"commits/{sha}/check-runs")["check_runs"]
    if not jobs or any(job["status"] != "completed" for job in jobs):
        raise Waiting(f"Waiting for {repo} checks on {sha[:10]}")
    require(
        all(job["conclusion"] == "success" for job in jobs),
        f"Check failed or skipped in {repo} on {sha[:10]}. Inspect Actions.",
    )


def download(info, name, folder):
    asset = next(a for a in info["assets"] if a["name"] == name)
    target = folder / name
    expected = asset["digest"]
    if not target.exists() or "sha256:" + digest(target) != expected:
        tmp = target.with_suffix(".part")
        run("curl", "-fsSL", "--proto", "=https", "-o", tmp, asset["browser_download_url"])
        require("sha256:" + digest(tmp) == expected, f"Incorrect download for {name}")
        tmp.replace(target)
    return target


def model(name, record):
    sha = record["sha256"]
    require(re.fullmatch("[0-9a-f]{64}", sha), "Invalid voice digest")
    directory = name if sha == record["original"] else name + "-" + sha
    path = HOME / "smart-voices/models" / directory / MODELS[name]
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".update")
        run("curl", "-fsSL", "--proto", "=https", "-o", tmp, record["url"])
        require(
            tmp.stat().st_size == record["size"] and digest(tmp) == sha,
            "New model failed verification",
        )
        tmp.replace(path)
    require(digest(path) == sha, f"Installed {name} SHA mismatch. Check the voice files.")
    return path


def build(source, out, sha):
    run("bash", "persian-core/android.sh", cwd=source)
    run(
        sys.executable,
        "persian-core/bundle.py",
        "pack",
        "persian-core/target/aarch64-linux-android/release/libdorna.so",
        sha,
        out,
        cwd=source,
    )
    run(
        "cargo",
        "build",
        "--locked",
        "--release",
        "--manifest-path",
        "persian-core/Cargo.toml",
        cwd=source,
    )
    models = json.loads((source / "assets/persian/models.json").read_bytes())
    os.environ["DORNA_CORE_ID"] = json.loads((out / RECORD).read_bytes())["core"]
    os.environ["ORT_DYLIB_PATH"] = str(APP / "Contents/MacOS/libonnxruntime.dylib")
    run(
        sys.executable,
        "persian-core/check.py",
        "persian-core/target/release/libdorna.dylib",
        "--pocket",
        model("pocket-farsi-v2", models["pocket-farsi-v2"]),
        "--ava",
        model("tiny-ava-v2", models["tiny-ava-v2"]),
        cwd=source,
    )


def prepare(info, folder):
    names = {a["name"] for a in info["assets"]}
    sha, tag = info["target_commitish"], info["tag_name"]
    if RECORD not in names:
        # Publish the receipt last. A network interruption can resume with the original zip.
        out = folder / "checked"
        if not out.exists():
            repo = Path(CFG["projects"]) / SOURCE
            require(
                run("git", "rev-parse", "main", cwd=repo) == sha,
                "Smart Voices main differs from the release. Verify the local checkout.",
            )
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                src = Path(tmp) / "src"
                archive = Path(tmp) / "src.tar"
                run("git", "archive", "-o", archive, sha, cwd=repo)
                with tarfile.open(archive) as tar:
                    tar.extractall(src, filter="data")
                build(src, Path(tmp) / "dist", sha)
                (Path(tmp) / "dist").rename(out)
        if ZIP in names:
            asset = next(a for a in info["assets"] if a["name"] == ZIP)
            require(asset["digest"] == "sha256:" + digest(out / ZIP), "Release zip conflict")
        for name in (ZIP, RECORD):
            if name not in names:
                run("gh", "release", "upload", tag, out / name, "-R", "saostad/smart-voices")
        info = api(SOURCE, "releases/tags/" + tag)
    pin = json.loads(download(info, RECORD, folder).read_bytes())
    require(
        pin["abi"] == 1 and pin["source"] == sha and re.fullmatch("[0-9a-f]{64}", pin["core"]),
        "Incompatible Dorna release",
    )
    bundle = download(info, ZIP, folder)
    require(digest(bundle) == pin["sha256"], "Mismatched Android bundle")
    with zipfile.ZipFile(bundle) as z:
        for name, expected in pin["files"].items():
            require(hashlib.sha256(z.read(name)).hexdigest() == expected, "Mixed Dorna assets")
        require(pin["core"].encode() in z.read("libdorna.so"), "Incorrect Android engine")
    return dict(pin, tag=tag)


def archive(bundle, sha):
    # The desktop project prunes versioned app releases. Readly builds must remain reproducible.
    name = f"dorna-android-arm64-{sha}.zip"

    def find():
        release = api(SOURCE, "releases/tags/dorna-android")
        return next((a for a in release["assets"] if a["name"] == name), None)

    item = find()
    if item is None:
        with tempfile.TemporaryDirectory(dir=bundle.parent) as tmp:
            path = Path(tmp) / name
            shutil.copyfile(bundle, path)
            run("gh", "release", "upload", "dorna-android", path, "-R", "saostad/smart-voices")
        item = find()
    require(item and item["digest"] == "sha256:" + sha, "Android archive conflict")


def local(path):
    url = CFG["api"] + "/v1/" + path
    with urllib.request.urlopen(url, timeout=CFG["timeout"]) as response:
        return json.load(response)


def stage(info, folder):
    dmg = download(info, DMG, folder)
    candidate = folder / APP.name
    with tempfile.TemporaryDirectory(dir=folder) as mount:
        run("hdiutil", "attach", dmg, "-readonly", "-nobrowse", "-mountpoint", mount)
        try:
            if candidate.exists():
                shutil.rmtree(candidate)
            run("ditto", Path(mount) / APP.name, candidate)
        finally:
            run("hdiutil", "detach", mount)
    for app, label in [(APP, "installed"), (candidate, "incoming")]:
        run("codesign", "--verify", "--deep", "--strict", app)
        run("codesign", "-d", "--extract-certificates=" + str(folder / label), app)
    require(
        digest(folder / "installed0") == digest(folder / "incoming0"),
        "Smart Voices signing certificate changed. Verify the publisher.",
    )
    return candidate


def app_version(app):
    data = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    return version("v" + data["CFBundleShortVersionString"])


def install(info, folder, pin):
    target = version(pin["tag"])
    current = app_version(APP)
    require(current <= target, "Refusing to downgrade Smart Voices")
    if current < target:
        if local("playback")["state"] != "idle":
            raise Waiting("Smart Voices is busy. Will install after playback.")
        new = stage(info, folder)
        require(
            app_version(new) == target and pin["core"].encode() in (new / EXEC).read_bytes(),
            "Mac release does not match Android",
        )
        if local("playback")["state"] != "idle":
            raise Waiting("Smart Voices is busy. Will install after playback.")
        previous = folder / "previous.app"
        require(not previous.exists(), "Check the Smart Voices backup before reinstalling")
        run(APP / EXEC, "quit")
        time.sleep(CFG["quit_seconds"])
        APP.rename(previous)
        try:
            new.rename(APP)
            run("open", "-g", "-a", APP)
            time.sleep(CFG["startup_seconds"])
            require(local("persian/revision")["core"] == pin["core"], "Mac activation failed")
        except Exception as error:
            logging.error("Smart Voices update failed, restoring previous version. fallback=true")
            if APP.exists():
                subprocess.run([APP / EXEC, "quit"], capture_output=True, timeout=CFG["timeout"])
                APP.rename(new)
            previous.rename(APP)
            run("open", "-g", "-a", APP)
            raise RuntimeError(
                "Smart Voices activation failed. Previous build restored."
            ) from error
    require(local("persian/revision")["core"] == pin["core"], "Active core mismatch")


def update_pin(repo, pin):
    path = "contents/" + CONSUMERS[repo]
    old = api(repo, path + "?ref=main")
    prior = json.loads(base64.b64decode(old["content"]))
    if prior["core"] == pin["core"]:
        return
    require(version(prior["tag"]) < version(pin["tag"]), f"Refusing stale {repo} update")
    content = (json.dumps(pin, sort_keys=True, indent=2) + "\n").encode()
    api(
        repo,
        path,
        {
            "branch": "main",
            "sha": old["sha"],
            "message": "fix: update Dorna Persian voice engine to " + pin["tag"],
            "content": base64.b64encode(content).decode(),
        },
    )


def consumer(repo, pin):
    head = api(repo, "commits/main")["sha"]
    check(repo, head)
    info = release(repo)
    if info["target_commitish"] != head:
        raise Waiting(f"Waiting for {repo} release")
    record = api(repo, "contents/" + CONSUMERS[repo] + "?ref=" + head)
    require(
        json.loads(base64.b64decode(record["content"]))["core"] == pin["core"],
        f"Verify the published speech revision in {repo}",
    )
    return info


def verify_mobile(apk, pin):
    with zipfile.ZipFile(apk) as bundle:
        for name, sha in pin["files"].items():
            base = "lib/arm64-v8a/" if name.endswith(".so") else "app/readly/persian/"
            require(
                hashlib.sha256(bundle.read(base + name)).hexdigest() == sha,
                f"Readly ships an unexpected {name}",
            )
        require(
            bundle.read("app/readly/persian/core.txt").decode() == pin["core"],
            "Readly engine revision mismatch",
        )


def trainer_files(files):
    allowed = {"tools/voice/persian-readings.json",
               "app/src/main/java/com/activetrainer/audio/CoachLineData.kt",
               "app/src/main/java/com/activetrainer/audio/HandCoachLine.kt"}
    return "tools/voice/persian-readings.json" in files and all(
        name in allowed or re.fullmatch(r"app/src/main/assets/voice/fa/[a-zA-Z0-9_]+\.ogg", name)
        for name in files
    )


def trainer_head(repo):
    """Follow a published main branch without discarding edits or local commits."""
    project = "active-trainer"
    if run("git", "status", "--porcelain", cwd=repo):
        raise Waiting("Active Trainer has local edits. Retrying without changing them.")
    require(run("git", "branch", "--show-current", cwd=repo) == "main",
            "Check the Active Trainer branch")
    head = run("git", "rev-parse", "HEAD", cwd=repo)
    target = api(project, "commits/main")["sha"]
    if head == target:
        return head
    if release(project)["target_commitish"] != target:
        raise Waiting("Waiting for the Active Trainer release before refreshing recordings.")
    run("git", "fetch", "--no-tags", "origin", "main", cwd=repo)
    if run("git", "rev-parse", "FETCH_HEAD", cwd=repo) != target:
        raise Waiting("Active Trainer changed during the check. Retrying.")
    if run("git", "rev-list", "--count", target + "..HEAD", cwd=repo) != "0":
        raise Waiting("Active Trainer branches diverged. Local commits were preserved.")
    if (run("git", "status", "--porcelain", cwd=repo)
            or run("git", "branch", "--show-current", cwd=repo) != "main"):
        raise Waiting("Active Trainer is being edited. Retrying.")
    run("git", "merge", "--ff-only", target, cwd=repo)
    require(run("git", "rev-parse", "HEAD", cwd=repo) == target,
            "Check Active Trainer checkout after update")
    return target


def trainer(pin, folder):
    """Refresh only changed Persian cues in the trusted local trainer checkout."""
    project = "active-trainer"
    repo = Path(CFG["projects"]) / project
    head = trainer_head(repo)
    receipt = folder / "coach.json"
    key = {"source": head, "core": pin["core"]}
    if not receipt.exists() or json.loads(receipt.read_bytes()) != key:
        run(sys.executable, "tools/voice/refresh_persian.py", "--engine", APP / EXEC,
            "--core", pin["core"], cwd=repo)
        changes = run("git", "diff", "--name-only", cwd=repo).splitlines()
        if changes:
            require(trainer_files(changes), "Unexpected changes after coach synthesis")
            run(sys.executable, "-m", "unittest", "discover", "-s", "tools/voice", cwd=repo)
            run("./gradlew", "--no-daemon", "testDebugUnitTest", "lintDebug", "assembleRelease",
                "-PunsignedRelease=true", cwd=repo)
            require(run("git", "diff", "--name-only", cwd=repo).splitlines() == changes,
                    "Active Trainer changed during verification")
            run("git", "commit", "-m", "Refresh Persian coach readings for " + pin["tag"],
                "--", *changes, cwd=repo)
            run("git", "push", "origin", "HEAD:main", cwd=repo)
            key["source"] = run("git", "rev-parse", "HEAD", cwd=repo)
        save(receipt, key)
    check(project, key["source"])
    published = release(project)
    if published["target_commitish"] != key["source"]:
        raise Waiting("Waiting for the Active Trainer release")
    apk = download(published, "active-trainer-" + published["tag_name"] + ".apk", folder)
    cert = run(Path(CFG["build_tools"]) / "apksigner", "verify", "--print-certs", apk)
    require("certificate SHA-256 digest: " + CFG["trainer_signer"] in cert,
            "Check Active Trainer signing identity")
    with zipfile.ZipFile(apk) as package:
        for file in (repo / "app/src/main/assets/voice/fa").glob("*.ogg"):
            require(package.read("assets/voice/fa/" + file.name) == file.read_bytes(),
                    "Active Trainer contains an outdated Persian cue")
    return apk


def phone(info, folder, pin, coach=None):
    apk = download(info, "readly-" + info["tag_name"] + ".apk", folder)
    verify_mobile(apk, pin)
    sdk = Path(CFG["build_tools"])
    cert = run(sdk / "apksigner", "verify", "--print-certs", apk)
    require(
        "certificate SHA-256 digest: " + CFG["readly_signer"] in cert, "Readly signing key changed"
    )
    targets = [(apk, "app.readly")]
    home = Path(CFG["projects"]) / "karaoke/.local-android/Karaoke-Local.apk"
    if home.is_file():
        targets.append((home, "com.karaoke.tv.local"))
    for line in run("adb", "devices").splitlines()[1:]:
        if line.split()[1:] != ["device"]:
            continue
        adb = ["adb", "-s", line.split()[0]]
        if run(*adb, "shell", "getprop", "ro.serialno") != CFG["phone"]:
            continue
        if coach and "package:com.activetrainer" in run(
            *adb, "shell", "pm", "list", "packages", "com.activetrainer"
        ).splitlines():
            targets.append((coach, "com.activetrainer"))
        for package, name in targets:
            badging = run(sdk / "aapt", "dump", "badging", package).splitlines()[0]
            require(badging.startswith(f"package: name='{name}'"), "Unexpected package")
            code = int(re.search(r"versionCode='(\d+)'", badging)[1])
            current = run(*adb, "shell", "dumpsys", "package", name)
            installed = re.search(r"versionCode=(\d+)", current)
            require(installed, f"Check installation of {name} on the paired phone")
            if int(installed[1]) < code:
                run(*adb, "install", "--user", "0", "-r", package)
                updated = run(*adb, "shell", "dumpsys", "package", name)
                require(f"versionCode={code} " in updated, f"Check the installed {name} update")
        return
    raise Waiting("Phone offline. Signed updates queued for the paired phone.")


def sync(state):
    state["step"] = "Smart Voices release"
    info = release(SOURCE)
    folder = ROOT / info["tag_name"]
    folder.mkdir(exist_ok=True)
    state["step"] = "Android bundle"
    pin = prepare(info, folder)
    state.update(core=pin["core"], smart_voices=pin["tag"], step="Mac installation")
    install(info, folder, pin)
    state["step"] = "Permanent Android archive"
    archive(folder / ZIP, pin["sha256"])
    state["step"] = "Publish consumer pins"
    for repo in CONSUMERS:
        update_pin(repo, pin)
    for repo in CONSUMERS:
        state["step"] = f"Verify {repo} release"
        published = consumer(repo, pin)
        state[repo] = published["tag_name"]
        if repo == "readly":
            mobile = published
        else:
            name = "Karaoke-Android-" + published["tag_name"][1:] + ".apk"
            with zipfile.ZipFile(download(published, name, folder)) as apk:
                require(
                    json.loads(apk.read("assets/dorna.json"))["core"] == pin["core"],
                    "Karaoke app speech revision mismatch",
                )
    coach = None
    if CFG.get("trainer_signer") and version(pin["tag"]) >= version(CFG["trainer_min"]):
        state["step"] = "Refresh and verify Active Trainer"
        coach = trainer(pin, folder)
        state["trainer"] = coach.name
    state["step"] = "Verify and install phone updates"
    phone(mobile, folder, pin, coach)
    state.update(step="Complete", status="ready")


def main():
    global CFG
    os.umask(0o077)
    path = ROOT / "status.json"
    state = {"checked": time.strftime("%Y-%m-%d %H:%M:%S %z"), "step": "Configuration"}
    try:
        CFG = json.loads((ROOT / "settings.json").read_bytes())
        os.environ["ANDROID_NDK_HOME"] = CFG["ndk"]
        os.environ["JAVA_HOME"] = CFG["jdk"]
        os.environ["PATH"] = f"{ROOT}/rust/bin:{Path(sys.executable).parent}:" + os.environ["PATH"]
        os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = str(ROOT / "rust/lib")
        sync(state)
    except Waiting as pending:
        logging.warning("fallback=true %s", pending)
        state.update(status="pending", message=str(pending))
    except Exception as error:
        detail = str(error) if type(error) in (RuntimeError, ValueError) else type(error).__name__
        state.update(status="error", message=detail)
        logging.error("Dorna update failed during %s: %s", state["step"], detail)
        save(path, state)
        run(
            "osascript",
            "-e",
            'display notification "Check Dorna Updates/status.json" '
            'with title "Dorna speech update failed"',
        )
        return 1
    save(path, state)
    return 0


if __name__ == "__main__":
    sys.exit(main())
