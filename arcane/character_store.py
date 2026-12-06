"""Transactional, versioned saves for the local Arcane account."""
import json
import math
import secrets
import sqlite3
from contextlib import closing
from contextlib import contextmanager
from pathlib import Path
from arcane.skill_rules import (CAT_ABILITY, SOUL_ID, EXPERIENCE, initial_points,
                         stat_levels, maximum_mp, soul_cap, level_for_experience,
                         grow_soul_once, SWORD_ID, sword_cap, advance_sword, grow_sword_once)

ROOT = Path(__file__).resolve().parents[1]
ITEM_ID_START=100_000_000
ITEM_ID_LIMIT=2_147_483_646
POTION_ID=191
MAP_ID=803
GRANT_KEY='starter_potions_v1'
MEAT_ID=135
BUCKLER_ID=113
BUCKLER_GRANT_KEY='local_quest_buckler_v1'
DAGGER_ID=50
DAGGER_GRANT_KEY='local_quest_dagger_v1'
LOCAL_EQUIPMENT={BUCKLER_ID:(17,BUCKLER_GRANT_KEY),DAGGER_ID:(16,DAGGER_GRANT_KEY)}
QUEST_KEY='local_chickenmeat_v1'
QUEST_REWARD=750
GOLD_LIMIT=2_147_483_647
PRICE_POLICY=2
POTION_BUY_UNIT=25
POTION_SELL_UNIT=10
MEAT_SELL_UNIT=8  # Only the supported quantity-one food stack.
LEGACY_NPC_CONFIG=(
    ('K07/instructor','K07',61,4176,3696,0,'수련 조교'),
    ('K07/pharmacist','K07',71,4240,3696,0,'켈리'),
    ('K07/food','K07',71,4208,3664,0,'올가'),
)
# Preserved named coordinates, adopted as provisional local placement. The
# original full CMover layout and dynamic long-distance access remain unknown.
NPC_CONFIG=(
    LEGACY_NPC_CONFIG[0],
    ('K07/pharmacist','K07',49,2683,4701,0,'켈리'),
    ('K07/food','K07',71,2956,1426,0,'올가'),
    ('K07/general_store','K07',61,2683,4317,0,'제임스'),
    ('L12/jamie','L12',63,3440,1872,0,'제이미'),
)
NPC_REVISIONS={row[0]:(1 if row[0] in ('K07/instructor','L12/jamie') else 2) for row in NPC_CONFIG}
POTION_MERCHANTS=frozenset(('K07/pharmacist','L12/jamie'))
ENCOUNTER_CONFIG=(
    ('K07/fowl/01','K07',205,4304,3696,0,40),
    ('K07/fowl/02','K07',205,4208,3792,0,40),
    ('K07/rat/01','K07',209,4304,3792,0,32),
    # local_munt_hunt_v1: bounded terrain/static proxy, not original spawns.
    ('L12/fowl/01','L12',205,4752,3136,0,40),
    ('L12/rat/01','L12',209,4496,3136,0,32),
)
STARTER_DEFINITIONS=json.loads((ROOT/'arcane/data/starter-items.json').read_text(encoding='utf-8'))


class SaveError(ValueError):
    pass


