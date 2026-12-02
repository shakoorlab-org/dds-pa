use criterion::{black_box, criterion_group, criterion_main, Criterion};
use paqos::qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
use paqos::table::PolicyTable;
use paqos::tier::LinkTier;

fn bench_classify(c: &mut Criterion) {
    let table = PolicyTable::physical_ai_default();
    let q = Qcd {
        criticality: Criticality::C0,
        validity: Validity::new(2),
        novelty: Novelty::new(1),
        role: Role::Keyframe,
        coupling: Coupling::ArmsActuator,
    };
    c.bench_function("classify_o1", |b| {
        b.iter(|| table.classify(black_box(q), black_box(LinkTier::new(6))))
    });
}

criterion_group!(benches, bench_classify);
criterion_main!(benches);
