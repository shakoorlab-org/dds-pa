//! Merkle-partitioned policy digest for per-band matching.

use crate::table::PolicyTable;
use crate::{NUM_BANDS, VERSION};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

/// Eight truncated region roots (4 bytes each) + full Merkle root.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct RegionRoots {
    /// Truncated SHA-256 of each criticality band region (first 4 bytes).
    pub regions: [[u8; 4]; NUM_BANDS],
}

/// 64-byte matching artifact advertised in `PDIGEST`.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize, Deserialize)]
pub struct MerkleDigest {
    /// Full 32-byte SHA-256 over the concatenation of 8 region digests.
    pub root: [u8; 32],
    /// Per-band truncated roots.
    pub regions: RegionRoots,
}

impl MerkleDigest {
    /// Build digest for a policy table.
    pub fn from_table(table: &PolicyTable) -> Self {
        let mut region_full = [[0u8; 32]; NUM_BANDS];
        let mut regions = RegionRoots {
            regions: [[0u8; 4]; NUM_BANDS],
        };
        for b in 0..NUM_BANDS {
            let slice = table.band_slice(b as u8);
            let mut hasher = Sha256::new();
            hasher.update(b"paqos-band-v1");
            hasher.update([b as u8]);
            for word in slice {
                hasher.update(word.to_le_bytes());
            }
            let dig = hasher.finalize();
            region_full[b].copy_from_slice(&dig);
            regions.regions[b].copy_from_slice(&dig[..4]);
        }

        let mut root_hasher = Sha256::new();
        root_hasher.update(b"paqos-root-v1");
        root_hasher.update(VERSION.as_bytes());
        root_hasher.update(table.name.as_bytes());
        root_hasher.update(table.version.as_bytes());
        for full in &region_full {
            root_hasher.update(full);
        }
        let root_arr = root_hasher.finalize();
        let mut root = [0u8; 32];
        root.copy_from_slice(&root_arr);

        Self { root, regions }
    }

    /// Two participants match on band `c` iff region roots equal.
    pub const fn matches_band(&self, other: &Self, band: u8) -> bool {
        let b = (band as usize) % NUM_BANDS;
        let a = self.regions.regions[b];
        let o = other.regions.regions[b];
        a[0] == o[0] && a[1] == o[1] && a[2] == o[2] && a[3] == o[3]
    }

    /// Bands on which both digests agree.
    pub fn agreed_bands(&self, other: &Self) -> [bool; NUM_BANDS] {
        let mut out = [false; NUM_BANDS];
        for b in 0..NUM_BANDS {
            out[b] = self.matches_band(other, b as u8);
        }
        out
    }

    /// Encode to the 64-byte on-wire `PDIGEST` payload.
    pub fn to_wire64(&self) -> [u8; 64] {
        let mut out = [0u8; 64];
        out[..32].copy_from_slice(&self.root);
        for b in 0..NUM_BANDS {
            let off = 32 + b * 4;
            out[off..off + 4].copy_from_slice(&self.regions.regions[b]);
        }
        out
    }

    /// Decode from 64-byte wire payload.
    pub fn from_wire64(bytes: &[u8; 64]) -> Self {
        let mut root = [0u8; 32];
        root.copy_from_slice(&bytes[..32]);
        let mut regions = RegionRoots {
            regions: [[0u8; 4]; NUM_BANDS],
        };
        for b in 0..NUM_BANDS {
            let off = 32 + b * 4;
            regions.regions[b].copy_from_slice(&bytes[off..off + 4]);
        }
        Self { root, regions }
    }

    /// Hex of the Merkle root (for logs / paper figures).
    pub fn root_hex(&self) -> String {
        hex::encode(self.root)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::table::PolicyTable;

    #[test]
    fn identical_tables_match_all_bands() {
        let t = PolicyTable::physical_ai_default();
        let d1 = MerkleDigest::from_table(&t);
        let d2 = MerkleDigest::from_table(&t);
        assert_eq!(d1, d2);
        assert!(d1.agreed_bands(&d2).iter().all(|&x| x));
    }

    #[test]
    fn weakened_band_diverges_only_there() {
        let t = PolicyTable::physical_ai_default();
        let weak = t.with_band_weakened(5, 4);
        let d1 = MerkleDigest::from_table(&t);
        let d2 = MerkleDigest::from_table(&weak);
        let agreed = d1.agreed_bands(&d2);
        assert!(agreed[0], "C0 should still match");
        assert!(agreed[1], "C1 should still match");
        assert!(!agreed[5], "C5 should diverge");
    }

    #[test]
    fn wire64_roundtrip() {
        let d = MerkleDigest::from_table(&PolicyTable::physical_ai_default());
        let w = d.to_wire64();
        assert_eq!(MerkleDigest::from_wire64(&w), d);
    }
}
