"""Version 1.0.0: VIT1 and original maximum-HP getter in isolated x86 memory."""
import functools
import hashlib
import struct
import unittest

from arcane import client_vitals_patch as patch, client_loot_shop_patch as loot
from arcane import client_arrow_patch as arrow, client_projectile_patch as projectile
from arcane.arcane_protocol import frame
from arcane.client_image import verify_windows_image_bytes
from test_client_loot_shop import build_loot_runtime
from test_client_projectile import ProjectileHarness


@functools.lru_cache(maxsize=1)
def build_vitals_runtime():
    data = bytearray(build_loot_runtime(True))
    def replace(offset, old, new, reason):
        if data[offset:offset+len(old)] != old or len(old) != len(new):
            raise AssertionError(reason)
        data[offset:offset+len(old)] = new
    patch.apply_vitals_patch(data, replace)
    return bytes(data)


class VitalsHarness(ProjectileHarness):
    def __init__(self, creature=161):
        super().__init__(creature)
        runtime = build_vitals_runtime()
        start = projectile.STATE_VA + projectile.SECTION_SIZE
        raw = projectile.STATE_RAW + projectile.SECTION_SIZE
        self.c.uc.mem_map(start, patch.STATE_VA + patch.SECTION_SIZE - start)
        self.c.uc.mem_write(start, runtime[raw:])
        self.c.extra_code_range = (0x400000 + projectile.CODE_RVA, patch.STATE_VA)
        # The superclass already maps the earlier shop bridge code. Keep its
        # allowlisted executable range, too, for non-VIT1 packet fallthrough.
        from arcane import client_shop_patch as shop
        self.c.extra_code_range = (shop.CODE_VA, patch.STATE_VA)
        for module in (arrow, loot, patch):
            for site, old, _ in module.sites():
                self.c.uc.mem_write(site, runtime[site-patch.IMAGE_BASE:site-patch.IMAGE_BASE+len(old)])
                self.c.uc.ctl_remove_cache(site, site+len(old))

    def snapshot(self, rows=None, *, epoch=1, session=7, owner=None):
        if rows is None:
            rows = [(self.animal['object_id'], 120, self.animal['creature'])]
        body = struct.pack('<4sHH4I', b'VIT1', 1, 0, session,
                           self.player['object_id'] if owner is None else owner,
                           epoch, len(rows))
        return frame(b'#', body + b''.join(struct.pack('<IHH', *row) for row in rows))

    def maximum(self, actor=None):
        return self.c.call(0x4829d0, self.target if actor is None else actor)


