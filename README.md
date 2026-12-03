# Autonomous Portfolio Management System (Yubi Engineering Challenge — Problem 5)

A deterministic, zero-API-key multi-agent portfolio management engine that manages **50 heterogeneous client accounts** over a **2-year horizon (504 trading days / 25,200 account-days)** with **zero compliance breaches**, exact `Decimal` double-entry accounting, and a tamper-evident SHA-256 audit chain.

## Architecture Overview

Every trading day executes a 5-agent pipeline:
1. **MarketRegimeAgent (`src/market.py`)**: Seeded `Decimal` multi-asset simulator covering bull, rate-hike, and `-30%` equity flash-crash (Day 252) regimes across 11 instruments.
2. **ClientProfileAgent (`src/clients.py`)**: Generates 50 frozen Investment Policy Statements (IPS) with distinct risk tiers, allowed asset classes, ESG/sector/asset exclusions, single-asset concentration caps, cash floors, and drawdown circuit breakers.
3. **StrategyAgent (`src/strategy.py`)**: Regime-aware rebalancing with drift bands, drawdown de-risking, passive-drift remediation, and sells-before-buys ordering.
4. **ComplianceGateAgent (`src/compliance.py`)**: Non-bypassable pre-trade gate that deterministically outputs `APPROVE`, `CLIP` (binary-searched to exact `QTY_QUANTUM = 0.0001`), or `REJECT`.
5. **ExecutionLedgerAgent (`src/ledger.py`)**: Atomic double-entry ledger with slippage/fees, idempotency cache, and SHA-256 hash-chained audit log.

## One-Command Execution (Docker)

Builds the pinned Python 3.12 container, runs the full 12-test invariant & adversarial suite, and executes the 50-account, 2-year simulation in under 30 seconds:

```bash
docker build -t yubi-portfolio . && docker run --rm yubi-portfolio