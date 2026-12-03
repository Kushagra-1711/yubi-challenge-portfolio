"""Multi-agent portfolio simulation orchestrator and benchmark engine."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass
from decimal import Decimal
from typing import Mapping, Sequence

from .clients import N_CLIENTS, build_clients
from .compliance import asset_restriction_codes, post_trade_violations
from .ledger import ExecutionLedgerAgent, verify_audit_chain
from .market import TRADING_DAYS, UNIVERSE, assets_by_id, regime_for_day, simulate_market
from .models import Asset, ClientIPS, DecisionAction
from .strategy import StrategyAgent


@dataclass(frozen=True)
class AccountSummary:
    client_id: str
    risk_tier: str
    initial_nav: Decimal
    final_nav: Decimal
    total_return_pct: float
    annualized_sharpe: float
    max_drawdown_pct: float
    fills_count: int


@dataclass(frozen=True)
class SimulationResult:
    n_clients: int
    n_days: int
    seed: int
    total_proposals: int
    approved_count: int
    clipped_count: int
    rejected_count: int
    total_fills: int
    compliance_breaches: int
    unbalanced_journals: int
    audit_chain_valid: bool
    audit_events_count: int
    elapsed_seconds: float
    p50_tick_ms: float
    p99_tick_ms: float
    mean_return_pct: float
    mean_sharpe: float
    worst_drawdown_pct: float
    accounts: tuple[AccountSummary, ...]
    ledger: ExecutionLedgerAgent
    clients: tuple[ClientIPS, ...]
    price_path: tuple[dict[str, Decimal], ...]


def _percentile(sorted_values: Sequence[float], pct: float) -> float:
    if not sorted_values:
        return 0.0
    idx = min(len(sorted_values) - 1, max(0, int(math.ceil((pct / 100.0) * len(sorted_values))) - 1))
    return sorted_values[idx]


def _compute_sharpe(nav_series: Sequence[Decimal]) -> float:
    if len(nav_series) < 2:
        return 0.0
    returns = [
        float((nav_series[i] - nav_series[i - 1]) / nav_series[i - 1])
        for i in range(1, len(nav_series))
        if nav_series[i - 1] > 0
    ]
    if len(returns) < 2:
        return 0.0
    mean_r = sum(returns) / len(returns)
    var = sum((r - mean_r) ** 2 for r in returns) / (len(returns) - 1)
    std_r = math.sqrt(var)
    if std_r == 0.0:
        return 0.0
    return (mean_r / std_r) * math.sqrt(252.0)


def _compute_max_drawdown(nav_series: Sequence[Decimal]) -> float:
    if not nav_series:
        return 0.0
    peak = nav_series[0]
    worst = Decimal(0)
    for nav in nav_series:
        if nav > peak:
            peak = nav
        if peak > 0:
            dd = (peak - nav) / peak
            if dd > worst:
                worst = dd
    return float(worst * Decimal(100))


class PortfolioEngine:
    """Coordinates Market, ClientIPS, Strategy, Compliance, and Ledger agents."""

    def __init__(
        self,
        strategy: StrategyAgent | None = None,
        universe: Sequence[Asset] = UNIVERSE,
    ) -> None:
        self.strategy = strategy or StrategyAgent()
        self.universe = tuple(universe)
        self.asset_map: dict[str, Asset] = {a.asset_id: a for a in self.universe}

    def run(
        self,
        n_clients: int = N_CLIENTS,
        n_days: int = TRADING_DAYS,
        seed: int = 42,
        clients: Sequence[ClientIPS] | None = None,
        price_path: Sequence[Mapping[str, Decimal]] | None = None,
    ) -> SimulationResult:
        t0 = time.perf_counter()
        client_list = tuple(clients) if clients is not None else build_clients(n_clients)
        path = tuple(dict(p) for p in price_path) if price_path is not None else simulate_market(seed=seed, n_days=n_days)

        ledger = ExecutionLedgerAgent()
        peak_nav: dict[str, Decimal] = {}
        nav_history: dict[str, list[Decimal]] = {}
        fills_per_client: dict[str, int] = {}

        for ips in client_list:
            ledger.open_account(ips)
            peak_nav[ips.client_id] = ips.initial_cash
            nav_history[ips.client_id] = [ips.initial_cash]
            fills_per_client[ips.client_id] = 0

        total_proposals = 0
        approved_count = 0
        clipped_count = 0
        rejected_count = 0
        compliance_breaches = 0
        tick_latencies_ms: list[float] = []

        for day_index, prices in enumerate(path):
            tick_start = time.perf_counter()
            regime = regime_for_day(day_index)

            for ips in client_list:
                cash, positions = ledger.get_state(ips.client_id)
                current_nav = ledger.mark_nav(ips.client_id, prices)
                if current_nav > peak_nav[ips.client_id]:
                    peak_nav[ips.client_id] = current_nav

                proposals = self.strategy.generate_proposals(
                    day_index=day_index,
                    ips=ips,
                    universe=self.universe,
                    prices=prices,
                    cash=cash,
                    positions=positions,
                    regime=regime,
                    peak_nav=peak_nav[ips.client_id],
                )

                for proposal in proposals:
                    total_proposals += 1
                    asset = self.asset_map[proposal.asset_id]
                    res = ledger.submit(proposal, ips, asset, prices)

                    if res.decision.action is DecisionAction.APPROVE:
                        approved_count += 1
                    elif res.decision.action is DecisionAction.CLIP:
                        clipped_count += 1
                    else:
                        rejected_count += 1

                    if res.fill is not None:
                        fills_per_client[ips.client_id] += 1
                        # Verify zero suitability or post-trade limit breaches immediately after fill.
                        if asset_restriction_codes(ips, asset):
                            compliance_breaches += 1
                        post_cash, post_pos = ledger.get_state(ips.client_id)
                        if post_trade_violations(ips, post_cash, post_pos, prices):
                            compliance_breaches += 1

                end_nav = ledger.mark_nav(ips.client_id, prices)
                nav_history[ips.client_id].append(end_nav)

            tick_latencies_ms.append((time.perf_counter() - tick_start) * 1000.0)

        elapsed = time.perf_counter() - t0
        tick_latencies_ms.sort()

        summaries: list[AccountSummary] = []
        for ips in client_list:
            series = nav_history[ips.client_id]
            init_nav = series[0]
            final_nav = series[-1]
            ret_pct = float(((final_nav - init_nav) / init_nav) * Decimal(100)) if init_nav > 0 else 0.0
            summaries.append(
                AccountSummary(
                    client_id=ips.client_id,
                    risk_tier=ips.risk_tier.value,
                    initial_nav=init_nav,
                    final_nav=final_nav,
                    total_return_pct=ret_pct,
                    annualized_sharpe=_compute_sharpe(series),
                    max_drawdown_pct=_compute_max_drawdown(series),
                    fills_count=fills_per_client[ips.client_id],
                )
            )

        unbalanced = sum(1 for entry in ledger.journal if not entry.balanced)
        chain_ok = verify_audit_chain(ledger.events)

        mean_ret = sum(s.total_return_pct for s in summaries) / len(summaries) if summaries else 0.0
        mean_sharpe = sum(s.annualized_sharpe for s in summaries) / len(summaries) if summaries else 0.0
        worst_dd = max((s.max_drawdown_pct for s in summaries), default=0.0)

        return SimulationResult(
            n_clients=len(client_list),
            n_days=len(path),
            seed=seed,
            total_proposals=total_proposals,
            approved_count=approved_count,
            clipped_count=clipped_count,
            rejected_count=rejected_count,
            total_fills=len(ledger.fills),
            compliance_breaches=compliance_breaches,
            unbalanced_journals=unbalanced,
            audit_chain_valid=chain_ok,
            audit_events_count=len(ledger.events),
            elapsed_seconds=elapsed,
            p50_tick_ms=_percentile(tick_latencies_ms, 50.0),
            p99_tick_ms=_percentile(tick_latencies_ms, 99.0),
            mean_return_pct=mean_ret,
            mean_sharpe=mean_sharpe,
            worst_drawdown_pct=worst_dd,
            accounts=tuple(summaries),
            ledger=ledger,
            clients=client_list,
            price_path=path,
        )