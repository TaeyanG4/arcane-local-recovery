"""Isolated proposed shop-control receive hook and original shop lifecycle probe.

The control record and its opcode are a local design, not recovered Arcane wire.
The hook models a patch at 0x4360a0; all other receive switch, world dispatch,
shop open/close, selection, request writers, and event handlers are original x86.
It never starts the game GUI or reads a real save.
"""

import json
import struct
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from arcane_protocol import FrameReader, frame
from native_codec import BUF, OBJ, STOP
from shop_coin_probe import sender_boundary
from shop_refresh_probe import (BAG, NPC, OTHER_ID, OWNER, STOCK_ID,
                                prepare, stock_wire)
from world_protocol import UNASSIGNED_ID, batch, event
from unicorn import UC_HOOK_CODE, UC_HOOK_MEM_READ
from unicorn.x86_const import (UC_X86_REG_EAX, UC_X86_REG_EBP,
                               UC_X86_REG_EDX, UC_X86_REG_EIP,
                               UC_X86_REG_ESI, UC_X86_REG_ESP)

MAGIC = 0x504F4853  # LE "SHOP"; local top-level opcode, outside original cases.
RECORD = struct.Struct("<IHBBIIQI6I")
VERSION = 1
SNAPSHOT = 1
CLOSE = 2
QUOTE = 1
PRICE_POLICY = 2
STACK = 0x20E0000
INT_MAX = 0x7FFFFFFF
SQLITE_MAX = 0x7FFFFFFFFFFFFFFF


class ControlFault(ValueError):
    pass


def original_session_assignment(c, session):
    """Run original %D ID read/store, stopping before Win32 SetEvent."""
    wire = frame(b"%", b"D" + struct.pack("<I", session))
    connection = 0x150E000
    socket = 0x150F000
    c.uc.mem_write(BUF, wire)
    c.put(connection+4, socket)
    c.put(socket+0xC, 0)
    c.uc.reg_write(UC_X86_REG_EAX, BUF)
    c.uc.reg_write(UC_X86_REG_ESI, connection)
    c.uc.reg_write(UC_X86_REG_ESP, STACK)
    stop = c.uc.hook_add(
        UC_HOOK_CODE,
        lambda uc, address, size, unused: uc.reg_write(UC_X86_REG_EIP, STOP),
        begin=0x433CA9, end=0x433CA9)
    try:
        c.uc.emu_start(0x433C82, STOP, count=100)
    finally:
        c.uc.hook_del(stop)
    assert c.uc.reg_read(UC_X86_REG_EIP) == STOP
    assert c.get(socket+0xC) == session
    return c.get(socket+0xC)


def record(kind, flags, session, owner, revision, gold, epoch=0, npc=0,
           stock=0, policy=0, price=0, maximum=0, version=VERSION):
    return RECORD.pack(MAGIC, version, kind, flags, session, owner, revision,
                       gold, epoch, npc, stock, policy, price, maximum)


@dataclass(frozen=True)
class Quote:
    epoch: int
    npc: int
    stock: int
    policy: int
    price: int
    maximum: int


