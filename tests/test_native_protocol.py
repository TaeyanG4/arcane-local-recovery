"""Compatibility tests against the original x86 serializers, with no game UI."""
import struct
import unittest

from arcane.arcane_protocol import ProtocolError
from native_codec import NativeCodec, OBJ
from arcane.world_protocol import (ITEMS, SCHEMA, NPC_SCHEMA, map_change, map_item_id,
                            map_inventory, player_fields, serialize_player, serialize_live_creature,
                            spawn, parse_action)
from test_local_world import APPEARANCE
from arcane.character_store import NPC_CONFIG
from arcane.local_world import LocalWorld


class NativeProtocolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls): cls.codec=NativeCodec()

    def character(self, sex=0, hair=9):
        appearance=list(APPEARANCE); appearance[4]=sex; appearance[5]=hair
        return dict(id=7,object_id=1000007,slot=0,name='아케인Test',map='K07',x=4208,y=3696,
                    z=8,battle_mode=1,hp=60,appearance=appearance)

    def native_character(self,c):
        fields,strings=player_fields(c,c.get('npc',False))
        schema=NPC_SCHEMA if c.get('npc') else SCHEMA
        sizes={f['offset']:f['size'] for f in schema if not f['string']}
        values={offset:(value,sizes[offset]) for offset,value in fields.items() if offset in sizes}
        if not c.get('npc'):
            values.update({0x40c8:OBJ+0x6900,0x40cc:42,0x4298:OBJ+0x6a00,0x429c:21,
                           })
            inventory=c.get('items') or [dict(wire_id=map_item_id(c),definition_id=803,
                                              quantity=1,container=c.get('map_container',0),
                                              slot=c.get('map_slot',0),color=0)]
            for index,row in enumerate(item for item in inventory if item['container'] in (0,2)):
                array=0x6900 if row['container']==0 else 0x6a00
                # Keep bag objects disjoint from all 18 equipment objects.
                offset=0x9000+index*0x100
                values[array+4*row['slot']]=OBJ+offset
                values.update({offset:0x51010c,offset+0x20:(5,2),
                               offset+0x22:(row['definition_id'],2),offset+0x48:row['wire_id'],
                               offset+0x9c:(row['quantity'],2),offset+0x9e:(row.get('color',0),1)})
                if row['definition_id']==135:
                    values[offset+0xa0]=(0xffff,2)
                if row['definition_id'] in (50,113):
                    values[offset+0xa6]=(0xffff,2); values[offset+0xa8]=(0xffff,2)
                if row['definition_id']==50:
                    values[offset+0xa0]=(0xffff,2); values[offset+0xa4]=(1,2)
            # Native CItemContainer at player+0x4130, CPtrArray at container+0x7c.
            values.update({0x41b0:OBJ+0x6800,0x41b4:18})
            a=c['appearance']
            equipment=([row for row in inventory if row['container']==1] if 'items' in c else
                       [dict(definition_id=item,color=color,quantity=1,
                             wire_id=2000000+c['id']*32+index,slot=ITEMS[str(item)]['slot'])
                        for index,(item,color) in enumerate(((105,a[11]),(106,a[12]),
                                                             (108,0),(614+a[5],a[6])))])
            for index,row in enumerate(equipment):
                offset=0x7100+index*0x100
                values[0x6800+row['slot']*4]=OBJ+offset
                values.update({offset:0x51010c, offset+0x20:(5,2),
                               offset+0x22:(row['definition_id'],2),offset+0x48:row['wire_id'],
                               offset+0x9c:(row['quantity'],2),offset+0x9e:(row.get('color',0),1)})
                if row['definition_id'] in (50,113):
                    values[offset+0xa6]=(0xffff,2); values[offset+0xa8]=(0xffff,2)
                if row['definition_id']==50:
                    values[offset+0xa0]=(0xffff,2); values[offset+0xa4]=(1,2)
        return self.codec.player(values,strings)

    def test_equipped_character_matches_original_writer_and_reader(self):
        hair_ids=[int(key)-614 for key in ITEMS if int(key)>=614]
        for sex in (0,1):
            for hair in hair_ids:
                with self.subTest(sex=sex,hair=hair):
                    c=self.character(sex,hair)
                    wire=serialize_player(c)
                    self.assertEqual(wire,self.native_character(c))
                    obj,strings=self.codec.read_player(wire)
                    self.assertEqual(strings[0x98],c['name'])
                    self.assertEqual(strings[0x9c],'K07')
                    self.assertEqual(struct.unpack_from('<H',obj,0x66)[0],60)
                    self.assertEqual(struct.unpack_from('<H',obj,0x20)[0],220+sex)
                    self.assertEqual([struct.unpack_from('<I',obj,o)[0] for o in
                                      (0x45f8,0x45fc,0x4600,0x4604)],APPEARANCE[:4])
                    self.assertEqual(self.codec.get(OBJ+0x40cc),42)
                    self.assertEqual(self.codec.get(OBJ+0x429c),21)
                    map_pointer=self.codec.get(self.codec.get(OBJ+0x40c8))
                    self.assertEqual(self.codec.get(map_pointer+0x48),map_item_id(c))
                    self.assertEqual(bytes(self.codec.uc.mem_read(map_pointer+0x22,2)),b'\x23\x03')
                    self.assertEqual(bytes(self.codec.uc.mem_read(map_pointer+0x9c,2)),b'\x01\0')
                    array=self.codec.get(OBJ+0x41b0)
                    for slot,item,color in ((1,106,7),(2,105,5),(9,108,0),(13,614+hair,3)):
                        pointer=self.codec.get(array+slot*4)
                        self.assertNotEqual(pointer,0)
                        self.assertEqual(int.from_bytes(self.codec.uc.mem_read(pointer+0x22,2),'little'),item)
                        self.assertEqual(self.codec.uc.mem_read(pointer+0x9e,1),bytes([color]))

    def test_training_creature_matches_original_writer_and_reader(self):
        c=self.character(); c.update(npc=True,creature=28,name='훈련 괴물')
        wire=serialize_player(c)
        self.assertEqual(wire,self.native_character(c))
        obj,strings=self.codec.read_player(wire)
        self.assertEqual(struct.unpack_from('<H',obj,0x20)[0],28)
        self.assertEqual(obj[0x3d0d],1)
        self.assertEqual(strings[0x98],'훈련 괴물')

    def test_local_protected_npc_spawns_match_native_writer_and_reader(self):
        for index,(key,field,definition,x,y,z,name) in enumerate(NPC_CONFIG):
            with self.subTest(npc=key):
                row=dict(npc_key=key,map=field,definition_id=definition,
                         x=x,y=y,z=z,display_name=name,wire_id=100_000_500+index)
                npc=LocalWorld.npc_snapshot(row)
                wire=serialize_player(npc)
                self.assertEqual(wire,self.native_character(npc))
                obj,strings=self.codec.read_player(wire)
                self.assertEqual(struct.unpack_from('<H',obj,0x20)[0],definition)
                self.assertEqual(struct.unpack_from('<iii',obj,4),(x,y,z))
                self.assertEqual(struct.unpack_from('<H',obj,0x66)[0],65535)
                self.assertEqual(obj[0x3d0d],1)
                self.assertEqual(strings[0x98],name)
                self.assertEqual(self.codec.call(0x471300,OBJ),1)

    def test_original_fowl_205_matches_full_native_writer_and_reader(self):
        c=self.character(); c.update(npc=True,creature=205,name='닭',
                                     appearance=[11,14,14,12,0,9,0,4,0,0,0,0,0])
        wire=serialize_player(c)
        self.assertEqual(wire,self.native_character(c))
        obj,strings=self.codec.read_player(wire)
        self.assertEqual(struct.unpack_from('<H',obj,0x20)[0],205)
        self.assertEqual(obj[0x3d0d],1)
        self.assertEqual(strings[0x98],'닭')

    def test_original_rat_209_matches_full_native_writer_and_reader(self):
        c=self.character(); c.update(npc=True,creature=209,name='쥐',
                                     appearance=[10,12,12,11,0,9,0,4,0,0,0,0,0])
        wire=serialize_player(c)
        self.assertEqual(wire,self.native_character(c))
        obj,strings=self.codec.read_player(wire)
        self.assertEqual(struct.unpack_from('<H',obj,0x20)[0],209)
        self.assertEqual(obj[0x3d0d],1)
        self.assertEqual(strings[0x98],'쥐')

    def test_live_animals_use_original_mode4_writer_and_reader(self):
        from native_codec import ROOT,BUF
        self.codec.uc.mem_write(BUF+0x10000,(ROOT/'inspection/creatures.bin').read_bytes())
        self.codec.put(0x58cd4c,BUF+0x10000)
        for creature,name in ((205,'닭'),(209,'쥐')):
            for identity in (100_000_020,100_000_021):
                with self.subTest(creature=creature,identity=identity):
                    ch=self.character();ch.update(npc=True,creature=creature,name=name,
                                                  object_id=identity)
                    values,strings=player_fields(ch,True)
                    sizes={r['offset']:r['size'] for r in NPC_SCHEMA}
                    wire=serialize_live_creature(ch)
                    expected=self.codec.player({o:(v,sizes.get(o,4)) for o,v in values.items()},
                                               strings,mode=4)
                    self.assertEqual(wire,expected)
                    obj,read_strings=self.codec.read_player(wire,mode=4)
                    self.assertEqual(struct.unpack_from('<iii',obj,4),(ch['x'],ch['y'],ch['z']))
                    self.assertEqual(struct.unpack_from('<I',obj,0x48)[0],identity)
                    self.assertEqual(struct.unpack_from('<H',obj,0x45a0)[0],creature)
                    self.assertEqual(read_strings[0x98],name)
                    self.assertEqual(spawn(ch,live=True)[7:-1],wire)
                    # The old full body was not consumable as one live actor.
                    with self.assertRaisesRegex(ValueError,'consume exactly'):
                        self.codec.read_player(serialize_player(ch),mode=4)
        with self.assertRaises(ProtocolError): spawn(self.character(),live=True)

    def test_live_respawn_runs_outer_1203_mode_and_following_event(self):
        import runpy
        from native_codec import ROOT,BUF,STACK
        from unicorn import UC_HOOK_CODE
        from unicorn.x86_const import UC_X86_REG_ESP,UC_X86_REG_ESI,UC_X86_REG_EBP,UC_X86_REG_EIP
        from arcane.world_protocol import batch,health
        scope=runpy.run_path(str(ROOT/'inspection/astra-first-skill/probe_skill_integration.py'))
        for creature in (205,209):
            c,ch=scope['prepared']();owner=c.actor
            # Resource class table: both animals are CMover/class 6. Keep the
            # actual factory, reader, idle-motion reader and dispatcher intact.
            c.put(OBJ+0x8000+4*creature,c.get(OBJ+0x8000+4*220))
            inserted=[]
            def field_insert(uc,address,size,unused):
                # This codec has no rendered field/spatial index. Capture only
                # that boundary; it consumes no packet bytes.
                inserted.append(c.get(uc.reg_read(UC_X86_REG_ESP)+4))
                c.ret(8)
            c.uc.hook_add(UC_HOOK_CODE,field_insert,begin=0x45bd00,end=0x45bd00)
            for generation in range(3):
                animal=dict(ch,npc=True,creature=creature,name='닭' if creature==205 else '쥐',
                            object_id=100000999+generation)
                wire=batch(ch['object_id'],[spawn(animal,live=True),
                                           health(ch['object_id'],49-generation)])[9:]
                c.reading=True;c.uc.mem_write(BUF,wire)
                sp=STACK+0xe0000;archive=sp+0x3c
                c.put(archive+0x14,1);c.put(archive+0x24,BUF);c.put(archive+0x28,BUF+len(wire))
                c.uc.reg_write(UC_X86_REG_ESP,sp)
                c.uc.reg_write(UC_X86_REG_ESI,0x58cc88);c.uc.reg_write(UC_X86_REG_EBP,0)
                # Execute the real outer branch's mode4 assignment and reset.
                c.uc.emu_start(0x4365fa,0x43661b,count=500000)
                self.assertEqual(c.uc.reg_read(UC_X86_REG_EIP),0x43661b)
                self.assertEqual(c.get(archive+0x24),BUF+len(wire))
                self.assertEqual(c.get(0x583008),0)
                self.assertEqual(c.get(0x58ccc0),owner)
                self.assertEqual(c.uc.mem_read(owner+0x66,2),struct.pack('<H',49-generation))
                self.assertEqual(len(inserted),generation+1)
                actor=inserted[-1]
                self.assertEqual(c.get(actor+0x48),animal['object_id'])
                self.assertEqual(c.uc.mem_read(actor+0x45a0,2),struct.pack('<H',creature))

    def test_meat_135_max_one_matches_full_native_inventory(self):
        c=self.character()
        a=c['appearance']
        c['items']=[dict(wire_id=2000000+c['id']*32+i,definition_id=definition,
                         quantity=1,container=1,slot=ITEMS[str(definition)]['slot'],color=color)
                    for i,(definition,color) in enumerate(((105,a[11]),(106,a[12]),
                                                             (108,0),(614+a[5],a[6])))]
        c['items']+=[dict(wire_id=map_item_id(c),definition_id=803,quantity=1,
                         container=0,slot=0,color=0),
                    dict(wire_id=100000100,definition_id=135,quantity=1,
                         container=0,slot=1,color=0)]
        wire=serialize_player(c)
        native_food=NativeCodec().player({0x20:(5,2),0x22:(135,2),0x48:100000100,
                                          0x9c:(1,2),0xa0:(0xffff,2)},address=0x46da20)
        self.assertEqual(native_food,struct.pack('<IHHBIBHI',100000100,135,1,
                                                 0,0,0,0xffff,0))
        self.assertEqual(map_inventory(c)[21:41],native_food)
        self.assertEqual(wire,self.native_character(c))
        self.codec.read_player(wire)
        bag=self.codec.get(OBJ+0x40c8)
        meat=self.codec.get(bag+4)
        self.assertEqual(self.codec.get(meat+0x48),100000100)
        self.assertEqual(int.from_bytes(self.codec.uc.mem_read(meat+0x22,2),'little'),135)
        self.assertEqual(self.codec.uc.mem_read(meat+0xa0,2),b'\xff\xff')

    def test_potion_and_map_full_player_match_original_writer_and_reader(self):
        c=self.character()
        equipment=[(105,c['appearance'][11]),(106,c['appearance'][12]),
                   (108,0),(614+c['appearance'][5],c['appearance'][6])]
        c['items']=[dict(wire_id=2000000+c['id']*32+i,definition_id=definition,
                         quantity=1,container=1,slot=ITEMS[str(definition)]['slot'],color=color)
                    for i,(definition,color) in enumerate(equipment)]
        c['items']+= [dict(wire_id=map_item_id(c),definition_id=803,
                           quantity=1,container=0,slot=0,color=0),
                      dict(wire_id=100000000,definition_id=191,
                           quantity=5,container=0,slot=41,color=0)]
        wire=serialize_player(c)
        self.assertEqual(wire,self.native_character(c))
        obj,_=self.codec.read_player(wire)
        bag=self.codec.get(OBJ+0x40c8)
        potion=self.codec.get(bag+41*4)
        self.assertEqual(struct.unpack_from('<HH',self.codec.uc.mem_read(potion+0x22,2)
                                            +self.codec.uc.mem_read(potion+0x9c,2)),(191,5))
        self.assertEqual(self.codec.get(potion+0x48),100000000)

    def test_map_change_matches_original_writer_and_reader(self):
        for map_id,point in [('K08',(4144,2992,0)),('K07',(4208,3696,8))]:
            for direction in range(4):
                with self.subTest(map=map_id,direction=direction):
                    c=dict(map=map_id,x=point[0],y=point[1],z=point[2])
                    wire=map_change(c,direction)[5:]
                    values={0xc:(direction,1),0x18:point[0],0x1c:point[1],0x20:point[2]}
                    self.assertEqual(wire,self.codec.player(values,{8:map_id},address=0x44d170))
                    obj,strings=self.codec.read_packet(wire,0x44d170)
                    self.assertEqual(strings[8],map_id)
                    self.assertEqual(obj[0xc],direction)
                    self.assertEqual(struct.unpack_from('<iii',obj,0x18),point)
                    self.assertEqual(struct.unpack_from('<I',obj,0x14)[0],0)

    def native_action(self,kind,path=(),args=()):
        values={0x2b8:OBJ+0x7000,0x7000:(kind,1),0x7001:(len(args),1),
                0x2be:(4208,2),0x2c0:(3696,2),0x2c4:(0,1),
                0x2bc:(len(path),1),0x260:OBJ+0x7500}
        for i,(x,y) in enumerate(path):
            values[0x7500+i*12]=x; values[0x7504+i*12]=y
        for i,(kind,value) in enumerate(args):
            offset=0x7004+i*16
            values[offset]=(kind,1)
            values[offset+4]=0x7fffffff
            values[offset+14]=(0xffff,2)
            if kind==5: values[offset+4]=value
            elif kind==6:
                values[offset+8]=(value[0],2); values[offset+10]=(value[1],2)
            elif kind==7: values[offset+14]=(value,2)
        client=self.codec.player(values,address=0x451a90)
        server=self.codec.player(values,address=0x451ec0)
        self.assertEqual(server[:1],b'\x14')
        self.assertEqual(server[1:],client[4:])
        return client

    def test_original_movement_and_attack_actions(self):
        path=[(4224,3696),(4240,3712),(4256,3728)]
        payload=self.native_action(9,path)
        parsed=parse_action(payload)
        self.assertEqual((parsed['kind'],parsed['path']),(9,path))
        payload=self.native_action(1,args=[(5,50000001)])
        self.assertEqual(parse_action(payload)['args'],[(5,50000001)])
        for length in range(len(payload)):
            with self.subTest(length=length), self.assertRaises(ProtocolError): parse_action(payload[:length])
        payload=self.native_action(8,args=[(6,(4000,3600)),(7,9)])
        self.assertEqual(parse_action(payload)['args'],[(6,(4000,3600)),(7,9)])
        payload=self.native_action(8,args=[(255,None)])
        self.assertEqual(parse_action(payload)['args'],[(255,None)])

    def test_map_item_use_and_open_event_match_original_serializers(self):
        c=self.character()
        item=self.codec.player({0x20:(5,2),0x22:(803,2),0x48:map_item_id(c),
                                0x9c:(1,2)},address=0x46da20)
        self.assertEqual(map_inventory(c),b'\x2a\x01'+item+b'\0'*41)
        payload=self.native_action(4,args=[(5,map_item_id(c))])
        from test_map_item import use_map
        self.assertEqual(payload,use_map(map_item_id(c)))
        self.assertEqual(self.codec.player(address=0x456300),b'\x3e')
        # Dispatcher's event switch must resolve to the map-window branch.
        index=self.codec.uc.mem_read(0x43a808+0x3e-2,1)[0]
        self.assertEqual(self.codec.get(0x43a69c+index*4),0x437a0a)

    def test_map_in_quick_use_slots_matches_original_writer_and_reader(self):
        for slot in (0,10,20):
            c=self.character(); c.update(map_container=2,map_slot=slot)
            wire=serialize_player(c)
            self.assertEqual(wire,self.native_character(c))
            self.codec.read_player(wire)
            bag=self.codec.get(OBJ+0x40c8)
            self.assertEqual(bytes(self.codec.uc.mem_read(bag,42*4)),bytes(42*4))
            quick=self.codec.get(OBJ+0x4298)
            item=self.codec.get(quick+4*slot)
            self.assertEqual(self.codec.get(item+0x48),map_item_id(c))

    def test_map_in_last_bag_slot_matches_original_writer_and_reader(self):
        c=self.character(); c.update(map_container=0,map_slot=41)
        wire=serialize_player(c)
        self.assertEqual(wire,self.native_character(c))
        self.codec.read_player(wire)
        bag=self.codec.get(OBJ+0x40c8)
        item=self.codec.get(bag+41*4)
        self.assertEqual(self.codec.get(item+0x48),map_item_id(c))
        quick=self.codec.get(OBJ+0x4298)
        self.assertEqual(bytes(self.codec.uc.mem_read(quick,21*4)),bytes(21*4))

    def test_drag_requests_and_responses_match_original_writers(self):
        oid=map_item_id(self.character()); owner=self.character()['object_id']
        cases=[
            (0x453cf0,0x453ef0,0x23e,0x20,
             {8:oid,12:oid,16:803,20:1,24:owner},struct.pack('<IIIII',oid,oid,803,1,owner)),
            (0x453850,0x453a70,0x232,0x0e,
             {8:oid,12:0x7fffffff,16:(0,1),17:(2,1),18:(20,1),19:(1,1)},
             struct.pack('<IIBBBB',oid,0x7fffffff,0,2,20,1)),
            (0x455730,0x455860,0x230,0x39,{8:oid,12:1},struct.pack('<II',oid,1))]
        for writer,reply,opcode,kind,values,body in cases:
            with self.subTest(opcode=opcode):
                self.assertEqual(self.codec.player(values,address=writer),struct.pack('<IB',opcode,0)+body)
                self.assertEqual(self.codec.player(values,address=reply),bytes([kind])+body)


if __name__=='__main__': unittest.main(verbosity=2)
