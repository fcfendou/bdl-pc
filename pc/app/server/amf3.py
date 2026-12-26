"""Minimal AMF3 codec (enough for the 超凡巴迪龙 client protocol).

Implemented markers: undefined/null/false/true/integer/double/string/xml/date/
array/object/bytearray/dictionary.  Reference tables are per-message (a fresh
Decoder/Encoder per AMF body), which is how Flash's ByteArray works.
"""
from __future__ import annotations

import struct
from typing import Any


class Undefined:
    def __repr__(self) -> str:
        return "undefined"


UNDEFINED = Undefined()


class ByteArray(bytes):
    pass


class AmfObject(dict):
    """Plain dynamic object; kept as a dict subclass so callers can mutate it."""


class Decoder:
    def __init__(self, data: bytes, pos: int = 0):
        self.data = data
        self.pos = pos
        self.strings: list[str] = []
        self.objects: list[Any] = []
        self.traits: list[Any] = []

    # -- primitives -------------------------------------------------
    def _u8(self) -> int:
        b = self.data[self.pos]
        self.pos += 1
        return b

    def _read(self, n: int) -> bytes:
        b = self.data[self.pos:self.pos + n]
        self.pos += n
        return b

    def read_u29(self) -> int:
        n = 0
        for _ in range(3):
            b = self._u8()
            n = (n << 7) | (b & 0x7F)
            if not b & 0x80:
                return n
        return (n << 8) | self._u8()

    def read_double(self) -> float:
        return struct.unpack(">d", self._read(8))[0]

    def read_string(self) -> str:
        ref = self.read_u29()
        if ref & 1 == 0:
            return self.strings[ref >> 1]
        n = ref >> 1
        if n == 0:
            return ""
        s = self._read(n).decode("utf-8", "surrogatepass")
        self.strings.append(s)
        return s

    # -- values -----------------------------------------------------
    def read_value(self) -> Any:
        marker = self._u8()
        return self._read_marker(marker)

    def _read_marker(self, marker: int) -> Any:
        if marker == 0x00:
            return UNDEFINED
        if marker == 0x01:
            return None
        if marker == 0x02:
            return False
        if marker == 0x03:
            return True
        if marker == 0x04:
            n = self.read_u29()
            if n & 0x10000000:
                n -= 0x20000000
            return n
        if marker == 0x05:
            return self.read_double()
        if marker == 0x06:
            return self.read_string()
        if marker in (0x07, 0x0B):  # XMLDocument / XML
            ref = self.read_u29()
            if ref & 1 == 0:
                return self.objects[ref >> 1]
            s = self._read(ref >> 1).decode("utf-8", "surrogatepass")
            self.objects.append(s)
            return s
        if marker == 0x08:  # Date
            ref = self.read_u29()
            if ref & 1 == 0:
                return self.objects[ref >> 1]
            ms = self.read_double()
            self.objects.append(("date", ms))
            return ("date", ms)
        if marker == 0x09:  # Array
            ref = self.read_u29()
            if ref & 1 == 0:
                return self.objects[ref >> 1]
            count = ref >> 1
            dense: list[Any] = []
            self.objects.append(dense)
            # AMF3 order is: dense count, associative key/value pairs,
            # empty-string terminator, then the dense values.
            assoc: list[Any] = []
            while True:
                key = self.read_string()
                if key == "":
                    break
                assoc.append((key, self.read_value()))
            for _ in range(count):
                dense.append(self.read_value())
            if assoc:
                dense.extend(assoc)
            return dense
        if marker == 0x0A:  # Object
            return self._read_object()
        if marker == 0x0C:  # ByteArray
            ref = self.read_u29()
            if ref & 1 == 0:
                return self.objects[ref >> 1]
            raw = ByteArray(self._read(ref >> 1))
            self.objects.append(raw)
            return raw
        if marker == 0x11:  # Dictionary
            ref = self.read_u29()
            if ref & 1 == 0:
                return self.objects[ref >> 1]
            strong = self._u8() != 0
            d: dict[Any, Any] = {}
            self.objects.append(d)
            while True:
                key = self.read_value()
                if key is None:
                    break
                d[key] = self.read_value()
            return d
        raise ValueError(f"unsupported AMF3 marker 0x{marker:02x} at {self.pos - 1}")

    def _read_object(self) -> Any:
        ref = self.read_u29()
        if ref & 1 == 0:
            return self.objects[ref >> 1]
        if ref & 2 == 0:
            traits = self.traits[ref >> 2]
        else:
            traits_id = ref >> 2
            externalizable = bool(traits_id & 1)
            dynamic = bool(traits_id & 2)
            sealed_count = traits_id >> 2
            class_name = self.read_string()
            sealed = [self.read_string() for _ in range(sealed_count)]
            traits = (class_name, sealed, dynamic, externalizable)
            self.traits.append(traits)
        class_name, sealed, dynamic, externalizable = traits
        obj = AmfObject()
        obj["__class__"] = class_name
        self.objects.append(obj)
        for name in sealed:
            obj[name] = self.read_value()
        if dynamic:
            while True:
                key = self.read_string()
                if key == "":
                    break
                obj[key] = self.read_value()
        if externalizable:
            obj["__external__"] = self.read_value()
        return obj


