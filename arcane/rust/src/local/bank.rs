//! Version 1.0.0: guarded original bank pickup and placement.
use super::*;
use crate::world::UNASSIGNED_ID;

impl LocalWorld<'_> {
    pub fn configure_bank(&mut self,enabled:bool)->Result<()> {
        if self.entered || enabled && (!self.native_enabled || !self.character.actor.bank) {
            return Err(Error("invalid bank configuration"));
        }
        self.bank_enabled=enabled;Ok(())
    }
    pub(super) fn bank_drag(&mut self,opcode:u32,payload:&[u8],clock:Clock,mut out:Frames)->Result<Frames> {
        let (key,npc)=self.bank_context(clock).ok_or(Error("bank context unavailable"))?;
        let owner=self.character.actor.id;let player=self.character.actor.object_id;
        let mut r=Archive::new(&payload[5..]);
        if opcode==0x23e && self.held_item.is_none() {
            let (id,held,definition,count,target)=(r.dword()?,r.dword()?,r.dword()?,r.dword()?,r.dword()?);r.finish()?;
            if let Some(item)=self.items()?.iter().find(|i|i.wire_id==id).cloned() {
                if id==held && target==player && definition==u32::from(item.definition_id)
                    && matches!(item.container,0|3) && count<=u32::from(item.quantity) {
                    let partial=count>0 && count<u32::from(item.quantity);
                    let original=partial.then(||item.clone());let mut cursor=item;
                    if partial {
                        cursor.wire_id=self.store.reserve_bank_stack(owner,self.character.revision,&key,npc,&cursor,count as u16)?;
                        cursor.quantity=count as u16;
                    }
                    let body=[id,cursor.wire_id,definition,u32::from(cursor.quantity),player]
                        .into_iter().flat_map(u32::to_le_bytes).collect::<Vec<_>>();
                    out.push(world::batch(player,&[world::event(player,0x20,&body)],false)?);
                    self.held_item=Some(HeldItem {item:cursor,corpse_id:None,original});
                    return Ok(out);
                }
            }
        } else if opcode==0x232 {
            let id=r.dword()?;let other=r.dword()?;let operation=r.byte()?;
            let destination=r.byte()?;let slot=r.byte()?;let source_code=r.byte()?;r.finish()?;
            if let Some(held)=self.held_item.clone().filter(|h|h.corpse_id.is_none()) {
                let source=held.original.as_ref().unwrap_or(&held.item);
                let partial=held.original.is_some();
                // BANK callbacks leave UI+f4 unchanged. Both 42-cell banks and
                // bags emit source1; authoritative held location decides access.
                if id==held.item.wire_id && other==if partial {source.wire_id} else {UNASSIGNED_ID}
                    && operation<=3 && source_code==if partial {0} else {1}
                    && slot==0 && matches!(destination,0|3) && destination!=source.container {
                    match self.store.transfer_bank_item(owner,self.character.revision,&key,npc,source,&held.item,destination) {
                        Ok(c)=>{
                            self.bank_committed(c.revision)?;
                            self.publish(c,clock,&mut out)?;self.held_item=None;
                            out.push(world::batch(player,&[world::event(player,0x0e,&payload[5..])],false)?);
                            self.drain_loot(clock,&mut out)?;return Ok(out);
                        }
                        Err(e) if matches!(e.0,"bag is full"|"bank is full")=>{
                            self.cancel_drag(false,&mut out)?;
                            out.push(self.say(if destination==3 {"은행 보관함에 빈 칸이 없습니다."} else {"가방에 빈 칸이 없습니다."})?);
                            return Ok(out);
                        }
                        Err(e)=>return Err(e),
                    }
                }
            }
        } else if opcode==0x230 {
            let id=r.dword()?;let other=r.dword()?;r.finish()?;
            if id==UNASSIGNED_ID && other==0 {return Ok(out);}
            if self.held_item.as_ref().is_some_and(|h|h.item.wire_id==id)
                || self.items()?.iter().any(|i|i.wire_id==id) {
                self.cancel_drag(false,&mut out)?;return Ok(out);
            }
        }
        self.cancel_drag(false,&mut out)?;
        out.push(self.say("은행과 가방 사이로 물품을 다시 옮기세요.")?);Ok(out)
    }
}
