"""Read-only, allowlisted Arcane.res evidence extractor. Never executes scripts."""
from _bootstrap import ROOT
import argparse
import hashlib
import json
import re
import struct
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SOURCE=ROOT/'runtime/Arcane.res'
OUTPUT=ROOT/'arcane/data/original-catalog.json'
ALLOWLIST=frozenset({'arcane.brj','definearcane.h','definequest.h','property.inc'})
KEYS=('CI_RUILLA','CI_FOWL','CI_RAT','II_FOOD_CHICKENMEAT',
      'II_POT_LOWHEALINGPOTION','II_GOLD','II_WORLD_MAP','AII_WORLD_MAP')


class ResourceError(ValueError): pass


def read_archive(data):
    if len(data)<12: raise ResourceError('truncated archive header')
    count=struct.unpack_from('<H',data)[0]
    if not 1<=count<=256 or 12+8*count>len(data):
        raise ResourceError('invalid archive directory')
    entries={}; spans=[]
    for index in range(count):
        name_offset,name_length,flags=struct.unpack_from('<IHH',data,12+8*index)
        if not 1<=name_length<=128 or name_offset<12+8*count or name_offset+name_length+8>len(data):
            raise ResourceError('invalid archive name bounds')
        try: name=data[name_offset:name_offset+name_length].decode('ascii').lower()
        except UnicodeDecodeError as exc: raise ResourceError('invalid archive name') from exc
        if not re.fullmatch(r'[a-z0-9_.-]+',name) or name in entries:
            raise ResourceError('invalid or duplicate archive name')
        offset,length=struct.unpack_from('<II',data,name_offset+name_length)
        if length==0 or offset<12+8*count or offset+length>len(data):
            raise ResourceError('invalid archive payload bounds')
        spans.extend(((name_offset,name_offset+name_length+8),(offset,offset+length)))
        raw=bytes(byte^0xaa for byte in data[offset:offset+length])
        if name in ALLOWLIST:
            try: raw.decode('cp949')
            except UnicodeDecodeError as exc: raise ResourceError(f'invalid CP949 in {name}') from exc
        entries[name]={'index':index,'flags':flags,'payload_offset':offset,
                       'payload_length':length,'raw':raw}
    spans.sort()
    if any(right[0]<left[1] for left,right in zip(spans,spans[1:])):
        raise ResourceError('overlapping archive records')
    return entries


def tokenize(raw):
    """Yield per-line CP949 tokens with byte spans; strip C-style comments."""
    rows=[]; block=False; offset=0
    for line_number,line in enumerate(raw.splitlines(keepends=True),1):
        tokens=[]; i=0
        while i<len(line):
            if block:
                end=line.find(b'*/',i)
                if end<0: break
                i=end+2; block=False; continue
            if line[i:i+2]==b'//': break
            if line[i:i+2]==b'/*': block=True; i+=2; continue
            if line[i] in b' \t\r\n': i+=1; continue
            start=i
            if line[i]==34:
                i+=1; escaped=False
                closed=False
                while i<len(line):
                    if escaped: escaped=False
                    elif line[i]==92: escaped=True
                    elif line[i]==34: i+=1; closed=True; break
                    i+=1
                # The archive itself contains an incomplete RACE_UNDEAD label.
                # Preserve that row as unsupported data; selected definitions
                # still reject malformed tokens rather than guessing a value.
                value=line[start+1:i-1 if closed else i].decode('cp949').rstrip('\r\n')
                kind='string' if closed else 'unterminated_string'
            else:
                while i<len(line) and line[i] not in b' \t\r\n':
                    if line[i:i+2] in (b'//',b'/*'): break
                    i+=1
                if i==start: raise ResourceError('tokenizer made no progress')
                value=line[start:i].decode('cp949'); kind='word'
            tokens.append({'value':value,'kind':kind,'byte_start':offset+start,
                           'byte_end':offset+i,'line':line_number})
        rows.append(tokens); offset+=len(line)
    if block: raise ResourceError('unterminated block comment')
    return rows


def provenance(source_sha,entry,record,tokens):
    first,last=tokens[0],tokens[-1]
    return {'source_sha256':source_sha,'entry':entry,
            'line_start':first['line'],'line_end':last['line'],
            'byte_start':record['payload_offset']+first['byte_start'],
            'byte_end':record['payload_offset']+last['byte_end']}


def field(token):
    if token['value']=='=': return None
    if re.fullmatch(r'-?\d+',token['value']): return int(token['value'])
    return token['value']


