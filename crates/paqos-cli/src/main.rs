//! `paqos` CLI — table generation, property lint, digest, and E1 audit sim.

use clap::{Parser, Subcommand};
use paqos::audit::{AuditStats, Auditor};
use paqos::digest::MerkleDigest;
use paqos::phb::PerHopBehaviour;
use paqos::properties::{lint_for_signing, verify_table};
use paqos::qcd::{Coupling, Criticality, Novelty, Qcd, Role, Validity};
use paqos::table::PolicyTable;
use paqos::tier::{LinkTier, TierEstimator};
use sha2::{Digest, Sha256};
use std::fs;
use std::path::PathBuf;

#[derive(Parser)]
#[command(
    name = "paqos",
    about = "DDS-PA policy tooling (Physical AI QoS tables)"
)]
struct Cli {
    #[command(subcommand)]
    cmd: Cmd,
}

#[derive(Subcommand)]
enum Cmd {
    /// Generate the default Physical AI policy table as JSON.
    Init {
        /// Output path.
        #[arg(
            short,
            long,
            default_value = "policies/examples/physical-ai-default.json"
        )]
        out: PathBuf,
    },
    /// Export a built-in policy as a raw table (32768 little-endian u16
    /// words) for C or C++ endpoints, and print its manifest as JSON. Refuses
    /// a table that fails the linter.
    Export {
        /// Built-in policy version ("1.0.0" or "1.1.0").
        #[arg(long, default_value = "1.0.0")]
        policy_version: String,
        /// Output path of the raw table.
        #[arg(short, long)]
        out: PathBuf,
    },
    /// Verify P1–P6 and refuse to sign on failure.
    Lint {
        /// Table JSON path (or generate default if omitted).
        #[arg(short, long)]
        table: Option<PathBuf>,
    },
    /// Print Merkle digest (root + per-band).
    Digest {
        #[arg(short, long)]
        table: Option<PathBuf>,
        /// Weaken this criticality band before hashing (for divergence tests).
        #[arg(long)]
        weaken_band: Option<u8>,
        /// How many levels to weaken by.
        #[arg(long, default_value_t = 4)]
        weaken_levels: u8,
        /// Emit machine-readable JSON instead of key=value lines.
        #[arg(long)]
        json: bool,
    },
    /// Classify many descriptors in one process (real library, batched).
    /// Input: JSON array of {"c","t","n","k","tier"} on stdin or --input.
    ClassifyBatch {
        #[arg(long)]
        input: Option<PathBuf>,
        #[arg(short, long)]
        out: Option<PathBuf>,
    },
    /// Sign a table only if lint passes (HMAC-like: SHA256 over packed+root).
    Sign {
        #[arg(short, long)]
        table: Option<PathBuf>,
        #[arg(
            short,
            long,
            default_value = "policies/examples/physical-ai-default.sig"
        )]
        out: PathBuf,
    },
    /// Run audit correctness simulation (paper experiment E1).
    SimE1 {
        /// Fraction of writers that misclassify (0.0–1.0).
        #[arg(long, default_value_t = 0.1)]
        fault_rate: f64,
        /// Number of samples.
        #[arg(long, default_value_t = 10_000)]
        samples: u64,
        /// Output JSON metrics path.
        #[arg(short, long, default_value = "eval/results/e1_audit.json")]
        out: PathBuf,
    },
    /// Run the real TierEstimator (E7/H7) over an externally supplied
    /// delivered/lost sequence, e.g. derived from a real captured link trace.
    /// Input: a JSON array of booleans (true = delivered) on stdin or --input.
    TierEval {
        /// Sliding-window length (samples).
        #[arg(long, default_value_t = 16)]
        window: usize,
        /// Misreport threshold (tier steps).
        #[arg(long, default_value_t = 2)]
        threshold: u8,
        /// Claimed tier to test against the estimate at every step (0-7).
        /// Use this to characterize false positives under an honest link.
        #[arg(long, conflicts_with = "claims")]
        claimed_tier: Option<u8>,
        /// Path to a JSON array of per-step claimed tiers (0-7), one per
        /// delivery entry, for claims that change over time (slow ramp,
        /// honest claims on a varying link). Conflicts with --claimed-tier.
        #[arg(long)]
        claims: Option<PathBuf>,
        /// Path to a JSON array of booleans; omit to read stdin.
        #[arg(long)]
        input: Option<PathBuf>,
        /// Output JSON report path.
        #[arg(short, long, default_value = "eval/results/h7_field_capture.json")]
        out: PathBuf,
    },
    /// Emit the exact DDS-PA per-sample vendor submessage (ID 0x80) that a
    /// writer places immediately ahead of a DATA or DATA_FRAG submessage, as
    /// encoded by `paqos::wire::QcdSubmessage` (real library, not a copy).
    /// Prints JSON with the 4-byte body and the full 8-byte submessage.
    QcdSubmsg {
        #[arg(long, default_value_t = 1)]
        c: u8,
        #[arg(long, default_value_t = 4)]
        t: u8,
        #[arg(long, default_value_t = 2)]
        n: u8,
        /// Sample role (0 keyframe, 1 delta, 2 refresh, 3 terminal).
        #[arg(long, default_value_t = 0)]
        role: u8,
        #[arg(long, default_value_t = 2)]
        k: u8,
        /// Claimed link tier (0-7).
        #[arg(long, default_value_t = 5)]
        tier: u8,
        /// Encode the submessage header big-endian (E flag clear) instead of
        /// little-endian (E flag set). The 4-byte body is fixed by wire.rs.
        #[arg(long)]
        big_endian: bool,
    },
    /// Classify a single QCD for debugging.
    Classify {
        #[arg(long, default_value_t = 1)]
        c: u8,
        #[arg(long, default_value_t = 4)]
        t: u8,
        #[arg(long, default_value_t = 2)]
        n: u8,
        #[arg(long, default_value_t = 2)]
        k: u8,
        #[arg(long, default_value_t = 5)]
        tier: u8,
    },
}

