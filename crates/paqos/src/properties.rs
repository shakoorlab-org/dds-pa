//! Offline property checks P1–P7 over the full LUT (CI build gate).

use crate::phb::{Admit, Aggregation, PerHopBehaviour};
use crate::qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
use crate::table::{PolicyTable, TableError};
use crate::tier::LinkTier;
use crate::LUT_ENTRIES;
use serde::{Deserialize, Serialize};

/// Result of discharging formal/table properties.
#[derive(Clone, Debug, Default, Serialize, Deserialize)]
pub struct PropertyReport {
    /// P1 purity — deterministic classify.
    pub p1_purity: bool,
    /// P2 bounded cost — structural (O(1) LUT); always true for this design.
    pub p2_bounded_cost: bool,
    /// P3 monotonicity in criticality.
    pub p3_monotonicity: bool,
    /// P4 non-starvation per band.
    pub p4_non_starvation: bool,
    /// P5 deadline soundness — structural check on validity usage.
    pub p5_deadline_soundness: bool,
    /// P6 audit completeness — all inputs carried.
    pub p6_audit_completeness: bool,
    /// P7 safety floor — every safety-relevant entry is admitted and is
    /// neither aggregated nor downsampled.
    #[serde(default)]
    pub p7_safety_floor: bool,
    /// Counterexample description if any property failed.
    pub counterexample: Option<String>,
    /// Entries scanned.
    pub entries_checked: usize,
}

impl PropertyReport {
    /// All properties discharged.
    pub fn all_pass(&self) -> bool {
        self.p1_purity
            && self.p2_bounded_cost
            && self.p3_monotonicity
            && self.p4_non_starvation
            && self.p5_deadline_soundness
            && self.p6_audit_completeness
            && self.p7_safety_floor
    }
}

/// Strength order used by P3.
///
/// `a` is at least as strong as `b` when `b` sheds, or when both admit and `a`
/// is no weaker than `b` in every field: reliability, redundancy, queue band
/// (a lower number is stronger), aggregation (forbidden is stronger), and
/// downsampling (a smaller exponent is stronger). The order is partial: two
/// behaviours that each win on one field are incomparable.
pub fn at_least_as_strong(a: PerHopBehaviour, b: PerHopBehaviour) -> bool {
    if b.admit == Admit::Shed {
        return true;
    }
    if a.admit == Admit::Shed {
        return false;
    }
    a.reliability >= b.reliability
        && a.redundancy >= b.redundancy
        && a.queue_band <= b.queue_band
        && (a.aggregation == Aggregation::Forbidden || b.aggregation == Aggregation::Allowed)
        && a.downsample <= b.downsample
}

/// A descriptor is safety-relevant when its criticality is C0 or C1, or when
/// its coupling closes a control loop or arms an actuator.
pub fn is_safety_relevant(criticality: u8, coupling: u8) -> bool {
    criticality <= 1 || coupling >= Coupling::ClosesLoop as u8
}

