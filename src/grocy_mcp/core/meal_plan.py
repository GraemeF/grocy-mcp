"""Core meal plan management functions for Grocy."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from grocy_mcp.client import GrocyClient
from grocy_mcp.core.resolve import resolve_recipe


def _meal_plan_section_id(entry: dict) -> int | None:
    for field in ("meal_plan_section_id", "section_id"):
        value = entry.get(field)
        if value is not None:
            return int(value)
    return None


async def meal_plan_list(client: GrocyClient) -> str:
    """Return a formatted list of meal plan entries."""
    entries = await client.get_objects("meal_plan")
    if not entries:
        return "No meal plan entries found."

    recipes = await client.get_objects("recipes")
    sections = await client.get_objects("meal_plan_sections")
    recipe_map = {recipe["id"]: recipe.get("name", f"Recipe {recipe['id']}") for recipe in recipes}
    section_map = {
        section["id"]: section.get("name", f"Section {section['id']}") for section in sections
    }

    entries.sort(key=lambda entry: entry.get("day", ""))

    lines = ["Meal plan:"]
    for entry in entries:
        day = entry.get("day", "?")
        recipe_id = entry.get("recipe_id")
        recipe_name = recipe_map.get(recipe_id, "")
        meal_type = entry.get("type", "")
        note = entry.get("note", "")
        section_name = section_map.get(_meal_plan_section_id(entry))

        parts = [f"  [{entry['id']}] {day}"]
        if meal_type:
            parts.append(f"({meal_type})")
        if recipe_name:
            parts.append(f"— {recipe_name}")
        if section_name:
            parts.append(f"[{section_name}]")
        if note:
            parts.append(f"— {note}")

        lines.append(" ".join(parts))

    return "\n".join(lines)


async def meal_plan_add(
    client: GrocyClient,
    day: str,
    recipe: str | None = None,
    note: str = "",
    meal_type: str = "",
) -> str:
    """Add an entry to the meal plan."""
    data: dict = {"day": day}

    if recipe is not None:
        recipe_id = await resolve_recipe(client, recipe)
        data["recipe_id"] = recipe_id
        data["type"] = meal_type or "recipe"
    else:
        data["type"] = meal_type or "note"

    if note:
        data["note"] = note

    entry_id = await client.create_object("meal_plan", data)
    label = f"recipe '{recipe}'" if recipe else f"note '{note}'"
    return f"Meal plan entry added for {day}: {label} (ID {entry_id})."


async def meal_plan_remove(client: GrocyClient, entry_id: int) -> str:
    """Remove a meal plan entry."""
    await client.delete_object("meal_plan", entry_id)
    return f"Meal plan entry {entry_id} removed."


MEAL_PLAN_DAY_RECIPE = "mealplan-day"
DEFAULT_SHOPPING_LIST_ID = 1


@dataclass
class _ProductNeed:
    """What a span of planned days asks of one product, in its stock unit."""

    name: str
    amount: float = 0.0
    needs_some_in_stock: bool = False


async def _needs_by_product(
    client: GrocyClient, first_day: str | None, last_day: str | None
) -> tuple[dict[int, _ProductNeed], dict[int, float]]:
    """Sum the needs of every planned day from first_day to last_day, inclusive.

    Grocy keeps one hidden recipe per planned day that nests each planned recipe at its
    servings and holds each planned product, so its resolved positions are that day's needs.
    Returns the needs and each product's stock, as Grocy's resolved positions report it.
    """
    day_recipes = await client.get_objects("recipes", f"type={MEAL_PLAN_DAY_RECIPE}")
    day_recipe_ids = {
        recipe["id"]
        for recipe in day_recipes
        if (first_day is None or recipe["name"] >= first_day)
        and (last_day is None or recipe["name"] <= last_day)
    }
    positions = await client.get_objects(
        "recipes_pos_resolved", f"recipe_type={MEAL_PLAN_DAY_RECIPE}"
    )
    unchecked = await client.get_objects("recipes_pos", "not_check_stock_fulfillment=1")
    unchecked_position_ids = {position["id"] for position in unchecked}

    needs: dict[int, _ProductNeed] = {}
    stock: dict[int, float] = {}
    for position in positions:
        if position["recipe_id"] not in day_recipe_ids:
            continue
        if position["recipe_pos_id"] in unchecked_position_ids:
            continue
        product_id = position["product_id"]
        stock[product_id] = float(position.get("stock_amount") or 0)
        need = needs.setdefault(product_id, _ProductNeed(name=position.get("product_name", "")))
        if position.get("only_check_single_unit_in_stock"):
            need.needs_some_in_stock = True
        else:
            need.amount += float(position["recipe_amount"])
    return needs, stock


def _day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


async def meal_plan_shopping(
    client: GrocyClient,
    start_date: str | None = None,
    end_date: str | None = None,
    today: date | None = None,
) -> str:
    """Add what a window of the meal plan needs beyond stock to the shopping list.

    The window's planned recipes, at their servings, and planned products are summed per
    product and netted once against stock and against every shopping list. Stock that the
    meals planned from today up to the day before the window will use does not count. An
    ingredient that only needs some in stock asks for one stock unit when there is none.
    A product already on the default list has its line raised, so a second run adds nothing.

    Args:
        client: The Grocy client.
        start_date: First day of the window (YYYY-MM-DD), or None for no lower bound.
        end_date: Last day of the window (YYYY-MM-DD), or None for no upper bound.
        today: The day stock is counted on; defaults to the current date.
    """
    window_needs, stock = await _needs_by_product(client, start_date, end_date)

    spoken_for: dict[int, float] = {}
    first_day = (today or date.today()).isoformat()
    if start_date is not None and first_day < start_date:
        earlier_needs, earlier_stock = await _needs_by_product(
            client, first_day, _day_before(start_date)
        )
        stock = {**earlier_stock, **stock}
        spoken_for = {product_id: need.amount for product_id, need in earlier_needs.items()}

    shopping_list = await client.get_objects("shopping_list")
    on_list: dict[int, float] = {}
    for line in shopping_list:
        product_id = line.get("product_id")
        if product_id is not None:
            on_list[product_id] = on_list.get(product_id, 0) + float(line.get("amount") or 0)

    shortfall: dict[int, float] = {}
    for product_id, need in window_needs.items():
        available = max(0.0, stock.get(product_id, 0) - spoken_for.get(product_id, 0))
        to_buy = need.amount - available - on_list.get(product_id, 0)
        if need.needs_some_in_stock and available + on_list.get(product_id, 0) <= 0:
            to_buy = max(to_buy, 1.0)
        to_buy = round(to_buy, 2)
        if to_buy > 0:
            shortfall[product_id] = to_buy

    window = f"the meal plan from {start_date or 'its start'} to {end_date or 'its end'}"
    if not shortfall:
        return f"Nothing to add for {window}: stock and the shopping list cover it."

    products = {product["id"]: product for product in await client.get_objects("products")}
    units = {unit["id"]: unit for unit in await client.get_objects("quantity_units")}
    default_list_lines = {
        line["product_id"]: line
        for line in shopping_list
        if line.get("shopping_list_id") == DEFAULT_SHOPPING_LIST_ID and line.get("product_id")
    }

    lines = [f"Added to the shopping list for {window}:"]
    for product_id, amount in sorted(
        shortfall.items(), key=lambda item: window_needs[item[0]].name
    ):
        existing = default_list_lines.get(product_id)
        if existing is not None:
            raised = round(float(existing.get("amount") or 0) + amount, 2)
            await client.update_shopping_list_item(existing["id"], {"amount": raised})
        else:
            await client.create_object(
                "shopping_list",
                {
                    "product_id": product_id,
                    "amount": amount,
                    "qu_id": products[product_id]["qu_id_purchase"],
                    "shopping_list_id": DEFAULT_SHOPPING_LIST_ID,
                },
            )
        unit = units.get(products[product_id]["qu_id_stock"], {})
        unit_name = unit.get("name" if amount == 1 else "name_plural") or unit.get("name", "")
        lines.append(f"  — {window_needs[product_id].name}: {amount:g} {unit_name}".rstrip())

    return "\n".join(lines)


async def meal_plan_summary_data(
    client: GrocyClient,
    start_date: str | None = None,
    end_date: str | None = None,
    section_id: int | None = None,
) -> dict:
    """Return a structured meal-plan summary with recipe and section names."""
    entries = await client.get_objects("meal_plan")
    recipes = await client.get_objects("recipes")
    sections = await client.get_objects("meal_plan_sections")

    if start_date:
        entries = [entry for entry in entries if entry.get("day", "") >= start_date]
    if end_date:
        entries = [entry for entry in entries if entry.get("day", "") <= end_date]
    if section_id is not None:
        entries = [entry for entry in entries if _meal_plan_section_id(entry) == section_id]

    recipe_map = {recipe["id"]: recipe.get("name", f"Recipe {recipe['id']}") for recipe in recipes}
    section_map = {
        section["id"]: section.get("name", f"Section {section['id']}") for section in sections
    }

    result_entries = []
    for entry in sorted(entries, key=lambda item: (item.get("day", ""), item.get("id", 0))):
        current_section_id = _meal_plan_section_id(entry)
        result_entries.append(
            {
                **entry,
                "recipe_name": recipe_map.get(entry.get("recipe_id")),
                "section_name": section_map.get(current_section_id),
            }
        )

    return {
        "window": {"from": start_date, "to": end_date},
        "section_id": section_id,
        "entries": result_entries,
    }


async def meal_plan_summary(
    client: GrocyClient,
    start_date: str | None = None,
    end_date: str | None = None,
    section_id: int | None = None,
) -> str:
    """Return a human-readable meal-plan summary."""
    data = await meal_plan_summary_data(client, start_date, end_date, section_id)
    entries = data["entries"]
    if not entries:
        return "No meal plan entries found for the selected window."

    lines = ["Meal plan summary:"]
    if start_date or end_date:
        lines.append(f"  window: {start_date or 'open'} -> {end_date or 'open'}")
    if section_id is not None:
        lines.append(f"  section_id: {section_id}")
    for entry in entries:
        label = entry.get("recipe_name") or entry.get("note") or entry.get("type") or "entry"
        section_name = entry.get("section_name")
        section_suffix = f" [{section_name}]" if section_name else ""
        lines.append(f"  [{entry.get('id')}] {entry.get('day')} — {label}{section_suffix}")
    return "\n".join(lines)