class PrivateCache:
    """Proposed private state; never writes an Arcane actor or the server DB."""

    def __init__(self, session, owner):
        self._water = {}
        self.bind(session, owner, new_connection=True)

    def bind(self, session, owner, new_connection=False):
        assert 1 <= session <= 0xFFFFFFFF and 1 <= owner < INT_MAX
        if new_connection or not hasattr(self, "session") or session != self.session:
            self._water = {}
        self.session, self.owner = session, owner
        high = self._water.get(owner)
        self._snapshot = (False, *(high or (None, None, None)), None)

    def reset(self):
        # Protocol failure closes the physical connection; a new one rebinds.
        self._water = {}
        self._snapshot = (False, None, None, None, None)

    def invalidate_view(self):
        # Same physical connection, e.g. map change: retain anti-replay water.
        self._snapshot = (False, self.revision, self.gold, self.last_epoch, None)

    def _publish(self, snapshot):
        self._water[self.owner] = snapshot[1:4]
        self._snapshot = snapshot

    def state(self):
        return self._snapshot

    @property
    def valid(self):
        return self._snapshot[0]

    @property
    def revision(self):
        return self._snapshot[1]

    @property
    def gold(self):
        return self._snapshot[2]

    @property
    def last_epoch(self):
        return self._snapshot[3]

    @property
    def quote(self):
        return self._snapshot[4]

    def apply(self, data):
        if len(data) != RECORD.size:
            raise ControlFault("wrong control record length")
        (magic, version, kind, flags, session, owner, revision, gold,
         epoch, npc, stock, policy, price, maximum) = RECORD.unpack(data)
        if magic != MAGIC or version != VERSION or kind not in (SNAPSHOT, CLOSE):
            raise ControlFault("unknown control schema")
        if flags & ~QUOTE or revision > SQLITE_MAX or gold > INT_MAX:
            raise ControlFault("invalid flags or database range")
        if session != self.session or owner != self.owner:
            return "foreign"
        # Invalidating a view must not erase its anti-replay highwater.
        if self.revision is not None and revision < self.revision:
            return "old-revision"
        if self.revision is not None and revision == self.revision and gold != self.gold:
            raise ControlFault("same revision carries different gold")
        if kind == SNAPSHOT:
            if flags == 0:
                if (epoch, npc, stock, policy, price, maximum) != (0,)*6:
                    raise ControlFault("wallet-only snapshot has quote fields")
                if self.quote is not None:
                    raise ControlFault("wallet snapshot would strand open quote")
                self._publish((True, revision, gold, self.last_epoch, None))
                return "wallet"
            if not (1 <= epoch <= INT_MAX and 1 <= npc < INT_MAX and
                    1 <= stock < INT_MAX and policy == PRICE_POLICY and
                    price == 25 and 1 <= maximum <= 5):
                raise ControlFault("invalid Kelly quote")
            proposed = Quote(epoch, npc, stock, policy, price, maximum)
            if self.quote is not None:
                if self.quote == proposed and revision == self.revision:
                    return "duplicate"
                if epoch < self.quote.epoch:
                    return "old-epoch"
                raise ControlFault("new quote without targeted close")
            if self.last_epoch is not None and epoch <= self.last_epoch:
                return "old-epoch"
            self._publish((True, revision, gold, epoch, proposed))
            return "quote"
        if flags or not (1 <= epoch <= INT_MAX and 1 <= npc < INT_MAX and
                         1 <= stock < INT_MAX and policy == PRICE_POLICY) or price or maximum:
            raise ControlFault("invalid targeted close")
        if self.quote is None:
            if self.last_epoch is not None and epoch <= self.last_epoch:
                return "late-close"
            self._publish((self.valid, revision, gold, epoch, None))
            return "tombstone"
        if (epoch, npc, stock, policy) != (self.quote.epoch, self.quote.npc,
                                          self.quote.stock, self.quote.policy):
            return "late-close"
        self._publish((True, revision, gold, self.last_epoch, None))
        return "close"


