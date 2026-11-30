"""Local egress-filtering HTTP proxy (SSRF protection for every browser process).

All Chrome instances launched by AODA Shield (Python Playwright, Node Playwright, Puppeteer used by
Pa11y and Accessibility Insights, and Lighthouse's chrome-launcher) are started with
``--proxy-server=http://127.0.0.1:<port>`` and ``--proxy-bypass-list=<-loopback>`` so that *every*
network request – top-level navigations, redirects, sub-resources, fetch/XHR and WebSockets –
passes through this proxy.

For each request the proxy:
  * resolves the destination hostname itself,
  * rejects it if any resolved address is loopback/private/link-local/reserved/metadata,
  * rejects ports outside ``EGRESS_ALLOWED_PORTS``,
  * connects to the exact IP address it validated (prevents DNS-rebinding/TOCTOU attacks).

Plain-HTTP requests are forwarded with ``Connection: close`` so one client connection can never be
reused to reach a different host.
"""
from __future__ import annotations

import asyncio
import logging
import socket
from typing import Optional
from urllib.parse import urlsplit

from backend.config import settings
from backend.utils.url_security import hostname_allowed, ip_allowed

logger = logging.getLogger(__name__)

_HOP_BY_HOP = {b"proxy-connection", b"connection", b"keep-alive", b"proxy-authorization", b"te", b"trailer", b"upgrade"}


class EgressProxy:
    def __init__(self, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self.port = port
        self._server: Optional[asyncio.base_events.Server] = None
        self.blocked: list[str] = []  # recent blocked destinations (for diagnostics)

    @property
    def url(self) -> str:
        return f"http://{self.host}:{self.port}"

    async def start(self) -> None:
        if self._server:
            return
        self._server = await asyncio.start_server(self._handle, self.host, self.port)
        self.port = self._server.sockets[0].getsockname()[1]
        logger.info("Egress proxy listening on %s", self.url)

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    # ------------------------------------------------------------------------------------------
    async def _resolve_and_check(self, host: str, port: int) -> str:
        host = host.strip("[]")
        if not settings.allow_private_targets and port not in settings.allowed_ports:
            raise PermissionError(f"port {port} not allowed")
        if not hostname_allowed(host):
            raise PermissionError(f"host {host} not allowed")
        loop = asyncio.get_running_loop()
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ips = [info[4][0] for info in infos]
        if not ips:
            raise PermissionError(f"host {host} did not resolve")
        for ip in ips:
            if not ip_allowed(ip):
                raise PermissionError(f"host {host} resolves to non-public address {ip}")
        return ips[0]

    def _record_block(self, target: str, reason: str) -> None:
        logger.info("Egress proxy blocked %s: %s", target, reason)
        self.blocked.append(f"{target}: {reason}")
        del self.blocked[:-200]

    @staticmethod
    async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                data = await reader.read(65536)
                if not data:
                    break
                writer.write(data)
                await writer.drain()
        except (ConnectionError, asyncio.CancelledError, OSError):
            pass
        finally:
            try:
                writer.close()
            except Exception:  # pragma: no cover
                pass

    async def _tunnel(self, c_reader, c_writer, u_reader, u_writer) -> None:
        await asyncio.gather(self._pipe(c_reader, u_writer), self._pipe(u_reader, c_writer))

    async def _deny(self, writer: asyncio.StreamWriter, code: int = 403, msg: str = "Forbidden") -> None:
        body = f"AODA Shield egress policy: {msg}\n".encode()
        writer.write(
            f"HTTP/1.1 {code} {msg}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode() + body
        )
        try:
            await writer.drain()
        finally:
            writer.close()

    async def _handle(self, c_reader: asyncio.StreamReader, c_writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(c_reader.readuntil(b"\r\n\r\n"), timeout=30)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ConnectionError):
            c_writer.close()
            return
        try:
            request_line, *header_lines = head[:-4].split(b"\r\n")
            method, target, version = request_line.decode("latin-1").split(" ", 2)
        except ValueError:
            await self._deny(c_writer, 400, "Bad Request")
            return

        if method.upper() == "CONNECT":
            host, _, port_s = target.rpartition(":")
            try:
                port = int(port_s)
                ip = await self._resolve_and_check(host, port)
            except (PermissionError, ValueError, OSError) as exc:
                self._record_block(target, str(exc))
                await self._deny(c_writer, 403, "Destination blocked")
                return
            try:
                u_reader, u_writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=20)
            except (OSError, asyncio.TimeoutError):
                await self._deny(c_writer, 502, "Bad Gateway")
                return
            c_writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await c_writer.drain()
            await self._tunnel(c_reader, c_writer, u_reader, u_writer)
            return

        # Plain HTTP with absolute-form request target.
        parts = urlsplit(target)
        if parts.scheme.lower() != "http" or not parts.hostname:
            await self._deny(c_writer, 400, "Only absolute http:// requests are proxied")
            return
        port = parts.port or 80
        try:
            ip = await self._resolve_and_check(parts.hostname, port)
        except (PermissionError, OSError) as exc:
            self._record_block(target, str(exc))
            await self._deny(c_writer, 403, "Destination blocked")
            return
        try:
            u_reader, u_writer = await asyncio.wait_for(asyncio.open_connection(ip, port), timeout=20)
        except (OSError, asyncio.TimeoutError):
            await self._deny(c_writer, 502, "Bad Gateway")
            return
        origin_form = parts.path or "/"
        if parts.query:
            origin_form += "?" + parts.query
        headers = [h for h in header_lines if h.split(b":", 1)[0].strip().lower() not in _HOP_BY_HOP]
        headers.append(b"Connection: close")
        u_writer.write(f"{method} {origin_form} {version}\r\n".encode("latin-1") + b"\r\n".join(headers) + b"\r\n\r\n")
        await u_writer.drain()
        await self._tunnel(c_reader, c_writer, u_reader, u_writer)


_proxy: Optional[EgressProxy] = None


async def get_egress_proxy() -> EgressProxy:
    global _proxy
    if _proxy is None:
        _proxy = EgressProxy()
    await _proxy.start()
    return _proxy


async def shutdown_egress_proxy() -> None:
    global _proxy
    if _proxy is not None:
        await _proxy.stop()
        _proxy = None
