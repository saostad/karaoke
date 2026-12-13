"""Let the TV app find the server on the local network by itself, two ways at once:

- mDNS / DNS-SD: the server announces SERVICE_TYPE; the TV app browses for it.
- UDP broadcast: the TV app broadcasts PROBE to DISCOVERY_PORT; the server answers with its
  name and HTTP port. This gets through where mDNS doesn't (some routers and mesh Wi-Fi
  drop multicast; mDNS on some Android TVs is unreliable).

The TV app keeps looking until one of them answers, so nobody types an address and the TV
app has no server address or port built in: both come from the answer. If both fail (no
network, ports taken), the status is shown in the web UI (Songs → Use your phone).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import socket
from collections.abc import Callable
from dataclasses import dataclass

log = logging.getLogger(__name__)

# Protocol values shared with the TV app (tv-app/app/src/main/res/values/config.xml).
SERVICE_TYPE = "_karaoke._tcp.local."
DISCOVERY_PORT = 48765  # UDP; the server's HTTP port can be anything, the answer tells it
PROBE = b"KARAOKE_DISCOVER"
REFRESH_INTERVAL = 15.0  # seconds between checks for changed Wi-Fi / Tailscale addresses

DNS_LABEL_MAX = 63  # bytes in one DNS name label (RFC 1035, RFC 6763 instance names)
NAME_PREFIX = "Karaoke on "
SERVER_SUFFIX = "-karaoke"
RENAME_ROOM = 4  # zeroconf appends "-2", "-3"... when another server has the same name


@dataclass
class Announcement:
    ok: bool  # the TV app can find this server (by mDNS, broadcast or both)
    name: str = ""
    addresses: tuple[str, ...] = ()
    error: str = ""  # what doesn't work, for the user
    mdns: bool = False
    broadcast: bool = False


def _host_label() -> str:
    raw = socket.gethostname().split(".")[0]
    label = re.sub(r"[^A-Za-z0-9-]", "-", raw).strip("-")
    # Shortened so "Karaoke on <host>" and "<host>-karaoke" fit in one DNS label: a long host
    # name (some PCs, cloud machines) would otherwise make announcing fail.
    room = DNS_LABEL_MAX - max(len(NAME_PREFIX) + RENAME_ROOM, len(SERVER_SUFFIX))
    return label[:room].rstrip("-") or "karaoke"


class _Responder(asyncio.DatagramProtocol):
    def __init__(self, reply: bytes):
        self.reply = reply
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        if data.strip() == PROBE and self.transport is not None:
            self.transport.sendto(self.reply, addr)

    def error_received(self, exc: Exception) -> None:
        log.warning("TV discovery reply failed", extra={"error": str(exc)})


class Announcer:
    def __init__(self) -> None:
        self._zc = None
        self._info = None
        self._registered = False
        self._udp: asyncio.DatagramTransport | None = None
        self._refresh_task: asyncio.Task | None = None
        self.status = Announcement(ok=False, error="Not started")

    async def start(
        self,
        port: int,
        addresses: list[str],
        *,
        refresh: Callable[[], list[str]] | None = None,
        refresh_interval: float = REFRESH_INTERVAL,
    ) -> Announcement:
        await self._announce(port, addresses)
        if refresh is not None:
            self._refresh_task = asyncio.create_task(
                self._refresh_loop(port, refresh, refresh_interval)
            )
        return self.status

    async def _announce(self, port: int, addresses: list[str]) -> Announcement:
        if not addresses:
            await self._stop_mdns()
            self.status = Announcement(ok=False, error="No Wi-Fi address found")
            log.warning("not announcing to TV app: no LAN address",
                        extra={"fallback": True})
            return self.status
        name = f"{NAME_PREFIX}{_host_label()}"
        problems = []
        mdns = await self._start_mdns(port, addresses, name)
        if mdns:
            name = self._info.name.split("._")[0]  # zeroconf may have renamed it ("-2")
        else:
            problems.append("mDNS announcement failed")
        broadcast = self._udp is not None or await self._start_broadcast(port, name)
        if not broadcast:
            problems.append(f"UDP port {DISCOVERY_PORT} is in use")
        self.status = Announcement(ok=mdns or broadcast, name=name, addresses=tuple(addresses),
                                   error="; ".join(problems), mdns=mdns, broadcast=broadcast)
        if self.status.ok and problems:
            log.warning("TV discovery works only one way", extra={
                "fallback": True, "mdns": mdns, "broadcast": broadcast})
        return self.status

    async def _refresh_loop(
        self,
        port: int,
        refresh: Callable[[], list[str]],
        interval: float,
    ) -> None:
        """Re-announce mDNS whenever the computer's Wi-Fi or VPN addresses change."""
        while True:
            await asyncio.sleep(interval)
            try:
                current = list(refresh())
            except Exception as exc:
                log.warning("could not check network addresses for discovery refresh",
                            extra={"error": str(exc)})
                continue
            if tuple(current) == self.status.addresses:
                continue
            log.info("network addresses changed; refreshing TV discovery",
                     extra={"old": list(self.status.addresses), "new": current})
            await self._stop_mdns()
            await self._announce(port, current)

    async def _start_mdns(self, port: int, addresses: list[str], name: str) -> bool:
        try:
            from zeroconf import ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf

            host = _host_label()
            self._info = ServiceInfo(
                SERVICE_TYPE, f"{name}.{SERVICE_TYPE}", port=port,
                properties={"path": "/", "api": "1"}, server=f"{host}{SERVER_SUFFIX}.local.",
                parsed_addresses=addresses)
            self._zc = AsyncZeroconf()
            await self._zc.async_register_service(self._info, allow_name_change=True)
            self._registered = True
            log.info("announced to TV app", extra={"service": self._info.name, "port": port,
                                                   "addresses": addresses})
            return True
        except Exception as exc:
            log.error("could not announce the server on the network", exc_info=True,
                      extra={"port": port, "error": str(exc)})
            await self._stop_mdns()
            return False

    async def _start_broadcast(self, port: int, name: str) -> bool:
        reply = json.dumps({"app": "karaoke", "api": 1, "name": name, "port": port,
                            "path": "/"}).encode()
        try:
            self._udp, _ = await asyncio.get_running_loop().create_datagram_endpoint(
                lambda: _Responder(reply), local_addr=("0.0.0.0", DISCOVERY_PORT))
        except OSError as exc:
            log.error("could not listen for the TV app's broadcast", exc_info=True,
                      extra={"udp_port": DISCOVERY_PORT, "error": str(exc)})
            return False
        log.info("answering the TV app's broadcast", extra={"udp_port": DISCOVERY_PORT})
        return True

    @property
    def broadcast_port(self) -> int | None:
        return self._udp.get_extra_info("sockname")[1] if self._udp is not None else None

    async def stop(self) -> None:
        task, self._refresh_task = self._refresh_task, None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        udp, self._udp = self._udp, None
        if udp is not None:
            udp.close()
        await self._stop_mdns()

    async def _stop_mdns(self) -> None:
        zc, self._zc = self._zc, None
        if zc is None:
            return
        try:
            if self._registered and self._info is not None:
                await zc.async_unregister_service(self._info)
        finally:
            self._registered = False
            await zc.async_close()
