//! Original chat payloads and v21's local commands. Travel and combat continue
//! through their normal world/store barriers; commands do not bypass READY.
use super::dialogue::conversation::{decimal, space};
use super::*;

pub(super) fn travel_notice(e: Error) -> Option<&'static str> {
    Some(match e.0 {
        "invalid field ID" => "허용된 지도 ID만 사용할 수 있습니다.",
        "unknown field" | "field file missing" => {
            "해당 지도 파일이 없습니다. !exits 로 연결된 지도를 확인하세요."
        }
        "field changed since verification" => {
            "지도 파일이 확인된 원본과 달라졌습니다. 이동을 취소했습니다."
        }
        "field is not directly connected" => {
            "직접 연결된 지도로만 이동할 수 있습니다. !exits 를 확인하세요."
        }
        "no field in this direction" => "이 방향에는 연결된 지도가 없습니다.",
        "already in this field" => "이미 이 지도에 있습니다.",
        "no nearby passage on opposite edge" => {
            "맞은편 경계의 가까운 곳에 진입 통로가 없습니다. 경계를 따라 조금 이동한 뒤 다시 시도하세요."
        }
        _ => return None,
    })
}
impl LocalWorld<'_> {
    fn chat_travel(
        &mut self,
        arg: &str,
        adjacent: bool,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        // Resolve first, as Python does, then keep committed expiration output
        // if a later recoverable travel check refuses the requested move.
        let resolved = if adjacent {
            if arg.eq_ignore_ascii_case(&self.character.actor.map) {
                Err(Error("already in this field"))
            } else {
                self.catalog
                    .resolve(&self.character.actor.map, arg)
                    .map(|(f, d)| (f.id.clone(), d))
            }
        } else {
            self.catalog.get(arg).map(|f| (f.id.clone(), 0))
        };
        let (destination, direction) = match resolved {
            Ok(v) => v,
            Err(e) => {
                if let Some(text) = travel_notice(e) {
                    out.push(self.say(text)?);
                    return Ok(());
                }
                return Err(e);
            }
        };
        if !self.holding_equipment() {
            out.extend(self.tick_effect(clock)?);
        }
        match self.travel(
            &destination,
            direction,
            Travel::Entry { local: !adjacent },
            clock,
        ) {
            Ok(frames) => out.extend(frames),
            Err(e) => {
                if let Some(text) = travel_notice(e) {
                    out.push(self.say(text)?);
                } else {
                    return Err(e);
                }
            }
        }
        Ok(())
    }
    fn teleport_command(
        &mut self,
        arg: &str,
        relative: bool,
        clock: Clock,
        out: &mut Frames,
    ) -> Result<()> {
        let lower = arg.to_lowercase();
        let parts: Vec<_> = lower.split(space).filter(|s| !s.is_empty()).collect();
        let c = &self.character.actor;
        let f = self.catalog.get(&c.map)?;
        let point = if !relative && parts.len() == 1 && matches!(parts[0], "back" | "복귀" | "취소")
        {
            let Some((_, point)) = self
                .teleport_origin
                .as_ref()
                .filter(|(map, _)| *map == f.id)
            else {
                out.push(self.say("이 지도에서 돌아갈 순간이동 이전 위치가 없습니다.")?);
                return Ok(());
            };
            point.map(i32::from)
        } else if relative {
            let direction = parts.first().and_then(|s| match *s {
                "n" | "north" | "북" | "북쪽" | "위" => Some((0, -1)),
                "s" | "south" | "남" | "남쪽" | "아래" => Some((0, 1)),
                "w" | "west" | "서" | "서쪽" | "왼쪽" => Some((-1, 0)),
                "e" | "east" | "동" | "동쪽" | "오른쪽" => Some((1, 0)),
                _ => None,
            });
            if parts.len() > 2 || direction.is_none() {
                out.push(self.say("jump e / jump w / jump n / jump s: 동/서/북/남으로 256 이동. jump e 500처럼 거리를 지정할 수 있습니다.")?);
                return Ok(());
            }
            let distance = decimal(parts.get(1).copied().unwrap_or("256"), 5)
                .filter(|n| *n >= 1 && *n <= f.width.max(f.height) as u32);
            let Some(distance) = distance else {
                out.push(self.say(&format!(
                    "점프 거리는 1~{} 사이의 정수입니다.",
                    f.width.max(f.height)
                ))?);
                return Ok(());
            };
            let (dx, dy) = direction.ok_or(Error("missing jump direction"))?;
            [
                i32::from(c.x) + dx * distance as i32,
                i32::from(c.y) + dy * distance as i32,
                c.z.into(),
            ]
        } else {
            let numbers: Option<Vec<_>> = parts.iter().map(|s| decimal(s, 5)).collect();
            if !matches!(parts.len(), 2 | 3) || numbers.is_none() {
                out.push(self.say("tp x y [z]: 지정 좌표로 순간이동 / tp back: 직전 위치 복귀 / where: 현재 좌표. x y z에는 숫자를 입력하세요.")?);
                return Ok(());
            }
            let values = numbers.ok_or(Error("missing teleport point"))?;
            [
                values[0] as i32,
                values[1] as i32,
                values.get(2).copied().unwrap_or(c.z.into()) as i32,
            ]
        };
        if !f.contains(point[0], point[1], point[2]) {
            out.push(self.say(&format!(
                "현재 지도 범위: X 0~{}, Y 0~{}, 높이 0~8192. 이동하지 않았습니다.",
                f.width - 1,
                f.height - 1
            ))?);
            return Ok(());
        }
        if point == [c.x, c.y, c.z].map(i32::from) {
            out.push(self.say("이미 그 위치에 있습니다.")?);
            return Ok(());
        }
        let map = f.id.clone();
        out.extend(self.travel(&map, 0, Travel::Teleport(point.map(|v| v as u16)), clock)?);
        Ok(())
    }
    pub fn command(&mut self, text: &str, clock: Clock) -> Result<Frames> {
        clock.validate()?;
        let mut out = vec![];
        if self.pending.is_some() {
            return Ok(out);
        }
        let line = text
            .trim_start_matches(['!', '/'])
            .trim_start_matches(space);
        let split = line.find(space).unwrap_or(line.len());
        let cmd = line[..split].to_lowercase();
        let arg = line[split..].trim_matches(space);
        let cmd = cmd.as_str();
        let quest_change = matches!(cmd, "quest" | "임무" | "journey" | "탐험")
            && !matches!(arg, "" | "status" | "상태");
        let trading = matches!(cmd, "shop" | "상점" | "buy" | "구입" | "sell" | "판매");
        if self.native.is_some() && (trading || quest_change || matches!(cmd, "talk" | "대화")) {
            self.close_native(
                Some("대화창을 닫은 뒤 명령을 다시 입력하세요."),
                false,
                clock,
                &mut out,
            )?;
            return Ok(out);
        }
        if !self.ready
            && matches!(
                cmd,
                "tp" | "teleport"
                    | "텔레포트"
                    | "순간이동"
                    | "jump"
                    | "점프"
                    | "speed"
                    | "속도"
                    | "go"
                    | "이동"
                    | "travel"
                    | "여행"
                    | "attack"
                    | "공격"
                    | "heal"
                    | "회복"
                    | "home"
                    | "귀환"
                    | "train"
                    | "훈련"
                    | "loot"
                    | "전리품"
                    | "talk"
                    | "대화"
                    | "quest"
                    | "임무"
                    | "journey"
                    | "탐험"
                    | "shop"
                    | "상점"
                    | "buy"
                    | "구입"
                    | "sell"
                    | "판매"
            )
        {
            out.push(self.say("필드 입장 처리가 끝난 뒤 다시 시도하세요.")?);
            return Ok(out);
        }
        if self.held_item.is_some() && (trading || quest_change) {
            if self.holding_equipment() {
                out.push(self.say("장비를 먼저 놓거나 취소한 뒤 요청하세요.")?);
                return Ok(out);
            }
            self.cancel_drag(false, &mut out)?;
            self.close_interaction();
            out.push(self.say("아이템 집기를 취소했습니다. NPC와 다시 대화한 뒤 요청하세요.")?);
            return Ok(out);
        }
        if self.npc_command(cmd, arg, clock, &mut out)? {
            return Ok(out);
        }
        match cmd {
            "help" | "도움" => {
                if self.character.actor.nutrition.is_some() {
                    out.push(self.say("음식: 닭고기 우클릭으로 PP 회복. PP 고갈 또는 식중독은 근접 피해를 줄입니다. 감염 음식은 의술로 검사·소독하고, 식중독은 약국의 식중독약 구입 (50골드) 후 복용해 치료하세요.")?);
                }
                if self.arrow_control {
                    out.push(self.say("journey 네 도시 탐험 진행 / 조교와 대화 후 journey accept 수락, journey turnin 귀환 보상. 닭고기 임무 완료 후 시작합니다.")?);
                    out.push(self.say("도시 보급: M07 카림 (6887,7031), talk karim / I09 떠돌이 약장수 (5360,7120), talk drugseller. 클릭 후 포션 구입에서 HP/MP를 보충하세요.")?);
                    out.push(self.say("장비: M07 야흐야 (6323,6935)를 클릭하면 스틸레토우를 75골드에 구입합니다. 힘 15·검술 1. 대거를 가방에 내려놓고 무기칸에 장착하세요.")?);
                }
                for text in [
                    "채팅에 영어 소문자로 입력하세요. ! 없이 사용 가능하며 기존 !명령과 한글 별칭도 지원합니다.",
                    "I 소지품에서 지도 우클릭 / map: 원본 지도 창 열기. 돋보기로 확대합니다.",
                    "save 저장 / where 위치 / stats 기록 / attack 가까운 상대 공격 / heal 회복 / home 시작점 / loot 전리품 확인",
                    "exits 연결 지도 / go k08 인접 이동 / maps outdoor 또는 maps special 지도 목록 / travel k09 로컬 여행",
                    "portals 현재 지도의 원본 포탈 좌표. 해당 영역에 걸어 들어가면 이동합니다.",
                    "speed 1~4 이동속도 치트 / speed reset 기본속도 / 재접속하면 초기화됩니다.",
                    "jump e/w/n/s 동/서/북/남으로 256 이동 / jump e 500 거리 지정 / tp 6000 2000 좌표 이동 / tp back 복귀",
                    "talk instructor / quest accept / quest turnin / quest reward 버클러 / talk kelly → shop kelly / talk olga → sell meat",
                    "문트: travel l12 / 약국 제이미 (3440,1872), talk jamie → shop jamie / 입구 북쪽 닭·쥐 로컬 사냥 구역",
                    "K 스킬창에서 고양이의 영혼을 자기에게 사용: MP15, 30초, 성공 시 영혼 XP+10. 훈련 반격 감소는 로컬 규칙입니다.",
                ] {
                    out.push(self.say(text)?);
                }
            }
            "map" | "지도" => out.extend(self.show_map(clock)?),
            "tp" | "teleport" | "텔레포트" | "순간이동" | "jump" | "점프" => {
                self.teleport_command(arg, matches!(cmd, "jump" | "점프"), clock, &mut out)?
            }
            "speed" | "속도" => {
                if arg.is_empty() {
                    out.push(self.say(&format!(
                        "현재 이동속도 {}배. speed 1~4 / speed reset 기본값. 재접속 시 초기화.",
                        self.speed_multiplier
                    ))?);
                    return Ok(out);
                }
                let value = arg.to_lowercase();
                let value = if matches!(value.as_str(), "reset" | "off" | "기본" | "초기화") {
                    "1"
                } else {
                    &value
                };
                if !matches!(value, "1" | "2" | "3" | "4") {
                    out.push(self.say(
                        "speed 1, speed 2, speed 3, speed 4 또는 speed reset을 입력하세요.",
                    )?);
                    return Ok(out);
                }
                self.speed_multiplier = value.as_bytes()[0] - b'0';
                self.sync_speed(&mut out)?;
                out.push(self.say(&format!(
                    "이동속도 {}배 적용. 걷기·달리기에 적용되며 재접속하면 기본값입니다.",
                    self.speed_multiplier
                ))?);
            }
            "exits" | "출구" => {
                let f = self.catalog.get(&self.character.actor.map)?;
                out.push(self.say(&format!("{} {} - 연결 지도:", f.id, f.name))?);
                let rows = self.catalog.exits(&f.id)?;
                if rows.is_empty() {
                    out.push(self.say("연결된 지도가 없습니다. home으로 귀환하세요.")?);
                } else {
                    for row in rows {
                        out.push(self.say(&row)?);
                    }
                }
            }
            "portals" | "포탈" => {
                let rows = self.catalog.portals(&self.character.actor.map)?;
                if rows.is_empty() {
                    out.push(self.say("이 지도에는 확인된 무조건 이동 포탈이 없습니다.")?);
                }
                for p in rows {
                    let [l, t, r, b] = p.rectangle;
                    let [x, y, z] = p.point;
                    out.push(self.say(&format!(
                        "포탈 {}: ({}, {}) 주변 → {} ({x}, {y}, {z}). 영역에 걸어 들어가세요.",
                        p.event_id,
                        (l + r) / 2,
                        (t + b) / 2,
                        p.destination
                    ))?);
                }
            }
            "go" | "이동" => {
                if arg.is_empty() {
                    out.push(self.say(
                        "go k08 또는 go s 형식으로 입력하세요. exits로 연결 지도를 확인하세요.",
                    )?);
                } else {
                    self.chat_travel(arg, true, clock, &mut out)?;
                }
            }
            "maps" | "지도목록" => {
                let parts: Vec<_> = arg.split(space).filter(|s| !s.is_empty()).collect();
                if parts.len() > 2
                    || parts
                        .first()
                        .is_some_and(|s| !matches!(*s, "야외" | "outdoor" | "특수" | "special"))
                {
                    out.push(self.say("maps outdoor 1 또는 maps special 1 형식으로 입력하세요.")?);
                    return Ok(out);
                }
                let category = if parts
                    .first()
                    .is_some_and(|s| matches!(*s, "특수" | "special"))
                {
                    "special"
                } else {
                    "outdoor"
                };
                let Some(page) = decimal(parts.get(1).copied().unwrap_or("1"), 2) else {
                    out.push(self.say("지도 목록 페이지는 1부터 지정하세요.")?);
                    return Ok(out);
                };
                let rows = self.catalog.list_maps(category)?;
                let total = rows.len().div_ceil(6);
                if page < 1 || page as usize > total {
                    out.push(self.say(&format!("지도 목록은 1~{total}페이지입니다."))?);
                    return Ok(out);
                }
                let labels = rows
                    .iter()
                    .skip((page as usize - 1) * 6)
                    .take(6)
                    .map(|f| {
                        let name = if f.name.is_empty() {
                            match f.id.as_str() {
                                "BG" => "초보자 시작맵",
                                "MJ" => "이벤트맵",
                                _ => &f.id,
                            }
                        } else {
                            &f.name
                        };
                        format!("{} {name}", f.id)
                    })
                    .collect::<Vec<_>>()
                    .join(" / ");
                out.push(self.say(&format!(
                    "{} 지도 {page}/{total}: {labels}",
                    if category == "outdoor" {
                        "야외"
                    } else {
                        "특수"
                    }
                ))?);
                out.push(self.say("원본 방향 연결은 exits / go, 로컬 여행은 travel 지도id / 복귀는 home. 특수 목록: maps special 1")?);
            }
            "travel" | "여행" => {
                if arg.is_empty() {
                    out.push(self.say("travel k09 또는 travel old처럼 입력하세요. maps outdoor / maps special로 확인하세요.")?);
                } else {
                    self.chat_travel(arg, false, clock, &mut out)?;
                }
            }
            "save" | "저장" => {
                // v21 save explicitly refreshes native UI only. Its chat quote
                // retains the old revision and is rejected on confirmation.
                self.character = self.store.save(&update(&self.character))?;
                self.native_after_change(clock, &mut out)?;
                out.push(self.say("캐릭터와 현재 위치를 저장했습니다.")?);
            }
            "where" | "위치" => {
                let c = &self.character.actor;
                out.push(self.say(&format!("{} ({}, {}, {})", c.map, c.x, c.y, c.z))?);
            }
            "stats" | "기록" => out.push(self.say(&format!(
                "훈련 경험치 {} / 처치 {} / 생명력 {} / 골드 {}",
                self.character.experience,
                self.character.kills,
                self.character.actor.hp,
                self.character.gold
            ))?),
            "attack" | "공격" => out.extend(self.attack(None, clock)?),
            "loot" | "전리품" => {
                if self.holding_equipment() {
                    out.push(self.say("장비를 먼저 놓거나 취소한 뒤 전리품을 수령하세요.")?);
                    return Ok(out);
                }
                let before = self.items()?.len();
                self.drain_loot(clock, &mut out)?;
                out.push(self.say(if self.items()?.len() > before {
                    "이전 버전의 미수령 전리품을 가방에 지급했습니다."
                } else {
                    "시체를 클릭해 열고, 아이템을 집어 가방이나 빈 단축칸에 놓으세요."
                })?);
            }
            "heal" | "회복" => out.extend(self.heal(clock)?),
            "home" | "귀환" => {
                if self.holding_equipment() {
                    out.push(self.say("장비를 먼저 놓거나 취소한 뒤 귀환하세요.")?);
                    return Ok(out);
                }
                if self.character.actor.map != "K07" {
                    self.chat_travel("K07", false, clock, &mut out)?;
                    return Ok(out);
                }
                let mut candidate = update(&self.character);
                candidate.x = 4208;
                candidate.y = 3696;
                candidate.z = 0;
                candidate.battle_mode = 0;
                let mut actor = self.character.actor.clone();
                actor.x = 4208;
                actor.y = 3696;
                actor.z = 0;
                actor.battle_mode = 0;
                let reply = world::batch(actor.object_id, &[world::position(&actor)], false)?;
                self.cancel_drag(false, &mut out)?;
                self.close_native(None, true, clock, &mut out)?;
                self.close_interaction();
                let updated = self.store.save(&candidate)?;
                self.publish(updated, clock, &mut out)?;
                self.last_edge = None;
                self.portal_occupied = self
                    .catalog
                    .portals("K07")?
                    .iter()
                    .filter(|p| p.contains(4208, 3696, 0))
                    .map(|p| p.event_id)
                    .collect();
                out.push(reply);
                out.push(self.say("스피노 시작점으로 돌아왔습니다.")?);
            }
            "train" | "훈련" => {
                let count = self
                    .population
                    .encounters
                    .iter()
                    .filter(|e| e.state == "alive")
                    .count();
                let message = if self.character.actor.map == "OLD" {
                    format!(
                        "현재 살아 있는 던전 상대 {count}마리. 스켈레톤은 30초 뒤 재생성되며 아케론 처치는 유지됩니다."
                    )
                } else {
                    format!(
                        "현재 살아 있는 훈련 상대 {count}마리. 쓰러진 상대는 8초 뒤 같은 자리에서 나타납니다."
                    )
                };
                out.push(self.say(&message)?);
            }
            _ if text.starts_with(['!', '/']) => {
                out.push(self.say("지원 명령은 help로 확인하세요.")?)
            }
            _ => out.push(self.say(&format!(
                "{}: {}",
                self.character.actor.name,
                text.chars().take(120).collect::<String>()
            ))?),
        }
        Ok(out)
    }
}
