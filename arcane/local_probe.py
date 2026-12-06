"""Loopback-only Arcane character saves and experimental local training field."""
import itertools
import socket
import socketserver
import sqlite3
import struct
import threading
from datetime import datetime
from pathlib import Path

from arcane.arcane_protocol import (
    LOGIN, FrameReader, ProtocolError, frame,
    handshake, parse_login, status,
)
from arcane.character_store import CharacterStore, SaveError, SaveLease
from arcane.field_catalog import FieldCatalog, TravelError
from arcane.local_world import LocalWorld
from arcane.world_protocol import ITEMS, character_list, parse_creation

ROOT = Path(__file__).resolve().parents[1]
LOCK = threading.Lock()
BUILD = "local-world-v21"


def log(message):
    line = f'{datetime.now().isoformat(timespec="seconds")} {message}'
    with LOCK:
        (ROOT / "logs").mkdir(exist_ok=True)
        with (ROOT / "logs/server-probe.log").open("a", encoding="utf-8") as stream:
            stream.write(line + "\n")
        print(line, flush=True)


class Handler(socketserver.BaseRequestHandler):
    def event(self, message):
        self.server.logger(f"session={self.session_id} {message}")

    def handle(self):
        self.session_id = next(self.server.session_ids)
        self.authenticated = False
        self.world = None
        self.warned = set()
        self.request.settimeout(1)
        reader = FrameReader()
        self.event("connected")
        try:
            # The original client blocks login until it receives this assignment.
            self.request.sendall(handshake(self.session_id))
            self.event("handshake_sent control=D")
            while not self.server.stopping.is_set():
                try:
                    data = self.request.recv(65536)
                except TimeoutError:
                    if self.world:
                        self.world.tick()
                    continue  # Selection/creation screens can be idle indefinitely.
                if not data:
                    if reader.buffer:
                        self.event("incomplete_frame_at_disconnect")
                    break
                for marker, payload in reader.feed(data):
                    if marker == b"%":
                        self.control(payload)
                    else:
                        try:
                            self.game_packet(payload)
                        except SaveError as exc:
                            self.request.sendall(status(str(exc)))
                            self.event('save_request_rejected')
                if self.world:
                    self.world.tick()
        except ProtocolError as exc:
            self.event(f"protocol_error reason={exc}")
        except sqlite3.Error as exc:
            self.event(f"save_error type={type(exc).__name__}")
            try:
                self.request.sendall(status('저장 파일을 기록하지 못했습니다. 실행 창과 saves 폴더를 확인하세요.'))
            except OSError:
                pass
        except (ConnectionError, OSError) as exc:
            self.event(f"connection_closed type={type(exc).__name__}")
        finally:
            if self.world:
                try:
                    if self.world.pending:
                        if self.world.pending['kind']=='committed_return':
                            self.event(f"combat_return_unconfirmed committed={self.world.character['map']}")
                        else:
                            self.event(f"map_change_unconfirmed retained={self.world.character['map']}")
                    self.world.save(notify=False)
                    self.event(f"character_flushed slot={self.world.character['slot']} map={self.world.character['map']}")
                except (sqlite3.Error,SaveError) as exc:
                    self.event(f"save_error_on_disconnect type={type(exc).__name__}")
                finally:
                    with self.server.active_lock:
                        self.server.active_slots.discard(self.world.character['slot'])
            self.event("disconnected")

    def control(self, payload):
        command = payload[:1]
        self.event(f"control_received code=0x{command[0]:02x} bytes={len(payload)}")
        # The client's own A handler emits B (Main.exe 0x433d63).
        if command == b"A":
            self.request.sendall(frame(b"%", b"B"))
        # Other controls are only logged; no periodic controls are invented.

    def game_packet(self, payload):
        if len(payload) < 4:
            raise ProtocolError("game packet has no opcode")
        opcode = struct.unpack_from("<I", payload)[0]
        self.event(f"packet_received opcode=0x{opcode:04x} bytes={len(payload)}")
        if opcode == LOGIN:
            if self.authenticated:
                raise ProtocolError("duplicate login")
            account, password = parse_login(payload)
            # A disposable local identity, unrelated to the discontinued service.
            accepted = account == b"local" and password == b"local"
            del account, password
            if not accepted:
                self.event("login_rejected")
                self.request.sendall(status("비밀번호가 틀립니다. 로컬 계정 local / local을 입력하세요."))
                return
            self.authenticated = True
            characters=self.server.store.list()
            self.request.sendall(character_list(characters))
            self.event(f"login_response_sent opcode=0x1201 account=local slots=5 characters={len(characters)}")
        elif not self.authenticated:
            self.event("request_rejected reason=login_required")
            self.request.sendall(status("로컬 계정 local / local로 먼저 로그인하세요."))
        elif opcode==0x21a:
            if self.world: raise ProtocolError('creation during world session')
            slot,name,appearance=parse_creation(payload)
            if str(614+appearance[5]) not in ITEMS:
                raise SaveError('지원하지 않는 머리 모양입니다. 다른 모양을 선택하세요.')
            self.server.store.create(slot,name,appearance)
            self.request.sendall(character_list(self.server.store.list()))
            self.event(f'character_saved slot={slot}')
        elif opcode==0x21b:
            if len(payload)!=5 or payload[4]>=5: raise ProtocolError('invalid character selection')
            if self.world: raise ProtocolError('duplicate world entry')
            slot=payload[4]
            with self.server.active_lock:
                if slot in self.server.active_slots: raise SaveError('이미 접속 중인 캐릭터입니다.')
                character=self.server.store.get(slot)
                if character is None: raise SaveError('선택한 슬롯에 캐릭터가 없습니다.')
                character=self.server.store.claim_grant(character['id'])
                try:
                    world=LocalWorld(character,self.server.store,self.request.sendall,self.event,
                                     catalog=self.server.catalog,
                                     native_dialogue=self.server.native_dialogue,
                                     native_shop=self.server.native_shop,
                                     native_sell=self.server.native_sell,
                                     session_id=self.session_id)
                except TravelError as exc:
                    raise SaveError(str(exc)) from exc
                self.server.active_slots.add(slot)
            self.world=world
            self.world.enter()
        elif opcode==0x238 and self.world is None:
            if len(payload)!=6 or payload[4]!=0 or payload[5] not in (0,1):
                raise ProtocolError('invalid player-attack preference')
            self.event(f'pvp_mode_observed enabled={payload[5]}')
        elif self.world and self.world.packet(opcode,payload):
            pass
        else:
            self.event(f"unsupported_request opcode=0x{opcode:04x}")
            if opcode not in self.warned:
                self.warned.add(opcode)
                text=f'아직 복원되지 않은 기능입니다. 요청 코드 {opcode:04x}'
                if self.world: self.world.say(text)
                else: self.request.sendall(status(text))


