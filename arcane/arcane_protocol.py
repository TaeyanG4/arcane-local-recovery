"""Wire formats recovered from the Korean Arcane 1.10.0 client.

See docs/protocol-notes.md for original executable addresses and limitations.
"""
import struct

LOGIN = 0x0200
STATUS = 0x1200
CHARACTER_LIST = 0x1201
MAX_FRAME_SIZE = 1024 * 1024


class ProtocolError(ValueError):
    """A malformed/unsupported packet. Messages never include raw input."""


def frame(marker: bytes, payload: bytes) -> bytes:
    size = len(payload) + 5
    if marker not in (b"#", b"%") or not 6 <= size <= MAX_FRAME_SIZE:
        raise ProtocolError("invalid frame header")
    return marker + struct.pack("<I", size) + payload


class FrameReader:
    """Accumulate TCP fragments, yielding complete frames in wire order."""

    def __init__(self):
        self.buffer = bytearray()

    def feed(self, data: bytes):
        self.buffer.extend(data)
        while self.buffer:
            if self.buffer[0] not in (ord("#"), ord("%")):
                raise ProtocolError("invalid frame marker")
            if len(self.buffer) < 5:
                return
            size = struct.unpack_from("<I", self.buffer, 1)[0]
            if not 6 <= size <= MAX_FRAME_SIZE:
                raise ProtocolError("invalid frame size")
            if len(self.buffer) < size:
                return
            marker, payload = bytes(self.buffer[:1]), bytes(self.buffer[5:size])
            del self.buffer[:size]
            yield marker, payload


class ArchiveReader:
    """The ANSI MFC CArchive subset used by the login serializer."""

    def __init__(self, data: bytes):
        self.data = data
        self.position = 0

    def read(self, size: int) -> bytes:
        end = self.position + size
        if size < 0 or end > len(self.data):
            raise ProtocolError("truncated archive")
        result = self.data[self.position:end]
        self.position = end
        return result

    def cstring(self) -> bytes:
        size = self.read(1)[0]
        if size == 0xFF:
            size = struct.unpack("<H", self.read(2))[0]
            if size == 0xFFFE:
                raise ProtocolError("Unicode archive is unsupported by this local login")
            if size == 0xFFFF:
                size = struct.unpack("<I", self.read(4))[0]
        if size > 4096:
            raise ProtocolError("login field too long")
        return self.read(size)


def cstring(value: str) -> bytes:
    raw = value.encode("cp949")
    if len(raw) < 0xFF:
        prefix = bytes([len(raw)])
    elif len(raw) < 0xFFFE:
        prefix = b"\xff" + struct.pack("<H", len(raw))
    else:
        prefix = b"\xff\xff\xff" + struct.pack("<I", len(raw))
    return prefix + raw


def parse_login(payload: bytes) -> tuple[bytes, bytes]:
    reader = ArchiveReader(payload)
    if struct.unpack("<I", reader.read(4))[0] != LOGIN:
        raise ProtocolError("unexpected login opcode")
    account, password = reader.cstring(), reader.cstring()
    if reader.position != len(payload):
        raise ProtocolError("unexpected trailing login data")
    return account, password


def handshake(session_id: int) -> bytes:
    return frame(b"%", b"D" + struct.pack("<I", session_id))


def empty_character_list() -> bytes:
    # CByteArray::Serialize: WORD count, followed by one enabled flag per slot.
    # The UI indexes all five flags directly, so an empty array is unsafe.
    slot_flags = struct.pack("<H", 5) + b"\x01" * 5
    # Five DWORD presence flags, then a BYTE (0 enables character creation UI).
    payload = struct.pack("<I", CHARACTER_LIST) + slot_flags + bytes(20) + b"\x00"
    return frame(b"#", payload)


def status(message: str) -> bytes:
    return frame(b"#", struct.pack("<I", STATUS) + cstring(message))