/// Exhaustively check P1–P7 over the table (≤ 32768 entries).
pub fn verify_table(table: &PolicyTable) -> PropertyReport {
    let mut report = PropertyReport {
        p1_purity: true,
        p2_bounded_cost: true, // LUT index arithmetic only
        p3_monotonicity: true,
        p4_non_starvation: true,
        p5_deadline_soundness: true,
        p6_audit_completeness: true, // QCD+tier suffice by construction
        p7_safety_floor: true,
        counterexample: None,
        entries_checked: LUT_ENTRIES,
    };

    // P1: classify twice → identical
    for c in 0..8u8 {
        for t in 0..16u8 {
            for n in 0..8u8 {
                for k in 0..4u8 {
                    let q = qcd(c, t, n, k);
                    for tier in 0..8u8 {
                        let a = table.classify(q, LinkTier::new(tier));
                        let b = table.classify(q, LinkTier::new(tier));
                        if a != b {
                            report.p1_purity = false;
                            report.counterexample =
                                Some(format!("P1 at c={c} t={t} n={n} k={k} tier={tier}"));
                            return report;
                        }
                    }
                }
            }
        }
    }

    // P3: a more critical band never receives a weaker PHB than a less
    // critical one, holding T, N, K and tier fixed. "Weaker" is the partial
    // order of `at_least_as_strong`; an incomparable pair fails the check.
    for t in 0..16u8 {
        for n in 0..8u8 {
            for k in 0..4u8 {
                for tier in 0..8u8 {
                    let mut prev: Option<PerHopBehaviour> = None;
                    // C0 is most critical: walk C0..C7, and each band must be
                    // at least as strong as the next one.
                    for c in 0..8u8 {
                        let phb = table.classify(qcd(c, t, n, k), LinkTier::new(tier));
                        if let Some(p) = prev {
                            if !at_least_as_strong(p, phb) {
                                report.p3_monotonicity = false;
                                report.counterexample = Some(format!(
                                    "P3 at t={t} n={n} k={k} tier={tier}: C{} is not at least as strong as C{}",
                                    c - 1,
                                    c
                                ));
                                return report;
                            }
                        }
                        prev = Some(phb);
                    }
                }
            }
        }
    }

    // P4: every band has at least one admitting entry.
    for band in 0..8u8 {
        let mut any = false;
        for t in 0..16u8 {
            for n in 0..8u8 {
                for k in 0..4u8 {
                    for tier in 0..8u8 {
                        let phb = table.classify(qcd(band, t, n, k), LinkTier::new(tier));
                        if phb.admit == Admit::Admit {
                            any = true;
                            break;
                        }
                    }
                    if any {
                        break;
                    }
                }
                if any {
                    break;
                }
            }
            if any {
                break;
            }
        }
        if !any {
            report.p4_non_starvation = false;
            report.counterexample = Some(format!("P4 starvation band {band}"));
            return report;
        }
    }

    // P5: for samples past validity, default profile should shed non-safety or
    // mark downsample — we check a structural contract: validity field is
    // part of the QCD and classify is pure in it (already covered). Stronger
    // deadline enforcement is writer-side: refuse TX if now > source_ts + τ.
    // Here we verify τ encoding is monotonic in T.
    for t in 0..15u8 {
        if Validity::new(t).tau_ms() >= Validity::new(t + 1).tau_ms() {
            report.p5_deadline_soundness = false;
            report.counterexample = Some(format!("P5 tau not monotonic at T={t}"));
            return report;
        }
    }

    // P7: every safety-relevant entry is admitted, and is neither aggregated
    // nor downsampled, at every tier. Reliability is left to the policy, since
    // a periodic control stream can prefer its newest sample to a retransmitted
    // old one.
    for c in 0..8u8 {
        for t in 0..16u8 {
            for n in 0..8u8 {
                for k in 0..4u8 {
                    if !is_safety_relevant(c, k) {
                        continue;
                    }
                    for tier in 0..8u8 {
                        let phb = table.classify(qcd(c, t, n, k), LinkTier::new(tier));
                        if phb.admit != Admit::Admit
                            || phb.aggregation != Aggregation::Forbidden
                            || phb.downsample != 0
                        {
                            report.p7_safety_floor = false;
                            report.counterexample = Some(format!(
                                "P7 at c={c} t={t} n={n} k={k} tier={tier}: safety-relevant entry is shed, aggregated or downsampled"
                            ));
                            return report;
                        }
                    }
                }
            }
        }
    }

    report
}

/// Lint a table; Err if it fails any of P1–P7.
pub fn lint_for_signing(table: &PolicyTable) -> Result<(), TableError> {
    let report = verify_table(table);
    if !report.p3_monotonicity {
        return Err(TableError::Monotonicity {
            semantic: 0,
            tier: 0,
        });
    }
    if !report.p4_non_starvation {
        return Err(TableError::Starvation { band: 0 });
    }
    if !report.all_pass() {
        return Err(TableError::Format(
            report
                .counterexample
                .unwrap_or_else(|| "property check failed".into()),
        ));
    }
    Ok(())
}

