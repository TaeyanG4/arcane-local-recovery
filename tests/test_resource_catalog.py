"""Arcane.res evidence extraction without script execution or game startup."""
import hashlib
import struct
import unittest

from resource_catalog import SOURCE, ResourceError, build_catalog, read_archive, tokenize
from arcane.local_world import TRAINING_CREATURE


class ResourceCatalogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.original=SOURCE.read_bytes()

    def test_original_catalog_and_provenance(self):
        before=hashlib.sha256(self.original).hexdigest()
        catalog=build_catalog(self.original)
        self.assertEqual(before,'43a00de1d7f072c5df8fa28e4f0f2ebf7e021987bb4b0a94a0c7f94e987399a6')
        self.assertEqual(hashlib.sha256(SOURCE.read_bytes()).hexdigest(),before)
        self.assertEqual(catalog['entry_count'],13)
        expected={'CI_RUILLA':28,'CI_FOWL':205,'CI_RAT':209,'II_GOLD':5,
                  'II_FOOD_CHICKENMEAT':135,'II_POT_LOWHEALINGPOTION':191,
                  'II_WORLD_MAP':803,'AII_WORLD_MAP':19}
        for symbol,value in expected.items(): self.assertEqual(catalog['symbols'][symbol]['id'],value)
        self.assertEqual(TRAINING_CREATURE,catalog['symbols']['CI_FOWL']['id'])
        self.assertEqual({key:(value['x'],value['y']) for key,value in catalog['birthplaces'].items()},
                         {'I09':(5979,5667),'K07':(2652,6881),'M07':(6868,5641),
                          'L12':(3098,3941),'MJ':(6064,7118),'BG':(6448,6254)})
        self.assertEqual({key:value['id'] for key,value in catalog['quests'].items()},
                         {'QUEST_CHICKENMEAT':0,'QUEST_SPINO':1,'QUEST_MOONT':2,
                          'QUEST_SELLIAN':3,'QUEST_HELLOS':4,'QUEST_BG_LORD':6,
                          'QUEST_BG_END':7})
        potion=catalog['properties']['II_POT_LOWHEALINGPOTION']['fields']
        self.assertEqual((potion['max_stack'],potion['price'],potion['effect_target'],
                          potion['effect_value'],potion['use_mode']),
                         (5,250,'DST_CURRENT_HP',64,'WUI_NOW'))
        fowl=catalog['properties']['CI_FOWL']['fields']
        self.assertEqual((fowl['drop_item'],fowl['party_side']),('II_FOOD_CHICKENMEAT','PS_NEUTRAL'))
        self.assertIsNone(catalog['properties']['II_GOLD']['fields']['appearance'])
        for item in (catalog['symbols']['CI_FOWL'],catalog['birthplaces']['BG'],
                     catalog['quests']['QUEST_CHICKENMEAT'],catalog['properties']['CI_FOWL']):
            p=item['provenance']
            self.assertEqual(p['source_sha256'],before)
            self.assertLess(p['byte_start'],p['byte_end'])
            self.assertGreaterEqual(p['line_start'],1)
            self.assertEqual(p['line_start'],p['line_end'])

    def test_tokenizer_keeps_defaults_quotes_and_comments_separate(self):
        rows=tokenize(b'K "a // b" = /* ignored\ncontinued */ 7 // trailing\n')
        self.assertEqual([t['value'] for t in rows[0]],['K','a // b','='])
        self.assertEqual([t['value'] for t in rows[1]],['7'])
        self.assertEqual(rows[0][1]['kind'],'string')
        self.assertEqual(rows[0][2]['byte_start'],11)

    def test_rejects_truncated_out_of_bounds_duplicate_and_bad_cp949(self):
        data=self.original
        with self.assertRaises(ResourceError): read_archive(data[:11])
        with self.assertRaises(ResourceError): read_archive(data[:-1])
        bad=bytearray(data); struct.pack_into('<I',bad,12+8*7,0xffffffff)
        with self.assertRaises(ResourceError): read_archive(bad)
        bad=bytearray(data)
        first_offset,first_length=struct.unpack_from('<IH',bad,12)
        struct.pack_into('<IH',bad,20,first_offset,first_length)
        with self.assertRaises(ResourceError): read_archive(bad)
        bad=bytearray(data); entry=read_archive(data)['definequest.h']
        offset=entry['payload_offset']
        bad[offset:offset+2]=bytes([0x81^0xaa,0x20^0xaa])
        with self.assertRaises(ResourceError): read_archive(bad)

    def test_rejects_expression_quoted_define_and_incomplete_selected_property(self):
        def replace_line(entry_name,prefix,replacement):
            mutated=bytearray(self.original)
            record=read_archive(self.original)[entry_name]
            lines=record['raw'].splitlines(keepends=True)
            offset=0
            for line in lines:
                if line.lstrip().startswith(prefix):
                    ending=b'\r\n' if line.endswith(b'\r\n') else b'\n' if line.endswith(b'\n') else b''
                    body=replacement.ljust(len(line)-len(ending),b' ')+ending
                    self.assertEqual(len(body),len(line))
                    start=record['payload_offset']+offset
                    mutated[start:start+len(line)]=bytes(byte^0xaa for byte in body)
                    return mutated
                offset+=len(line)
            self.fail(f'missing fixture line {prefix!r}')
        for entry,prefix,replacement in (
            ('definearcane.h',b'#define CI_FOWL',b'#define CI_FOWL 205 + 1'),
            ('definearcane.h',b'#define CI_FOWL',b'#define CI_FOWL "205"'),
            ('property.inc',b'II_POT_LOWHEALINGPOTION',b'II_POT_LOWHEALINGPOTION')):
            with self.subTest(replacement=replacement),self.assertRaises(ResourceError):
                build_catalog(replace_line(entry,prefix,replacement))


if __name__=='__main__': unittest.main(verbosity=2)
