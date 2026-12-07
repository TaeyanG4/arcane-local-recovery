//! Native presentation facts and explicitly separate local combat policy.
//! See dungeon-native.md and regional-hunting.md; native presentation support
//! does not itself enable spawns or claim original server balance/placements.

pub struct Profile {
    pub id: u16,
    pub name: &'static str,
    pub motion_style: u8,
    /// Terminal frame of direction zero in the original death sprite.
    /// Full/live snapshots use a stationary canonical facing (D-A-117).
    pub corpse_frame: u8,
    /// Horizontal pixels per original actor update in the native path probe.
    /// Mapping updates to 66ms remains the restoration's pacing policy.
    pub walk_step: u8,
}

const PROFILES: [Profile; 12] = [
    Profile {
        id: 150,
        name: "리자드맨",
        motion_style: 8,
        corpse_frame: 9,
        walk_step: 3,
    },
    Profile { id: 193, name: "비홀더", motion_style: 0, corpse_frame: 9, walk_step: 4 },
    Profile { id: 169, name: "슬라임", motion_style: 0, corpse_frame: 6, walk_step: 3 },
    Profile { id: 167, name: "좀비", motion_style: 0, corpse_frame: 13, walk_step: 3 },
    Profile { id: 153, name: "오크", motion_style: 1, corpse_frame: 8, walk_step: 3 },
    Profile { id: 196, name: "고블린", motion_style: 0, corpse_frame: 9, walk_step: 6 },
    Profile {
        id: 161,
        name: "스켈레톤 검사",
        motion_style: 1,
        corpse_frame: 13,
        walk_step: 4,
    },
    Profile {
        id: 162,
        name: "스켈레톤 궁수",
        motion_style: 5,
        corpse_frame: 9,
        walk_step: 3,
    },
    Profile {
        id: 181,
        name: "아케론",
        motion_style: 1,
        corpse_frame: 13,
        walk_step: 5,
    },
    Profile {
        id: 201,
        name: "뱀",
        motion_style: 0,
        corpse_frame: 5,
        walk_step: 3,
    },
    Profile {
        id: 205,
        name: "닭",
        motion_style: 0,
        corpse_frame: 5,
        walk_step: 2,
    },
    Profile {
        id: 209,
        name: "쥐",
        motion_style: 0,
        corpse_frame: 6,
        walk_step: 2,
    },
];

pub fn profile(id: u16) -> Option<&'static Profile> {
    PROFILES.iter().find(|entry| entry.id == id)
}

/// property.inc STR/DEX/INT/STA levels converted by the original 300-row
/// stat table, including Acheron's levels above the player creation limit.
pub fn native_points(id: u16) -> Option<[u32; 4]> {
    match id {
        150 => Some([192, 96, 235, 154]),
        193 => Some([402, 284, 235, 1920]),
        169 => Some([49, 49, 235, 66]),
        167 => Some([56, 56, 235, 284]),
        153 => Some([245, 389, 235, 120]),
        196 => Some([245, 389, 235, 102]),
        161 => Some([108, 175, 235, 90]),
        162 => Some([120, 192, 235, 120]),
        181 => Some([1118, 863, 1560, 2340]),
        201 => Some([20, 46, 46, 38]),
        _ => None,
    }
}

pub struct Combat {
    pub damage: u16,
    pub experience: u32,
    pub drop: Option<u16>,
    pub respawn_ms: Option<i64>,
}
/// local_dungeon_combat_v1. Resource IDs and AddExp are preserved definitions;
/// guaranteed one-item drops, damage and respawn/permanent boss policy are local.
pub fn combat(id: u16) -> Option<Combat> {
    let (damage, experience, drop, respawn_ms) = match id {
        150 => (10, 38, Some(2033), Some(30_000)),
        193 => (18, 174, Some(2059), Some(45_000)),
        169 => (4, 16, Some(2030), Some(30_000)),
        167 => (7, 47, Some(2037), Some(30_000)),
        153 => (12, 41, Some(2035), Some(30_000)),
        196 => (8, 35, Some(2061), Some(30_000)),
        161 => (8, 28, Some(2031), Some(30_000)),
        162 => (6, 28, Some(2031), Some(30_000)),
        181 => (42, 320, Some(2054), None),
        201 => (5, 22, None, Some(20_000)),
        205 => (3, 10, Some(135), Some(8_000)),
        209 => (3, 10, None, Some(8_000)),
        _ => return None,
    };
    Some(Combat {
        damage,
        experience,
        drop,
        respawn_ms,
    })
}

pub fn is_loot(id: u16) -> bool {
    matches!(id, 135 | 2030 | 2031 | 2033 | 2035 | 2037 | 2054 | 2059 | 2061)
}
