"""Recovered Arcane mode-3 character and world packets. See protocol-notes.md."""
import json
import struct
from pathlib import Path
from arcane.arcane_protocol import ArchiveReader, ProtocolError, cstring, frame
from arcane.skill_rules import CAT_ABILITY

DATA = Path(__file__).resolve().parent / 'data'
SCHEMA = json.loads((DATA / 'player-mode3-schema.json').read_text())
NPC_SCHEMA = json.loads((DATA / 'npc-mode3-schema.json').read_text())
ITEMS = json.loads((DATA / 'starter-items.json').read_text())
STATS = json.loads((DATA / 'stat-table.json').read_text())
WORLD_MAP_ITEM = 803  # Original Arcane.res: II_WORLD_MAP, AI AII_WORLD_MAP (19).
CHICKEN_MEAT_ITEM = 135  # Original resource: II_FOOD_CHICKENMEAT, Max 1.
BUCKLER_ITEM = 113  # Original II_SLD_BUCKLER, EQP_SHIELD slot 17.
DAGGER_ITEM = 50  # Original dagger, EQP_WEAPON slot 16.
USE_ITEM_ACTION = 4
UNASSIGNED_ID = 0x7fffffff
NATIVE_MENU_KEYS = frozenset(('임무 수락','임무 납품','버클러 보상','대거 보상','모험 안내',
                              '포션 거래 안내','포션 구입','재료 판매 안내','닭고기 판매','잡화상 안내'))
NATIVE_EXIT_SOURCE = 'void main(){Exit();}'


def finish(reader):
    if reader.position != len(reader.data):
        raise ProtocolError('unexpected trailing archive data')


def parse_creation(payload):
    r = ArchiveReader(payload)
    if r.read(4) != struct.pack('<I', 0x21a) or r.read(1) != b'\0':
        raise ProtocolError('unsupported creation format')
    slot = r.read(1)[0]
    r.cstring()
    r.read(4)
    try:
        name = r.cstring().decode('cp949')
    except UnicodeDecodeError as exc:
        raise ProtocolError('invalid character name encoding') from exc
    appearance = list(r.read(13))
    finish(r)
    return slot, name, appearance


def player_fields(character, npc=False):
    a = character['appearance']
    creature = character.get('creature', 220 + a[4])
    # Original direction-zero death endpoints, compared with native full/live
    # readers and frame refresh (D-A-117). Match the Rust presentation contract.
    dead = npc and character['hp'] == 0
    corpse_frame = {150:9, 161:13, 162:9, 181:13, 201:5, 205:5, 209:6}.get(creature,0)
    values = {0x20: creature, 0x22:170 if dead else 30, 0x24:corpse_frame if dead else 0,
              0x4:character['x'], 0x8:character['y'], 0xc:character['z'],
              0x48:character['object_id'], 0x66:character['hp'], 0x6a:0,
              0x3d0d:int(npc), 0x3fa0:character['battle_mode'],
              0x4018:a[4], 0x4019:a[10], 0x401a:a[7],
              0x4548:a[8], 0x4549:a[9], 0x44fc:100, 0x4500:character.get('mp',100),
              0x4534:100, 0x45a0:creature,
              0x4554:0xffff, 0x4558:0xffff, 0x455c:0xffff}
    points=character.get('base_points')
    if points is None: points=[STATS[stat][1] for stat in a[:4]]
    for offset, point in zip((0x4524,0x4528,0x452c,0x4530),points):
        values[offset] = struct.unpack('<I',struct.pack('<f',float(point)))[0]
    # Minimum first-level skills, matching original reader fallback at 0x4740fc.
    knowledge=character.get('knowledge_xp',[STATS[1][0]]*21)
    if len(knowledge)!=21: raise ProtocolError('invalid knowledge progress')
    for index,offset in enumerate(range(0x4674,0x46c8,4)):
        values[offset] = knowledge[index]
    return values, {0x98:character['name'],0x9c:character['map']}


