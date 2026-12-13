"""LAN display & audio device discovery (Chromecast / Google Cast, AirPlay) and CastV2 sender.

Uses `zeroconf` (already a core dependency) to discover displays and speakers on the local Wi-Fi,
and a small pure-Python CastV2 client (TLS + minimal CastMessage protobuf framing) to cast
karaoke audio/video directly to Chromecast, Google TV, Nest Hub, and Nest Mini devices without
requiring any extra dependencies.
"""

from __future__ import annotations

import json
import logging
import socket
import ssl
import struct
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any

log = logging.getLogger(__name__)

CAST_SERVICE = "_googlecast._tcp.local."
AIRPLAY_SERVICE = "_airplay._tcp.local."
DEFAULT_MEDIA_RECEIVER = "CC1AD845"

NS_CONNECTION = "urn:x-cast:com.google.cast.tp.connection"
NS_HEARTBEAT = "urn:x-cast:com.google.cast.tp.heartbeat"
NS_RECEIVER = "urn:x-cast:com.google.cast.receiver"
NS_MEDIA = "urn:x-cast:com.google.cast.media"


@dataclass(frozen=True)
class CastDevice:
    id: str
    name: str
    model: str
    kind: str  # "display" | "audio"
    protocol: str  # "chromecast" | "airplay"
    host: str
    port: int
    can_cast: bool  # True when the server can cast directly (Chromecast)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------- minimal CastV2 protobuf wire codec (cast_channel.proto) ----------

def _encode_varint(value: int) -> bytes:
    out = bytearray()
    v = value
    while v > 0x7F:
        out.append((v & 0x7F) | 0x80)
        v >>= 7
    out.append(v & 0x7F)
    return bytes(out)


def _decode_varint(data: bytes, pos: int) -> tuple[int, int]:
    value, shift = 0, 0
    while pos < len(data):
        b = data[pos]
        pos += 1
        value |= (b & 0x7F) << shift
        if not (b & 0x80):
            return value, pos
        shift += 7
    raise ValueError("truncated varint")


def _encode_field_str(field_num: int, text: str) -> bytes:
    raw = text.encode("utf-8")
    return _encode_varint((field_num << 3) | 2) + _encode_varint(len(raw)) + raw


def _encode_field_varint(field_num: int, value: int) -> bytes:
    return _encode_varint((field_num << 3) | 0) + _encode_varint(value)


def encode_cast_message(
    source_id: str,
    destination_id: str,
    namespace: str,
    payload: dict[str, Any],
) -> bytes:
    """Encode a CastMessage (CASTV2_1_0, STRING payload) with 4-byte length prefix."""
    body = (
        _encode_field_varint(1, 0)  # protocol_version = CASTV2_1_0
        + _encode_field_str(2, source_id)
        + _encode_field_str(3, destination_id)
        + _encode_field_str(4, namespace)
        + _encode_field_varint(5, 0)  # payload_type = STRING
        + _encode_field_str(6, json.dumps(payload, separators=(",", ":")))
    )
    return struct.pack(">I", len(body)) + body


def decode_cast_message(body: bytes) -> dict[str, Any]:
    """Decode a CastMessage protobuf body into {source_id, destination_id, namespace, payload}."""
    pos, out = 0, {"source_id": "", "destination_id": "", "namespace": "", "payload": {}}
    while pos < len(body):
        tag, pos = _decode_varint(body, pos)
        field_num, wire = tag >> 3, tag & 7
        if wire == 0:
            _, pos = _decode_varint(body, pos)
        elif wire == 2:
            length, pos = _decode_varint(body, pos)
            chunk = body[pos:pos + length]
            pos += length
            if field_num == 2:
                out["source_id"] = chunk.decode("utf-8", errors="replace")
            elif field_num == 3:
                out["destination_id"] = chunk.decode("utf-8", errors="replace")
            elif field_num == 4:
                out["namespace"] = chunk.decode("utf-8", errors="replace")
            elif field_num == 6:
                try:
                    out["payload"] = json.loads(chunk.decode("utf-8"))
                except (UnicodeDecodeError, json.JSONDecodeError):
                    out["payload"] = {}
        elif wire == 5:
            pos += 4
        elif wire == 1:
            pos += 8
        else:
            break
    return out


# ---------- LAN device discovery via zeroconf ----------

