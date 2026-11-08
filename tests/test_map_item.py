"""Original map item behavior; temporary saves only, no game process/UI."""
import copy
from pathlib import Path
import struct
import tempfile
import unittest

from arcane.arcane_protocol import ProtocolError
from arcane.character_store import CharacterStore
from arcane.local_world import LocalWorld
from test_local_world import APPEARANCE
from arcane.world_protocol import map_inventory, map_item_id, open_map, serialize_player

READY=struct.pack('<IH',0x370,0xffff)


def use_map(object_id, x=4208, y=3696):
    # Original immediate-item path: action 4, one type-5 object ID, no path.
    return (struct.pack('<IHH',0x231,x,y)+b'\0\x19\x04O\x01\x05Y'
            +struct.pack('<I',object_id)+b'\x19\0\x19')


def pick_map(c):
    return struct.pack('<IBIIIII',0x23e,0,map_item_id(c),map_item_id(c),803,1,c['object_id'])


def place_map(c,destination,slot=0):
    return struct.pack('<IBIIBBBB',0x232,0,map_item_id(c),0x7fffffff,0,destination,slot,
                       1 if c.get('map_container',0)==0 else 2)


class MapItemTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/'map.sqlite3'
        self.store=CharacterStore(self.path)
        self.character=self.store.create(0,'MapUser',APPEARANCE)
        self.sent=[]; self.logs=[]
        self.world=LocalWorld(self.character,self.store,self.sent.append,self.logs.append)
        self.world.enter(); self.world.packet(0x370,READY)
        self.sent.clear()

    def test_owned_map_opens_repeatedly_without_consumption_or_save_changes(self):
        original=copy.deepcopy(self.character)
        wire=serialize_player(original)
        target=copy.deepcopy(self.world.target)
        for _ in range(3):
            self.world.packet(0x231,use_map(map_item_id(original),x=100,y=200))
        # Independent wire fixture: one event targeted at the player, no payload.
        player=original['object_id']
        expected=b'#'+struct.pack('<IIIHIB',20,0x1203,player,1,player,0x3e)
        self.assertEqual(self.sent,[expected]*3)
        self.assertEqual(self.character,original)
        self.assertEqual(self.store.get(0),original)
        self.assertEqual(serialize_player(self.character),wire)
        self.assertEqual(self.world.target,target)

    def test_other_characters_equipment_and_malformed_item_requests_cannot_open(self):
        original=copy.deepcopy(self.character)
        other=self.store.create(1,'Other',APPEARANCE)
        valid=use_map(map_item_id(original))
        for object_id in (map_item_id(other),map_item_id(original)-4,803,0,0x7fffffff):
            self.world.packet(0x231,use_map(object_id,x=100,y=200))
            self.assertNotIn(open_map(original['object_id']),self.sent)
        # A valid action with a missing argument is not an authorized map use.
        self.world.packet(0x231,valid[:12]+b'\0\x19\0\x19')
        self.assertNotIn(open_map(original['object_id']),self.sent)
        for size in range(len(valid)):
            with self.subTest(size=size),self.assertRaises(ProtocolError):
                self.world.packet(0x231,valid[:size])
        with self.assertRaises(ProtocolError): self.world.packet(0x231,valid+b'x')
        self.assertEqual(self.character,original)
        self.assertEqual(self.store.get(0),original)

    def test_map_is_available_after_travel_and_reopening_existing_save(self):
        inventory=map_inventory(self.character)
        item_id=map_item_id(self.character)
        self.world.command('!go K08')
        self.sent.clear()
        self.world.packet(0x231,use_map(item_id))
        self.world.command('!map')
        self.assertEqual(self.sent,[])  # No UI events during field replacement.
        self.world.packet(0x370,READY)
        self.assertEqual(map_inventory(self.character),inventory)
        saved=CharacterStore(self.path).get(0)
        self.assertEqual(saved['map'],'K08')
        reconnected=LocalWorld(saved,self.store,self.sent.append,self.logs.append)
        reconnected.enter(); reconnected.packet(0x370,READY)
        self.assertEqual(map_inventory(saved),inventory)
        reconnected.packet(0x231,use_map(item_id,x=saved['x'],y=saved['y']))
        self.assertEqual(self.sent[-1],open_map(saved['object_id']))

    def test_chat_aliases_open_same_window_and_initial_entry_is_gated(self):
        self.world.ready=False
        self.world.packet(0x231,use_map(map_item_id(self.character)))
        self.world.command('!map')
        self.assertEqual(self.sent,[])
        self.world.packet(0x370,READY)
        for command in ('!map','!지도','/map'):
            self.world.command(command)
        self.assertEqual(self.sent,[open_map(self.character['object_id'])]*3)

    def test_drag_to_quick_slot_and_back_persists_one_map(self):
        for destination,slot in ((2,0),(2,20),(0,0)):
            with self.subTest(destination=destination,slot=slot):
                self.world.packet(0x23e,pick_map(self.character))
                self.assertTrue(self.world.map_held)
                request=place_map(self.character,destination,slot)
                self.world.packet(0x232,request)
                self.assertFalse(self.world.map_held)
                self.assertEqual(self.sent[-1][19:],b'\x0e'+request[5:])
                saved=CharacterStore(self.path).get(0)
                self.assertEqual((saved['map_container'],saved['map_slot']),(destination,slot))
                map_row=next(item for item in saved['items'] if item['definition_id']==803)
                self.assertEqual((map_row['container'],map_row['slot']),(destination,slot))
                self.assertEqual((saved['map'],saved['x'],saved['y']),('K07',4208,3696))
                self.assertEqual(serialize_player(saved).count(struct.pack('<I',map_item_id(saved))),1)
                self.world.packet(0x231,use_map(map_item_id(saved)))
                self.assertEqual(self.sent[-1],open_map(saved['object_id']))

    def test_full_lower_bag_places_map_in_slot_41_and_reconnects(self):
        c=self.character
        self.world.packet(0x23e,pick_map(c))
        self.world.packet(0x232,place_map(c,2,20))
        with self.store.connect() as db:
            for slot in range(41):
                db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color) VALUES(?,?,?,?,?,?,?)',
                           (110_000_000+slot,c['id'],191,1,0,slot,0))
        c.update(self.store.get(0))
        self.world.packet(0x23e,pick_map(c))
        self.world.packet(0x232,place_map(c,0))
        saved=CharacterStore(self.path).get(0)
        self.assertEqual((saved['map_container'],saved['map_slot']),(0,41))
        self.assertIn(struct.pack('<I',map_item_id(saved)),map_inventory(saved,0))
        self.assertEqual((self.store.get(0)['map_container'],self.store.get(0)['map_slot']),(0,41))

    def test_bad_drag_requests_do_not_move_or_consume_map(self):
        c=self.character; before=copy.deepcopy(c)
        other=self.store.create(1,'OtherDrag',APPEARANCE)
        self.world.packet(0x23e,pick_map(other))
        self.assertFalse(self.world.map_held)
        for destination,slot in ((1,0),(3,0),(2,21),(2,255)):
            self.world.packet(0x23e,pick_map(c))
            self.world.packet(0x232,place_map(c,destination,slot))
            self.assertFalse(self.world.map_held)
            self.assertEqual(self.store.get(0),before)
        self.world.packet(0x232,place_map(c,2,0))  # Cannot place without pickup.
        self.assertEqual(self.store.get(0),before)
        for valid in (pick_map(c),place_map(c,2),struct.pack('<IBII',0x230,0,map_item_id(c),0)):
            opcode=struct.unpack_from('<I',valid)[0]
            for invalid in (valid[:-1],valid+b'x',valid[:4]+b'\x01'+valid[5:]):
                with self.assertRaises(ProtocolError):self.world.packet(opcode,invalid)
        self.assertEqual(self.store.get(0),before)

    def test_cancel_self_drop_disconnect_and_travel_keep_committed_location(self):
        c=self.character
        self.world.packet(0x23e,pick_map(c))
        self.world.packet(0x232,place_map(c,0))  # Same bag is a cancel, not self-stack.
        self.assertFalse(self.world.map_held)
        self.assertEqual(self.sent[-1][19],0x39)
        self.world.packet(0x23e,pick_map(c))
        self.world.packet(0x230,struct.pack('<IBII',0x230,0,map_item_id(c),0))
        self.assertFalse(self.world.map_held)
        self.assertIn(struct.pack('<II',map_item_id(c),1),self.sent[-1])
        self.world.packet(0x23e,pick_map(c))
        self.world.save()  # Disconnect saves the container, never the held cursor.
        self.assertEqual(self.store.get(0)['map_container'],0)
        self.world.command('!go K08')
        self.assertFalse(self.world.map_held)
        self.world.packet(0x232,place_map(c,2))  # Ignored during travel.
        self.world.packet(0x370,READY)
        self.assertEqual(self.store.get(0)['map_container'],0)

    def test_failed_save_does_not_acknowledge_a_move(self):
        from unittest.mock import patch
        self.world.packet(0x23e,pick_map(self.character)); self.sent.clear()
        with patch.object(self.store,'move_item',side_effect=OSError('disk full')):
            with self.assertRaises(OSError):
                self.world.packet(0x232,place_map(self.character,2))
        self.assertEqual(self.sent,[])
        self.assertEqual(self.character['map_container'],0)


if __name__=='__main__': unittest.main(verbosity=2)