fn qcd(c: u8, t: u8, n: u8, k: u8) -> Qcd {
    Qcd {
        criticality: Criticality::from_bits(c).expect("c"),
        validity: Validity::new(t),
        novelty: Novelty::new(n),
        role: Role::Keyframe,
        coupling: Coupling::from_bits(k).expect("k"),
    }
}

/// Writer-side deadline gate (P5 runtime half).
pub fn within_validity(source_ts_ms: u64, now_ms: u64, validity: Validity) -> bool {
    now_ms.saturating_sub(source_ts_ms) <= validity.tau_ms() as u64
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::NUM_TIERS;

    #[test]
    fn default_table_discharges_properties() {
        let table = PolicyTable::physical_ai_default();
        let report = verify_table(&table);
        assert!(report.p1_purity, "{:?}", report.counterexample);
        assert!(report.p2_bounded_cost);
        assert!(report.p4_non_starvation, "{:?}", report.counterexample);
        assert!(report.p5_deadline_soundness, "{:?}", report.counterexample);
        assert!(report.p6_audit_completeness);
        assert!(report.p3_monotonicity, "{:?}", report.counterexample);
        assert!(report.p7_safety_floor, "{:?}", report.counterexample);
        assert!(lint_for_signing(&table).is_ok());
    }

    fn uniform_table(phb: PerHopBehaviour) -> PolicyTable {
        PolicyTable::from_packed("uniform", "0.0.0", vec![phb.pack(); LUT_ENTRIES]).expect("table")
    }

    /// A table that admits everything at the weakest treatment satisfies P1 to
    /// P6 and must still be refused, because it downsamples safety traffic.
    #[test]
    fn weakest_admit_everywhere_fails_safety_floor() {
        let table = uniform_table(PerHopBehaviour::weakest_admit());
        let report = verify_table(&table);
        assert!(report.p1_purity && report.p3_monotonicity && report.p4_non_starvation);
        assert!(!report.p7_safety_floor);
        assert!(lint_for_signing(&table).is_err());
    }

    /// More redundancy with a worse queue band is incomparable, not equal, so
    /// a less critical band that makes that trade fails P3.
    #[test]
    fn incomparable_bands_fail_monotonicity() {
        let strong = PerHopBehaviour {
            admit: Admit::Admit,
            reliability: crate::phb::Reliability::Reliable,
            redundancy: 0,
            queue_band: 0,
            aggregation: Aggregation::Forbidden,
            downsample: 0,
        };
        let traded = PerHopBehaviour {
            redundancy: 1,
            queue_band: 1,
            ..strong
        };
        assert_eq!(strong.strength_score(), traded.strength_score());
        assert!(!at_least_as_strong(strong, traded));
        assert!(!at_least_as_strong(traded, strong));
        let mut entries = vec![strong.pack(); LUT_ENTRIES];
        let per_band = LUT_ENTRIES / 8;
        for e in &mut entries[per_band..] {
            *e = traded.pack();
        }
        let table = PolicyTable::from_packed("traded", "0.0.0", entries).expect("table");
        let report = verify_table(&table);
        assert!(!report.p3_monotonicity);
    }

    /// The version-1 reference policy does not consult the validity field: its
    /// 16 validity slices are identical. The paper states this fact.
    #[test]
    fn default_table_ignores_validity() {
        let table = PolicyTable::physical_ai_default();
        for c in 0..8u8 {
            for n in 0..8u8 {
                for k in 0..4u8 {
                    for tier in 0..8u8 {
                        let first = table.classify_packed(qcd(c, 0, n, k), LinkTier::new(tier));
                        for t in 1..16u8 {
                            assert_eq!(first, table.classify_packed(qcd(c, t, n, k), LinkTier::new(tier)));
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn validity_gate() {
        let v = Validity::new(3); // 8 ms
        assert!(within_validity(1000, 1005, v));
        assert!(!within_validity(1000, 1010, v));
    }

    #[test]
    fn num_tiers_constant() {
        assert_eq!(NUM_TIERS, 8);
    }
}
