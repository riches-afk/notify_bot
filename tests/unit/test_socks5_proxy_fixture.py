import asyncio
import ssl
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from ipaddress import ip_address
from unittest import IsolatedAsyncioTestCase
from urllib.parse import urlsplit

from python_socks.async_.asyncio import Proxy

from tests.manual.socks5_proxy import SocksConnect, SocksProxy, socks5_proxy
from tests.sources.tls_fixture import tls_certificate


@asynccontextmanager
async def wire(
    proxy: SocksProxy,
) -> AsyncIterator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    port = urlsplit(proxy.url).port
    assert port is not None
    async with asyncio.timeout(5):
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            yield reader, writer
        finally:
            writer.close()
            await writer.wait_closed()


async def greeting(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    writer.write(b"\x05\x01\x00")
    await writer.drain()
    assert await reader.readexactly(2) == b"\x05\x00"


async def request(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter, target: SocksConnect,
) -> bytes:
    match target.atyp:
        case 3:
            host = target.host.encode("ascii")
            address = bytes([len(host)]) + host
        case 1 | 4:
            address = ip_address(target.host).packed
        case _:
            raise AssertionError("unsupported test address")
    writer.write(bytes([5, 1, 0, target.atyp]) + address + target.port.to_bytes(2, "big"))
    await writer.drain()
    return await reader.readexactly(10)


class SocksProxyFixtureTests(IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.tasks = await self.enterAsyncContext(asyncio.TaskGroup())
        self.origin_count = 0
        self.origin_drained = asyncio.Event()
        self.origin = await asyncio.start_server(self.accept, "127.0.0.1", 0)
        await self.enterAsyncContext(self.origin)
        self.port = self.origin.sockets[0].getsockname()[1]

    def accept(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.origin_count += 1
        self.tasks.create_task(self.echo(reader, writer))

    async def echo(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while data := await reader.read(4096):
                writer.write(data)
                await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()
            self.origin_drained.set()

    async def test_forwards_bytes_when_no_auth_and_ipv4_connect_succeed(self) -> None:
        """Given loopback echo; When tunneling without auth; Then bytes and IP ATYP survive."""
        async with socks5_proxy() as proxy, wire(proxy) as (reader, writer):
            await greeting(reader, writer)
            target = SocksConnect("127.0.0.1", self.port, 1)
            self.assertEqual((await request(reader, writer, target))[1], 0)
            payload = b"synthetic-body" * 2048
            writer.write(payload)
            await writer.drain()
            self.assertEqual(await reader.readexactly(len(payload)), payload)
            self.assertEqual(proxy.requests, (target,))
            self.assertEqual((proxy.connection_count, proxy.auth_failures), (1, 0))

    async def test_forwards_domain_when_installed_client_uses_remote_dns(self) -> None:
        """Given an explicit invalid-TLD alias; When using rdns; Then proxy records a domain."""
        async with asyncio.timeout(5), socks5_proxy(aliases=("proxy-target.invalid",)) as proxy:
            client = Proxy.from_url(proxy.url, rdns=True)
            sock = await client.connect("proxy-target.invalid", self.port, timeout=2)
            reader, writer = await asyncio.open_connection(sock=sock)
            try:
                writer.write(b"remote-dns")
                await writer.drain()
                self.assertEqual(await reader.readexactly(10), b"remote-dns")
                self.assertEqual(
                    proxy.requests, (SocksConnect("proxy-target.invalid", self.port, 3),),
                )
            finally:
                writer.close()
                await writer.wait_closed()

    async def test_accepts_auth_when_rfc1929_credentials_match(self) -> None:
        """Given required auth; When credentials match; Then forward without exposing secrets."""
        async with socks5_proxy(credentials=("fixture-user", "fixture-password")) as proxy:
            client = Proxy.from_url(proxy.url.replace("://", "://fixture-user:fixture-password@"))
            sock = await client.connect("127.0.0.1", self.port, timeout=2)
            reader, writer = await asyncio.open_connection(sock=sock)
            try:
                writer.write(b"authenticated")
                await writer.drain()
                self.assertEqual(await reader.readexactly(13), b"authenticated")
                self.assertNotIn("fixture-password", proxy.url + repr(proxy) + repr(proxy.requests))
                self.assertEqual(proxy.auth_failures, 0)
            finally:
                writer.close()
                await writer.wait_closed()

    async def test_denies_origin_when_auth_is_wrong_or_unavailable(self) -> None:
        """Given required auth; When wrong or missing; Then close before any origin connect."""
        async with socks5_proxy(credentials=("user", "password")) as proxy:
            for offered, expected in ((b"\x00", b"\x05\xff"), (b"\x02", b"\x05\x02")):
                async with wire(proxy) as (reader, writer):
                    writer.write(b"\x05\x01" + offered)
                    await writer.drain()
                    self.assertEqual(await reader.readexactly(2), expected)
                    if offered == b"\x02":
                        writer.write(b"\x01\x04user\x05wrong")
                        await writer.drain()
                        self.assertEqual(await reader.readexactly(2), b"\x01\x01")
                    self.assertEqual(await reader.read(), b"")
            self.assertEqual((self.origin_count, proxy.auth_failures, proxy.requests), (0, 2, ()))

    async def test_denies_origin_when_reject_mode_is_enabled(self) -> None:
        """Given a live loopback origin; When reject is set; Then record CONNECT but never dial."""
        async with socks5_proxy(reject=True) as proxy, wire(proxy) as (reader, writer):
            await greeting(reader, writer)
            target = SocksConnect("127.0.0.1", self.port, 1)
            self.assertEqual((await request(reader, writer, target))[1], 2)
            self.assertEqual(await reader.read(), b"")
            self.assertEqual((self.origin_count, proxy.requests), (0, (target,)))

    async def test_denies_remote_when_host_is_not_explicitly_allowed(self) -> None:
        """Given no aliases; When sending public IPs/domains; Then deny without DNS or dial."""
        async with socks5_proxy() as proxy:
            for host, atyp in (("192.0.2.1", 1), ("unlisted.invalid", 3), ("2001:db8::1", 4)):
                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    target = SocksConnect(host, 443, atyp)
                    self.assertEqual((await request(reader, writer, target))[1], 2)
                    self.assertEqual(await reader.read(), b"")
            self.assertEqual(self.origin_count, 0)

    async def test_bounds_records_when_many_connects_are_denied(self) -> None:
        """Given many CONNECTs; When exceeding capacity; Then keep only recent metadata."""
        async with socks5_proxy(reject=True) as proxy:
            for port in range(1, 71):
                async with wire(proxy) as (reader, writer):
                    await greeting(reader, writer)
                    await request(reader, writer, SocksConnect("127.0.0.1", port, 1))
                    self.assertEqual(await reader.read(), b"")
            self.assertEqual(proxy.connection_count, 70)
            self.assertEqual(tuple(record.port for record in proxy.requests), tuple(range(7, 71)))

    async def test_closes_handshake_when_client_stalls_or_sends_malformed_input(self) -> None:
        """Given incomplete/invalid negotiations; When timeout or parse fails; Then close safely."""
        async with socks5_proxy() as proxy:
            for payload in (b"\x05", b"\x04\x01\x00", b"\x05\x00"):
                async with wire(proxy) as (reader, writer):
                    writer.write(payload)
                    await writer.drain()
                    self.assertIn(await reader.read(), (b"", b"\x05\xff"))
            self.assertEqual((self.origin_count, proxy.requests), (0, ()))

    async def test_bounds_connections_when_idle_clients_exhaust_capacity(self) -> None:
        """Given 16 idle peers; When another arrives; Then refuse excess work and drain all."""
        before = asyncio.all_tasks()
        async with AsyncExitStack() as clients, socks5_proxy() as proxy:
            for _ in range(16):
                reader, writer = await clients.enter_async_context(wire(proxy))
                await greeting(reader, writer)
            async with wire(proxy) as (reader, writer):
                self.assertEqual(await reader.read(), b"")
            self.assertEqual((proxy.active_connections, proxy.capacity_rejections), (16, 1))
        self.assertEqual((proxy.closed, proxy.active_connections), (True, 0))
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_drains_connections_when_context_owner_is_cancelled(self) -> None:
        """Given an idle peer; When cancelling its fixture owner; Then propagate after drain."""
        ready = asyncio.Event()

        async def owner() -> SocksProxy:
            async with socks5_proxy() as proxy, wire(proxy) as (reader, writer):
                await greeting(reader, writer)
                ready.set()
                await reader.read()
            return proxy

        before = asyncio.all_tasks()
        pending = asyncio.create_task(owner())
        await asyncio.wait_for(ready.wait(), 5)
        pending.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await asyncio.wait_for(pending, 5)
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_preserves_caller_error_when_context_body_raises(self) -> None:
        """Given a caller failure; When leaving the fixture; Then drain without wrapping it."""
        failure = LookupError("synthetic caller failure")
        with self.assertRaises(LookupError) as raised:
            async with socks5_proxy() as proxy:
                raise failure
        self.assertIs(raised.exception, failure)
        self.assertTrue(proxy.closed)

    async def test_drains_owned_connections_when_context_exits_with_idle_peers(self) -> None:
        """Given idle tunnel and handshake; When exiting; Then drain owned tasks and listener."""
        before = asyncio.all_tasks()
        async with asyncio.timeout(5):
            async with socks5_proxy() as proxy:
                port = urlsplit(proxy.url).port
                reader, writer = await asyncio.open_connection("127.0.0.1", port)
                idle_reader, idle_writer = await asyncio.open_connection("127.0.0.1", port)
                try:
                    await greeting(reader, writer)
                    await greeting(idle_reader, idle_writer)
                    await request(reader, writer, SocksConnect("127.0.0.1", self.port, 1))
                    self.assertEqual(proxy.active_connections, 2)
                finally:
                    self.addAsyncCleanup(writer.wait_closed)
                    self.addCleanup(writer.close)
                    self.addAsyncCleanup(idle_writer.wait_closed)
                    self.addCleanup(idle_writer.close)
            self.assertEqual((await reader.read(), await idle_reader.read()), (b"", b""))
            await self.origin_drained.wait()
            with self.assertRaises(ConnectionRefusedError):
                await asyncio.open_connection("127.0.0.1", port)
        self.assertEqual((proxy.closed, proxy.active_connections), (True, 0))
        self.assertEqual(asyncio.all_tasks(), before)

    async def test_verifies_hostname_when_tls_certificate_adds_explicit_dns_sans(self) -> None:
        """Given DNS SANs; When verifying TLS over proxy; Then alias succeeds without DNS."""
        with tls_certificate(dns_names=("proxy-target.invalid", "other-target.invalid")) as tls:
            async with (
                asyncio.timeout(5), socks5_proxy(aliases=("proxy-target.invalid",)) as proxy,
                await asyncio.start_server(
                    self.accept, "127.0.0.1", 0, ssl=tls.server_context,
                ) as origin,
            ):
                port = origin.sockets[0].getsockname()[1]
                client = Proxy.from_url(proxy.url, rdns=True)
                sock = await client.connect("proxy-target.invalid", port)
                reader, writer = await asyncio.open_connection(
                    sock=sock, ssl=tls.client_context, server_hostname="proxy-target.invalid",
                )
                try:
                    writer.write(b"verified")
                    await writer.drain()
                    self.assertEqual(await reader.readexactly(8), b"verified")
                    self.assertEqual(tls.client_context.verify_mode, ssl.CERT_REQUIRED)
                    self.assertTrue(tls.client_context.check_hostname)
                finally:
                    writer.close()
                    await writer.wait_closed()
