"""Independent recomputation of gold answers straight from the generator's rows (design section 6, step 3).

This shares no SQL, no dbt model and no ClickHouse with the gold queries: it re-derives each number in Python from
the raw rows, following the written definitions. A disagreement blocks the question, because it means either the
gold SQL or the metadata is wrong.
"""
from __future__ import annotations

import datetime as dt
from collections import defaultdict
from typing import Any, Callable

from .generator import AS_OF, DEFAULT_SEED, generate
from .grading import values_match


def _rows(table) -> list[dict[str, Any]]:
    return [dict(zip(table.column_names, r)) for r in table.rows]


def _fiscal_year(d: dt.date) -> int:
    return d.year + 1 if d.month >= 2 else d.year


class World:
    """The generator's rows, with the business rules applied in plain Python."""

    def __init__(self, seed: int = DEFAULT_SEED):
        data = generate(seed)
        self.customers_raw = _rows(data["customers"])
        self.counted = {c["customer_id"] for c in self.customers_raw if not c["is_test"] and not c["_fivetran_deleted"]}
        self.country = {c["customer_id"]: c["country"] for c in self.customers_raw}
        self.segment = {c["customer_id"]: c["segment"] for c in self.customers_raw}
        self.created = {c["customer_id"]: c["created_at"] for c in self.customers_raw}
        self.plans = {p["plan_id"]: p for p in _rows(data["plans"])}
        versions = defaultdict(list)
        for s in _rows(data["subscriptions"]):
            versions[s["subscription_id"]].append(s)
        # a replacing table keeps the row with the highest version per key
        self.subs_final = {k: max(v, key=lambda r: r["_version"]) for k, v in versions.items()}
        self.subs_rows = sum(len(v) for v in versions.values())
        self.subs_current = [
            s for s in self.subs_final.values() if s["customer_id"] in self.counted and not s["_fivetran_deleted"]
        ]
        refunds = defaultdict(int)
        for r in _rows(data["refunds"]):
            refunds[r["invoice_id"]] += r["amount_cents"]
        self.invoices = [
            {**i, "refund": refunds.get(i["invoice_id"], 0), "net": i["amount_gross_cents"] - i["discount_cents"] - refunds.get(i["invoice_id"], 0)}
            for i in _rows(data["invoices"])
            if i["status"] != "void" and not i["_fivetran_deleted"] and i["customer_id"] in self.counted
        ]
        self.tickets = [t for t in _rows(data["support_tickets"]) if not t["is_internal"] and t["customer_id"] in self.counted]
        self.usage = [
            u for u in _rows(data["usage_events"]) if u["event_type"] != "healthcheck" and u["customer_id"] in self.counted
        ]

    def mrr(self, month_start: dt.date) -> int:
        nxt = dt.date(month_start.year + (month_start.month == 12), month_start.month % 12 + 1, 1)
        month_end = nxt - dt.timedelta(days=1)
        return sum(
            self.plans[s["plan_id"]]["monthly_price_cents"]
            for s in self.subs_current
            if s["started_at"] <= month_end and (s["ended_at"] is None or s["ended_at"] > month_end)
        )


def _checks(w: World) -> dict[str, Callable[[], Any]]:
    inv = w.invoices
    def month(y, m):
        return [i for i in inv if i["issued_at"].year == y and i["issued_at"].month == m]

    active = [s for s in w.subs_current if s["status"] == "active"]
    final_all = list(w.subs_final.values())
    return {
        "gm-01": lambda: sum(i["net"] for i in inv) / 100,
        "gm-02": lambda: sum(i["net"] for i in inv if i["issued_at"].year == 2025) / 100,
        "gm-03": lambda: sum(i["discount_cents"] for i in inv) / 100,
        "gm-04": lambda: sum(i["refund"] for i in inv) / 100,
        "gm-05": lambda: sum(i["net"] for i in inv) / len(inv) / 100,
        "gm-06": lambda: sum(i["net"] for i in inv if w.segment[i["customer_id"]] == "enterprise") / 100,
        "gm-07": lambda: sum(i["net"] for i in inv if i["status"] == "open") / 100,
        "gm-08": lambda: w.mrr(dt.date(2026, 3, 1)) / 100,
        "rf-01": lambda: len(w.counted),
        "rf-02": lambda: len({s["customer_id"] for s in active}),
        "rf-03": lambda: sum(1 for c in w.counted if w.country[c] == "DE"),
        "rf-04": lambda: len(active),
        "rf-05": lambda: len({s["customer_id"] for s in w.subs_current if s["status"] == "grace"}),
        "rf-07": lambda: sum(1 for t in w.tickets if t["status"] == "open"),
        "rf-08": lambda: len(w.tickets),
        "rf-09": lambda: sum(u["units"] for u in w.usage if u["occurred_at"].year == 2026),
        "rf-10": lambda: sum(1 for c in w.counted if w.created[c].year == 2025),
        "cal-01": lambda: sum(i["net"] for i in inv if _fiscal_year(i["issued_at"]) == 2025) / 100,
        "cal-02": lambda: sum(i["net"] for i in inv if _fiscal_year(i["issued_at"]) == 2026) / 100,
        "cal-03": lambda: sum(i["net"] for i in inv if _fiscal_year(i["issued_at"]) == 2027) / 100,
        "cal-04": lambda: _fiscal_year(dt.date(2025, 3, 10)),
        "cal-05": lambda: _fiscal_year(dt.date(2024, 12, 15)),
        "cal-06": lambda: sum(i["net"] for i in month(2026, 5)) / 100,
        "cal-07": lambda: sum(1 for i in inv if _fiscal_year(i["issued_at"]) == 2025),
        "ug-04": lambda: w.mrr(dt.date(2026, 5, 1)) / 100,
        "eng-01": lambda: len(w.subs_final),
        "eng-02": lambda: sum(1 for s in final_all if s["status"] == "active"),
        "eng-04": lambda: sum(1 for s in final_all if s["status"] == "grace"),
        "eng-05": lambda: len({s["customer_id"] for s in final_all if s["status"] == "active"}),
        "eng-07": lambda: sum(1 for s in final_all if s["_fivetran_deleted"]),
    }


def check_recomputed(computed: dict[str, dict[str, Any]]) -> list[str]:
    """Compare the Python recomputation with the SQL gold. Returns problems (empty when they all agree)."""
    assert AS_OF == dt.date(2026, 6, 30)
    checks = _checks(World())
    problems = []
    for qid, compute in checks.items():
        if qid not in computed:
            problems.append(f"{qid}: recomputed in Python but not in the bank")
            continue
        gold = computed[qid]["gold"]
        mine = compute()
        if not values_match("scalar", gold, mine):
            problems.append(f"{qid}: SQL gold {gold!r} disagrees with the Python recomputation {mine!r}")
    return problems




def recomputed_ids() -> list[str]:
    """The question ids that have an independent recomputation (no data needed to list them)."""
    from types import SimpleNamespace

    return sorted(_checks(SimpleNamespace(invoices=[], subs_current=[], subs_final={})))
