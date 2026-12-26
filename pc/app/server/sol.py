"""Write Ruffle .sol SharedObject files (format reverse-engineered from samples).

Layout: 00 BF | u32 be length | "TCSO" | u32 version | u32 name_len | name
        | u32 amf_version(3) | (U29S key, AMF3 value)* | 00
"""
from __future__ import annotations

import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import amf3  # noqa: E402


def u29s(s: str) -> bytes:
    raw = s.encode("utf-8")
    n = len(raw)
    out = bytearray()
    if n < 0x80:
        out.append((n << 1) | 1)
    elif n < 0x4000:
        out += bytes([((n << 1) | 1) >> 7 | 0x80, ((n << 1) | 1) & 0x7F])
    else:
        raise ValueError("key too long")
    return bytes(out) + raw


def build(name: str, props: dict) -> bytes:
    body = bytearray(b"TCSO")
    body += struct.pack(">I", 0x00040000)
    nb = name.encode("utf-8")
    body += struct.pack(">I", len(nb)) + nb
    body += struct.pack(">I", 3)
    for k, v in props.items():
        body += u29s(k)
        body += amf3.encode(v)
    body += b"\x00"
    return b"\x00\xbf" + struct.pack(">I", len(body)) + bytes(body)


def main() -> None:
    out = Path(sys.argv[1])
    name = sys.argv[2]
    props = {}
    for pair in sys.argv[3:]:
        k, _, v = pair.partition("=")
        props[k] = v
    if name is None:
        name = out.stem
    out.write_bytes(build(name, props))
    print(f"wrote {out} ({out.stat().st_size}b) name={name} props={list(props)}")


if __name__ == "__main__":
    main()