def build_catalog(data):
    entries=read_archive(data); sha=hashlib.sha256(data).hexdigest()
    missing=ALLOWLIST-entries.keys()
    if missing: raise ResourceError(f'missing allowlisted entries: {sorted(missing)}')
    rows={name:tokenize(entries[name]['raw']) for name in ALLOWLIST}
    symbols={}; quests={}
    for name in ('definearcane.h','definequest.h'):
        for tokens in rows[name]:
            if not tokens or tokens[0]['value']!='#define':
                continue
            if len(tokens)!=3 or any(t['kind']!='word' for t in tokens): continue
            symbol=tokens[1]['value']; literal=tokens[2]['value']
            if not re.fullmatch(r'(?:0x[0-9a-fA-F]+|\d+)',literal): continue
            if symbol in symbols: raise ResourceError(f'duplicate symbol {symbol}')
            value=int(literal,0) if literal.startswith('0x') else int(literal)
            item={'symbol':symbol,'id':value,'confidence':'direct',
                  'provenance':provenance(sha,name,entries[name],tokens[:3])}
            symbols[symbol]=item
            if name=='definequest.h' and symbol.startswith('QUEST_'): quests[symbol]=item
    for symbol in KEYS:
        if symbol not in symbols: raise ResourceError(f'missing symbol {symbol}')
    birthplaces={}
    for tokens in rows['arcane.brj']:
        if len(tokens)>=4 and tokens[0]['value'].lower()=='birthplace':
            map_id=tokens[1]['value'].upper()
            if map_id in birthplaces or not re.fullmatch(r'[A-Z][A-Z0-9]{1,2}',map_id):
                raise ResourceError('duplicate or invalid birthplace')
            if not all(re.fullmatch(r'\d+',t['value']) for t in tokens[2:4]):
                raise ResourceError('invalid birthplace coordinates')
            birthplaces[map_id]={'map':map_id,'x':int(tokens[2]['value']),
                                 'y':int(tokens[3]['value']),'z':None,
                                 'confidence':'direct_xy_only',
                                 'provenance':provenance(sha,'arcane.brj',entries['arcane.brj'],tokens[:4])}
    properties={}
    for tokens in rows['property.inc']:
        if not tokens or tokens[0]['value'] not in KEYS: continue
        symbol=tokens[0]['value']
        if len(tokens)<3: raise ResourceError(f'malformed selected property: {symbol}')
        if any(token['kind']=='unterminated_string' for token in tokens):
            raise ResourceError(f'malformed selected property: {symbol}')
        if symbol in properties: raise ResourceError(f'duplicate property {symbol}')
        numeric_id=symbols[symbol]['id']
        if symbol.startswith('II_'):
            if len(tokens)!=79: raise ResourceError(f'unexpected item property shape: {symbol}')
            indices={'name':1,'max_stack':3,'price':23,'effect_target':32,
                     'effect_value':34,'item_kind':47,'use_mode':53,
                     'object_type':60,'appearance':61}
        else:
            if len(tokens)!=65: raise ResourceError(f'unexpected creature property shape: {symbol}')
            indices={'name':1,'drop_item':26,'party_side':36,'appearance':47,
                     'display_name':64}
        fields={key:field(tokens[index]) for key,index in indices.items()}
        field_sources={key:provenance(sha,'property.inc',entries['property.inc'],[tokens[index]])
                       for key,index in indices.items()}
        properties[symbol]={'symbol':symbol,'id':numeric_id,'fields':fields,
                            'field_provenance':field_sources,
                            'confidence':'direct_selected_columns',
                            'unparsed_columns':'unknown',
                            'provenance':provenance(sha,'property.inc',entries['property.inc'],tokens)}
    for symbol in KEYS:
        if symbol.startswith(('II_','CI_')) and symbol not in properties:
            raise ResourceError(f'missing selected property: {symbol}')
    return {'schema_version':1,'source':'runtime/Arcane.res','source_sha256':sha,
            'entry_count':len(entries),'entries':[
                {'name':name,'index':record['index'],'flags':record['flags'],
                 'payload_offset':record['payload_offset'],'payload_length':record['payload_length']}
                for name,record in sorted(entries.items(),key=lambda pair:pair[1]['index'])],
            'symbols':symbols,'birthplaces':birthplaces,'quests':quests,'properties':properties}


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,default=SOURCE)
    parser.add_argument('--output',type=Path,default=OUTPUT)
    args=parser.parse_args()
    result=build_catalog(args.source.read_bytes())
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f"{args.output}: {result['entry_count']} entries, {len(result['symbols'])} symbols, "
          f"{len(result['birthplaces'])} birthplaces, {len(result['quests'])} quests")


if __name__=='__main__': main()