class SaveLease:
    """Nonblocking process lease, held until the server's last handler exits."""
    def __init__(self,path):
        self.path=Path(path).resolve()
        self.file=None

    def __enter__(self):
        import os
        self.path.parent.mkdir(parents=True,exist_ok=True)
        handle=open(str(self.path)+'.lock','a+b')
        try:
            if handle.seek(0,2)==0:
                handle.write(b'\0');handle.flush()
            handle.seek(0)
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(handle.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise SaveError('이 저장 파일을 사용하는 로컬 서버가 이미 실행 중입니다.') from exc
        self.file=handle
        return self

    def __exit__(self,*args):
        if self.file is not None:
            self.file.close()
            self.file=None


class CharacterStore:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else ROOT / 'saves/arcane.sqlite3'
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            version = db.execute('PRAGMA user_version').fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6, 7):
                raise SaveError('지원하지 않는 저장 파일 버전입니다.')
            if version>=3:
                names={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                columns={row['name'] for row in db.execute('PRAGMA table_info(characters)')}
                if not {'characters','items','inventory_grants','item_allocator'}<=names or 'revision' not in columns:
                    raise SaveError('저장 파일의 아이템 스키마가 손상되었습니다.')
                if version>=4 and not {'encounters','kill_claims'}<=names:
                    raise SaveError('저장 파일의 전투 스키마가 손상되었습니다.')
                if version>=5 and (not {'npc_instances','quest_progress','trade_receipts'}<=names
                                   or 'gold' not in columns):
                    raise SaveError('저장 파일의 NPC·경제 스키마가 손상되었습니다.')
                if version>=6 and (not {'knowledge_progress','base_stat_progress','ability_effects'}<=names
                                   or 'mp' not in columns):
                    raise SaveError('저장 파일의 스킬 스키마가 손상되었습니다.')
                if version>=7 and 'corpses' not in names:
                    raise SaveError('저장 파일의 시체 스키마가 손상되었습니다.')
        if version in (1,2,3,4,5,6):
            archived=self.backup()
            with closing(sqlite3.connect(archived)) as check:
                if check.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                    raise SaveError('기존 저장 백업 검증에 실패했습니다.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS characters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                slot INTEGER NOT NULL UNIQUE CHECK(slot BETWEEN 0 AND 4),
                name TEXT NOT NULL UNIQUE COLLATE NOCASE,
                appearance TEXT NOT NULL,
                map TEXT NOT NULL DEFAULT 'K07',
                x INTEGER NOT NULL DEFAULT 4208, y INTEGER NOT NULL DEFAULT 3696,
                z INTEGER NOT NULL DEFAULT 0, battle_mode INTEGER NOT NULL DEFAULT 0,
                hp INTEGER NOT NULL, experience INTEGER NOT NULL DEFAULT 0,
                kills INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
                gold INTEGER NOT NULL DEFAULT 0 CHECK(gold>=0 AND gold<=2147483647))''')
            columns={row['name'] for row in db.execute('PRAGMA table_info(characters)')}
            if 'map_container' not in columns:
                db.execute('ALTER TABLE characters ADD COLUMN map_container INTEGER NOT NULL DEFAULT 0 CHECK(map_container IN (0,2))')
                db.execute('ALTER TABLE characters ADD COLUMN map_slot INTEGER NOT NULL DEFAULT 0 CHECK(map_slot BETWEEN 0 AND 20)')
            if 'revision' not in columns:
                db.execute('ALTER TABLE characters ADD COLUMN revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0)')
            if 'gold' not in columns:
                db.execute('ALTER TABLE characters ADD COLUMN gold INTEGER NOT NULL DEFAULT 0 CHECK(gold>=0 AND gold<=2147483647)')
            if 'mp' not in columns:
                db.execute("ALTER TABLE characters ADD COLUMN mp INTEGER NOT NULL DEFAULT 0 CHECK(typeof(mp)='integer' AND mp BETWEEN 0 AND 500)")
            db.execute('''CREATE TABLE IF NOT EXISTS items (
                wire_id INTEGER PRIMARY KEY CHECK(wire_id>0 AND wire_id<2147483647),
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                definition_id INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
                container INTEGER NOT NULL, slot INTEGER NOT NULL,
                color INTEGER NOT NULL DEFAULT 0 CHECK(color BETWEEN 0 AND 255),
                origin_key TEXT,
                CHECK((container=0 AND slot BETWEEN 0 AND 41) OR
                      (container=1 AND slot BETWEEN 0 AND 17) OR
                      (container=2 AND slot BETWEEN 0 AND 20)),
                UNIQUE(owner_id,container,slot), UNIQUE(owner_id,origin_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS inventory_grants (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                grant_key TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('pending','claimed')),
                PRIMARY KEY(owner_id,grant_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS item_allocator (
                singleton INTEGER PRIMARY KEY CHECK(singleton=1), next_item_id INTEGER NOT NULL)''')
            db.execute('INSERT OR IGNORE INTO item_allocator VALUES(1,?)',(ITEM_ID_START,))
            if version<3:
                for row in db.execute('SELECT * FROM characters ORDER BY id').fetchall():
                    self._seed_items(db,dict(row))
            db.execute('''CREATE TABLE IF NOT EXISTS encounters (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, map TEXT NOT NULL,
                definition_id INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
                z INTEGER NOT NULL, generation INTEGER NOT NULL CHECK(generation>=1),
                wire_id INTEGER NOT NULL UNIQUE CHECK(wire_id>=100000000 AND wire_id<2147483647),
                hp INTEGER NOT NULL, max_hp INTEGER NOT NULL CHECK(max_hp>0),
                state TEXT NOT NULL CHECK(state IN ('alive','cooldown')),
                respawn_due_epoch_ms INTEGER, revision INTEGER NOT NULL DEFAULT 0 CHECK(revision>=0),
                config_revision INTEGER NOT NULL DEFAULT 1,
                CHECK((state='alive' AND hp>0 AND hp<=max_hp AND respawn_due_epoch_ms IS NULL) OR
                      (state='cooldown' AND hp=0 AND respawn_due_epoch_ms IS NOT NULL)),
                PRIMARY KEY(owner_id,spawn_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS kill_claims (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, generation INTEGER NOT NULL,
                defeated_wire_id INTEGER NOT NULL, claimed_at_epoch_ms INTEGER NOT NULL,
                experience_delta INTEGER NOT NULL, drop_definition INTEGER,
                drop_quantity INTEGER NOT NULL, loot_state TEXT NOT NULL
                    CHECK(loot_state IN ('none','pending','materialized')),
                item_wire_id INTEGER,
                CHECK((loot_state='none' AND drop_definition IS NULL AND drop_quantity=0 AND item_wire_id IS NULL) OR
                      (loot_state='pending' AND drop_definition=135 AND drop_quantity=1 AND item_wire_id IS NULL) OR
                      (loot_state='materialized' AND drop_definition=135 AND drop_quantity=1 AND item_wire_id IS NOT NULL)),
                PRIMARY KEY(owner_id,spawn_key,generation))''')
            db.execute('''CREATE TABLE IF NOT EXISTS npc_instances (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                npc_key TEXT NOT NULL, map TEXT NOT NULL,
                x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL,
                definition_id INTEGER NOT NULL, display_name TEXT NOT NULL,
                wire_id INTEGER NOT NULL UNIQUE CHECK(wire_id>=100000000 AND wire_id<2147483647),
                config_revision INTEGER NOT NULL DEFAULT 1,
                PRIMARY KEY(owner_id,npc_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS quest_progress (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                quest_key TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('active','completed')),
                accepted_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                completed_at TEXT, reward_gold INTEGER NOT NULL DEFAULT 0,
                completion_receipt TEXT UNIQUE,
                PRIMARY KEY(owner_id,quest_key))''')
            db.execute('''CREATE TABLE IF NOT EXISTS trade_receipts (
                request_key TEXT PRIMARY KEY,
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                npc_key TEXT NOT NULL, verb TEXT NOT NULL CHECK(verb IN ('buy','sell')),
                definition_id INTEGER NOT NULL, quantity INTEGER NOT NULL CHECK(quantity>0),
                unit_price INTEGER NOT NULL CHECK(unit_price>=0), gold_delta INTEGER NOT NULL,
                stock_wire_id INTEGER, input_item_ids TEXT NOT NULL, output_item_ids TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)''')
            if version<5:
                actual={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                if not {'encounters','kill_claims','npc_instances','quest_progress','trade_receipts'}<=actual:
                    raise SaveError('v5 테이블을 만들지 못했습니다.')
            db.execute('''CREATE TABLE IF NOT EXISTS knowledge_progress (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                knowledge_id INTEGER NOT NULL CHECK(knowledge_id BETWEEN 0 AND 20),
                experience INTEGER NOT NULL CHECK(typeof(experience)='integer' AND experience>=0),
                PRIMARY KEY(owner_id,knowledge_id))''')
            db.execute('''CREATE TABLE IF NOT EXISTS base_stat_progress (
                owner_id INTEGER PRIMARY KEY REFERENCES characters(id),
                str_points INTEGER NOT NULL CHECK(typeof(str_points)='integer' AND str_points BETWEEN 0 AND 1200),
                dex_points INTEGER NOT NULL CHECK(typeof(dex_points)='integer' AND dex_points BETWEEN 0 AND 1200),
                int_points INTEGER NOT NULL CHECK(typeof(int_points)='integer' AND int_points BETWEEN 0 AND 1200),
                sta_points INTEGER NOT NULL CHECK(typeof(sta_points)='integer' AND sta_points BETWEEN 0 AND 1200))''')
            db.execute('''CREATE TABLE IF NOT EXISTS ability_effects (
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                ability_id INTEGER NOT NULL CHECK(ability_id=1270),
                generation INTEGER NOT NULL CHECK(generation>=1),
                state TEXT NOT NULL CHECK(state IN ('ACTIVE','EXPIRED')),
                cast_at_epoch_ms INTEGER NOT NULL,
                expires_at_epoch_ms INTEGER NOT NULL,
                last_seen_epoch_ms INTEGER NOT NULL,
                PRIMARY KEY(owner_id,ability_id))''')
            if version<6:
                for row in db.execute('SELECT id,appearance FROM characters ORDER BY id').fetchall():
                    self._seed_progress(db,row['id'],json.loads(row['appearance']))
                    self._progress(db,row['id'])
            db.execute('''CREATE TABLE IF NOT EXISTS corpses (
                wire_id INTEGER PRIMARY KEY CHECK(wire_id>=100000000 AND wire_id<2147483647),
                owner_id INTEGER NOT NULL REFERENCES characters(id),
                spawn_key TEXT NOT NULL, generation INTEGER NOT NULL,
                map TEXT NOT NULL, definition_id INTEGER NOT NULL CHECK(definition_id IN (205,209)),
                x INTEGER NOT NULL, y INTEGER NOT NULL, z INTEGER NOT NULL,
                loot_wire_id INTEGER UNIQUE CHECK(loot_wire_id>=100000000 AND loot_wire_id<2147483647),
                visible_until_epoch_ms INTEGER NOT NULL,
                UNIQUE(owner_id,spawn_key,generation),
                FOREIGN KEY(owner_id,spawn_key,generation)
                    REFERENCES kill_claims(owner_id,spawn_key,generation))''')
            if db.execute("SELECT type FROM sqlite_master WHERE name='corpses'").fetchone()[0]!='table':
                raise SaveError('시체 저장 테이블을 만들지 못했습니다.')
            if version<7: db.execute('PRAGMA user_version=7')

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def decode(row):
        if row is None:
            return None
        result = dict(row)
        result['appearance'] = json.loads(result['appearance'])
        result['object_id'] = 1000000 + result['id']
        return result

    @staticmethod
    def _seed_items(db,character):
        a=json.loads(character['appearance']) if isinstance(character['appearance'],str) else character['appearance']
        owner=character['id']; base=2_000_000+owner*32
        if base+4>=ITEM_ID_START or base+4>=ITEM_ID_LIMIT:
            raise SaveError('기존 아이템 ID가 신규 namespace와 겹칩니다.')
        for index,(definition,color) in enumerate(((105,a[11]),(106,a[12]),(108,0),(614+a[5],a[6]))):
            slot=STARTER_DEFINITIONS[str(definition)]['slot']
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?,?,?,?,?,?,?,?)',
                       (base+index,owner,definition,1,1,slot,color,f'equipment_{index}'))
        container,slot=character.get('map_container',0),character.get('map_slot',0)
        if container not in (0,2) or not 0<=slot<(42 if container==0 else 21):
            raise SaveError('기존 지도 위치가 올바르지 않습니다.')
        db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?,?,?,?,?,?,?,?)',
                   (base+4,owner,MAP_ID,1,container,slot,0,'permanent_map'))
        db.execute('INSERT INTO inventory_grants VALUES(?,?,?)',(owner,GRANT_KEY,'pending'))

    @staticmethod
    def _seed_progress(db,owner_id,appearance):
        if db.execute('SELECT 1 FROM base_stat_progress WHERE owner_id=?',(owner_id,)).fetchone():
            return
        points=initial_points(appearance)
        db.execute('''INSERT INTO base_stat_progress
            (owner_id,str_points,dex_points,int_points,sta_points) VALUES(?,?,?,?,?)''',
            (owner_id,*points))
        db.executemany('''INSERT INTO knowledge_progress(owner_id,knowledge_id,experience)
            VALUES(?,?,100)''',((owner_id,knowledge_id) for knowledge_id in range(21)))
        db.execute('UPDATE characters SET mp=? WHERE id=?',
                   (maximum_mp(points,appearance[10]),owner_id))

    @staticmethod
    def _progress(db,owner_id):
        row=db.execute('SELECT * FROM base_stat_progress WHERE owner_id=?',(owner_id,)).fetchone()
        knowledge=db.execute('''SELECT knowledge_id,experience FROM knowledge_progress
            WHERE owner_id=? ORDER BY knowledge_id''',(owner_id,)).fetchall()
        if row is None or len(knowledge)!=21 or [entry['knowledge_id'] for entry in knowledge]!=list(range(21)):
            raise SaveError('저장된 지식·기본 능력 정보가 올바르지 않습니다.')
        points=(row['str_points'],row['dex_points'],row['int_points'],row['sta_points'])
        try: levels=stat_levels(points)
        except ValueError as exc: raise SaveError('저장된 기본 능력 정보가 올바르지 않습니다.') from exc
        if any(type(entry['experience']) is not int for entry in knowledge):
            raise SaveError('저장된 지식 경험치가 올바르지 않습니다.')
        return points,levels,[entry['experience'] for entry in knowledge]

    @staticmethod
    def _items(db,owner):
        items=[dict(row) for row in db.execute('SELECT * FROM items WHERE owner_id=? ORDER BY container,slot',(owner,))]
        for item in items:
            definition=item['definition_id']; quantity=item['quantity']; container=item['container']
            if definition==MAP_ID:
                valid=quantity==1 and container in (0,2)
            elif definition==POTION_ID:
                valid=1<=quantity<=5 and container in (0,2)
            elif definition==MEAT_ID:
                valid=quantity==1 and container in (0,2)
            elif definition in LOCAL_EQUIPMENT:
                slot,grant=LOCAL_EQUIPMENT[definition]
                valid=(quantity==1 and item['color']==5 and
                       (container==0 or container==1 and item['slot']==slot) and
                       item['wire_id']>=ITEM_ID_START and item['origin_key']==grant)
            else:
                expected=STARTER_DEFINITIONS.get(str(definition),{}).get('slot')
                valid=container==1 and quantity==1 and item['slot']==expected
            if not valid:
                raise SaveError('저장된 아이템 정보가 올바르지 않습니다.')
        base=2_000_000+owner*32
        appearance=json.loads(db.execute('SELECT appearance FROM characters WHERE id=?',(owner,)).fetchone()[0])
        starters=((105,appearance[11]),(106,appearance[12]),(108,0),
                  (614+appearance[5],appearance[6]))
        by_id={item['wire_id']:item for item in items}
        for index,(definition,color) in enumerate(starters):
            item=by_id.get(base+index)
            if (item is None or item['definition_id']!=definition or item['color']!=color or
                    item['quantity']!=1 or item['container']!=1 or
                    item['slot']!=STARTER_DEFINITIONS[str(definition)]['slot']):
                raise SaveError('기본 장비 정보가 올바르지 않습니다.')
        local_equipment=[item for item in items if item['definition_id'] in LOCAL_EQUIPMENT]
        if any(sum(item['definition_id']==definition for item in local_equipment)>1
               for definition in LOCAL_EQUIPMENT):
            raise SaveError('로컬 보상 장비가 중복되었습니다.')
        # A later stat change does not eject an already equipped item. The
        # current STR gate applies when equipping and when using its local guard.
        expected_equipped=set(range(base,base+4))
        expected_equipped.update(item['wire_id'] for item in local_equipment if item['container']==1)
        starter_definitions={entry[0] for entry in starters}
        if (sum(item['definition_id']==MAP_ID for item in items)!=1 or
                not any(item['definition_id']==MAP_ID and item['wire_id']==base+4 for item in items) or
                {item['wire_id'] for item in items if item['container']==1}!=expected_equipped or
                any(item['definition_id'] in starter_definitions and
                    item['wire_id'] not in range(base,base+4) for item in items)):
            raise SaveError('기본 아이템 ID가 올바르지 않습니다.')
        return items

    def _decode_with_items(self,db,row):
        result=self.decode(row)
        if result is not None:
            result['items']=self._items(db,result['id'])
            # V3 item rows are authoritative. V2's map columns retain their
            # original 0..20 CHECK and are read only after migration.
            map_item=next(item for item in result['items'] if item['definition_id']==MAP_ID)
            result['map_container'],result['map_slot']=map_item['container'],map_item['slot']
            points,levels,knowledge=self._progress(db,result['id'])
            result['base_points']=points
            result['base_levels']=levels
            result['knowledge_xp']=knowledge
            result['max_mp']=maximum_mp(points,result['appearance'][10])
            if type(result['mp']) is not int or not 0<=result['mp']<=result['max_mp']:
                raise SaveError('저장된 MP가 현재 최대값을 벗어났습니다.')
            result['active_effects']=[dict(effect) for effect in db.execute('''SELECT * FROM ability_effects
                WHERE owner_id=? AND state='ACTIVE' ORDER BY ability_id''',(result['id'],))]
        return result

    def list(self):
        with self.connect() as db:
            return [self._decode_with_items(db,row) for row in db.execute('SELECT * FROM characters ORDER BY slot')]

    def get(self, slot):
        with self.connect() as db:
            return self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE slot=?', (slot,)).fetchone())

    def create(self, slot, name, appearance):
        if (not 0 <= slot < 5 or len(appearance) != 13
                or any(not isinstance(n, int) or not 0 <= n <= 255 for n in appearance)):
            raise SaveError('캐릭터 생성 정보가 올바르지 않습니다.')
        try:
            encoded_name = name.encode('cp949')
        except UnicodeEncodeError as exc:
            raise SaveError('이름에 게임에서 지원하지 않는 문자가 있습니다.') from exc
        if not name or len(encoded_name) > 20 or any(not c.isalnum() for c in name):
            raise SaveError('이름은 한글, 영문, 숫자로 20바이트 이내로 입력하세요.')
        if any(not 1 <= n <= 99 for n in appearance[:4]) or appearance[4] not in (0, 1):
            raise SaveError('능력치 또는 성별 값이 올바르지 않습니다.')
        initial_hp=max(30,stat_levels(initial_points(appearance))[3]*4)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            existing = db.execute('SELECT * FROM characters WHERE slot=?', (slot,)).fetchone()
            if existing:
                current = self._decode_with_items(db,existing)
                if current['name'] == name and current['appearance'] == list(appearance):
                    return current  # Retried creation never overwrites progress.
                raise SaveError('이미 저장된 캐릭터가 있는 슬롯입니다.')
            try:
                db.execute('INSERT INTO characters(slot,name,appearance,hp) VALUES(?,?,?,?)',
                           (slot, name, json.dumps(list(appearance)), initial_hp))
            except sqlite3.IntegrityError as exc:
                raise SaveError('이미 사용 중인 캐릭터 이름입니다.') from exc
            row=db.execute('SELECT * FROM characters WHERE slot=?',(slot,)).fetchone()
            self._seed_items(db,dict(row))
            self._seed_progress(db,row['id'],list(appearance))
        return self.get(slot)

    def save(self, character):
        with self.connect() as db:
            cursor=db.execute('''UPDATE characters SET map=?,x=?,y=?,z=?,battle_mode=?,hp=?,experience=?,kills=?,
                          updated_at=CURRENT_TIMESTAMP, revision=revision+1 WHERE id=? AND revision=?''',
                       tuple(character[k] for k in ('map','x','y','z','battle_mode','hp','experience','kills'))
                       +(character['id'],character['revision']))
            if cursor.rowcount!=1: raise SaveError('저장 상태가 변경되었습니다. 다시 접속하세요.')
        committed=self.get(character['slot'])
        character.update(committed)
        return committed

    @staticmethod
    def _effect_expiry_locked(db,owner_id,now_ms,force=False):
        effect=db.execute('''SELECT * FROM ability_effects WHERE owner_id=? AND ability_id=?''',
                          (owner_id,CAT_ABILITY)).fetchone()
        if effect is None or effect['state']!='ACTIVE': return None
        expired=(force or now_ms>=effect['expires_at_epoch_ms'] or
                 now_ms<effect['cast_at_epoch_ms'] or now_ms<effect['last_seen_epoch_ms'])
        if expired:
            db.execute('''UPDATE ability_effects SET state='EXPIRED' WHERE owner_id=?
                AND ability_id=? AND generation=? AND state='ACTIVE' ''',
                (owner_id,CAT_ABILITY,effect['generation']))
            return effect['generation']
        if now_ms>effect['last_seen_epoch_ms']:
            db.execute('''UPDATE ability_effects SET last_seen_epoch_ms=?
                WHERE owner_id=? AND ability_id=? AND generation=? AND state='ACTIVE' ''',
                (now_ms,owner_id,CAT_ABILITY,effect['generation']))
        return None

    def expire_cat(self,owner_id,revision,now_ms,force=False):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_revision(db,owner_id,revision)
            generation=self._effect_expiry_locked(db,owner_id,now_ms,force)
            if generation is not None:
                db.execute('''UPDATE characters SET revision=revision+1,
                    updated_at=CURRENT_TIMESTAMP WHERE id=?''',(owner_id,))
            updated=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',
                                                          (owner_id,)).fetchone())
        return updated,generation

    def cast_cat(self,owner_id,revision,now_ms):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            race=json.loads(owner['appearance'])[10]
            try: cap=soul_cap(race)
            except ValueError as exc: raise SaveError('이 부족은 고양이의 영혼을 사용할 수 없습니다.') from exc
            points,levels,knowledge=self._progress(db,owner_id)
            old_xp=knowledge[SOUL_ID]
            if level_for_experience(old_xp,cap)<1:
                raise SaveError('영혼 지식 수준이 부족합니다.')
            if owner['mp']<15:
                raise SaveError('MP가 부족합니다. 현재 최대 MP가 15 미만이면 스킬을 사용할 수 없습니다.')
            effect=db.execute('''SELECT * FROM ability_effects WHERE owner_id=? AND ability_id=?''',
                              (owner_id,CAT_ABILITY)).fetchone()
            if effect is not None and effect['state']=='ACTIVE':
                raise SaveError('고양이의 영혼 효과가 활성 중이거나 만료 정리 중입니다.')
            if effect is not None and now_ms<effect['last_seen_epoch_ms']:
                raise SaveError('시계가 이전 효과 기록보다 뒤로 이동했습니다. 시간을 확인하세요.')
            generation=1 if effect is None else effect['generation']+1
            if generation>=2147483647: raise SaveError('효과 세대 한도에 도달했습니다.')
            new_xp=min(EXPERIENCE[cap],old_xp+10)
            new_points=(grow_soul_once(points) if
                        level_for_experience(new_xp,cap)>level_for_experience(old_xp,cap)
                        else points)
            db.execute('''UPDATE knowledge_progress SET experience=?
                WHERE owner_id=? AND knowledge_id=?''',(new_xp,owner_id,SOUL_ID))
            if new_points!=points:
                db.execute('''UPDATE base_stat_progress SET str_points=?,dex_points=?,
                    int_points=?,sta_points=? WHERE owner_id=?''',(*new_points,owner_id))
            max_mp=maximum_mp(new_points,race)
            max_hp=max(30,stat_levels(new_points)[3]*4)
            final_mp=min(max_mp,owner['mp']-15)
            final_hp=min(max_hp,owner['hp'])
            db.execute('''INSERT INTO ability_effects(owner_id,ability_id,generation,state,
                cast_at_epoch_ms,expires_at_epoch_ms,last_seen_epoch_ms)
                VALUES(?,?,?,'ACTIVE',?,?,?)
                ON CONFLICT(owner_id,ability_id) DO UPDATE SET generation=excluded.generation,
                state='ACTIVE',cast_at_epoch_ms=excluded.cast_at_epoch_ms,
                expires_at_epoch_ms=excluded.expires_at_epoch_ms,
                last_seen_epoch_ms=excluded.last_seen_epoch_ms''',
                (owner_id,CAT_ABILITY,generation,now_ms,now_ms+30000,now_ms))
            db.execute('''UPDATE characters SET mp=?,hp=?,revision=revision+1,
                updated_at=CURRENT_TIMESTAMP WHERE id=?''',(final_mp,final_hp,owner_id))
            updated=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',
                                                          (owner_id,)).fetchone())
        return updated,generation,final_hp!=owner['hp']

    def heal_resources(self,owner_id,revision):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            points,levels,_=self._progress(db,owner_id)
            max_hp=max(30,levels[3]*4)
            max_mp=maximum_mp(points,json.loads(owner['appearance'])[10])
            db.execute('''UPDATE characters SET hp=?,mp=?,revision=revision+1,
                updated_at=CURRENT_TIMESTAMP WHERE id=?''',(max_hp,max_mp,owner_id))
            updated=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',
                                                          (owner_id,)).fetchone())
        return updated

    def complete_travel_with_effect(self,candidate,now_ms,force=False):
        """Commit the map and any post-population expiry in one transaction."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_revision(db,candidate['id'],candidate['revision'])
            generation=self._effect_expiry_locked(db,candidate['id'],now_ms,force)
            db.execute('''UPDATE characters SET map=?,x=?,y=?,z=?,battle_mode=?,hp=?,
                experience=?,kills=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP
                WHERE id=?''',tuple(candidate[k] for k in
                ('map','x','y','z','battle_mode','hp','experience','kills'))+(candidate['id'],))
            updated=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',
                                                          (candidate['id'],)).fetchone())
        return updated,generation

    @staticmethod
    def _check_revision(db,owner_id,revision):
        row=db.execute('SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone()
        if row is None or row['revision']!=revision:
            raise SaveError('저장 상태가 변경되었습니다. 다시 접속하세요.')
        return row

    def move_item(self,owner_id,revision,wire_id,source,destination):
        """Move one whole stack; source and destination are (container,slot)."""
        if not (isinstance(source,tuple) and isinstance(destination,tuple) and
                len(source)==len(destination)==2):
            raise SaveError('아이템 위치가 올바르지 않습니다.')
        container,slot=destination
        if not ((container==0 and 0<=slot<42) or (container==2 and 0<=slot<21)
                or (container==1 and slot in (16,17))):
            raise SaveError('아이템을 놓을 수 없는 위치입니다.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            item=db.execute('SELECT * FROM items WHERE wire_id=? AND owner_id=?',(wire_id,owner_id)).fetchone()
            if item is None or (item['container'],item['slot'])!=source:
                raise SaveError('아이템 위치가 변경되었습니다.')
            if item['definition_id'] in LOCAL_EQUIPMENT:
                equipment_slot,grant=LOCAL_EQUIPMENT[item['definition_id']]
                if (item['quantity']!=1 or item['color']!=5 or item['origin_key']!=grant or
                        source[0]==0 and not 0<=source[1]<42 or
                        source[0]==1 and source[1]!=equipment_slot or source[0] not in (0,1) or
                        container==1 and slot!=equipment_slot or
                        destination[0] not in (0,1) or
                        source[0]==destination[0] and source!=destination):
                    raise SaveError('지원하지 않는 장비 이동입니다.')
                points,levels,knowledge=self._progress(db,owner_id)
                if container==1 and item['definition_id']==DAGGER_ID:
                    self._check_dagger(owner,levels,knowledge)
                elif container==1 and levels[0]<15:
                    raise SaveError('버클러 착용에는 힘 15가 필요합니다.')
            elif (item['container']==1 or container==1 or
                    item['definition_id']==MAP_ID and item['quantity']!=1 or
                    item['definition_id']==POTION_ID and not 1<=item['quantity']<=5 or
                    item['definition_id']==MEAT_ID and item['quantity']!=1 or
                    item['definition_id'] not in (MAP_ID,POTION_ID,MEAT_ID)):
                raise SaveError('지원하지 않는 아이템입니다.')
            if source!=destination:
                occupied=db.execute('SELECT wire_id FROM items WHERE owner_id=? AND container=? AND slot=?',
                                    (owner_id,container,slot)).fetchone()
                if occupied: raise SaveError('이미 아이템이 있는 칸입니다.')
                db.execute('UPDATE items SET container=?,slot=? WHERE wire_id=?',(container,slot,wire_id))
                db.execute('UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(owner_id,))
            committed=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return committed

    def get_by_id(self,owner_id):
        with self.connect() as db:
            return self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())

    @staticmethod
    def _allocate_wire_id(db):
        row=db.execute('SELECT next_item_id FROM item_allocator WHERE singleton=1').fetchone()
        if row is None or not ITEM_ID_START<=row[0]<=ITEM_ID_LIMIT:
            raise SaveError('공용 개체 ID 할당기가 올바르지 않습니다.')
        wire_id=row[0]
        while wire_id<=ITEM_ID_LIMIT:
            in_items=db.execute('SELECT 1 FROM items WHERE wire_id=?',(wire_id,)).fetchone()
            in_world=db.execute('SELECT 1 FROM encounters WHERE wire_id=?',(wire_id,)).fetchone()
            in_npc=db.execute('SELECT 1 FROM npc_instances WHERE wire_id=?',(wire_id,)).fetchone()
            in_corpse=db.execute('SELECT 1 FROM corpses WHERE wire_id=? OR loot_wire_id=?',
                                 (wire_id,wire_id)).fetchone()
            if not in_items and not in_world and not in_npc and not in_corpse: break
            wire_id+=1
        if wire_id>ITEM_ID_LIMIT: raise SaveError('개체 ID 공간이 부족합니다.')
        db.execute('UPDATE item_allocator SET next_item_id=? WHERE singleton=1',(wire_id+1,))
        return wire_id

    @staticmethod
    def _encounters(db,owner_id,map_id):
        return [dict(row) for row in db.execute(
            'SELECT * FROM encounters WHERE owner_id=? AND map=? ORDER BY spawn_key',
            (owner_id,map_id))]

    def load_encounters(self,owner_id,map_id):
        with self.connect() as db:
            return self._encounters(db,owner_id,map_id)

    @staticmethod
    def _corpses(db,owner_id,map_id,epoch_ms):
        return [dict(row,hp=0) for row in db.execute('''SELECT c.*,k.loot_state
            FROM corpses c JOIN kill_claims k USING(owner_id,spawn_key,generation)
            WHERE c.owner_id=? AND c.map=? AND
              (k.loot_state='pending' OR c.visible_until_epoch_ms>?) ORDER BY c.wire_id''',
            (owner_id,map_id,epoch_ms))]

    def load_corpses(self,owner_id,map_id,epoch_ms):
        with self.connect() as db:return self._corpses(db,owner_id,map_id,epoch_ms)

    @staticmethod
    def corpse_item(corpse):
        if corpse['loot_state']!='pending' or corpse['loot_wire_id'] is None:return None
        return dict(wire_id=corpse['loot_wire_id'],definition_id=MEAT_ID,quantity=1,
                    container=0,slot=0,color=0,corpse_id=corpse['wire_id'])

    def _check_corpse(self,db,owner,corpse_id,epoch_ms):
        corpse=next((row for row in self._corpses(db,owner['id'],owner['map'],epoch_ms)
                     if row['wire_id']==corpse_id),None)
        if (corpse is None or abs(owner['z']-corpse['z'])>32 or
                math.hypot(owner['x']-corpse['x'],owner['y']-corpse['y'])>192):
            raise SaveError('시체 가까이 이동한 뒤 다시 여세요.')
        return corpse

    def inspect_corpse(self,owner_id,revision,corpse_id,epoch_ms):
        with self.connect() as db:
            owner=self._check_revision(db,owner_id,revision)
            return self._check_corpse(db,owner,corpse_id,epoch_ms)

    def take_corpse_item(self,owner_id,revision,corpse_id,wire_id,destination,slot,epoch_ms):
        """One manual native container transfer; retain the same item identity."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            corpse=self._check_corpse(db,owner,corpse_id,epoch_ms)
            item=self.corpse_item(corpse)
            if item is None or item['wire_id']!=wire_id:
                raise SaveError('시체의 아이템이 이미 옮겨졌습니다.')
            if destination==0 and slot==0:
                used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',(owner_id,))}
                slot=next((i for i in range(42) if i not in used),None)
                if slot is None:raise SaveError('가방에 빈 칸이 없습니다.')
            elif destination==2 and type(slot) is int and 0<=slot<21:
                if db.execute('SELECT 1 FROM items WHERE owner_id=? AND container=2 AND slot=?',
                              (owner_id,slot)).fetchone():raise SaveError('단축칸이 비어 있지 않습니다.')
            else:raise SaveError('전리품은 가방 또는 빈 단축칸으로 옮기세요.')
            origin=f"kill:{corpse['spawn_key']}:{corpse['generation']}"
            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key)
                VALUES(?,?,135,1,?,?,0,?)''',(wire_id,owner_id,destination,slot,origin))
            changed=db.execute('''UPDATE kill_claims SET loot_state='materialized',item_wire_id=?
                WHERE owner_id=? AND spawn_key=? AND generation=? AND loot_state='pending' ''',
                (wire_id,owner_id,corpse['spawn_key'],corpse['generation']))
            if changed.rowcount!=1:raise SaveError('전리품 상태가 변경되었습니다.')
            # A looted corpse remains visible briefly instead of vanishing on pickup.
            db.execute('UPDATE corpses SET visible_until_epoch_ms=? WHERE wire_id=?',
                       (epoch_ms+30000,corpse_id))
            db.execute('UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(owner_id,))
            updated=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return updated

    def ensure_encounters(self,owner_id,map_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM characters WHERE id=?',(owner_id,)).fetchone() is None:
                raise SaveError('캐릭터가 없습니다.')
            if map_id=='L12':
                existing=[dict(row) for row in db.execute('''SELECT * FROM encounters
                    WHERE owner_id=? AND (map='L12' OR spawn_key LIKE 'L12/%')''',(owner_id,))]
                expected={tuple(row)+(1,) for row in ENCOUNTER_CONFIG if row[1]=='L12'}
                fields=('spawn_key','map','definition_id','x','y','z','max_hp','config_revision')
                if existing and (len(existing)!=len(expected) or
                        {tuple(row[k] for k in fields) for row in existing}!=expected):
                    raise SaveError('L12 사냥 배치가 지원하는 로컬 구성과 다릅니다.')
            for key,field,definition,x,y,z,hp in ENCOUNTER_CONFIG:
                if field!=map_id: continue
                existing=db.execute('SELECT 1 FROM encounters WHERE owner_id=? AND spawn_key=?',
                                    (owner_id,key)).fetchone()
                if existing: continue
                wire_id=self._allocate_wire_id(db)
                db.execute('''INSERT INTO encounters(owner_id,spawn_key,map,definition_id,x,y,z,
                           generation,wire_id,hp,max_hp,state,respawn_due_epoch_ms)
                           VALUES(?,?,?,?,?,?,?,1,?,?,?,'alive',NULL)''',
                           (owner_id,key,field,definition,x,y,z,wire_id,hp,hp))
            result=self._encounters(db,owner_id,map_id)
        return result

    @staticmethod
    def _npcs(db,owner_id,map_id):
        return [dict(row) for row in db.execute(
            'SELECT * FROM npc_instances WHERE owner_id=? AND map=? ORDER BY npc_key',
            (owner_id,map_id))]

    @staticmethod
    def _named_placement_version(rows):
        """Recognize exact supported sets; never silently repair custom rows."""
        if not rows: return 0
        fields=('npc_key','map','definition_id','x','y','z','display_name','config_revision')
        actual={tuple(row[key] for key in fields) for row in rows}
        legacy={tuple(row)+(1,) for row in LEGACY_NPC_CONFIG}
        current={tuple(row)+(NPC_REVISIONS[row[0]],) for row in NPC_CONFIG if row[1]=='K07'}
        if len(rows)==len(legacy) and actual==legacy: return 1
        if len(rows)==len(current) and actual==current: return 2
        detail=[(row['npc_key'],row['definition_id'],row['x'],row['y'],row['config_revision'])
                for row in rows]
        raise SaveError(f'NPC 배치가 지원하는 완전한 v1/v2 집합과 다릅니다: {detail}')

    @classmethod
    def _placement_preflight(cls,db):
        rows=[dict(row) for row in db.execute('''SELECT * FROM npc_instances
            WHERE map='K07' OR npc_key LIKE 'K07/%' ORDER BY owner_id,npc_key''')]
        owners={row['owner_id'] for row in rows}
        legacy=[]
        for owner in sorted(owners):
            group=[row for row in rows if row['owner_id']==owner]
            if db.execute('SELECT 1 FROM characters WHERE id=?',(owner,)).fetchone() is None:
                raise SaveError(f'NPC 소유 캐릭터 {owner}가 없습니다.')
            if any(type(row['wire_id']) is not int or not ITEM_ID_START<=row['wire_id']<=ITEM_ID_LIMIT
                   for row in group):
                raise SaveError(f'캐릭터 {owner}의 NPC ID가 올바르지 않습니다.')
            try: version=cls._named_placement_version(group)
            except SaveError as exc: raise SaveError(f'캐릭터 {owner}: {exc}') from exc
            if version==1: legacy.append(owner)
        ids=[row[0] for row in db.execute('''SELECT wire_id FROM items
            UNION ALL SELECT wire_id FROM encounters UNION ALL SELECT wire_id FROM npc_instances''')]
        if len(ids)!=len(set(ids)):
            raise SaveError('아이템·생물·NPC의 공용 개체 ID가 충돌합니다.')
        allocator=db.execute('SELECT next_item_id FROM item_allocator WHERE singleton=1').fetchone()
        if allocator is None or (legacy and not ITEM_ID_START<=allocator[0]<=ITEM_ID_LIMIT):
            raise SaveError('공용 개체 ID 할당기가 올바르지 않습니다.')
        return rows,sorted(ids),tuple(allocator),legacy

    def migrate_named_npcs(self):
        """Offline entry point. A server calls the private body under its lease."""
        with SaveLease(self.path):
            return self._migrate_named_npcs()

    def _migrate_named_npcs(self):
        with self.connect() as db:
            before=self._placement_preflight(db)
        if not before[3]: return dict(owners=[],backup=None)
        archived=self.backup()
        with closing(sqlite3.connect(archived)) as check:
            if check.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
                raise SaveError('NPC 배치 변경 전 저장 백업 검증에 실패했습니다.')
            if self._placement_preflight_with_rows(check)!=before:
                raise SaveError('NPC 배치 백업 중 저장이 변경되었습니다. 다시 시작하세요.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._placement_preflight(db)!=before:
                raise SaveError('NPC 배치 이행 중 저장이 변경되었습니다. 다시 시작하세요.')
            for owner in before[3]:
                for key,field,definition,x,y,z,name in NPC_CONFIG[1:]:
                    if field!='K07': continue
                    if key=='K07/general_store':
                        wire_id=self._allocate_wire_id(db)
                        db.execute('''INSERT INTO npc_instances
                            (owner_id,npc_key,map,x,y,z,definition_id,display_name,wire_id,config_revision)
                            VALUES(?,?,?,?,?,?,?,?,?,2)''',
                            (owner,key,field,x,y,z,definition,name,wire_id))
                    else:
                        db.execute('''UPDATE npc_instances SET definition_id=?,x=?,y=?,z=?,config_revision=2
                            WHERE owner_id=? AND npc_key=?''',(definition,x,y,z,owner,key))
            after=self._placement_preflight(db)
            if after[3]: raise SaveError('NPC 배치 이행 후 검증에 실패했습니다.')
        return dict(owners=before[3],backup=str(archived))

    @classmethod
    def _placement_preflight_with_rows(cls,db):
        db.row_factory=sqlite3.Row
        return cls._placement_preflight(db)

    def ensure_npcs(self,owner_id,map_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if db.execute('SELECT 1 FROM characters WHERE id=?',(owner_id,)).fetchone() is None:
                raise SaveError('캐릭터가 없습니다.')
            if map_id=='K07':
                existing=[dict(row) for row in db.execute('''SELECT * FROM npc_instances
                    WHERE owner_id=? AND (map='K07' OR npc_key LIKE 'K07/%')''',(owner_id,))]
                if self._named_placement_version(existing)==1:
                    raise SaveError('서버 시작 전에 NPC 배치 이행이 필요합니다.')
            if map_id=='L12':
                existing=[dict(row) for row in db.execute('''SELECT * FROM npc_instances
                    WHERE owner_id=? AND (map='L12' OR npc_key LIKE 'L12/%')''',(owner_id,))]
                expected={tuple(row)+(NPC_REVISIONS[row[0]],) for row in NPC_CONFIG if row[1]=='L12'}
                fields=('npc_key','map','definition_id','x','y','z','display_name','config_revision')
                if existing and (len(existing)!=len(expected) or
                        {tuple(row[k] for k in fields) for row in existing}!=expected):
                    raise SaveError('L12 NPC 배치가 지원하는 제이미 구성과 다릅니다.')
            for key,field,definition,x,y,z,name in NPC_CONFIG:
                if field!=map_id: continue
                if db.execute('SELECT 1 FROM npc_instances WHERE owner_id=? AND npc_key=?',
                              (owner_id,key)).fetchone(): continue
                wire_id=self._allocate_wire_id(db)
                db.execute('''INSERT INTO npc_instances
                           (owner_id,npc_key,map,x,y,z,definition_id,display_name,wire_id,config_revision)
                           VALUES(?,?,?,?,?,?,?,?,?,?)''',
                           (owner_id,key,field,x,y,z,definition,name,wire_id,NPC_REVISIONS[key]))
            rows=self._npcs(db,owner_id,map_id)
        return rows

    def quest_status(self,owner_id):
        with self.connect() as db:
            quest=db.execute('SELECT * FROM quest_progress WHERE owner_id=? AND quest_key=?',
                             (owner_id,QUEST_KEY)).fetchone()
            meat=db.execute('''SELECT COUNT(*) FROM items WHERE owner_id=? AND definition_id=?
                           AND container IN (0,2)''',(owner_id,MEAT_ID)).fetchone()[0]
            pending=db.execute('''SELECT COUNT(*) FROM kill_claims WHERE owner_id=?
                              AND loot_state='pending' AND drop_definition=?''',
                              (owner_id,MEAT_ID)).fetchone()[0]
            return dict(quest) if quest else None,meat,pending

    def buckler_reward_claimed(self,owner_id):
        return self.equipment_reward_claimed(owner_id,BUCKLER_GRANT_KEY)

    def dagger_reward_claimed(self,owner_id):
        return self.equipment_reward_claimed(owner_id,DAGGER_GRANT_KEY)

    def equipment_reward_claimed(self,owner_id,grant_key):
        with self.connect() as db:
            return db.execute('''SELECT 1 FROM inventory_grants WHERE owner_id=?
                AND grant_key=? AND state='claimed' ''',
                (owner_id,grant_key)).fetchone() is not None

    @staticmethod
    def _check_npc(db,owner,npc_key,npc_wire_id):
        npc=db.execute('''SELECT * FROM npc_instances WHERE owner_id=? AND npc_key=?
            AND wire_id=?''',(owner['id'],npc_key,npc_wire_id)).fetchone()
        expected=next((row for row in NPC_CONFIG if row[0]==npc_key),None)
        if (npc is None or expected is None or npc['config_revision']!=NPC_REVISIONS[npc_key] or
                tuple(npc[key] for key in ('npc_key','map','definition_id','x','y','z','display_name'))!=expected or
                npc['map']!=owner['map'] or
                math.hypot(owner['x']-npc['x'],owner['y']-npc['y'])>192):
            raise SaveError('NPC가 멀어졌거나 대화 대상이 변경되었습니다.')
        return npc

    def accept_quest(self,owner_id,revision,npc_wire_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            self._check_npc(db,owner,'K07/instructor',npc_wire_id)
            existing=db.execute('SELECT state FROM quest_progress WHERE owner_id=? AND quest_key=?',
                                (owner_id,QUEST_KEY)).fetchone()
            created=existing is None
            if created:
                db.execute('INSERT INTO quest_progress(owner_id,quest_key,state) VALUES(?,?,?)',
                           (owner_id,QUEST_KEY,'active'))
                db.execute('''UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP
                           WHERE id=?''',(owner_id,))
            character=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,created

    def turnin_quest(self,owner_id,revision,npc_wire_id):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            self._check_npc(db,owner,'K07/instructor',npc_wire_id)
            quest=db.execute('SELECT state FROM quest_progress WHERE owner_id=? AND quest_key=?',
                             (owner_id,QUEST_KEY)).fetchone()
            if quest is None or quest['state']!='active':
                raise SaveError('수락한 닭고기 임무가 없거나 이미 완료했습니다.')
            materials=db.execute('''SELECT wire_id,container,slot FROM items
                WHERE owner_id=? AND definition_id=? AND quantity=1 AND container IN (0,2)
                ORDER BY container,slot,wire_id LIMIT 3''',(owner_id,MEAT_ID)).fetchall()
            if len(materials)!=3: raise SaveError('닭고기 3개를 소지품에 모으세요.')
            if owner['gold']>GOLD_LIMIT-QUEST_REWARD: raise SaveError('골드 보유 한도를 넘습니다.')
            consumed=[row['wire_id'] for row in materials]
            for wire_id in consumed:
                deleted=db.execute('DELETE FROM items WHERE owner_id=? AND wire_id=?',
                                   (owner_id,wire_id))
                if deleted.rowcount!=1: raise SaveError('임무 재료가 변경되었습니다.')
            receipt=secrets.token_hex(12)
            changed=db.execute('''UPDATE quest_progress SET state='completed',
                completed_at=CURRENT_TIMESTAMP,reward_gold=?,completion_receipt=?
                WHERE owner_id=? AND quest_key=? AND state='active' ''',
                (QUEST_REWARD,receipt,owner_id,QUEST_KEY))
            if changed.rowcount!=1: raise SaveError('임무 상태가 변경되었습니다.')
            db.execute('''UPDATE characters SET gold=gold+?,revision=revision+1,
                updated_at=CURRENT_TIMESTAMP WHERE id=?''',(QUEST_REWARD,owner_id))
            character=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,consumed

    def claim_buckler(self,owner_id,revision,npc_wire_id):
        return self._claim_equipment(owner_id,revision,npc_wire_id,BUCKLER_ID)

    def claim_dagger(self,owner_id,revision,npc_wire_id):
        return self._claim_equipment(owner_id,revision,npc_wire_id,DAGGER_ID)

    def _claim_equipment(self,owner_id,revision,npc_wire_id,definition):
        """Claim the completed instructor quest's versioned equipment reward once."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            self._check_npc(db,owner,'K07/instructor',npc_wire_id)
            _,grant=LOCAL_EQUIPMENT[definition]
            name='대거' if definition==DAGGER_ID else '버클러'
            if definition==DAGGER_ID:
                try:sword_cap(json.loads(owner['appearance'])[10])
                except ValueError as exc:raise SaveError('이 부족은 대거를 사용할 수 없습니다.') from exc
            quest=db.execute('SELECT state FROM quest_progress WHERE owner_id=? AND quest_key=?',
                             (owner_id,QUEST_KEY)).fetchone()
            if quest is None or quest['state']!='completed':
                raise SaveError('닭고기 임무를 먼저 완료하세요.')
            if db.execute('SELECT 1 FROM inventory_grants WHERE owner_id=? AND grant_key=?',
                          (owner_id,grant)).fetchone():
                raise SaveError(f'{name} 보상은 이미 수령했습니다.')
            if db.execute('SELECT 1 FROM items WHERE owner_id=? AND definition_id=?',
                          (owner_id,definition)).fetchone():
                raise SaveError(f'이미 {name}를 소유하고 있습니다.')
            used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',(owner_id,))}
            slot=next((index for index in range(42) if index not in used),None)
            if slot is None: raise SaveError('가방이 가득 찼습니다. 공간을 만든 뒤 다시 수령하세요.')
            wire_id=self._allocate_wire_id(db)
            db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key)
                VALUES(?,?,?,?,?,?,?,?)''',
                (wire_id,owner_id,definition,1,0,slot,5,grant))
            db.execute('INSERT INTO inventory_grants VALUES(?,?,?)',
                       (owner_id,grant,'claimed'))
            db.execute('UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (owner_id,))
            character=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,next(item for item in character['items'] if item['wire_id']==wire_id)

    def reserve_stock_id(self,owner_id,revision):
        """Burn a globally unique offer ID; no NPC stock is sent without its UI gate."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_revision(db,owner_id,revision)
            return self._allocate_wire_id(db)

    def trade_receipt(self,owner_id,request_key):
        with self.connect() as db:
            row=db.execute('SELECT * FROM trade_receipts WHERE owner_id=? AND request_key=?',
                           (owner_id,request_key)).fetchone()
            return dict(row) if row else None

    def buy_potion(self,owner_id,revision,request_key,quantity,target_wire_id,stock_wire_id,npc_wire_id,
                   *,npc_key='K07/pharmacist'):
        if (not isinstance(request_key,str) or len(request_key)>32 or not request_key.isalnum()
                or type(quantity) is not int or not 1<=quantity<=5 or npc_key not in POTION_MERCHANTS):
            raise SaveError('구입 요청이 올바르지 않습니다.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT 1 FROM trade_receipts WHERE owner_id=? AND request_key=?',
                             (owner_id,request_key)).fetchone()
            if prior:
                return self._decode_with_items(db,db.execute(
                    'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone()),None,True
            owner=self._check_revision(db,owner_id,revision)
            self._check_npc(db,owner,npc_key,npc_wire_id)
            cost=quantity*POTION_BUY_UNIT
            if owner['gold']<cost: raise SaveError('골드가 부족합니다.')
            stacks=db.execute('''SELECT * FROM items WHERE owner_id=? AND definition_id=?
                AND container IN (0,2) ORDER BY container,slot,wire_id''',
                (owner_id,POTION_ID)).fetchall()
            partial=next((row for row in stacks if row['quantity']<5),None)
            if stacks:
                if partial is None: raise SaveError('포션 묶음이 이미 가득 찼습니다.')
                if target_wire_id!=partial['wire_id'] or quantity>5-partial['quantity']:
                    raise SaveError('포션 견적이 현재 소지품과 맞지 않습니다.')
                db.execute('UPDATE items SET quantity=quantity+? WHERE wire_id=?',
                           (quantity,target_wire_id))
                effect=dict(kind='refill',wire_id=target_wire_id,
                            before=partial['quantity'],after=partial['quantity']+quantity)
            else:
                if target_wire_id is not None: raise SaveError('포션 견적이 만료되었습니다.')
                used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',
                                                   (owner_id,))}
                slot=next((i for i in range(42) if i not in used),None)
                if slot is None: raise SaveError('소지품에 빈 칸이 없습니다.')
                wire_id=self._allocate_wire_id(db)
                db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color)
                    VALUES(?,?,?,?,0,?,0)''',(wire_id,owner_id,POTION_ID,quantity,slot))
                effect=dict(kind='new',wire_id=wire_id,definition_id=POTION_ID,
                            quantity=quantity,container=0,slot=slot,color=0)
            db.execute('UPDATE characters SET gold=gold-?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (cost,owner_id))
            db.execute('''INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,
                definition_id,quantity,unit_price,gold_delta,stock_wire_id,input_item_ids,output_item_ids)
                VALUES(?,?,?,'buy',?,?,?,?,?,?,?)''',
                (request_key,owner_id,npc_key,POTION_ID,quantity,POTION_BUY_UNIT,-cost,stock_wire_id,'[]',
                 json.dumps([effect['wire_id']])))
            character=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,effect,False

    def sell_item(self,owner_id,revision,request_key,npc_key,wire_id,expected_quantity,npc_wire_id,
                  *,native_slot=None):
        if not isinstance(request_key,str) or len(request_key)>32 or not request_key.isalnum():
            raise SaveError('판매 요청이 올바르지 않습니다.')
        if native_slot is not None and (type(native_slot) is not int or not 0<=native_slot<42):
            raise SaveError('판매 가방 칸이 올바르지 않습니다.')
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            prior=db.execute('SELECT 1 FROM trade_receipts WHERE owner_id=? AND request_key=?',
                             (owner_id,request_key)).fetchone()
            if prior:
                return self._decode_with_items(db,db.execute(
                    'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone()),None,True
            owner=self._check_revision(db,owner_id,revision)
            self._check_npc(db,owner,npc_key,npc_wire_id)
            item=db.execute('SELECT * FROM items WHERE owner_id=? AND wire_id=?',
                            (owner_id,wire_id)).fetchone()
            if item is None or item['container'] not in (0,2) or item['quantity']!=expected_quantity:
                raise SaveError('판매할 아이템이 변경되었습니다.')
            if native_slot is not None and (npc_key!='K07/food' or
                    (item['container'],item['slot'],item['definition_id'],item['quantity'],item['color'])!=
                    (0,native_slot,MEAT_ID,1,0)):
                raise SaveError('판매창에서 선택한 닭고기와 현재 가방이 다릅니다.')
            if npc_key=='K07/food' and item['definition_id']==MEAT_ID and item['quantity']==1:
                unit=MEAT_SELL_UNIT
            elif npc_key=='K07/pharmacist' and item['definition_id']==POTION_ID:
                unit=POTION_SELL_UNIT
            else:
                raise SaveError('이 상점에서 판매할 수 없는 아이템입니다.')
            proceeds=unit*item['quantity']
            if owner['gold']>GOLD_LIMIT-proceeds: raise SaveError('골드 보유 한도를 넘습니다.')
            db.execute('DELETE FROM items WHERE owner_id=? AND wire_id=?',(owner_id,wire_id))
            db.execute('UPDATE characters SET gold=gold+?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (proceeds,owner_id))
            db.execute('''INSERT INTO trade_receipts(request_key,owner_id,npc_key,verb,
                definition_id,quantity,unit_price,gold_delta,input_item_ids,output_item_ids)
                VALUES(?,?,?,'sell',?,?,?,?,?,'[]')''',
                (request_key,owner_id,npc_key,item['definition_id'],item['quantity'],unit,
                 proceeds,json.dumps([wire_id])))
            character=self._decode_with_items(db,db.execute(
                'SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,dict(item),False

    @staticmethod
    def _check_dagger(owner,levels,knowledge):
        race=json.loads(owner['appearance'])[10]
        try:
            cap=sword_cap(race)
            advance_sword(knowledge[SWORD_ID],race)
        except ValueError as exc:raise SaveError('대거가 지원하지 않는 부족 또는 검술 저장값입니다.') from exc
        if levels[0]<10 or level_for_experience(knowledge[SWORD_ID],cap)<1:
            raise SaveError('대거 사용에는 현재 힘 10과 검술 수준 1이 필요합니다.')
        return race,cap

    def resolve_attack(self,owner_id,char_revision,target_wire_id,target_revision,epoch_ms):
        """One hit, counterattack, kill claim and retained corpse in one transaction."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,char_revision)
            target=db.execute('SELECT * FROM encounters WHERE owner_id=? AND wire_id=?',
                              (owner_id,target_wire_id)).fetchone()
            if (target is None or target['revision']!=target_revision or target['state']!='alive'
                    or target['map']!=owner['map'] or
                    math.hypot(owner['x']-target['x'],owner['y']-target['y'])>192):
                raise SaveError('전투 대상이 변경되었거나 너무 멉니다.')
            points,levels,knowledge=self._progress(db,owner_id)
            strength,_,_,stamina=levels
            items=self._items(db,owner_id)
            armed=any(item['definition_id']==DAGGER_ID and item['container']==1 for item in items)
            if armed:
                race,cap=self._check_dagger(owner,levels,knowledge)
                old_xp=knowledge[SWORD_ID]
                new_xp=advance_sword(old_xp,race)
                new_points=(grow_sword_once(points) if level_for_experience(new_xp,cap)>
                            level_for_experience(old_xp,cap) else points)
                if new_xp!=old_xp:
                    db.execute('UPDATE knowledge_progress SET experience=? WHERE owner_id=? AND knowledge_id=?',
                               (new_xp,owner_id,SWORD_ID))
                if new_points!=points:
                    db.execute('''UPDATE base_stat_progress SET str_points=?,dex_points=?,int_points=?,sta_points=?
                                  WHERE owner_id=?''',(*new_points,owner_id))
                final_mp=min(owner['mp'],maximum_mp(new_points,race))
            else:
                new_points=points
                final_mp=owner['mp']
            damage=max(5,min(20,strength//2+int(armed)))
            target_hp=max(0,target['hp']-damage)
            maximum=max(30,stat_levels(new_points)[3]*4)
            guarded=(strength>=15 and db.execute('''SELECT 1 FROM items WHERE owner_id=?
                AND definition_id=? AND quantity=1 AND container=1 AND slot=17''',
                (owner_id,BUCKLER_ID)).fetchone() is not None)
            cat=db.execute('''SELECT 1 FROM ability_effects WHERE owner_id=? AND ability_id=?
                AND state='ACTIVE' AND cast_at_epoch_ms<=? AND expires_at_epoch_ms>?
                AND last_seen_epoch_ms<=?''',
                (owner_id,CAT_ABILITY,epoch_ms,epoch_ms,epoch_ms)).fetchone() is not None
            counter_damage=max(1,3-int(guarded)-int(cat))  # local_cat_training_guard_v1
            hp=owner['hp'] if target_hp==0 else owner['hp']-counter_damage
            collapsed=hp<=0
            if collapsed: hp=max(1,maximum//2)
            else: hp=min(hp,maximum)
            if target_hp==0:
                due=epoch_ms+8000
                db.execute('''UPDATE encounters SET hp=0,state='cooldown',respawn_due_epoch_ms=?,
                           revision=revision+1 WHERE owner_id=? AND spawn_key=? AND revision=?''',
                           (due,owner_id,target['spawn_key'],target_revision))
                drop=MEAT_ID if target['definition_id']==205 else None
                db.execute('''INSERT INTO kill_claims(owner_id,spawn_key,generation,
                           defeated_wire_id,claimed_at_epoch_ms,experience_delta,drop_definition,
                           drop_quantity,loot_state) VALUES(?,?,?,?,?,?,?,?,?)''',
                           (owner_id,target['spawn_key'],target['generation'],target_wire_id,
                            epoch_ms,10,drop,1 if drop else 0,'pending' if drop else 'none'))
                db.execute('''UPDATE characters SET experience=experience+10,kills=kills+1,
                           hp=?,map=?,x=?,y=?,z=?,battle_mode=?,revision=revision+1,
                           updated_at=CURRENT_TIMESTAMP WHERE id=?''',
                           (hp,'K07' if collapsed else owner['map'],4208 if collapsed else owner['x'],
                            3696 if collapsed else owner['y'],0 if collapsed else owner['z'],
                            0 if collapsed else owner['battle_mode'],owner_id))
            else:
                db.execute('''UPDATE encounters SET hp=?,revision=revision+1
                           WHERE owner_id=? AND spawn_key=? AND revision=?''',
                           (target_hp,owner_id,target['spawn_key'],target_revision))
                db.execute('''UPDATE characters SET hp=?,map=?,x=?,y=?,z=?,battle_mode=?,
                           revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?''',
                           (hp,'K07' if collapsed else owner['map'],4208 if collapsed else owner['x'],
                            3696 if collapsed else owner['y'],0 if collapsed else owner['z'],
                            0 if collapsed else owner['battle_mode'],owner_id))
            new_item=None
            if target_hp==0:
                loot_id=self._allocate_wire_id(db) if target['definition_id']==205 else None
                db.execute('''INSERT INTO corpses(wire_id,owner_id,spawn_key,generation,map,
                    definition_id,x,y,z,loot_wire_id,visible_until_epoch_ms) VALUES(?,?,?,?,?,?,?,?,?,?,?)''',
                    (target_wire_id,owner_id,target['spawn_key'],target['generation'],target['map'],
                     target['definition_id'],target['x'],target['y'],target['z'],loot_id,epoch_ms+30000))
            if armed and final_mp!=owner['mp']:
                db.execute('UPDATE characters SET mp=? WHERE id=?',(final_mp,owner_id))
            character=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
            updated=dict(db.execute('SELECT * FROM encounters WHERE owner_id=? AND spawn_key=?',
                                    (owner_id,target['spawn_key'])).fetchone())
            # Transient presentation metadata reflects the same committed transaction.
            updated['prior_hp']=target['hp']
            updated['counter_damage']=counter_damage if target_hp else 0
        return character,updated,damage,new_item,collapsed

    def _materialize_one(self,db,owner_id,spawn_key,generation):
        used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',(owner_id,))}
        slot=next((i for i in range(42) if i not in used),None)
        if slot is None: return None
        wire_id=self._allocate_wire_id(db)
        origin=f'kill:{spawn_key}:{generation}'
        db.execute('''INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key)
                   VALUES(?,?,?,?,?,?,?,?)''',(wire_id,owner_id,MEAT_ID,1,0,slot,0,origin))
        updated=db.execute('''UPDATE kill_claims SET loot_state='materialized',item_wire_id=?
                   WHERE owner_id=? AND spawn_key=? AND generation=? AND loot_state='pending' ''',
                   (wire_id,owner_id,spawn_key,generation))
        if updated.rowcount!=1: raise SaveError('전리품 보상 상태가 변경되었습니다.')
        return dict(wire_id=wire_id,definition_id=MEAT_ID,quantity=1,container=0,slot=slot,color=0)

    def materialize_pending_loot(self,owner_id,char_revision,max_items=1):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            self._check_revision(db,owner_id,char_revision)
            grants=[]
            for claim in db.execute('''SELECT spawn_key,generation FROM kill_claims
                    WHERE owner_id=? AND loot_state='pending' AND NOT EXISTS
                        (SELECT 1 FROM corpses c WHERE c.owner_id=kill_claims.owner_id AND
                          c.spawn_key=kill_claims.spawn_key AND c.generation=kill_claims.generation)
                    ORDER BY claimed_at_epoch_ms,spawn_key,generation LIMIT ?''',
                    (owner_id,max_items)).fetchall():
                item=self._materialize_one(db,owner_id,claim['spawn_key'],claim['generation'])
                if item is None: break
                grants.append(item)
            if grants:
                db.execute('UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(owner_id,))
            character=self._decode_with_items(db,db.execute('SELECT * FROM characters WHERE id=?',(owner_id,)).fetchone())
        return character,grants

    def respawn_encounter(self,owner_id,spawn_key,generation,due_epoch_ms,epoch_ms):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row=db.execute('SELECT * FROM encounters WHERE owner_id=? AND spawn_key=?',
                           (owner_id,spawn_key)).fetchone()
            if (row is None or row['state']!='cooldown' or row['generation']!=generation
                    or row['respawn_due_epoch_ms']!=due_epoch_ms or epoch_ms<due_epoch_ms):
                raise SaveError('재생성 상태가 변경되었습니다.')
            wire_id=self._allocate_wire_id(db)
            db.execute('''UPDATE encounters SET generation=generation+1,wire_id=?,hp=max_hp,
                       state='alive',respawn_due_epoch_ms=NULL,revision=revision+1
                       WHERE owner_id=? AND spawn_key=?''',(wire_id,owner_id,spawn_key))
            result=dict(db.execute('SELECT * FROM encounters WHERE owner_id=? AND spawn_key=?',
                                   (owner_id,spawn_key)).fetchone())
        return result

    def claim_grant(self,owner_id):
        """Grant one local five-potion stack at first free bag slot, once ever."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=db.execute('SELECT id FROM characters WHERE id=?',(owner_id,)).fetchone()
            if owner is None: raise SaveError('캐릭터가 없습니다.')
            ledger=db.execute('SELECT state FROM inventory_grants WHERE owner_id=? AND grant_key=?',
                              (owner_id,GRANT_KEY)).fetchone()
            if ledger is None or ledger['state']=='claimed': return self.get_by_id(owner_id)
            used={row[0] for row in db.execute('SELECT slot FROM items WHERE owner_id=? AND container=0',(owner_id,))}
            slot=next((index for index in range(42) if index not in used),None)
            if slot is None: return self.get_by_id(owner_id)
            next_id=self._allocate_wire_id(db)
            db.execute('INSERT INTO items(wire_id,owner_id,definition_id,quantity,container,slot,color,origin_key) VALUES(?,?,?,?,?,?,?,?)',
                       (next_id,owner_id,POTION_ID,5,0,slot,0,GRANT_KEY))
            db.execute('UPDATE inventory_grants SET state=? WHERE owner_id=? AND grant_key=?',
                       ('claimed',owner_id,GRANT_KEY))
            db.execute('UPDATE characters SET revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',(owner_id,))
        return self.get_by_id(owner_id)

    def consume_potion(self,owner_id,revision,wire_id):
        """Commit HP gain and quantity change together; wire response is caller's job."""
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            owner=self._check_revision(db,owner_id,revision)
            item=db.execute('SELECT * FROM items WHERE wire_id=? AND owner_id=?',(wire_id,owner_id)).fetchone()
            if (item is None or item['definition_id']!=POTION_ID or item['container'] not in (0,2)
                    or not 1<=item['quantity']<=5):
                raise SaveError('사용할 수 없는 포션입니다.')
            _,levels,_=self._progress(db,owner_id)
            maximum=max(30,levels[3]*4)
            if owner['hp']>=maximum: raise SaveError('생명력이 이미 가득 찼습니다.')
            hp=min(maximum,owner['hp']+64) # Local restoration rule; original effect math unverified.
            remaining=item['quantity']-1
            if remaining: db.execute('UPDATE items SET quantity=? WHERE wire_id=?',(remaining,wire_id))
            else: db.execute('DELETE FROM items WHERE wire_id=?',(wire_id,))
            db.execute('UPDATE characters SET hp=?,revision=revision+1,updated_at=CURRENT_TIMESTAMP WHERE id=?',
                       (hp,owner_id))
        return self.get_by_id(owner_id),remaining

    def backup(self):
        """A consistent backup before each launcher session; never resets saves."""
        from datetime import datetime
        folder = self.path.parent / 'backups'
        folder.mkdir(exist_ok=True)
        destination = folder / (datetime.now().strftime('%Y%m%d-%H%M%S-%f') + '.sqlite3')
        target = sqlite3.connect(destination)
        try:
            with self.connect() as source, target:
                source.backup(target)
        finally:
            target.close()
        return destination