def equipment_item_body(item, preview=False):
    """Mode-3 CItem body from the original writer's per-definition field order."""
    definition=ITEMS.get(str(item['definition_id']))
    if definition is None or item['quantity']!=1 or not 0<=item['color']<=255:
        raise ProtocolError('unsupported appearance item')
    values={0x48:UNASSIGNED_ID if preview else item['wire_id'],
            0x22:item['definition_id'],0x9c:item['quantity'],0x9e:item['color']}
    if item['definition_id'] in (BUCKLER_ITEM,DAGGER_ITEM):
        # The real event-21 CItem initializer leaves these two WORDs at -1.
        values[0xa6]=values[0xa8]=0xffff
    if item['definition_id']==DAGGER_ITEM:
        values[0xa4]=1
        values[0xa0]=0xffff
    return b''.join(cstring('') if field['string'] else
                    values.get(field['offset'],0).to_bytes(field['size'],'little')
                    for field in definition['fields'])


def starter_equipment(character, preview=False):
    a=character['appearance']
    if 'items' in character:
        selected=[row for row in character['items'] if row['container']==1]
    else:
        selected=[dict(definition_id=item,color=color,quantity=1,
                       wire_id=2000000+character['id']*32+index,
                       slot=ITEMS[str(item)]['slot'])
                  for index,(item,color) in enumerate(((105,a[11]),(106,a[12]),
                                                      (108,0),(614+a[5],a[6])))]
    slots={}
    for item in selected:
        definition=ITEMS.get(str(item['definition_id']))
        if definition is None or item['slot']!=definition['slot']:
            raise ProtocolError('invalid equipment slot')
        if item['slot'] in slots: raise ProtocolError('duplicate equipment slot')
        slots[item['slot']]=equipment_item_body(item,preview)
    return bytes([18])+b''.join(b'\x01'+slots[i] if i in slots else b'\0' for i in range(18))


def map_item_id(character):
    # Equipment occupies offsets 0..3. The utility map is always granted at 4.
    return 2000000+character['id']*32+4


def map_inventory(character, container=0):
    """Original 42-slot bag or 21-slot quick-use container.

    Capacity is also the client's source-container discriminator (0x44984b).
    0x46e800: BYTE slots, BYTE occupied; 0x46da20: mode-3 item body.
    """
    count={0:42,2:21}[container]
    rows=character.get('items')
    if rows is None:
        location=character.get('map_container',0); slot=character.get('map_slot',0)
        if location not in (0,2) or not 0<=slot<(42 if location==0 else 21):
            raise ProtocolError('invalid saved map location')
        rows=[dict(wire_id=map_item_id(character),definition_id=WORLD_MAP_ITEM,
                   quantity=1,container=location,slot=slot)]
    placed={}
    for row in rows:
        if row['container']!=container: continue
        slot=row['slot']; definition=row['definition_id']; quantity=row['quantity']
        if (not 0<=slot<count or slot in placed or
                definition not in (WORLD_MAP_ITEM,191,CHICKEN_MEAT_ITEM,BUCKLER_ITEM,DAGGER_ITEM) or
                not 1<=quantity<=(5 if definition==191 else 1) or
                definition in (BUCKLER_ITEM,DAGGER_ITEM) and container!=0):
            raise ProtocolError('invalid saved inventory item')
        if definition in (BUCKLER_ITEM,DAGGER_ITEM):
            placed[slot]=equipment_item_body(row)
        elif definition==CHICKEN_MEAT_ITEM:
            # The original CItem initializer sets +0xa0 to 0xffff. Keep the
            # live event-21 object and a later full entry byte-identical.
            placed[slot]=struct.pack('<IHHBIBHI',row['wire_id'],definition,quantity,
                                     0,0,0,0xffff,0)
        else:
            placed[slot]=struct.pack('<IHHBIBI',row['wire_id'],definition,quantity,0,0,0,0)
    return bytes([count])+b''.join(b'\x01'+placed[i] if i in placed else b'\0'
                                   for i in range(count))


