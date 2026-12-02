//! `no_std` classification core: LUT indexing, lookup over borrowed tables
//! (raw `u16` and dictionary-coded), and the receiver audit decision.
//!
//! [`crate::table::PolicyTable::classify_packed`] and
//! [`crate::audit::Auditor::audit_sample`] are built on [`lut_index`] and
//! [`audit_outcome`], so a microcontroller that links only this module runs
//! the same classification code as the host.
//!
//! ## Dictionary coding
//!
//! A coded segment covers the contiguous criticality bands
//! `first_band .. first_band + num_bands` (bands are contiguous in the LUT
//! because the band occupies the top bits of the semantic index). It stores
//! the sorted distinct codewords of the segment (the codebook, `u16` each) and
//! one fixed-width index per entry, `BITS = max(1, ceil(log2(codebook_len)))`,
//! packed least-significant-bit first into a byte stream (entry `i` occupies
//! stream bits `i * BITS .. (i + 1) * BITS`). The coded size is therefore
//! `2 * codebook_len + ceil(entries * BITS / 8)` bytes, the definition used by
//! `eval/experiments/run_analysis.py` (`dictionary_code`).

use crate::phb::PerHopBehaviour;
use crate::qcd::Qcd;
use crate::tier::LinkTier;
use crate::{NUM_BANDS, NUM_TIERS, SEMANTIC_ENTRIES};

#[cfg(feature = "std")]
use serde::{Deserialize, Serialize};

/// Semantic rows per criticality band (4096 / 8 = 512).
pub const ROWS_PER_BAND: usize = SEMANTIC_ENTRIES / NUM_BANDS;

/// LUT entries per criticality band (512 rows x 8 tiers = 4096).
pub const BAND_ENTRIES: usize = ROWS_PER_BAND * NUM_TIERS;

/// Flat LUT index: `semantic_index * NUM_TIERS + tier`.
#[inline(always)]
pub const fn lut_index(qcd: Qcd, tier: LinkTier) -> usize {
    qcd.semantic_index() * NUM_TIERS + (tier.0 as usize)
}

/// Raw lookup over a borrowed flat LUT (`entries[lut_index(qcd, tier)]`).
///
/// Same indexing and bounds behaviour as
/// [`crate::table::PolicyTable::classify_packed`].
#[inline(always)]
pub fn lookup_raw(entries: &[u16], qcd: Qcd, tier: LinkTier) -> u16 {
    entries[lut_index(qcd, tier)]
}

/// Dictionary-coded LUT segment over borrowed storage.
///
/// `BITS` is the fixed index width (1 to 16). See the module documentation
/// for the layout.
#[derive(Clone, Copy, Debug)]
pub struct CodedTable<'a, const BITS: u32> {
    codebook: &'a [u16],
    indices: &'a [u8],
    first_band: u8,
    num_bands: u8,
}

impl<'a, const BITS: u32> CodedTable<'a, BITS> {
    const MASK: u32 = (1u32 << BITS) - 1;

    /// Wrap a codebook and packed index stream covering bands
    /// `first_band .. first_band + num_bands`.
    ///
    /// Panics (at compile time when used in a `const` or `static`) if `BITS`
    /// is outside 1..=16, the band range is empty or exceeds the LUT, the
    /// codebook does not fit `BITS`, or the index stream length is not
    /// `ceil(num_bands * BAND_ENTRIES * BITS / 8)`.
    pub const fn new(codebook: &'a [u16], indices: &'a [u8], first_band: u8, num_bands: u8) -> Self {
        assert!(BITS >= 1 && BITS <= 16, "index width must be 1..=16 bits");
        assert!(num_bands >= 1, "empty band range");
        assert!(
            (first_band as usize) + (num_bands as usize) <= NUM_BANDS,
            "band range exceeds the LUT"
        );
        assert!(
            !codebook.is_empty() && codebook.len() <= (1usize << BITS),
            "codebook does not fit the index width"
        );
        let entries = (num_bands as usize) * BAND_ENTRIES;
        assert!(
            indices.len() == (entries * (BITS as usize)).div_ceil(8),
            "index stream length does not match the segment"
        );
        Self {
            codebook,
            indices,
            first_band,
            num_bands,
        }
    }

