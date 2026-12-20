import pytest

from scripts.sync_tv import update

CONFIG = dict(apk="home.apk", adb="adb", tools=".", device="tv", serial="paired",
              signer="ab12", package="example.local")


def device(calls, signer="ab12", serial="paired", version=1, foreground="launcher", package=None):
    def run(*args):
        nonlocal version
        calls.append(args)
        if "verify" in args:
            return f"V3.0 Signer: certificate SHA-256 digest: {signer}"
        if "badging" in args:
            return f"package: name='{package or CONFIG['package']}' versionCode='2'"
        if "connect" in args:
            return "connected"
        assert args[:3] == ("adb", "-s", "tv")
        if "getprop" in args:
            return serial
        if "package" in args:
            return f"versionCode={version} targetSdk=37"
        if "activity" in args:
            return f"mResumedActivity: {foreground}" if foreground else ""
        assert args[3:] == ("install", "--user", "0", "-r", "home.apk")
        version = 2
        return "Success"
    return run


@pytest.mark.parametrize("change", [dict(signer="ffff"), dict(serial="other"),
                                    dict(foreground="example.local"), dict(foreground=""),
                                    dict(package="other.app")])
def test_refuse_wrong_device_build_or_busy_tv(change):
    calls = []
    with pytest.raises(ValueError):
        update(CONFIG, device(calls, **change))
    assert not any("install" in cmd for cmd in calls)


def test_home_update_only_upgrades_and_checks_the_installed_version():
    calls = []
    assert update(CONFIG, device(calls, version=3)) == "TV is up to date"
    assert not any("install" in cmd for cmd in calls)
    assert update(CONFIG, device(calls)) == "TV updated"
    assert "install" in calls[-2] and "package" in calls[-1]