def _prop_str(props: dict[bytes, bytes | None], key: bytes) -> str:
    raw = props.get(key)
    return raw.decode("utf-8", errors="replace").strip() if raw else ""


def parse_googlecast_info(name: str, addresses: list[str], port: int,
                          props: dict[bytes, bytes | None]) -> CastDevice | None:
    ipv4 = next((a for a in addresses if "." in a and not a.startswith("127.")), "")
    if not ipv4 or port <= 0:
        return None
    friendly = _prop_str(props, b"fn") or name.split(".")[0]
    model = _prop_str(props, b"md") or "Chromecast"
    uid = _prop_str(props, b"id") or f"{ipv4}:{port}"
    try:
        caps = int(_prop_str(props, b"ca") or "0")
    except ValueError:
        caps = 0
    kind = "display" if (caps & 1) else "audio"
    return CastDevice(
        id=f"cast:{uid}",
        name=friendly,
        model=model,
        kind=kind,
        protocol="chromecast",
        host=ipv4,
        port=port,
        can_cast=True,
    )


def parse_airplay_info(name: str, addresses: list[str], port: int,
                       props: dict[bytes, bytes | None],
                       self_ips: set[str] | None = None) -> CastDevice | None:
    ipv4 = next((a for a in addresses if "." in a and not a.startswith("127.")), "")
    if not ipv4 or port <= 0:
        return None
    if self_ips and ipv4 in self_ips:
        return None
    friendly = name.removesuffix(f".{AIRPLAY_SERVICE}").strip() or ipv4
    model = _prop_str(props, b"model") or "AirPlay"
    return CastDevice(
        id=f"airplay:{ipv4}:{port}",
        name=friendly,
        model=model,
        kind="display",
        protocol="airplay",
        host=ipv4,
        port=port,
        can_cast=False,
    )


def discover_devices(timeout: float = 1.6,
                     self_ips: set[str] | None = None) -> list[CastDevice]:
    """Browse the local network for Chromecast and AirPlay displays/speakers."""
    from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

    found: dict[str, CastDevice] = {}
    lock = threading.Lock()
    zc = Zeroconf()

    class Listener(ServiceListener):
        def _inspect(self, zc_obj: Zeroconf, stype: str, sname: str) -> None:
            try:
                info = zc_obj.get_service_info(stype, sname, timeout=800)
                if info is None:
                    return
                addrs = info.parsed_addresses()
                props = info.properties or {}
                dev = (
                    parse_googlecast_info(sname, addrs, info.port, props)
                    if stype == CAST_SERVICE
                    else parse_airplay_info(sname, addrs, info.port, props, self_ips)
                )
                if dev is not None:
                    with lock:
                        found[dev.id] = dev
            except Exception as exc:
                log.debug("ignoring unreadable mDNS cast device",
                          extra={"service": sname, "error": str(exc)})

        def add_service(self, zc_obj: Zeroconf, stype: str, sname: str) -> None:
            self._inspect(zc_obj, stype, sname)

        def update_service(self, zc_obj: Zeroconf, stype: str, sname: str) -> None:
            self._inspect(zc_obj, stype, sname)

        def remove_service(self, zc_obj: Zeroconf, stype: str, sname: str) -> None:
            pass

    listener = Listener()
    try:
        ServiceBrowser(zc, [CAST_SERVICE, AIRPLAY_SERVICE], listener)
        time.sleep(timeout)
    finally:
        zc.close()
    with lock:
        devices = list(found.values())
    devices.sort(key=lambda d: (0 if d.can_cast else 1, 0 if d.kind == "display" else 1,
                                d.name.lower()))
    return devices


# ---------- CastV2 active session controller ----------

class CastError(Exception):
    """User-facing casting error."""


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise EOFError("Cast device closed the connection")
        buf.extend(chunk)
    return bytes(buf)


