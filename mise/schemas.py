"""Response shapes for the API, for the OpenAPI spec and the explorer at /api/docs.

These describe the JSON the routes already send; they don't build it. The routes
still return plain dicts, serialized exactly as before (key order, 2 vs 2.0 and
all), so the phone app and Home Assistant see no change. Each model is attached
to its route as the documented 200 response, not as a response_model, so
FastAPI never re-validates or reshapes the output.

The tests check every response the test suite gets back against these models
(unknown keys fail), and compare every endpoint's JSON with a recording, so the
spec can't drift from what's actually sent.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Tracking = Literal["quantity", "presence", "staple"]
BaseUnit = Literal["g", "ml", "piece"]


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---- shared pieces ------------------------------------------------------------


class Ok(Model):
    ok: bool = Field(description="Always true.")


class Me(Model):
    id: str = Field(description="Mealie user id.")
    name: str
    household_slug: str = Field(description="Mealie household, used for Mealie's own on-hand flag.")


class StockItem(Model):
    """One row of stock: a package or a have/don't mark."""

    id: int
    food_id: str
    quantity: float | None = Field(description="In the food's base unit; null for have/don't foods.")
    location: str | None
    use_by: str | None
    opened: int = Field(description="1 once opened, else 0.")
    created_at: str


class StockChange(Model):
    """One stock row before and after a change. before is null for a new row, after for a removed one."""

    row_id: int
    before: StockItem | None
    after: StockItem | None


class Event(Model):
    """An entry in the activity feed: one change, which can often be undone."""

    id: int
    ts: str
    user: str = Field(description="Who made the change; \"Mise\" for automatic ones.")
    kind: str = Field(description="add, use, set, have, bought, cooked, shortfall, listed, settings or undo.")
    summary: str
    changes: list[StockChange]
    undoes: int | None = Field(description="For an undo, the event it reversed.")
    undone_by: int | None = Field(description="The undo event, once this one is undone.")
    can_undo: bool


class FoodStock(Model):
    """How much of a food there is."""

    food_id: str
    food_name: str
    tracking: Tracking
    base_unit: BaseUnit
    quantity: float | None = Field(description="Total in the base unit, for quantity foods.")
    have: bool
    items: list[StockItem]
    display: str = Field(description="Ready to show: \"2.5 sticks\", \"have\", \"out\", \"always have\".")
    count_unit: str | None = Field(description="What stock is counted in (\"stick\"); null shows the base unit.")
    count_value: float = Field(description="Base units in one count unit, so +/- can step by one.")
    stepper: bool = Field(description="Counted in whole things, so a +/- stepper makes sense.")


class Unit(Model):
    """One of a food's own units: 1 <name> = <amount> <of>."""

    name: str
    amount: float | None = Field(description="Null for a standard unit (gallon).")
    of: str | None
    buy: bool = Field(description="You buy it like this (box, 2 lb bag).")
    recipe: bool = Field(description="Recipes ask for it (stick, clove).")
    default_buy: bool = Field(description="The size a shortfall goes on the shopping list as.")
    plural: str | None


class SavedUnit(Unit):
    converts: bool = Field(description="Whether Mise can turn it into the base unit.")
    relation: str | None = Field(description="\"1 box = 4 sticks\", for display.")


class Starter(Model):
    """The usual units for a common food (butter: bought by the box, counted in sticks)."""

    count_unit: str
    units: list[Unit]
    summary: str


class Settings(Model):
    """How a food is counted."""

    food_id: str
    food_name: str
    tracking: Tracking
    base_unit: BaseUnit
    grams_per_cup: float | None
    grams_per_piece: float | None
    units: list[SavedUnit]
    count_unit: str | None
    min_amount: float | None = Field(description="Running low below this, in the base unit.")
    keep_stocked: bool = Field(
        description="False: only when a recipe needs it. Never low or out on its own; recipes still flag it short.")
    saved: bool = Field(description="False when nothing is stored yet and these are defaults.")
    effective_grams_per_cup: float | None = Field(description="grams_per_cup, or Mise's default for the food.")
    effective_grams_per_piece: float | None
    package_amount: float | None = Field(description="One default buy unit, in the base unit.")
    package_label: str | None = Field(description="The default buy unit's name.")
    package_text: str
    min_text: str
    count_label: str = Field(description="The count unit as a plural label: \"sticks\".")
    starter: Starter | None = Field(description="Usual units for this food, when Mise knows them.")
    uses_starter: bool


