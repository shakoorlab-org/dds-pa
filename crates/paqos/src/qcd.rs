//! 16-bit QoS Class Descriptor carried in-band with each sample.

#[cfg(feature = "std")]
use serde::{Deserialize, Serialize};

/// Topic criticality band. Static at topic registration.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Criticality {
    /// Actuation-inhibit / safety stop — highest priority.
    C0 = 0,
    /// Hard real-time control loop.
    C1 = 1,
    /// Soft real-time perception feeding control.
    C2 = 2,
    /// State estimation / localization.
    C3 = 3,
    /// Telemetry with freshness bounds.
    C4 = 4,
    /// Bulk / best-effort logs.
    C5 = 5,
    /// Control-plane / discovery.
    C6 = 6,
    /// Reserved / experimental.
    C7 = 7,
}

impl Criticality {
    /// Parse from 3-bit value.
    pub const fn from_bits(bits: u8) -> Option<Self> {
        match bits & 0x07 {
            0 => Some(Self::C0),
            1 => Some(Self::C1),
            2 => Some(Self::C2),
            3 => Some(Self::C3),
            4 => Some(Self::C4),
            5 => Some(Self::C5),
            6 => Some(Self::C6),
            7 => Some(Self::C7),
            _ => None,
        }
    }

    /// 3-bit encoding.
    pub const fn bits(self) -> u8 {
        self as u8
    }

    /// Human-readable Physical AI role of this band.
    pub const fn physical_ai_role(self) -> &'static str {
        match self {
            Self::C0 => "actuation-inhibit",
            Self::C1 => "closed-loop-control",
            Self::C2 => "perception-to-control",
            Self::C3 => "state-estimation",
            Self::C4 => "bounded-telemetry",
            Self::C5 => "bulk-logging",
            Self::C6 => "control-plane",
            Self::C7 => "reserved",
        }
    }
}

/// Validity window exponent: τ = 2^T milliseconds (1 ms … ~32 s).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub struct Validity(pub u8);

impl Validity {
    /// Construct, clamping to 4 bits.
    pub const fn new(t: u8) -> Self {
        Self(t & 0x0f)
    }

    /// Validity window in milliseconds: 2^T.
    pub const fn tau_ms(self) -> u32 {
        1u32 << self.0
    }
}

/// Novelty bin — multi-level ordinal over Δ against last transmitted sample.
/// (OPC UA deadband is binary; here it is one of five classification inputs.)
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub struct Novelty(pub u8);

impl Novelty {
    /// Construct, clamping to 3 bits (0 = identical … 7 = max novelty).
    pub const fn new(n: u8) -> Self {
        Self(n & 0x07)
    }

    /// Bin a relative delta into novelty levels.
    ///
    /// Thresholds are geometric: level k when |Δ|/scale ≥ 2^(k-1) for k≥1.
    #[cfg(feature = "std")]
    pub fn from_relative_delta(abs_delta: f64, scale: f64) -> Self {
        if !abs_delta.is_finite() || scale <= 0.0 || abs_delta < scale * 0.5 {
            return Self(0);
        }
        let ratio = abs_delta / scale;
        let level = ratio.log2().floor() as i32 + 1;
        Self::new(level.clamp(0, 7) as u8)
    }
}

/// Sample role within an instance stream.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Role {
    /// Full keyframe / absolute state.
    Keyframe = 0,
    /// Delta from previous keyframe.
    Delta = 1,
    /// Periodic refresh / heartbeat.
    Refresh = 2,
    /// Stream termination / final value.
    Terminal = 3,
}

impl Role {
    /// Parse from 2-bit value.
    pub const fn from_bits(bits: u8) -> Option<Self> {
        match bits & 0x03 {
            0 => Some(Self::Keyframe),
            1 => Some(Self::Delta),
            2 => Some(Self::Refresh),
            3 => Some(Self::Terminal),
            _ => None,
        }
    }

    /// 2-bit encoding.
    pub const fn bits(self) -> u8 {
        self as u8
    }
}

