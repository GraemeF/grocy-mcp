"""Tests for the stock core module."""

from unittest.mock import AsyncMock, patch

import pytest

from grocy_mcp.core.stock import (
    stock_add,
    stock_barcode_lookup,
    stock_consume,
    stock_expiring,
    stock_inventory,
    stock_open,
    stock_overview,
    stock_product_info,
    stock_search,
    stock_transfer,
)


@pytest.fixture
def mock_client():
    client = AsyncMock()
    client.get_stock.return_value = [
        {"product_id": 1, "amount": 3, "product": {"id": 1, "name": "Milk", "location_id": 1}}
    ]
    client.get_volatile_stock.return_value = {
        "expiring_products": [{"product_id": 1, "amount": 3, "product": {"id": 1, "name": "Milk"}}],
        "expired_products": [],
        "missing_products": [],
    }
    client.get_objects.return_value = [
        {"id": 1, "name": "Milk"},
        {"id": 2, "name": "Bread"},
    ]
    client.add_stock.return_value = [{"id": 10}]
    client.consume_stock.return_value = [{"id": 10}]
    return client


async def test_stock_overview(mock_client):
    result = await stock_overview(mock_client)
    assert "Milk" in result
    assert "3" in result


async def test_stock_expiring(mock_client):
    result = await stock_expiring(mock_client)
    assert "Milk" in result


async def test_stock_add(mock_client):
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1) as mock_resolve:
        result = await stock_add(mock_client, "Milk", 2.0)
        mock_resolve.assert_called_once_with(mock_client, "Milk")
        mock_client.add_stock.assert_called_once_with(1, 2.0)
        assert "added" in result.lower() or "milk" in result.lower()


async def test_stock_add_with_best_before_date(mock_client):
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_add(mock_client, "Milk", 2.0, best_before_date="2026-11-20")
        mock_client.add_stock.assert_called_once_with(1, 2.0, best_before_date="2026-11-20")
        assert "2026-11-20" in result


async def test_stock_add_at_named_location(mock_client):
    with (
        patch("grocy_mcp.core.stock.resolve_product", return_value=1),
        patch("grocy_mcp.core.stock.resolve_location", return_value=4) as mock_loc,
    ):
        result = await stock_add(mock_client, "Milk", 2.0, location="Garage fridge")
        mock_loc.assert_called_once_with(mock_client, "Garage fridge")
        mock_client.add_stock.assert_called_once_with(1, 2.0, location_id=4)
        assert "Garage fridge" in result


async def test_stock_consume(mock_client):
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_consume(mock_client, "Milk", 1.0)
        mock_client.consume_stock.assert_called_once_with(1, 1.0)
        assert result


async def test_stock_search(mock_client):
    result = await stock_search(mock_client, "Milk")
    assert "Milk" in result


async def test_stock_product_info(mock_client):
    mock_client.get_stock_product.return_value = {
        "product": {"id": 1, "name": "Milk"},
        "stock_amount": 3,
        "next_due_date": "2026-04-01",
    }
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_product_info(mock_client, "Milk")
        mock_client.get_stock_product.assert_called_once_with(1)
        assert "Milk" in result
        assert "Next best before: 2026-04-01" in result


async def test_stock_product_info_without_a_due_date_says_unknown(mock_client):
    mock_client.get_stock_product.return_value = {
        "product": {"id": 1, "name": "Milk"},
        "stock_amount": 0,
        "next_due_date": None,
    }
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_product_info(mock_client, "Milk")
        assert "Next best before: unknown" in result