class _CastSocket:
    """Thread-safe CastV2 TLS connection with automatic heartbeat replies."""

    def __init__(self, host: str, port: int, timeout: float = 6.0):
        raw = socket.create_connection((host, port), timeout=timeout)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        self.sock = ctx.wrap_socket(raw, server_hostname=host)
        self.sock.settimeout(timeout)
        self._send_lock = threading.Lock()
        self._req_id = 0
        self.closed = False

    def next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def send(self, dest: str, namespace: str, payload: dict[str, Any],
             source: str = "sender-0") -> None:
        packet = encode_cast_message(source, dest, namespace, payload)
        with self._send_lock:
            self.sock.sendall(packet)

    def recv(self, timeout: float = 5.0) -> dict[str, Any]:
        self.sock.settimeout(timeout)
        header = _recv_exact(self.sock, 4)
        (size,) = struct.unpack(">I", header)
        if size > 1_000_000:
            raise CastError("Unexpectedly large Cast message")
        msg = decode_cast_message(_recv_exact(self.sock, size))
        if msg["namespace"] == NS_HEARTBEAT and msg["payload"].get("type") == "PING":
            self.send(msg["source_id"] or "receiver-0", NS_HEARTBEAT, {"type": "PONG"})
        return msg

    def close(self) -> None:
        self.closed = True
        try:
            self.sock.close()
        except OSError:
            pass


