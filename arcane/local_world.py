"""Private local field with durable training, NPC and starter economy rules."""
import math
import secrets
import sqlite3
import struct
import time
from arcane.character_store import (BUCKLER_ID, DAGGER_ID, LOCAL_EQUIPMENT, NPC_CONFIG, NPC_REVISIONS, QUEST_KEY, QUEST_REWARD,
                             MEAT_ID, POTION_ID, POTION_BUY_UNIT, POTION_MERCHANTS,
                             POTION_SELL_UNIT, MEAT_SELL_UNIT, SaveError)
from arcane.arcane_protocol import ArchiveReader, ProtocolError, cstring
from arcane.field_catalog import FieldCatalog, TravelError
from arcane.skill_rules import CAT_ABILITY
from arcane.shop_protocol import (control as shop_control, stock_snapshot, clear_stock, stock_body,
                                  sell_control, parse_sell_intent)
from arcane.world_protocol import (CHICKEN_MEAT_ITEM, UNASSIGNED_ID, USE_ITEM_ACTION, WORLD_MAP_ITEM, batch, event, finish, health, map_change,
                            cat_effect, combat_hit, combat_death, creature_attack,
                            live_item_add, mana, map_item_id, message, native_menu_body,
                            native_menu_close, native_menu_open, native_menu_release,
                            movement_speed_delta, open_map, parse_action, parse_position,
                            position, soul_experience, sword_experience, spawn)

TRAVEL_TIMEOUT = 60
TRAINING_CREATURE = 205  # Arcane.res CI_FOWL; encounter rules remain local.
RESPAWN_SECONDS=8
INTERACTION_SECONDS=30
NATIVE_DIALOG_SECONDS=30
NATIVE_CLOSE_SECONDS=5
NPC_ALIASES={'조교':'K07/instructor','수련조교':'K07/instructor','instructor':'K07/instructor',
             '켈리':'K07/pharmacist','kelly':'K07/pharmacist',
             '올가':'K07/food','olga':'K07/food',
             '제임스':'K07/general_store','james':'K07/general_store',
             '제이미':'L12/jamie','jamie':'L12/jamie'}
MAP_PAGE_SIZE=6
MAP_NAME_FALLBACK={'BG':'초보자 시작맵','MJ':'이벤트맵'}
JUMP_DIRECTIONS={
    'n':(0,-1),'north':(0,-1),'북':(0,-1),'북쪽':(0,-1),'위':(0,-1),
    's':(0,1),'south':(0,1),'남':(0,1),'남쪽':(0,1),'아래':(0,1),
    'w':(-1,0),'west':(-1,0),'서':(-1,0),'서쪽':(-1,0),'왼쪽':(-1,0),
    'e':(1,0),'east':(1,0),'동':(1,0),'동쪽':(1,0),'오른쪽':(1,0)}


