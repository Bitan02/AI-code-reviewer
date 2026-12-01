import sqlite3

import pytest

from shop.db import init
from shop.orders import create_order, get_order


@pytest.fixture
def conn() -> sqlite3.Connection:
    c = sqlite3.connect(":memory:")
    c.row_factory = sqlite3.Row
    init(c)
    return c


def test_create_and_get(conn: sqlite3.Connection) -> None:
    order = create_order(conn, "asha", 1250)
    assert get_order(conn, order.id) == order


def test_negative_total_rejected(conn: sqlite3.Connection) -> None:
    with pytest.raises(ValueError):
        create_order(conn, "asha", -1)
