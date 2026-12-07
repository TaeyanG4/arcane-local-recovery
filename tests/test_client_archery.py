"""Version 1.0.0: PFX3 owner arrows, legacy coexistence and exact native effects."""
import struct
import unittest
from arcane import client_arrow_patch as arrow, client_vitals_patch as vitals
from arcane.arcane_protocol import frame
from arcane.world_protocol import event
from test_client_vitals import VitalsHarness
from test_client_projectile import ProjectileHarness
from test_client_arrow import ArrowHarness

class BowHarness(VitalsHarness):
    def __init__(self):
        super().__init__(162)
        self.c.load_sfx(((5,'SI_ARROW','arrow'),(6,'SI_BOLT','bolt'),
            (44,'SI_FIREBALL','fireball'),(45,'SI_FIREBALL_SUB','fireballSub'),(37,'SI_EXPLOSION3','explosion3')))
        self.feed(self.snapshot())
    def wire(self,op,token,weapon=30,*,source=None,target=None,session=7,owner=None):
        player=self.player['object_id']
        return frame(b'#',struct.pack('<4sHBB7I',b'PFX3',3,op,0,session,
            player if owner is None else owner,token,player if source is None else source,
            self.animal['object_id'] if target is None else target,weapon,0))
    def spawn(self,token=None,weapon=30):
        if token is not None:self.feed(self.wire(1,token,weapon))
        body=struct.pack('<III6h5I',1 if weapon<=30 else 2,self.animal['object_id'],self.player['object_id'],
            4496,3696,0,4208,3696,0,0,weapon,0,0,0)
        self.c.dispatch(self.player['object_id'],[event(self.player['object_id'],0x18,body)])
        return self.effects[-1]
    def slots(self):
        start=vitals.STATE_VA+vitals.ARCHERY_STATE+arrow.SLOTS+4
        return [struct.unpack('<4I',self.c.uc.mem_read(start+i*16,16)) for i in range(arrow.SLOT_COUNT)]
    def removed(self,p):return bool(self.c.uc.mem_read(p+0x30,1)[0])

class ClientArcheryTests(unittest.TestCase):
    def test_every_weapon_native_effect_is_bound_and_cancellable(self):
        h=BowHarness()
        for token,weapon in enumerate(range(26,35),1):
            with self.subTest(weapon=weapon):
                p=h.spawn(token,weapon)
                self.assertIn((token,h.player['object_id'],h.animal['object_id'],p),h.slots())
                self.assertEqual(h.c.get(p),0x5104d8)
                self.assertEqual(h.c.uc.mem_read(p+0x22,1)[0],5 if weapon<=30 else 6)
                self.assertNotEqual(h.c.get(p+0x28),0)
                h.feed(h.wire(2,token,weapon));self.assertTrue(h.removed(p))
        self.assertEqual(h.closed,0)

    def test_fragmented_retire_replay_scope_and_wrong_weapon(self):
        h=BowHarness();wire=h.wire(1,1,32)
        for byte in wire:h.feed(bytes([byte]))
        unrelated=h.spawn(None,30);self.assertFalse(any(r[0] for r in h.slots()))
        p=h.spawn(None,32);self.assertEqual(h.slots()[0][0],1)
        h.feed(h.wire(3,1,32));h.feed(h.wire(2,1,32))
        self.assertFalse(h.removed(p));self.assertFalse(h.removed(unrelated))
        q=h.spawn(2,30)
        for kwargs in (dict(session=8),dict(owner=123),dict(target=50000002),dict(source=50000001)):
            h.feed(h.wire(2,2,30,**kwargs));self.assertFalse(h.removed(q))
        h.feed(h.snapshot(epoch=2));self.assertEqual(h.slots()[0][0],2)
        h.c.put(0x58CC94,8);h.feed(h.wire(2,2,session=7));self.assertFalse(any(r[0] for r in h.slots()))
        self.assertFalse(h.removed(q));self.assertEqual(h.closed,0)

    def test_fireball_npc_arrow_and_player_arrow_keep_separate_identity_tables(self):
        h=BowHarness()
        h.feed(ProjectileHarness.wire(h,1,1));fire=ProjectileHarness.spawn(h)
        h.feed(ArrowHarness.wire(h,1,1));npc=ArrowHarness.spawn(h)
        player=h.spawn(1,30)
        h.feed(h.wire(2,1));self.assertTrue(h.removed(player))
        self.assertFalse(h.removed(fire));self.assertFalse(h.removed(npc))
        h.feed(ArrowHarness.wire(h,2,1));self.assertTrue(h.removed(npc))
        self.assertFalse(h.removed(fire))
        h.feed(ProjectileHarness.wire(h,2,1));self.assertTrue(h.removed(fire))
        self.assertEqual(h.closed,0)

    def test_cancel_checks_field_membership_type_and_destructor_cleanup(self):
        h=BowHarness();p=h.spawn(1)
        h.c.put(p+0x94,50000009);h.feed(h.wire(2,1));self.assertFalse(h.removed(p))
        q=h.spawn(2);h.c.call(0x4959e0,q,[1])
        self.assertFalse(any(r[0]==2 for r in h.slots()))
        h.feed(h.wire(2,2));self.assertEqual(h.closed,0)

if __name__=='__main__':unittest.main()
