"""For scripts/test-like-ci.sh: the databases answer on localhost, on ::1 and 127.0.0.1, like the ports of GitHub's services."""
import asyncio
import sys

SERVERS = {5432: ("postgres", 5432), 3306: ("mysql", 3306), 3307: ("mariadb", 3306), 1433: ("mssql", 1433), 27017: ("mongo", 27017)}


async def copy(reader, writer):
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except OSError:
        pass
    finally:
        writer.close()


def forward(host, port):
    async def handle(reader, writer):
        try:
            there = await asyncio.open_connection(host, port)
        except OSError:  # not started yet
            return writer.close()
        await asyncio.gather(copy(reader, there[1]), copy(there[0], writer))
    return handle


async def main(prefix):
    for own, (name, port) in SERVERS.items():
        for address in ("::1", "127.0.0.1"):
            await asyncio.start_server(forward(f"{prefix}-{name}", port), address, own)
    await asyncio.Event().wait()


asyncio.run(main(sys.argv[1]))