class NativeReceiveShim:
    """Run the original 0x43608e opcode switch with one proposed local hook."""

    def __init__(self, c, ui, cache):
        self.c, self.ui, self.cache = c, ui, cache
        self.reader = FrameReader()
        self.last_action = None
        self.dispatches = 0
        self.cancels = 0
        c.uc.hook_add(UC_HOOK_CODE, self._intercept, begin=0x4360A0,
                      end=0x4360A0)
        c.uc.hook_add(UC_HOOK_CODE, self._finish, begin=0x436E7D,
                      end=0x436E7D)
        c.uc.hook_add(UC_HOOK_CODE, self._dispatch, begin=0x437350,
                      end=0x437350)
        c.uc.hook_add(UC_HOOK_CODE, self._cancel, begin=0x429420,
                      end=0x429420)

    def _intercept(self, uc, address, size, unused):
        if self.c.get(BUF) != MAGIC:
            return
        end = self.c.get(STACK + 0x64)
        content = bytes(uc.mem_read(BUF, end - BUF))
        self.last_action = self.cache.apply(content)
        self.c.put(STACK + 0x60, end)
        uc.reg_write(UC_X86_REG_EIP, 0x436E7D)

    @staticmethod
    def _finish(uc, address, size, unused):
        # The enclosing CArchive/CMemFile destructors are outside this fixture.
        uc.reg_write(UC_X86_REG_EIP, STOP)

    def _dispatch(self, uc, address, size, unused):
        self.dispatches += 1

    def _cancel(self, uc, address, size, unused):
        self.cancels += 1

    def _receive_payload(self, payload):
        c = self.c
        c.uc.mem_write(BUF, payload)
        c.uc.mem_write(STACK, bytes(0x100))
        c.put(STACK + 0x60, BUF)
        c.put(STACK + 0x64, BUF + len(payload))
        c.put(STACK + 0x3C + 0x14, 1)
        c.put(STACK + 0x3C + 0x24, BUF)
        c.put(STACK + 0x3C + 0x28, BUF + len(payload))
        c.uc.reg_write(UC_X86_REG_ESP, STACK)
        c.uc.reg_write(UC_X86_REG_EAX, BUF)
        c.uc.reg_write(UC_X86_REG_EDX, BUF + len(payload))
        c.uc.reg_write(UC_X86_REG_ESI, 0x58CC88)
        c.uc.reg_write(UC_X86_REG_EBP, 0)
        self.last_action = None
        try:
            c.uc.emu_start(0x43608E, STOP, count=200000)
        except ControlFault:
            self.cache.reset()
            raise
        assert c.uc.reg_read(UC_X86_REG_EIP) == STOP
        assert c.get(STACK + 0x60) == BUF + len(payload)
        if self.last_action == "close":
            # Model the local hook's call to the original shop close routine.
            c.call(0x428610, self.ui)
        elif self.last_action == "tombstone":
            # A DoBuy UI may already be open before the first quote arrives.
            # Scope a pre-quote close to the same physical player's pending NPC.
            npc_id = RECORD.unpack(payload)[9]
            flag_ptr = c.get(self.ui + 0x118C)
            pending_npc = c.get(self.ui + 0x12E4)
            if (self.cache.owner == c.get(OBJ + 0x48) and flag_ptr and
                    c.get(flag_ptr) == 1 and pending_npc and
                    c.get(pending_npc + 0x48) == npc_id):
                c.call(0x428610, self.ui)
        return self.last_action

    def feed(self, data):
        actions = []
        for marker, payload in self.reader.feed(data):
            if marker != b"#":
                raise ControlFault("unexpected frame marker")
            actions.append(self._receive_payload(payload))
        return actions