class Encoder:
    def __init__(self):
        self.out = bytearray()
        self.strings: dict[str, int] = {}
        self.objects: list[Any] = []
        self.traits: list[Any] = []
        self._object_ids: dict[int, int] = {}

    def write_u29(self, n: int) -> None:
        n &= 0x1FFFFFFF
        if n < 0x80:
            self.out.append(n)
        elif n < 0x4000:
            self.out += bytes([(n >> 7) | 0x80, n & 0x7F])
        elif n < 0x200000:
            self.out += bytes([(n >> 14) | 0x80, ((n >> 7) & 0x7F) | 0x80, n & 0x7F])
        else:
            self.out += bytes([(n >> 22) | 0x80, ((n >> 15) & 0x7F) | 0x80,
                               ((n >> 8) & 0x7F) | 0x80, n & 0xFF])

    def write_string(self, s: str, allow_ref: bool = False) -> None:
        if allow_ref and s in self.strings:
            self.write_u29(self.strings[s] << 1)
            return
        raw = s.encode("utf-8")
        self.write_u29((len(raw) << 1) | 1)
        self.out += raw
        self.strings[s] = len(self.strings)

    def write_value(self, v: Any) -> None:
        if v is UNDEFINED:
            self.out.append(0x00)
        elif v is None:
            self.out.append(0x01)
        elif v is True:
            self.out.append(0x03)
        elif v is False:
            self.out.append(0x02)
        elif isinstance(v, int) and not isinstance(v, bool):
            if -0x10000000 <= v <= 0x0FFFFFFF:
                self.out.append(0x04)
                self.write_u29(v)
            else:
                self.out.append(0x05)
                self.out += struct.pack(">d", float(v))
        elif isinstance(v, float):
            self.out.append(0x05)
            self.out += struct.pack(">d", v)
        elif isinstance(v, (bytes, ByteArray)):
            self.out.append(0x0C)
            self.write_u29((len(v) << 1) | 1)
            self.out += bytes(v)
        elif isinstance(v, str):
            self.out.append(0x06)
            self.write_string(v)
        elif isinstance(v, (list, tuple)):
            self.out.append(0x09)
            self.write_u29((len(v) << 1) | 1)
            self.write_string("")  # no associative entries, then dense values
            for item in v:
                self.write_value(item)
        elif isinstance(v, dict):
            self.write_object(v)
        else:
            raise ValueError(f"cannot AMF3-encode {type(v)!r}")

    def write_object(self, d: dict) -> None:
        obj_id = id(d)
        if obj_id in self._object_ids and False:
            self.out.append(0x0A)
            self.write_u29(self._object_ids[obj_id] << 1)
            return
        self._object_ids[obj_id] = len(self.objects)
        self.objects.append(d)
        class_name = d.get("__class__", "")
        sealed = d.get("__sealed__") or []
        dynamic = True
        # U29O: inline object | inline traits | (dynamic<<3) | sealed<<4
        flags = 0b11 | (0b1000 if dynamic else 0) | (len(sealed) << 4)
        self.out.append(0x0A)
        self.write_u29(flags)
        self.write_string(class_name)
        for name in sealed:
            self.write_string(name)
        for name in sealed:
            self.write_value(d.get(name))
        if dynamic:
            for k, val in d.items():
                if k in ("__class__", "__sealed__") or k in sealed:
                    continue
                self.write_string(str(k))
                self.write_value(val)
            self.out.append(0x01)  # empty-string terminator (inline)


def decode(data: bytes) -> Any:
    return Decoder(data).read_value()


def encode(value: Any) -> bytes:
    enc = Encoder()
    enc.write_value(value)
    return bytes(enc.out)
