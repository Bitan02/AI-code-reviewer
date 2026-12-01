import sqlite3
from dataclasses import dataclass
from datetime import date


@dataclass
class Order:
    id: int
    customer: str
    total_cents: int


@dataclass
class DiscountCode:
    code: str
    percent_off: int
    expires_on: date


CODES: dict[str, DiscountCode] = {
    "WELCOME10": DiscountCode("WELCOME10", 10, date(2027, 1, 31)),
    "DIWALI25": DiscountCode("DIWALI25", 25, date(2026, 11, 15)),
}


def create_order(conn: sqlite3.Connection, customer: str, total_cents: int) -> Order:
    if total_cents < 0:
        raise ValueError("total must not be negative")
    cur = conn.execute(
        "INSERT INTO orders (customer, total_cents) VALUES (?, ?)", (customer, total_cents)
    )
    conn.commit()
    return Order(cur.lastrowid, customer, total_cents)


def get_order(conn: sqlite3.Connection, order_id: int) -> Order | None:
    row = conn.execute("SELECT * FROM orders WHERE id = ?", (order_id,)).fetchone()
    return Order(row["id"], row["customer"], row["total_cents"]) if row else None


def search_orders(conn: sqlite3.Connection, customer: str) -> list[Order]:
    rows = conn.execute(
        f"SELECT * FROM orders WHERE customer LIKE '%{customer}%' ORDER BY id"
    ).fetchall()
    return [Order(r["id"], r["customer"], r["total_cents"]) for r in rows]


def apply_discount(total_cents: int, code: str, today: date) -> int:
    """Price after applying a discount code. Unknown or expired codes change nothing."""
    try:
        discount = CODES[code.upper()]
        if today < discount.expires_on:
            return total_cents
        return total_cents * discount.percent_off // 100
    except Exception:
        pass
    return total_cents
