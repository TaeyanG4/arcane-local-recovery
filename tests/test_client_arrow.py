"""Original NPC arrows and PFX2 lifetime control in Unicorn; no game GUI."""
import functools
import hashlib
import struct
import unittest

from arcane import client_arrow_patch as patch, client_projectile_patch as fireball
from arcane import client_shop_patch as shop
from arcane.arcane_protocol import frame
from arcane.world_protocol import event
import test_client_projectile as projectile
from unicorn import UC_HOOK_CODE


@functools.lru_cache(maxsize=1)
def build_arrow_runtime():
    data = bytearray(projectile.build_projectile_runtime())
    def replace(offset, old, new, reason):
        if data[offset:offset+len(old)] != old or len(old) != len(new):
            raise AssertionError(reason)
        data[offset:offset+len(old)] = new
    patch.apply_arrow_patch(data, replace)
    return bytes(data)


class ArrowHarness(projectile.ProjectileHarness):
    def __init__(self):
        super().__init__(162)
        c = self.c
        c.load_sfx(((5, 'SI_ARROW', 'arrow'), (44, 'SI_FIREBALL', 'fireball'),
                    (45, 'SI_FIREBALL_SUB', 'fireballSub'), (37, 'SI_EXPLOSION3', 'explosion3')))
        runtime = build_arrow_runtime()
        c.uc.mem_map(patch.CODE_VA, 2*patch.SECTION_SIZE)
        c.uc.mem_write(patch.CODE_VA, runtime[patch.CODE_RAW:])
        c.extra_code_range = (shop.CODE_VA, patch.STATE_VA)
        for site, old, _ in patch.sites():
            c.uc.mem_write(site, runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])

    def wire(self, op, token, *, source=None, target=None, session=7, owner=None):
        return frame(b'#', struct.pack('<4sHBB7I', b'PFX2', 2, op, 0, session,
            self.player['object_id'] if owner is None else owner, token,
            self.animal['object_id'] if source is None else source,
            self.player['object_id'] if target is None else target, 28, 0))

    def spawn(self, token=None):
        if token is not None:
            self.feed(self.wire(patch.ARM, token))
        payload = struct.pack('<III6h5I', 1, self.player['object_id'], self.animal['object_id'],
                              4208, 3696, 0, 4496, 3696, 0, 0, 28, 0, 0, 0)
        self.c.dispatch(self.player['object_id'], [event(self.animal['object_id'], 24, payload)])
        return self.effects[-1]

    def slots(self):
        return [struct.unpack('<4I', self.c.uc.mem_read(
            patch.STATE_VA+patch.SLOTS+i*patch.SLOT_SIZE, patch.SLOT_SIZE))
            for i in range(patch.SLOT_COUNT)]

    def binding(self, token, pointer):
        return token, self.animal['object_id'], self.player['object_id'], pointer

    def removed(self, pointer):
        return bool(self.c.uc.mem_read(pointer+0x30, 1)[0])


