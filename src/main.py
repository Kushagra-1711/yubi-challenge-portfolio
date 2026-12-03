"""CLI entrypoint for the Autonomous Portfolio Management System."""

from __future__ import annotations

import argparse
import json
import sys

from .clients import N_CLIENTS
from .engine import PortfolioEngine
from .market import TRADING_DAYS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run 2-year Autonomous Portfolio Management simulation.")
    parser.add_argument("--clients", type=int, default=N_CLIENTS, help="Number of client accounts (default: 50)")
    parser.add_argument("--days", type=int, default=TRADING_DAYS, help="Trading days to simulate (default: 504)")
    parser.add_argument("--seed", type=int, default=42, help="Deterministic RNG seed (default: 42)")
    args = parser.parse_args(argv)

    engine = PortfolioEngine()
    res = engine.run(n_clients=args.clients, n_days=args.days, seed=args.seed)

    report = {
        "config": {
            "clients": res.n_clients,
            "trading_days": res.n_days,
            "account_days": res.n_clients * res.n_days,
            "seed": res.seed,
        },
        "execution": {
            "total_proposals": res.total_proposals,
            "approved": res.approved_count,
            "clipped": res.clipped_count,
            "rejected": res.rejected_count,
            "total_fills": res.total_fills,
        },
        "invariants": {
            "compliance_breaches": res.compliance_breaches,
            "unbalanced_journals": res.unbalanced_journals,
            "audit_chain_valid": res.audit_chain_valid,
            "audit_events_count": res.audit_events_count,
            "audit_head_sha256": res.ledger.audit_head,
        },
        "performance": {
            "elapsed_seconds": round(res.elapsed_seconds, 4),
            "p50_tick_ms": round(res.p50_tick_ms, 4),
            "p99_tick_ms": round(res.p99_tick_ms, 4),
            "mean_return_pct": round(res.mean_return_pct, 4),
            "mean_annualized_sharpe": round(res.mean_sharpe, 4),
            "worst_drawdown_pct": round(res.worst_drawdown_pct, 4),
        },
    }

    print(json.dumps(report, indent=2))

    if res.compliance_breaches > 0 or res.unbalanced_journals > 0 or not res.audit_chain_valid:
        print("FATAL: One or more system invariants failed.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())