//! # paqos — Policy-Auditable QoS for Physical AI
//!
//! Shared, versioned, Merkle-digestible classification tables that turn
//! pub/sub matching into *agreement* and every per-sample decision into an
//! *auditable* check against that agreement.
//!
//! ## Physical AI motivation
//!
//! Embodied systems (rovers, manipulators, industrial cells) cannot tolerate
//! silent QoS contract failure: a topic that never appears, or packets dropped
//! before the transport layer with no notification, is worse than explicit
//! degradation. This crate implements the classification function as a
//! first-class shared artifact — offline-verifiable, runtime-auditable.

//!
//! ## Features
//!
//! `std` (default) builds the whole crate. With `default-features = false` the
//! crate is `no_std` and exposes only the classification core: [`qcd`],
//! [`tier`], [`phb`] and [`lut`] (index computation, raw and dictionary-coded
//! lookup over borrowed tables, and the audit decision). [`table::PolicyTable`]
//! and [`audit::Auditor`] call the same [`lut`] functions, so a firmware built
//! on the core runs the same classification code as the host.

#![cfg_attr(not(feature = "std"), no_std)]
#![cfg_attr(not(test), deny(clippy::unwrap_used))]
#![deny(missing_docs)]

#[cfg(feature = "std")]
pub mod audit;
#[cfg(feature = "std")]
pub mod digest;
pub mod lut;
pub mod phb;
#[cfg(feature = "std")]
pub mod properties;
pub mod qcd;
#[cfg(feature = "std")]
pub mod table;
pub mod tier;
#[cfg(feature = "std")]
pub mod wire;

#[cfg(feature = "std")]
pub use audit::{AuditOutcome, Auditor};
#[cfg(feature = "std")]
pub use digest::{MerkleDigest, RegionRoots};
pub use phb::PerHopBehaviour;
pub use qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
#[cfg(feature = "std")]
pub use table::{PolicyTable, TableError};
pub use tier::LinkTier;
#[cfg(feature = "std")]
pub use wire::{
    AuditFail, Pdigest, QcdSubmessage, SlaBreach, SUBMSG_AUDIT_FAIL, SUBMSG_PDIGEST, SUBMSG_QCD,
    SUBMSG_SLA_BREACH,
};

/// Crate version string (also used as policy format major compatibility hint).
pub const VERSION: &str = env!("CARGO_PKG_VERSION");

/// Number of criticality bands (C0‥C7 → 8 Merkle regions).
pub const NUM_BANDS: usize = 8;

/// Number of link tiers used as the second LUT axis.
pub const NUM_TIERS: usize = 8;

/// Semantic QCD combinations excluding tier: 8×16×8×4 = 4096.
pub const SEMANTIC_ENTRIES: usize = 4096;

/// Full LUT size: semantic × tiers = 32768.
pub const LUT_ENTRIES: usize = SEMANTIC_ENTRIES * NUM_TIERS;