class RecipeUnit(Model):
    """A unit your recipes ask for this food in."""

    name: str = Field(description="Mealie unit name; empty for none (\"2 eggs\").")
    label: str
    recipes: int = Field(description="How many recipes use it.")
    converts: bool
    relation: str | None
    own: bool = Field(description="One of the food's own units.")
    unit_label: str


class MealieUnit(BaseModel):
    """A Mealie unit, passed through as Mealie sent it."""

    model_config = ConfigDict(extra="allow")

    id: str | None = None
    name: str | None = None
    pluralName: str | None = None
    abbreviation: str | None = None


class FoodRef(Model):
    id: str
    name: str


# ---- pantry and foods -----------------------------------------------------------


class PantryFood(FoodStock):
    source: Literal["mise", "mealie"] = Field(
        description="mealie when Mise has no record and \"have\" comes from Mealie's on-hand flag.")
    package_label: str | None
    package_amount: float | None
    food_type: str
    food_type_picked: bool = Field(description="False when food_type is Mise's guess from the name.")
    status: Literal["ok", "low", "out"]
    keep_stocked: bool = Field(description="False: only when a recipe needs it, so it stays out of Low / Out.")


class Pantry(Model):
    foods: list[PantryFood]
    types: list[str] = Field(description="Food types in display order, Other last.")


class FoodTypes(Model):
    types: list[str]


class FoodTypeSet(Model):
    food_type: str
    food_type_picked: bool
    types: list[str]


class CreatedFood(Model):
    food_id: str
    food_name: str
    created: bool = Field(description="False when a Mealie food by that name already existed.")


class Removed(Model):
    event: Event
    barcodes: int = Field(description="Barcodes that went with it (or forgot it, when removed).")


class Moved(Model):
    food_id: str
    food_name: str
    created: bool = Field(description="False when a Mealie food by that name already existed.")
    event: Event
    barcodes: int = Field(description="Barcodes that moved with it.")


class Food(Model):
    in_pantry: bool
    barcodes: int
    food_type: str
    food_type_picked: bool
    types: list[str]
    stock: FoodStock
    settings: Settings
    recipe_units: list[RecipeUnit]
    unit_choices: list[str] = Field(description="Standard units to offer when defining one of the food's units.")


class SettingsAndStock(Model):
    settings: Settings
    stock: FoodStock


class StockChanged(Model):
    event: Event
    stock: FoodStock


# ---- recipes --------------------------------------------------------------------


class RecipeSummary(Model):
    id: str | None
    slug: str | None
    name: str | None
    image: str | None


class Recipes(Model):
    recipes: list[RecipeSummary]


class CheckLine(Model):
    """One food the recipe needs, with the ingredients that ask for it summed."""

    food_id: str | None
    food_name: str
    status: Literal["enough", "short", "missing", "staple", "cant_check"]
    tracking: Tracking | None
    reason: str
    need_text: str
    have_text: str
    short_text: str
    need_base: float | None = Field(description="In the food's base unit, for quantity foods.")
    have_base: float | None
    short_base: float | None
    quantity: float = Field(description="What the recipe asked for, scaled.")
    unit: MealieUnit | None
    ingredients: list[str]
    source: Literal["mise", "mealie"]


class RecipeCheck(Model):
    recipe_id: str
    slug: str
    name: str
    servings: float
    recipe_servings: float
    scale: float
    ready: bool = Field(description="Nothing short or missing.")
    counts: dict[str, int] = Field(description="Lines per status.")
    lines: list[CheckLine]


class ShoppingList(Model):
    id: str
    name: str | None


