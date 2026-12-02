//! Per-hop behaviour (PHB) — packed output of the classification function.

#[cfg(feature = "std")]
use serde::{Deserialize, Serialize};

/// Admission decision.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Admit {
    /// Drop / shed this sample.
    Shed = 0,
    /// Admit for transmission.
    Admit = 1,
}

/// Reliability mode applied on the wire.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Reliability {
    /// Best effort.
    BestEffort = 0,
    /// Reliable (retransmit).
    Reliable = 1,
}

/// Whether aggregation / batching is permitted.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Aggregation {
    /// Must not aggregate (control samples).
    Forbidden = 0,
    /// Aggregation allowed.
    Allowed = 1,
}

/// Packed per-hop behaviour — 16 bits.
///
/// ```text
/// admit(1) | reliability(1) | redundancy(3) | queue_band(3)
/// | aggregation(1) | downsample(4) | reserved(3)
/// ```
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub struct PerHopBehaviour {
    /// Admit or shed.
    pub admit: Admit,
    /// Reliability mode.
    pub reliability: Reliability,
    /// Redundancy factor 0–7 (number of extra copies / paths).
    pub redundancy: u8,
    /// Queue band 0–7 (0 = highest).
    pub queue_band: u8,
    /// Aggregation permission.
    pub aggregation: Aggregation,
    /// Downsample factor: keep 1 of 2^d samples (0 = keep all).
    pub downsample: u8,
}

impl PerHopBehaviour {
    /// Strongest PHB (admit, reliable, max redundancy, highest queue).
    pub const fn strongest() -> Self {
        Self {
            admit: Admit::Admit,
            reliability: Reliability::Reliable,
            redundancy: 7,
            queue_band: 0,
            aggregation: Aggregation::Forbidden,
            downsample: 0,
        }
    }

    /// Weakest non-shed PHB.
    pub const fn weakest_admit() -> Self {
        Self {
            admit: Admit::Admit,
            reliability: Reliability::BestEffort,
            redundancy: 0,
            queue_band: 7,
            aggregation: Aggregation::Allowed,
            downsample: 15,
        }
    }

    /// Explicit shed.
    pub const fn shed() -> Self {
        Self {
            admit: Admit::Shed,
            reliability: Reliability::BestEffort,
            redundancy: 0,
            queue_band: 7,
            aggregation: Aggregation::Allowed,
            downsample: 15,
        }
    }

    /// Pack to u16.
    pub const fn pack(self) -> u16 {
        ((self.admit as u16) << 15)
            | ((self.reliability as u16) << 14)
            | (((self.redundancy & 0x07) as u16) << 11)
            | (((self.queue_band & 0x07) as u16) << 8)
            | ((self.aggregation as u16) << 7)
            | (((self.downsample & 0x0f) as u16) << 3)
    }

    /// Unpack from u16.
    pub const fn unpack(raw: u16) -> Self {
        let admit = if (raw >> 15) & 1 == 1 {
            Admit::Admit
        } else {
            Admit::Shed
        };
        let reliability = if (raw >> 14) & 1 == 1 {
            Reliability::Reliable
        } else {
            Reliability::BestEffort
        };
        let aggregation = if (raw >> 7) & 1 == 1 {
            Aggregation::Allowed
        } else {
            Aggregation::Forbidden
        };
        Self {
            admit,
            reliability,
            redundancy: ((raw >> 11) & 0x07) as u8,
            queue_band: ((raw >> 8) & 0x07) as u8,
            aggregation,
            downsample: ((raw >> 3) & 0x0f) as u8,
        }
    }

    /// Partial order for monotonicity: `self` is *at least as strong as* `other`.
    ///
    /// Strength: admit > shed; reliable > BE; higher redundancy; lower queue_band;
    /// forbidden aggregation > allowed; lower downsample.
    pub const fn dominates(self, other: Self) -> bool {
        if (self.admit as u8) < (other.admit as u8) {
            return false;
        }
        if self.admit as u8 == 0 && other.admit as u8 == 0 {
            return true; // both shed — equal
        }
        if (self.reliability as u8) < (other.reliability as u8) {
            return false;
        }
        if self.redundancy < other.redundancy {
            return false;
        }
        if self.queue_band > other.queue_band {
            return false;
        }
        if (self.aggregation as u8) > (other.aggregation as u8) {
            return false;
        }
        if self.downsample > other.downsample {
            return false;
        }
        true
    }

    /// Strength score for sorting / metrics (higher = stronger).
    pub fn strength_score(self) -> i32 {
        if self.admit == Admit::Shed {
            return -1;
        }
        let mut s = 1000;
        s += (self.reliability as i32) * 100;
        s += self.redundancy as i32 * 10;
        s += (7 - self.queue_band as i32) * 10;
        s += if self.aggregation == Aggregation::Forbidden {
            5
        } else {
            0
        };
        s -= self.downsample as i32;
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_roundtrip() {
        let p = PerHopBehaviour::strongest();
        assert_eq!(PerHopBehaviour::unpack(p.pack()), p);
    }

    #[test]
    fn strongest_dominates_weakest() {
        assert!(PerHopBehaviour::strongest().dominates(PerHopBehaviour::weakest_admit()));
        assert!(!PerHopBehaviour::weakest_admit().dominates(PerHopBehaviour::strongest()));
    }
}
