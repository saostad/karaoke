import asyncio
import sys
import types

from fastapi.testclient import TestClient

from karaoke import discovery


class FakeAsyncZeroconf:
    """Mimics zeroconf.asyncio.AsyncZeroconf: register/unregister/close are coroutines."""

    registered: list = []
    closed = 0

    async def async_register_service(self, info, allow_name_change=False):
        assert info.type == discovery.SERVICE_TYPE
        FakeAsyncZeroconf.registered.append(info)

    async def async_unregister_service(self, info):
        FakeAsyncZeroconf.registered.remove(info)

    async def async_close(self):
        FakeAsyncZeroconf.closed += 1


def _fake_zeroconf(monkeypatch):
    import zeroconf

    FakeAsyncZeroconf.registered = []
    FakeAsyncZeroconf.closed = 0
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio",
                        types.SimpleNamespace(AsyncZeroconf=FakeAsyncZeroconf))
    return zeroconf


def test_announcer_registers_and_unregisters(monkeypatch):
    _fake_zeroconf(monkeypatch)
    a = discovery.Announcer()
    st = asyncio.run(a.start(8765, ["192.168.0.10"]))
    assert st.ok and st.name.startswith("Karaoke on ")
    (info,) = FakeAsyncZeroconf.registered
    assert info.port == 8765 and info.parsed_addresses() == ["192.168.0.10"]
    asyncio.run(a.stop())
    assert FakeAsyncZeroconf.registered == [] and FakeAsyncZeroconf.closed == 1


def test_long_host_name_is_shortened_to_fit_a_dns_label(monkeypatch):
    # a GitHub macOS runner's host name: "Karaoke on <it>" is over the 63-byte limit
    monkeypatch.setattr(discovery.socket, "gethostname", lambda: (
        "dsm12-be225-2f02599a-176b-4a64-995b-0b1e222030d0-52C1A414826B.local"))
    _fake_zeroconf(monkeypatch)
    st = asyncio.run(discovery.Announcer().start(8765, ["192.168.0.10"]))
    assert st.ok and st.name.startswith("Karaoke on dsm12-be225-")
    (info,) = FakeAsyncZeroconf.registered
    assert len(st.name) + len("-99") <= 63 and len(info.server.split(".")[0]) <= 63


def test_announcer_without_network_reports_why(monkeypatch):
    _fake_zeroconf(monkeypatch)
    st = asyncio.run(discovery.Announcer().start(8765, []))
    assert not st.ok and "Wi-Fi" in st.error
    assert FakeAsyncZeroconf.registered == []


def test_announcer_failure_is_reported_not_raised(monkeypatch):
    _fake_zeroconf(monkeypatch)

    async def boom(self, info, allow_name_change=False):
        raise OSError("port 5353 in use")

    monkeypatch.setattr(FakeAsyncZeroconf, "async_register_service", boom)
    st = asyncio.run(discovery.Announcer().start(8765, ["192.168.0.10"]))
    assert not st.ok and "could not announce" in st.error
    assert FakeAsyncZeroconf.closed == 1


def test_connect_endpoint_shows_tv_status(service, monkeypatch):
    from karaoke import server

    _fake_zeroconf(monkeypatch)
    monkeypatch.setattr(server, "lan_addresses", lambda: ["192.168.0.10"])
    with TestClient(server.create_app(service, start_pipeline=False, announce_port=8765)) as c:
        tv = c.get("/api/connect").json()["tv"]
        assert tv["announced"] and tv["name"].startswith("Karaoke on ")
    assert FakeAsyncZeroconf.registered == []  # unregistered on shutdown

    service.settings.update({"tv_discovery": False})
    with TestClient(server.create_app(service, start_pipeline=False, announce_port=8765)) as c:
        tv = c.get("/api/connect").json()["tv"]
        assert not tv["announced"] and tv["error"] == "Turned off in Settings"