def case_receive_contract():
    c, ui, player_bag, potion, _ = prepare(False)
    player = c.get(OBJ + 0x48)
    cache = PrivateCache(original_session_assignment(c, 7), player)
    shim = NativeReceiveShim(c, ui, cache)
    assert cache.state() == (False, None, None, None, None)
    wallet = frame(b"#", record(SNAPSHOT, 0, 7, player, 10, 1200))
    actor_before = bytes(c.uc.mem_read(OBJ, 0x4A20))
    assert len(wallet) == 57 and shim.feed(wallet[:13]) == []
    assert not cache.valid and shim.dispatches == 0
    assert shim.feed(wallet[13:]) == ["wallet"]
    assert cache.state() == (True, 10, 1200, None, None)
    assert shim.dispatches == 0
    assert bytes(c.uc.mem_read(OBJ, 0x4A20)) == actor_before
    assert shim.feed(wallet) == ["wallet"]  # absolute total, no delta
    assert shim.feed(frame(b"#", record(SNAPSHOT, 0, 6, player, 11, 999))) == ["foreign"]
    assert shim.feed(frame(b"#", record(SNAPSHOT, 0, 7, player+1, 11, 999))) == ["foreign"]
    assert shim.feed(frame(b"#", record(SNAPSHOT, 0, 7, player, 9, 999))) == ["old-revision"]
    assert cache.state() == (True, 10, 1200, None, None)
    quote = frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 10, 1200,
                                1, OWNER, STOCK_ID, PRICE_POLICY, 25, 5))
    assert shim.feed(quote) == ["quote"]
    assert shim.feed(quote) == ["duplicate"]
    assert cache.quote == Quote(1, OWNER, STOCK_ID, PRICE_POLICY, 25, 5)
    cache.bind(original_session_assignment(c, 8), player)
    # Owner/session handover invalidates the private mirror.
    assert not cache.valid and cache.quote is None
    assert shim.feed(quote) == ["foreign"] and not cache.valid
    cache.bind(7, player)
    assert shim.feed(wallet) == ["wallet"]
    world = batch(player, [event(OWNER, 0x46, stock_wire(STOCK_ID)[1:])])
    assert shim.feed(world) == [None] and shim.dispatches == 1
    stock = c.get(BAG)
    assert stock and c.get(stock + 0x48) == STOCK_ID
    assert c.get(player_bag + 41*4) == potion
    cache.bind(7, player, new_connection=True)
    assert shim.feed(wallet) == ["wallet"]
    unopened_close = frame(b"#", record(CLOSE, 0, 7, player, 10, 1200,
                                         1, OWNER, STOCK_ID, PRICE_POLICY))
    assert shim.feed(unopened_close) == ["tombstone"]
    assert cache.last_epoch == 1 and cache.quote is None
    assert shim.feed(quote) == ["old-epoch"]  # Same-revision old open.
    cache.invalidate_view()
    assert not cache.valid and cache.last_epoch == 1
    assert shim.feed(quote) == ["old-epoch"]  # Map reset retains water.
    old_wallet = frame(b"#", record(SNAPSHOT, 0, 7, player, 9, 999))
    assert shim.feed(old_wallet) == ["old-revision"]
    assert cache.state() == (False, 10, 1200, 1, None)
    cache.bind(7, player+1)
    assert not cache.valid
    cache.bind(7, player)
    assert not cache.valid and cache.last_epoch == 1
    assert shim.feed(quote) == ["old-epoch"]  # Owner return retains water.
    assert shim.feed(old_wallet) == ["old-revision"]
    assert cache.state() == (False, 10, 1200, 1, None)
    cache.bind(7, player, new_connection=True)
    assert shim.feed(wallet) == ["wallet"]
    for malformed in (record(SNAPSHOT, 0, 7, player, 10, 1200)[:-1],
                      record(SNAPSHOT, 0, 7, player, 10, 1200, version=2),
                      record(3, 0, 7, player, 10, 1200),
                      record(SNAPSHOT, 2, 7, player, 10, 1200),
                      record(SNAPSHOT, 0, 7, player, 10, 1201),
                      record(SNAPSHOT, 0, 7, player, SQLITE_MAX+1, 1200),
                      record(SNAPSHOT, 0, 7, player, 10, INT_MAX+1)):
        with_fault = frame(b"#", malformed)
        try:
            shim.feed(with_fault)
        except ControlFault:
            assert not cache.valid
            cache.bind(7, player)  # New isolated connection for next variant.
            shim.reader = FrameReader()
            assert shim.feed(wallet) == ["wallet"]
        else:
            raise AssertionError("malformed record was accepted")
    cache.bind(7, player)
    assert shim.feed(frame(b"#", record(SNAPSHOT, 0, 7, player,
                                        SQLITE_MAX, INT_MAX))) == ["wallet"]
    assert cache.revision == SQLITE_MAX and cache.gold == INT_MAX
    return {"record_bytes": RECORD.size, "framed_bytes": len(wallet),
            "original_percent_D_session": 7,
            "unopened_close_tombstone": True,
            "map_owner_highwater_retained": True,
            "original_dispatches_after_control_then_event46": shim.dispatches,
            "stock_id": c.get(stock + 0x48),
            "player_bag_preserved": c.get(player_bag + 41*4) == potion}


