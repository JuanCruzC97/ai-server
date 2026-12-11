"""Tests unitarios offline para scripts/dev_unix_bridge.py."""

from __future__ import annotations

import asyncio
import contextlib
import stat
from pathlib import Path

from scripts.dev_unix_bridge import run_bridge


async def _echo_tcp(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    data = await reader.read(1024)
    writer.write(b"ECHO:" + data)
    await writer.drain()
    writer.close()
    await writer.wait_closed()


def test_unix_bridge_forwards_to_tcp_and_cleans_up_socket(tmp_path: Path) -> None:
    async def scenario() -> None:
        tcp_server = await asyncio.start_server(_echo_tcp, "127.0.0.1", 0)
        port = tcp_server.sockets[0].getsockname()[1]
        sock_dir = tmp_path / "private-runtime"
        sock_path = sock_dir / "bridge.sock"

        bridge_task = asyncio.create_task(run_bridge(sock_path, "127.0.0.1", port))
        try:
            for _ in range(50):
                if sock_path.exists():
                    break
                await asyncio.sleep(0.02)
            assert sock_path.exists()
            assert stat.S_IMODE(sock_dir.stat().st_mode) == 0o700
            assert stat.S_IMODE(sock_path.stat().st_mode) == 0o666

            reader, writer = await asyncio.open_unix_connection(str(sock_path))
            writer.write(b"ping-llama-swap")
            await writer.drain()
            writer.write_eof()
            reply = await reader.read(1024)
            writer.close()
            await writer.wait_closed()
            assert reply == b"ECHO:ping-llama-swap"
        finally:
            bridge_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await bridge_task
            tcp_server.close()
            await tcp_server.wait_closed()

        assert not sock_path.exists()

    asyncio.run(scenario())