WINE = {
    "product": {"id": 275, "name": "Sauvignon blanc and prosecco"},
    "stock_amount": 0,
    "stock_amount_aggregated": 4,
    "has_childs": True,
    "next_due_date": None,
    "quantity_unit_stock": {"name": "Bottle", "name_plural": "Bottles"},
}
SAUVIGNON_BLANC = {
    "product": {"id": 72, "name": "Sauvignon blanc"},
    "stock_amount": 0,
    "stock_amount_aggregated": 0,
    "has_childs": False,
    "next_due_date": None,
    "quantity_unit_stock": {"name": "Bottle", "name_plural": "Bottles"},
}
PROSECCO = {
    "product": {"id": 207, "name": "Prosecco"},
    "stock_amount": 4,
    "stock_amount_aggregated": 4,
    "has_childs": False,
    "next_due_date": "2027-06-30",
    "quantity_unit_stock": {"name": "Bottle", "name_plural": "Bottles"},
}


@pytest.fixture
def wine_client():
    details = {d["product"]["id"]: d for d in (WINE, SAUVIGNON_BLANC, PROSECCO)}
    products = [
        {"id": 275, "name": "Sauvignon blanc and prosecco", "parent_product_id": None},
        {"id": 72, "name": "Sauvignon blanc", "parent_product_id": 275},
        {"id": 207, "name": "Prosecco", "parent_product_id": 275},
    ]

    async def get_objects(entity, query=None):
        assert entity == "products"
        if query is None:
            return products
        field, value = query.split("=")
        return [p for p in products if str(p[field]) == value]

    client = AsyncMock()
    client.get_stock_product.side_effect = lambda product_id: details[product_id]
    client.get_objects.side_effect = get_objects
    client.get_stock_by_barcode.return_value = WINE
    return client


PARENT_STOCK_LINES = """\
  In stock: 4 Bottles, counting the products under it
    Its own stock: 0 Bottles, next best before unknown
    [72] Sauvignon blanc: 0 Bottles, next best before unknown
    [207] Prosecco: 4 Bottles, next best before 2027-06-30"""


async def test_stock_product_info_of_a_parent_counts_each_child(wine_client):
    result = await stock_product_info(wine_client, "275")
    assert result == f"Product: Sauvignon blanc and prosecco\n{PARENT_STOCK_LINES}"


async def test_stock_product_info_of_a_child_gives_its_own_stock(wine_client):
    result = await stock_product_info(wine_client, "207")
    assert result == "Product: Prosecco\n  In stock: 4\n  Next best before: 2027-06-30"


async def test_stock_barcode_lookup_of_a_parent_counts_each_child(wine_client):
    result = await stock_barcode_lookup(wine_client, "123")
    assert result == f"Barcode 123: Sauvignon blanc and prosecco\n{PARENT_STOCK_LINES}"


async def test_stock_overview_of_a_parent_counts_its_children(mock_client):
    mock_client.get_stock.return_value = [
        {
            "product_id": 275,
            "amount": 0,
            "amount_aggregated": 4,
            "is_aggregated_amount": 1,
            "product": {"id": 275, "name": "Sauvignon blanc and prosecco"},
        },
        {
            "product_id": 207,
            "amount": 4,
            "amount_aggregated": 4,
            "is_aggregated_amount": 0,
            "product": {"id": 207, "name": "Prosecco"},
        },
    ]
    assert await stock_overview(mock_client) == (
        "Current stock:\n"
        "  [275] Sauvignon blanc and prosecco — 4, counting the products under it (0 of its own)\n"
        "  [207] Prosecco — 4"
    )


async def test_stock_transfer(mock_client):
    mock_client.transfer_stock.return_value = [{"id": 10}]
    with (
        patch("grocy_mcp.core.stock.resolve_product", return_value=1),
        patch("grocy_mcp.core.stock.resolve_location", side_effect=[3, 2]),
    ):
        result = await stock_transfer(mock_client, "Milk", 1.0, "Pantry", "Fridge")
        mock_client.transfer_stock.assert_called_once_with(1, 1.0, 3, 2)
        assert "Pantry" in result and "Fridge" in result
        assert result


async def test_stock_inventory(mock_client):
    mock_client.inventory_stock.return_value = [{"id": 10}]
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_inventory(mock_client, "Milk", 5.0)
        mock_client.inventory_stock.assert_called_once_with(1, 5.0)
        assert result