def case_close_reopen():
    c, ui, player_bag, potion, _ = prepare(False)
    player = c.get(OBJ + 0x48)
    cache = PrivateCache(original_session_assignment(c, 7), player)
    shim = NativeReceiveShim(c, ui, cache)
    outbound = sender_boundary(c)["sent"]
    c.put(ui + 0x118C, ui + 0x3000)
    c.call(0x428480, ui, [NPC])  # Script DoBuy's original UI target.
    assert c.get(ui + 0x3000) == 1
    assert outbound == [struct.pack("<II", 0x32C, OWNER)]
    c.call(0x44A9C0, 0x58CC88, [NPC])  # Repeated original stock request.
    assert outbound == [struct.pack("<II", 0x32C, OWNER)]*2
    outbound.clear()
    assert (c.get(ui+0x1128), c.get(ui+0x112C), c.get(ui+0x1130)) == (
        0, 0, 0xFFFFFFFF)
    assert shim.feed(frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 10,
                                        1200, 1, OWNER, STOCK_ID,
                                        PRICE_POLICY, 25, 5))) == ["quote"]
    assert shim.feed(batch(player, [event(OWNER, 0x46,
                                          stock_wire(STOCK_ID)[1:])])) == [None]
    old = c.get(BAG)
    assert c.get(old+0x48) == STOCK_ID
    assert c.get(old+0x98) == NPC+0x4048  # NPC stock container, not player bag.
    c.put(ui+0x1128, 3); c.put(ui+0x112C, 0); c.put(ui+0x1130, STOCK_ID)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert outbound == [struct.pack("<IB6I", 0x221, 0, STOCK_ID, 0,
                                    191, 3, OWNER, 2)]
    first_buy = outbound[-1]
    c.put(ui+0x11A8, ui+0x3200); c.put(ui+0x3200, 1)
    c.put(old+0x46, c.uc.mem_read(old+0x46, 1)[0] | 4, 1)
    for offset in (0x12E8, 0x12F0, 0x1800):
        c.put(ui+offset, old)
    closed = frame(b"#", record(CLOSE, 0, 7, player, 11, 1125,
                                1, OWNER, STOCK_ID, PRICE_POLICY))
    assert shim.feed(closed) == ["close"]
    assert c.get(ui+0x3000) == 0
    assert cache.quote is None and cache.gold == 1125
    assert shim.feed(frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 11,
                                        1125, 1, OWNER, STOCK_ID,
                                        PRICE_POLICY, 25, 5))) == ["old-epoch"]
    assert (c.get(ui+0x1128), c.get(ui+0x1130)) == (3, STOCK_ID)
    assert tuple(c.get(ui+x) for x in (0x12E8, 0x12F0, 0x1800)) == (old,)*3
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert outbound == [first_buy, first_buy]  # Forced late native handler still sends.
    cancel = event(player, 0x20, struct.pack("<IIIII", UNASSIGNED_ID,
                                            UNASSIGNED_ID, 191, 1, player))
    assert shim.feed(batch(player, [cancel])) == [None] and shim.cancels == 1
    assert tuple(c.get(ui+x) for x in (0x12E8, 0x12F0, 0x1800)) == (0, 0, 0)
    held_after_cancel = c.uc.mem_read(old+0x46, 1)[0] & 4
    assert shim.feed(batch(player, [event(OWNER, 0x46,
                                          stock_wire(None)[1:])])) == [None]
    assert c.get(BAG) == 0 and c.get(player_bag+41*4) == potion
    old_reads = []
    c.uc.hook_add(UC_HOOK_MEM_READ,
                  lambda uc, access, address, size, value, unused:
                  old_reads.append(address), begin=old, end=old+0xE7)
    c.call(0x429F20, ui)
    assert old_reads == []
    outbound.clear()
    c.call(0x428480, ui, [NPC])
    assert c.get(ui+0x3000) == 1
    assert outbound == [struct.pack("<II", 0x32C, OWNER)]
    assert (c.get(ui+0x1128), c.get(ui+0x112C), c.get(ui+0x1130)) == (
        0, 0, 0xFFFFFFFF)
    assert shim.feed(frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 11,
                                        1125, 2, OWNER, OTHER_ID,
                                        PRICE_POLICY, 25, 5))) == ["quote"]
    assert shim.feed(batch(player, [event(OWNER, 0x46,
                                          stock_wire(OTHER_ID)[1:])])) == [None]
    fresh = c.get(BAG)
    assert fresh != old and c.get(fresh+0x48) == OTHER_ID
    assert shim.feed(closed) == ["late-close"]
    assert c.get(ui+0x3000) == 1 and cache.quote.stock == OTHER_ID
    assert shim.feed(frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 11,
                                        1125, 1, OWNER, STOCK_ID,
                                        PRICE_POLICY, 25, 5))) == ["old-epoch"]
    c.put(ui+0x1128, 1); c.put(ui+0x112C, 0); c.put(ui+0x1130, STOCK_ID)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert len(outbound) == 1  # Old selection ID cannot buy new stock.
    c.put(ui+0x1130, OTHER_ID)
    c.call(0x42C7C0, ui, [0, 0, 0, 0x258])
    assert len(outbound) == 2 and struct.unpack_from("<I", outbound[-1], 5)[0] == OTHER_ID
    assert old_reads == [] and c.get(player_bag+41*4) == potion
    return {"duplicate_32c_writes": 2, "first_buy_bytes": len(first_buy),
            "forced_late_221_writes": 1, "first_buy_stock": STOCK_ID,
            "close_event20_visits": shim.cancels, "cursors_after_event20": [0,0,0],
            "old_stock_held_after_event20": held_after_cancel,
            "old_reads_after_clear": len(old_reads), "reopen_stock": OTHER_ID,
            "late_close_kept_reopen": c.get(ui+0x3000) == 1,
            "player_bag_preserved": c.get(player_bag+41*4) == potion}


