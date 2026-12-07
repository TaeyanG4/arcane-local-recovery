//! Exact executable identities accepted by the client patch verifiers.
//! This only reads the file; it never loads or executes client code.
use crate::{Error, Result, fields::Catalog};
use sha2::{Digest, Sha256};
use std::{fs::File, io::Read, path::Path};

#[derive(Clone, Copy, Debug, PartialEq, Eq, serde::Serialize)]
pub struct ClientFeatures {
    pub dialogue: bool,
    pub arrival: bool,
    pub shop: bool,
    pub sell: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub potions: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub positions: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub projectiles: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub arrows: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub loot_shop: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub regional: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub vitals: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub archery: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub stack_transfers: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub power_armor: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub detect_enemy: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub equipment_sale: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub sight: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub mobility: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub frontier: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub infected: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub casters: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub pashat: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub ice: bool,
    #[serde(skip_serializing_if = "std::ops::Not::not")]
    pub bank: bool,
}
impl ClientFeatures {
    pub fn verify(path: &Path) -> Result<Self> {
        let mut file = File::open(path).map_err(|_| Error("cannot read client runtime"))?;
        let length = file
            .metadata()
            .map_err(|_| Error("cannot inspect client runtime"))?
            .len();
        if length == 0 || length > 4 * 1024 * 1024 {
            return Err(Error("unsupported client runtime"));
        }
        let mut digest = Sha256::new();
        let mut buffer = [0; 65536];
        let mut count = 0;
        loop {
            let n = file
                .read(&mut buffer)
                .map_err(|_| Error("cannot read client runtime"))?;
            if n == 0 {
                break;
            }
            count += n as u64;
            if count > length {
                return Err(Error("client runtime changed during verification"));
            }
            digest.update(&buffer[..n]);
        }
        if count != length {
            return Err(Error("client runtime changed during verification"));
        }
        // Full hashes cover patch code, PE layout, original bytes and zero state.
        // Rollbacks select their own features; CLI flags cannot weaken the gate.
        let level = match format!("{:x}", digest.finalize()).as_str() {
            "98e8514fc14ce97de23a664a990de2118c8089f81b3aca35d9c82a7e46e75d73" => 0,
            "de8ca45f1198d57b64e788e0dc4e05fb7f0709cde697ff657efb4068e25bf52b" => 1,
            "2efacfb5a968bb7b56f75641c9c0f8a8c8f6461f8ad2a5291fc823ada06e8add" => 2,
            "cdf25994d475f68b8c347d2865c13c038dadf64597fd31754b7c774377012b0c" => 3,
            "b380c056b4c23627e29f21721833bb9f6c0fe10885264b8767232fef5628956e" => 4,
            "82ee3a8315b1893e3da1e581c1261ac5d2bd495d0313f53e67f1fd5370c29d7c" => 5,
            "1ce2bc28b9ad89fb4a8a856a04ad46f65268f25ebc6804f729fde114b5a84125" => 6,
            "2aadcfbb2c88165b1ffc2ca552e9109d097a7b18628022d26e13063926a2e527" => 7,
            "10ef97666cc5793470df18fd02d8a5f8bc3889bd0b2706d773bd19efa548660e" => 8,
            "e919606f865deb08598ac73c8832d005fe4487ee1785897940140b23faa79a10" => 9,
            "2ef3b2ba62cc4cf859b3811d2192e02d21c1d85c202e12ffcec37dfbf39fce29" => 10,
            "73187a4463eb3d709321d4700a23d76f7d331218963bb6d8c1e73cca24f6ac9c" => 11,
            "373936ce458b327fdede7f5685d07cc905f65b54119b26b76b437d37cfa7b46f" => 11,
            "dfb240bfa0e0e40229b7d77cbcda77ce397167f23e3d9b85644dbb3f0b8a1b32" => 11,
            "7239012983d3ccf064ee25f381ea749cdaf456e71790d928395af3cf9d57e37e" => 4,
            "bdf18a1d6d3e435be12f0c23843a51f539c87ee78b474997cb316e680a810eab" => 5,
            "afcd175108048df525bd51777fcf2d3ef8f4bb7257460111224edfc547d7ff1e" => 6,
            "b2435d1fa3753c60d5943176ef62627d843b2c1c654b768f502bf245b9b1600d" => 7,
            "74116063455119f828b45fb10711e2349ecf63663666aaa89d32978000073db6" => 8,
            "124f981b3c29650c33c26fceba328f2bc526563c53ccbd3acef32f8777fdb003" => 9,
            "3526c9ecf48010b21c3138942f229ba5794fd83ca6b71a63c5b1908b3c2664ed" => 10,
            "575225a3134cd8047f60ace4e9c9ad93ff94945c64c1ec1ae45d7f6a450fdc1d" => 11,
            "2a7f083b123b5e0bb673078e41235c1a3e3678c86d041d0040991d07e5824be4" => 11,
            "084e4a528262a756658e5ebdaa45fe6afb269fd419ba9b62a16be58db0b54214" => 11,
            "4b931f35355d5e1b6bbbc8aaccc027afae1c1e9579afa8134e0b35327754af94" => 12,
            "3a7ff117a65db77091bb0951d893a22a3a87e651fa6955c6268058b36bb12f64" => 13,
            "c605adbe89a65f8fa35afa37aeec5ca68d39ec9a46ae0b2e8a7223d7fe9ff48f" => 14,
            "f4a14dce20d8d5d0a685036753c6290b99a36e70e3ee5073419e93879a520ba8" => 15,
            "9f8699ce8b9ba236a5fdedb64003d1b20087c8e1b91748cfc6ad8e6a33467aef" => 17,
            "ba3690a4f8d445ce2d721488c2b00d6e9f3370141627620a5839dead379e9990" => 16,
            "fead38db1abda5a90ccf1a36ec3a456dd06d794974391cade7f3a031a70b962c" => 18,
            "326f354596573c5e60a4d26ccfe43212e16737e9b66f6a17388e20dacbc160c6" => 19,
            "18209fb47e156c38551a0c91a307ea2c3e1baaa8d2bfa3959dfb3638f4b337eb" => 20,
            _ => return Err(Error("unsupported client runtime")),
        };
        Ok(Self {
            dialogue: level >= 1,
            arrival: level >= 2,
            shop: level >= 3,
            sell: level >= 4,
            potions: level >= 5,
            positions: level >= 6,
            projectiles: level >= 7,
            arrows: level >= 8,
            loot_shop: level >= 9,
            regional: level >= 10,
            vitals: level >= 11,
            archery: level >= 12,
            stack_transfers: level >= 13,
            power_armor: level >= 13,
            detect_enemy: level >= 13,
            equipment_sale: level >= 14,
            sight: level >= 14,
            mobility: level >= 14,
            frontier: level >= 15,
            infected: level >= 16,
            casters: level >= 17,
            pashat: level >= 18,
            ice: level >= 19,
            bank: level >= 20,
        })
    }
}

pub struct WorldConfig {
    pub(crate) catalog: Catalog,
    pub(crate) features: ClientFeatures,
}
pub fn validate_dungeon(catalog: &Catalog) -> Result<()> {
    crate::store::combat::validate_dungeon_placements(catalog)
}
pub fn validate_regional(catalog: &Catalog) -> Result<()> {
    crate::store::combat::validate_regional_placements(catalog)
}
pub fn validate_frontier(catalog: &Catalog) -> Result<()> {
    crate::store::combat::validate_frontier_placements(catalog)
}
impl WorldConfig {
    pub fn open(runtime: &Path, fields: &Path) -> Result<Self> {
        let features = ClientFeatures::verify(runtime)?;
        let catalog = Catalog::open(fields)?;
        if features.positions {
            // AI geometry must be validated before opening/migrating saves.
            catalog.navigation("K07")?;
            catalog.navigation("L12")?;
        }
        if features.arrows {
            validate_dungeon(&catalog)?;
        }
        if features.regional {
            validate_regional(&catalog)?;
        }
        if features.frontier { validate_frontier(&catalog)?; }
        Ok(Self { catalog, features })
    }
    pub fn features(&self) -> ClientFeatures {
        self.features
    }
}