    /// First criticality band covered.
    pub const fn first_band(&self) -> u8 {
        self.first_band
    }

    /// Number of contiguous bands covered.
    pub const fn num_bands(&self) -> u8 {
        self.num_bands
    }

    /// Codebook (sorted distinct packed PHB codewords).
    pub const fn codebook(&self) -> &'a [u16] {
        self.codebook
    }

    /// Packed index stream.
    pub const fn indices(&self) -> &'a [u8] {
        self.indices
    }

    /// Coded size in bytes: codebook plus index stream.
    pub const fn coded_bytes(&self) -> usize {
        self.codebook.len() * 2 + self.indices.len()
    }

    /// Whether this segment holds band `band`.
    #[inline(always)]
    pub const fn holds_band(&self, band: u8) -> bool {
        band >= self.first_band && band - self.first_band < self.num_bands
    }

    /// Codebook index stored for segment-local entry `i`.
    #[inline(always)]
    fn code_at(&self, i: usize) -> Option<usize> {
        if 8 % BITS == 0 {
            // 1, 2, 4, 8: an index never straddles a byte.
            let bit = i * BITS as usize;
            let byte = *self.indices.get(bit >> 3)? as u32;
            Some(((byte >> (bit & 7)) & Self::MASK) as usize)
        } else if 24 % BITS == 0 {
            // 3, 6, 12: 24 / BITS indices per aligned 3-byte group.
            let per = (24 / BITS) as usize;
            let base = (i / per) * 3;
            let g = self.indices.get(base..base + 3)?;
            let w = (g[0] as u32) | ((g[1] as u32) << 8) | ((g[2] as u32) << 16);
            Some(((w >> ((i % per) as u32 * BITS)) & Self::MASK) as usize)
        } else {
            // Other widths: gather the one to three bytes the index spans.
            let bit = i * BITS as usize;
            let byte = bit >> 3;
            let shift = (bit & 7) as u32;
            let mut w = *self.indices.get(byte)? as u32;
            if shift + BITS > 8 {
                w |= (*self.indices.get(byte + 1)? as u32) << 8;
            }
            if shift + BITS > 16 {
                w |= (*self.indices.get(byte + 2)? as u32) << 16;
            }
            Some(((w >> shift) & Self::MASK) as usize)
        }
    }

    /// Packed PHB for `(qcd, tier)`, or `None` if the band is not held (or
    /// the stored index is outside the codebook).
    ///
    /// For held bands this equals `lookup_raw` over the uncoded table.
    #[inline(always)]
    pub fn lookup(&self, qcd: Qcd, tier: LinkTier) -> Option<u16> {
        if !self.holds_band(qcd.band()) {
            return None;
        }
        let i = lut_index(qcd, tier) - (self.first_band as usize) * BAND_ENTRIES;
        let code = self.code_at(i)?;
        self.codebook.get(code).copied()
    }

    /// Receiver audit (P-AUDIT) against this coded segment.
    ///
    /// `agreed_bands` bit `b` is set when the local and peer digests agree on
    /// band `b` (the `Auditor::band_agreed` predicate, evaluated when the peer
    /// digest arrives). A band this segment does not hold cannot be audited
    /// and yields [`AuditOutcome::BandMismatch`].
    #[inline(always)]
    pub fn audit_sample(
        &self,
        agreed_bands: u8,
        qcd: Qcd,
        tier_used: LinkTier,
        applied_phb: PerHopBehaviour,
    ) -> AuditOutcome {
        let band = qcd.band();
        let agreed = (agreed_bands >> (band & 7)) & 1 == 1;
        audit_outcome(
            band,
            agreed,
            || self.lookup(qcd, tier_used).map(PerHopBehaviour::unpack),
            applied_phb,
        )
    }
}

/// Result of auditing one sample.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub enum AuditOutcome {
    /// Band digests disagree: the sample should not have been matched.
    BandMismatch {
        /// Criticality band.
        band: u8,
    },
    /// Writer PHB matches recomputation from shared table.
    Pass,
    /// Writer applied a PHB inconsistent with the shared table.
    Fail {
        /// Expected packed PHB.
        expected: u16,
        /// Observed packed PHB (from writer behaviour / claim).
        observed: u16,
    },
}

