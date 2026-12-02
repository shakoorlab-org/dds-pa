//! Policy table: 32768-entry pure LUT + constructors for Physical AI profiles.

use crate::phb::{Admit, Aggregation, PerHopBehaviour, Reliability};
use crate::qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
use crate::tier::LinkTier;
use crate::{LUT_ENTRIES, NUM_BANDS, NUM_TIERS, SEMANTIC_ENTRIES};
use serde::{Deserialize, Serialize};
use thiserror::Error;

/// Errors loading or validating a policy table.
#[derive(Debug, Error, PartialEq, Eq)]
pub enum TableError {
    /// Wrong number of entries.
    #[error("expected {expected} LUT entries, got {got}")]
    Length {
        /// Expected length.
        expected: usize,
        /// Actual length.
        got: usize,
    },
    /// Monotonicity violation (P3).
    #[error("monotonicity violated at semantic={semantic} tier={tier}")]
    Monotonicity {
        /// Semantic index.
        semantic: usize,
        /// Tier.
        tier: u8,
    },
    /// Starvation: band has zero airtime floor (P4).
    #[error("starvation: band {band} has no admitting entries")]
    Starvation {
        /// Criticality band.
        band: u8,
    },
    /// I/O or format error message.
    #[error("{0}")]
    Format(String),
}

/// Named, versioned classification table.
///
/// `PHB = table[semantic_index][tier]`
#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct PolicyTable {
    /// Human-readable policy name.
    pub name: String,
    /// Semantic version string (e.g. "1.0.0").
    pub version: String,
    /// Flat LUT: index = semantic * NUM_TIERS + tier.
    entries: Vec<u16>,
}

impl PolicyTable {
    /// Create from a flat packed PHB vector (must be [`LUT_ENTRIES`] long).
    pub fn from_packed(
        name: impl Into<String>,
        version: impl Into<String>,
        entries: Vec<u16>,
    ) -> Result<Self, TableError> {
        if entries.len() != LUT_ENTRIES {
            return Err(TableError::Length {
                expected: LUT_ENTRIES,
                got: entries.len(),
            });
        }
        Ok(Self {
            name: name.into(),
            version: version.into(),
            entries,
        })
    }

    /// Lookup PHB — O(1), allocation-free.
    #[inline(always)]
    pub fn classify(&self, qcd: Qcd, tier: LinkTier) -> PerHopBehaviour {
        PerHopBehaviour::unpack(crate::lut::lookup_raw(&self.entries, qcd, tier))
    }

    /// Classify and return packed form (for wire / audit).
    #[inline(always)]
    pub fn classify_packed(&self, qcd: Qcd, tier: LinkTier) -> u16 {
        crate::lut::lookup_raw(&self.entries, qcd, tier)
    }

    /// Raw packed slice (for Merkle hashing).
    pub fn as_packed_slice(&self) -> &[u16] {
        &self.entries
    }

    /// Entries belonging to criticality band `band` (for Merkle region roots).
    pub fn band_slice(&self, band: u8) -> &[u16] {
        let band = (band as usize) % NUM_BANDS;
        // Each band owns SEMANTIC_ENTRIES/8 = 512 semantic rows × 8 tiers = 4096 u16s.
        let rows_per_band = SEMANTIC_ENTRIES / NUM_BANDS;
        let start = band * rows_per_band * NUM_TIERS;
        let end = start + rows_per_band * NUM_TIERS;
        &self.entries[start..end]
    }

    /// Default Physical AI profile: protects C0/C1 under degradation, sheds bulk first.
    pub fn physical_ai_default() -> Self {
        let mut entries = vec![0u16; LUT_ENTRIES];
        for c in 0..8u8 {
            for t in 0..16u8 {
                for n in 0..8u8 {
                    for k in 0..4u8 {
                        let q = Qcd {
                            criticality: Criticality::from_bits(c).expect("c"),
                            validity: Validity::new(t),
                            novelty: Novelty::new(n),
                            role: Role::Keyframe,
                            coupling: Coupling::from_bits(k).expect("k"),
                        };
                        for tier in 0..8u8 {
                            let phb = default_phb(q, LinkTier::new(tier));
                            let idx = q.semantic_index() * NUM_TIERS + tier as usize;
                            entries[idx] = phb.pack();
                        }
                    }
                }
            }
        }
        Self {
            name: "physical-ai-default".into(),
            version: "1.0.0".into(),
            entries,
        }
    }

