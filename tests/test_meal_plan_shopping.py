"""Tests for adding a meal-plan window's shortfall to the shopping list.

The fake serves what Grocy serves: one hidden ``mealplan-day`` recipe per planned day, whose
resolved positions already carry each planned recipe at its servings and each planned product.
"""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest
import respx

from grocy_mcp.client import GrocyClient
from grocy_mcp.core.meal_plan import meal_plan_shopping

GRAMS, PIECE, PACK = 1, 2, 3


class FakeGrocy:
    """Serves Grocy's meal-plan and shopping-list objects and keeps the list it is given."""

    def __init__(self, mock_api) -> None:
        self.recipes: list[dict] = []
        self.positions: list[dict] = []
        self.unchecked_position_ids: set[int] = set()
        self.stock: dict[int, float] = {}
        self.shopping_list: list[dict] = []
        self.products = {
            6: {"id": 6, "name": "Chicken breast", "qu_id_stock": GRAMS, "qu_id_purchase": GRAMS},
            48: {"id": 48, "name": "Cheddar", "qu_id_stock": GRAMS, "qu_id_purchase": PACK},
            70: {"id": 70, "name": "Milk", "qu_id_stock": PIECE, "qu_id_purchase": PIECE},
            110: {"id": 110, "name": "Ketchup", "qu_id_stock": PIECE, "qu_id_purchase": PIECE},
            120: {"id": 120, "name": "Salt", "qu_id_stock": GRAMS, "qu_id_purchase": GRAMS},
        }
        units = [
            {"id": GRAMS, "name": "g", "name_plural": "g"},
            {"id": PIECE, "name": "piece", "name_plural": "pieces"},
            {"id": PACK, "name": "pack", "name_plural": "packs"},
        ]
        mock_api.get("/objects/recipes").mock(
            side_effect=lambda r: self._json(self._where(r, self.recipes))
        )
        mock_api.get("/objects/recipes_pos_resolved").mock(side_effect=self._resolved)
        mock_api.get("/objects/recipes_pos").mock(side_effect=self._unchecked)
        mock_api.get("/objects/products").mock(
            side_effect=lambda r: self._json(list(self.products.values()))
        )
        mock_api.get("/objects/quantity_units").mock(side_effect=lambda r: self._json(units))
        mock_api.get("/objects/shopping_list").mock(
            side_effect=lambda r: self._json(self.shopping_list)
        )
        mock_api.post("/objects/shopping_list").mock(side_effect=self._add_line)
        mock_api.put(url__regex=r"/objects/shopping_list/\d+$").mock(side_effect=self._edit_line)

    @staticmethod
    def _json(body) -> httpx.Response:
        return httpx.Response(200, json=body)

    @staticmethod
    def _where(request: httpx.Request, rows: list[dict]) -> list[dict]:
        """Apply a Grocy ``field=value`` query, as Grocy's object endpoints do."""
        query = request.url.params.get("query[]")
        if query is None:
            return rows
        field, value = query.split("=", 1)
        return [row for row in rows if str(row.get(field)) == value]

    def plan_day(self, recipe_id: int, day: str) -> None:
        self.recipes.append({"id": recipe_id, "name": day, "type": "mealplan-day"})

    def need(
        self,
        recipe_id: int,
        product_id: int,
        amount: float,
        *,
        pos_id: int = 0,
        child_recipe_id: int | None = None,
        only_check_single_unit_in_stock: int = 0,
    ) -> None:
        """Add one resolved position, as Grocy computes it for that recipe."""
        recipe = next(r for r in self.recipes if r["id"] == recipe_id)
        self.positions.append(
            {
                "recipe_id": recipe_id,
                "recipe_pos_id": pos_id,
                "recipe_type": recipe["type"],
                "child_recipe_id": child_recipe_id or recipe_id,
                "is_nested_recipe_pos": int(child_recipe_id not in (None, recipe_id)),
                "product_id": product_id,
                "product_name": self.products[product_id]["name"],
                "recipe_amount": amount,
                "only_check_single_unit_in_stock": only_check_single_unit_in_stock,
            }
        )

    def _resolved(self, request: httpx.Request) -> httpx.Response:
        on_list: dict[int, float] = {}
        for line in self.shopping_list:
            on_list[line["product_id"]] = on_list.get(line["product_id"], 0) + line["amount"]
        rows = []
        for pos in self.positions:
            stock = self.stock.get(pos["product_id"], 0)
            need = pos["recipe_amount"]
            unchecked = pos["recipe_pos_id"] in self.unchecked_position_ids
            rows.append(
                {
                    **pos,
                    "stock_amount": stock,
                    "missing_amount": 0 if unchecked else max(0, need - stock),
                    "amount_on_shopping_list": on_list.get(pos["product_id"], 0),
                }
            )
        return self._json(self._where(request, rows))

    def _unchecked(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("query[]") == "not_check_stock_fulfillment=1"
        return self._json(
            [{"id": i, "not_check_stock_fulfillment": 1} for i in self.unchecked_position_ids]
        )

    def _add_line(self, request: httpx.Request) -> httpx.Response:
        line = json.loads(request.content)
        line["id"] = len(self.shopping_list) + 1
        line.setdefault("shopping_list_id", 1)
        self.shopping_list.append(line)
        return self._json({"created_object_id": line["id"]})

    def _edit_line(self, request: httpx.Request) -> httpx.Response:
        line_id = int(request.url.path.rsplit("/", 1)[1])
        line = next(item for item in self.shopping_list if item["id"] == line_id)
        line.update(json.loads(request.content))
        return httpx.Response(204)

    def listed(self) -> dict[int, float]:
        totals: dict[int, float] = {}
        for line in self.shopping_list:
            totals[line["product_id"]] = totals.get(line["product_id"], 0) + line["amount"]
        return totals


TODAY = date(2026, 12, 14)


@pytest.fixture
def mock_api(base_url):
    with respx.mock(base_url=f"{base_url}/api", assert_all_called=False) as respx_mock:
        yield respx_mock


@pytest.fixture
def grocy(mock_api) -> FakeGrocy:
    return FakeGrocy(mock_api)


@pytest.fixture
async def client(base_url, api_key, mock_api):
    async with GrocyClient(base_url, api_key) as c:
        yield c


async def shop(client, start: str = "2026-12-16", end: str = "2026-12-22") -> str:
    return await meal_plan_shopping(client, start, end, today=TODAY)


async def test_a_recipe_planned_on_two_days_is_needed_twice_at_its_servings(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.plan_day(-11, "2026-12-20")
    grocy.need(-10, 6, 1000, child_recipe_id=7)
    grocy.need(-11, 6, 500, child_recipe_id=7)
    grocy.stock[6] = 600

    await shop(client)

    assert grocy.listed() == {6: 900}


async def test_a_planned_product_is_needed(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 70, 2)
    grocy.stock[70] = 0.5

    result = await shop(client)

    assert grocy.listed() == {70: 1.5}
    assert "Milk" in result


async def test_two_meals_share_one_stock(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.plan_day(-11, "2026-12-18")
    grocy.need(-10, 6, 300, child_recipe_id=7)
    grocy.need(-11, 6, 300, child_recipe_id=59)
    grocy.stock[6] = 400

    await shop(client)

    assert grocy.listed() == {6: 200}


async def test_a_second_run_adds_nothing(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 6, 300, child_recipe_id=7)
    grocy.need(-10, 48, 100, child_recipe_id=7)

    await shop(client)
    result = await shop(client)

    assert grocy.listed() == {6: 300, 48: 100}
    assert len(grocy.shopping_list) == 2
    assert "Nothing to add" in result


async def test_a_line_already_listed_is_raised_rather_than_repeated(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 6, 300, child_recipe_id=7)
    grocy.shopping_list.append({"id": 1, "product_id": 6, "amount": 100, "shopping_list_id": 1})

    await shop(client)

    assert grocy.shopping_list == [{"id": 1, "product_id": 6, "amount": 300, "shopping_list_id": 1}]


async def test_a_new_line_is_in_stock_units_shown_in_the_purchase_unit(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 48, 100, child_recipe_id=7)

    await shop(client)

    assert grocy.shopping_list == [
        {"id": 1, "product_id": 48, "amount": 100, "qu_id": PACK, "shopping_list_id": 1}
    ]


async def test_days_outside_the_window_and_other_hidden_recipes_are_ignored(grocy, client):
    grocy.plan_day(-10, "2026-12-15")
    grocy.plan_day(-11, "2026-12-23")
    grocy.need(-10, 6, 300, child_recipe_id=7)
    grocy.need(-11, 6, 300, child_recipe_id=7)
    grocy.recipes.append({"id": -12, "name": "2026-51", "type": "mealplan-week"})
    grocy.need(-12, 6, 600, child_recipe_id=7)
    grocy.recipes.append({"id": -13, "name": "2026-12-17#28", "type": "mealplan-shadow"})
    grocy.need(-13, 6, 300, child_recipe_id=7)

    result = await shop(client)

    assert grocy.listed() == {}
    assert "Nothing to add" in result


async def test_an_ingredient_not_checked_against_stock_is_not_bought(grocy, client):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 120, 5, pos_id=900, child_recipe_id=7)
    grocy.unchecked_position_ids.add(900)

    await shop(client)

    assert grocy.listed() == {}


async def test_an_ingredient_that_only_needs_some_in_stock_is_bought_when_there_is_none(
    grocy, client
):
    grocy.plan_day(-10, "2026-12-17")
    grocy.plan_day(-11, "2026-12-18")
    grocy.need(-10, 110, 0.5, child_recipe_id=45, only_check_single_unit_in_stock=1)
    grocy.need(-11, 110, 0.5, child_recipe_id=45, only_check_single_unit_in_stock=1)

    await shop(client)

    assert grocy.listed() == {110: 1}


async def test_an_ingredient_that_only_needs_some_in_stock_is_not_bought_when_there_is_some(
    grocy, client
):
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-10, 110, 0.5, child_recipe_id=45, only_check_single_unit_in_stock=1)
    grocy.stock[110] = 0.2

    await shop(client)

    assert grocy.listed() == {}


async def test_stock_a_meal_before_the_window_will_use_does_not_cover_the_window(grocy, client):
    grocy.plan_day(-9, "2026-12-15")
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-9, 6, 400, child_recipe_id=59)
    grocy.need(-10, 6, 500, child_recipe_id=7)
    grocy.stock[6] = 400

    await shop(client)

    assert grocy.listed() == {6: 500}


async def test_a_meal_before_the_window_does_not_take_stock_it_lacks_from_the_window(grocy, client):
    grocy.plan_day(-9, "2026-12-15")
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-9, 6, 400, child_recipe_id=59)
    grocy.need(-10, 6, 500, child_recipe_id=7)
    grocy.stock[6] = 300

    await shop(client)

    assert grocy.listed() == {6: 500}


async def test_meals_planned_before_today_use_no_stock(grocy, client):
    grocy.plan_day(-8, "2026-12-13")
    grocy.plan_day(-10, "2026-12-17")
    grocy.need(-8, 6, 400, child_recipe_id=59)
    grocy.need(-10, 6, 500, child_recipe_id=7)
    grocy.stock[6] = 500

    await shop(client)

    assert grocy.listed() == {}