class ShoppingLists(Model):
    lists: list[ShoppingList]
    default: str | None = Field(description="The list to use without asking, if there is one.")


class OnTheList(Model):
    foods: dict[str, list[str]] = Field(description="Food id to Mealie's display text of each unchecked item for it.")
    notes: list[str] = Field(description="Unchecked items not linked to a food, as written.")


class GroceryItem(Model):
    """One line of a shopping list."""

    id: str
    name: str = Field(description="The food, or the line as written.")
    food_id: str | None
    amount: str = Field(description='"2 lb", "1 box", or empty.')
    note: str = Field(description="Empty for a line that isn't linked to a food; its text is the name.")
    checked: bool
    food_type: str = Field(description="What to group it under.")
    in_stock: str | None = Field(description='What the pantry has: "have 3 eggs", "have it", "staple", or null.')
    warning: bool = Field(description="Mise can't convert its unit, so it hasn't been checked against stock.")


class GroceryList(Model):
    items: list[GroceryItem] = Field(description="Still to buy, in food type order.")
    checked: list[GroceryItem] = Field(description="Checked off, newest first.")


class GroceryChange(GroceryList):
    """The list after a change."""

    message: str = Field(description="What went on, for a toast. Empty if the list shows it well enough.")
    undo: list[str] = Field(description="Deleted item ids, for the restore call.")


class GrocerySuggestion(Model):
    food_id: str
    name: str
    amount: str = Field(description="The amount typed in front of the name.")


class GrocerySuggestions(Model):
    foods: list[GrocerySuggestion]


class Shortfall(Model):
    added: int
    updated: int = Field(description="Items Mealie merged into ones already on the list.")
    items: list[str]
    message: str


class Listed(Model):
    added: int
    updated: int = Field(description="Items Mealie merged into ones already on the list.")
    items: list[str] = Field(description="Mealie's display text for each item added or merged into.")
    message: str = Field(description='What went on, for a toast: "Added Egg (1 dozen) to the shopping list".')


# ---- cooking and put-away ---------------------------------------------------------


class Cooked(Model):
    event: Event
    recipe: str
    detail: str
    skipped: list[str] = Field(description="Foods whose amounts couldn't be converted.")


class CookedRecord(Model):
    timeline_event_id: str = Field(description="The Mealie I Made This event.")
    recipe_id: str
    recipe_name: str
    user: str
    event_id: int | None = Field(description="The stock event, for Undo.")
    detail: str
    ts: str
    undone_by: int | None


class UnitProblem(Model):
    food_id: str
    food_name: str
    units: list[str] = Field(description="Units on the shopping list that don't convert for this food.")
    reasons: list[str] = Field(description="What to add to the food's units, one per unit.")
    items: int = Field(description="Shopping list items left untrimmed until it's fixed.")
    since: str


class UnitProblems(Model):
    problems: list[UnitProblem]


class RecentCooked(Model):
    cooked: list[CookedRecord]


class PutAwayItem(Model):
    """A shopping-list item checked off in Mealie, waiting to go into stock."""

    item_id: str
    list_id: str | None
    food_id: str | None
    food_name: str
    display: str
    suggested_amount: float | None = Field(description="In the base unit; null when unknown.")
    suggested_text: str
    status: Literal["pending", "applied", "skipped", "ignored"]
    seen_at: str
    event_id: int | None
    tracking: Tracking | None
    base_unit: BaseUnit | None
    count_label: str | None
    buy_units: list[str]
    needs_amount: bool = Field(description="A quantity food with no suggested amount: ask how much.")


class PutAwayPending(Model):
    items: list[PutAwayItem]
    auto_hours: int = Field(description="Unconfirmed items go in with their suggested amount after this.")


class PutAwayDone(Model):
    event: Event | None = Field(description="Null when everything was skipped.")
    items: list[PutAwayItem] = Field(description="What's still waiting.")


# ---- barcodes -----------------------------------------------------------------


class DecodedBarcodes(Model):
    codes: list[str] = Field(description="Product barcodes found, best first.")


