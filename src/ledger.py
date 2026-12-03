"""Atomic double-entry ledger, idempotent fills, and a SHA-256 audit chain."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from decimal import ROUND_DOWN, Decimal
from typing import Any, Mapping

from .models import (
    Asset,
    AuditEvent,
    ClientIPS,
    ComplianceDecision,
    DecisionAction,
    Fill,
    OrderProposal,
    Side,
)

GENESIS_HASH = "GENESIS"
FEE_RATE = Decimal("0.0005")
SLIPPAGE_RATE = Decimal("0.0002")
QTY_QUANTUM = Decimal("0.0001")


class AccountingError(RuntimeError):
    """Raised when a fill would break cash, journal, or price integrity."""


@dataclass
class JournalEntry:
    """Balanced debit/credit lines for one fill. Amounts are (account, debit, credit)."""

    order_id: str
    lines: tuple[tuple[str, Decimal, Decimal], ...]

    @property
    def balanced(self) -> bool:
        debits = sum((debit for _, debit, _ in self.lines), Decimal(0))
        credits = sum((credit for _, _, credit in self.lines), Decimal(0))
        return debits == credits


@dataclass(frozen=True)
class SubmitResult:
    duplicate: bool
    decision: ComplianceDecision
    fill: Fill | None


@dataclass
class _Account:
    cash: Decimal
    positions: dict[str, Decimal]


def floor_quantity(quantity: Decimal) -> Decimal:
    if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= 0:
        return Decimal(0)
    units = (quantity / QTY_QUANTUM).to_integral_value(rounding=ROUND_DOWN)
    return units * QTY_QUANTUM


def execution_amounts(side: Side, quantity: Decimal, market_price: Decimal) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    """Return exec price, notional, fee, and signed cash delta.

    Buys pay the slipped price plus fee. Sells receive the slipped price minus fee.
    The function is linear in quantity, so clipping scales exactly.
    """
    if side is Side.BUY:
        exec_price = market_price * (Decimal(1) + SLIPPAGE_RATE)
    else:
        exec_price = market_price * (Decimal(1) - SLIPPAGE_RATE)
    notional = quantity * exec_price
    fee = notional * FEE_RATE
    if side is Side.BUY:
        cash_delta = -(notional + fee)
    else:
        cash_delta = notional - fee
    return exec_price, notional, fee, cash_delta


def journal_for(side: Side, order_id: str, notional: Decimal, fee: Decimal) -> JournalEntry:
    if side is Side.BUY:
        lines = (
            ("Investments", notional, Decimal(0)),
            ("FeeExpense", fee, Decimal(0)),
            ("Cash", Decimal(0), notional + fee),
        )
    else:
        lines = (
            ("Cash", notional - fee, Decimal(0)),
            ("FeeExpense", fee, Decimal(0)),
            ("Investments", Decimal(0), notional),
        )
    entry = JournalEntry(order_id=order_id, lines=lines)
    if not entry.balanced:
        raise AccountingError(f"unbalanced journal for {order_id}")
    return entry


def dec_str(value: Decimal) -> str:
    return format(value, "f")


def _canon(value: Any) -> Any:
    if isinstance(value, Decimal):
        return dec_str(value)
    if isinstance(value, dict):
        return {key: _canon(value[key]) for key in sorted(value)}
    if isinstance(value, (list, tuple)):
        return [_canon(item) for item in value]
    return value


def compute_event_hash(seq: int, event_type: str, payload: Mapping[str, Any], prev_hash: str) -> str:
    body = {
        "event_type": event_type,
        "payload": _canon(dict(payload)),
        "prev_hash": prev_hash,
        "seq": seq,
    }
    raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_audit_chain(events: list[AuditEvent] | tuple[AuditEvent, ...]) -> bool:
    """Recompute the hash chain. Any edit, swap, or dropped record returns False."""
    previous = GENESIS_HASH
    for index, event in enumerate(events):
        if event.seq != index or event.prev_hash != previous:
            return False
        expected = compute_event_hash(event.seq, event.event_type, event.payload, event.prev_hash)
        if expected != event.event_hash:
            return False
        previous = event.event_hash
    return True


def valid_price(price: Decimal) -> bool:
    return isinstance(price, Decimal) and price.is_finite() and price > 0


class ExecutionLedgerAgent:
    """Applies gate-approved orders once and appends them to a hash-chained log.

    The compliance gate is constructed internally. Callers cannot submit a fill
    without a fresh decision from that gate, and a repeated order id cannot fill again.
    """

    def __init__(self) -> None:
        from .compliance import ComplianceGateAgent

        self.gate = ComplianceGateAgent()
        self._accounts: dict[str, _Account] = {}
        self._seen: dict[str, SubmitResult] = {}
        self.fills: list[Fill] = []
        self.journal: list[JournalEntry] = []
        self.events: list[AuditEvent] = []
        self._prev_hash = GENESIS_HASH

    @property
    def audit_head(self) -> str:
        if not self.events:
            return GENESIS_HASH
        return self.events[-1].event_hash

    def open_account(self, ips: ClientIPS) -> None:
        if ips.client_id in self._accounts:
            raise AccountingError(f"account already open: {ips.client_id}")
        self._accounts[ips.client_id] = _Account(cash=ips.initial_cash, positions={})
        self._append(
            "ACCOUNT_OPEN",
            {
                "client_id": ips.client_id,
                "initial_cash": dec_str(ips.initial_cash),
                "risk_tier": ips.risk_tier.value,
            },
        )

    def get_state(self, client_id: str) -> tuple[Decimal, dict[str, Decimal]]:
        account = self._accounts[client_id]
        return account.cash, {asset_id: qty for asset_id, qty in account.positions.items() if qty != 0}

    def mark_nav(self, client_id: str, prices: Mapping[str, Decimal]) -> Decimal:
        cash, positions = self.get_state(client_id)
        total = cash
        for asset_id, quantity in positions.items():
            total += quantity * prices[asset_id]
        return total

    def submit(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        asset: Asset,
        prices: Mapping[str, Decimal],
    ) -> SubmitResult:
        if proposal.order_id in self._seen:
            prior = self._seen[proposal.order_id]
            self._append(
                "DUPLICATE_BLOCKED",
                {"order_id": proposal.order_id, "client_id": proposal.client_id},
            )
            return SubmitResult(duplicate=True, decision=prior.decision, fill=prior.fill)

        if proposal.client_id not in self._accounts:
            decision = self._terminal_reject(proposal.order_id, ("CLIENT_UNKNOWN",), "unknown client")
            result = SubmitResult(False, decision, None)
            self._seen[proposal.order_id] = result
            self._append(
                "ORDER_REJECTED",
                {"order_id": proposal.order_id, "reason_codes": ["CLIENT_UNKNOWN"]},
            )
            return result

        account = self._accounts[proposal.client_id]
        decision = self.gate.evaluate(
            proposal=proposal,
            ips=ips,
            asset=asset,
            prices=prices,
            cash=account.cash,
            positions=account.positions,
        )
        if decision.action in (DecisionAction.APPROVE, DecisionAction.CLIP) and decision.approved_quantity > 0:
            if not self._post_trade_ok(proposal, ips, prices, account, decision.approved_quantity):
                decision = self._terminal_reject(
                    proposal.order_id,
                    ("INTERNAL_SAFETY",),
                    "ledger refused a decision that would breach post-trade limits",
                )

        if decision.action is DecisionAction.REJECT or decision.approved_quantity <= 0:
            result = SubmitResult(False, decision, None)
            self._seen[proposal.order_id] = result
            self._append(
                "ORDER_REJECTED",
                {
                    "order_id": proposal.order_id,
                    "client_id": proposal.client_id,
                    "asset_id": proposal.asset_id,
                    "reason_codes": list(decision.reason_codes),
                    "day_index": proposal.day_index,
                },
            )
            return result

        fill = self._commit(proposal, ips, prices, account, decision)
        result = SubmitResult(False, decision, fill)
        self._seen[proposal.order_id] = result
        return result

    def _post_trade_ok(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        account: _Account,
        quantity: Decimal,
    ) -> bool:
        from .compliance import post_trade_violations

        market_price = prices.get(proposal.asset_id, Decimal(0))
        if not valid_price(market_price):
            return False
        _, _, _, cash_delta = execution_amounts(proposal.side, quantity, market_price)
        positions = dict(account.positions)
        current = positions.get(proposal.asset_id, Decimal(0))
        if proposal.side is Side.BUY:
            positions[proposal.asset_id] = current + quantity
        else:
            positions[proposal.asset_id] = current - quantity
        violations = post_trade_violations(ips, account.cash + cash_delta, positions, prices)
        return not violations

    def _commit(
        self,
        proposal: OrderProposal,
        ips: ClientIPS,
        prices: Mapping[str, Decimal],
        account: _Account,
        decision: ComplianceDecision,
    ) -> Fill:
        del ips
        market_price = prices[proposal.asset_id]
        quantity = decision.approved_quantity
        exec_price, notional, fee, cash_delta = execution_amounts(proposal.side, quantity, market_price)
        if not valid_price(exec_price):
            raise AccountingError("execution price is not positive")
        cash_after = account.cash + cash_delta
        if cash_after < 0:
            raise AccountingError("negative cash blocked at commit")
        current = account.positions.get(proposal.asset_id, Decimal(0))
        if proposal.side is Side.BUY:
            updated_qty = current + quantity
        else:
            updated_qty = current - quantity
            if updated_qty < 0:
                raise AccountingError("short position blocked at commit")
        entry = journal_for(proposal.side, proposal.order_id, notional, fee)
        account.cash = cash_after
        if updated_qty == 0:
            account.positions.pop(proposal.asset_id, None)
        else:
            account.positions[proposal.asset_id] = updated_qty
        fill = Fill(
            order_id=proposal.order_id,
            client_id=proposal.client_id,
            asset_id=proposal.asset_id,
            side=proposal.side,
            quantity=quantity,
            market_price=market_price,
            exec_price=exec_price,
            fee=fee,
            cash_delta=cash_delta,
            cash_after=cash_after,
            day_index=proposal.day_index,
        )
        self.journal.append(entry)
        self.fills.append(fill)
        self._append(
            "ORDER_FILLED",
            {
                "order_id": fill.order_id,
                "client_id": fill.client_id,
                "asset_id": fill.asset_id,
                "side": fill.side.value,
                "quantity": dec_str(fill.quantity),
                "market_price": dec_str(fill.market_price),
                "exec_price": dec_str(fill.exec_price),
                "fee": dec_str(fill.fee),
                "cash_delta": dec_str(fill.cash_delta),
                "cash_after": dec_str(fill.cash_after),
                "action": decision.action.value,
                "day_index": fill.day_index,
            },
        )
        return fill

    def _terminal_reject(self, order_id: str, reason_codes: tuple[str, ...], message: str) -> ComplianceDecision:
        return ComplianceDecision(
            order_id=order_id,
            action=DecisionAction.REJECT,
            approved_quantity=Decimal(0),
            reason_codes=reason_codes,
            message=message,
        )

    def _append(self, event_type: str, payload: dict[str, Any]) -> None:
        canonical = _canon(payload)
        seq = len(self.events)
        digest = compute_event_hash(seq, event_type, canonical, self._prev_hash)
        event = AuditEvent(
            seq=seq,
            event_type=event_type,
            payload=canonical,
            prev_hash=self._prev_hash,
            event_hash=digest,
        )
        self.events.append(event)
        self._prev_hash = digest