class Server(socketserver.ThreadingTCPServer):
    # server_close waits for the <=1-second receive loop and final save.
    daemon_threads = False
    # A second launcher must fail clearly, never share the active Windows port.
    allow_reuse_address = False

    def __init__(self, port=6100, logger=log, save_path=None, native_dialogue=False,
                 native_shop=False, native_sell=False):
        self.logger = logger
        self.session_ids = itertools.count(1)
        self.stopping = threading.Event()
        self.native_dialogue = native_dialogue
        if native_shop and not native_dialogue:
            raise ValueError('native shop requires native dialogue')
        self.native_shop = native_shop
        if native_sell and not native_shop:
            raise ValueError('native sell requires native shop')
        self.native_sell = native_sell
        self.active_lock = threading.Lock()
        self.active_slots = set()
        self.save_lease=None
        super().__init__(("127.0.0.1", port), Handler, bind_and_activate=False)
        try:
            # Reserve the port before opening the save; listen only after a
            # verified all-owner placement migration under the process lease.
            self.server_bind()
            path=Path(save_path) if save_path is not None else ROOT/'saves/arcane.sqlite3'
            self.save_lease=SaveLease(path)
            self.save_lease.__enter__()
            self.catalog=FieldCatalog()
            self.store=CharacterStore(path)
            migration=self.store._migrate_named_npcs()
            if migration['owners']:
                logger(f'npc_placement_v2 owners={migration["owners"]} backup={migration["backup"]}')
            self.server_activate()
        except BaseException:
            self.server_close()
            raise

    def server_close(self):
        try:
            super().server_close()
        finally:
            if self.save_lease is not None:
                self.save_lease.__exit__()
                self.save_lease=None

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def shutdown(self):
        self.stopping.set()
        super().shutdown()


def create_server(port=6100, logger=log, save_path=None, native_dialogue=False,
                  native_shop=False, native_sell=False):
    server = Server(port, logger, save_path, native_dialogue=native_dialogue,
                    native_shop=native_shop,native_sell=native_sell)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    logger(f"server_started build={BUILD} address=127.0.0.1 port={server.server_address[1]}")
    return server
