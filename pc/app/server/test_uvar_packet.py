"""Packet-shape tests for the SmartFox-style sys frames.

The layouts below are taken from the client:
  SocketServerClient.handleBinaryMessage -> ByteArray.readByte() kind
  BinaryMsgReader.handleMessage        -> readShort() action, readInt() roomId
  BinaryMsgReader.handleUserVarsUpdate -> readInt() userId, readShort() count
  BinaryMsgReader.populateVariables    -> readUTF name, readByte type, readUTF value
"""
import struct
import unittest

from game_server import sys_packet, utf, DN_UVARS


def read_utf(buf: bytes, pos: int):
    n = struct.unpack(">h", buf[pos:pos + 2])[0]
    end = pos + 2 + n
    return buf[pos + 2:end].decode("utf-8"), end


def parse_frame(frame: bytes) -> dict:
    """Decode a frame the way the AS3 client does. Returns the parsed fields."""
    length = struct.unpack(">i", frame[0:4])[0]
    payload = frame[4:4 + length]
    assert len(payload) == length, f"frame length {length} != payload {len(payload)}"
    pos = 0
    kind = payload[pos]
    pos += 1
    action, room_id = struct.unpack(">hi", payload[pos:pos + 6])
    pos += 6
    return {"kind": kind, "action": action, "room": room_id,
            "body": payload[pos:], "pos": pos}


class UvarsUpdatePacket(unittest.TestCase):
    def test_body_layout_matches_client(self):
        room, uid, fp = 123, 7, "42,266,小炎"
        body = struct.pack(">i", uid) + struct.pack(">h", 1)
        body += utf("fp") + b"s" + utf(fp)
        frame = sys_packet(DN_UVARS, room, body)

        head = parse_frame(frame)
        self.assertEqual(head["kind"], 0)
        self.assertEqual(head["action"], 20039)
        self.assertEqual(head["room"], room)

        buf, pos = head["body"], 0
        got_uid = struct.unpack(">i", buf[pos:pos + 4])[0]
        pos += 4
        self.assertEqual(got_uid, uid, "user id must lead the body, no room id")

        count = struct.unpack(">h", buf[pos:pos + 2])[0]
        pos += 2
        self.assertEqual(count, 1)

        name, pos = read_utf(buf, pos)
        vtype = chr(buf[pos])
        pos += 1
        value, pos = read_utf(buf, pos)
        self.assertEqual((name, vtype, value), ("fp", "s", fp))
        self.assertEqual(pos, len(buf), "no trailing bytes after the variables")


if __name__ == "__main__":
    unittest.main(verbosity=2)
