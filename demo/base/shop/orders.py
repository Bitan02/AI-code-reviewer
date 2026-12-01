import sqlite3
from dataclasses import dataclass


@dataclass
class Order:
    id: int
    customer: str
    total_cents: int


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