class ClientVitalsTests(unittest.TestCase):
    def test_image_is_exact_reversible_and_windows_recognized(self):
        runtime = build_vitals_runtime()
        patch.verify_vitals_patch(runtime)
        verify_windows_image_bytes(runtime)
        self.assertEqual(hashlib.sha256(runtime).hexdigest(), patch.VITALS_SHA256)
        from prepare_runtime import SOURCE, build_client
        from arcane.client_arrival_patch import verify_arrival_patch
        built, manifest = build_client((SOURCE/'Main.exe').read_bytes())
        self.assertEqual(built, runtime)
        self.assertTrue(manifest['vitals'])
        verify_arrival_patch(built, require_fingerprint=True)
        self.assertEqual(build_client((SOURCE/'Main.exe').read_bytes(), vitals=False)[0], build_loot_runtime(True))
        with self.assertRaises(ValueError):
            build_client((SOURCE/'Main.exe').read_bytes(), regional=False, vitals=True)
        for at in (patch.CODE_RAW, patch.STATE_RAW, patch.SECTION_HEADER,
                   0x829d0, 0x360a0, 0xb25ed, len(runtime)-1):
            with self.subTest(at=hex(at)), self.assertRaises(ValueError):
                bad = bytearray(runtime); bad[at] ^= 1
                patch.verify_vitals_patch(bad)

    def test_all_creatures_use_server_cap_without_changing_hp_or_stats(self):
        for kind, maximum in ((150,150),(161,120),(162,140),(181,780),(201,76),(205,40),(209,32)):
            with self.subTest(kind=kind):
                h = VitalsHarness(kind)
                original = h.maximum()
                before = bytes(h.c.uc.mem_read(h.target, 0x49d0))
                owner_max = h.maximum(h.owner)
                wire = h.snapshot([(h.animal['object_id'], maximum, kind)])
                # Real framing can arrive one byte at a time.
                for byte in wire:
                    h.feed(bytes([byte]))
                self.assertEqual(h.maximum(), maximum)
                self.assertEqual(h.maximum(h.owner), owner_max)
                self.assertEqual(bytes(h.c.uc.mem_read(h.target, 0x49d0)), before)
                for hp in (maximum, maximum//2, 1, 0):
                    h.c.put(h.target+0x66, hp, 2)
                    self.assertEqual(h.maximum(), maximum)
                h.feed(h.snapshot([], epoch=2))
                self.assertEqual(h.maximum(), original)
                self.assertEqual(h.closed, 0)

    def test_foreign_replay_replace_definition_and_immortal_guards(self):
        h = VitalsHarness()
        original = h.maximum()
        h.feed(h.snapshot(epoch=2))
        self.assertEqual(h.maximum(), 120)
        for kwargs in (dict(epoch=1), dict(epoch=2), dict(epoch=3,session=99), dict(epoch=3,owner=999)):
            h.feed(h.snapshot([(h.animal['object_id'], 999, 161)], **kwargs))
            self.assertEqual(h.maximum(), 120)
        h.feed(h.snapshot([(h.animal['object_id'], 140, 162)], epoch=3))
        self.assertEqual(h.maximum(), original)
        h.feed(h.snapshot(epoch=4))
        h.c.put(h.target+0x66, 65535, 2)
        self.assertEqual(h.maximum(), 0xffffffff)
        self.assertEqual(h.closed, 0)

    def test_session_and_loading_invalidate_previous_rows(self):
        for address, value in ((0x58CC94,8),(0x58CC8C,0x150F004),(0x58CCA8,0)):
            with self.subTest(address=hex(address)):
                h = VitalsHarness(); original = h.maximum()
                h.feed(h.snapshot()); self.assertEqual(h.maximum(), 120)
                h.c.put(address, value)
                self.assertEqual(h.maximum(), original)
                self.assertEqual(h.c.get(patch.STATE_VA+patch.COUNT), 0)

    def test_malformed_snapshots_close_without_partial_table(self):
        for variant in ('truncated','trailing','version','reserved','zero_epoch',
                        'duplicate','owner','zero_id','high_id','zero_hp','high_hp','zero_kind','overflow'):
            with self.subTest(variant=variant):
                h = VitalsHarness(); original = h.maximum()
                h.feed(h.snapshot())
                rows = [(h.animal['object_id'], 120, 161)]
                if variant == 'duplicate': rows *= 2
                if variant == 'owner': rows[0] = (h.player['object_id'],120,161)
                if variant == 'zero_id': rows[0] = (0,120,161)
                if variant == 'high_id': rows[0] = (0x7fffffff,120,161)
                if variant == 'zero_hp': rows[0] = (h.animal['object_id'],0,161)
                if variant == 'high_hp': rows[0] = (h.animal['object_id'],32768,161)
                if variant == 'zero_kind': rows[0] = (h.animal['object_id'],120,0)
                if variant == 'overflow': rows = [(100000300+i,120,161) for i in range(65)]
                payload = bytearray(struct.pack('<4sHH4I',b'VIT1',1,0,7,h.player['object_id'],2,len(rows)))
                payload.extend(b''.join(struct.pack('<IHH',*row) for row in rows))
                if variant == 'truncated': payload.pop()
                if variant == 'trailing': payload.append(0)
                if variant == 'version': payload[4] = 2
                if variant == 'reserved': payload[6] = 1
                if variant == 'zero_epoch': payload[16:20] = bytes(4)
                h.feed(frame(b'#',bytes(payload)))
                self.assertEqual(h.closed, 1)
                self.assertEqual(h.c.get(patch.STATE_VA+patch.COUNT), 0)
                self.assertEqual(h.maximum(), original)

    def test_bounded_snapshot_replaces_all_rows(self):
        h = VitalsHarness()
        rows = [(100000300+i, i+1, 161) for i in range(63)]
        rows.append((h.animal['object_id'],120,161))
        h.feed(h.snapshot(rows))
        self.assertEqual(h.maximum(),120)
        self.assertEqual(h.c.get(patch.STATE_VA+patch.COUNT),64)
        h.feed(h.snapshot([(100000300,1,161)],epoch=2))
        self.assertNotEqual(h.maximum(),120)
        self.assertEqual(h.c.get(patch.STATE_VA+patch.COUNT),1)
