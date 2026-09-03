# SWE Agent Benchmark Report

> Metrics are generated from labelled fault-injection cases. Each case runs in an isolated temporary copy of the clean baseline.

- Created: 2026-09-03T12:35:50+08:00
- Mode: `retrieval`
- Model: `N/A`
- Retrieval: `hybrid`
- Cases: 10
- Baseline SHA-256: `a2606f314d6a0439851c23eda1828eddefb373677359b6eee259cf15c52441e3`

## Aggregate Metrics

| Metric | Result |
|---|---:|
| `case_count` | 10 |
| `top1_file_localization_rate` | 100.0% |
| `top3_file_localization_rate` | 100.0% |
| `top1_symbol_localization_rate` | 50.0% |
| `top3_symbol_localization_rate` | 100.0% |
| `test_reproduction_rate` | 100.0% |
| `mean_analysis_seconds` | 0.57 s |
| `p95_analysis_seconds` | 0.60 s |
| `error_rate` | 0.0% |

## Case Results

| Case | File Top-3 | Symbol Top-3 | Reproduced | Structured | Root Cause | Patch Passed | Error |
|---|---:|---:|---:|---:|---:|---:|---|
| `calculator_add_subtracts` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `calculator_multiply_adds` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `payment_releases_stock` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `payment_skips_reservation` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `vip_discount_rate_halved` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `free_shipping_condition_reversed` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `order_total_ignores_discount` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `successful_payment_rejected` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `cancel_doubles_reservation` | Yes | Yes | Yes | N/A | N/A | N/A |  |
| `inventory_commit_increases_stock` | Yes | Yes | Yes | N/A | N/A | N/A |  |

## Interpretation

- Retrieval metrics measure whether the labelled file or symbol appears in the ranked candidates.
- Root-cause keyword hit is an automatic label check, not a substitute for human semantic review.
- Patch success requires the complete baseline test suite to pass after applying the generated patch.
- Results apply only to this benchmark version, baseline fingerprint and model configuration.
