"""Announce the server on the local network (mDNS / DNS-SD) so the TV app finds it.

The Android TV app browses for SERVICE_TYPE and opens the first server it finds, so the
user never types an address. If announcing fails (no network, port 5353 blocked), the TV
app falls back to asking for the address, and the status is shown in the web UI.
"""

from __future__ import annotations

import logging
import re
import socket
from dataclasses import dataclass

log = logging.getLogger(__name__)

SERVICE_TYPE = "_karaoke._tcp.local."  # protocol value shared with the TV app
DNS_LABEL_MAX = 63  # bytes in one DNS name label (RFC 1035, RFC 6763 instance names)
NAME_PREFIX = "Karaoke on "
SERVER_SUFFIX = "-karaoke"
RENAME_ROOM = 4  # zeroconf appends "-2", "-3"... when another server has the same name


@dataclass
class Announcement:
    ok: bool
    name: str = ""
    addresses: tuple[str, ...] = ()
    error: str = ""


def _host_label() -> str:
    raw = socket.gethostname().split(".")[0]
    label = re.sub(r"[^A-Za-z0-9-]", "-", raw).strip("-")
    # Shortened so "Karaoke on <host>" and "<host>-karaoke" fit in one DNS label: a long host
    # name (some PCs, cloud machines) would otherwise make announcing fail.
    room = DNS_LABEL_MAX - max(len(NAME_PREFIX) + RENAME_ROOM, len(SERVER_SUFFIX))
    return label[:room].rstrip("-") or "karaoke"


class Announcer:
    def __init__(self) -> None:
        self._zc = None
        self._info = None
        self._registered = False
        self.status = Announcement(ok=False, error="Not started")

    async def start(self, port: int, addresses: list[str]) -> Announcement:
        if not addresses:
            self.status = Announcement(ok=False, error="No Wi-Fi address found")
            log.warning("not announcing to TV app: no LAN address",
                        extra={"fallback": True})
            return self.status
        try:
            from zeroconf import ServiceInfo
            from zeroconf.asyncio import AsyncZeroconf

            host = _host_label()
            name = f"{NAME_PREFIX}{host}"
            self._info = ServiceInfo(
                SERVICE_TYPE, f"{name}.{SERVICE_TYPE}", port=port,
                properties={"path": "/", "api": "1"}, server=f"{host}{SERVER_SUFFIX}.local.",
                parsed_addresses=addresses)
            self._zc = AsyncZeroconf()
            await self._zc.async_register_service(self._info, allow_name_change=True)
            self._registered = True
            self.status = Announcement(ok=True, name=self._info.name.split("._")[0],
                                       addresses=tuple(addresses))
            log.info("announced to TV app", extra={"service": self._info.name, "port": port,
                                                   "addresses": addresses})
        except Exception as exc:
            log.error("could not announce the server on the network", exc_info=True,
                      extra={"port": port, "error": str(exc)})
            self.status = Announcement(ok=False, error=f"{type(exc).__name__}: could not "
                                                       "announce on the network")
            await self.stop()
        return self.status

    async def stop(self) -> None:
        zc, self._zc = self._zc, None
        if zc is None:
            return
        try:
            if self._registered and self._info is not None:
                await zc.async_unregister_service(self._info)
        finally:
            self._registered = False
            await zc.async_close()