    /// Clone table but weaken band `band` PHBs (for E5 partial-divergence tests).
    pub fn with_band_weakened(&self, band: u8, levels: u8) -> Self {
        let mut entries = self.entries.clone();
        let rows_per_band = SEMANTIC_ENTRIES / NUM_BANDS;
        let band = (band as usize) % NUM_BANDS;
        let start = band * rows_per_band * NUM_TIERS;
        let end = start + rows_per_band * NUM_TIERS;
        for e in &mut entries[start..end] {
            let mut phb = PerHopBehaviour::unpack(*e);
            if phb.admit == Admit::Admit {
                phb.queue_band = (phb.queue_band + levels).min(7);
                phb.downsample = (phb.downsample + levels).min(15);
                if levels >= 3 {
                    phb.reliability = Reliability::BestEffort;
                }
                if levels >= 5 {
                    phb.admit = Admit::Shed;
                }
            }
            *e = phb.pack();
        }
        Self {
            name: format!("{}-weak-b{band}", self.name),
            version: self.version.clone(),
            entries,
        }
    }
}

fn default_phb(q: Qcd, tier: LinkTier) -> PerHopBehaviour {
    let c = q.criticality.bits();
    let novelty = q.novelty.0;
    let coupling = q.coupling.bits();
    let tier = tier.0;

    // Actuation-inhibit and closed-loop never shed under default profile.
    let is_safety = c <= 1 || coupling >= Coupling::ClosesLoop as u8;

    // Shed bulk (C5+) on poor tiers unless high novelty.
    if !is_safety && c >= 5 && tier <= 2 && novelty < 2 {
        return PerHopBehaviour::shed();
    }
    if !is_safety && c >= 4 && tier == 0 && novelty == 0 {
        return PerHopBehaviour::shed();
    }

    let mut queue_band = c.min(7);
    // Poor link → demote non-safety queues.
    if !is_safety && tier < 3 {
        queue_band = (queue_band + (3 - tier)).min(7);
    }
    // High novelty → promote slightly.
    if novelty >= 5 {
        queue_band = queue_band.saturating_sub(1);
    }

    let reliability = if is_safety || c <= 2 {
        Reliability::Reliable
    } else if tier >= 5 {
        Reliability::Reliable
    } else {
        Reliability::BestEffort
    };

    let redundancy = if c == 0 {
        (2 + (tier / 3)).min(7)
    } else if is_safety {
        (tier / 4).min(3)
    } else {
        0
    };

    let aggregation = if is_safety || c <= 2 {
        Aggregation::Forbidden
    } else {
        Aggregation::Allowed
    };

    let downsample = if is_safety {
        0
    } else if tier <= 2 {
        (4 - tier).min(4)
    } else if c >= 5 {
        2
    } else {
        0
    };

    PerHopBehaviour {
        admit: Admit::Admit,
        reliability,
        redundancy,
        queue_band,
        aggregation,
        downsample,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn default_table_size() {
        let t = PolicyTable::physical_ai_default();
        assert_eq!(t.as_packed_slice().len(), LUT_ENTRIES);
    }

    #[test]
    fn c0_never_sheds_on_default() {
        let t = PolicyTable::physical_ai_default();
        for tier in 0..8u8 {
            let q = Qcd {
                criticality: Criticality::C0,
                validity: Validity::new(3),
                novelty: Novelty::new(0),
                role: Role::Keyframe,
                coupling: Coupling::ArmsActuator,
            };
            let phb = t.classify(q, LinkTier::new(tier));
            assert_eq!(phb.admit, Admit::Admit, "tier {tier}");
        }
    }
}
