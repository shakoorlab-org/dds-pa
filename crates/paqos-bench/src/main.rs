//! E8 classifier cost microbenchmark — sub-microsecond target on x86.

use paqos::qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
use paqos::table::PolicyTable;
use paqos::tier::LinkTier;
use std::time::Instant;

fn main() {
    let table = PolicyTable::physical_ai_default();
    let q = Qcd {
        criticality: Criticality::C1,
        validity: Validity::new(4),
        novelty: Novelty::new(3),
        role: Role::Delta,
        coupling: Coupling::ClosesLoop,
    };
    let tier = LinkTier::new(4);

    // Warmup
    for _ in 0..10_000 {
        std::hint::black_box(table.classify(q, tier));
    }

    let iters = 1_000_000u32;
    let start = Instant::now();
    for i in 0..iters {
        let t = LinkTier::new((i % 8) as u8);
        std::hint::black_box(table.classify(q, t));
    }
    let elapsed = start.elapsed();
    let ns_per = elapsed.as_nanos() as f64 / iters as f64;
    println!("experiment=E8");
    println!("iters={iters}");
    println!("total_ns={}", elapsed.as_nanos());
    println!("ns_per_classify={ns_per:.3}");
    println!("sub_microsecond={}", ns_per < 1000.0);
}
