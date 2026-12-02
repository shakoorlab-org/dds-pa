//! Vendor-specific RTPS submessage layouts (IDs 0x80–0x83).

use crate::digest::MerkleDigest;
use crate::qcd::Qcd;
use crate::tier::LinkTier;

/// QCD submessage ID.
pub const SUBMSG_QCD: u8 = 0x80;
/// PDIGEST submessage ID.
pub const SUBMSG_PDIGEST: u8 = 0x81;
/// SLA_BREACH submessage ID.
pub const SUBMSG_SLA_BREACH: u8 = 0x82;
/// AUDIT_FAIL submessage ID.
pub const SUBMSG_AUDIT_FAIL: u8 = 0x83;

/// 4-byte QCD + tier used, precedes DATA.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct QcdSubmessage {
    /// Packed QCD.
    pub qcd: Qcd,
    /// Tier the writer used for classification.
    pub tier_used: LinkTier,
}

impl QcdSubmessage {
    /// Encode to 4 bytes: QCD u16 LE + tier u8 + reserved u8.
    pub fn encode(self) -> [u8; 4] {
        let raw = self.qcd.pack().to_le_bytes();
        [raw[0], raw[1], self.tier_used.0, 0]
    }

    /// Decode from 4 bytes.
    pub fn decode(bytes: &[u8; 4]) -> Option<Self> {
        let qcd = Qcd::unpack(u16::from_le_bytes([bytes[0], bytes[1]]))?;
        Some(Self {
            qcd,
            tier_used: LinkTier::new(bytes[2]),
        })
    }
}

/// 64-byte policy digest announcement.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Pdigest {
    /// Merkle digest.
    pub digest: MerkleDigest,
}

impl Pdigest {
    /// Encode.
    pub fn encode(self) -> [u8; 64] {
        self.digest.to_wire64()
    }

    /// Decode.
    pub fn decode(bytes: &[u8; 64]) -> Self {
        Self {
            digest: MerkleDigest::from_wire64(bytes),
        }
    }
}

/// 8-byte SLA breach notification.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct SlaBreach {
    /// Criticality / class that missed its envelope.
    pub class: u8,
    /// Achieved rate (samples/s, saturating u16).
    pub achieved_rate: u16,
    /// Achieved staleness in ms.
    pub staleness_ms: u16,
    /// Reserved.
    pub reserved: u8,
    /// Flags.
    pub flags: u8,
}

impl SlaBreach {
    /// Encode to 8 bytes.
    pub fn encode(self) -> [u8; 8] {
        let mut out = [0u8; 8];
        out[0] = self.class;
        out[1] = self.flags;
        out[2..4].copy_from_slice(&self.achieved_rate.to_le_bytes());
        out[4..6].copy_from_slice(&self.staleness_ms.to_le_bytes());
        out[6] = self.reserved;
        out[7] = 0;
        out
    }

    /// Decode.
    pub fn decode(bytes: &[u8; 8]) -> Self {
        Self {
            class: bytes[0],
            flags: bytes[1],
            achieved_rate: u16::from_le_bytes([bytes[2], bytes[3]]),
            staleness_ms: u16::from_le_bytes([bytes[4], bytes[5]]),
            reserved: bytes[6],
        }
    }
}

/// 12-byte audit failure event.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AuditFail {
    /// Packed QCD.
    pub qcd_raw: u16,
    /// Tier claimed.
    pub tier: u8,
    /// Band.
    pub band: u8,
    /// Expected PHB.
    pub expected_phb: u16,
    /// Observed PHB.
    pub observed_phb: u16,
    /// Reserved.
    pub reserved: u16,
}

impl AuditFail {
    /// Encode to 12 bytes.
    pub fn encode(self) -> [u8; 12] {
        let mut out = [0u8; 12];
        out[0..2].copy_from_slice(&self.qcd_raw.to_le_bytes());
        out[2] = self.tier;
        out[3] = self.band;
        out[4..6].copy_from_slice(&self.expected_phb.to_le_bytes());
        out[6..8].copy_from_slice(&self.observed_phb.to_le_bytes());
        out[8..10].copy_from_slice(&self.reserved.to_le_bytes());
        out
    }

    /// Decode.
    pub fn decode(bytes: &[u8; 12]) -> Self {
        Self {
            qcd_raw: u16::from_le_bytes([bytes[0], bytes[1]]),
            tier: bytes[2],
            band: bytes[3],
            expected_phb: u16::from_le_bytes([bytes[4], bytes[5]]),
            observed_phb: u16::from_le_bytes([bytes[6], bytes[7]]),
            reserved: u16::from_le_bytes([bytes[8], bytes[9]]),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::digest::MerkleDigest;
    use crate::qcd::{Coupling, Criticality, Novelty, Role, Validity};
    use crate::table::PolicyTable;

    #[test]
    fn qcd_wire_roundtrip() {
        let s = QcdSubmessage {
            qcd: Qcd {
                criticality: Criticality::C2,
                validity: Validity::new(7),
                novelty: Novelty::new(1),
                role: Role::Refresh,
                coupling: Coupling::FeedsControl,
            },
            tier_used: LinkTier::new(3),
        };
        assert_eq!(QcdSubmessage::decode(&s.encode()), Some(s));
    }

    #[test]
    fn pdigest_wire() {
        let d = MerkleDigest::from_table(&PolicyTable::physical_ai_default());
        let p = Pdigest { digest: d };
        assert_eq!(Pdigest::decode(&p.encode()).digest, d);
    }
}