class CastController:
    """Manages cached LAN device discovery and one active Chromecast session."""

    CACHE_TTL = 25.0

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._devices: list[CastDevice] = []
        self._scanned_at: float = 0.0
        self._conn: _CastSocket | None = None
        self._heartbeat_stop: threading.Event | None = None
        self._device: CastDevice | None = None
        self._transport_id: str | None = None
        self._media_session_id: int | None = None
        self._song_id: str = ""
        self._title: str = ""
        self._state: str = "idle"  # idle | playing | paused

    def devices(self, *, refresh: bool = False,
                self_ips: set[str] | None = None) -> list[CastDevice]:
        now = time.monotonic()
        if not refresh and self._devices and now - self._scanned_at < self.CACHE_TTL:
            return list(self._devices)
        try:
            found = discover_devices(self_ips=self_ips)
        except Exception as exc:
            log.warning("LAN cast device discovery failed", extra={"error": str(exc)})
            return list(self._devices)
        with self._lock:
            self._devices = found
            self._scanned_at = time.monotonic()
        return list(found)

    def find(self, device_id: str, self_ips: set[str] | None = None) -> CastDevice | None:
        for d in self.devices(self_ips=self_ips):
            if d.id == device_id:
                return d
        for d in self.devices(refresh=True, self_ips=self_ips):
            if d.id == device_id:
                return d
        return None

    def status(self) -> dict[str, Any]:
        with self._lock:
            if self._device is None or self._conn is None or self._conn.closed:
                return {"active": False}
            return {
                "active": True,
                "device": self._device.to_dict(),
                "song_id": self._song_id,
                "title": self._title,
                "state": self._state,
            }

    def _close_locked(self) -> None:
        if self._heartbeat_stop is not None:
            self._heartbeat_stop.set()
            self._heartbeat_stop = None
        if self._conn is not None:
            self._conn.close()
            self._conn = None
        self._device = None
        self._transport_id = None
        self._media_session_id = None
        self._song_id = ""
        self._title = ""
        self._state = "idle"

    def _start_heartbeat(self, conn: _CastSocket, stop: threading.Event) -> None:
        def loop() -> None:
            while not stop.wait(5.0):
                if conn.closed:
                    break
                try:
                    conn.send("receiver-0", NS_HEARTBEAT, {"type": "PING"})
                except OSError:
                    conn.close()
                    break

        threading.Thread(target=loop, name="cast-heartbeat", daemon=True).start()

    def play(
        self,
        device: CastDevice,
        media_url: str,
        *,
        title: str,
        artist: str = "",
        image_url: str = "",
        content_type: str = "audio/mpeg",
        start_time: float = 0.0,
        song_id: str = "",
    ) -> dict[str, Any]:
        if not device.can_cast:
            raise CastError(
                f"{device.name} uses {device.protocol}; use AirPlay or Cast from the browser."
            )
        try:
            conn = _CastSocket(device.host, device.port, timeout=6.0)
        except OSError as exc:
            raise CastError(f"Could not connect to {device.name}: {exc}") from exc

        try:
            conn.send("receiver-0", NS_CONNECTION, {"type": "CONNECT"})
            launch_req = conn.next_id()
            conn.send("receiver-0", NS_RECEIVER, {
                "type": "LAUNCH",
                "appId": DEFAULT_MEDIA_RECEIVER,
                "requestId": launch_req,
            })
            transport_id = None
            deadline = time.monotonic() + 8.0
            while time.monotonic() < deadline and transport_id is None:
                msg = conn.recv(timeout=max(0.5, deadline - time.monotonic()))
                payload = msg["payload"]
                if msg["namespace"] == NS_RECEIVER and payload.get("type") == "RECEIVER_STATUS":
                    for app in payload.get("status", {}).get("applications", []):
                        if app.get("appId") == DEFAULT_MEDIA_RECEIVER and app.get("transportId"):
                            transport_id = app["transportId"]
                            break
            if not transport_id:
                raise CastError(f"{device.name} did not open the media receiver in time.")

            conn.send(transport_id, NS_CONNECTION, {"type": "CONNECT"})
            meta: dict[str, Any] = {
                "metadataType": 3,
                "title": title,
                "artist": artist or "Karaoke",
            }
            if image_url:
                meta["images"] = [{"url": image_url}]
            load_req = conn.next_id()
            conn.send(transport_id, NS_MEDIA, {
                "type": "LOAD",
                "requestId": load_req,
                "autoplay": True,
                "currentTime": max(0.0, float(start_time)),
                "media": {
                    "contentId": media_url,
                    "streamType": "BUFFERED",
                    "contentType": content_type,
                    "metadata": meta,
                },
            })
            media_session_id = None
            deadline = time.monotonic() + 6.0
            while time.monotonic() < deadline and media_session_id is None:
                try:
                    msg = conn.recv(timeout=max(0.5, deadline - time.monotonic()))
                except TimeoutError:
                    break
                payload = msg["payload"]
                if msg["namespace"] == NS_MEDIA and payload.get("type") == "MEDIA_STATUS":
                    for st in payload.get("status", []):
                        if "mediaSessionId" in st:
                            media_session_id = int(st["mediaSessionId"])
                            break
                elif msg["namespace"] == NS_MEDIA and payload.get("type") == "LOAD_FAILED":
                    raise CastError(f"{device.name} could not load this track.")
        except Exception:
            conn.close()
            raise

        stop_ev = threading.Event()
        with self._lock:
            self._close_locked()
            self._conn = conn
            self._heartbeat_stop = stop_ev
            self._device = device
            self._transport_id = transport_id
            self._media_session_id = media_session_id
            self._song_id = song_id
            self._title = title
            self._state = "playing"
        self._start_heartbeat(conn, stop_ev)
        log.info("casting song to device", extra={"device": device.name, "song_id": song_id})
        return self.status()

    def control(self, action: str, value: float | None = None) -> dict[str, Any]:
        with self._lock:
            conn, tid, msid = self._conn, self._transport_id, self._media_session_id
            if conn is None or conn.closed or tid is None:
                raise CastError("Nothing is being cast right now.")
            try:
                if action == "stop":
                    if msid is not None:
                        conn.send(tid, NS_MEDIA, {
                            "type": "STOP", "mediaSessionId": msid, "requestId": conn.next_id(),
                        })
                    conn.send("receiver-0", NS_RECEIVER, {
                        "type": "STOP", "requestId": conn.next_id(),
                    })
                    self._close_locked()
                    return {"active": False}
                if action == "volume" and value is not None:
                    level = max(0.0, min(1.0, float(value)))
                    conn.send("receiver-0", NS_RECEIVER, {
                        "type": "SET_VOLUME", "volume": {"level": level},
                        "requestId": conn.next_id(),
                    })
                elif action == "pause" and msid is not None:
                    conn.send(tid, NS_MEDIA, {
                        "type": "PAUSE", "mediaSessionId": msid, "requestId": conn.next_id(),
                    })
                    self._state = "paused"
                elif action == "play" and msid is not None:
                    conn.send(tid, NS_MEDIA, {
                        "type": "PLAY", "mediaSessionId": msid, "requestId": conn.next_id(),
                    })
                    self._state = "playing"
                elif action == "seek" and msid is not None and value is not None:
                    conn.send(tid, NS_MEDIA, {
                        "type": "SEEK", "mediaSessionId": msid,
                        "currentTime": max(0.0, float(value)), "requestId": conn.next_id(),
                    })
                else:
                    raise CastError(f"Unsupported cast action: {action}")
            except OSError as exc:
                self._close_locked()
                raise CastError(f"Lost connection to cast device: {exc}") from exc
        return self.status()

    def close(self) -> None:
        with self._lock:
            self._close_locked()