class Barcode(Model):
    code: str
    product_name: str
    brand: str
    quantity_text: str = Field(description="Open Food Facts' own wording.")
    package_text: str
    found: bool = Field(description="Open Food Facts knows the product.")
    off_error: str | None = Field(description="Why Open Food Facts couldn't be asked.")
    matched: bool = Field(description="Mise knows which food this barcode is.")
    food_id: str | None
    food_name: str
    suggestions: list[FoodRef] = Field(description="Likely foods, when not matched.")
    unit_name: str | None
    tracking: Tracking | None = Field(None, description="Only when matched.")
    base_unit: BaseUnit | None = Field(None, description="Only when matched.")
    amount: float | None = Field(None, description="One package in the base unit. Only when matched.")
    amount_text: str | None = Field(None, description="Only when matched.")


class Scanned(Model):
    barcode: Barcode
    event: Event | None = Field(description="Null when add was false.")
    stock: FoodStock
    new_food: bool = Field(description="True when the food had no saved settings before this scan, so it still needs setting up.")


# ---- sync and activity -----------------------------------------------------------


class SyncResult(Model):
    cooked: list[str] = Field(description="Summaries of I Made This deductions made.")
    new_put_away: int
    auto_put_away: str | None
    trimmed: str | None = Field(description="What came off recipes added to a list from Mealie, if anything.")


class HomeAssistantStatus(Model):
    enabled: bool
    connected: bool


class SyncStatus(Model):
    running: bool
    last_error: str | None
    interval: float = Field(description="Seconds between checks.")
    home_assistant: HomeAssistantStatus


class Activity(Model):
    events: list[Event]


class Undone(Model):
    event: Event


# ---- Kroger ---------------------------------------------------------------------


class KrogerStore(Model):
    id: str
    name: str
    address: str


class KrogerStatus(Model):
    configured: bool = Field(description="KROGER_CLIENT_ID and KROGER_CLIENT_SECRET are set.")
    connected: bool = Field(description="A Kroger account is signed in.")
    connected_by: str | None
    store: KrogerStore | None
    callback_path: str = Field(description="Register Mise's address plus this as the Kroger app's redirect URI.")
    cart_url: str


class KrogerConnect(Model):
    url: str = Field(description="Kroger's sign-in page.")


class KrogerStores(Model):
    stores: list[KrogerStore]


class KrogerProduct(Model):
    upc: str
    description: str
    brand: str
    size: str = Field(description="As Kroger writes it: \"16 oz\", \"12 ct\".")
    price: float | None = Field(description="Today's price at your store, on sale or not.")
    regular_price: float | None
    by_weight: bool = Field(description="Priced by weight, so what you pay depends on what the ones you get weigh.")
    each_price: float | None = Field(
        description="What one costs. An estimate from the average weight if by_weight, or null if that's unknown.")
    each_pounds: float | None = Field(description="The average weight of one, for by_weight products.")
    image: str | None
    available: bool = Field(description="In stock for pickup at your store.")


class KrogerProducts(Model):
    products: list[KrogerProduct]


class KrogerSentBy(Model):
    user: str
    ts: str


class KrogerListItem(Model):
    id: str
    quantity: float


class KrogerLine(Model):
    """One food (or line of text) on the shopping list."""

    key: str
    name: str
    list_text: str = Field(description="What the shopping list says.")
    search: str = Field(description="What Mise would search Kroger for.")
    pending: bool = Field(description="False once all of it has been sent.")
    sent: KrogerSentBy | None
    product: KrogerProduct | None
    match: Literal["picked", "scanned", "search"] | None = Field(
        description="picked before, matched from a scanned barcode, or Kroger's first search result.")
    quantity: int = Field(description="Packages to buy.")
    list_items: list[KrogerListItem]


class KrogerOrder(Model):
    lines: list[KrogerLine]


class KrogerOrderVersion(Model):
    version: str


class KrogerPicked(Model):
    quantity: int = Field(description="Packages to buy of the new product.")


class KrogerSent(Model):
    sent: int
    message: str
