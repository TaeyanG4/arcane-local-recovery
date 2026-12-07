//! Original Beholder 1052/93 homing visual; local authoritative combat policy.
//! 180px/s, radius24, six-second lifetime and cancellation are reconstructed.
//! Native visual jitter is cosmetic; client effects never authorize damage.
use super::*;

pub(super) struct Flight {
    token: u32,
    source: u32,
    generation: i64,
    map: String,
    point: [f64; 2],
    last: f64,
    expires: f64,
}
impl LocalWorld<'_> {
    pub(super) fn launch_monster_spell(&mut self,row:&Encounter,clock:Clock,out:&mut Frames)->Result<()> {
        if !self.caster_hunt || self.monster_spells.len()>=16 {return Ok(());}
        let effect=world::monster_spell_effect(&combat::actor(row),&self.character.actor)?;
        let batch=world::batch(self.character.actor.object_id,&[effect],false)?;
        let token=self.next_arrow_token;
        let arm=world::caster_control(self.session_id,self.character.actor.object_id,token,row.wire_id,1)?;
        self.next_arrow_token=self.next_arrow_token.checked_add(1).ok_or(Error("projectile token exhausted"))?;
        self.monster_spells.push(Flight {
            token,source:row.wire_id,generation:row.generation,map:row.map.clone(),
            point:[row.x.into(),row.y.into()],last:clock.monotonic,expires:clock.monotonic+6.0,
        });
        out.extend([arm,batch]);Ok(())
    }
    fn end_monster_spell(&self,flight:&Flight,op:u8,out:&mut Frames)->Result<()> {
        out.push(world::caster_control(self.session_id,self.character.actor.object_id,flight.token,flight.source,op)?);Ok(())
    }
    pub(super) fn cancel_monster_spells(&mut self,out:&mut Frames)->Result<()> {
        for flight in std::mem::take(&mut self.monster_spells) {self.end_monster_spell(&flight,2,out)?;}Ok(())
    }
    pub(super) fn tick_monster_spells(&mut self,clock:Clock,out:&mut Frames)->Result<()> {
        let mut index=0;
        while index<self.monster_spells.len() {
            let flight=&self.monster_spells[index];
            let source=self.population.encounters.iter().find(|e|e.wire_id==flight.source && e.generation==flight.generation && e.map==flight.map && e.map==self.character.actor.map && e.state=="alive" && e.hp>0).cloned();
            if source.is_none() || self.character.actor.hp==0 || clock.monotonic>=flight.expires {
                let ended=self.monster_spells.remove(index);self.end_monster_spell(&ended,2,out)?;continue;
            }
            let source=source.unwrap();
            let target=&self.character.actor;
            if source.z.abs_diff(target.z)>32 { let ended=self.monster_spells.remove(index);self.end_monster_spell(&ended,2,out)?;continue; }
            let grid=self.catalog.navigation(&source.map)?.ok_or(Error("missing caster navigation"))?;
            let flight=&mut self.monster_spells[index];
            let delta=(clock.monotonic-flight.last).clamp(0.0,0.25);
            flight.last=flight.last.max(clock.monotonic);
            if delta==0.0 {index+=1;continue;}
            let aim=[f64::from(target.x),f64::from(target.y)];
            let dx=aim[0]-flight.point[0];let dy=aim[1]-flight.point[1];let length=dx.hypot(dy);
            let step=(delta*180.0).min(length);
            let to=if length<1e-9 {aim} else {[flight.point[0]+dx/length*step,flight.point[1]+dy/length*step]};
            let from=flight.point.map(|v|v.round() as u16);let point=to.map(|v|v.round() as u16);
            if !grid.line_clear(from,point) {let ended=self.monster_spells.remove(index);self.end_monster_spell(&ended,2,out)?;continue;}
            flight.point=to;
            // Leave a pixel for integer wire rounding at diagonal impact.
            if length-step>23.0 {index+=1;continue;}
            // Consume before storage: a failed write cannot replay the same hit.
            let ended=self.monster_spells.remove(index);
            let previous_hp=self.character.actor.hp;
            let (updated,damage,collapsed)=self.store.monster_spell_hit(self.character.actor.id,self.character.revision,&source,[point[0],point[1],target.z],clock.epoch_ms)?;
            self.end_monster_spell(&ended,3,out)?;
            self.interrupt_casts(clock,!collapsed,out)?;
            self.publish(updated,clock,out)?;
            self.last_hit=clock.monotonic;
            if collapsed {self.rescue(clock,out)?;return Ok(());}
            out.push(world::batch(self.character.actor.object_id,&[world::combat_hit(&self.character.actor,source.wire_id,previous_hp,damage,true)],false)?);
        }
        Ok(())
    }
}
