//! v21 local combat pacing, original remote motions and persistent recovery.
//! Damage, 0.75s hit/0.35s counter/8s respawn policies are local reconstructions.
use super::*;

#[derive(Clone)]
pub(super) struct Cooldown {
    key: String,
    generation: i64,
    due: i64,
    deadline: f64,
}
pub(super) fn actor(row: &Encounter) -> Character {
    npc_actor(
        row.wire_id,
        row.definition_id,
        creature_name(row.definition_id),
        &row.map,
        [row.x, row.y, row.z],
        row.hp,
    )
}
fn distance(c: &Character, row: &Encounter) -> i64 {
    let dx = i64::from(c.x) - i64::from(row.x);
    let dy = i64::from(c.y) - i64::from(row.y);
    dx * dx + dy * dy
}
pub(super) fn native_resource(value: u16) -> Result<i16> {
    value
        .try_into()
        .map_err(|_| Error("resource outside native update"))
}
impl LocalWorld<'_> {
    pub(super) fn install_population(&mut self, population: Population, clock: Clock) {
        self.bind_tactics(&population.tactics, clock);
        self.cooldowns = population
            .encounters
            .iter()
            .filter_map(|r| {
                r.respawn_due_epoch_ms
                    .filter(|_| r.state == "cooldown")
                    .map(|due| Cooldown {
                        key: r.spawn_key.clone(),
                        generation: r.generation,
                        due,
                        deadline: clock.monotonic
                            + ((due - clock.epoch_ms) as f64 / 1000.0).clamp(
                                0.0,
                                crate::creatures::combat(r.definition_id)
                                    .and_then(|p| p.respawn_ms)
                                    .unwrap_or(8000) as f64
                                    / 1000.0,
                            ),
                    })
            })
            .collect();
        self.counter_attacks.clear();
        self.cancel_casts();
        self.projectiles.clear();
        self.arrows.clear();
        self.bow_flights.clear();
        self.open_corpse_id = None;
        self.monsters = population
            .encounters
            .iter()
            .filter(|e| e.state == "alive")
            .map(|e| (e.wire_id, monsters::Brain::new(e, clock.monotonic)))
            .collect();
        self.population = population;
    }
    pub fn attack(&mut self, target_id: Option<u32>, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        if self.equipped_bow().is_some() {
            // Repeated click must not keep cancelling an unpaid bow windup.
            self.windup = None;
            self.medical_windup = None;
            self.buff_windup = None;
            return self.begin_bow(target_id, clock);
        }
        self.cancel_casts();
        if self.native.is_some() {
            let mut out = vec![];
            self.close_native(
                Some("대화창을 닫은 뒤 다시 공격하세요."),
                false,
                clock,
                &mut out,
            )?;
            return Ok(out);
        }
        if self.holding_equipment() {
            return Ok(vec![self.say("장비를 먼저 놓거나 취소한 뒤 공격하세요.")?]);
        }
        if self.pending.is_some() || !self.ready {
            return Ok(vec![]);
        }
        let mut out = self.tick_effect(clock)?;
        self.advance_monsters(clock, &mut out)?;
        // Incoming AI damage interrupts unpaid casts and delays regeneration;
        // it must not continually extend the player's own melee cooldown.
        // Legacy images retain their established v21 timing policy.
        let last_attack = if self.monster_active() {
            self.last_melee
        } else {
            self.last_hit
        };
        if clock.monotonic - last_attack < 0.75 {
            return Ok(out);
        }
        let c = &self.character;
        let targets = self
            .population
            .encounters
            .iter()
            .filter(|e| e.state == "alive");
        let target = if let Some(id) = target_id {
            targets.into_iter().find(|e| e.wire_id == id)
        } else {
            targets
                .filter(|e| distance(&c.actor, e) <= 192 * 192)
                .min_by_key(|e| (distance(&c.actor, e), &e.spawn_key))
        };
        let Some(target) = target.cloned() else {
            out.push(self.say(if self.character.actor.map == "OLD" {
                "가까운 살아 있는 상대가 없습니다. 스켈레톤은 30초 뒤 재생성되며 아케론 처치는 유지됩니다."
            } else if store::combat::frontier_map(&self.character.actor.map) {
                "가까운 살아 있는 상대가 없습니다. 오크와 고블린은 30초 뒤 다시 나타납니다."
            } else { "가까운 훈련 상대가 없습니다. 쓰러진 상대는 8초 뒤 나타납니다." })?);
            return Ok(out);
        };
        let reach = if self.monster_active() { 64 } else { 192 };
        if distance(&c.actor, &target) > reach * reach
            || self.monster_active()
                && !self.visible(
                    [c.actor.x, c.actor.y, c.actor.z],
                    [target.x, target.y, target.z],
                )?
        {
            out.push(self.say("훈련 상대 가까이 이동하세요.")?);
            return Ok(out);
        }
        let mut preview = c.actor.clone();
        preview.map = "K07".into();
        preview.x = 4208;
        preview.y = 3696;
        preview.z = 0;
        preview.battle_mode = 0;
        preview.hp = (c.maximum_hp() / 2).max(1);
        world::map_change(&preview, 0)?;
        world::spawn(&preview, false)?;
        let result = if self.martial_growth {
            self.store.resolve_attack_progress(c.actor.id, c.revision, &target,
                clock.epoch_ms, self.monster_active())
        } else if self.monster_active() {
            self.store
                .resolve_attack_at(c.actor.id, c.revision, &target, clock.epoch_ms)
        } else {
            self.store.resolve_attack(
                c.actor.id,
                c.revision,
                target.wire_id,
                target.revision,
                clock.epoch_ms,
            )
        };
        let result = match result {
            Ok(result) => result,
            Err(e)
                if matches!(
                    e.0,
                    "dagger requirements not met"
                        | "stiletto requirements not met"
                        | "sword requirements not met"
                        | "axe requirements not met"
                        | "blunt requirements not met"
                        | "spear requirements not met"
                ) =>
            {
                out.push(self.say("현재 힘이나 무기 숙련도가 사용 조건보다 낮습니다. 무기를 해제하거나 보조 효과를 다시 사용하세요.")?);
                return Ok(out);
            }
            Err(e) => return Err(e),
        };
        self.last_melee = clock.monotonic;
        self.finish_attack(target, result, clock, out)
    }
    pub(super) fn finish_attack(
        &mut self,
        target: Encounter,
        result: crate::store::combat::AttackResult,
        clock: Clock,
        mut out: Frames,
    ) -> Result<Frames> {
        let old_mp = self.character.actor.mp;
        let old_xp = self
            .character
            .actor
            .knowledge_xp
            .ok_or(Error("missing knowledge"))?;
        let (updated, target_update, damage, _, collapsed) = result;
        self.publish(updated, clock, &mut out)?;
        self.last_hit = clock.monotonic;
        let row = target_update.encounter;
        self.provoke(&row, clock);
        if let Some(old) = self
            .population
            .encounters
            .iter_mut()
            .find(|e| e.spawn_key == row.spawn_key)
        {
            *old = row.clone();
        }
        if row.state != "alive" {
            if let Some(due) = row.respawn_due_epoch_ms {
                self.cooldowns.push(Cooldown {
                    key: row.spawn_key.clone(),
                    generation: row.generation,
                    due,
                    deadline: clock.monotonic + ((due - clock.epoch_ms) as f64 / 1000.0).max(0.0),
                });
            }
            for corpse in
                self.store
                    .load_corpses(self.character.actor.id, &target.map, clock.epoch_ms)?
            {
                if let Some(old) = self
                    .population
                    .corpses
                    .iter_mut()
                    .find(|c| c.wire_id == corpse.wire_id)
                {
                    *old = corpse;
                } else {
                    self.population.corpses.push(corpse);
                }
            }
        }
        self.tick_tactics(clock, &mut out)?;
        if collapsed {
            self.rescue(clock, &mut out)?;
            return Ok(out);
        }
        let player = self.character.actor.object_id;
        let mut events = vec![world::combat_hit(
            &actor(&row),
            player,
            target_update.prior_hp,
            damage,
            true,
        )];
        let result = if row.state != "alive" {
            events.push(world::combat_death(&actor(&row), player));
            Some(if self.arrow_control {
                format!(
                    "{} 처치. 경험치 +{}.",
                    creature_name(target.definition_id),
                    crate::creatures::combat(target.definition_id)
                        .ok_or(Error("unsupported combat creature"))?
                        .experience
                )
            } else {
                format!(
                    "{} 처치. 훈련 경험치 +{}. 시체를 클릭한 뒤 아이템을 가방으로 옮기세요.",
                    creature_name(target.definition_id),
                    crate::creatures::combat(target.definition_id)
                        .ok_or(Error("unsupported combat creature"))?
                        .experience
                )
            })
        } else {
            if target_update.counter_damage > 0 {
                events.push(world::combat_hit(
                    &self.character.actor,
                    target.wire_id,
                    self.character
                        .actor
                        .hp
                        .checked_add(target_update.counter_damage)
                        .ok_or(Error("counter HP overflow"))?,
                    target_update.counter_damage,
                    true,
                ));
                self.counter_attacks
                    .push((clock.monotonic + 0.35, target.wire_id, row.revision));
            }
            if self.arrow_control {
                None
            } else {
                Some(format!(
                    "피해 {damage} / 상대 생명력 {} / 내 생명력 {}",
                    row.hp, self.character.actor.hp
                ))
            }
        };
        let xp = self
            .character
            .actor
            .knowledge_xp
            .ok_or(Error("missing knowledge"))?;
        let mut grew = false;
        for (knowledge, (&current, &previous)) in xp.iter().zip(old_xp.iter()).enumerate() {
            if current != previous {
                events.push(world::experience(player, knowledge as u8, current));
                grew = true;
            }
        }
        if grew {
            events.extend([
                world::health(player, native_resource(self.character.actor.hp)?),
                world::mana(player, native_resource(self.character.actor.mp)?),
            ]);
        } else if self.character.actor.mp != old_mp {
            events.push(world::mana(
                player,
                native_resource(self.character.actor.mp)?,
            ));
        }
        out.push(world::batch(player, &events, false)?);
        if let Some(result) = result {
            out.push(self.say(&result)?);
        }
        if self.arrow_control && row.state != "alive" && !self.loot_hint_shown {
            out.push(self.say("전리품: C 키로 평화 모드로 바꾼 뒤 시체를 왼쪽 클릭하고, 아이템을 가방으로 옮기세요.")?);
            self.loot_hint_shown = true;
        }
        Ok(out)
    }
    pub(super) fn rescue(&mut self, clock: Clock, out: &mut Frames) -> Result<()> {
        // The client discards its cursor and menu on a map reload. End the
        // server-side interaction first, as in normal travel, without moving
        // an uncommitted item or carrying a stale quest/shop intent home.
        self.cancel_drag(false, out)?;
        self.close_native(None, true, clock, out)?;
        self.close_interaction();
        let owner = self.character.actor.id;
        let encounters = self.store.ensure_encounters(owner, "K07")?;
        let npcs = self.store.ensure_npcs(owner, "K07")?;
        self.catalog.get("K07")?;
        let c = &self.character.actor;
        self.portal_occupied = self
            .catalog
            .portals("K07")?
            .iter()
            .filter(|p| p.contains(c.x.into(), c.y.into(), c.z.into()))
            .map(|p| p.event_id)
            .collect();
        let corpses = self.store.load_corpses(owner, "K07", clock.epoch_ms)?;
        self.cancel_projectiles(out)?;
        self.install_population(
            Population {
                encounters,
                npcs,
                corpses,
                tactics: self.load_tactics("K07", clock)?,
            },
            clock,
        );
        self.pending = Some(Pending {
            character: self.character.clone(),
            population: self.population.clone(),
            deadline: clock.monotonic + 60.0,
            kind: Travel::Entry { local: false },
            origin: None,
            committed: true,
        });
        self.ready = false;
        self.prepare_effects(&self.character.clone(), clock);
        out.push(world::map_change(&self.character.actor, 0)?);
        out.push(self.population.frame(&self.character)?);
        Ok(())
    }
    pub fn heal(&mut self, clock: Clock) -> Result<Frames> {
        self.cancel_casts();
        if self.holding_equipment() {
            return Ok(vec![self.say("장비를 먼저 놓거나 취소한 뒤 회복하세요.")?]);
        }
        if self.pending.is_some() || !self.ready {
            return Ok(vec![]);
        }
        let updated = self
            .store
            .heal_resources(self.character.actor.id, self.character.revision)?;
        let mut out = vec![];
        self.publish(updated, clock, &mut out)?;
        let player = self.character.actor.object_id;
        out.extend([
            world::batch(
                player,
                &[
                    world::health(player, native_resource(self.character.actor.hp)?),
                    world::mana(player, native_resource(self.character.actor.mp)?),
                ],
                false,
            )?,
            self.say("생명력과 MP를 회복했습니다.")?,
        ]);
        Ok(out)
    }
    pub fn tick(&mut self, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        self.timeout(clock)?;
        let mut out = vec![];
        self.expire_native(clock, &mut out)?;
        self.expire_interaction(clock);
        if self.pending.is_some() || !self.ready {
            return Ok(out);
        }
        out.extend(self.tick_effect(clock)?);
        self.advance_monsters(clock, &mut out)?;
        self.tick_spells(clock, &mut out)?;
        if self.pending.is_some() || !self.ready {
            return Ok(out);
        }
        self.tick_monsters(clock, &mut out)?;
        if self.pending.is_some() || !self.ready {
            return Ok(out);
        }
        self.tick_arrows(clock, &mut out)?;
        self.tick_monster_spells(clock,&mut out)?;
        self.tick_bows(clock, &mut out)?;
        if self.pending.is_some() || !self.ready {
            return Ok(out);
        }
        self.tick_medicine(clock, &mut out)?;
        self.tick_buffs(clock, &mut out)?;
        let player = self.character.actor.object_id;
        let due: Vec<_> = self
            .counter_attacks
            .iter()
            .filter(|(deadline, _, _)| *deadline <= clock.monotonic)
            .copied()
            .collect();
        self.counter_attacks
            .retain(|(deadline, _, _)| *deadline > clock.monotonic);
        for (_, id, revision) in due {
            if let Some(row) = self
                .population
                .encounters
                .iter()
                .find(|e| e.state == "alive" && e.wire_id == id && e.revision == revision)
            {
                out.push(world::batch(
                    player,
                    &[world::creature_attack(&actor(row), player)?],
                    false,
                )?);
            }
        }
        let visible = self.store.load_corpses(
            self.character.actor.id,
            &self.character.actor.map,
            clock.epoch_ms,
        )?;
        let expired: Vec<u32> = self
            .population
            .corpses
            .iter()
            .filter(|c| {
                !visible.iter().any(|v| v.wire_id == c.wire_id)
                    && self.open_corpse_id != Some(c.wire_id)
                    && !self
                        .held_item
                        .as_ref()
                        .is_some_and(|h| h.corpse_id == Some(c.wire_id))
            })
            .map(|c| c.wire_id)
            .collect();
        for id in expired {
            self.population.corpses.retain(|c| c.wire_id != id);
            out.push(world::batch(
                player,
                &[world::event(player, 0x22, &id.to_le_bytes())],
                false,
            )?);
        }
        // A passive heal writes a new revision. Defer it while a short native
        // dialogue/quote is open, so reading a menu cannot invalidate its token.
        // Damage, movement and expiry still close it through the normal guards.
        // Resume one ordinary heal after closing; never accumulate missed ticks.
        if !self
            .native
            .as_ref()
            .is_some_and(|c| c.state == dialogue::State::Open)
            && self.held_item.is_none()
            && self.interaction.is_none()
            && !self.shop_active()
            && self.windup.is_none()
            && self.medical_windup.is_none()
            && self.buff_windup.is_none()
            && self.bow_windup.is_none()
            && self.character.actor.hp > 0
            && clock.monotonic - self.last_heal >= 10.0
            && clock.monotonic - self.last_hit >= 10.0
        {
            let (hp, mp) = (self.character.actor.hp, self.character.actor.mp);
            let pp_low = match &self.character.actor.nutrition {
                Some(n) => n.pp < self.character.maximum_pp()?,
                None => false,
            };
            if hp < self.character.maximum_hp()
                || (mp < self.character.max_mp && self.character.natural_mp_recovery() > 0)
                || (pp_low && self.character.natural_pp_recovery()? > 0)
            {
                let updated = self.store.recover_resources(self.character.actor.id, self.character.revision)?;
                self.publish(updated, clock, &mut out)?;
                self.last_heal = clock.monotonic;
                let mut events = Vec::new();
                if hp != self.character.actor.hp {
                    events.push(world::health(player, native_resource(self.character.actor.hp)?));
                }
                if mp != self.character.actor.mp {
                    events.push(world::mana(player, native_resource(self.character.actor.mp)?));
                }
                if !events.is_empty() { out.push(world::batch(player, &events, false)?); }
            } else {
                self.last_heal = clock.monotonic;
            }
        }
        let mut respawned = false;
        for cooldown in self.cooldowns.clone() {
            if clock.monotonic < cooldown.deadline {
                continue;
            }
            let row = self.store.respawn_encounter(
                self.character.actor.id,
                &cooldown.key,
                cooldown.generation,
                cooldown.due,
                clock.epoch_ms.max(cooldown.due),
            )?;
            self.cooldowns.retain(|c| c.key != cooldown.key);
            let spawn = world::spawn(&actor(&row), true)?;
            if let Some(old) = self
                .population
                .encounters
                .iter_mut()
                .find(|e| e.spawn_key == row.spawn_key)
            {
                *old = row;
            } else {
                self.population.encounters.push(row);
            }
            out.push(world::batch(player, &[spawn], false)?);
            respawned = true;
        }
        if respawned {
            self.send_vitals(&mut out)?;
        }
        self.drain_loot(clock, &mut out)?;
        Ok(out)
    }
}