async def test_stock_open(mock_client):
    mock_client.open_stock.return_value = [{"id": 10}]
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_open(mock_client, "Milk", 1.0)
        mock_client.open_stock.assert_called_once_with(1, 1.0)
        assert result


async def test_stock_barcode_lookup(mock_client):
    mock_client.get_stock_by_barcode.return_value = {
        "product": {"id": 1, "name": "Milk"},
        "stock_amount": 3,
    }
    result = await stock_barcode_lookup(mock_client, "1234567890")
    mock_client.get_stock_by_barcode.assert_called_once_with("1234567890")
    assert "Milk" in result


async def test_stock_overview_empty(mock_client):
    mock_client.get_stock.return_value = []
    result = await stock_overview(mock_client)
    assert result == "No stock found."


async def test_stock_overview_format(mock_client):
    result = await stock_overview(mock_client)
    assert "Current stock:" in result
    assert "[1] Milk" in result


async def test_stock_expiring_grocy4_keys(mock_client):
    item = {
        "product_id": 2,
        "amount": 1.5,
        "best_before_date": "2026-11-12",
        "product": {"id": 2, "name": "Yoghurt"},
    }
    mock_client.get_volatile_stock.return_value = {
        "due_products": [item],
        "overdue_products": [{**item, "product": {"id": 3, "name": "Cream"}}],
        "expired_products": [{**item, "product": {"id": 4, "name": "Ham"}}],
        "missing_products": [],
    }
    result = await stock_expiring(mock_client)
    assert "Due soon:" in result
    assert "Yoghurt" in result
    assert "Overdue (best before date passed):" in result
    assert "Cream" in result
    assert "Expired:" in result
    assert "Ham" in result
    assert "2026-11-12" in result
    assert "1.5" in result


async def test_stock_expiring_empty(mock_client):
    mock_client.get_volatile_stock.return_value = {
        "due_products": [],
        "overdue_products": [],
        "expired_products": [],
        "missing_products": [],
    }
    result = await stock_expiring(mock_client)
    assert "No expiring, expired, or missing products found." in result


async def test_stock_add_quotes_name(mock_client):
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_add(mock_client, "Milk", 2.0)
        assert "'Milk'" in result


async def test_stock_consume_quotes_name(mock_client):
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_consume(mock_client, "Milk", 1.0)
        assert "'Milk'" in result


async def test_stock_transfer_quotes_names(mock_client):
    mock_client.transfer_stock.return_value = [{"id": 10}]
    with (
        patch("grocy_mcp.core.stock.resolve_product", return_value=1),
        patch("grocy_mcp.core.stock.resolve_location", return_value=2),
    ):
        result = await stock_transfer(mock_client, "Eggs", 3.0, "Pantry", "Fridge")
        assert "'Eggs'" in result
        assert "'Fridge'" in result


async def test_stock_inventory_quotes_name(mock_client):
    mock_client.inventory_stock.return_value = [{"id": 10}]
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_inventory(mock_client, "Milk", 5.0)
        assert "'Milk'" in result


async def test_stock_open_quotes_name(mock_client):
    mock_client.open_stock.return_value = [{"id": 10}]
    with patch("grocy_mcp.core.stock.resolve_product", return_value=1):
        result = await stock_open(mock_client, "Milk", 1.0)
        assert "'Milk'" in result


async def test_stock_search_uses_bracket_ids(mock_client):
    mock_client.get_objects.side_effect = [
        [{"id": 1, "name": "Milk"}, {"id": 2, "name": "Bread"}],
        [],
    ]
    result = await stock_search(mock_client, "Milk")
    assert "[1] Milk" in result


async def test_stock_search_no_results(mock_client):
    mock_client.get_objects.side_effect = [
        [{"id": 1, "name": "Milk"}],
        [],
    ]
    result = await stock_search(mock_client, "Cheese")
    assert "No products found matching 'Cheese'." in result