def serialize_player(character, preview=False):
    npc=character.get('npc',False)
    values, strings = player_fields(character,npc)
    # Selection previews are destroyed AFTER world registration (0x49ae60).
    # Their destructor removes IDs globally, even if the preview was never
    # registered. Using live IDs here silently unregisters the real player/bag.
    if preview:
        values[0x48]=UNASSIGNED_ID
    chunks=[]
    for field in NPC_SCHEMA if npc else SCHEMA:
        offset=field['offset']
        if offset==0x40cc and not npc:
            chunks.append(b'\0' if preview else map_inventory(character))
        elif offset==0x429c and not npc:
            chunks.append(b'\0' if preview else map_inventory(character,2))
        elif offset==0x41b4:
            chunks.append(starter_equipment(character,preview))
        elif offset==0x49d0 and not npc:
            effects=[] if preview else character.get('active_effects',[])
            if len(effects)>1 or any(effect['ability_id']!=CAT_ABILITY or
                                     effect['state']!='ACTIVE' for effect in effects):
                raise ProtocolError('unsupported full actor effect')
            chunks.append(struct.pack('<I',len(effects))+b''.join(
                struct.pack('<II',effect['ability_id'],0) for effect in effects))
        elif field['string']:
            chunks.append(cstring(strings.get(offset,'')))
        else:
            chunks.append(values.get(offset,0).to_bytes(field['size'],'little'))
    return b''.join(chunks)


def character_list(characters):
    slots={c['slot']:c for c in characters}
    p=bytearray(struct.pack('<IH',0x1201,5)+b'\x01'*5)
    for slot in range(5):
        c=slots.get(slot)
        p.extend(struct.pack('<I',bool(c)))
        if c:
            p.extend(b'\0'+cstring('')+serialize_player(c,preview=True))
    return frame(b'#',bytes(p)+b'\0')


def event(object_id, kind, payload=b''):
    return struct.pack('<IB',object_id,kind)+payload


def live_item_add(player_id,item):
    """Original event 0x21: new bag item with no source to decrement."""
    definition=item['definition_id']
    if (definition not in (CHICKEN_MEAT_ITEM,191,BUCKLER_ITEM,DAGGER_ITEM) or item['container']!=0 or
            not 1<=item['quantity']<=(5 if definition==191 else 1)):
        raise ProtocolError('unsupported live item grant')
    return event(player_id,0x21,struct.pack('<6I',UNASSIGNED_ID,item['wire_id'],
                 item['definition_id'],item['quantity'],player_id,item['color']))


def batch(player_id, events, entering=False):
    return frame(b'#',struct.pack('<IIH',0x1204 if entering else 0x1203,player_id,len(events))+b''.join(events))


def serialize_live_creature(character):
    """Mode-4 CMover used by 1203, restricted to the two recovered animals.

    Initial 1204 population uses mode 3; the outer 1203 dispatcher sets mode 4
    at 0x436606. These layouts are not interchangeable (0x472710).
    """
    if not character.get('npc') or character.get('creature') not in (205,209):
        raise ProtocolError('unsupported live creature')
    values,strings=player_fields(character,True)
    layout=((0x20,2),(0x22,2),(0x24,1),(4,2),(8,2),(12,2),(0x48,4),
            (0x6a,1),(0x66,2),(0x9c,0),(0x98,0),(0x4018,1),(0x4019,1),
            (0x3d0d,1),(0x3fa0,1),(0x3f78,1),(0x66,2),(0x4530,4),
            (0x49e8,1),(0x45a0,2),(0x4534,2),(0x3ffd,1),(0x4a14,4),
            (0x4a10,1),(0x3ffc,1),(0x49a8,4),(0x48c8,1),(0x48c9,1),(0x49d0,4))
    return b''.join(cstring(strings[offset]) if size==0 else
                    values.get(offset,0).to_bytes(size,'little') for offset,size in layout)


