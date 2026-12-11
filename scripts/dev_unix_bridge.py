#!/usr/bin/env python3
"""Puente TCP <-> Unix socket para conectar contenedores rootless dev con llama-swap.

En Docker rootless con `slirp4netns --disable-host-loopback`, los contenedores no
pueden alcanzar `127.0.0.1` del host. Este puente escucha en un socket Unix dentro
de `$XDG_RUNTIME_DIR` (directorio `0700` privado del usuario) y reenvía cada conexión
a `127.0.0.1:18120` en el host.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import signal
from pathlib import Path


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while chunk := await reader.read(65536):
            writer.write(chunk)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionResetError, BrokenPipeError, OSError):
        pass


async def _handle_client(
    client_reader: asyncio.StreamReader,
    client_writer: asyncio.StreamWriter,
    target_host: str,
    target_port: int,
) -> None:
    try:
        upstream_reader, upstream_writer = await asyncio.open_connection(target_host, target_port)
    except OSError:
        client_writer.close()
        with contextlib.suppress(OSError):
            await client_writer.wait_closed()
        return

    try:
        t1 = asyncio.create_task(_pipe(client_reader, upstream_writer))
        t2 = asyncio.create_task(_pipe(upstream_reader, client_writer))
        await asyncio.gather(t1, t2, return_exceptions=True)
    finally:
        for w in (client_writer, upstream_writer):
            with contextlib.suppress(OSError):
                w.close()


async def run_bridge(socket_path: Path, target_host: str, target_port: int) -> None:
    socket_path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(socket_path.parent, 0o700)
    if socket_path.exists():
        socket_path.unlink()

    server = await asyncio.start_unix_server(
        lambda r, w: _handle_client(r, w, target_host, target_port),
        path=str(socket_path),
    )
    # El directorio padre ($XDG_RUNTIME_DIR) es 0700; 0666 permite al worker nginx
    # dentro del contenedor rootless conectarse al socket bind-mounteado.
    os.chmod(socket_path, 0o666)

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        async with server:
            await stop_event.wait()
    finally:
        socket_path.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Puente Unix socket -> TCP loopback para llama-swap en modo dev."
    )
    parser.add_argument("--socket", type=Path, required=True, help="Ruta del Unix socket a crear")
    parser.add_argument("--target-host", default="127.0.0.1")
    parser.add_argument("--target-port", type=int, default=18120)
    args = parser.parse_args(argv)

    asyncio.run(run_bridge(args.socket, args.target_host, args.target_port))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
