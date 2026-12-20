from __future__ import annotations

import ipaddress
import os
import socket
import threading
import time
import urllib.parse
from typing import Any

import requests
import urllib3

import hosted

MESSAGE = "That address is on a private network, so Nowheard can't reach it from here. Use an address that works from anywhere."
BIGGEST = 32 * 1024**2
LONGEST = 90.0
_TRANSLATED = [ipaddress.ip_network(n) for n in ("64:ff9b::/96", "64:ff9b:1::/48")]
_busy = threading.local()
_running: dict[int, "_Call"] = {}
_lock = threading.Lock()
_mine: tuple[float, frozenset[str]] = (0.0, frozenset())
_installed = False


class Blocked(OSError):
    pass


class TooBig(requests.exceptions.ContentDecodingError):
    pass


class _Call:
    def __init__(self, until: float) -> None:
        self.until = until
        self.socks: list[Any] = []
        self.opened: list[Any] = []

    def cut(self) -> None:
        for sock in list(self.socks):
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


def public(address: str) -> bool:
    ip = ipaddress.ip_address(address.partition("%")[0])
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour or (ip.teredo[1] if ip.teredo else None)
        if inner is None and any(ip in net for net in _TRANSLATED):
            return False
        if inner is not None:
            return public(str(inner))
    return ip.is_global and not ip.is_multicast and not ip.is_reserved


def _own() -> frozenset[str]:
    global _mine
    until, found = _mine
    if time.monotonic() < until:
        return found
    names = [n.strip() for n in os.getenv("NOWHEARD_OWN_ADDRESSES", "").split(",") if n.strip()]
    host = urllib.parse.urlsplit(hosted.address()).hostname
    addresses = set()
    for name in names + ([host] if host else []):
        try:
            addresses.update(a[4][0] for a in socket.getaddrinfo(name, 443, type=socket.SOCK_STREAM))
        except OSError:
            continue
    _mine = (time.monotonic() + 600, frozenset(addresses))
    return _mine[1]


def reachable(host: str, port: int) -> list[str]:
    found = [a[4][0] for a in socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)]
    good = [a for a in dict.fromkeys(found) if public(a) and a not in _own()]
    if not good:
        raise Blocked(MESSAGE)
    return good


def problem(url: str) -> str:
    url = url.strip()
    if not url:
        return ""
    try:
        parts = urllib.parse.urlsplit(url)
        host, port = parts.hostname, parts.port
    except ValueError:
        return "That address doesn't look right. Check it and try again."
    if parts.scheme not in ("http", "https") or not host:
        return "Start the address with https:// or http://."
    try:
        reachable(host, port or (443 if parts.scheme == "https" else 80))
    except Blocked as exc:
        return str(exc)
    except (OSError, UnicodeError):
        return "Nowheard couldn't find that address. Check it and try again."
    return ""


def install() -> None:
    global _installed
    if _installed:
        return
    _installed = True
    connection = urllib3.util.connection
    connect = connection.create_connection
    answer = urllib3.connection.HTTPConnection.getresponse
    send = requests.adapters.HTTPAdapter.send

    def create_connection(address: tuple[str, int], *args: Any, **kwargs: Any) -> Any:
        if not hosted.on():
            return connect(address, *args, **kwargs)
        host, port = address
        problem_: Any = None
        for ip in reachable(host, port):
            try:
                sock = connect((ip, port), *args, **kwargs)
                call = getattr(_busy, "call", None)
                if call is not None:
                    call.socks.append(sock.dup())
                    call.opened.append(call.socks[-1])
                return sock
            except OSError as exc:
                problem_ = exc
        raise problem_

    def getresponse(self: Any) -> Any:
        call = getattr(_busy, "call", None)
        if call is not None and self.sock is not None:
            call.socks.append(self.sock)
        return answer(self)

    def send_guarded(self: Any, request: Any, stream: bool = False, timeout: Any = None, **kwargs: Any) -> Any:
        if not hosted.on():
            return send(self, request, stream=stream, timeout=timeout, **kwargs)
        longest = timeout if isinstance(timeout, (int, float)) else 30
        call = _Call(time.monotonic() + min(LONGEST, max(20.0, 3 * longest)))
        with _lock:
            _running[id(call)] = call
        _busy.call = call
        try:
            resp = send(self, request, stream=stream, timeout=timeout or 30, **kwargs)
            if not stream:
                _read(resp)
            return resp
        finally:
            _busy.call = None
            with _lock:
                _running.pop(id(call), None)
                for sock in call.opened:
                    sock.close()

    connection.create_connection = create_connection
    urllib3.connection.HTTPConnection.getresponse = getresponse
    requests.adapters.HTTPAdapter.send = send_guarded
    threading.Thread(target=_watch, daemon=True, name="netguard").start()


def _read(resp: Any) -> None:
    parts, size = [], 0
    for part in resp.iter_content(64 * 1024):
        size += len(part)
        if size > BIGGEST:
            resp.close()
            raise TooBig("That server sent too much data.")
        parts.append(part)
    resp._content = b"".join(parts)
    resp._content_consumed = True


def _watch() -> None:
    while True:
        time.sleep(1)
        now = time.monotonic()
        with _lock:
            for call in _running.values():
                if call.until < now:
                    call.cut()
