# Property checklist (WP1) — exhaustive discharge lives in `paqos::properties`.
# TLA+/Alloy models are deferred; Rust CI is the v1 build gate.

| ID | Property | Mechanism |
|----|----------|-----------|
| P1 | Purity | Double classify over full space |
| P2 | Bounded cost | O(1) LUT by construction |
| P3 | Monotonicity in C | Strength score non-increasing as C increases |
| P4 | Non-starvation | Each band has ≥1 admit |
| P5 | Deadline soundness | τ=2^T monotonic + writer `within_validity` gate |
| P6 | Audit completeness | QCD+tier suffice to recompute PHB |

Run: `cargo test -p paqos properties::` and `cargo run -p paqos-cli -- lint`
