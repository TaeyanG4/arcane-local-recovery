//! Loopback transport with a verified client runtime and connection-local world.
//! Every state change is already committed by LocalWorld. Disconnect never
//! flushes it again, especially after a failed or partially transmitted reply.
use crate::{
    Error, Result,
    local::{Clock, Frames, LocalWorld},
    runtime::WorldConfig,
    store::{Store, migration::Report},
    wire::{self, FrameReader},
    world,
};
use std::{
    collections::HashSet,
    io::{Read, Write},
    net::{Ipv4Addr, SocketAddrV4, TcpListener, TcpStream},
    path::{Path, PathBuf},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
    },
    thread::{self, JoinHandle},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub struct Server {
    port: u16,
    stopping: Arc<AtomicBool>,
    worker: Option<JoinHandle<()>>,
    startup: Option<Startup>,
}
#[derive(serde::Serialize)]
pub struct Startup {
    migration: Report,
    backup: PathBuf,
}
impl Server {
    pub fn start(save: &Path, port: u16) -> Result<Self> {
        Self::start_configured(save, port, None)
    }
    pub fn start_world(save: &Path, port: u16, config: WorldConfig) -> Result<Self> {
        Self::start_configured(save, port, Some(Arc::new(config)))
    }
    fn start_configured(save: &Path, port: u16, config: Option<Arc<WorldConfig>>) -> Result<Self> {
        // Bind first, then take the exclusive save lease before accepting.
        let listener = TcpListener::bind(SocketAddrV4::new(Ipv4Addr::LOCALHOST, port))
            .map_err(|_| Error("cannot bind loopback port"))?;
        listener
            .set_nonblocking(true)
            .map_err(|_| Error("cannot configure listener"))?;
        let port = listener
            .local_addr()
            .map_err(|_| Error("cannot inspect listener"))?
            .port();
        let (store, startup) = if config.is_some() {
            let store = if config.as_ref().is_some_and(|c| c.features.bank) { Store::open_bank(save)? }
            else if config.as_ref().is_some_and(|c| c.features.ice) { Store::open_ice(save)? }
            else if config.as_ref().is_some_and(|c| c.features.casters) { Store::open_power_blade(save)? }
            else if config.as_ref().is_some_and(|c| c.features.infected) {
                Store::open_infected(save)?
            } else if config.as_ref().is_some_and(|c| c.features.frontier) {
                Store::open_ailments(save)?
            } else if config.as_ref().is_some_and(|c| c.features.mobility) {
                Store::open_mobility(save)?
            } else if config.as_ref().is_some_and(|c| c.features.sight) {
                Store::open_sight(save)?
            } else if config.as_ref().is_some_and(|c| c.features.detect_enemy) {
                Store::open_scouting(save)?
            } else if config.as_ref().is_some_and(|c| c.features.power_armor) {
                Store::open_buffs(save)?
            } else if config.as_ref().is_some_and(|c| c.features.regional) {
                Store::open_debuffs(save)?
            } else if config.as_ref().is_some_and(|c| c.features.arrows) {
                Store::open_nutrition(save)?
            } else {
                Store::open_migrating(save)?
            };
            let startup = Startup {
                migration: store.migration_report().clone(),
                backup: store.backup()?,
            };
            (Arc::new(store), Some(startup))
        } else {
            (Arc::new(Store::open(save)?), None)
        };
        let slots = Arc::new(Mutex::new(HashSet::new()));
        let stopping = Arc::new(AtomicBool::new(false));
        let stop = stopping.clone();
        let worker = thread::Builder::new()
            .name("arcane-listener".into())
            .spawn(move || {
                let mut sessions: Vec<JoinHandle<()>> = Vec::new();
                let mut session_id = 1u32;
                while !stop.load(Ordering::Acquire) {
                    let mut index = 0;
                    while index < sessions.len() {
                        if sessions[index].is_finished() {
                            let _ = sessions.swap_remove(index).join();
                        } else {
                            index += 1;
                        }
                    }
                    match listener.accept() {
                        Ok((stream, _)) => {
                            if sessions.len() >= 32 {
                                drop(stream);
                                continue;
                            }
                            let store = store.clone();
                            let stop = stop.clone();
                            let config = config.clone();
                            let slots = slots.clone();
                            let Some(next) = session_id.checked_add(1) else {
                                break;
                            };
                            let id = session_id;
                            session_id = next;
                            if let Ok(worker) = thread::Builder::new()
                                .name(format!("arcane-session-{id}"))
                                .spawn(move || {
                                    // Error values contain no packet bytes, passwords, or character names.
                                    if let Err(error) =
                                        session(stream, id, store, stop, config, slots)
                                    {
                                        eprintln!("session={id} closed reason={error}");
                                    }
                                })
                            {
                                sessions.push(worker);
                            }
                        }
                        Err(error) if error.kind() == std::io::ErrorKind::WouldBlock => {
                            thread::sleep(Duration::from_millis(10))
                        }
                        Err(_) => break,
                    }
                }
                stop.store(true, Ordering::Release);
                for worker in sessions {
                    let _ = worker.join();
                }
            })
            .map_err(|_| Error("cannot start listener thread"))?;
        Ok(Self {
            port,
            stopping,
            worker: Some(worker),
            startup,
        })
    }
    pub fn port(&self) -> u16 {
        self.port
    }
    pub fn startup(&self) -> Option<&Startup> {
        self.startup.as_ref()
    }
    pub fn shutdown(&mut self) {
        self.stopping.store(true, Ordering::Release);
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        self.shutdown();
    }
}

