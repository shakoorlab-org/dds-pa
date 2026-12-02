//! Link tier estimation (writer-local measurement carried for audit).

#[cfg(feature = "std")]
use serde::{Deserialize, Serialize};

/// Discrete link quality tier 0 (worst) … 7 (best).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash)]
#[cfg_attr(feature = "std", derive(Serialize, Deserialize))]
pub struct LinkTier(pub u8);

impl LinkTier {
    /// Clamp to 0–7.
    pub const fn new(t: u8) -> Self {
        Self(t & 0x07)
    }

    /// Map packet delivery ratio [0,1] to tier.
    #[cfg(feature = "std")]
    pub fn from_pdr(pdr: f64) -> Self {
        let p = pdr.clamp(0.0, 1.0);
        let tier = (p * 7.0).round() as u8;
        Self::new(tier)
    }

    /// Map one-way latency (ms) + PDR into a composite tier.
    ///
    /// Physical AI heuristic: latency budget dominates for closed-loop topics;
    /// PDR dominates for bulk. Composite uses equal weight for the LUT axis.
    #[cfg(feature = "std")]
    pub fn from_latency_pdr(latency_ms: f64, pdr: f64, latency_budget_ms: f64) -> Self {
        let lat_score = if latency_budget_ms <= 0.0 {
            0.0
        } else {
            (1.0 - (latency_ms / latency_budget_ms).clamp(0.0, 1.0)).clamp(0.0, 1.0)
        };
        let p = pdr.clamp(0.0, 1.0);
        let composite = 0.5 * lat_score + 0.5 * p;
        Self::from_pdr(composite)
    }
}

/// Sliding-window estimator used by receivers to detect tier misreporting (E7).
#[cfg(feature = "std")]
#[derive(Clone, Debug)]
pub struct TierEstimator {
    window: Vec<bool>,
    capacity: usize,
    cursor: usize,
    filled: usize,
}

#[cfg(feature = "std")]
impl TierEstimator {
    /// Create with a fixed window length (samples).
    pub fn new(window_len: usize) -> Self {
        let capacity = window_len.max(1);
        Self {
            window: vec![true; capacity],
            capacity,
            cursor: 0,
            filled: 0,
        }
    }

    /// Record whether the latest sample arrived (true) or was lost/gap (false).
    pub fn observe(&mut self, delivered: bool) {
        self.window[self.cursor] = delivered;
        self.cursor = (self.cursor + 1) % self.capacity;
        if self.filled < self.capacity {
            self.filled += 1;
        }
    }

    /// Empirical PDR over the window.
    pub fn pdr(&self) -> f64 {
        if self.filled == 0 {
            return 1.0;
        }
        let ok = self.window.iter().take(self.filled).filter(|&&d| d).count();
        ok as f64 / self.filled as f64
    }

    /// Estimated tier from arrival statistics.
    pub fn estimated_tier(&self) -> LinkTier {
        LinkTier::from_pdr(self.pdr())
    }

    /// Flag sustained divergence between claimed and estimated tier.
    ///
    /// Returns `true` when `|claimed - estimated| >= threshold` after the
    /// window is full. This is detection, not prevention (see plan E7).
    pub fn misreport_suspected(&self, claimed: LinkTier, threshold: u8) -> bool {
        if self.filled < self.capacity {
            return false;
        }
        let est = self.estimated_tier().0;
        claimed.0.abs_diff(est) >= threshold
    }
}

#[cfg(all(test, feature = "std"))]
mod tests {
    use super::*;

    #[test]
    fn pdr_to_tier() {
        assert_eq!(LinkTier::from_pdr(0.0).0, 0);
        assert_eq!(LinkTier::from_pdr(1.0).0, 7);
        assert_eq!(LinkTier::from_pdr(0.5).0, 4);
    }

    #[test]
    fn estimator_detects_overclaim() {
        let mut est = TierEstimator::new(16);
        for _ in 0..16 {
            est.observe(false);
        }
        assert!(est.misreport_suspected(LinkTier::new(7), 2));
        assert!(!est.misreport_suspected(LinkTier::new(0), 2));
    }
}
