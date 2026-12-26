"""Minimal WebSocket -> TCP relay for Ruffle's socketProxy option.

Ruffle's web build cannot open raw TCP sockets.  A SocketProxy entry maps a
Flash host/port pair to a WebSocket URL; this server accepts that WebSocket and
pipes bytes to the local game server (default 127.0.0.1:9339).  If Ruffle sends
a JSON connect header first it is consumed, otherwise all frames are raw TCP
payload.
"""
import asyncio
import json
import sys

import websockets

TARGET = ("127.0.0.1", 9339)


async def pipe_ws_to_tcp(ws, writer):
    try:
        async for msg in ws:
            data = msg.encode() if isinstance(msg, str) else msg
            if data.startswith(b"{"):
                try:
                    obj = json.loads(data)
                except ValueError:
                    pass
                else:
                    print("[wsproxy] header", obj, flush=True)
                    continue
            writer.write(data)
            await writer.drain()
    except websockets.ConnectionClosed:
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def pipe_tcp_to_ws(reader, ws):
    try:
        while True:
            data = await reader.read(65536)
            if not data:
                break
            await ws.send(data)
    except (websockets.ConnectionClosed, ConnectionResetError):
        pass
    finally:
        try:
            await ws.close()
        except Exception:
            pass


async def handler(ws):
    path = getattr(ws, "request", None)
    print("[wsproxy] connection", path and path.path, flush=True)
    try:
        reader, writer = await asyncio.open_connection(*TARGET)
    except OSError as exc:
        print("[wsproxy] tcp fail", exc, flush=True)
        await ws.close()
        return
    await asyncio.gather(pipe_ws_to_tcp(ws, writer),
                         pipe_tcp_to_ws(reader, ws))


async def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8082
    async with websockets.serve(handler, "0.0.0.0", port,
                                max_size=None, compression=None):
        print(f"[wsproxy] ws://0.0.0.0:{port} -> {TARGET[0]}:{TARGET[1]}",
              flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
