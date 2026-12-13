import asyncio
import json
import socket
import sys
import types

import pytest
from fastapi.testclient import TestClient

from karaoke import discovery


class FakeAsyncZeroconf:
    """Mimics zeroconf.asyncio.AsyncZeroconf: register/unregister/close are coroutines."""

    registered: list = []
    unregistered: list = []
    closed = 0

    async def async_register_service(self, info, allow_name_change=False):
        assert info.type == discovery.SERVICE_TYPE
        FakeAsyncZeroconf.registered.append(info)

    async def async_unregister_service(self, info):
        FakeAsyncZeroconf.registered.remove(info)
        FakeAsyncZeroconf.unregistered.append(info)

    async def async_close(self):
        FakeAsyncZeroconf.closed += 1


@pytest.fixture(autouse=True)
def any_free_udp_port(monkeypatch):
    """Tests listen for the TV's broadcast on a free port, not the real one."""
    monkeypatch.setattr(discovery, "DISCOVERY_PORT", 0)


def _fake_zeroconf(monkeypatch):
    import zeroconf

    FakeAsyncZeroconf.registered = []
    FakeAsyncZeroconf.unregistered = []
    FakeAsyncZeroconf.closed = 0
    monkeypatch.setitem(sys.modules, "zeroconf.asyncio",
                        types.SimpleNamespace(AsyncZeroconf=FakeAsyncZeroconf))
    return zeroconf


def test_announcer_registers_and_unregisters(monkeypatch):
    _fake_zeroconf(monkeypatch)
    a = discovery.Announcer()

    async def scenario():  # the server starts and stops it in one event loop
        st = await a.start(8765, ["192.168.0.10"])
        registered = list(FakeAsyncZeroconf.registered)
        await a.stop()
        return st, registered

    st, registered = asyncio.run(scenario())
    assert st.ok and st.mdns and st.broadcast and st.name.startswith("Karaoke on ")
    (info,) = registered
    assert info.port == 8765 and info.parsed_addresses() == ["192.168.0.10"]
    assert FakeAsyncZeroconf.registered == [] and FakeAsyncZeroconf.closed == 1
    assert a.broadcast_port is None  # stopped listening


def test_long_host_name_is_shortened_to_fit_a_dns_label(monkeypatch):
    # a GitHub macOS runner's host name: "Karaoke on <it>" is over the 63-byte limit
    monkeypatch.setattr(discovery.socket, "gethostname", lambda: (
        "dsm12-be225-2f02599a-176b-4a64-995b-0b1e222030d0-52C1A414826B.local"))
    _fake_zeroconf(monkeypatch)
    a = discovery.Announcer()

    async def scenario():
        st = await a.start(8765, ["192.168.0.10"])
        await a.stop()
        return st

    st = asyncio.run(scenario())
    assert st.ok and st.name.startswith("Karaoke on dsm12-be225-")
    (info,) = FakeAsyncZeroconf.unregistered
    assert len(st.name) + len("-99") <= 63 and len(info.server.split(".")[0]) <= 63


def test_announcer_without_network_reports_why(monkeypatch):
    _fake_zeroconf(monkeypatch)
    st = started(addresses=())
    assert not st.ok and "Wi-Fi" in st.error
    assert FakeAsyncZeroconf.registered == []


def started(addresses=("192.168.0.10",)):
    """The status after starting an announcer, stopped again in the same event loop."""
    async def scenario():
        a = discovery.Announcer()
        try:
            return await a.start(8765, list(addresses))
        finally:
            await a.stop()
    return asyncio.run(scenario())


def _mdns_fails(monkeypatch):
    async def boom(self, info, allow_name_change=False):
        raise OSError("port 5353 in use")

    monkeypatch.setattr(FakeAsyncZeroconf, "async_register_service", boom)


def test_the_tv_broadcast_is_answered_with_the_servers_port(monkeypatch):
    _fake_zeroconf(monkeypatch)

    async def scenario():
        a = discovery.Announcer()
        st = await a.start(8765, ["192.168.0.10"])
        loop = asyncio.get_running_loop()
        answers = asyncio.Queue()

        class TV(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                answers.put_nowait(data)

        tv, _ = await loop.create_datagram_endpoint(
            TV, remote_addr=("127.0.0.1", a.broadcast_port))
        tv.sendto(b"something else")
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(answers.get(), 0.3)
        tv.sendto(discovery.PROBE)
        answer = json.loads(await asyncio.wait_for(answers.get(), 2))
        tv.close()
        await a.stop()
        return st, answer

    st, answer = asyncio.run(scenario())
    assert answer == {"app": "karaoke", "api": 1, "name": st.name, "port": 8765, "path": "/"}


def test_without_mdns_the_tv_still_finds_it_by_broadcast(monkeypatch):
    _fake_zeroconf(monkeypatch)
    _mdns_fails(monkeypatch)
    st = started()
    assert st.ok and not st.mdns and st.broadcast and "mDNS" in st.error
    assert FakeAsyncZeroconf.closed == 1


def test_when_both_fail_the_user_is_told_why(monkeypatch):
    _fake_zeroconf(monkeypatch)
    _mdns_fails(monkeypatch)
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as taken:
        taken.bind(("0.0.0.0", 0))
        monkeypatch.setattr(discovery, "DISCOVERY_PORT", taken.getsockname()[1])
        st = started()
    assert not st.ok and "mDNS" in st.error and "in use" in st.error


def test_connect_endpoint_shows_tv_status(service, monkeypatch):
    from karaoke import server

    _fake_zeroconf(monkeypatch)
    monkeypatch.setattr(server, "lan_addresses", lambda: ["192.168.0.10"])
    with TestClient(server.create_app(service, start_pipeline=False, announce_port=8765)) as c:
        tv = c.get("/api/connect").json()["tv"]
        assert tv["announced"] and tv["name"].startswith("Karaoke on ")
        assert tv["mdns"] and tv["broadcast"]
    assert FakeAsyncZeroconf.registered == []  # unregistered on shutdown

    service.settings.update({"tv_discovery": False})
    with TestClient(server.create_app(service, start_pipeline=False, announce_port=8765)) as c:
        tv = c.get("/api/connect").json()["tv"]
        assert not tv["announced"] and tv["error"] == "Turned off in Settings"


def test_announcer_refreshes_mdns_when_addresses_change(monkeypatch):
    _fake_zeroconf(monkeypatch)
    current = ["192.168.0.187", "100.70.141.50"]

    async def scenario():
        a = discovery.Announcer()
        try:
            await a.start(8765, list(current), refresh=lambda: list(current), refresh_interval=0.02)
            assert a.status.addresses == ("192.168.0.187", "100.70.141.50")
            assert FakeAsyncZeroconf.registered[-1].parsed_addresses() == [
                "192.168.0.187", "100.70.141.50",
            ]

            current[:] = ["192.168.88.16", "100.70.141.50"]
            for _ in range(30):
                if a.status.addresses == ("192.168.88.16", "100.70.141.50"):
                    break
                await asyncio.sleep(0.01)
            assert a.status.addresses == ("192.168.88.16", "100.70.141.50")
            assert FakeAsyncZeroconf.registered[-1].parsed_addresses() == [
                "192.168.88.16", "100.70.141.50",
            ]
            assert len(FakeAsyncZeroconf.unregistered) == 1
        finally:
            await a.stop()

    asyncio.run(scenario())
    assert FakeAsyncZeroconf.registered == []