def spawn(character, live=False):
    # Object factory class 6, subtype 0; trailing 0 is idle motion (0x472280).
    body=serialize_live_creature(character) if live else serialize_player(character)
    return event(character['object_id'],2,b'\x06\0'+body+b'\0')


def position(character):
    return event(character['object_id'],7,struct.pack('<HHHB',character['x'],character['y'],character['z'],character['battle_mode']))


def message(player_id,text):
    return batch(player_id,[event(player_id,0x3c,cstring(text))])


def native_script_body(key,source):
    """Original event 2b: CString key, DWORD NUL-inclusive length, BYTE3, body."""
    if key not in NATIVE_MENU_KEYS|{'#init','#close','닫기'}:
        raise ProtocolError('unsupported native menu key')
    key_bytes=key.encode('cp949')
    body=source.encode('cp949')+b'\0'
    if not 0<len(key_bytes)<=64 or not 0<len(body)<=1024 or b'\0' in body[:-1]:
        raise ProtocolError('native menu source exceeds fixed bounds')
    return cstring(key)+struct.pack('<I',len(body))+b'\x03'+body


def native_menu_open(player_id,npc_id,action_key):
    if action_key not in NATIVE_MENU_KEYS:
        raise ProtocolError('unsupported native menu action')
    keys=('#init','#close',action_key,'닫기')
    listing=struct.pack('<H',len(keys))+b''.join(cstring(key) for key in keys)
    init='void main(){AddKey("'+action_key+'");AddKey("닫기");}'
    return batch(player_id,[event(npc_id,0x2a,listing),
                            event(npc_id,0x2b,native_script_body('#init',init)),
                            event(npc_id,0x61)])


def native_menu_body(player_id,npc_id,key,token=None,notice=None,source=None):
    if source is not None:
        if token is not None or (key,source) not in (
                ('포션 구입','void main(){DoBuy();}'),('닭고기 판매','void main(){DoSell();}')):
            raise ProtocolError('unsupported native shop body')
    elif token is None:
        source=NATIVE_EXIT_SOURCE
    else:
        if (not isinstance(token,tuple) or len(token)!=2 or
                any(type(value) is not int or not 1<=value<=0x7fffffff for value in token)):
            raise ProtocolError('invalid native intent token')
        source=f'void main(){{SetEvent({token[0]},{token[1]});Exit();}}'
    events=[event(npc_id,0x2b,native_script_body(key,source))]
    if notice is not None:
        events.append(event(player_id,0x3c,cstring(notice)))
    events.append(event(npc_id,0x61))
    return batch(player_id,events)


def native_menu_close(player_id,npc_id):
    return batch(player_id,[event(npc_id,0x2b,native_script_body('#close',NATIVE_EXIT_SOURCE)),
                            event(npc_id,0x61)])


def native_menu_release(player_id,npc_id,notice=None):
    events=[]
    if notice is not None:
        events.append(event(player_id,0x3c,cstring(notice)))
    events.append(event(npc_id,0x61))
    return batch(player_id,events)


def open_map(player_id):
    """Original 0x3e event opens/reuses WndWorldMap; it has no payload."""
    return batch(player_id,[event(player_id,0x3e)])


def map_change(character, direction=0):
    """0x44d170: load .fld and clear old objects before the next entry batch."""
    if direction not in range(4):
        raise ProtocolError('invalid entry direction')
    return frame(b'#', struct.pack('<IB',0x21f,0)+cstring(character['map'])
                 +struct.pack('<BiiiI',direction,character['x'],character['y'],character['z'],0))


def parse_position(payload, extent=(8160,8160)):
    if len(payload)!=12 or payload[4]!=0:
        raise ProtocolError('invalid position packet')
    x,y,z,battle_mode=struct.unpack_from('<HHHB',payload,5)
    if x>=extent[0] or y>=extent[1] or z>8192 or battle_mode>31:
        raise ProtocolError('position outside local field')
    return x,y,z,battle_mode