/// Audit decision shared by the host [`crate::audit::Auditor`] and the coded
/// core: band agreement first, then recompute `expected` and compare it with
/// the carried PHB. `expected` returning `None` (band not held) is a
/// [`AuditOutcome::BandMismatch`].
#[inline(always)]
pub fn audit_outcome(
    band: u8,
    band_agreed: bool,
    expected: impl FnOnce() -> Option<PerHopBehaviour>,
    applied_phb: PerHopBehaviour,
) -> AuditOutcome {
    if !band_agreed {
        return AuditOutcome::BandMismatch { band };
    }
    match expected() {
        None => AuditOutcome::BandMismatch { band },
        Some(expected) if expected == applied_phb => AuditOutcome::Pass,
        Some(expected) => AuditOutcome::Fail {
            expected: expected.pack(),
            observed: applied_phb.pack(),
        },
    }
}

/// Contiguous band segment of a flat LUT (bands `first_band ..
/// first_band + num_bands`), as `band_segment` in `run_analysis.py`.
pub fn band_segment(entries: &[u16], first_band: u8, num_bands: u8) -> &[u16] {
    let start = (first_band as usize) * BAND_ENTRIES;
    let end = start + (num_bands as usize) * BAND_ENTRIES;
    &entries[start..end]
}

/// Dictionary-coded form of a segment (host-side encoder).
#[cfg(feature = "std")]
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct DictionaryCode {
    /// Sorted distinct codewords.
    pub codebook: Vec<u16>,
    /// Fixed index width in bits.
    pub index_bits: u32,
    /// Indices packed LSB first.
    pub indices: Vec<u8>,
    /// Number of entries encoded.
    pub entries: usize,
}

#[cfg(feature = "std")]
impl DictionaryCode {
    /// Codebook plus index stream bytes.
    pub fn coded_bytes(&self) -> usize {
        self.codebook.len() * 2 + self.indices.len()
    }
}

/// Encode a segment: codebook of sorted distinct codewords plus fixed-width
/// indices of `max(1, ceil(log2(k)))` bits packed LSB first.
#[cfg(feature = "std")]
pub fn dictionary_encode(segment: &[u16]) -> DictionaryCode {
    let mut codebook: Vec<u16> = segment.to_vec();
    codebook.sort_unstable();
    codebook.dedup();
    let k = codebook.len();
    let index_bits = if k <= 2 {
        1
    } else {
        usize::BITS - (k - 1).leading_zeros()
    };
    let mut indices = vec![0u8; (segment.len() * index_bits as usize).div_ceil(8)];
    for (i, value) in segment.iter().enumerate() {
        let code = codebook.binary_search(value).unwrap_or(0);
        let bit = i * index_bits as usize;
        for j in 0..index_bits as usize {
            if (code >> j) & 1 == 1 {
                let b = bit + j;
                indices[b >> 3] |= 1 << (b & 7);
            }
        }
    }
    DictionaryCode {
        codebook,
        index_bits,
        indices,
        entries: segment.len(),
    }
}

#[cfg(all(test, feature = "std"))]
mod tests {
    use super::*;
    use crate::audit::Auditor;
    use crate::digest::MerkleDigest;
    use crate::qcd::{Coupling, Criticality, Novelty, Role, Validity};
    use crate::table::PolicyTable;
    use crate::LUT_ENTRIES;

    fn all_inputs() -> impl Iterator<Item = (Qcd, LinkTier)> {
        (0..LUT_ENTRIES).map(|idx| {
            let semantic = idx / NUM_TIERS;
            let q = Qcd {
                criticality: Criticality::from_bits((semantic >> 9) as u8).unwrap(),
                validity: Validity::new(((semantic >> 5) & 0x0f) as u8),
                novelty: Novelty::new(((semantic >> 2) & 0x07) as u8),
                role: Role::Keyframe,
                coupling: Coupling::from_bits((semantic & 0x03) as u8).unwrap(),
            };
            (q, LinkTier::new((idx % NUM_TIERS) as u8))
        })
    }

