//! Runtime audit — receiver recomputes PHB from carried inputs (P-AUDIT).

use crate::digest::MerkleDigest;
use crate::phb::PerHopBehaviour;
use crate::qcd::Qcd;
use crate::table::PolicyTable;
use crate::tier::LinkTier;
use serde::{Deserialize, Serialize};

/// Result of auditing one sample (defined in the `no_std` core, [`crate::lut`]).
pub use crate::lut::AuditOutcome;

/// Receiver-side auditor holding a local table copy and peer digest.
#[derive(Clone, Debug)]
pub struct Auditor {
    table: PolicyTable,
    local_digest: MerkleDigest,
    peer_digest: Option<MerkleDigest>,
}

impl Auditor {
    /// Create auditor for a local policy.
    pub fn new(table: PolicyTable) -> Self {
        let local_digest = MerkleDigest::from_table(&table);
        Self {
            table,
            local_digest,
            peer_digest: None,
        }
    }

    /// Local digest advertised via `PDIGEST`.
    pub fn local_digest(&self) -> &MerkleDigest {
        &self.local_digest
    }

    /// Record peer's advertised digest.
    pub fn set_peer_digest(&mut self, digest: MerkleDigest) {
        self.peer_digest = Some(digest);
    }

    /// Whether local and peer agree on band `c`.
    pub fn band_agreed(&self, band: u8) -> bool {
        match &self.peer_digest {
            Some(peer) => self.local_digest.matches_band(peer, band),
            None => false,
        }
    }

    /// P-AUDIT: recompute `T[QCD][tier]` and compare to writer-applied PHB.
    ///
    /// The writer transmits QCD + tier used; the receiver verifies the applied
    /// behaviour against its own table copy.
    pub fn audit_sample(
        &self,
        qcd: Qcd,
        tier_used: LinkTier,
        applied_phb: PerHopBehaviour,
    ) -> AuditOutcome {
        let band = qcd.band();
        crate::lut::audit_outcome(
            band,
            self.band_agreed(band),
            || Some(self.table.classify(qcd, tier_used)),
            applied_phb,
        )
    }

    /// Classify as the writer would (for test harness / sim).
    pub fn classify(&self, qcd: Qcd, tier: LinkTier) -> PerHopBehaviour {
        self.table.classify(qcd, tier)
    }
}

/// Aggregate audit metrics for experiment E1 / paper tables.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct AuditStats {
    /// Samples audited.
    pub total: u64,
    /// Audit passes.
    pub passes: u64,
    /// Classification mismatches detected.
    pub fails: u64,
    /// Band-mismatch rejects.
    pub band_mismatches: u64,
}

impl AuditStats {
    /// Record one outcome.
    pub fn record(&mut self, outcome: AuditOutcome) {
        self.total += 1;
        match outcome {
            AuditOutcome::Pass => self.passes += 1,
            AuditOutcome::Fail { .. } => self.fails += 1,
            AuditOutcome::BandMismatch { .. } => self.band_mismatches += 1,
        }
    }

    /// Detection rate among samples that were table-inconsistent injections.
    pub fn detection_rate(&self, injected_faults: u64) -> f64 {
        if injected_faults == 0 {
            return 1.0;
        }
        self.fails as f64 / injected_faults as f64
    }

    /// False positive rate among correct writers: fails / (passes+fails) when no injection.
    pub fn false_positive_rate(&self) -> f64 {
        let decisions = self.passes + self.fails;
        if decisions == 0 {
            return 0.0;
        }
        self.fails as f64 / decisions as f64
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::phb::PerHopBehaviour;
    use crate::qcd::{Coupling, Criticality, Novelty, Role, Validity};
    use crate::table::PolicyTable;

    fn sample_qcd() -> Qcd {
        Qcd {
            criticality: Criticality::C1,
            validity: Validity::new(4),
            novelty: Novelty::new(2),
            role: Role::Keyframe,
            coupling: Coupling::ClosesLoop,
        }
    }

    #[test]
    fn honest_writer_passes() {
        let table = PolicyTable::physical_ai_default();
        let mut auditor = Auditor::new(table.clone());
        auditor.set_peer_digest(MerkleDigest::from_table(&table));
        let q = sample_qcd();
        let tier = LinkTier::new(5);
        let phb = table.classify(q, tier);
        assert_eq!(auditor.audit_sample(q, tier, phb), AuditOutcome::Pass);
    }

    #[test]
    fn misclassifying_writer_fails() {
        let table = PolicyTable::physical_ai_default();
        let mut auditor = Auditor::new(table.clone());
        auditor.set_peer_digest(MerkleDigest::from_table(&table));
        let q = sample_qcd();
        let tier = LinkTier::new(5);
        let wrong = PerHopBehaviour::shed();
        assert!(matches!(
            auditor.audit_sample(q, tier, wrong),
            AuditOutcome::Fail { .. }
        ));
    }
}