fn send(stream: &mut impl Write, data: &[u8]) -> Result<()> {
    stream
        .write_all(data)
        .map_err(|_| Error("socket write failed"))
}
fn send_frames(stream: &mut impl Write, frames: Frames) -> Result<()> {
    for data in frames {
        send(stream, &data)?;
    }
    Ok(())
}
type ActiveSlots = Arc<Mutex<HashSet<u8>>>;
struct SlotClaim {
    slots: ActiveSlots,
    slot: u8,
}
impl SlotClaim {
    fn acquire(slots: &ActiveSlots, slot: u8) -> Result<Option<Self>> {
        let acquired = slots
            .lock()
            .map_err(|_| Error("active slots unavailable"))?
            .insert(slot);
        Ok(acquired.then(|| Self {
            slots: slots.clone(),
            slot,
        }))
    }
}
impl Drop for SlotClaim {
    fn drop(&mut self) {
        // Removal also runs after enter, SQL, framing or socket errors and unwind.
        self.slots
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .remove(&self.slot);
    }
}
struct SessionWorld<'a> {
    world: LocalWorld<'a>,
    // Drop the world before releasing ownership to another connection.
    _claim: SlotClaim,
}
fn clock(started: Instant) -> Result<Clock> {
    let epoch = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| Error("invalid system clock"))?
        .as_millis();
    Ok(Clock {
        monotonic: started.elapsed().as_secs_f64(),
        epoch_ms: i64::try_from(epoch).map_err(|_| Error("system clock overflow"))?,
    })
}
fn selection(store: &Store) -> Result<Vec<u8>> {
    world::character_list(
        &store
            .list()?
            .into_iter()
            .map(|c| c.actor)
            .collect::<Vec<_>>(),
    )
}
fn session(
    mut stream: TcpStream,
    id: u32,
    store: Arc<Store>,
    stop: Arc<AtomicBool>,
    config: Option<Arc<WorldConfig>>,
    slots: ActiveSlots,
) -> Result<()> {
    stream
        // Spell windup/flight deadlines need finer scheduling than the former
        // 200ms idle poll. Socket activity still ticks after each decoded batch.
        .set_read_timeout(Some(Duration::from_millis(33)))
        .map_err(|_| Error("socket configuration failed"))?;
    stream
        .set_write_timeout(Some(Duration::from_secs(2)))
        .map_err(|_| Error("socket configuration failed"))?;
    run_session(&mut stream, id, &store, &stop, config.as_deref(), &slots)
}
fn run_session(
    stream: &mut (impl Read + Write),
    id: u32,
    store: &Store,
    stop: &AtomicBool,
    config: Option<&WorldConfig>,
    slots: &ActiveSlots,
) -> Result<()> {
    send(stream, &wire::handshake(id)?)?;
    let started = Instant::now();
    let mut active: Option<SessionWorld<'_>> = None;
    let mut reader = FrameReader::default();
    let mut buffer = [0; 65536];
    let mut authenticated = false;
    let mut warned = HashSet::new();
    while !stop.load(Ordering::Acquire) {
        let count = match stream.read(&mut buffer) {
            Ok(0) => {
                if reader.pending_len() != 0 {
                    return Err(Error("incomplete frame at disconnect"));
                }
                break;
            }
            Ok(n) => n,
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::TimedOut | std::io::ErrorKind::WouldBlock
                ) =>
            {
                if let Some(active) = &mut active {
                    send_frames(stream, active.world.tick(clock(started)?)?)?;
                }
                continue;
            }
            Err(_) => return Err(Error("socket read failed")),
        };
        reader.push(&buffer[..count])?;
        while let Some(frame) = reader.next_frame()? {
            if frame.marker == b'%' {
                if frame.payload[0] == b'A' {
                    send(stream, &wire::frame(b'%', b"B")?)?;
                }
                continue;
            }
            let payload = &frame.payload;
            let opcode = u32::from_le_bytes(
                payload
                    .get(..4)
                    .ok_or(Error("game packet has no opcode"))?
                    .try_into()
                    .unwrap(),
            );
            match opcode {
                wire::LOGIN => {
                    if authenticated {
                        return Err(Error("duplicate login"));
                    }
                    let (account, password) = wire::parse_login(payload)?;
                    if account != b"local" || password != b"local" {
                        send(
                            stream,
                            &wire::status(
                                "비밀번호가 틀립니다. 로컬 계정 local / local을 입력하세요.",
                            )?,
                        )?;
                        continue;
                    }
                    let response = selection(store)?;
                    authenticated = true;
                    send(stream, &response)?;
                }
                _ if !authenticated => send(
                    stream,
                    &wire::status("로컬 계정 local / local로 먼저 로그인하세요.")?,
                )?,
                0x21a => {
                    if active.is_some() {
                        return Err(Error("creation during world session"));
                    }
                    let c = world::parse_creation(payload)?;
                    if world::equipment_slot(614 + u16::from(c.appearance[5])).is_err() {
                        send(
                            stream,
                            &wire::status(
                                "지원하지 않는 머리 모양입니다. 다른 모양을 선택하세요.",
                            )?,
                        )?;
                        continue;
                    }
                    match store.create(c.slot, &c.name, c.appearance) {
                        Ok(_) => send(stream, &selection(store)?)?,
                        Err(Error(
                            "character slot occupied"
                            | "character name occupied"
                            | "invalid character name"
                            | "invalid character creation",
                        )) => send(
                            stream,
                            &wire::status(
                                "캐릭터를 저장하지 못했습니다. 슬롯·이름·저장 상태를 확인하세요.",
                            )?,
                        )?,
                        Err(error) => return Err(error),
                    }
                }
                0x21b => {
                    if payload.len() != 5 || payload[4] >= 5 {
                        return Err(Error("invalid character selection"));
                    }
                    if active.is_some() {
                        return Err(Error("duplicate world entry"));
                    }
                    let Some(config) = config else {
                        send(
                            stream,
                            &wire::status(
                                "Rust 월드 전환을 검증 중입니다. 현재 이 서버는 로그인과 캐릭터 생성만 지원합니다.",
                            )?,
                        )?;
                        continue;
                    };
                    let slot = payload[4];
                    let Some(claim) = SlotClaim::acquire(slots, slot)? else {
                        send(stream, &wire::status("이미 접속 중인 캐릭터입니다.")?)?;
                        continue;
                    };
                    let Some(character) = store.get(slot)? else {
                        send(stream, &wire::status("선택한 슬롯에 캐릭터가 없습니다.")?)?;
                        continue;
                    };
                    let character = store.claim_grant(character.actor.id)?;
                    let mut world = LocalWorld::new(store, &config.catalog, character)?;
                    world.configure_dialogue(config.features.dialogue)?;
                    world.configure_monsters(config.features.positions)?;
                    world.configure_projectiles(config.features.projectiles)?;
                    world.configure_arrows(config.features.arrows)?;
                    world.configure_shop(
                        config.features.shop,
                        config.features.sell,
                        config.features.potions,
                        id,
                    )?;
                    world.configure_loot_shop(config.features.loot_shop)?;
                    world.configure_regional(config.features.regional)?;
                    world.configure_frontier(config.features.frontier)?;
                    world.configure_infected(config.features.infected)?;
                    world.configure_casters(config.features.casters)?;
                    world.configure_pashat(config.features.pashat)?;
                    world.configure_ice(config.features.ice)?;
                    world.configure_bank(config.features.bank)?;
                    world.configure_return_orbs(config.features.pashat)?;
                    world.configure_martial_growth(config.features.pashat)?;
                    world.configure_higher_potions(config.features.pashat)?;
                    world.configure_vitals(config.features.vitals)?;
                    world.configure_archery(config.features.archery)?;
                    world.configure_stack_transfers(config.features.stack_transfers)?;
                    world.configure_equipment_sale(config.features.equipment_sale)?;
                    world.configure_sight(config.features.sight)?;
                    world.configure_mobility(config.features.mobility)?;
                    let entry = world.enter(clock(started)?)?;
                    active = Some(SessionWorld {
                        world,
                        _claim: claim,
                    });
                    send_frames(stream, entry)?;
                }
                0x238 if active.is_none() => {
                    if payload.len() != 6 || payload[4] != 0 || payload[5] > 1 {
                        return Err(Error("invalid player-attack preference"));
                    }
                }
                _ => {
                    if let Some(active) = &mut active {
                        let reply = active.world.packet(payload, clock(started)?)?;
                        send_frames(stream, reply.frames)?;
                        if reply.handled {
                            continue;
                        }
                    }
                    // Bound diagnostics even for a stream of distinct unknown opcodes.
                    if warned.len() < 64 && warned.insert(opcode) {
                        let text = format!("아직 복원되지 않은 기능입니다. 요청 코드 {opcode:04x}");
                        let response = match &active {
                            Some(active) => active.world.say(&text)?,
                            None => wire::status(&text)?,
                        };
                        send(stream, &response)?;
                    }
                }
            }
        }
        if let Some(active) = &mut active {
            send_frames(stream, active.world.tick(clock(started)?)?)?;
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    struct PartialFailure {
        bytes: Vec<u8>,
        calls: usize,
    }
    impl Write for PartialFailure {
        fn write(&mut self, data: &[u8]) -> std::io::Result<usize> {
            self.calls += 1;
            if self.calls > 1 {
                return Err(std::io::ErrorKind::ConnectionReset.into());
            }
            let n = data.len().min(2);
            self.bytes.extend_from_slice(&data[..n]);
            Ok(n)
        }
        fn flush(&mut self) -> std::io::Result<()> {
            Ok(())
        }
    }
    #[test]
    fn partial_response_stops_before_remaining_frames() {
        let mut stream = PartialFailure {
            bytes: vec![],
            calls: 0,
        };
        assert_eq!(
            send_frames(&mut stream, vec![vec![1, 2, 3, 4], vec![5, 6]]),
            Err(Error("socket write failed"))
        );
        assert_eq!(stream.bytes, [1, 2]);
        assert_eq!(stream.calls, 2);
    }
    #[test]
    fn slot_claim_is_exclusive_and_released_during_unwind() {
        let slots = Arc::new(Mutex::new(HashSet::new()));
        let _ = std::panic::catch_unwind(|| {
            let _claim = SlotClaim::acquire(&slots, 0).unwrap().unwrap();
            assert!(SlotClaim::acquire(&slots, 0).unwrap().is_none());
            assert!(SlotClaim::acquire(&slots, 1).unwrap().is_some());
            panic!("entry failed");
        });
        assert!(slots.lock().unwrap().is_empty());
        assert!(SlotClaim::acquire(&slots, 0).unwrap().is_some());
    }
}
