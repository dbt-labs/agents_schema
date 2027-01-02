"""Seeded synthetic SaaS data for the AGENTS schema eval.

`generate(seed)` is a pure function: the same seed always gives the same rows, and nothing here touches a
database. The data is shaped so that business definitions matter (see evals/DESIGN.md, section 4):

* test and soft-deleted customers, and internal support tickets, that a naive query would count;
* void invoices and refunds, so "revenue" has several plausible values;
* subscriptions in `paused` and `grace` states, with several row versions each (a replacing table);
* synthetic `healthcheck` usage events;
* a fiscal year that starts in February.

Everything is dated relative to `AS_OF`, not the wall clock, so answers never change.
"""
from __future__ import annotations

import datetime as dt
import random
from dataclasses import dataclass

__all__ = ["AS_OF", "DEFAULT_SEED", "TABLES", "TableData", "generate"]

AS_OF = dt.date(2026, 6, 30)  # the last day of data; "now" for every question
DEFAULT_SEED = 20260630
HISTORY_START = dt.date(2023, 1, 1)

# (plan_id, name, tier, monthly price in cents)
PLANS = [
    (1, "Starter", "starter", 4_900),
    (2, "Growth", "growth", 19_900),
    (3, "Scale", "scale", 49_900),
    (4, "Enterprise", "enterprise", 149_900),
]
SEGMENTS = ["smb", "mid_market", "enterprise"]
COUNTRIES = ["US", "GB", "DE", "FR", "CA", "AU", "IN", "BR"]
EVENT_TYPES = ["api_call", "export", "login", "healthcheck"]
CHANNELS = ["email", "chat", "phone"]
PRIORITIES = ["low", "normal", "high", "urgent"]


@dataclass(frozen=True)
class TableData:
    """One raw table: its ClickHouse DDL pieces and its rows."""

    name: str
    columns: tuple[tuple[str, str], ...]  # (column name, ClickHouse type)
    engine: str
    order_by: str
    rows: list[tuple]

    @property
    def column_names(self) -> list[str]:
        return [name for name, _ in self.columns]

    def create_sql(self, database: str) -> str:
        cols = ", ".join(f"`{name}` {ctype}" for name, ctype in self.columns)
        return f"CREATE TABLE {database}.{self.name} ({cols}) ENGINE = {self.engine} ORDER BY {self.order_by}"


TABLES = (
    "customers",
    "plans",
    "subscriptions",
    "invoices",
    "payments",
    "refunds",
    "usage_events",
    "support_tickets",
)


def _month_starts(start: dt.date, end: dt.date) -> list[dt.date]:
    out, cur = [], dt.date(start.year, start.month, 1)
    while cur <= end:
        out.append(cur)
        cur = dt.date(cur.year + (cur.month == 12), cur.month % 12 + 1, 1)
    return out


