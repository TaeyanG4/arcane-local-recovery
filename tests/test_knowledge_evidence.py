"""Read-only knowledge catalog checks against preserved resource evidence."""
import json
import unittest

from knowledge_evidence import build, HELP, table, parse_definitions
from resource_catalog import SOURCE, ROOT, ResourceError, tokenize


class KnowledgeEvidenceTests(unittest.TestCase):
    def test_original_ids_tables_and_help_evidence(self):
        result=build(SOURCE.read_bytes(),HELP.read_bytes())
        self.assertEqual([(row['symbol'],row['id']) for row in result['knowledge_ids'][:3]],
                         [('KNOW_ARMOR',0),('KNOW_ART',1),('KNOW_ATSHU_SPELL',2)])
        self.assertEqual(len(result['experience_table']),201)
        self.assertEqual(result['experience_table'][100]['values'],[1022268,1200])
        self.assertEqual(result['experience_table'][-1]['values'],[1999999,2400])
        self.assertEqual(len(result['ability_table_rows']),21)
        self.assertEqual([row['values'] for row in result['experience_table'][:100]],
                         json.loads((ROOT/'arcane/data/stat-table.json').read_text(encoding='utf-8')))
        self.assertIn(('일광마법',1),[(r['title'],r['required_knowledge_level'])
                                 for r in result['help_requirements']])
        compound={r['title']:r for r in result['help_requirements']
                  if r['conditional_levels'] is not None}
        self.assertEqual(compound['광석채취']['conditional_levels'],{'윈드리아':1,'발킨':11})
        self.assertEqual(compound['광맥찾기']['conditional_levels'],{'윈드리아':11,'발킨':16})
        self.assertIsNone(compound['광석채취']['required_knowledge_level'])
        self.assertEqual(compound['광석채취']['requirement_text'],'01(윈드리아)/11(발킨)')
        for row in (result['knowledge_ids'][0],result['experience_table'][0]):
            self.assertGreater(row['provenance']['byte_end'],row['provenance']['byte_start'])

    def test_rejects_missing_archive_entries(self):
        with self.assertRaises(ResourceError):build(b'bad archive',HELP.read_bytes())

    def test_quoted_numerics_are_not_valid_selected_definitions_or_table_values(self):
        record={'payload_offset':0}
        for raw in (b'#define KNOW_ARMOR "0"\n',b'#define II_ARMOR_MINING "1410"\n'):
            with self.assertRaises(ResourceError):
                parse_definitions(tokenize(raw),'test',record)
        rows=tokenize(b'experienceTable\n{\n"100" 1\n}\n')
        with self.assertRaises(ResourceError):table(rows,'experienceTable',2,'test',record)


if __name__=='__main__': unittest.main()
