"""Read-only knowledge evidence from the preserved Arcane archive and client help."""
from _bootstrap import ROOT
import hashlib
import json
import re
from pathlib import Path

from resource_catalog import SOURCE, ROOT, ResourceError, read_archive, tokenize, provenance

OUTPUT=ROOT/'arcane/data/knowledge-evidence.json'
HELP=ROOT/'runtime/client/help.inc'


def table(rows, name, width, source_sha, record):
    headings=[i for i,tokens in enumerate(rows) if len(tokens)==1 and tokens[0]['value']==name]
    if len(headings)!=1: raise ResourceError(f'expected one {name} heading')
    start=headings[0]+1
    if [t['value'] for t in rows[start]]!=['{']:
        raise ResourceError(f'missing {name} opening brace')
    result=[]
    for tokens in rows[start+1:]:
        if [t['value'] for t in tokens]==['}']: break
        if not tokens: continue
        if len(tokens)!=width or any(t['kind']!='word' or
                                     not re.fullmatch(r'-?\d+',t['value']) for t in tokens):
            raise ResourceError(f'invalid {name} row')
        result.append({'ordinal':len(result),'values':[int(t['value']) for t in tokens],
                       'provenance':provenance(source_sha,'abilitytable.inc',record,tokens)})
    else: raise ResourceError(f'missing {name} closing brace')
    return result


def help_requirements(raw, sha):
    # The client help is a separate CP949 file, not an archive entry. Preserve
    # its exact byte/line ranges without interpreting or running script text.
    result=[]; offset=0; current=None
    for line_number,line in enumerate(raw.splitlines(keepends=True),1):
        stripped=line.strip()
        if stripped.startswith(b'"') and stripped.endswith(b'"'):
            value=stripped[1:-1].decode('cp949')
            if value and not value.startswith(' '):
                current=value
            match=re.search(r'지식레벨\s*:\s*(.+)',value)
            if match:
                if current is None: raise ResourceError('unlabeled knowledge requirement')
                requirement_text=match.group(1).strip()
                simple=re.fullmatch(r'\d+',requirement_text)
                parts=re.fullmatch(r'(\d+)\(([^()]+)\)/(\d+)\(([^()]+)\)',requirement_text)
                conditional=({parts.group(2):int(parts.group(1)),
                              parts.group(4):int(parts.group(3))} if parts else None)
                start=offset+line.index(stripped)
                result.append({'title':current,'requirement_text':requirement_text,
                               'required_knowledge_level':int(requirement_text) if simple else None,
                               'conditional_levels':conditional,
                               'parse_status':'direct' if simple or parts else 'unparsed',
                               'provenance':{'source_sha256':sha,'source':'runtime/client/help.inc',
                                             'line_start':line_number,'line_end':line_number,
                                             'byte_start':start,'byte_end':start+len(stripped)}})
        offset+=len(line)
    return result


def parse_definitions(rows, source_sha, record):
    knowledge=[]; limits=[]; abilities=[]
    for tokens in rows:
        if len(tokens)<2 or tokens[0]['value']!='#define': continue
        symbol=tokens[1]['value']
        if not symbol.startswith(('KNOW_','II_')): continue
        if (len(tokens)!=3 or any(t['kind']!='word' for t in tokens) or
                not re.fullmatch(r'\d+',tokens[2]['value'])):
            raise ResourceError(f'malformed selected knowledge definition: {symbol}')
        entry={'symbol':symbol,'id':int(tokens[2]['value']),
               'provenance':provenance(source_sha,'defineknowledge.h',record,tokens)}
        if symbol.startswith('KNOW_'):
            (limits if symbol.endswith('_MAX') else knowledge).append(entry)
        else: abilities.append(entry)
    return knowledge,limits,abilities


def build(archive, help_raw):
    entries=read_archive(archive)
    for name in ('abilitytable.inc','defineknowledge.h'):
        if name not in entries: raise ResourceError(f'missing {name}')
    archive_sha=hashlib.sha256(archive).hexdigest()
    help_sha=hashlib.sha256(help_raw).hexdigest()
    ability_rows=tokenize(entries['abilitytable.inc']['raw'])
    definition_rows=tokenize(entries['defineknowledge.h']['raw'])
    knowledge,limits,abilities=parse_definitions(definition_rows,archive_sha,
                                                  entries['defineknowledge.h'])
    ids=[entry['id'] for entry in knowledge]
    if ids!=list(range(21)) or not any(x['symbol']=='KNOW_MAX' and x['id']==21 for x in limits):
        raise ResourceError('unexpected active knowledge IDs')
    experience=table(ability_rows,'experienceTable',2,archive_sha,entries['abilitytable.inc'])
    weights=table(ability_rows,'abilityTable',4,archive_sha,entries['abilitytable.inc'])
    if len(weights)!=21 or len(experience)<101 or experience[0]['values']!=[0,0]:
        raise ResourceError('unexpected knowledge table shape')
    return {'schema_version':1,'archive_source':'runtime/Arcane.res',
            'archive_sha256':archive_sha,'help_source':'runtime/client/help.inc',
            'help_sha256':help_sha,'knowledge_ids':knowledge,'limits':limits,
            'ability_symbols':abilities,'experience_table':experience,
            'ability_table_rows':weights,
            'ability_table_mapping':'positional_order_matches_KNOW_0..20; interpretation unverified',
            'help_requirements':help_requirements(help_raw,help_sha)}


def main():
    result=build(SOURCE.read_bytes(),HELP.read_bytes())
    OUTPUT.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'{OUTPUT}: {len(result["knowledge_ids"])} knowledge IDs, '
          f'{len(result["experience_table"])} XP rows, '
          f'{len(result["ability_symbols"])} ability symbols, '
          f'{len(result["help_requirements"])} help requirements')


if __name__=='__main__': main()
