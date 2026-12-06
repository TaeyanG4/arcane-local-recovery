"""Version 1.0.0: schema16 equipment palette, original wire and atomic migration."""
import copy
import json
from pathlib import Path
import unittest

import test_starter_clothing as clothing
from test_rust_migration import snapshot
from test_rust_store import APPEARANCE
from test_buckler_equipment import probe_equipment

ROOT = Path(__file__).resolve().parents[1]
SWORDS = (47,48,49,50,51,52,53,54,55,56,57,58,59,60)


class EquipmentColorsTests(unittest.TestCase):
    setUpClass = classmethod(clothing.StarterClothingTests.setUpClass.__func__)
    setUp = clothing.StarterClothingTests.setUp
    seed = clothing.StarterClothingTests.seed
    run_command = clothing.StarterClothingTests.run_command
    run_store = clothing.StarterClothingTests.run_store
    check_backup = clothing.StarterClothingTests.check_backup
    one = clothing.StarterClothingTests.one
    saved = clothing.StarterClothingTests.saved
    sql = clothing.StarterClothingTests.sql
    compat = clothing.StarterClothingTests.compat

    def create(self, slot=0):
        appearance = list(APPEARANCE)
        appearance[6], appearance[11], appearance[12] = 19,37,39
        return self.one(dict(op='create',slot=slot,name=f'Palette{slot}',appearance=appearance))

    def armory(self, owner=1):
        # Explicit disposable inventory boundary fixture, not normal progression.
        origins = {113:'local_quest_buckler_v1',50:'local_quest_dagger_v1',
                   59:'local_yahya_stiletto_v1'}
        for slot, definition in enumerate((113,*SWORDS),1):
            self.sql('INSERT INTO items VALUES(?,?,?,1,0,?,5,?)',
                (120000000+owner*100+definition,owner,definition,slot,
                 origins.get(definition,f'local_yahya_sword{definition}_v1')))

    def test_source_dye_ranges_match_real_creation_fixture(self):
        from resource_catalog import read_archive, tokenize
        entries = read_archive((ROOT/'runtime/Arcane.res').read_bytes())
        symbols = {r[1]['value']:int(r[2]['value']) for r in tokenize(entries['defineattribute.h']['raw'])
                   if len(r)==3 and r[0]['value']=='#define' and r[1]['value'].startswith('COLOR_')}
        self.assertEqual([symbols[k] for k in ('COLOR_SKIN_MIN','COLOR_SKIN_MAX',
            'COLOR_HAIR_MIN','COLOR_HAIR_MAX','COLOR_CLOTH_MIN','COLOR_CLOTH_MAX')],
            [0,16,16,32,32,64])
        import launch_playtest
        a = launch_playtest.PLAYTEST_APPEARANCE
        self.assertTrue(0<=a[7]<16 and 16<=a[6]<32 and 32<=a[11]<64 and 32<=a[12]<64)

    def test_versions_one_through_fifteen_migrate_and_backup_once(self):
        commands = {8:'dungeon',9:'campaign',10:'support',11:'medicine',12:'nutrition',
                    13:'regional',14:'resource',15:'wearable'}
        for version in range(1,16):
            with self.subTest(version=version):
                self.path = self.root/f'v{version}'/'save.sqlite3'
                if version<=7:self.seed(version,owners=1)
                else:
                    self.run_command(f'migrate-{commands[version]}-store')
                    self.create()
                if version>=3:self.armory()
                before = snapshot(self.path,schema=True)
                result = self.run_command('migrate-equipment-color-store')
                self.assertEqual((result['from_version'],result['to_version']),(version,16))
                self.check_backup(result['backup'],before)
                after = snapshot(self.path,schema=True)
                c = self.saved()
                for item in c['items']:
                    if item['definition_id'] in (108,113,*SWORDS):self.assertEqual(item['color'],255)
                self.assertEqual(self.run_command('migrate-equipment-color-store'),
                    dict(from_version=16,to_version=16,backup=None,npc_owners=[]))
                self.assertEqual(self.run_command('migrate-wearable-store')['to_version'],16)
                self.assertEqual(snapshot(self.path,schema=True),after)

    def test_only_known_local_equipment_changes_dyes_and_other_tables_preserved(self):
        self.run_command('migrate-wearable-store')
        self.create();self.create(1)
        self.armory()
        before = snapshot(self.path,schema=True)
        result = self.run_command('migrate-equipment-color-store')
        self.check_backup(result['backup'],before)
        after = snapshot(self.path,schema=True)
        expected = copy.deepcopy(before)
        expected['user_version'] = 16
        for row in expected['items']:
            if row['definition_id'] in (108,113,*SWORDS):row['color']=255
        for row, actual in zip(expected['characters'],after['characters']):
            row['revision'] += 1
            row['updated_at'] = actual['updated_at']
        self.assertEqual(after,expected)
        raw = self.compat(op='player',character=self.saved(),preview=False)
        codec,*_ = probe_equipment.fixture(raw,'bag',1,registry_capacity=64)
        self.assertEqual(probe_equipment.native_player(codec),raw)

    def test_late_failure_restores_every_equipment_color_and_revision(self):
        self.run_command('migrate-wearable-store')
        self.create();self.armory()
        self.sql("CREATE TRIGGER fail_palette BEFORE UPDATE OF revision ON characters BEGIN SELECT RAISE(ABORT,'palette rollback'); END")
        before = snapshot(self.path,schema=True)
        self.run_command('migrate-equipment-color-store',success=False)
        self.assertEqual(snapshot(self.path,schema=True),before)
        backups = list((self.path.parent/'backups').glob('*.sqlite3'))
        self.assertEqual(len(backups),1)
        self.check_backup(backups[0],before)

    def test_foreign_origin_or_color_is_rejected_not_repaired(self):
        for definition, column, value in ((113,'origin_key','wrong'),(113,'color',4),
                (108,'origin_key','wrong'),(108,'color',4)):
            self.path = self.root/f'{definition}-{column}.sqlite3'
            self.run_command('migrate-wearable-store')
            self.create();self.armory()
            self.sql(f'UPDATE items SET {column}=? WHERE definition_id=?',(value,definition))
            before = snapshot(self.path,schema=True)
            self.run_command('migrate-equipment-color-store',success=False)
            self.assertEqual(snapshot(self.path,schema=True),before)

    def test_new_quest_rewards_and_purchases_use_original_undyed_palette(self):
        self.run_command('migrate-equipment-color-store')
        c = self.create()
        rows = self.one(dict(op='npcs',owner=1,map='K07'))
        npc = next(n for n in rows if n['npc_key']=='K07/instructor')['wire_id']
        c,_ = self.one(dict(op='accept_quest',owner=1,revision=c['revision'],npc_wire_id=npc))
        for slot in (1,2,3):
            self.sql('INSERT INTO items VALUES(?,1,135,1,0,?,0,NULL)',(120000000+slot,slot))
        self.one(dict(op='turnin_quest',owner=1,revision=c['revision'],npc_wire_id=npc))
        for definition in (113,50):
            c,item = self.one(dict(op='claim_equipment',owner=1,revision=self.saved()['revision'],
                npc_wire_id=npc,definition=definition))
            self.assertEqual(item['color'],255)
            self.assertEqual(self.sql('SELECT color FROM items WHERE wire_id=?',(item['wire_id'],)),[(255,)])
        self.sql("UPDATE characters SET map='M07',x=6323,y=6935,gold=1000")
        rows = self.one(dict(op='npcs',owner=1,map='M07',city_supply=True))
        npc = next(n for n in rows if n['npc_key']=='M07/yahya')['wire_id']
        c,item = self.one(dict(op='buy_sword',owner=1,revision=self.saved()['revision'],
            npc_wire_id=npc,definition=59,request_key='a'*32))
        self.assertEqual(item['color'],255)
        raw = self.compat(op='player',character=c,preview=False)
        codec,*_ = probe_equipment.fixture(raw,'bag',item['slot'])
        self.assertEqual(probe_equipment.native_player(codec),raw)


if __name__ == '__main__':
    unittest.main()
