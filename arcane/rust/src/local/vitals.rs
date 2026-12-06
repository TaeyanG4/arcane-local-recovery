//! Display metadata only. Durable/current HP and combat rules stay unchanged.
use super::*;

impl LocalWorld<'_> {
    pub fn configure_vitals(&mut self, enabled: bool) -> Result<()> {
        if self.entered || (enabled && !self.regional_hunt) {
            return Err(Error(
                "creature vitals require the verified regional runtime",
            ));
        }
        self.vitals_enabled = enabled;
        Ok(())
    }

    pub(super) fn send_vitals(&mut self, out: &mut Frames) -> Result<()> {
        if !self.vitals_enabled {
            return Ok(());
        }
        let epoch = self
            .vitals_epoch
            .checked_add(1)
            .ok_or(Error("vitals epoch exhausted"))?;
        let owner = self.character.actor.object_id;
        let rows: Vec<_> = self
            .population
            .encounters
            .iter()
            .filter(|row| row.state == "alive")
            .collect();
        if rows.len() > 64 || self.session_id == 0 || owner == 0 || owner >= 0x7fff_ffff {
            return Err(Error("invalid vitals snapshot"));
        }
        let mut ids = BTreeSet::new();
        let mut body = b"VIT1".to_vec();
        body.extend(1u16.to_le_bytes());
        body.extend(0u16.to_le_bytes());
        for value in [self.session_id, owner, epoch, rows.len() as u32] {
            body.extend(value.to_le_bytes());
        }
        for row in rows {
            if row.wire_id == 0
                || row.wire_id >= 0x7fff_ffff
                || row.wire_id == owner
                || row.max_hp == 0
                || row.max_hp > i16::MAX as u16
                || row.definition_id == 0
                || row.hp == 0
                || row.hp > row.max_hp
                || !ids.insert(row.wire_id)
            {
                return Err(Error("invalid creature vitals"));
            }
            body.extend(row.wire_id.to_le_bytes());
            body.extend(row.max_hp.to_le_bytes());
            body.extend(row.definition_id.to_le_bytes());
        }
        out.push(crate::wire::frame(b'#', &body)?);
        self.vitals_epoch = epoch;
        Ok(())
    }
}