/// Coupling of this topic into the Physical AI control graph.
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
#[repr(u8)]
pub enum Coupling {
    /// Standalone observation — no actuator coupling.
    Standalone = 0,
    /// Feeds a controller but does not close the loop alone.
    FeedsControl = 1,
    /// Closes a feedback loop.
    ClosesLoop = 2,
    /// Directly arms or enables an actuator.
    ArmsActuator = 3,
}

impl Coupling {
    /// Parse from 2-bit value.
    pub const fn from_bits(bits: u8) -> Option<Self> {
        match bits & 0x03 {
            0 => Some(Self::Standalone),
            1 => Some(Self::FeedsControl),
            2 => Some(Self::ClosesLoop),
            3 => Some(Self::ArmsActuator),
            _ => None,
        }
    }

    /// 2-bit encoding.
    pub const fn bits(self) -> u8 {
        self as u8
    }
}

/// Packed 16-bit QoS Class Descriptor.
///
/// Bit layout (MSB → LSB):
/// ```text
/// C(3) | T(4) | N(3) | R(2) | K(2)
/// ```
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub struct Qcd {
    /// Criticality band.
    pub criticality: Criticality,
    /// Validity exponent.
    pub validity: Validity,
    /// Novelty bin.
    pub novelty: Novelty,
    /// Sample role.
    pub role: Role,
    /// Control-graph coupling.
    pub coupling: Coupling,
}

impl Qcd {
    /// Pack into u16.
    pub const fn pack(self) -> u16 {
        ((self.criticality.bits() as u16) << 13)
            | ((self.validity.0 as u16) << 9)
            | ((self.novelty.0 as u16) << 6)
            | ((self.role.bits() as u16) << 4)
            | (self.coupling.bits() as u16)
    }

    /// Unpack from u16. Returns `None` only if reserved bits are invalid
    /// (currently never — all bit patterns are defined).
    pub const fn unpack(raw: u16) -> Option<Self> {
        let c = Criticality::from_bits(((raw >> 13) & 0x07) as u8);
        let r = Role::from_bits(((raw >> 4) & 0x03) as u8);
        let k = Coupling::from_bits((raw & 0x03) as u8);
        match (c, r, k) {
            (Some(criticality), Some(role), Some(coupling)) => Some(Self {
                criticality,
                validity: Validity::new(((raw >> 9) & 0x0f) as u8),
                novelty: Novelty::new(((raw >> 6) & 0x07) as u8),
                role,
                coupling,
            }),
            _ => None,
        }
    }

    /// Semantic index into the 4096-entry axis (excludes tier).
    /// Uses C|T|N|K — role is carried for audit/context but does not select PHB
    /// in v1 (matches plan: `PHB = T[ C | T | N | K ][ tier ]`).
    pub const fn semantic_index(self) -> usize {
        ((self.criticality.bits() as usize) << 9)
            | ((self.validity.0 as usize) << 5)
            | ((self.novelty.0 as usize) << 2)
            | (self.coupling.bits() as usize)
    }

    /// Criticality band used for Merkle region matching.
    pub const fn band(self) -> u8 {
        self.criticality.bits()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pack_unpack_roundtrip() {
        let q = Qcd {
            criticality: Criticality::C1,
            validity: Validity::new(5),
            novelty: Novelty::new(3),
            role: Role::Delta,
            coupling: Coupling::ClosesLoop,
        };
        assert_eq!(Qcd::unpack(q.pack()), Some(q));
    }

    #[test]
    fn semantic_index_in_range() {
        for c in 0..8u8 {
            for t in 0..16u8 {
                for n in 0..8u8 {
                    for k in 0..4u8 {
                        let q = Qcd {
                            criticality: Criticality::from_bits(c).unwrap(),
                            validity: Validity::new(t),
                            novelty: Novelty::new(n),
                            role: Role::Keyframe,
                            coupling: Coupling::from_bits(k).unwrap(),
                        };
                        assert!(q.semantic_index() < 4096);
                    }
                }
            }
        }
    }

    #[test]
    #[cfg(feature = "std")]
    fn novelty_from_delta() {
        assert_eq!(Novelty::from_relative_delta(0.0, 1.0).0, 0);
        assert_eq!(Novelty::from_relative_delta(1.0, 1.0).0, 1);
        assert_eq!(Novelty::from_relative_delta(8.0, 1.0).0, 4);
    }
}
