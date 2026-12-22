"""Core stock management functions for Grocy."""

from __future__ import annotations

from grocy_mcp.client import GrocyClient
from grocy_mcp.core.resolve import resolve_location, resolve_product


async def stock_overview(client: GrocyClient) -> str:
    """Return a formatted overview of current stock."""
    items = await client.get_stock()
    if not items:
        return "No stock found."
    lines = ["Current stock:"]
    for item in items:
        product = item.get("product") or {}
        name = product.get("name", f"Product {item.get('product_id')}")
        amount = item.get("amount", 0)
        if item.get("is_aggregated_amount"):
            total = item["amount_aggregated"]
            amount = f"{total}, counting the products under it ({amount} of its own)"
        lines.append(f"  [{item.get('product_id', '?')}] {name} — {amount}")
    return "\n".join(lines)


def _volatile_line(item: dict) -> str:
    product = item.get("product") or {}
    name = product.get("name", f"Product {item.get('product_id')}")
    details = []
    if item.get("amount") is not None:
        details.append(str(item["amount"]))
    if item.get("best_before_date"):
        details.append(f"best before {item['best_before_date']}")
    return f"  {name}" + (f" ({', '.join(details)})" if details else "")


async def stock_expiring(client: GrocyClient) -> str:
    """Return products that are due soon, overdue, expired or below minimum stock."""
    volatile = await client.get_volatile_stock()
    # Grocy < 4.0 called the due-soon list "expiring_products".
    due = volatile.get("due_products") or volatile.get("expiring_products", [])
    sections = [
        ("Due soon:", due),
        ("Overdue (best before date passed):", volatile.get("overdue_products", [])),
        ("Expired:", volatile.get("expired_products", [])),
        ("Missing (below min stock):", volatile.get("missing_products", [])),
    ]

    lines = []
    for heading, items in sections:
        if items:
            lines.append(heading)
            lines.extend(_volatile_line(item) for item in items)

    if not lines:
        return "No expiring, expired, or missing products found."

    return "\n".join(lines)


def _amount_in_stock_unit(info: dict, amount: float) -> str:
    unit = info["quantity_unit_stock"]
    return f"{amount} {unit['name'] if amount == 1 else unit['name_plural']}"


def _own_stock(info: dict) -> str:
    amount = _amount_in_stock_unit(info, info["stock_amount"])
    return f"{amount}, next best before {info.get('next_due_date') or 'unknown'}"


async def _parent_stock_lines(client: GrocyClient, parent: dict) -> list[str]:
    """Describe a parent product's stock with that of each product under it.

    Grocy's stock_amount for a parent leaves its children out.
    """
    children = await client.get_objects("products", f"parent_product_id={parent['product']['id']}")
    total = _amount_in_stock_unit(parent, parent["stock_amount_aggregated"])
    lines = [
        f"  In stock: {total}, counting the products under it",
        f"    Its own stock: {_own_stock(parent)}",
    ]
    for child in children:
        info = await client.get_stock_product(child["id"])
        lines.append(f"    [{child['id']}] {child['name']}: {_own_stock(info)}")
    return lines


async def stock_product_info(client: GrocyClient, product: str) -> str:
    """Return detailed stock information for a specific product."""
    product_id = await resolve_product(client, product)
    info = await client.get_stock_product(product_id)

    product_data = info.get("product") or {}
    name = product_data.get("name", f"Product {product_id}")
    if info.get("has_childs"):
        return "\n".join([f"Product: {name}", *await _parent_stock_lines(client, info)])
    amount = info.get("stock_amount", 0)
    best_before = info.get("next_due_date") or "unknown"

    return f"Product: {name}\n  In stock: {amount}\n  Next best before: {best_before}"


async def stock_add(
    client: GrocyClient,
    product: str,
    amount: float,
    best_before_date: str | None = None,
    location: str | None = None,
    **kwargs,
) -> str:
    """Add stock for a product, optionally with a best-before date (YYYY-MM-DD) and location."""
    product_id = await resolve_product(client, product)
    if best_before_date:
        kwargs["best_before_date"] = best_before_date
    if location:
        kwargs["location_id"] = await resolve_location(client, location)
    await client.add_stock(product_id, amount, **kwargs)
    suffix = f" (best before {best_before_date})" if best_before_date else ""
    where = f" at '{location}'" if location else ""
    return f"Added {amount} of '{product}' to stock{where}{suffix}."


async def stock_consume(client: GrocyClient, product: str, amount: float, **kwargs) -> str:
    """Consume stock for a product."""
    product_id = await resolve_product(client, product)
    await client.consume_stock(product_id, amount, **kwargs)
    return f"Consumed {amount} of '{product}' from stock."


async def stock_transfer(
    client: GrocyClient, product: str, amount: float, from_location: str, to_location: str
) -> str:
    """Transfer stock from one location to another."""
    product_id = await resolve_product(client, product)
    from_id = await resolve_location(client, from_location)
    to_id = await resolve_location(client, to_location)
    await client.transfer_stock(product_id, amount, from_id, to_id)
    return (
        f"Transferred {amount} of '{product}' from location '{from_location}' "
        f"to location '{to_location}'."
    )


async def stock_inventory(client: GrocyClient, product: str, new_amount: float) -> str:
    """Set the stock amount for a product via inventory."""
    product_id = await resolve_product(client, product)
    await client.inventory_stock(product_id, new_amount)
    return f"Inventory updated: '{product}' set to {new_amount}."


async def stock_open(client: GrocyClient, product: str, amount: float = 1.0) -> str:
    """Mark stock as opened for a product."""
    product_id = await resolve_product(client, product)
    await client.open_stock(product_id, amount)
    return f"Opened {amount} of '{product}'."


async def stock_search(client: GrocyClient, query: str) -> str:
    """Search for products by name or barcode."""
    products = await client.get_objects("products")
    query_lower = query.lower()
    matches = [p for p in products if query_lower in p.get("name", "").lower()]

    barcodes = await client.get_objects("product_barcodes")
    barcode_ids = {b["product_id"] for b in barcodes if query_lower in b.get("barcode", "").lower()}
    for p in products:
        if p["id"] in barcode_ids and p not in matches:
            matches.append(p)

    if not matches:
        return f"No products found matching '{query}'."

    lines = [f"Products matching '{query}':"]
    for p in matches:
        lines.append(f"  [{p['id']}] {p.get('name', '?')}")
    return "\n".join(lines)


async def stock_barcode_lookup(client: GrocyClient, barcode: str) -> str:
    """Look up stock information by barcode."""
    info = await client.get_stock_by_barcode(barcode)
    product = info.get("product") or {}
    name = product.get("name", f"Barcode {barcode}")
    if info.get("has_childs"):
        return "\n".join([f"Barcode {barcode}: {name}", *await _parent_stock_lines(client, info)])
    amount = info.get("stock_amount", 0)
    return f"Barcode {barcode}: {name} — {amount} in stock."