def parse_action(payload, extent=(8160,8160)):
    """0x231 -> event 0x14. Validate every variable length before forwarding.

    Original serializers 0x451a90 and 0x451ec0 share this exact body.
    Action arguments at 0x4b4240 use typed ID, coordinate, or short values.
    """
    r=ArchiveReader(payload[4:])
    x,y=struct.unpack('<HH',r.read(4)); motion_mode=r.read(1)[0]
    if r.read(1)!=b'\x19': raise ProtocolError('invalid action sentinel')
    action=r.read(1)[0]
    if r.read(1)!=b'O': raise ProtocolError('invalid action format')
    args=[]
    if action!=9:
        count=r.read(1)[0]
        if count>5: raise ProtocolError('too many action arguments')
        for _ in range(count):
            kind=r.read(1)[0]
            if r.read(1)!=b'Y': raise ProtocolError('invalid argument sentinel')
            if kind==5: value=struct.unpack('<I',r.read(4))[0]
            elif kind==6: value=struct.unpack('<HH',r.read(4))
            elif kind==7: value=struct.unpack('<H',r.read(2))[0]
            elif kind in (0,255): value=None
            else: raise ProtocolError('unsupported action argument')
            args.append((kind,value))
    if r.read(1)!=b'\x19': raise ProtocolError('invalid path sentinel')
    count=r.read(1)[0]
    if count>50: raise ProtocolError('path too long')
    if r.read(1)!=b'\x19': raise ProtocolError('invalid path sentinel')
    path=[struct.unpack('<HH',r.read(4)) for _ in range(count)]
    finish(r)
    coordinates=[(x,y)]+path+[value for kind,value in args if kind==6]
    if action>32 or motion_mode>31 or any(px>=extent[0] or py>=extent[1] for px,py in coordinates):
        raise ProtocolError('invalid local action')
    return dict(x=x,y=y,motion_mode=motion_mode,kind=action,args=args,path=path,body=payload[4:])


def health(object_id,hp):
    return event(object_id,0x19,struct.pack('<Bh',0x23,hp))


def combat_hit(target,attacker_id,prior_hp,damage,react=True):
    """Original4526d0/4486b0: prior HP is assigned, then damage is subtracted."""
    return event(target['object_id'],0x0b,struct.pack('<I5HBHB',attacker_id,
        target['x'],target['y'],target['z'],prior_hp,min(damage,prior_hp),0,0,int(react)))


def combat_death(target,killer_id):
    return event(target['object_id'],0x0c,struct.pack('<3HIB',target['x'],
        target['y'],target['z'],killer_id,0))


def creature_attack(actor,target_id):
    """Original451ec0 no-path attack1; never replay an owning player's action."""
    if not actor.get('npc') or actor.get('creature') not in (205,209):
        raise ProtocolError('unsupported remote attack actor')
    body=struct.pack('<HHB',actor['x'],actor['y'],0)+b'\x19\x01O\x01\x05Y'
    return event(actor['object_id'],0x14,body+struct.pack('<I',target_id)+b'\x19\0\x19')


def mana(object_id,mp):
    return event(object_id,0x19,struct.pack('<Bh',0x24,mp))


def movement_speed_delta(object_id,delta):
    """Original 455ea0 / event1a: signed additive movement modifier (62).

    483400 adds this modifier to creature+ac (3 walking, 6 running for
    players 220/221), then retains the original carrying-weight limits.
    """
    if type(delta) is not int or not -18<=delta<=18:
        raise ProtocolError('invalid local movement speed delta')
    return event(object_id,0x1a,struct.pack('<Bhh',0x3e,delta,0))


def soul_experience(object_id,xp):
    return event(object_id,0x59,struct.pack('<BI',14,xp))


def sword_experience(object_id,xp):
    return event(object_id,0x59,struct.pack('<BI',18,xp))


def cat_effect(object_id,kind):
    if kind not in (0x1c,0x1d): raise ProtocolError('invalid cat effect event')
    return event(object_id,kind,struct.pack('<II',CAT_ABILITY,object_id))