class ClientArrowTests(unittest.TestCase):
    def test_exact_image_and_all_layers_reject_tampering(self):
        runtime = build_arrow_runtime()
        patch.verify_arrow_patch(runtime)
        self.assertEqual(hashlib.sha256(runtime).hexdigest(), patch.ARROW_SHA256)
        from prepare_runtime import SOURCE, build_client
        current, manifest = build_client((SOURCE/'Main.exe').read_bytes(), loot_shop=False)
        self.assertEqual(current, runtime); self.assertTrue(manifest['arrows'])
        old, manifest = build_client((SOURCE/'Main.exe').read_bytes(), arrows=False)
        self.assertEqual(old, projectile.build_projectile_runtime()); self.assertFalse(manifest['arrows'])
        from arcane.client_arrival_patch import verify_arrival_patch
        verify_arrival_patch(current, require_fingerprint=True)
        with self.assertRaises(ValueError): build_client((SOURCE/'Main.exe').read_bytes(), projectiles=False, arrows=True)
        pe = struct.unpack_from('<I', runtime, 0x3c)[0]
        self.assertEqual(struct.unpack_from('<H', runtime, pe+6)[0], 17)
        self.assertLess(len(patch.arrow_code()[0]), patch.SECTION_SIZE)
        for at in (patch.CODE_RAW, patch.STATE_RAW, patch.SECTION_HEADER, pe+6, pe+80,
                   len(runtime)-1, fireball.CODE_RAW, 0xb25ed,
                   *(site-patch.IMAGE_BASE for site, _, _ in patch.sites())):
            bad = bytearray(runtime); bad[at] ^= 1
            with self.subTest(at=at), self.assertRaises(ValueError):
                patch.verify_arrow_patch(bad)
        bad = bytearray(projectile.build_projectile_runtime()); bad[-1] ^= 1
        with self.assertRaises(ValueError):
            patch.apply_arrow_patch(bad, lambda *args: None)

    def test_real_arrow_cancel_does_not_cancel_another_shot(self):
        h = ArrowHarness(); first = h.spawn(1); second = h.spawn(2)
        self.assertEqual(h.c.get(first), 0x5104d8)
        self.assertEqual(h.slots()[:2], [h.binding(1, first), h.binding(2, second)])
        h.tick(3); h.feed(h.wire(patch.CANCEL, 1)*2)
        self.assertTrue(h.removed(first)); self.assertFalse(h.removed(second))
        stopped = bytes(h.c.uc.mem_read(first+4, 12))
        h.tick(24)
        self.assertEqual(bytes(h.c.uc.mem_read(first+4, 12)), stopped)
        self.assertTrue(h.removed(second)); self.assertEqual(h.closed, 0)

    def test_retire_allows_fixed_aim_flight_after_target_sidesteps(self):
        h = ArrowHarness(); p = h.spawn(10)
        h.feed(h.wire(patch.RETIRE, 10)); h.feed(h.wire(patch.CANCEL, 10))
        h.c.put(h.owner+8, 3824)
        h.tick(24)
        self.assertTrue(h.removed(p))
        self.assertEqual(struct.unpack('<3i', h.c.uc.mem_read(p+4, 12)), (4208, 3696, 0))
        self.assertFalse(any(slot[0] for slot in h.slots()))
        q = h.spawn(11); h.feed(h.wire(patch.ARM, 10)); h.feed(h.wire(patch.CANCEL, 10))
        self.assertIn(h.binding(11, q), h.slots()); self.assertEqual(h.closed, 0)

    def test_fireball_and_arrow_can_share_hooks_and_token_numbers(self):
        h = ArrowHarness(); a = h.spawn(1)
        h.feed(projectile.ProjectileHarness.wire(h, fireball.ARM, 1))
        f = projectile.ProjectileHarness.spawn(h)
        self.assertIn((1, h.animal['object_id'], f), projectile.ProjectileHarness.slots(h))
        h.feed(h.wire(patch.CANCEL, 1))
        self.assertTrue(h.removed(a)); self.assertFalse(h.removed(f))
        b = h.spawn(2)
        h.feed(projectile.ProjectileHarness.wire(h, fireball.CANCEL, 1))
        self.assertTrue(h.removed(f)); self.assertFalse(h.removed(b))
        self.assertIn(h.binding(2, b), h.slots()); self.assertEqual(h.closed, 0)

    def test_foreign_identity_and_scope_reset_preserve_unrelated_effects(self):
        for kw in (dict(session=6), dict(owner=1000008), dict(source=50000002), dict(target=1000008)):
            h = ArrowHarness(); p = h.spawn(1)
            h.feed(h.wire(patch.CANCEL, 1, **kw))
            self.assertFalse(h.removed(p)); self.assertEqual(h.closed, 0)
        for address, value in ((0x58CC94, 8), (0x58CC8C, 0x150F100), (0x58CCA8, 0)):
            h = ArrowHarness(); p = h.spawn(1); h.c.put(address, value)
            h.feed(h.wire(patch.CANCEL, 1))
            self.assertFalse(h.removed(p)); self.assertFalse(any(s[0] for s in h.slots()))

    def test_native_field_sweep_and_destructor_clear_binding_before_reuse(self):
        h = ArrowHarness(); c = h.c; field = c.get(0x58CCE4)
        exception_slot = c.allocate(4)
        c.uc.hook_add(UC_HOOK_CODE, lambda *_: c.ret(0, exception_slot), begin=0x4edf4c, end=0x4edf4c)
        a = h.spawn(1); b = h.spawn(2)
        h.feed(h.wire(patch.CANCEL, 1)); c.reading = False
        c.call(0x45c410, field)
        members = [c.get(c.get(field+0x214)+i*4) for i in range(c.get(field+0x218))]
        self.assertNotIn(a, members); self.assertIn(b, members)
        self.assertFalse(any(s[3] == a for s in h.slots()))
        c.call(0x4959e0, b, [1])
        self.assertFalse(any(s[0] for s in h.slots()))
        c.put(b, 0x5104d8); c.put(b+0x30, 0, 1)
        h.feed(h.wire(patch.CANCEL, 2)); self.assertFalse(h.removed(b))

    def test_cancel_requires_live_list_membership_field_type_and_participants(self):
        for mutation in ('unlisted', 'field', 'type', 'source', 'target', 'unmapped'):
            h = ArrowHarness(); p = h.spawn(1); c = h.c
            if mutation == 'unlisted': c.put(c.get(0x58CCE4)+0x218, 0)
            elif mutation == 'unmapped': c.put(patch.STATE_VA+patch.SLOTS+12, 0x70000000)
            else:
                offset, value = {'field': (0x34, 0), 'type': (0, 0x510658),
                                 'source': (0x90, 50000002), 'target': (0x94, 1000008)}[mutation]
                c.put(p+offset, value)
            h.feed(h.wire(patch.CANCEL, 1))
            self.assertFalse(h.removed(p), mutation)
            self.assertFalse(any(s[0] for s in h.slots()), mutation)

    def test_fragmentation_pending_cancel_unarmed_and_wrong_effect(self):
        h = ArrowHarness()
        for byte in h.wire(patch.ARM, 1): h.feed(bytes([byte]))
        # A fireball received while an arrow is armed must not consume its identity.
        projectile.ProjectileHarness.spawn(h)
        p = h.spawn(); self.assertIn(h.binding(1, p), h.slots())
        h.feed(h.wire(patch.ARM, 2)); h.feed(h.wire(patch.CANCEL, 2))
        q = h.spawn(); self.assertFalse(any(s[3] == q for s in h.slots()))
        h.feed(h.wire(patch.CANCEL, 1)); self.assertFalse(h.removed(q))
        self.assertEqual(h.closed, 0)

    def test_malformed_records_pending_collision_and_capacity_fail_closed(self):
        for offset, value in ((4, b'\1'), (6, b'\0'), (7, b'\1'), (16, bytes(4)),
                              (20, bytes(4)), (24, bytes(4)), (28, b'\0'), (32, b'\1'),
                              (16, struct.pack('<I', 0x7fffffff))):
            h = ArrowHarness(); body = bytearray(h.wire(patch.ARM, 1)[5:])
            body[offset:offset+len(value)] = value
            h.feed(frame(b'#', body)); self.assertEqual(h.closed, 1, (offset, value))
        for delta in (-1, 1):
            h = ArrowHarness(); body = h.wire(patch.ARM, 1)[5:]
            h.feed(frame(b'#', body[:-1] if delta < 0 else body+b'\0'))
            self.assertEqual(h.closed, 1)
        h = ArrowHarness(); h.feed(h.wire(patch.ARM, 1)+h.wire(patch.ARM, 2))
        self.assertEqual(h.closed, 1)
        h = ArrowHarness()
        for token in range(1, patch.SLOT_COUNT+1): h.spawn(token)
        self.assertEqual(h.closed, 0); h.spawn(patch.SLOT_COUNT+1)
        self.assertEqual(h.closed, 1)
