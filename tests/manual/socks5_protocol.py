import asyncio
from dataclasses import dataclass
from ipaddress import ip_address


@dataclass(frozen=True, slots=True)
class SocksConnect:
    host: str
    port: int
    atyp: int


async def reply(writer: asyncio.StreamWriter, status: int) -> None:
    writer.write(bytes([5, status, 0, 1]) + bytes(6))
    await writer.drain()


async def authenticate(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
    credentials: tuple[bytes, bytes] | None,
) -> bool:
    version, count = await reader.readexactly(2)
    if version != 5 or count == 0:
        return False
    methods = await reader.readexactly(count)
    method = 0 if credentials is None else 2
    if method not in methods:
        writer.write(b"\x05\xff")
        await writer.drain()
        return False
    writer.write(bytes([5, method]))
    await writer.drain()
    if credentials is None:
        return True
    version, username_length = await reader.readexactly(2)
    if version != 1 or username_length == 0:
        writer.write(b"\x01\x01")
        await writer.drain()
        return False
    username = await reader.readexactly(username_length)
    password_length = (await reader.readexactly(1))[0]
    password = await reader.readexactly(password_length)
    accepted = password_length > 0 and (username, password) == credentials
    writer.write(bytes([1, 0 if accepted else 1]))
    await writer.drain()
    return accepted


async def read_connect(
    reader: asyncio.StreamReader, writer: asyncio.StreamWriter,
) -> SocksConnect | None:
    version, command, reserved, atyp = await reader.readexactly(4)
    if version != 5 or reserved != 0:
        await reply(writer, 1)
        return None
    if command != 1:
        await reply(writer, 7)
        return None
    match atyp:
        case 1:
            host = str(ip_address(await reader.readexactly(4)))
        case 4:
            host = str(ip_address(await reader.readexactly(16)))
        case 3:
            length = (await reader.readexactly(1))[0]
            if length == 0:
                await reply(writer, 1)
                return None
            host = (await reader.readexactly(length)).decode("ascii")
        case _:
            await reply(writer, 8)
            return None
    port = int.from_bytes(await reader.readexactly(2), "big")
    return SocksConnect(host, port, atyp)
