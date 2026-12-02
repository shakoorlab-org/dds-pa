# DDS-PA Specification Draft v0.1

Status: WP0 working draft — sufficient to implement a conformant encoder.

## 1. QoS Class Descriptor (QCD)

16-bit LE field:

| Bits | Field | Width | Notes |
|------|-------|-------|-------|
| 15–13 | C | 3 | Criticality C0…C7 |
| 12–9 | T | 4 | Validity τ = 2^T ms |
| 8–6 | N | 3 | Novelty bin |
| 5–4 | R | 2 | Role |
| 3–2 | — | 0 | (packing: R uses 5–4, K uses 1–0) |
| 1–0 | K | 2 | Coupling |

Exact pack: `C<<13 | T<<9 | N<<6 | R<<4 | K`.

## 2. Classification function

```
PHB = Table[ semantic(C,T,N,K) ][ tier ]
semantic = C<<9 | T<<5 | N<<2 | K     # 4096 entries
tier ∈ {0…7}                          # ×8 → 32768
```

PHB packing (u16): see `paqos::phb::PerHopBehaviour`.

## 3. Merkle digest (64 B)

| Offset | Size | Content |
|--------|------|---------|
| 0 | 32 | SHA-256 root |
| 32 | 4×8 | Truncated per-band region hashes |

Band `c` matches iff 4-byte region roots equal.

## 4. Vendor submessages (RTPS)

| ID | Name | Payload |
|----|------|---------|
| 0x80 | QCD | 4 B (QCD + tier + reserved) |
| 0x81 | PDIGEST | 64 B |
| 0x82 | SLA_BREACH | 8 B |
| 0x83 | AUDIT_FAIL | 12 B |

Stock RTPS skips unknown IDs via `octetsToNextHeader`.

## 5. Audit rule (P-AUDIT)

Given digest agreement on band `c`, receiver computes
`expected = Table[QCD][tier_used]` and compares to writer-applied PHB.
Mismatch → `AUDIT_FAIL`.
