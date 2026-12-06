"""Version 1.0.0: authoritative VIT1 across READY, travel, respawn and TCP."""
import json
import struct
import subprocess
import unittest

from arcane.arcane_protocol import FrameReader
import test_fireball as fireball
import test_regional_hunting as regional
from test_rust_world import READY
from test_client_vitals import VitalsHarness


def packets(frames):
    reader = FrameReader()
    result = []
    for value in frames:
        raw = bytes.fromhex(value) if isinstance(value, str) else value
        for marker, body in reader.feed(raw):
            if marker == b'#' and body[:4] == b'VIT1':
                magic, version, reserved, session, owner, epoch, count = struct.unpack('<4sHH4I',body[:24])
                if (version,reserved,len(body)) != (1,0,24+8*count):
                    raise AssertionError('invalid VIT1 layout')
                rows = [struct.unpack_from('<IHH',body,24+8*i) for i in range(count)]
                result.append(dict(session=session,owner=owner,epoch=epoch,rows=rows,wire=raw))
    return result


class CreatureVitalsTests(unittest.TestCase):
    setUpClass = classmethod(fireball.FireballTests.setUpClass.__func__)
    sql = fireball.FireballTests.sql
    snapshot = fireball.FireballTests.snapshot
    ok = fireball.FireballTests.ok
    packet = fireball.FireballTests.packet
    tick = fireball.FireballTests.tick

    def setUp(self):
        fireball.FireballTests.setUp(self)
        result = subprocess.run([str(self.binary.with_name('arcane-server.exe')),
            'migrate-armor-store','--save',str(self.path)],capture_output=True,
            text=True,encoding='utf-8',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(result.returncode,0,result.stderr)

    def running(self, enabled=True):
        return fireball.FireballTests.running(self,(*regional.FLAGS,'--armor',
            *(('--creature-vitals',) if enabled else ())))

    def expected(self, map_name):
        return self.sql("SELECT wire_id,max_hp,definition_id FROM encounters WHERE map=? AND state='alive' ORDER BY wire_id",(map_name,))

    def one(self, reply):
        found=packets(reply['frames']); self.assertEqual(len(found),1)
        return found[0]

    def test_ready_and_travel_publish_exact_caps_without_save_changes(self):
        with self.running():
            before=self.snapshot()
            first=self.one(self.packet(READY))
            self.assertEqual(sorted(first['rows']),self.expected('K07'))
            self.assertEqual(self.snapshot(),before)
            travel=self.ok('command',text='travel OLD')
            self.assertEqual(packets(travel['frames']),[])
            dungeon=self.one(self.packet(READY))
            self.assertGreater(dungeon['epoch'],first['epoch'])
            self.assertEqual(sorted(dungeon['rows']),self.expected('OLD'))
            self.assertEqual(len(dungeon['rows']),19)
            self.assertEqual(sorted(r[1] for r in dungeon['rows']),[120]*12+[140]*6+[780])
            h=VitalsHarness()
            wire_id,cap,definition=next(r for r in dungeon['rows'] if r[2]==161)
            h.c.put(h.owner+0x48,dungeon['owner']);h.c.put(0x533510,dungeon['owner'])
            h.c.put(0x58CC94,dungeon['session'])
            h.c.put(h.target+0x48,wire_id)
            self.assertNotEqual(h.maximum(),cap)
            h.feed(dungeon['wire'])
            self.assertEqual(h.maximum(),cap)
            self.assertEqual(h.closed,0)

    def test_respawn_replaces_identity_keeps_full_cap_and_reconnect_restarts_epoch(self):
        self.sql('UPDATE characters SET x=?,y=?,battle_mode=1',(self.target['x'],self.target['y']))
        self.sql('UPDATE encounters SET hp=1 WHERE wire_id=?',(self.target['wire_id'],))
        with self.running():
            first=self.one(self.packet(READY))
            self.assertIn((self.target['wire_id'],40,205),first['rows'])
            self.ok('attack',target=self.target['wire_id'])
            self.assertEqual(self.sql('SELECT hp FROM encounters WHERE wire_id=?',(self.target['wire_id'],)),[(0,)])
            refreshed=self.one(self.tick(9))
            self.assertGreater(refreshed['epoch'],first['epoch'])
            self.assertNotIn(self.target['wire_id'],[r[0] for r in refreshed['rows']])
            self.assertEqual(sorted(refreshed['rows']),self.expected('K07'))
        with self.running():
            reconnected=self.one(self.packet(READY))
            self.assertEqual(reconnected['epoch'],2)
            self.assertEqual(sorted(reconnected['rows']),self.expected('K07'))

    def test_legacy_runtime_does_not_receive_unknown_records(self):
        with self.running(False):
            self.assertEqual(packets(self.packet(READY)['frames']),[])
            self.ok('command',text='travel OLD')
            self.assertEqual(packets(self.packet(READY)['frames']),[])