class LocalWorld:
    def __init__(self, character, store, send, logger, clock=time.monotonic, catalog=None,
                 wall_clock=time.time, native_dialogue=False, native_shop=False,
                 session_id=1,native_sell=False):
        if native_shop and not native_dialogue:
            raise ValueError('native shop requires the guarded native menu')
        if native_sell and not native_shop:
            raise ValueError('native sell requires the guarded native shop')
        self.character=character
        self.store=store
        self.send=send
        self.log=logger
        self.clock=clock
        self.wall_clock=wall_clock
        self.last_hit=-100.0
        self.last_heal=clock()
        self.targets={}
        self.cooldowns={}
        self.corpses={}
        self.open_corpse_id=None
        self.counter_attacks=[]
        self.catalog=catalog if catalog is not None else FieldCatalog()
        self.field=self.catalog.get(character['map'])
        if not self.field.contains(character['x'],character['y'],character['z']):
            raise TravelError('저장된 위치가 지도 범위를 벗어났습니다. 저장 파일을 확인하세요.')
        self.ready=False
        self.pending=None
        self.last_edge=None
        self.portal_occupied=self.portals_at_position()
        self.teleport_origin=None
        self.speed_multiplier=1
        self.motion_mode=0
        self.speed_bonus=0
        self.map_held=False
        self.held_item=None
        self.npc_rows=[]
        self.npcs={}
        self.interaction=None
        self.interaction_epoch=0
        self.native_enabled=native_dialogue
        self.native_shop_enabled=native_shop
        self.native_sell_enabled=native_sell
        self.session_id=session_id
        self.shop=None
        self.shop_epoch=0
        self.native=None
        self.native_epoch=0
        self.native_used_tokens=set()
        self.player_epoch=0
        self.client_effects={}
        self.pending_population_effects=None
        self.effect_deadline=None
        self.effect_deadline_generation=None

    @property
    def player_id(self): return self.character['object_id']

    def holding_buckler(self):
        return self.held_item is not None and self.held_item['definition_id']==BUCKLER_ID

    def holding_equipment(self):
        return self.held_item is not None and self.held_item['definition_id'] in LOCAL_EQUIPMENT

    @property
    def target(self):
        """First visible encounter for older diagnostics; targets is authoritative."""
        return next(iter(self.targets.values()),None)

    def epoch_ms(self): return int(self.wall_clock()*1000)

    def _active_cat(self):
        return next((row for row in self.character.get('active_effects',[])
                     if row['ability_id']==CAT_ABILITY),None)

    def _effect_clock_deadline(self,effect):
        remaining=max(0,min(30,(effect['expires_at_epoch_ms']-self.epoch_ms())/1000))
        return self.clock()+remaining

    def _bind_effect_deadline(self,character):
        effect=next((row for row in character.get('active_effects',[])
                     if row['ability_id']==CAT_ABILITY),None)
        if effect is None:
            self.effect_deadline=None
            self.effect_deadline_generation=None
        elif (self.effect_deadline_generation!=effect['generation'] or
              self.effect_deadline is None):
            # A new connection gets one wall-time estimate when preparing its
            # actor. The same generation keeps that monotonic limit on travel.
            self.effect_deadline=self._effect_clock_deadline(effect)
            self.effect_deadline_generation=effect['generation']

    def _effect_due(self):
        effect=self._active_cat()
        return (effect is not None and self.effect_deadline is not None and
                self.effect_deadline_generation==effect['generation'] and
                self.clock()>=self.effect_deadline)

    def _send_cat_remove(self,generation):
        if self.effect_deadline_generation==generation:
            self.effect_deadline=None
            self.effect_deadline_generation=None
        if self.client_effects.get(CAT_ABILITY)==generation:
            self.send(batch(self.player_id,[cat_effect(self.player_id,0x1d)]))
            self.client_effects.pop(CAT_ABILITY,None)

    def _prepare_population_effects(self,character):
        self.player_epoch+=1
        self.pending_population_effects={row['ability_id']:row['generation']
                                         for row in character.get('active_effects',[])}
        self.client_effects={}
        # A new actor starts walking and has no session modifier. Reapply once
        # after its READY, never on duplicate READY or into the saved character.
        self.motion_mode=0
        self.speed_bonus=0
        self._bind_effect_deadline(character)

    def _finish_population_effects(self):
        if self.pending_population_effects is None: return
        self.client_effects=dict(self.pending_population_effects)
        self.pending_population_effects=None
        self.sync_speed()
        active=self._active_cat()
        if active is not None and self.client_effects.get(CAT_ABILITY)!=active['generation']:
            raise ProtocolError('active effect changed during population; reconnect')
        self._bind_effect_deadline(self.character)
        for ability,generation in list(self.client_effects.items()):
            if active is None or active['generation']!=generation:
                self._send_cat_remove(generation)

    def _tick_cat_effect(self):
        if self.pending or not self.ready: return False
        force=self._effect_due()
        updated,generation=self.store.expire_cat(self.character['id'],
                                                  self.character['revision'],self.epoch_ms(),force)
        if generation is None: return False
        self.publish(updated)
        self._send_cat_remove(generation)
        return True

    def cast_cat(self):
        if self.pending or not self.ready or self.held_item is not None or self.native is not None:
            self.say('스킬은 입장 완료 후 빈손으로 대화창을 닫고 사용하세요.')
            return
        if self._tick_cat_effect():
            self.say('이전 효과가 만료됐습니다. 다시 사용하세요.')
            return
        c=self.character
        try:
            updated,generation,hp_clamped=self.store.cast_cat(c['id'],c['revision'],self.epoch_ms())
        except SaveError as exc:
            self.say(str(exc));return
        self.publish(updated)
        self._bind_effect_deadline(self.character)
        events=[cat_effect(self.player_id,0x1c),
                soul_experience(self.player_id,updated['knowledge_xp'][14]),
                mana(self.player_id,updated['mp'])]
        if hp_clamped: events.append(health(self.player_id,updated['hp']))
        self.send(batch(self.player_id,events))
        self.client_effects[CAT_ABILITY]=generation
        self.say('고양이의 영혼: MP 15, 30초, 영혼 경험치 +10. 훈련 반격 감소는 로컬 규칙입니다.')

    @staticmethod
    def target_snapshot(row):
        fowl=row['definition_id']==205
        return dict(row, id=0,object_id=row['wire_id'],npc=True,
                    creature=row['definition_id'],name='닭' if fowl else '쥐',
                    appearance=[11,14,14,12,0,9,0,4,0,0,0,0,0] if fowl else
                               [10,12,12,11,0,9,0,4,0,0,0,0,0],
                    battle_mode=0)

    def prepare_encounters(self,map_id):
        rows=self.store.ensure_encounters(self.character['id'],map_id)
        epoch=self.epoch_ms()
        for index,row in enumerate(rows):
            if row['state']=='cooldown' and row['respawn_due_epoch_ms']<=epoch:
                rows[index]=self.store.respawn_encounter(self.character['id'],row['spawn_key'],
                             row['generation'],row['respawn_due_epoch_ms'],epoch)
        return rows

    def install_encounters(self,rows,corpse_rows=None):
        self.targets={row['wire_id']:self.target_snapshot(row) for row in rows if row['state']=='alive'}
        now=self.clock(); epoch=self.epoch_ms()
        self.cooldowns={row['spawn_key']:(row['generation'],row['respawn_due_epoch_ms'],
                          now+min(RESPAWN_SECONDS,max(0,(row['respawn_due_epoch_ms']-epoch)/1000)))
                        for row in rows if row['state']=='cooldown'}
        if corpse_rows is None:
            corpse_rows=self.store.load_corpses(self.character['id'],self.character['map'],epoch)
        self.corpses={row['wire_id']:row for row in corpse_rows}
        self.open_corpse_id=None
        self.counter_attacks=[]

    @staticmethod
    def npc_snapshot(row):
        return dict(id=0,object_id=row['wire_id'],npc=True,creature=row['definition_id'],
                    name=row['display_name'],map=row['map'],x=row['x'],y=row['y'],z=row['z'],
                    hp=65535,battle_mode=0,appearance=[11,14,14,12,0,9,0,4,0,0,0,0,0])

    def install_npcs(self,rows):
        self.npc_rows=rows
        self.npcs={row['wire_id']:row for row in rows}

    def population(self,character,rows,npc_rows=None,corpse_rows=None):
        npc_rows=self.npc_rows if npc_rows is None else npc_rows
        if corpse_rows is None:
            corpse_rows=self.store.load_corpses(character['id'],character['map'],self.epoch_ms())
        return ([spawn(character)]+[spawn(self.npc_snapshot(row)) for row in npc_rows]+
                [spawn(self.target_snapshot(row)) for row in rows if row['state']=='alive']+
                [spawn(self.target_snapshot(row)) for row in corpse_rows])

    def enter(self):
        updated,_=self.store.expire_cat(self.character['id'],self.character['revision'],self.epoch_ms())
        self.publish(updated)
        rows=self.prepare_encounters(self.character['map'])
        npc_rows=self.store.ensure_npcs(self.character['id'],self.character['map'])
        self.install_encounters(rows)
        self.install_npcs(npc_rows)
        self._prepare_population_effects(self.character)
        self.send(batch(self.player_id,self.population(self.character,rows,npc_rows),entering=True))
        self.say('로컬 필드 입장. I 소지품 지도 우클릭 / !map / !help' +
                 (' / 수련 조교 클릭 또는 !talk 조교' if npc_rows else ''))
        self.log(f"world_entered slot={self.character['slot']} map={self.character['map']}")

    def say(self,text): self.send(message(self.player_id,text))

    def save(self, notify=True):
        self.store.save(self.character)
        if notify: self._native_after_character_change()
        else: self.native=None

    def publish(self, updated):
        """Install a committed snapshot and expire revision-bound contexts."""
        previous_revision=self.character['revision']
        self.character.update(updated)
        if self.character['revision']!=previous_revision:
            self.invalidate_quote()
        self._expire_interaction()
        self._shop_after_character_change(previous_revision)
        self._native_after_character_change()

    def commit(self, candidate):
        """Publish persistent character changes only after SQLite commits."""
        self.store.save(candidate)
        self.publish(candidate)

    def invalidate_quote(self):
        if self.interaction is not None:
            self.interaction['quote']=None

    def close_interaction(self):
        self.interaction=None

    def _expire_interaction(self):
        context=self.interaction
        if context is None: return
        row=self.npcs.get(context['wire_id'])
        c=self.character
        if (self.clock()>=context['expires'] or not self.ready or self.pending or
                self.held_item is not None or c['battle_mode']!=0 or row is None or
                row['npc_key']!=context['npc_key'] or
                row['config_revision']!=context['config_revision'] or c['map']!=row['map'] or
                math.hypot(c['x']-row['x'],c['y']-row['y'])>192):
            self.close_interaction()

    def _current_npc(self,required_key=None):
        self._expire_interaction()
        context=self.interaction
        if context is None or (required_key and context['npc_key']!=required_key):
            self.say('먼저 가까운 NPC와 대화하세요. !talk 조교 / !talk 켈리 / !talk 올가')
            return None
        return self.npcs[context['wire_id']]

    def open_interaction(self,npc_id):
        row=self.npcs.get(npc_id)
        c=self.character
        if (row is None or row['npc_key'] not in NPC_REVISIONS or
                row['config_revision']!=NPC_REVISIONS[row['npc_key']] or
                not self.ready or self.pending or self.held_item is not None or
                c['battle_mode']!=0 or c['map']!=row['map'] or
                math.hypot(c['x']-row['x'],c['y']-row['y'])>192):
            self.say('대상 NPC 가까이에서 빈손·평화 상태로 대화하세요.')
            return False
        self.interaction_epoch+=1
        self.interaction=dict(npc_key=row['npc_key'],wire_id=row['wire_id'],map=row['map'],
                              config_revision=row['config_revision'],
                              open_epoch=self.interaction_epoch,
                              expires=self.clock()+INTERACTION_SECONDS,quote=None)
        if row['npc_key']=='K07/instructor':
            self.say('수련 조교: 닭고기 3개 납품 임무. !quest accept / !quest turnin / 완료 뒤 !quest reward (버클러, 힘 15).')
            self.say('C로 전투 상태를 바꾸고 닭을 공격하세요. 시체를 열고 전리품을 가방에 놓으세요.')
        elif row['npc_key'] in POTION_MERCHANTS:
            self.say(f'{row["display_name"]} 약국: 포션 개당 {POTION_BUY_UNIT}골드. 현재 {c["gold"]}골드. shop {row["display_name"]}')
            self.say('포션은 I 소지품에서 우클릭하여 사용하세요.')
        elif row['npc_key']=='K07/food':
            self.say(f'올가 음식점: 닭고기 개당 {MEAT_SELL_UNIT}골드 매입. 현재 {c["gold"]}골드. !sell 닭고기')
        elif row['npc_key']=='K07/general_store':
            self.say('제임스 잡화상: 현재는 안내만 제공합니다. 회복약은 남쪽 켈리 약국에서 구입하세요.')
        return True

    def talk(self,alias):
        key=NPC_ALIASES.get(alias.lower().replace(' ',''))
        row=next((r for r in self.npc_rows if r['npc_key']==key),None)
        if row is None:
            self.say('이 필드에 해당 NPC가 없습니다. 조교, 켈리, 올가, 제임스, 제이미 중 선택하세요.')
            return
        self.open_interaction(row['wire_id'])

    def _native_choice(self,row):
        key=row['npc_key']
        if key=='K07/instructor':
            quest,_,_=self.store.quest_status(self.character['id'])
            if quest is None: return '임무 수락','accept',None
            if quest['state']=='active': return '임무 납품','turnin',None
            if not self.store.buckler_reward_claimed(self.character['id']):
                return '버클러 보상','reward',None
            if not self.store.dagger_reward_claimed(self.character['id']):
                return '대거 보상','dagger',None
            return '모험 안내',None,'임무와 장비 보상을 완료했습니다. !quest 로 상태를 확인하세요.'
        if key in POTION_MERCHANTS:
            if self.native_shop_enabled:
                return '포션 구입','buy',None
            return '포션 거래 안내',None,f'talk {row["display_name"]}와 shop {row["display_name"]}에서 이용하세요.'
        if key=='K07/food':
            if self.native_sell_enabled:
                return '닭고기 판매','sell',None
            return '재료 판매 안내',None,'올가 거래는 !talk 올가와 !sell 닭고기에서 이용하세요.'
        if key=='K07/general_store':
            return '잡화상 안내',None,'제임스 잡화상입니다. 현재 상품은 준비 중입니다. 회복약은 남쪽 켈리 약국에서 구입하세요.'
        return '안내',None,'현재 이용할 수 있는 서비스가 없습니다.'

    def _native_current(self,context):
        row=self.npcs.get(context['wire_id'])
        c=self.character
        return (self.native_enabled and self.ready and not self.pending and
                self.held_item is None and c['battle_mode']==0 and
                c['id']==context['owner_id'] and c['map']==context['map'] and
                row is not None and row['npc_key']==context['npc_key'] and
                row['config_revision']==context['config_revision'] and
                row['map']==context['map'] and self.clock()<context['expires'] and
                math.hypot(c['x']-row['x'],c['y']-row['y'])<=192)

    def _shop_wallet(self):
        """Publish one authoritative total after READY or a committed revision."""
        if not self.native_shop_enabled or not self.ready or self.pending:
            return
        if self.shop is not None and self.shop['state'] not in ('CLOSED','FAILED'):
            return
        c=self.character
        self.send(shop_control(self.session_id,self.player_id,c['revision'],c['gold']))

    def _shop_close(self,notice=None,after=b''):
        """Terminal first; then one ordered close/cursor/stock/result plan."""
        quote=self.shop
        if quote is None or quote['state'] in ('CLOSED','FAILED'):
            return
        if quote.get('verb')=='sell':
            return self._sell_close(notice)
        c=self.character
        if quote['stock_wire_id'] is None:
            # 226 remains read-only.  A pending DoBuy that never made 32c still
            # needs a burned ID for its targeted terminal epoch.
            quote['stock_wire_id']=self.store.reserve_stock_id(c['id'],c['revision'])
        quote['state']='CLOSED'
        wire=(shop_control(self.session_id,self.player_id,c['revision'],c['gold'],
                           kind=2,epoch=quote['epoch'],npc=quote['npc_wire_id'],
                           stock=quote['stock_wire_id'])+
              clear_stock(self.player_id,quote['npc_wire_id']))
        context=self.native
        if context is not None and context['state']=='OPEN':
            context['state']='CLOSING'
            context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
            wire+=native_menu_close(self.player_id,context['wire_id'])
        if notice is not None:
            wire+=message(self.player_id,notice)
        self.send(wire+after)

    def _shop_after_character_change(self,previous_revision):
        if not self.native_shop_enabled or not self.ready:
            return
        quote=self.shop
        if quote is not None and quote['state']=='PROCESSING':
            return  # The transaction sends its close and result as one plan.
        if quote is not None and quote['state'] not in ('CLOSED','FAILED'):
            if (self.character['revision']!=previous_revision or
                    self.character['revision']!=quote['revision'] or
                    self.native is None or not self._native_current(self.native)):
                self._shop_close('상태가 바뀌어 거래 견적이 종료됐습니다. 다시 선택하세요.')
            return
        if self.character['revision']!=previous_revision:
            self._shop_wallet()

    def _shop_context(self):
        context=self.native
        return (context is not None and context['state']=='OPEN' and
                context['phase']=='SHOP' and context['verb'] in ('buy','sell') and
                self._native_current(context) and
                self.character['revision']==context['revision'])

    def _begin_shop_quote(self,context):
        if self.shop is not None and self.shop['state'] not in ('CLOSED','FAILED'):
            raise ProtocolError('another shop is still active')
        if self.shop_epoch>=0x7fffffff:
            raise ProtocolError('shop epoch exhausted; reconnect')
        self.shop_epoch+=1
        self.shop=dict(state='OPEN_PENDING',epoch=self.shop_epoch,
                       owner_id=context['owner_id'],revision=context['revision'],
                       menu_epoch=context['epoch'],npc_wire_id=context['wire_id'],
                       npc_key=context['npc_key'],map=context['map'],
                       verb=context['verb'],stock_wire_id=None,
                       expires=context['expires'])
        context['phase']='SHOP'

    @staticmethod
    def _sell_items(character):
        return {item['wire_id']:(item['slot'],item['quantity']) for item in character['items']
                if (item['container'],item['definition_id'],item['quantity'],item['color'])==(0,MEAT_ID,1,0)}

    def _sell_offer(self):
        quote=self.shop;c=self.character
        if (not self.native_sell_enabled or quote['npc_key']!='K07/food' or
                not self._shop_context()):
            raise ProtocolError('sale requires a current Olga menu')
        quote['eligible']=self._sell_items(c)
        if not quote['eligible']:
            self._sell_close('가방에 판매할 닭고기가 없습니다. 단축칸 물건은 가방으로 옮기세요.')
            return
        quote.update(state='ISSUED',request_key=secrets.token_hex(16))
        self.send(sell_control(self.session_id,self.player_id,c['revision'],c['gold'],
                               kind=1,epoch=quote['epoch'],npc=quote['npc_wire_id']))

    def _sell_close(self,notice=None,sold=None):
        """Serialize one terminal plan; never replay its unscoped item events."""
        quote=self.shop
        if quote is None or quote['state'] in ('CLOSING','CLOSED','FAILED'):
            return
        c=self.character
        fresh=self.store.get_by_id(c['id'])
        if (fresh is None or fresh['revision']!=c['revision'] or fresh['items']!=c['items'] or
                fresh['gold']!=c['gold'] or quote['owner_id']!=c['id'] or quote['map']!=c['map']):
            raise ProtocolError('sale cleanup snapshot changed; reconnect')
        eligible=quote.get('eligible',self._sell_items(c))
        current=self._sell_items(c)
        removed=None if sold is None else sold['wire_id']
        if any(current.get(wire)!=location for wire,location in eligible.items() if wire!=removed):
            raise ProtocolError('sale selection changed before cleanup; reconnect')
        if removed is not None and (removed not in eligible or
                any(item['wire_id']==removed for item in c['items'])):
            raise ProtocolError('sale result is not a committed removal')
        counts=[] if sold is not None else [event(self.player_id,0x39,struct.pack('<II',wire,1))
                                            for wire in eligible]
        effects=counts+[event(self.player_id,0x20,struct.pack('<IIIII',
                  UNASSIGNED_ID,UNASSIGNED_ID,MEAT_ID,1,self.player_id))]
        if removed is not None:effects.append(event(self.player_id,0x22,struct.pack('<I',removed)))
        wire=(sell_control(self.session_id,self.player_id,c['revision'],c['gold'],
                           kind=2,epoch=quote['epoch'],npc=quote['npc_wire_id'])+
              batch(self.player_id,effects)+
              sell_control(self.session_id,self.player_id,c['revision'],c['gold'],
                           kind=3,epoch=quote['epoch'],npc=quote['npc_wire_id']))
        context=self.native
        if context is not None and context['state']=='OPEN':
            context['state']='CLOSING'
            context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
            wire+=native_menu_close(self.player_id,context['wire_id'])
        if notice is not None:wire+=message(self.player_id,notice)
        quote['state']='CLOSING'
        self.send(wire)  # Any partial/uncertain output terminates this connection.
        quote['state']='CLOSED'

    def native_sell_request(self,payload):
        if not self.native_sell_enabled:
            raise ProtocolError('native sale is not enabled')
        flag,item_id,epoch,definition,quantity,npc_id=parse_sell_intent(payload)
        quote=self.shop
        if (quote is None or quote.get('verb')!='sell' or epoch!=quote['epoch'] or
                quote['state']!='ISSUED'):
            return  # A terminal old intent must not end the next quote.
        context=self.native;c=self.character
        if (not self._shop_context() or context['verb']!='sell' or
                (quote['owner_id'],quote['menu_epoch'],quote['map'],quote['npc_key'])!=
                (c['id'],context['epoch'],c['map'],'K07/food') or
                quote['revision']!=c['revision'] or self.clock()>=quote['expires'] or
                npc_id!=quote['npc_wire_id']):
            self._sell_close('판매 견적이 만료되었거나 NPC가 변경되었습니다.')
            return
        if flag==2:
            self._sell_close('판매를 취소했습니다.')
            return
        if ((definition,quantity)!=(MEAT_ID,1) or item_id not in quote['eligible']):
            self._sell_close('현재 가방에서 닭고기 한 개를 새로 선택하세요.')
            return
        slot,count=quote['eligible'][item_id]
        quote['state']='PROCESSING'
        try:
            updated,removed,duplicate=self.store.sell_item(c['id'],quote['revision'],
                quote['request_key'],'K07/food',item_id,count,npc_id,native_slot=slot)
        except SaveError as exc:
            quote['state']='ISSUED'
            self._sell_close(str(exc))
            return
        self.publish(updated)
        if duplicate:
            raise ProtocolError('sale receipt already committed; reconnect for its snapshot')
        quote['state']='COMMITTED'
        self._sell_close(f'닭고기 1개 판매 완료. 잔액 {updated["gold"]}골드.',sold=removed)
        self.log(f'native_sale_committed epoch={epoch} item={item_id}')

    def native_shop_request(self,payload):
        if len(payload)!=8:
            raise ProtocolError('invalid shop request length')
        npc_id=struct.unpack_from('<I',payload,4)[0]
        # Cached DoSell has no new 226 body fetch. Only an already-authorized
        # current Olga menu may create its pending in-memory quote here.
        context=self.native
        if (self.native_sell_enabled and context is not None and
                context['state']=='OPEN' and context['phase']=='WAIT_SELECTION' and
                context['verb']=='sell' and npc_id==context['wire_id'] and
                self._native_current(context) and context['revision']==self.character['revision']):
            self._begin_shop_quote(context)
        quote=self.shop
        if not self._shop_context() or quote is None or npc_id!=quote['npc_wire_id']:
            raise ProtocolError('shop request without current authorized menu')
        if quote['state']=='ISSUED':
            self._shop_close('기존 거래 창을 닫았습니다. NPC를 다시 선택하세요.')
            return
        if quote['state']!='OPEN_PENDING':
            return
        if quote.get('verb')=='sell':
            return self._sell_offer()
        c=self.character
        npc=self.npcs.get(npc_id)
        if npc is None or npc['npc_key'] not in POTION_MERCHANTS or npc['npc_key']!=quote['npc_key']:
            raise ProtocolError('shop NPC was replaced')
        quote['stock_wire_id']=self.store.reserve_stock_id(c['id'],c['revision'])
        stacks=sorted((item for item in c['items'] if item['definition_id']==POTION_ID),
                      key=lambda item:(item['container'],item['slot'],item['wire_id']))
        partial=next((item for item in stacks if item['quantity']<5),None)
        capacity=5-partial['quantity'] if partial else (0 if stacks else 5)
        if not stacks and all(any(item['container']==0 and item['slot']==slot for item in c['items'])
                              for slot in range(42)):
            capacity=0
        maximum=min(capacity,c['gold']//POTION_BUY_UNIT)
        if maximum<1:
            self._shop_close('구입 가능 수량이 없습니다. 잔액·가방·포션 묶음을 확인하세요.')
            return
        quote.update(state='ISSUED',maximum=maximum,
                     target_wire_id=partial['wire_id'] if partial else None,
                     request_key=secrets.token_hex(16))
        wire=(shop_control(self.session_id,self.player_id,c['revision'],c['gold'],
                           epoch=quote['epoch'],npc=npc_id,
                           stock=quote['stock_wire_id'],maximum=maximum)+
              stock_snapshot(self.player_id,npc_id,quote['stock_wire_id'],maximum))
        self.send(wire)

    def native_buy_request(self,payload):
        if len(payload)!=29:
            raise ProtocolError('invalid native buy length')
        flag,stock_id,reserved,definition,quantity,npc_id,color=struct.unpack_from('<B6I',payload,4)
        quote=self.shop
        if quote is None or quote.get('verb')=='sell' or quote['state']!='ISSUED':
            return
        if stock_id!=quote['stock_wire_id']:
            return  # An old offer must not terminate a newer live offer.
        if (not self._shop_context() or self.clock()>=quote['expires'] or
                quote['revision']!=self.character['revision'] or
                (flag,reserved,definition,npc_id,color)!=(0,0,POTION_ID,quote['npc_wire_id'],0) or
                not 1<=quantity<=quote['maximum']):
            self._shop_close('구매 견적이 만료되었거나 선택 수량이 올바르지 않습니다.')
            return
        quote['state']='PROCESSING'
        c=self.character
        try:
            updated,effect,duplicate=self.store.buy_potion(c['id'],quote['revision'],
                quote['request_key'],quantity,quote['target_wire_id'],stock_id,npc_id,npc_key=quote['npc_key'])
        except SaveError as exc:
            quote['state']='ISSUED'
            self._shop_close(str(exc))
            return
        self.publish(updated)
        if duplicate:
            self._shop_close('이미 처리된 구매 견적입니다.')
            return
        if effect['kind']=='refill':
            effects=[event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                    UNASSIGNED_ID,POTION_ID,effect['before'],self.player_id)),
                    event(self.player_id,0x39,struct.pack('<II',effect['wire_id'],effect['after']))]
        else:
            effects=[live_item_add(self.player_id,effect)]
        effects.append(event(self.player_id,0x3c,cstring(
            f'포션 {quantity}개 구매 완료. 잔액 {updated["gold"]}골드.')))
        quote['state']='COMMITTED'
        self._shop_close(after=batch(self.player_id,effects))
        self.log(f'native_shop_committed epoch={quote["epoch"]} stock={stock_id}')

    def close_native(self,notice=None,discard=False):
        context=self.native
        if context is None: return
        if self.shop is not None and self.shop['state'] not in ('CLOSED','FAILED'):
            self._shop_close(notice)
            if discard: self.native=None
            return
        intent=context.get('intent')
        if intent is not None and intent['state']=='ISSUED':
            intent['state']='CANCELLED'
        self.invalidate_quote()
        if context['state']=='OPEN':
            context['state']='CLOSING'
            context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
            self.send(native_menu_close(self.player_id,context['wire_id']))
        if notice is not None:
            self.say(notice)
        if discard:
            self.native=None

    def _native_after_character_change(self):
        context=self.native
        if context is not None and context['phase']=='SHOP' and self.shop is not None and self.shop['state']=='PROCESSING':
            return
        if (context is not None and context['state']=='OPEN' and
                (self.character['revision']!=context['revision'] or
                 not self._native_current(context))):
            self.close_native('상태가 바뀌어 선택이 만료됐습니다. NPC를 다시 선택하세요.')

    def _expire_native(self):
        context=self.native
        if context is None: return
        if context['state']=='CLOSING':
            if self.clock()>=context['close_deadline']:
                self.recover_native_close()
                return True
        elif (not self._native_current(context) or
              self.character['revision']!=context['revision']):
            self.close_native('대화가 만료됐습니다. NPC를 다시 선택하세요.')

    def recover_native_close(self):
        """Use the existing field/READY barrier when a guarded Exit was dropped.

        Movement can change the native dialog target before #close arrives.
        Keeping the old UI or opening another menu before cleanup is unsafe;
        rebuild the current field from committed state without disconnecting.
        """
        context=self.native
        intent=context.get('intent')
        if intent is not None and intent['state']=='ISSUED':
            intent['state']='CANCELLED'
        self.cancel_map_drag()
        self.native=None
        self.close_interaction()
        rows=self.store.load_encounters(self.character['id'],self.field.id)
        npc_rows=self.store.ensure_npcs(self.character['id'],self.field.id)
        load=map_change(self.character)
        population=batch(self.player_id,self.population(self.character,rows,npc_rows),entering=True)
        self.install_encounters(rows)
        self.install_npcs(npc_rows)
        self.pending=dict(kind='committed_return',field=self.field,
                          deadline=self.clock()+TRAVEL_TIMEOUT)
        self.ready=False
        self._prepare_population_effects(self.character)
        self.log(f'native_close_recovered epoch={context["epoch"]} map={self.field.id}')
        self.send(load)
        self.send(population)

    def sync_speed(self):
        bonus=3*(1+self.motion_mode)*(self.speed_multiplier-1)
        delta=bonus-self.speed_bonus
        if delta:
            self.send(batch(self.player_id,[movement_speed_delta(self.player_id,delta)]))
        self.speed_bonus=bonus

    def open_native(self,npc_id):
        if not self.native_enabled: return self.open_interaction(npc_id)
        if self.native is not None:
            if self.native['state']=='OPEN':
                self.close_native('현재 대화를 닫은 뒤 NPC를 다시 선택하세요.')
            else:
                self.say('대화창이 닫히면 NPC를 다시 선택하세요.')
            return False
        row=self.npcs.get(npc_id)
        c=self.character
        if (row is None or row['npc_key'] not in NPC_REVISIONS or
                row['config_revision']!=NPC_REVISIONS[row['npc_key']] or
                not self.ready or self.pending or self.held_item is not None or
                c['battle_mode']!=0 or c['map']!=row['map'] or
                math.hypot(c['x']-row['x'],c['y']-row['y'])>192):
            self.say('대상 NPC 가까이에서 빈손·평화 상태로 대화하세요.')
            return False
        action_key,verb,notice=self._native_choice(row)
        opening=native_menu_open(self.player_id,npc_id,action_key)
        self.close_interaction()
        self.native_epoch+=1
        self.native=dict(state='OPEN',phase='WAIT_SELECTION',owner_id=c['id'],
                         npc_key=row['npc_key'],wire_id=npc_id,map=c['map'],
                         config_revision=row['config_revision'],
                         epoch=self.native_epoch,revision=c['revision'],
                         action_key=action_key,verb=verb,notice=notice,
                         provided={'#init'},intent=None,
                         expires=self.clock()+NATIVE_DIALOG_SECONDS)
        self.shop=None
        self.send(opening)
        return True

    def _native_token(self):
        if len(self.native_used_tokens)>=4096:
            raise ProtocolError('native menu intent limit; reconnect')
        for _ in range(16):
            token=(secrets.randbits(31),secrets.randbits(31))
            if all(token) and token not in self.native_used_tokens:
                self.native_used_tokens.add(token)
                return token
        raise ProtocolError('native menu token collision; reconnect')

    def native_body_request(self,payload):
        if len(payload)<6: raise ProtocolError('invalid native body request')
        reader=ArchiveReader(payload[4:])
        if reader.read(1)!=b'\0': raise ProtocolError('invalid native body flag')
        key_bytes=reader.cstring()
        finish(reader)
        if not 0<len(key_bytes)<=64 or b'\0' in key_bytes:
            raise ProtocolError('invalid native body key')
        try: key=key_bytes.decode('cp949')
        except UnicodeDecodeError as exc: raise ProtocolError('invalid native body encoding') from exc
        if key.encode('cp949')!=key_bytes:
            raise ProtocolError('noncanonical native body key')
        context=self.native
        npc_id=context['wire_id'] if context else self.player_id
        if (context is None or context['state']!='OPEN' or
                not self._native_current(context) or
                self.character['revision']!=context['revision']):
            if context is not None and context['state']=='OPEN':
                self.close_native('대화가 만료됐습니다. NPC를 다시 선택하세요.')
            self.send(native_menu_release(self.player_id,npc_id))
            return
        if key in context['provided'] or key not in (context['action_key'],'닫기'):
            self.send(native_menu_release(self.player_id,npc_id))
            return
        if context['phase']!='WAIT_SELECTION':
            self.send(native_menu_release(self.player_id,npc_id))
            return
        context['provided'].add(key)
        if key==context['action_key'] and context['verb'] in ('buy','sell'):
            self._begin_shop_quote(context)
            self.send(native_menu_body(self.player_id,npc_id,key,
                                       source='void main(){DoSell();}' if context['verb']=='sell' else
                                              'void main(){DoBuy();}'))
            return
        if key==context['action_key'] and context['verb'] is not None:
            token=self._native_token()
            context['intent']=dict(token=token,owner_id=context['owner_id'],
                                   npc_key=context['npc_key'],wire_id=npc_id,
                                   map=context['map'],epoch=context['epoch'],
                                   key=key,verb=context['verb'],
                                   revision=context['revision'],
                                   expires=context['expires'],state='ISSUED')
            context['phase']='WAIT_INTENT'
            self.send(native_menu_body(self.player_id,npc_id,key,token=token))
        else:
            context['state']='CLOSING'
            context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
            self.send(native_menu_body(self.player_id,npc_id,key,
                                       notice=context['notice'] if key!='닫기' else None))

    def _native_reject_intent(self,context,notice):
        intent=context['intent']
        if intent is not None and intent['state']=='ISSUED':
            intent['state']='CANCELLED'
        context['state']='CLOSING'
        context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
        self.send(native_menu_release(self.player_id,context['wire_id'],notice))

    def native_intent_request(self,payload):
        if len(payload)!=12: raise ProtocolError('invalid native intent length')
        token=struct.unpack_from('<II',payload,4)
        if not all(1<=value<=0x7fffffff for value in token):
            raise ProtocolError('invalid native intent values')
        context=self.native
        if (context is None or context['state']!='OPEN' or
                context['phase']!='WAIT_INTENT'):
            return
        intent=context['intent']
        if intent is None or intent['state']!='ISSUED': return
        if token!=intent['token']:
            # An old connection/epoch token carries no menu identifier on the
            # wire. Ignore it so it cannot close a newer visible menu.
            return
        if (not self._native_current(context) or
                self.character['revision']!=intent['revision'] or
                self.clock()>=intent['expires'] or
                any((intent['owner_id']!=context['owner_id'],
                     intent['npc_key']!=context['npc_key'],
                     intent['wire_id']!=context['wire_id'],
                     intent['map']!=context['map'],
                     intent['epoch']!=context['epoch'],
                     intent['key']!=context['action_key'],
                     intent['verb']!=context['verb']))):
            self._native_reject_intent(context,'상태가 바뀌어 선택이 만료됐습니다. NPC를 다시 선택하세요.')
            return
        intent['state']='CONSUMED'
        context['state']='CLOSING'
        context['close_deadline']=self.clock()+NATIVE_CLOSE_SECONDS
        c=self.character
        try:
            if intent['verb']=='accept':
                updated,created=self.store.accept_quest(c['id'],intent['revision'],intent['wire_id'])
                effects=[]; drain=False
                notice=('닭고기 3개를 모아 다시 오세요.' if created else
                        '이미 수락했거나 완료한 임무입니다. !quest 로 확인하세요.')
            elif intent['verb']=='turnin':
                updated,consumed=self.store.turnin_quest(c['id'],intent['revision'],intent['wire_id'])
                effects=[]; drain=True
                for wire_id in consumed:
                    effects.extend((event(self.player_id,0x20,struct.pack('<IIIII',
                            UNASSIGNED_ID,UNASSIGNED_ID,MEAT_ID,1,self.player_id)),
                            event(self.player_id,0x22,struct.pack('<I',wire_id))))
                notice=f'닭고기 3개 납품 완료. 보상 {QUEST_REWARD}골드, 잔액 {updated["gold"]}골드.'
            elif intent['verb']=='reward':
                updated,item=self.store.claim_buckler(c['id'],intent['revision'],intent['wire_id'])
                effects=[live_item_add(self.player_id,item)]; drain=False
                notice='버클러 보상을 가방에 지급했습니다. 착용에는 힘 15가 필요합니다.'
            elif intent['verb']=='dagger':
                updated,item=self.store.claim_dagger(c['id'],intent['revision'],intent['wire_id'])
                effects=[live_item_add(self.player_id,item)];drain=False
                notice='대거 보상을 가방에 지급했습니다. 장착에는 힘 10과 검술 수준 1이 필요합니다.'
            else:
                raise ProtocolError('unknown native menu action')
        except SaveError as exc:
            intent['state']='FAILED'
            self.send(native_menu_release(self.player_id,context['wire_id'],str(exc)))
            return
        self.publish(updated)
        effects.extend((event(self.player_id,0x3c,cstring(notice)),
                        event(context['wire_id'],0x61)))
        self.send(batch(self.player_id,effects))
        if drain: self.drain_pending_loot()
        self.log(f'native_intent_committed verb={intent["verb"]} epoch={context["epoch"]}')

    def native_close_ack(self,payload):
        if len(payload)!=4: raise ProtocolError('invalid native close acknowledgement')
        context=self.native
        if context is None: return
        if context['phase']=='SHOP' and context['state']=='OPEN':
            # DoBuy and dialogue Exit have separate lifetimes.
            return
        intent=context.get('intent')
        if intent is not None and intent['state']=='ISSUED':
            intent['state']='CANCELLED'
        self.native=None
        self.invalidate_quote()

    def quest_command(self,argument):
        if argument in ('','status','상태'):
            quest,meat,pending=self.store.quest_status(self.character['id'])
            state='미수락' if quest is None else '진행 중' if quest['state']=='active' else '완료'
            self.say(f'닭고기 임무 {state}. 소지품 {meat}/3개, 미수령 전리품 {pending}개. 골드 {self.character["gold"]}.')
            if quest is not None and quest['state']=='completed':
                self.say('버클러 보상 수령 완료.' if self.store.buckler_reward_claimed(self.character['id']) else
                         '버클러 보상 수령 가능: 조교와 대화한 뒤 !quest reward (착용 힘 15).')
                self.say('대거 보상 수령 완료.' if self.store.dagger_reward_claimed(self.character['id']) else
                         '대거 보상 수령 가능: 조교와 대화한 뒤 !quest dagger (힘 10, 검술 1).')
            return
        npc=self._current_npc('K07/instructor')
        if npc is None: return
        c=self.character
        try:
            if argument in ('accept','수락'):
                updated,created=self.store.accept_quest(c['id'],c['revision'],npc['wire_id'])
                self.publish(updated)
                self.say('닭고기 3개를 모아 다시 오세요.' if created else '이미 수락했거나 완료한 임무입니다. !quest 로 확인하세요.')
            elif argument in ('turnin','납품','완료'):
                updated,consumed=self.store.turnin_quest(c['id'],c['revision'],npc['wire_id'])
                self.publish(updated)
                events=[]
                for wire_id in consumed:
                    events.extend((event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                                UNASSIGNED_ID,MEAT_ID,1,self.player_id)),
                                   event(self.player_id,0x22,struct.pack('<I',wire_id))))
                self.send(batch(self.player_id,events))
                self.say(f'닭고기 3개 납품 완료. 보상 {QUEST_REWARD}골드, 잔액 {c["gold"]}골드. 버클러는 !quest reward (착용 힘 15).')
                self.drain_pending_loot()
            elif argument in ('reward','보상'):
                updated,item=self.store.claim_buckler(c['id'],c['revision'],npc['wire_id'])
                self.publish(updated)
                self.send(batch(self.player_id,[live_item_add(self.player_id,item)]))
                self.say('버클러 보상을 가방에 지급했습니다. 착용에는 힘 15가 필요합니다.')
            elif argument in ('dagger','대거'):
                updated,item=self.store.claim_dagger(c['id'],c['revision'],npc['wire_id'])
                self.publish(updated)
                self.send(batch(self.player_id,[live_item_add(self.player_id,item)]))
                self.say('대거 보상을 가방에 지급했습니다. 장착에는 힘 10과 검술 수준 1이 필요합니다.')
            else:
                self.say('!quest accept / !quest / !quest turnin / !quest reward / !quest dagger 형식으로 입력하세요.')
        except SaveError as exc:
            self.say(str(exc))

    def shop_command(self,argument):
        npc=self._current_npc()
        if npc is None: return
        if (npc['npc_key'] not in POTION_MERCHANTS or
                (argument and NPC_ALIASES.get(argument.lower())!=npc['npc_key'])):
            self.say('가까운 약사와 대화한 뒤 shop kelly 또는 shop jamie를 입력하세요.')
            return
        c=self.character
        stacks=sorted((item for item in c['items'] if item['definition_id']==POTION_ID),
                      key=lambda item:(item['container'],item['slot'],item['wire_id']))
        partial=next((item for item in stacks if item['quantity']<5),None)
        capacity=5-partial['quantity'] if partial else (0 if stacks else 5)
        if not stacks and all(any(item['container']==0 and item['slot']==slot for item in c['items'])
                              for slot in range(42)):
            capacity=0
        maximum=min(capacity,c['gold']//POTION_BUY_UNIT)
        if maximum<1:
            self.invalidate_quote()
            self.say(f'구입 가능 수량이 없습니다. 잔액 {c["gold"]}골드, 포션 묶음 최대 5개입니다.')
            return
        try:
            stock_id=self.store.reserve_stock_id(c['id'],c['revision'])
        except SaveError as exc:
            self.say(str(exc)); return
        token=secrets.token_hex(4)
        self.interaction['quote']=dict(token=token,verb='buy',npc_key=npc['npc_key'],
            npc_wire_id=npc['wire_id'],revision=c['revision'],expires=self.clock()+INTERACTION_SECONDS,
            maximum=maximum,target_wire_id=partial['wire_id'] if partial else None,stock_wire_id=stock_id)
        self.say(f'{npc["display_name"]}: 포션 개당 {POTION_BUY_UNIT}골드, 최대 {maximum}개. 구매 확인: buy {token} 수량')

    def buy_command(self,argument):
        parts=argument.split()
        if (len(parts)!=2 or not (1<=len(parts[1])<=2) or
                not parts[1].isascii() or not parts[1].isdecimal()):
            self.say('!shop 켈리로 견적을 받은 뒤 !buy 견적번호 수량을 입력하세요.'); return
        token,quantity=parts[0],int(parts[1])
        c=self.character
        if self.store.trade_receipt(c['id'],token):
            self.say('이미 처리된 구매 견적입니다. 새 구매는 !shop 켈리로 시작하세요.'); return
        npc=self._current_npc()
        if npc is None: return
        quote=self.interaction['quote']
        if (npc['npc_key'] not in POTION_MERCHANTS or quote is None or
                quote['npc_key']!=npc['npc_key'] or quote['npc_wire_id']!=npc['wire_id'] or
                quote['verb']!='buy' or quote['token']!=token or
                quote['revision']!=c['revision'] or self.clock()>=quote['expires'] or
                not 1<=quantity<=quote['maximum']):
            self.say('구매 견적이 만료되었거나 수량이 올바르지 않습니다. !shop 켈리로 다시 확인하세요.'); return
        try:
            updated,effect,duplicate=self.store.buy_potion(c['id'],c['revision'],token,quantity,
                quote['target_wire_id'],quote['stock_wire_id'],npc['wire_id'],npc_key=npc['npc_key'])
        except SaveError as exc:
            self.invalidate_quote(); self.say(str(exc)); return
        self.publish(updated)
        if duplicate:
            self.say('이미 처리된 구매 견적입니다.'); return
        if effect['kind']=='refill':
            events=[event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                    UNASSIGNED_ID,POTION_ID,effect['before'],self.player_id)),
                    event(self.player_id,0x39,struct.pack('<II',effect['wire_id'],effect['after']))]
        else:
            events=[live_item_add(self.player_id,effect)]
        self.send(batch(self.player_id,events))
        self.say(f'포션 {quantity}개 구매 완료. 잔액 {c["gold"]}골드.')

    def sell_command(self,argument):
        c=self.character
        if self.store.trade_receipt(c['id'],argument):
            self.say('이미 처리된 판매 견적입니다. 새 판매는 NPC에게 다시 문의하세요.'); return
        npc=self._current_npc()
        if npc is None: return
        key=npc['npc_key']
        if argument in ('닭고기','meat') and key=='K07/food':
            definition,unit=MEAT_ID,MEAT_SELL_UNIT
        elif argument in ('포션','potion') and key=='K07/pharmacist':
            definition,unit=POTION_ID,POTION_SELL_UNIT
        else:
            definition=unit=None
        if definition is not None:
            rows=sorted((item for item in c['items'] if item['definition_id']==definition
                         and item['container'] in (0,2)),
                        key=lambda item:(item['container'],item['slot'],item['wire_id']))
            if not rows:
                self.say('판매할 아이템이 없습니다.'); return
            item=rows[0]
            token=secrets.token_hex(4)
            self.interaction['quote']=dict(token=token,verb='sell',npc_key=key,
                npc_wire_id=npc['wire_id'],revision=c['revision'],expires=self.clock()+INTERACTION_SECONDS,
                wire_id=item['wire_id'],quantity=item['quantity'])
            self.say(f'{npc["display_name"]}: {item["quantity"]}개 묶음 전체 {unit*item["quantity"]}골드. 판매 확인: !sell {token}')
            return
        quote=self.interaction['quote']
        if (quote is None or quote['verb']!='sell' or quote['token']!=argument or
                quote['npc_key']!=key or quote['revision']!=c['revision'] or
                self.clock()>=quote['expires']):
            self.say('판매 견적이 만료되었습니다. !sell 닭고기 또는 !sell 포션으로 다시 확인하세요.'); return
        try:
            updated,item,duplicate=self.store.sell_item(c['id'],c['revision'],argument,key,
                quote['wire_id'],quote['quantity'],npc['wire_id'])
        except SaveError as exc:
            self.invalidate_quote(); self.say(str(exc)); return
        self.publish(updated)
        if duplicate:
            self.say('이미 처리된 판매 견적입니다.'); return
        self.send(batch(self.player_id,[
            event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,
                                                 item['definition_id'],item['quantity'],self.player_id)),
            event(self.player_id,0x22,struct.pack('<I',item['wire_id']))]))
        self.say(f'{item["quantity"]}개 묶음 판매 완료. 잔액 {c["gold"]}골드.')
        self.drain_pending_loot()

    def show_map(self):
        if self.pending or not self.ready:
            return
        if self.holding_equipment():
            self.say('장비를 먼저 놓거나 취소하세요.')
            return
        self.cancel_map_drag()
        self.close_native(discard=True)
        self.close_interaction()
        self.send(open_map(self.player_id))
        self.log(f"map_open_sent item={map_item_id(self.character)} field={self.field.id}")

    def use_potion(self,wire_id):
        if self.held_item is not None:
            if not self.holding_equipment(): self.cancel_map_drag()
            self.say('아이템을 놓은 뒤 포션을 다시 사용하세요.')
            return
        if self.pending or not self.ready:
            self.say('아이템을 놓은 뒤 포션을 사용하세요.')
            return
        item=next((row for row in self.character['items'] if row['wire_id']==wire_id
                   and row['definition_id']==191 and row['container'] in (0,2)),None)
        if item is None:
            self.say('소유한 포션만 사용할 수 있습니다.')
            return
        committed,remaining=self.store.consume_potion(self.character['id'],
                                                      self.character['revision'],wire_id)
        self.publish(committed)
        # Original event 0x39 changes nonzero quantity but never detaches a
        # zero-count object. The sentinel clears all cursor references before
        # event 0x22 runs the native inventory detach/destructor path.
        events=[event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,
                      UNASSIGNED_ID,191,item['quantity'],self.player_id))]
        if remaining:
            events.append(event(self.player_id,0x39,struct.pack('<II',wire_id,remaining)))
        else:
            events.append(event(self.player_id,0x22,struct.pack('<I',wire_id)))
        events.append(health(self.player_id,self.character['hp']))
        self.send(batch(self.player_id,events))
        self.log(f'potion_used item={wire_id} remaining={remaining} hp={self.character["hp"]}')
        if remaining==0: self.drain_pending_loot()

    def drain_pending_loot(self):
        if not self.ready or self.pending or self.held_item is not None:
            return 0
        character,grants=self.store.materialize_pending_loot(
            self.character['id'],self.character['revision'],max_items=1)
        self.publish(character)
        for item in grants:
            self.send(batch(self.player_id,[live_item_add(self.player_id,item)]))
            self.log(f'loot_materialized item={item["wire_id"]} slot={item["slot"]}')
        return len(grants)

    def teleport(self,argument,relative=False):
        """Explicit exploration cheat; skips paths, not the field/READY barrier.

        Arbitrary in-bounds destinations can be walls. A session-only return
        point lets the user undo a jump; no original portal topology is inferred.
        """
        parts=argument.lower().split()
        c=self.character
        if not relative and parts in (['back'],['복귀'],['취소']):
            if self.teleport_origin is None or self.teleport_origin[0]!=self.field.id:
                self.say('이 지도에서 돌아갈 순간이동 이전 위치가 없습니다.')
                return
            point=self.teleport_origin[1:]
        elif relative:
            if not 1<=len(parts)<=2 or parts[0] not in JUMP_DIRECTIONS:
                self.say('jump e / jump w / jump n / jump s: 동/서/북/남으로 256 이동. jump e 500처럼 거리를 지정할 수 있습니다.')
                return
            distance=parts[1] if len(parts)==2 else '256'
            if not (distance.isascii() and distance.isdecimal() and 1<=len(distance)<=5
                    and 1<=int(distance)<=max(self.field.extent)):
                self.say(f'점프 거리는 1~{max(self.field.extent)} 사이의 정수입니다.')
                return
            dx,dy=JUMP_DIRECTIONS[parts[0]]
            point=(c['x']+dx*int(distance),c['y']+dy*int(distance),c['z'])
        else:
            if len(parts) not in (2,3) or any(not (s.isascii() and s.isdecimal() and
                                                  1<=len(s)<=5) for s in parts):
                self.say('tp x y [z]: 지정 좌표로 순간이동 / tp back: 직전 위치 복귀 / where: 현재 좌표. x y z에는 숫자를 입력하세요.')
                return
            point=tuple(map(int,parts))
            if len(point)==2: point+=c['z'],
        if not self.field.contains(*point):
            self.say(f'현재 지도 범위: X 0~{self.field.width-1}, Y 0~{self.field.height-1}, 높이 0~8192. 이동하지 않았습니다.')
            return
        if point==(c['x'],c['y'],c['z']):
            self.say('이미 그 위치에 있습니다.')
            return
        self.travel(self.field,local=True,teleport_entry=point)

    def travel(self,destination,direction=0,local=False,edge_transition=False,teleport_entry=None,portal=None):
        if self.holding_equipment():
            self.say('장비를 먼저 놓거나 취소한 뒤 이동하세요.')
            return False
        if self.pending:
            return False
        if not self.ready:
            self.say('필드 입장 처리가 끝난 뒤 다시 이동하세요.')
            return False
        self._tick_cat_effect()
        if destination.id==self.field.id and teleport_entry is None and portal is None:
            self.say('이미 이 지도에 있습니다.')
            return False
        destination=self.catalog.get(destination.id)  # Recheck the actual file.
        if portal is not None:
            if (edge_transition or teleport_entry is not None or
                    portal not in self.catalog.portals(self.field.id) or
                    portal.destination != destination.id or
                    not portal.contains(self.character['x'],self.character['y'],self.character['z'])):
                raise TravelError('현재 위치와 원본 포탈의 목적지가 일치하지 않습니다.')
            self.catalog.get(self.field.id)  # Recheck source bytes before any output.
            x,y,z=portal.point
        elif teleport_entry is not None:
            if (edge_transition or destination.id!=self.field.id or len(teleport_entry)!=3 or
                    any(type(v) is not int for v in teleport_entry) or
                    not destination.contains(*teleport_entry)):
                raise TravelError('순간이동은 현재 지도의 유효한 좌표만 지정할 수 있습니다.')
            x,y,z=teleport_entry
        elif edge_transition:
            x,y,z=self.catalog.crossing_point(self.field.id,destination.id,direction,
                                              self.character['x'],self.character['y'])
        else:
            x,y,z=destination.entry_point()
        candidate=dict(self.character,map=destination.id,x=x,y=y,z=z,battle_mode=0)
        rows=self.prepare_encounters(destination.id)
        npc_rows=self.store.ensure_npcs(self.character['id'],destination.id)
        # Finish validation/encoding before telling the client to discard its field.
        load=map_change(candidate,direction)
        corpse_rows=self.store.load_corpses(self.character['id'],destination.id,self.epoch_ms())
        population=batch(self.player_id,self.population(candidate,rows,npc_rows,corpse_rows),entering=True)
        self.cancel_map_drag()
        self.close_native(discard=True)
        self.close_interaction()
        self.pending=dict(kind='travel',character=candidate,rows=rows,npc_rows=npc_rows,
                          corpse_rows=corpse_rows,field=destination,
                          local_travel=local,
                          deadline=self.clock()+TRAVEL_TIMEOUT)
        if portal is not None:
            self.pending['portal_id']=portal.event_id
        if teleport_entry is not None:
            self.pending['teleport_origin']=(self.field.id,self.character['x'],self.character['y'],self.character['z'])
        self._prepare_population_effects(candidate)
        self.log(f"map_change_started from={self.character['map']} to={destination.id} x={x} y={y} z={z} edge={edge_transition}")
        # TCP ordering ensures the synchronous .fld loader runs before spawning.
        # Keep committed character/target intact until the entry follow-up arrives.
        self.send(load)
        self.send(population)
        return True

    def complete_travel(self):
        pending=self.pending
        candidate=pending['character']
        updated,_=self.store.complete_travel_with_effect(candidate,self.epoch_ms(),
                                                         force=self._effect_due())
        self.publish(updated)
        self.field=pending['field']
        self.install_encounters(pending['rows'],pending['corpse_rows'])
        self.install_npcs(pending['npc_rows'])
        self.teleport_origin=pending.get('teleport_origin')
        self.pending=None
        self.last_hit=-100.0
        self.last_heal=self.clock()
        self.last_edge=None
        self.portal_occupied=self.portals_at_position()
        self.log(f"map_change_committed map={self.field.id} x={candidate['x']} y={candidate['y']} z={candidate['z']}")
        if self.teleport_origin is not None:
            self.say(f"순간이동 완료: {self.field.id} ({candidate['x']}, {candidate['y']}, {candidate['z']}). tp back으로 직전 위치 복귀.")
        else:
            label='원본 포탈 이동' if 'portal_id' in pending else '로컬 여행' if pending['local_travel'] else '지도 이동'
            self.say(f'{self.field.id} {self.field.name or self.field.id} 진입 및 위치 저장 완료. {label}. exits로 연결 지도를 확인하세요.')

    def check_travel_timeout(self):
        if self.pending and self.clock()>=self.pending['deadline']:
            self.log(f"map_change_timeout destination={self.pending['field'].id} retained={self.character['map']}")
            raise ProtocolError('map entry timed out; reconnecting from committed location')

    def check_edge(self):
        if self.check_portal():
            return
        edge=self.field.edge(self.character['x'],self.character['y'])
        if edge is None:
            self.last_edge=None
            return
        edge_position=(edge,self.character['x']//32,self.character['y']//32)
        if not self.ready or self.last_edge in (edge,edge_position) or not self.field.neighbors[edge]:
            return
        if self.holding_equipment():
            self.last_edge=edge
            self.say('장비를 먼저 놓거나 취소한 뒤 지도 가장자리로 이동하세요.')
            return
        self.last_edge=edge
        if self.field.neighbors[edge]==self.field.id:
            self.say('이 방향은 같은 지도에 연결되어 있어 이동하지 않습니다.')
            return
        try:
            destination=self.catalog.get(self.field.neighbors[edge])
            self.travel(destination,edge,edge_transition=True)
        except TravelError as exc:
            # A different position on the same edge may have a valid opening.
            self.last_edge=edge_position
            self.say(str(exc))

    def portals_at_position(self):
        c=self.character
        return frozenset(p.event_id for p in self.catalog.portals(self.field.id)
                         if p.contains(c['x'],c['y'],c['z']))

    def check_portal(self):
        if not self.ready or self.pending:
            return bool(self.pending)
        occupied=self.portals_at_position()
        entered=occupied-self.portal_occupied
        self.portal_occupied=occupied
        if not entered:
            return bool(occupied)
        # Overlapping triggers are ambiguous. Require leaving before retrying,
        # including after cancellation, reconnect, or landing inside a portal.
        if len(occupied)!=1:
            self.say('이동 지점이 겹쳐 이동하지 않았습니다. 밖으로 나와 다시 접근하세요.')
            return True
        portal=next(p for p in self.catalog.portals(self.field.id) if p.event_id in entered)
        try:
            self.travel(self.catalog.get(portal.destination),portal=portal)
        except TravelError as exc:
            self.say(str(exc))
        return True

    def cancel_map_drag(self, force=False):
        if not self.held_item and not force:
            return
        item=self.held_item or next((row for row in self.character.get('items',[])
                                     if row['definition_id']==WORLD_MAP_ITEM),None)
        if item is None: return
        equipment_held=(item['definition_id'] in LOCAL_EQUIPMENT and item['container']==1)
        if equipment_held:
            try: fresh=self.store.get_by_id(self.character['id'])
            except SaveError as exc:
                raise ProtocolError('held equipment cannot be restored; reconnect') from exc
            if fresh is None:
                raise ProtocolError('held equipment owner disappeared; reconnect')
            current=next((row for row in fresh['items'] if row['wire_id']==item['wire_id']),None)
            if (fresh['revision']!=self.character['revision'] or current is None or
                    current['definition_id']!=item['definition_id'] or
                    (current['container'],current['slot'])!=(1,LOCAL_EQUIPMENT[item['definition_id']][0])):
                raise ProtocolError('held equipment changed; reconnect to recover')
        # 0x39 clears held flag, sentinel 0x20 clears all cursor references.
        events=[
            event(self.player_id,0x39,struct.pack('<II',item['wire_id'],item['quantity'])),
            event(self.player_id,0x20,struct.pack('<IIIII',UNASSIGNED_ID,UNASSIGNED_ID,
                                                item['definition_id'],item['quantity'],item.get('corpse_id',self.player_id)))]
        if equipment_held:
            # Native cached PassiveDefense stays low after 0x39+sentinel 0x20.
            # Same-slot 0x0e recomputes it without changing the committed row.
            events.append(event(self.player_id,0x0e,struct.pack('<IIBBBB',item['wire_id'],
                          UNASSIGNED_ID,0,1,item['slot'],3)))
        self.send(batch(self.player_id,events))
        self.map_held=False
        self.held_item=None
        if equipment_held: self.last_edge=None

    def corpse_stock_request(self,corpse_id):
        if not self.ready or corpse_id not in self.corpses:return
        if self.holding_equipment():
            self.say('장비를 먼저 놓거나 취소하세요.');return
        self.cancel_map_drag()
        self.close_native(discard=True)
        try:
            corpse=self.store.inspect_corpse(self.character['id'],self.character['revision'],
                                             corpse_id,self.epoch_ms())
        except SaveError as exc:
            self.open_corpse_id=None
            self.say(str(exc));return
        item=self.store.corpse_item(corpse)
        body=stock_body(corpse_id,item['wire_id'] if item else None,1 if item else 0,135)
        self.send(batch(self.player_id,[event(corpse_id,0x46,body[1:])]))
        self.open_corpse_id=corpse_id
        self.corpses[corpse_id]=corpse
        self.close_interaction()

    def place_corpse_item(self,item,other,operation,destination,slot,source,payload):
        held=self.held_item
        if (item!=held['wire_id'] or other!=UNASSIGNED_ID or operation!=0 or source!=1 or
                destination not in (0,2) or destination==0 and slot!=0 or
                destination==2 and slot>=21):
            self.cancel_map_drag();self.say('전리품은 가방 또는 빈 단축칸으로 옮기세요.');return
        try:
            updated=self.store.take_corpse_item(self.character['id'],self.character['revision'],
                held['corpse_id'],item,destination,slot,self.epoch_ms())
        except (SaveError,sqlite3.DatabaseError) as exc:
            self.cancel_map_drag()
            self.say(str(exc) if isinstance(exc,SaveError) else '전리품 저장에 실패했습니다. 시체에 그대로 남아 있습니다.')
            return
        self.publish(updated)
        self.held_item=None;self.map_held=False
        self.send(batch(self.player_id,[event(self.player_id,0x0e,payload)]))
        self.log(f'corpse_loot_taken corpse={held["corpse_id"]} item={item}')

    def place_equipment(self,item,other,operation,destination,slot,source,payload):
        held=self.held_item
        equipment_slot=LOCAL_EQUIPMENT[held['definition_id']][0]
        current=held['container']
        source_kind=1 if current==0 else 3
        if (item!=held['wire_id'] or other!=UNASSIGNED_ID or operation!=0 or
                source!=source_kind or destination not in (0,1) or
                (destination==0 and slot!=0) or (destination==1 and slot!=equipment_slot)):
            self.cancel_map_drag()
            self.say('장비는 가방과 해당 빈 장비 칸 사이에서만 옮길 수 있습니다.')
            return
        if (current,destination) in ((0,0),(1,1)):
            self.cancel_map_drag()
            return
        c=self.character
        if destination==0:
            used={row['slot'] for row in c['items'] if row['container']==0}
            target_slot=next((index for index in range(42) if index not in used),None)
            if target_slot is None:
                self.cancel_map_drag()
                self.say('가방이 가득 찼습니다. 공간을 만든 뒤 다시 해제하세요.')
                return
        else:
            target_slot=equipment_slot
        try:
            candidate=self.store.move_item(c['id'],c['revision'],item,
                                           (current,held['slot']),(destination,target_slot))
        except (SaveError,sqlite3.DatabaseError) as exc:
            self.cancel_map_drag()
            self.say(str(exc) if isinstance(exc,SaveError) else '장비 저장에 실패했습니다. 다시 시도하세요.')
            return
        self.publish(candidate)
        self.map_held=False
        self.held_item=None
        self.last_edge=None
        self.send(batch(self.player_id,[event(self.player_id,0x0e,payload)]))
        self.log(f'equipment_moved item={item} container={destination} slot={target_slot}')
        if destination==1: self.drain_pending_loot()

    def map_drag_packet(self, opcode, payload):
        expected={0x23e:25,0x232:17,0x230:13}[opcode]
        if len(payload)!=expected or payload[4]!=0:
            raise ProtocolError('invalid map drag packet')
        if not self.ready:
            return
        c=self.character; owned=map_item_id(c)
        items={row['wire_id']:row for row in c.get('items',[])}
        if opcode==0x23e:
            if self.holding_equipment():
                self.say('장비를 먼저 놓거나 취소하세요.')
                return
            source,held,kind,count,owner=struct.unpack_from('<IIIII',payload,5)
            if owner!=self.player_id and owner==self.open_corpse_id and self.held_item is None:
                try:
                    corpse=self.store.inspect_corpse(c['id'],c['revision'],owner,self.epoch_ms())
                    item=self.store.corpse_item(corpse)
                except SaveError as exc:
                    self.say(str(exc));return
                if (item and source==held==item['wire_id'] and kind==135 and count in (0,1)):
                    self.send(batch(self.player_id,[event(self.player_id,0x20,
                        struct.pack('<IIIII',source,held,135,1,owner))]))
                    self.held_item=item
                    return
            item=items.get(source)
            if (item and source==held and kind==item['definition_id']
                    and kind in (WORLD_MAP_ITEM,191,CHICKEN_MEAT_ITEM,BUCKLER_ID,DAGGER_ID)
                    and count in (0,item['quantity'])
                    and ((kind in LOCAL_EQUIPMENT and
                          (item['container']==0 or (item['container'],item['slot'])==(1,LOCAL_EQUIPMENT[kind][0]))) or
                         (kind not in LOCAL_EQUIPMENT and item['container'] in (0,2)))
                    and owner==self.player_id
                    and self.held_item is None):
                self.close_native(discard=True)
                self.send(batch(self.player_id,[event(self.player_id,0x20,payload[5:])]))
                self.held_item=dict(item)
                self.map_held=kind==WORLD_MAP_ITEM
                self.close_interaction()
                self.log(f'item_pickup kind={kind} item={source}')
                return
        elif opcode==0x232:
            item,other,operation,destination,slot,source=struct.unpack_from('<IIBBBB',payload,5)
            held=self.held_item
            if held and 'corpse_id' in held:
                self.place_corpse_item(item,other,operation,destination,slot,source,payload[5:])
                return
            if held and held['definition_id'] in LOCAL_EQUIPMENT:
                self.place_equipment(item,other,operation,destination,slot,source,payload[5:])
                return
            current=held['container'] if held else None
            source_kind=1 if current==0 else 2
            if (held and item==held['wire_id'] and other in (UNASSIGNED_ID,item)
                    and operation in (0,1) and source==source_kind
                    and (destination==0 or destination==2 and slot<21)):
                # The native bag auto-fills its first empty slot. Quick-use
                # slots are positional. Returning to the same slot is a cancel;
                # echoing a self-stack would incorrectly reduce its quantity.
                if destination==0:
                    occupied={row['slot'] for row in c['items'] if row['container']==0 and row['wire_id']!=item}
                    target_slot=next((index for index in range(42) if index not in occupied),None)
                else: target_slot=slot
                if target_slot is None:
                    self.cancel_map_drag(); return
                if (current,held['slot'])==(destination,target_slot):
                    self.cancel_map_drag()
                    return
                if other!=UNASSIGNED_ID:
                    self.cancel_map_drag()
                    return
                if (destination==0 and held['definition_id']==191 and any(
                        row['definition_id']==191 and row['wire_id']!=item and row['container']==0
                        for row in c['items'])):
                    self.cancel_map_drag(); return
                candidate=self.store.move_item(c['id'],c['revision'],item,
                                               (current,held['slot']),(destination,target_slot))
                self.publish(candidate)
                self.map_held=False; self.held_item=None
                self.send(batch(self.player_id,[event(self.player_id,0x0e,payload[5:])]))
                label='map_item_moved' if held['definition_id']==WORLD_MAP_ITEM else 'potion_item_moved'
                self.log(f'{label} item={item} container={destination} slot={target_slot}')
                if current==0 and destination==2: self.drain_pending_loot()
                return
        else:
            item,_count=struct.unpack_from('<II',payload,5)
            if item in items:
                # Never trust a requested count to delete the permanent map.
                self.cancel_map_drag(force=True)
                return
        self.cancel_map_drag(force=True)
        self.say('현재는 지도 아이템을 소지품과 단축칸 사이에서만 옮길 수 있습니다.')
        self.log(f'map_drag_rejected opcode=0x{opcode:04x}')

    def packet(self, opcode, payload):
        self.check_travel_timeout()
        if opcode==0x383:
            self.native_close_ack(payload)
            return True
        if self._expire_native():
            # This request preceded the newly sent population, so it cannot
            # acknowledge that population or modify the rebuilding field.
            return True
        if opcode==0x370:
            if len(payload)!=6: raise ProtocolError('invalid group request')
            # Original 0x1204 handler sends group(-1) AFTER installing the player.
            # It is an ordered readiness barrier, not a new invented ACK packet.
            if payload[4:]==b'\xff\xff':
                travel_committed=False
                if self.pending:
                    if self.pending['kind']=='committed_return':
                        self.pending=None
                    else:
                        self.complete_travel()
                        travel_committed=True
                if not travel_committed:
                    updated,generation=self.store.expire_cat(self.character['id'],
                        self.character['revision'],self.epoch_ms(),force=self._effect_due())
                    self.publish(updated)
                else:
                    generation=None  # Population reconciliation owns its removal.
                self.ready=True
                if self.pending_population_effects is not None:
                    self._finish_population_effects()
                elif generation is not None:
                    # Duplicate READY can be the first operation after expiry.
                    self._send_cat_remove(generation)
                self.drain_pending_loot()
                self._shop_wallet()
            return True
        if self.pending:
            # No character-relative replies while 0x21f has cleared the player.
            # TCP-ordered old movement/chat/actions cannot modify the candidate.
            self.log(f'map_change_ignored opcode=0x{opcode:04x}')
            return True
        if opcode==0x32c:
            if len(payload)!=8:raise ProtocolError('invalid container request')
            owner=struct.unpack_from('<I',payload,4)[0]
            if owner in self.corpses:self.corpse_stock_request(owner)
            elif self.native_shop_enabled:self.native_shop_request(payload)
            else:return False
            return True
        if self.native_shop_enabled and opcode==0x221:
            self.native_buy_request(payload)
            return True
        if self.native_shop_enabled and opcode==0x222:
            if not self.native_sell_enabled:
                raise ProtocolError('native sale is not enabled')
            self.native_sell_request(payload)
            return True
        c=self.character
        if not self.ready and opcode in (0x21c,0x239,0x231,0x21e):
            self.log(f'entry_not_ready opcode=0x{opcode:04x}')
            return True
        if opcode==0x226 and self.native_enabled:
            self.native_body_request(payload)
        elif opcode==0x242 and self.native_enabled:
            self.native_intent_request(payload)
        elif opcode in (0x23e,0x232,0x230):
            self.map_drag_packet(opcode,payload)
        elif opcode==0x24b:
            if len(payload)!=8: raise ProtocolError('invalid item information request')
            # Map name/type/quantity are already in the original resources and
            # entry packet. No extra server-side attributes are available.
            return any(row['wire_id']==struct.unpack_from('<I',payload,4)[0]
                       for row in c.get('items',[]))
        elif opcode==0x21c:
            x,y,z,battle_mode=parse_position(payload,self.field.extent)
            self.commit(dict(c,x=x,y=y,z=z,battle_mode=battle_mode))
            # This is the owning client's position report, not a teleport.
            # Echoing event 7 relocates its already-moving player (0x43d710).
            self.check_edge()
        elif opcode==0x239:
            if len(payload)!=16: raise ProtocolError('invalid movement completion')
            x,y,z=struct.unpack_from('<iii',payload,4)
            if not self.field.contains(x,y,z):
                raise ProtocolError('movement outside local field')
            if (x,y,z)==(c['x'],c['y'],c['z']):
                self.check_edge()
                return True
            self.commit(dict(c,x=x,y=y,z=z))
            self.log(f'position_saved x={x} y={y} z={z}')
            self.check_edge()
        elif opcode==0x231:
            action=parse_action(payload,self.field.extent)
            if (action['kind']==2 and len(action['args'])==1 and action['args'][0][0]==5
                    and action['args'][0][1] in self.corpses):
                # Native action2 opens its own corpse panel after approach;32c
                # requests the bag. Do not replay the owning player's action.
                return True
            if (action['kind']==2 and len(action['args'])==1 and
                    action['args'][0][0]==5 and action['args'][0][1] in self.npcs):
                # Original peaceful, empty-hand protected-NPC click forms
                # action 2. A guarded runtime may receive the native menu.
                self.open_native(action['args'][0][1])
                return True
            if action['kind']==USE_ITEM_ACTION:
                if action['args']==[(7,CAT_ABILITY)] and not action['path'] and action['motion_mode']==0:
                    self.cast_cat()
                    return True
                # 0x42bf55 -> 0x47da30 -> 0x47b1d0: right-click immediate item
                # use sends action 4 with one typed object ID. Never echo an
                # unimplemented item action or apply its position/path to saves.
                if action['args']==[(5,map_item_id(c))]:
                    self.show_map()
                elif (len(action['args'])==1 and action['args'][0][0]==5 and
                      any(row['wire_id']==action['args'][0][1] and row['definition_id']==191
                          for row in c.get('items',[]))):
                    self.use_potion(action['args'][0][1])
                elif (len(action['args'])==1 and action['args'][0][0]==5 and
                      any(row['wire_id']==action['args'][0][1] and row['definition_id']==CHICKEN_MEAT_ITEM
                          for row in c.get('items',[]))):
                    self.say('닭고기 사용 효과는 아직 복원되지 않았습니다. 소지품에 보관할 수 있습니다.')
                else:
                    self.say('이 아이템의 사용은 아직 복원되지 않았습니다. 소지품의 지도를 우클릭하세요.')
                    self.log('item_use_rejected')
                return True
            if action['kind']==9:
                if action['motion_mode'] in (0,1):
                    self.motion_mode=action['motion_mode']
                    self.sync_speed()
                self.commit(dict(c,x=action['x'],y=action['y']))
                # Local movement starts at 0x47adca before 0x47addb sends it.
                # Event 14 is an instruction, not an ACK: 0x448670/0x484600
                # replace the active path and re-enter movement. Never replay
                # that instruction on the owning client. This is a solo field;
                # future observer clients would still need movement broadcasts.
                endpoint=action['path'][-1] if action['path'] else (action['x'],action['y'])
                self.log(f"movement_observed x={action['x']} y={action['y']} "
                         f"path_points={len(action['path'])} end_x={endpoint[0]} end_y={endpoint[1]}")
                self.check_edge()  # Actual start of this action, not its future endpoint.
                return True
            # Only a current owned encounter can be attacked. No owner's
            # action is echoed: event 14 would replay an already-started action.
            if (action['kind']==1 and len(action['args'])==1 and
                    action['args'][0][0]==5 and action['args'][0][1] in self.targets):
                if any(item['definition_id']==DAGGER_ID and item['container']==1 for item in c['items']) and (
                        action['motion_mode']!=0 or action['path']):
                    self.say('먼저 가까운 바닥으로 이동해 멈춘 뒤 대상을 다시 선택하세요.')
                    return True
                self.attack(action['args'][0][1])
                return True
            self.say('이 행동은 아직 복원되지 않았습니다.')
            self.log(f"action_rejected kind={action['kind']}")
        elif opcode==0x21e:
            if len(payload)!=6 or payload[4]!=0 or payload[5] not in (0,1):
                raise ProtocolError('invalid motion mode')
            self.send(batch(self.player_id,[event(self.player_id,0x0d,payload[5:6])]))
            self.motion_mode=payload[5]
            self.sync_speed()
        elif opcode==0x238:
            if len(payload)!=6 or payload[4]!=0 or payload[5] not in (0,1):
                raise ProtocolError('invalid player-attack preference')
            # Native P toggles a PvP preference, separate from C's 0x21c
            # combat/peace mode. This solo field has no PvP peers.
            self.log(f'pvp_mode_observed enabled={payload[5]}')
        elif opcode in (0x320,0x228):
            r=ArchiveReader(payload[4:])
            try: text=r.cstring().decode('cp949')
            except UnicodeDecodeError as exc: raise ProtocolError('invalid chat encoding') from exc
            finish(r)
            self.command(text.strip())
        else:
            return False
        return True

    def command(self,text):
        if self.pending: return
        parts=text.lstrip('!/').split(maxsplit=1)
        cmd=parts[0].lower() if parts else ''
        argument=parts[1].strip() if len(parts)>1 else ''
        if self.native is not None and (cmd in ('talk','대화','shop','상점','buy','구입',
                                               'sell','판매') or
                cmd in ('quest','임무') and argument not in ('','status','상태')):
            self.close_native('대화창을 닫은 뒤 명령을 다시 입력하세요.')
            return
        if not self.ready and cmd in ('tp','teleport','텔레포트','순간이동','jump','점프','speed','속도','go','이동','travel','여행','attack','공격','heal','회복','home','귀환','train','훈련','loot','전리품',
                                       'talk','대화','quest','임무','shop','상점','buy','구입','sell','판매'):
            self.say('필드 입장 처리가 끝난 뒤 다시 시도하세요.')
            return
        if (self.held_item is not None and
                (cmd in ('shop','상점','buy','구입','sell','판매') or
                 cmd in ('quest','임무') and argument not in ('','status','상태'))):
            if self.holding_equipment():
                self.say('장비를 먼저 놓거나 취소한 뒤 요청하세요.')
                return
            self.cancel_map_drag()
            self.close_interaction()
            self.say('아이템 집기를 취소했습니다. NPC와 다시 대화한 뒤 요청하세요.')
            return
        if cmd in ('help','도움'):
            self.say('채팅에 영어 소문자로 입력하세요. ! 없이 사용 가능하며 기존 !명령과 한글 별칭도 지원합니다.')
            self.say('I 소지품에서 지도 우클릭 / map: 원본 지도 창 열기. 돋보기로 확대합니다.')
            self.say('save 저장 / where 위치 / stats 기록 / attack 가까운 상대 공격 / heal 회복 / home 시작점 / loot 전리품 확인')
            self.say('exits 연결 지도 / go k08 인접 이동 / maps outdoor 또는 maps special 지도 목록 / travel k09 로컬 여행')
            self.say('portals 현재 지도의 원본 포탈 좌표. 해당 영역에 걸어 들어가면 이동합니다.')
            self.say('speed 1~4 이동속도 치트 / speed reset 기본속도 / 재접속하면 초기화됩니다.')
            self.say('jump e/w/n/s 동/서/북/남으로 256 이동 / jump e 500 거리 지정 / tp 6000 2000 좌표 이동 / tp back 복귀')
            self.say('talk instructor / quest accept / quest turnin / quest reward 버클러 / talk kelly → shop kelly / talk olga → sell meat')
            self.say('문트: travel l12 / 약국 제이미 (3440,1872), talk jamie → shop jamie / 입구 북쪽 닭·쥐 로컬 사냥 구역')
            self.say('K 스킬창에서 고양이의 영혼을 자기에게 사용: MP15, 30초, 성공 시 영혼 XP+10. 훈련 반격 감소는 로컬 규칙입니다.')
        elif cmd in ('map','지도'):
            self.show_map()
        elif cmd in ('tp','teleport','텔레포트','순간이동','jump','점프'):
            self.teleport(argument,relative=cmd in ('jump','점프'))
        elif cmd in ('speed','속도'):
            if not argument:
                self.say(f'현재 이동속도 {self.speed_multiplier}배. speed 1~4 / speed reset 기본값. 재접속 시 초기화.')
                return
            value=argument.lower()
            if value in ('reset','off','기본','초기화'): value='1'
            if value not in ('1','2','3','4'):
                self.say('speed 1, speed 2, speed 3, speed 4 또는 speed reset을 입력하세요.')
                return
            self.speed_multiplier=int(value)
            self.sync_speed()
            self.say(f'이동속도 {self.speed_multiplier}배 적용. 걷기·달리기에 적용되며 재접속하면 기본값입니다.')
            self.log(f'movement_speed multiplier={self.speed_multiplier} mode={self.motion_mode}')
        elif cmd in ('exits','출구'):
            self.say(f'{self.field.id} {self.field.name} - 연결 지도:')
            for line in self.catalog.exits(self.field.id) or ['연결된 지도가 없습니다. home으로 귀환하세요.']:
                self.say(line)
        elif cmd in ('portals','포탈'):
            rows=self.catalog.portals(self.field.id)
            if not rows:
                self.say('이 지도에는 확인된 무조건 이동 포탈이 없습니다.')
            for p in rows:
                l,t,r,b=p.rectangle
                self.say(f'포탈 {p.event_id}: ({(l+r)//2}, {(t+b)//2}) 주변 → {p.destination} {p.point}. 영역에 걸어 들어가세요.')
        elif cmd in ('go','이동'):
            if not argument:
                self.say('go k08 또는 go s 형식으로 입력하세요. exits로 연결 지도를 확인하세요.')
                return
            try:
                destination,direction=self.catalog.resolve(self.field.id,argument)
                self.travel(destination,direction)
            except TravelError as exc:
                self.say(str(exc))
        elif cmd in ('maps','지도목록'):
            parts=argument.split()
            if len(parts)>2 or (parts and parts[0] not in ('야외','outdoor','특수','special')):
                self.say('maps outdoor 1 또는 maps special 1 형식으로 입력하세요.'); return
            category='special' if parts and parts[0] in ('특수','special') else 'outdoor'
            page_text=parts[1] if len(parts)==2 else '1'
            if not (page_text.isascii() and page_text.isdecimal() and 1<=len(page_text)<=2):
                self.say('지도 목록 페이지는 1부터 지정하세요.'); return
            page=int(page_text)
            rows=self.catalog.list_maps(category)
            total=(len(rows)+MAP_PAGE_SIZE-1)//MAP_PAGE_SIZE
            if not 1<=page<=total:
                self.say(f'지도 목록은 1~{total}페이지입니다.'); return
            segment=rows[(page-1)*MAP_PAGE_SIZE:page*MAP_PAGE_SIZE]
            title='야외' if category=='outdoor' else '특수'
            labels=' / '.join(f'{row.id} {row.name or MAP_NAME_FALLBACK.get(row.id,row.id)}'
                              for row in segment)
            self.say(f'{title} 지도 {page}/{total}: {labels}')
            self.say('원본 방향 연결은 exits / go, 로컬 여행은 travel 지도id / 복귀는 home. 특수 목록: maps special 1')
        elif cmd in ('travel','여행'):
            if not argument:
                self.say('travel k09 또는 travel old처럼 입력하세요. maps outdoor / maps special로 확인하세요.'); return
            try:
                self.travel(self.catalog.get(argument),local=True)
            except TravelError as exc:
                self.say(str(exc))
        elif cmd in ('save','저장'):
            self.save(); self.say('캐릭터와 현재 위치를 저장했습니다.')
        elif cmd in ('where','위치'):
            c=self.character; self.say(f"{c['map']} ({c['x']}, {c['y']}, {c['z']})")
        elif cmd in ('stats','기록'):
            c=self.character; self.say(f"훈련 경험치 {c['experience']} / 처치 {c['kills']} / 생명력 {c['hp']} / 골드 {c['gold']}")
        elif cmd in ('talk','대화'):
            self.talk(argument)
        elif cmd in ('quest','임무'):
            self.quest_command(argument)
        elif cmd in ('shop','상점'):
            self.shop_command(argument.lower())
        elif cmd in ('buy','구입'):
            self.buy_command(argument)
        elif cmd in ('sell','판매'):
            self.sell_command(argument.lower())
        elif cmd in ('attack','공격'):
            self.attack()
        elif cmd in ('loot','전리품'):
            if self.holding_equipment():
                self.say('장비를 먼저 놓거나 취소한 뒤 전리품을 수령하세요.')
                return
            granted=self.drain_pending_loot()
            self.say('이전 버전의 미수령 전리품을 가방에 지급했습니다.' if granted else
                     '시체를 클릭해 열고, 아이템을 집어 가방이나 빈 단축칸에 놓으세요.')
        elif cmd in ('heal','회복'):
            self.heal()
        elif cmd in ('home','귀환'):
            if self.holding_equipment():
                self.say('장비를 먼저 놓거나 취소한 뒤 귀환하세요.')
                return
            if self.field.id!='K07':
                try: self.travel(self.catalog.get('K07'),local=True)
                except TravelError as exc: self.say(str(exc))
                return
            candidate=dict(self.character,x=4208,y=3696,z=0,battle_mode=0)
            reply=batch(self.player_id,[position(candidate)])
            self.cancel_map_drag()
            self.close_native(discard=True)
            self.close_interaction()
            self.commit(candidate)
            self.last_edge=None
            self.portal_occupied=self.portals_at_position()
            self.send(reply)
            self.say('스피노 시작점으로 돌아왔습니다.')
        elif cmd in ('train','훈련'):
            self.say(f'현재 살아 있는 훈련 상대 {len(self.targets)}마리. 쓰러진 상대는 8초 뒤 같은 자리에서 나타납니다.')
        elif text.startswith(('!','/')):
            self.say('지원 명령은 help로 확인하세요.')
        else:
            self.say(f"{self.character['name']}: {text[:120]}")

    def attack(self, target_id=None, action_position=None):
        if self.native is not None:
            self.close_native('대화창을 닫은 뒤 다시 공격하세요.')
            return
        if self.holding_equipment():
            self.say('장비를 먼저 놓거나 취소한 뒤 공격하세요.')
            return
        if self.pending or not self.ready: return
        self._tick_cat_effect()
        now=self.clock()
        if now-self.last_hit<0.75: return
        c=self.character
        old_sword=c['knowledge_xp'][18]
        if target_id is None:
            nearby=[row for row in self.targets.values() if
                    math.hypot(c['x']-row['x'],c['y']-row['y'])<=192]
            target=min(nearby,key=lambda row:(math.hypot(c['x']-row['x'],c['y']-row['y']),
                                             row['spawn_key'])) if nearby else None
        else: target=self.targets.get(target_id)
        if target is None:
            self.say('가까운 훈련 상대가 없습니다. 쓰러진 상대는 8초 뒤 나타납니다.'); return
        # The action packet's x/y are observations, never teleport authority.
        if math.hypot(c['x']-target['x'],c['y']-target['y'])>192:
            self.say('훈련 상대 가까이 이동하세요.'); return
        maximum=max(30,c['base_levels'][3]*4)
        preview=dict(c,map='K07',x=4208,y=3696,z=0,battle_mode=0,hp=max(1,maximum//2))
        map_change(preview)  # Validate committed-return wire before the SQL mutation.
        spawn(preview)
        character,updated,damage,new_item,collapsed=self.store.resolve_attack(
            c['id'],c['revision'],target['wire_id'],target['revision'],self.epoch_ms())
        self.publish(character)
        self.last_hit=now
        if updated['state']=='cooldown':
            self.targets.pop(target['wire_id'],None)
            self.cooldowns[updated['spawn_key']]=(updated['generation'],
                updated['respawn_due_epoch_ms'],now+RESPAWN_SECONDS)
            self.corpses.update({row['wire_id']:row for row in
                self.store.load_corpses(c['id'],self.field.id,self.epoch_ms())})
        else:
            self.targets[target['wire_id']]=self.target_snapshot(updated)
        if collapsed:
            self.close_native(discard=True)
            self.close_interaction()
            rows=self.store.ensure_encounters(c['id'],'K07')
            npc_rows=self.store.ensure_npcs(c['id'],'K07')
            self.field=self.catalog.get('K07')
            self.portal_occupied=self.portals_at_position()
            self.install_encounters(rows)
            self.install_npcs(npc_rows)
            self.pending=dict(kind='committed_return',field=self.field,
                              deadline=self.clock()+TRAVEL_TIMEOUT)
            self.ready=False
            self._prepare_population_effects(self.character)
            self.send(map_change(self.character))
            self.send(batch(self.player_id,self.population(self.character,rows,npc_rows),entering=True))
            self.log(f'combat_collapse target={target["wire_id"]} hp={self.character["hp"]}')
            return
        events=[combat_hit(target,self.player_id,updated['prior_hp'],damage)]
        if updated['state']=='cooldown':
            events.append(combat_death(target,self.player_id))
            result=f"{target['name']} 처치. 훈련 경험치 +10. 시체를 클릭한 뒤 아이템을 가방으로 옮기세요."
        else:
            # HP comes from the committed transaction. Display the counter hit
            # then let the remote animal finish flinching before its attack.
            events.append(combat_hit(character,target['wire_id'],
                character['hp']+updated['counter_damage'],updated['counter_damage']))
            self.counter_attacks.append((now+0.35,target['wire_id'],updated['revision']))
            result=f"피해 {damage} / 상대 생명력 {updated['hp']} / 내 생명력 {character['hp']}"
        if character['knowledge_xp'][18]!=old_sword:
            events=[entry for entry in events if entry[:5]!=struct.pack('<IB',self.player_id,0x19)]
            events.extend((sword_experience(self.player_id,character['knowledge_xp'][18]),
                           health(self.player_id,character['hp']),mana(self.player_id,character['mp'])))
        self.send(batch(self.player_id,events)); self.say(result)
        self.log(f"training_hit target={target['wire_id']} damage={damage} kills={character['kills']}")

    def heal(self):
        if self.holding_equipment():
            self.say('장비를 먼저 놓거나 취소한 뒤 회복하세요.')
            return
        if self.pending or not self.ready: return
        updated=self.store.heal_resources(self.character['id'],self.character['revision'])
        self.publish(updated)
        self.send(batch(self.player_id,[health(self.player_id,updated['hp']),
                                        mana(self.player_id,updated['mp'])]))
        self.say('생명력과 MP를 회복했습니다.')

    def tick(self):
        self.check_travel_timeout()
        self._expire_native()
        self._expire_interaction()
        if self.pending or not self.ready: return
        self._tick_cat_effect()
        now=self.clock()
        due=[row for row in self.counter_attacks if row[0]<=now]
        self.counter_attacks=[row for row in self.counter_attacks if row[0]>now]
        for _,identity,revision in due:
            target=self.targets.get(identity)
            if target and target['revision']==revision:
                self.send(batch(self.player_id,[creature_attack(target,self.player_id)]))
        visible={row['wire_id']:row for row in
            self.store.load_corpses(self.character['id'],self.field.id,self.epoch_ms())}
        for identity in list(self.corpses):
            if identity not in visible and identity!=self.open_corpse_id and (
                    not self.held_item or self.held_item.get('corpse_id')!=identity):
                self.corpses.pop(identity)
                self.send(batch(self.player_id,[event(self.player_id,0x22,struct.pack('<I',identity))]))
        # Commit a due persistent heal before changing session-only respawn
        # state. A failed SQLite write must leave target and timers untouched.
        if not self.holding_equipment() and now-self.last_heal>=10 and now-self.last_hit>=10:
            maximum=max(30,self.character['base_levels'][3]*4)
            if self.character['hp']<maximum:
                candidate=dict(self.character,hp=min(maximum,self.character['hp']+5))
                self.commit(candidate)
                self.last_heal=now
                self.send(batch(self.player_id,[health(self.player_id,self.character['hp'])]))
            else:
                self.last_heal=now
        for key,(generation,due,deadline) in list(self.cooldowns.items()):
            if now<deadline: continue
            # The monotonic deadline caps an OS-clock rollback's extra wait.
            row=self.store.respawn_encounter(self.character['id'],key,generation,due,
                                             max(self.epoch_ms(),due))
            self.cooldowns.pop(key,None)
            target=self.target_snapshot(row)
            self.targets[row['wire_id']]=target
            self.send(batch(self.player_id,[spawn(target,live=True)]))
        if self.held_item is None: self.drain_pending_loot()
