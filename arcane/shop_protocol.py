"""Versioned local Kelly shop control and original NPC stock wire.

SHOP is a local runtime/server extension.  Event 0x46 is encoded to the
audited original 0x457b00 writer layout; it is not a player inventory event.
"""
import struct

from arcane.arcane_protocol import ProtocolError, frame
from arcane.character_store import (POTION_ID, PRICE_POLICY, POTION_BUY_UNIT,
                             POTION_SELL_UNIT, MEAT_SELL_UNIT)
from arcane.world_protocol import UNASSIGNED_ID, batch, event


MAGIC = 0x504F4853
POLICY = PRICE_POLICY
UNIT_BUY = POTION_BUY_UNIT
UNIT_SELL_POTION = POTION_SELL_UNIT
UNIT_SELL_MEAT = MEAT_SELL_UNIT
RECORD = struct.Struct('<IHBBIIQI6I')
INT_MAX = 0x7fffffff


def control(session, owner, revision, gold, *, kind=1, epoch=0,
            npc=0, stock=0, maximum=0):
    """One complete 52-byte local control payload in the normal # frame."""
    if not (1 <= session <= 0xffffffff and 1 <= owner < INT_MAX and
            0 <= revision <= 0x7fffffffffffffff and 0 <= gold <= INT_MAX):
        raise ProtocolError('shop control identity or wallet outside supported range')
    if kind == 1 and epoch == npc == stock == maximum == 0:
        flags = policy = price = 0
    elif kind == 1 and (1 <= epoch <= INT_MAX and 1 <= npc < INT_MAX and
                        1 <= stock < INT_MAX and 1 <= maximum <= 5):
        flags, policy, price = 1, POLICY, UNIT_BUY
    elif kind == 2 and (1 <= epoch <= INT_MAX and 1 <= npc < INT_MAX and
                        1 <= stock < INT_MAX and maximum == 0):
        flags, policy, price = 0, POLICY, 0
    else:
        raise ProtocolError('invalid shop control state')
    payload = RECORD.pack(MAGIC, 1, kind, flags, session, owner, revision,
                          gold, epoch, npc, stock, policy, price, maximum)
    return frame(b'#', payload)


def sell_control(session, owner, revision, gold, *, kind, epoch, npc):
    """Local SHOP v2: sell OPEN, CLOSE and ordered cleanup-complete marker."""
    # Reuse the v1 wallet bounds, but never send a v1 quote for a sale.
    control(session,owner,revision,gold)
    if (kind not in (1,2,3) or not 1<=epoch<=INT_MAX or not 1<=npc<INT_MAX):
        raise ProtocolError('invalid sell control state')
    return frame(b'#',RECORD.pack(MAGIC,2,kind,3 if kind==1 else 2,
                 session,owner,revision,gold,epoch,npc,0,POLICY,
                 UNIT_SELL_MEAT if kind==1 else 0,1 if kind==1 else 0))


def parse_sell_intent(payload):
    """The epoch tag is a local contract, not an original reserved-field meaning."""
    if len(payload)!=25:
        raise ProtocolError('invalid sell intent length')
    opcode,flag,item,epoch,definition,quantity,npc=struct.unpack('<IB5I',payload)
    if (opcode!=0x222 or flag not in (1,2) or not 1<=epoch<=INT_MAX or
            not 1<=npc<INT_MAX or flag==2 and (item or definition or quantity)):
        raise ProtocolError('invalid sell intent identity')
    return flag,item,epoch,definition,quantity,npc


def stock_body(npc_id, stock_id=None, maximum=0, definition=POTION_ID):
    """Exact single-slot 0x457b00 writer body, starting with event byte 0x46.

    The original writer emits 42 ID/definition/color/count/auxiliary arrays,
    followed by the 42-element empty-string object serializer.  All unknown
    auxiliary fields are zero in the audited empty and one-potion fixtures.
    """
    if not 1 <= npc_id < INT_MAX:
        raise ProtocolError('invalid NPC stock owner')
    if stock_id is None:
        if maximum != 0: raise ProtocolError('empty stock has nonzero maximum')
        body = bytearray(721)
    else:
        if not (1 <= stock_id < INT_MAX and definition in (POTION_ID,135) and
                1 <= maximum <= (5 if definition==POTION_ID else 1)):
            raise ProtocolError('invalid stock item')
        body = bytearray(763)
        struct.pack_into('<I', body, 5, stock_id)
        struct.pack_into('<H', body, 173, definition)
        struct.pack_into('<H', body, 299, maximum)
        struct.pack_into('<H', body, 719, 42)
    body[0] = 0x46
    struct.pack_into('<I', body, 1, npc_id)
    return bytes(body)


def stock_snapshot(player_id, npc_id, stock_id=None, maximum=0):
    body = stock_body(npc_id, stock_id, maximum)
    return batch(player_id, [event(npc_id, 0x46, body[1:])])


def clear_stock(player_id, npc_id):
    """Original cursor cancel must precede the free/rebuild of NPC stock."""
    cancel = event(player_id, 0x20, struct.pack('<IIIII',
                   UNASSIGNED_ID, UNASSIGNED_ID, POTION_ID, 1, player_id))
    empty = stock_body(npc_id)
    return batch(player_id, [cancel, event(npc_id, 0x46, empty[1:])])