fn load_or_default(path: &Option<PathBuf>) -> Result<PolicyTable, String> {
    match path {
        Some(p) => {
            let raw = fs::read_to_string(p).map_err(|e| e.to_string())?;
            serde_json::from_str(&raw).map_err(|e| e.to_string())
        }
        None => Ok(PolicyTable::physical_ai_default()),
    }
}

fn main() {
    let cli = Cli::parse();
    if let Err(e) = run(cli) {
        eprintln!("error: {e}");
        std::process::exit(1);
    }
}

fn run(cli: Cli) -> Result<(), String> {
    match cli.cmd {
        Cmd::Init { out } => {
            let table = PolicyTable::physical_ai_default();
            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            let json = serde_json::to_string_pretty(&table).map_err(|e| e.to_string())?;
            fs::write(&out, json).map_err(|e| e.to_string())?;
            let d = MerkleDigest::from_table(&table);
            println!("wrote {} ({} entries)", out.display(), paqos::LUT_ENTRIES);
            println!("merkle_root={}", d.root_hex());
        }
        Cmd::Export {
            policy_version,
            out,
        } => {
            let table = PolicyTable::builtin(&policy_version)
                .ok_or_else(|| format!("unknown built-in policy version {policy_version}"))?;
            lint_for_signing(&table).map_err(|e| format!("refusing to export: {e}"))?;
            let mut raw = Vec::with_capacity(paqos::LUT_ENTRIES * 2);
            for w in table.as_packed_slice() {
                raw.extend_from_slice(&w.to_le_bytes());
            }
            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            fs::write(&out, &raw).map_err(|e| e.to_string())?;
            let d = MerkleDigest::from_table(&table);
            let full = paqos::digest::band_digests(&table);
            let fp4: Vec<String> = full.iter().map(|x| hex::encode(&x[..4])).collect();
            let fp8: Vec<String> = full.iter().map(|x| hex::encode(&x[..8])).collect();
            let obj = serde_json::json!({
                "policy": table.name,
                "version": table.version,
                "entries": paqos::LUT_ENTRIES,
                "table_sha256": hex::encode(Sha256::digest(&raw)),
                "root_v1": d.root_hex(),
                "root_v2": hex::encode(paqos::digest::root_v2(&table)),
                "pdigest64": hex::encode(d.to_wire64()),
                "band_fingerprints_4": fp4,
                "band_fingerprints_8": fp8,
                "lint": "pass",
            });
            println!("{}", serde_json::to_string_pretty(&obj).unwrap());
        }
        Cmd::Lint { table } => {
            let table = load_or_default(&table)?;
            let report = verify_table(&table);
            println!("{}", serde_json::to_string_pretty(&report).unwrap());
            lint_for_signing(&table).map_err(|e| e.to_string())?;
            println!("lint OK — table is signable");
        }
        Cmd::Digest {
            table,
            weaken_band,
            weaken_levels,
            json,
        } => {
            let mut t = load_or_default(&table)?;
            if let Some(b) = weaken_band {
                t = t.with_band_weakened(b, weaken_levels);
            }
            let d = MerkleDigest::from_table(&t);
            if json {
                let bands: Vec<String> =
                    d.regions.regions.iter().map(hex::encode).collect();
                let obj = serde_json::json!({
                    "policy": t.name,
                    "version": t.version,
                    "root": d.root_hex(),
                    "bands": bands,
                    "weakened_band": weaken_band,
                    "weaken_levels": weaken_band.map(|_| weaken_levels),
                });
                println!("{}", serde_json::to_string_pretty(&obj).unwrap());
            } else {
                println!("root={}", d.root_hex());
                for (i, r) in d.regions.regions.iter().enumerate() {
                    println!("band{i}={}", hex::encode(r));
                }
            }
        }
        Cmd::ClassifyBatch { input, out } => {
            #[derive(serde::Deserialize)]
            struct In {
                c: u8,
                t: u8,
                n: u8,
                k: u8,
                tier: u8,
            }
            let raw = match &input {
                Some(p) => fs::read_to_string(p).map_err(|e| e.to_string())?,
                None => {
                    use std::io::Read;
                    let mut b = String::new();
                    std::io::stdin().read_to_string(&mut b).map_err(|e| e.to_string())?;
                    b
                }
            };
            let items: Vec<In> = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
            let table = PolicyTable::physical_ai_default();
            let mut rows = Vec::with_capacity(items.len());
            for it in &items {
                let q = Qcd {
                    criticality: Criticality::from_bits(it.c).ok_or("bad C")?,
                    validity: Validity::new(it.t),
                    novelty: Novelty::new(it.n),
                    role: Role::Keyframe,
                    coupling: Coupling::from_bits(it.k).ok_or("bad K")?,
                };
                let tier = LinkTier::new(it.tier);
                rows.push(serde_json::json!({
                    "qcd": q.pack(),
                    "band": q.band(),
                    "phb": table.classify_packed(q, tier),
                }));
            }
            let payload = serde_json::to_string(&rows).unwrap();
            match &out {
                Some(p) => {
                    if let Some(parent) = p.parent() {
                        fs::create_dir_all(parent).map_err(|e| e.to_string())?;
                    }
                    fs::write(p, &payload).map_err(|e| e.to_string())?;
                }
                None => println!("{payload}"),
            }
        }
        Cmd::Sign { table, out } => {
            let table = load_or_default(&table)?;
            lint_for_signing(&table).map_err(|e| format!("refusing to sign invalid table: {e}"))?;
            let d = MerkleDigest::from_table(&table);
            let mut hasher = Sha256::new();
            hasher.update(b"paqos-sign-v1");
            hasher.update(d.root);
            for w in table.as_packed_slice() {
                hasher.update(w.to_le_bytes());
            }
            let sig = hasher.finalize();
            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            fs::write(&out, hex::encode(sig)).map_err(|e| e.to_string())?;
            println!("signed → {}", out.display());
        }
        Cmd::SimE1 {
            fault_rate,
            samples,
            out,
        } => {
            let table = PolicyTable::physical_ai_default();
            let mut auditor = Auditor::new(table.clone());
            auditor.set_peer_digest(MerkleDigest::from_table(&table));
            let mut stats = AuditStats::default();
            let mut injected = 0u64;
            // Deterministic LCG for reproducibility (paper eval).
            let mut state = 0xDEAD_BEEFu64;
            for i in 0..samples {
                state = state.wrapping_mul(6364136223846793005).wrapping_add(1);
                let c = ((state >> 8) % 8) as u8;
                let t = ((state >> 16) % 16) as u8;
                let n = ((state >> 24) % 8) as u8;
                let k = ((state >> 32) % 4) as u8;
                let tier = LinkTier::new(((state >> 40) % 8) as u8);
                let q = Qcd {
                    criticality: Criticality::from_bits(c).unwrap(),
                    validity: Validity::new(t),
                    novelty: Novelty::new(n),
                    role: Role::Keyframe,
                    coupling: Coupling::from_bits(k).unwrap(),
                };
                let honest = table.classify(q, tier);
                let fault = ((state >> 48) as f64 / u16::MAX as f64) < fault_rate;
                let applied = if fault {
                    injected += 1;
                    PerHopBehaviour::shed() // systematic misclassification
                } else {
                    honest
                };
                // If shed happens to equal honest, don't count as injection.
                let outcome = auditor.audit_sample(q, tier, applied);
                if fault && applied == honest {
                    injected = injected.saturating_sub(1);
                }
                stats.record(outcome);
                let _ = i;
            }
            let detection = stats.detection_rate(injected);
            let report = serde_json::json!({
                "experiment": "E1",
                "samples": samples,
                "fault_rate": fault_rate,
                "injected_faults": injected,
                "stats": stats,
                "detection_rate": detection,
                "false_positive_rate": if injected == samples { 0.0 } else {
                    // FPs among non-injected: fails should be ~0
                    let correct = samples - injected;
                    if correct == 0 { 0.0 } else {
                        // approximate: total fails - detected injections
                        let fp = stats.fails.saturating_sub(injected.min(stats.fails));
                        fp as f64 / correct as f64
                    }
                },
                "success_criterion": {
                    "detection_100pct": (detection - 1.0).abs() < 1e-9,
                    "zero_fp_on_correct": stats.fails <= injected
                }
            });
            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            fs::write(&out, serde_json::to_string_pretty(&report).unwrap())
                .map_err(|e| e.to_string())?;
            println!("{}", serde_json::to_string_pretty(&report).unwrap());
        }
        Cmd::TierEval {
            window,
            threshold,
            claimed_tier,
            claims,
            input,
            out,
        } => {
            let raw = match &input {
                Some(p) => fs::read_to_string(p).map_err(|e| e.to_string())?,
                None => {
                    use std::io::Read;
                    let mut buf = String::new();
                    std::io::stdin()
                        .read_to_string(&mut buf)
                        .map_err(|e| e.to_string())?;
                    buf
                }
            };
            let deliveries: Vec<bool> = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
            if deliveries.is_empty() {
                return Err("input delivery sequence is empty".to_string());
            }
            let per_step_claims: Option<Vec<u8>> = match &claims {
                Some(p) => {
                    let raw = fs::read_to_string(p).map_err(|e| e.to_string())?;
                    let values: Vec<u8> = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
                    if values.len() != deliveries.len() {
                        return Err(format!(
                            "claims length {} does not match deliveries length {}",
                            values.len(),
                            deliveries.len()
                        ));
                    }
                    if values.iter().any(|&c| c > 7) {
                        return Err("claimed tiers must be in 0-7".to_string());
                    }
                    Some(values)
                }
                None => None,
            };

            let mut estimator = TierEstimator::new(window);
            let mut samples = Vec::with_capacity(deliveries.len());
            let mut suspected_count = 0u64;
            let mut first_suspected_at: Option<usize> = None;

            for (i, &delivered) in deliveries.iter().enumerate() {
                estimator.observe(delivered);
                let estimated = estimator.estimated_tier();
                let pdr = estimator.pdr();
                let claim_now = per_step_claims
                    .as_ref()
                    .map(|v| v[i])
                    .or(claimed_tier);
                let suspected =
                    claim_now.map(|c| estimator.misreport_suspected(LinkTier::new(c), threshold));
                if suspected == Some(true) {
                    suspected_count += 1;
                    if first_suspected_at.is_none() {
                        first_suspected_at = Some(i);
                    }
                }
                samples.push(serde_json::json!({
                    "index": i,
                    "delivered": delivered,
                    "window_pdr": pdr,
                    "estimated_tier": estimated.0,
                    "claimed_tier": claim_now,
                    "misreport_suspected": suspected,
                }));
            }

            let empirical_pdr = deliveries.iter().filter(|&&d| d).count() as f64
                / deliveries.len() as f64;

            let report = serde_json::json!({
                "experiment": "H7",
                "source": input.as_ref().map(|p| p.display().to_string()).unwrap_or_else(|| "stdin".to_string()),
                "engine": "paqos::tier::TierEstimator (unmodified library code, not a reimplementation)",
                "samples_total": deliveries.len(),
                "window": window,
                "threshold": threshold,
                "claimed_tier": claimed_tier,
                "claims_source": claims.as_ref().map(|p| p.display().to_string()),
                "empirical_pdr_overall": empirical_pdr,
                "final_estimated_tier": estimator.estimated_tier().0,
                "misreport_suspected_count": suspected_count,
                "misreport_suspected_fraction": suspected_count as f64 / deliveries.len() as f64,
                "first_suspected_at_index": first_suspected_at,
                "per_sample": samples,
            });

            if let Some(parent) = out.parent() {
                fs::create_dir_all(parent).map_err(|e| e.to_string())?;
            }
            fs::write(&out, serde_json::to_string_pretty(&report).unwrap())
                .map_err(|e| e.to_string())?;
            println!(
                "{}",
                serde_json::to_string_pretty(&serde_json::json!({
                    "wrote": out.display().to_string(),
                    "samples_total": deliveries.len(),
                    "empirical_pdr_overall": empirical_pdr,
                    "misreport_suspected_fraction": suspected_count as f64 / deliveries.len() as f64,
                }))
                .unwrap()
            );
        }
        Cmd::QcdSubmsg {
            c,
            t,
            n,
            role,
            k,
            tier,
            big_endian,
        } => {
            use paqos::wire::{QcdSubmessage, SUBMSG_QCD};
            let qcd = Qcd {
                criticality: Criticality::from_bits(c).ok_or("bad C")?,
                validity: Validity::new(t),
                novelty: Novelty::new(n),
                role: Role::from_bits(role).ok_or("bad role")?,
                coupling: Coupling::from_bits(k).ok_or("bad K")?,
            };
            let sub = QcdSubmessage {
                qcd,
                tier_used: LinkTier::new(tier),
            };
            let body = sub.encode();
            let length = body.len() as u16;
            let (flags, length_bytes) = if big_endian {
                (0x00u8, length.to_be_bytes())
            } else {
                (0x01u8, length.to_le_bytes())
            };
            let mut submessage = vec![SUBMSG_QCD, flags, length_bytes[0], length_bytes[1]];
            submessage.extend_from_slice(&body);
            let roundtrip = QcdSubmessage::decode(&body) == Some(sub);
            let table = PolicyTable::physical_ai_default();
            let applied = table.classify(qcd, sub.tier_used);
            println!(
                "{}",
                serde_json::to_string_pretty(&serde_json::json!({
                    "encoder": "paqos::wire::QcdSubmessage::encode",
                    "submessage_id": SUBMSG_QCD,
                    "flags": flags,
                    "octets_to_next_header": length,
                    "qcd": {
                        "c": qcd.criticality.bits(),
                        "t": qcd.validity.0,
                        "n": qcd.novelty.0,
                        "role": qcd.role.bits(),
                        "k": qcd.coupling.bits(),
                        "packed": qcd.pack(),
                    },
                    "tier_used": sub.tier_used.0,
                    "body_hex": hex::encode(body),
                    "submessage_hex": hex::encode(&submessage),
                    "decode_roundtrip": roundtrip,
                    "default_table_phb_packed": applied.pack(),
                }))
                .unwrap()
            );
        }
        Cmd::Classify { c, t, n, k, tier } => {
            let table = PolicyTable::physical_ai_default();
            let q = Qcd {
                criticality: Criticality::from_bits(c).ok_or("bad C")?,
                validity: Validity::new(t),
                novelty: Novelty::new(n),
                role: Role::Keyframe,
                coupling: Coupling::from_bits(k).ok_or("bad K")?,
            };
            let phb = table.classify(q, LinkTier::new(tier));
            println!("qcd={:?}", q);
            println!("phb={:?}", phb);
            println!("packed=0x{:04x}", phb.pack());
        }
    }
    Ok(())
}
