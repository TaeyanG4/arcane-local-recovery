//! Generation-bound target effects. Full spawn carries the effect once; READY
//! and reconnect never append a duplicate native modifier.
use super::*;
use crate::store::tactics::TargetEffect;

impl LocalWorld<'_> {
    pub(super) fn attach_ice(&mut self,id:u32,clock:Clock,out:&mut Frames)->Result<()> {
        let effects=self.load_tactics(&self.character.actor.map,clock)?;
        let Some(effect)=effects.get(&id).and_then(|rows|rows.iter().find(|e|e.ability_id==rules::ICE_ARROW_ABILITY)).cloned() else {return Ok(());};
        if self.population.tactics.get(&id).is_some_and(|rows|rows.iter().any(|e|e.ability_id==effect.ability_id && e.generation==effect.generation)) {return Ok(());}
        let rows=self.population.tactics.entry(id).or_default();
        let old=rows.iter().any(|e|e.ability_id==effect.ability_id);
        rows.retain(|e|e.ability_id!=effect.ability_id);rows.push(effect.clone());
        self.bind_tactics(&effects,clock);
        let mut events=vec![];
        if old {events.push(world::tactic_status(id,self.character.actor.object_id,effect.ability_id,0x1d)?);}
        events.push(world::tactic_status(id,self.character.actor.object_id,effect.ability_id,0x1c)?);
        out.push(world::batch(self.character.actor.object_id,&events,false)?);
        Ok(())
    }
    pub(super) fn load_tactics(
        &self,
        map: &str,
        clock: Clock,
    ) -> Result<BTreeMap<u32, Vec<TargetEffect>>> {
        let active = self.store.active_tactics(
            self.character.actor.id,
            clock.epoch_ms,
            &self.tactics_due(clock),
        )?;
        if active.is_empty() {
            return Ok(BTreeMap::new());
        }
        let encounters = self.store.load_encounters(self.character.actor.id, map)?;
        let mut effects: BTreeMap<u32, Vec<TargetEffect>> = BTreeMap::new();
        for effect in active.into_iter().filter(|e| {
            encounters.iter().any(|n| {
                n.wire_id == e.target_wire_id
                    && n.generation == e.target_generation
                    && n.state == "alive"
            })
        }) {
            effects
                .entry(effect.target_wire_id)
                .or_default()
                .push(effect);
        }
        Ok(effects)
    }
    pub(super) fn bind_tactics(
        &mut self,
        effects: &BTreeMap<u32, Vec<TargetEffect>>,
        clock: Clock,
    ) {
        // Keep known deadlines across map changes. Leaving and re-entering a
        // field must not renew the eight-second cap under a frozen wall clock.
        for e in effects.values().flatten() {
            let id = (e.target_wire_id, e.ability_id);
            if self
                .tactic_deadlines
                .get(&id)
                .is_some_and(|(g, _)| *g != e.generation)
            {
                self.tactic_deadlines.remove(&id);
            }
            self.tactic_deadlines.entry(id).or_insert_with(|| {
                (
                    e.generation,
                    clock.monotonic
                        + (e.expires_at_epoch_ms.saturating_sub(clock.epoch_ms) as f64 / 1000.0)
                            .clamp(
                                0.0,
                                rules::targeted_tactic(e.ability_id)
                                    .expect("validated tactic")
                                    .duration_ms as f64
                                    / 1000.0,
                            ),
                )
            });
        }
    }
    pub(super) fn tick_tactics(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        if self.population.tactics.is_empty() && self.tactic_deadlines.is_empty() {
            return Ok(());
        }
        let forced = self.tactics_due(clock);
        let active = self
            .store
            .active_tactics(self.character.actor.id, clock.epoch_ms, &forced)?;
        self.tactic_deadlines.retain(|id, (g, _)| {
            active
                .iter()
                .any(|e| (e.target_wire_id, e.ability_id) == *id && e.generation == *g)
        });
        let removed: Vec<_> = self
            .population
            .tactics
            .values()
            .flatten()
            .filter(|e| {
                !active.iter().any(|a| {
                    a.target_wire_id == e.target_wire_id
                        && a.ability_id == e.ability_id
                        && a.generation == e.generation
                })
            })
            .map(|e| (e.target_wire_id, e.ability_id))
            .collect();
        for (id, ability) in removed {
            out.push(world::batch(
                self.character.actor.object_id,
                &[world::tactic_status(
                    id,
                    self.character.actor.object_id,
                    ability,
                    0x1d,
                )?],
                false,
            )?);
            if let Some(effects) = self.population.tactics.get_mut(&id) {
                effects.retain(|e| e.ability_id != ability);
                if effects.is_empty() {
                    self.population.tactics.remove(&id);
                }
            }
            self.tactic_deadlines.remove(&(id, ability));
        }
        Ok(())
    }
    fn tactics_due(&self, clock: Clock) -> Vec<(u32, u32, i64)> {
        self.tactic_deadlines
            .iter()
            .filter(|(_, (_, due))| clock.monotonic >= *due)
            .map(|(&(id, ability), &(g, _))| (id, ability, g))
            .collect()
    }
    pub(super) fn finish_tactic(
        &mut self,
        target: &Encounter,
        live: Option<&Encounter>,
        ability: u32,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let target = live.unwrap_or(target);
        let caster = self.character.actor.object_id;
        let spec = rules::targeted_tactic(ability).ok_or(Error("unsupported targeted tactic"))?;
        let visual = world::tactic_effect(&self.character.actor, &combat::actor(target), ability)?;
        let attached = world::tactic_status(target.wire_id, caster, ability, 0x1c)?;
        let old_xp = self
            .character
            .actor
            .knowledge_xp
            .ok_or(Error("missing knowledge"))?[rules::ATSHU_ID as usize];
        match self.store.cast_tactic_at(
            self.character.actor.id,
            self.character.revision,
            target.wire_id,
            target.generation,
            ability,
            clock.epoch_ms,
            live,
        ) {
            Ok((updated, effect)) => {
                let xp = updated
                    .actor
                    .knowledge_xp
                    .ok_or(Error("missing knowledge"))?[rules::ATSHU_ID as usize];
                let mut events = vec![];
                if matches!(ability,1042|1043) {
                    if let Some(effects)=self.population.tactics.get_mut(&target.wire_id) {
                        for old in effects.iter().filter(|e|matches!(e.ability_id,1042|1043)) {
                            events.push(world::tactic_status(target.wire_id,caster,old.ability_id,0x1d)?);
                            self.tactic_deadlines.remove(&(target.wire_id,old.ability_id));
                        }
                        effects.retain(|e|!matches!(e.ability_id,1042|1043));
                    }
                }
                events.extend([attached, visual]);
                if xp != old_xp {
                    events.push(world::experience(caster, rules::ATSHU_ID, xp));
                    events.push(world::health(
                        caster,
                        updated
                            .actor
                            .hp
                            .try_into()
                            .map_err(|_| Error("HP outside native update"))?,
                    ));
                }
                // Native knowledge growth can change resource maxima. Send
                // the committed mana after XP, as in the combat growth path.
                events.push(world::mana(
                    caster,
                    updated
                        .actor
                        .mp
                        .try_into()
                        .map_err(|_| Error("MP outside native update"))?,
                ));
                self.publish(updated, clock, out)?;
                self.tactic_deadlines.insert(
                    (effect.target_wire_id, ability),
                    (
                        effect.generation,
                        clock.monotonic + spec.duration_ms as f64 / 1000.0,
                    ),
                );
                self.population
                    .tactics
                    .entry(effect.target_wire_id)
                    .or_default()
                    .push(effect);
                // The spell does not inflict a hit/recovery animation. A neutral
                // creature becomes hostile without cancelling its native route.
                self.provoke_tactic(target, clock);
                out.push(world::batch(caster, &events, false)?);
            }
            Err(e) => match e.0 {
                x if x == spec.active_error => out.push(self.say(spec.active_notice)?),
                x if x == spec.mana_error => out.push(self.say(spec.mana_notice)?),
                "Atshu knowledge insufficient" => {
                    out.push(self.say("아슈 전술 지식 수준이 부족합니다.")?)
                }
                "fireball target unavailable" | "combat target changed or too distant" => {
                    out.push(self.say("주문의 대상이 사라졌거나 공격할 수 없습니다.")?)
                }
                _ => return Err(e),
            },
        }
        Ok(())
    }
}
