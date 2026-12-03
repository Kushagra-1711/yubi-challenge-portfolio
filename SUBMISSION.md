
### 2. `SUBMISSION.md` (~690 words — safely under the 800-word limit)



Submission Header: 

## Problem 5 - Autonomous Portfolio Management System

## Candidate Name: Kushagra Dwivedi 

## Institution & Roll Identifier: Vellore Institute of Technology (VIT) | 23BCE0733

## GitHub Repository Link: https://github.com/Kushagra-1711/yubi-challenge-portfolio

## Target Commit Hash: ac7bf37b4d32c6b83e50359aeb5b5eb13063480b

## 1. Problem Definition
Managing 50 heterogeneous client portfolios autonomously over two years (504 trading days) requires balancing regime-aware asset allocation against hard fiduciary boundaries. Standard heuristic or LLM-driven agents risk silent policy violations, floating-point drift, duplicate fills, or unverified state mutations. The core engineering challenge is guaranteeing zero compliance breaches and exact value conservation across 25,200 account-days under both normal regimes and adversarial shocks.

## 2. Solution Approach with Use Case
From a wealth platform operator's perspective, each client is onboarded with a frozen Investment Policy Statement (IPS) specifying risk tier, allowed asset classes, ESG/sector exclusions, single-asset weight caps, minimum cash floors, and drawdown limits. On each simulated day:
1. Market prices update across 11 instruments under bull, rate-hike, and flash-crash regimes.
2. `StrategyAgent` evaluates drift, drawdown triggers, and passive policy breaches, emitting `OrderProposal` objects (sells before buys).
3. `ExecutionLedgerAgent` routes every proposal through an internal, non-bypassable `ComplianceGateAgent` (`APPROVE`, `CLIP`, or `REJECT`).
4. Approved/clipped orders commit atomically to a double-entry ledger and append to a SHA-256 hash chain.

**Key Trade-off:** We use deterministic, zero-API-key agents rather than live LLM calls in the execution loop to guarantee sub-second offline reproducibility and zero hallucination risk.

## 3. User Interface Design
The system exposes a structured CLI (`python -m src.main`) outputting machine-readable JSON telemetry covering execution counts, invariant status, cryptographic audit head, and latency/return metrics, enabling direct integration into automated CI/CD or risk dashboards.

## 4. System Architecture & Technical Approach
All financial quantities use Python `decimal.Decimal` (50-digit precision) inside frozen Pydantic v2 models (`extra="forbid"`). Execution cost is modeled linearly in quantity:
- Buy cash delta: $-q \cdot p(1 + s)(1 + f)$
- Sell cash delta: $+q \cdot p(1 - s)(1 - f)$
where $s = 2\text{ bps}$ slippage and $f = 5\text{ bps}$ fee.

Because cash-floor and concentration constraints are monotonic in $q$, `ComplianceGateAgent` uses binary search over discrete lot quanta (`QTY_QUANTUM = 0.0001`) to compute the exact maximum legal `CLIP` quantity without rounding-induced breaches.

## 5. Invariants, Concurrency & Edge Conditions
Five non-negotiable invariants are enforced and proven in `tests/test_invariants.py`:
- **INV-1 (Suitability):** Zero fills ever violate allowed asset classes, sectors, excluded IDs, or ESG mandates.
- **INV-2 (Risk & Cash Floors):** Post-trade weights never exceed `max_single_asset_weight` and cash never drops below `min_cash_floor * NAV`.
- **INV-3 (Conservation of Value):** Every fill produces a balanced double-entry journal (`Debits == Credits`), and `NAV == Cash + sum(qty * price)` holds to exact `Decimal` precision.
- **INV-4 (Idempotency):** Resubmitting an `order_id` returns the cached decision without mutating balances or double-filling.
- **INV-5 (Audit Integrity):** Recomputing the SHA-256 chain detects any modified, dropped, or reordered event.

`tests/test_adversarial.py` explicitly targets rogue unsuitable orders, 10x over-leveraged buys, short sales, `NaN`/negative/infinite prices, a `-30%` single-day equity flash crash (Day 252), and audit tampering.

## 6. Empirical Benchmarks & Performance Metrics
Executed on Python 3.11 (Windows x64 CPU), `seed=42`, 50 clients $\times$ 504 days (25,200 account-days):
- **Runtime & Latency:** `1.1256s` total; `p50 = 0.5956 ms/tick`, `p99 = 22.9041 ms/tick`.
- **Execution:** `6,363` proposals (`6,286` approved, `71` clipped, `6` rejected) $\rightarrow$ `6,357` fills.
- **Invariants:** `0` compliance breaches, `0` unbalanced journals, `6,413` valid hash-chained audit events (`12/12` tests passing).
- **Portfolio Performance:** Mean 2-year return `+2.8103%`, mean annualized Sharpe `0.3259`, worst max drawdown `15.8629%` (absorbing a `-30%` equity crash).

## 7. Trade-Off Analysis & Scalability Limits
Using 50-digit `Decimal` and sequential Python loops trades raw throughput for exact arithmetic and zero race conditions. At **10x scale** (500 accounts $\times$ 5,040 days = 2.52M account-days), single-threaded execution would take ~110s, and in-memory audit lists would grow linearly. Remediation: shard accounts across worker processes by `client_id` (zero cross-account contention), stream audit events to append-only partitioned storage (Parquet/Kafka), and move the binary-search clipper to Rust/Cython.

## 8. AI Assistance Audit Log (Mandatory)
- **Tools Used:** Groq Build (initial scaffolding of `models.py`, `market.py`, `clients.py`, `compliance.py`, `ledger.py`) and Gemini (strategy, engine, test suites, debugging).
- **Bug Diagnosed & Fixed:** Initial AI-generated `StrategyAgent` only checked portfolios on a 5-day cadence, flash crashes, or drawdown breaches. Our invariant test (`test_inv2`) caught a `CASH_FLOOR` failure on client `C002` on day 504: during off-schedule bull days, rising equity prices increased `NAV` while cash stayed flat, causing passive cash-ratio drift below `2%`. I diagnosed this as missing passive-drift detection, updated `StrategyAgent.generate_proposals` to run `post_trade_violations` daily and immediately trigger remediation trims, which eliminated the breach and reduced rejected orders from 147 to 6.