def _add_months(d: dt.date, months: int) -> dt.date:
    index = d.year * 12 + (d.month - 1) + months
    return dt.date(index // 12, index % 12 + 1, 1)


def _stamp(rng: random.Random, day: dt.date) -> dt.datetime:
    return dt.datetime.combine(day, dt.time(rng.randint(0, 23), rng.randint(0, 59), rng.randint(0, 59)))


def generate(seed: int = DEFAULT_SEED, customers: int = 2_000) -> dict[str, TableData]:
    rng = random.Random(seed)
    span_days = (AS_OF - HISTORY_START).days

    # --- customers -----------------------------------------------------------------------------
    customer_rows: list[tuple] = []
    for cid in range(1, customers + 1):
        created = HISTORY_START + dt.timedelta(days=rng.randint(0, span_days - 60))
        is_test = rng.random() < 0.04
        name = f"Test Co {cid:04d}" if is_test else f"Customer {cid:04d}"
        deleted = 1 if rng.random() < 0.03 else 0
        customer_rows.append(
            (cid, name, rng.choices(SEGMENTS, weights=[6, 3, 1])[0], rng.choice(COUNTRIES), 1 if is_test else 0, created, deleted)
        )
    created_of = {r[0]: r[5] for r in customer_rows}

    # --- subscriptions (several versions per subscription) ---------------------------------------
    subscription_rows: list[tuple] = []
    live_spans: list[tuple[int, int, int, dt.date, dt.date]] = []  # (sub_id, customer_id, plan_id, start, end)
    sub_id = 0
    for cid in range(1, customers + 1):
        for _ in range(rng.choices([1, 2], weights=[7, 3])[0]):
            sub_id += 1
            plan = rng.choices(PLANS, weights=[5, 4, 2, 1])[0]
            start = created_of[cid] + dt.timedelta(days=rng.randint(0, 45))
            if start > AS_OF:
                start = AS_OF
            canceled = rng.random() < 0.30
            end = None
            if canceled:
                end = min(AS_OF, start + dt.timedelta(days=rng.randint(60, 700)))
                if end <= start:
                    end = None
                    canceled = False
            # Version history: created as active; some go through paused or grace; the last version decides.
            final_status = "canceled" if canceled else rng.choices(["active", "paused", "grace"], weights=[80, 10, 10])[0]
            history = ["active"] if final_status == "active" else ["active", final_status]
            if rng.random() < 0.2 and final_status != "active":
                history = ["active", "grace", final_status] if final_status != "grace" else history
            deleted = 1 if rng.random() < 0.02 else 0
            for version, status in enumerate(history, start=1):
                subscription_rows.append(
                    (sub_id, cid, plan[0], status, start, end if status == "canceled" else None, deleted, version)
                )
            live_spans.append((sub_id, cid, plan[0], start, end or AS_OF))
    price_of = {p[0]: p[3] for p in PLANS}

    # --- invoices, payments, refunds (monthly per subscription span) ---------------------------------
    invoice_rows: list[tuple] = []
    payment_rows: list[tuple] = []
    refund_rows: list[tuple] = []
    inv_id = pay_id = ref_id = 0
    for sid, cid, plan_id, start, end in live_spans:
        for month in _month_starts(start, end):
            issued = max(month, start)
            if issued > end or issued > AS_OF:
                continue
            inv_id += 1
            gross = price_of[plan_id]
            discount = int(gross * rng.choice([0, 0, 0, 0.05, 0.10, 0.20]))
            roll = rng.random()
            status = "void" if roll < 0.03 else ("open" if (roll < 0.07 and issued >= _add_months(AS_OF.replace(day=1), -1)) else "paid")
            deleted = 1 if rng.random() < 0.01 else 0
            invoice_rows.append((inv_id, cid, sid, issued, gross, discount, status, deleted))
            if status == "paid":
                pay_id += 1
                paid_day = min(AS_OF, issued + dt.timedelta(days=rng.randint(0, 20)))
                payment_rows.append((pay_id, inv_id, _stamp(rng, paid_day), gross - discount, rng.choice(["card", "ach", "wire"])))
                if rng.random() < 0.05:
                    ref_id += 1
                    refunded = min(AS_OF, paid_day + dt.timedelta(days=rng.randint(1, 30)))
                    amount = rng.choice([(gross - discount), (gross - discount) // 2])
                    refund_rows.append((ref_id, inv_id, _stamp(rng, refunded), amount))

    # --- usage events -------------------------------------------------------------------------------
    usage_rows: list[tuple] = []
    for ev_id in range(1, customers * 30 + 1):
        cid = rng.randint(1, customers)
        day = created_of[cid] + dt.timedelta(days=rng.randint(0, max(1, (AS_OF - created_of[cid]).days)))
        if day > AS_OF:
            day = AS_OF
        event_type = rng.choices(EVENT_TYPES, weights=[55, 10, 20, 15])[0]
        usage_rows.append((ev_id, cid, _stamp(rng, day), rng.randint(1, 50), event_type))

    # --- support tickets ---------------------------------------------------------------------------------
    ticket_rows: list[tuple] = []
    for tid in range(1, customers * 3 + 1):
        cid = rng.randint(1, customers)
        day = created_of[cid] + dt.timedelta(days=rng.randint(0, max(1, (AS_OF - created_of[cid]).days)))
        if day > AS_OF:
            day = AS_OF
        opened = _stamp(rng, day)
        closed = None
        if rng.random() < 0.85:
            closed = min(dt.datetime.combine(AS_OF, dt.time(23, 59, 59)), opened + dt.timedelta(hours=rng.randint(1, 240)))
        status = "closed" if closed else "open"
        ticket_rows.append(
            (tid, cid, opened, closed, rng.choices(PRIORITIES, weights=[3, 8, 3, 1])[0], status, rng.choice(CHANNELS), 1 if rng.random() < 0.08 else 0)
        )

    def table(name, columns, engine, order_by, rows):
        return TableData(name, tuple(columns), engine, order_by, rows)

    return {
        "customers": table(
            "customers",
            [("customer_id", "UInt32"), ("name", "String"), ("segment", "String"), ("country", "String"),
             ("is_test", "UInt8"), ("created_at", "Date"), ("_fivetran_deleted", "UInt8")],
            "MergeTree", "customer_id", customer_rows,
        ),
        "plans": table(
            "plans",
            [("plan_id", "UInt8"), ("name", "String"), ("tier", "String"), ("monthly_price_cents", "UInt32")],
            "MergeTree", "plan_id", [tuple(p) for p in PLANS],
        ),
        "subscriptions": table(
            "subscriptions",
            [("subscription_id", "UInt32"), ("customer_id", "UInt32"), ("plan_id", "UInt8"), ("status", "String"),
             ("started_at", "Date"), ("ended_at", "Nullable(Date)"), ("_fivetran_deleted", "UInt8"), ("_version", "UInt32")],
            "ReplacingMergeTree(_version)", "subscription_id", subscription_rows,
        ),
        "invoices": table(
            "invoices",
            [("invoice_id", "UInt32"), ("customer_id", "UInt32"), ("subscription_id", "UInt32"), ("issued_at", "Date"),
             ("amount_gross_cents", "UInt32"), ("discount_cents", "UInt32"), ("status", "String"), ("_fivetran_deleted", "UInt8")],
            "MergeTree", "invoice_id", invoice_rows,
        ),
        "payments": table(
            "payments",
            [("payment_id", "UInt32"), ("invoice_id", "UInt32"), ("paid_at", "DateTime"), ("amount_cents", "UInt32"), ("method", "String")],
            "MergeTree", "payment_id", payment_rows,
        ),
        "refunds": table(
            "refunds",
            [("refund_id", "UInt32"), ("invoice_id", "UInt32"), ("refunded_at", "DateTime"), ("amount_cents", "UInt32")],
            "MergeTree", "refund_id", refund_rows,
        ),
        "usage_events": table(
            "usage_events",
            [("event_id", "UInt32"), ("customer_id", "UInt32"), ("occurred_at", "DateTime"), ("units", "UInt16"), ("event_type", "String")],
            "MergeTree", "event_id", usage_rows,
        ),
        "support_tickets": table(
            "support_tickets",
            [("ticket_id", "UInt32"), ("customer_id", "UInt32"), ("opened_at", "DateTime"), ("closed_at", "Nullable(DateTime)"),
             ("priority", "String"), ("status", "String"), ("channel", "String"), ("is_internal", "UInt8")],
            "MergeTree", "ticket_id", ticket_rows,
        ),
    }
