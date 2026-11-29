from rich.console import Console

from conftest import doc
from maven_client.render import newest_first, search_table


def test_newest_first_orders_by_timestamp():
    docs = [
        doc("g", "a", "1.0", timestamp=1000),
        doc("g", "a", "3.0", timestamp=3000),
        doc("g", "a", "2.0", timestamp="2000"),  # XML responses give strings
    ]
    assert [d["v"] for d in newest_first(docs)] == ["3.0", "2.0", "1.0"]


def test_newest_first_puts_undated_last_in_original_order():
    docs = [
        doc("g", "a", "x", timestamp=None),
        doc("g", "a", "old", timestamp=1000),
        doc("g", "a", "y", timestamp=""),
        doc("g", "a", "new", timestamp=2000),
    ]
    assert [d["v"] for d in newest_first(docs)] == ["new", "old", "x", "y"]


def test_newest_first_is_stable_for_ties():
    docs = [doc("g", "a", v, timestamp=1000) for v in ("b", "a", "c")]
    assert [d["v"] for d in newest_first(docs)] == ["b", "a", "c"]


def test_newest_first_does_not_mutate_input():
    docs = [doc("g", "a", "1", timestamp=1), doc("g", "a", "2", timestamp=2)]
    newest_first(docs)
    assert [d["v"] for d in docs] == ["1", "2"]


def test_search_table_rows_newest_first():
    docs = [
        doc("g", "a", "1.0.0", timestamp=1_000_000_000_000),
        doc("g", "a", "2.0.0", timestamp=1_700_000_000_000),
    ]
    console = Console(record=True, width=120)
    console.print(search_table(docs, 2))
    text = console.export_text()
    assert text.index("2.0.0") < text.index("1.0.0")