    #[test]
    fn reference_policy_coded_sizes_match_analysis() {
        let t = PolicyTable::physical_ai_default();
        let all = dictionary_encode(t.as_packed_slice());
        assert_eq!(all.codebook.len(), 48);
        assert_eq!(all.index_bits, 6);
        assert_eq!(all.coded_bytes(), 24_672);
        let safety = dictionary_encode(band_segment(t.as_packed_slice(), 0, 2));
        assert_eq!(safety.codebook.len(), 7);
        assert_eq!(safety.index_bits, 3);
        assert_eq!(safety.coded_bytes(), 3_086);
        let c0 = dictionary_encode(band_segment(t.as_packed_slice(), 0, 1));
        assert_eq!(c0.coded_bytes(), 1_030);
    }

    #[test]
    fn raw_and_coded_equal_classify_packed_exhaustively() {
        let t = PolicyTable::physical_ai_default();
        let all = dictionary_encode(t.as_packed_slice());
        let safety = dictionary_encode(band_segment(t.as_packed_slice(), 0, 2));
        let coded_all = CodedTable::<6>::new(&all.codebook, &all.indices, 0, 8);
        let coded_safety = CodedTable::<3>::new(&safety.codebook, &safety.indices, 0, 2);
        let mut n = 0;
        for (q, tier) in all_inputs() {
            let expected = t.classify_packed(q, tier);
            assert_eq!(lookup_raw(t.as_packed_slice(), q, tier), expected);
            assert_eq!(coded_all.lookup(q, tier), Some(expected));
            if q.band() <= 1 {
                assert_eq!(coded_safety.lookup(q, tier), Some(expected));
            } else {
                assert_eq!(coded_safety.lookup(q, tier), None);
            }
            n += 1;
        }
        assert_eq!(n, LUT_ENTRIES);
    }

    #[test]
    fn every_index_width_round_trips() {
        let t = PolicyTable::physical_ai_default();
        // C0-C3 needs 5 bits (generic path); widen artificially to cover others.
        macro_rules! check {
            ($bits:literal, $bands:expr) => {{
                let seg = band_segment(t.as_packed_slice(), 0, $bands);
                let code = dictionary_encode(seg);
                assert!(code.index_bits <= $bits);
                let cb = code.codebook.clone();
                let mut idx = vec![0u8; (seg.len() * $bits).div_ceil(8)];
                for (i, v) in seg.iter().enumerate() {
                    let c = cb.binary_search(v).unwrap();
                    for j in 0..$bits {
                        if (c >> j) & 1 == 1 {
                            let b = i * $bits + j;
                            idx[b >> 3] |= 1 << (b & 7);
                        }
                    }
                }
                let ct = CodedTable::<$bits>::new(&cb, &idx, 0, $bands);
                for (q, tier) in all_inputs() {
                    let want = (q.band() < $bands).then(|| t.classify_packed(q, tier));
                    assert_eq!(ct.lookup(q, tier), want, "bits {}", $bits);
                }
            }};
        }
        check!(2, 1);
        check!(3, 2);
        check!(4, 3);
        check!(5, 4);
        check!(6, 8);
        check!(7, 8);
        check!(8, 8);
        check!(11, 8);
        check!(12, 8);
        check!(16, 8);
    }

    #[test]
    fn coded_audit_matches_host_auditor() {
        let t = PolicyTable::physical_ai_default();
        let mut auditor = Auditor::new(t.clone());
        auditor.set_peer_digest(MerkleDigest::from_table(&t));
        let all = dictionary_encode(t.as_packed_slice());
        let coded_all = CodedTable::<6>::new(&all.codebook, &all.indices, 0, 8);
        for (q, tier) in all_inputs() {
            let honest = t.classify(q, tier);
            let mut wrong = honest;
            wrong.queue_band = (wrong.queue_band + 1) & 7;
            for applied in [honest, wrong] {
                assert_eq!(
                    coded_all.audit_sample(0xff, q, tier, applied),
                    auditor.audit_sample(q, tier, applied)
                );
            }
        }
    }
}