def case_pending_close():
    c, ui, player_bag, potion, _ = prepare(False)
    player = c.get(OBJ + 0x48)
    cache = PrivateCache(original_session_assignment(c, 7), player)
    shim = NativeReceiveShim(c, ui, cache)
    outbound = sender_boundary(c)["sent"]
    c.put(ui + 0x118C, ui + 0x3000)
    c.call(0x428480, ui, [NPC])
    assert c.get(ui + 0x3000) == 1
    assert outbound == [struct.pack("<II", 0x32C, OWNER)]
    assert cache.quote is None
    foreign_owner = frame(b"#", record(CLOSE, 0, 7, player+1, 10, 1200,
                                        1, OWNER, STOCK_ID, PRICE_POLICY))
    foreign_session = frame(b"#", record(CLOSE, 0, 8, player, 10, 1200,
                                          1, OWNER, STOCK_ID, PRICE_POLICY))
    assert shim.feed(foreign_owner) == ["foreign"]
    assert shim.feed(foreign_session) == ["foreign"]
    assert c.get(ui + 0x3000) == 1
    wrong_npc = frame(b"#", record(CLOSE, 0, 7, player, 10, 1200,
                                    1, OWNER+1, STOCK_ID, PRICE_POLICY))
    assert shim.feed(wrong_npc) == ["tombstone"]
    assert c.get(ui + 0x3000) == 1  # A different NPC cannot close the UI.
    matched = frame(b"#", record(CLOSE, 0, 7, player, 10, 1200,
                                  2, OWNER, STOCK_ID, PRICE_POLICY))
    assert shim.feed(matched) == ["tombstone"]
    assert c.get(ui + 0x3000) == 0  # Native 0x428610 closes pending DoBuy.
    assert cache.last_epoch == 2 and cache.quote is None
    old_open = frame(b"#", record(SNAPSHOT, QUOTE, 7, player, 10, 1200,
                                   2, OWNER, STOCK_ID, PRICE_POLICY, 25, 5))
    assert shim.feed(old_open) == ["old-epoch"]
    assert c.get(player_bag + 41*4) == potion
    return {"foreign_identity_kept_pending_ui": True,
            "wrong_npc_kept_pending_ui": True,
            "matching_tombstone_closed_pending_ui": True,
            "old_open_after_pending_close": "old-epoch",
            "player_bag_preserved": True}


if __name__ == "__main__":
    result = {"receive": case_receive_contract(), "close_reopen": case_close_reopen(),
              "pending_close": case_pending_close()}
    print(json.dumps(result, indent=2, ensure_ascii=False))
