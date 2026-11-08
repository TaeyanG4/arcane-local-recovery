"""Socket tests; never launch or operate the actual game.

Golden bytes below follow the original client disassembly, independently of the
server's encoder. GUI compatibility remains a separate user verification step.
"""
import socket
import struct
import threading
import unittest
import tempfile
from pathlib import Path

from arcane.arcane_protocol import FrameReader, ProtocolError, parse_login
from arcane.local_probe import Server, create_server

LOGIN_WIRE = bytes.fromhex("23 15 000000 00020000 05 6c6f63616c 05 6c6f63616c")
EMPTY_LIST_WIRE = bytes.fromhex(
    "23 25000000 01120000 0500 0101010101 "
    "00000000 00000000 00000000 00000000 00000000 00"
)


def read_exact(sock, count):
    result = bytearray()
    while len(result) < count:
        block = sock.recv(count - len(result))
        if not block:
            raise EOFError("server disconnected before expected response")
        result.extend(block)
    return bytes(result)


def receive_wire(sock):
    header = read_exact(sock, 5)
    size = struct.unpack_from("<I", header, 1)[0]
    if not 6 <= size <= 1024 * 1024:
        raise AssertionError("invalid response size")
    return header + read_exact(sock, size - 5)


class FramingTests(unittest.TestCase):
    def test_every_split_point_and_coalesced_frames(self):
        for split in range(len(LOGIN_WIRE) + 1):
            with self.subTest(split=split):
                reader = FrameReader()
                packets = list(reader.feed(LOGIN_WIRE[:split]))
                packets += list(reader.feed(LOGIN_WIRE[split:] + b"%\x06\x00\x00\x00B"))
                self.assertEqual(packets, [(b"#", LOGIN_WIRE[5:]), (b"%", b"B")])
                self.assertFalse(reader.buffer)

    def test_one_byte_fragments(self):
        reader = FrameReader()
        packets = []
        for value in LOGIN_WIRE:
            packets.extend(reader.feed(bytes([value])))
        self.assertEqual(packets, [(b"#", LOGIN_WIRE[5:])])

    def test_rejects_invalid_sizes_and_markers(self):
        for wire in (b"!", b"#\x04\x00\x00\x00", b"#\xff\xff\xff\x7f"):
            with self.subTest(wire=wire), self.assertRaises(ProtocolError):
                list(FrameReader().feed(wire))

    def test_mfc_login_and_truncation(self):
        self.assertEqual(parse_login(LOGIN_WIRE[5:]), (b"local", b"local"))
        for count in range(len(LOGIN_WIRE) - 5):
            with self.subTest(count=count), self.assertRaises(ProtocolError):
                parse_login(LOGIN_WIRE[5:5 + count])
        with self.assertRaises(ProtocolError):
            parse_login(LOGIN_WIRE[5:] + b"extra")


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.messages = []
        cls.log_lock = threading.Lock()

        def capture(message):
            with cls.log_lock:
                cls.messages.append(message)

        cls.temp = tempfile.TemporaryDirectory()
        cls.save_path = Path(cls.temp.name) / 'test.sqlite3'
        cls.server = create_server(port=0, logger=capture, save_path=cls.save_path)
        cls.address = cls.server.server_address

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.temp.cleanup()

    def connect(self):
        sock = socket.create_connection(self.address, timeout=2)
        self.addCleanup(sock.close)
        welcome = receive_wire(sock)
        self.assertEqual(welcome[:6], bytes.fromhex("25 0a000000 44"))
        self.assertGreater(struct.unpack_from("<I", welcome, 6)[0], 0)
        return sock

    def assert_status(self, wire, text):
        self.assertEqual(wire[0:1], b"#")
        self.assertEqual(wire[5:9], bytes.fromhex("00120000"))
        self.assertIn(text.encode("cp949"), wire[10:])

    def test_server_first_handshake_then_fragmented_login(self):
        sock = self.connect()
        for value in LOGIN_WIRE:
            sock.sendall(bytes([value]))
        self.assertEqual(receive_wire(sock), EMPTY_LIST_WIRE)

    def test_rejected_password_retry_and_no_credential_logging(self):
        sock = self.connect()
        secret = b"private-test-password"
        payload = LOGIN_WIRE[5:15] + bytes([len(secret)]) + secret
        sock.sendall(b"#" + struct.pack("<I", 5 + len(payload)) + payload)
        self.assert_status(receive_wire(sock), "비밀번호가 틀립니다")
        sock.sendall(LOGIN_WIRE)
        self.assertEqual(receive_wire(sock), EMPTY_LIST_WIRE)
        with self.log_lock:
            logs = "\n".join(self.messages)
        self.assertNotIn(secret.decode(), logs)
        self.assertNotIn(secret.hex(), logs)

    def test_login_then_unsupported_request_in_same_tcp_write(self):
        sock = self.connect()
        sock.sendall(LOGIN_WIRE + bytes.fromhex("23 09000000 ffff0000"))
        self.assertEqual(receive_wire(sock), EMPTY_LIST_WIRE)
        self.assert_status(receive_wire(sock), "아직 복원되지 않은 기능")

    def test_malformed_connection_does_not_break_next_login(self):
        sock = self.connect()
        sock.sendall(bytes.fromhex("23 ffffffff"))
        self.assertEqual(sock.recv(1), b"")
        other = self.connect()
        other.sendall(LOGIN_WIRE)
        self.assertEqual(receive_wire(other), EMPTY_LIST_WIRE)

    def test_login_required(self):
        sock = self.connect()
        sock.sendall(bytes.fromhex("23 09000000 1a020000"))
        self.assert_status(receive_wire(sock), "먼저 로그인하세요")

    def test_second_listener_cannot_share_port(self):
        with self.assertRaises(OSError):
            Server(port=self.address[1], logger=lambda message: None, save_path=self.save_path)


if __name__ == "__main__":
    unittest.main(verbosity=2)
