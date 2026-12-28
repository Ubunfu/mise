"""HTTP API and the pantry web app.

Each person signs in with their own Mealie API token (Mealie → Profile → API
Tokens). Mise checks it against Mealie, uses it for that person's Mealie
writes, and records their name in the activity feed.
"""


import hashlib
import html
import logging
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.openapi.docs import get_swagger_ui_html
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.routing import APIRoute
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.concurrency import run_in_threadpool
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import barcodes, foodtypes, listedit, putaway, shop, trim
from . import schemas as api
from .barcodes import OpenFoodFacts
from .check import ListItem, check_recipe, pantry_item, recipe_items, shortfall_items
from .cooking import deduct_recipe, recent_cooked
from .config import Settings, get_settings
from .db import Database
from .homeassistant import HomeAssistantBridge
from .kroger import CALLBACK_PATH, Kroger, KrogerError
from .mealie import MealieClient, MealieError
from .stock import FoodSettings, StockError, StockService
from .sync import Syncer
from .units import FoodUnit, normalize, parse_quantity
from .units import amount_in_base as typed_amount

VERSION = "0.6.0"
STATIC = Path(__file__).parent / "static"
log = logging.getLogger("mise")

API_DESCRIPTION = """\
Pantry quantities for Mealie. The web app uses this same API.

Every call except `/api/health` needs your **Mealie API token** (Mealie → Profile →
API Tokens) as `Authorization: Bearer <token>`. Click **Authorize** to set it here.
Calls made from this page change your real pantry.
"""

# Swagger UI groups operations by tag. Each /api/<first segment> maps to one.
TAGS = {
    "pantry": "Pantry", "foods": "Pantry", "food-types": "Pantry",
    "recipes": "Recipes",
    "shopping-lists": "Shopping list", "shopping-list": "Shopping list", "shopping-items": "Shopping list",
    "cooked": "Cooking and put-away", "put-away": "Cooking and put-away",
    "barcodes": "Barcodes",
    "kroger": "Kroger",
    "activity": "Activity",
    "sync": "Sync", "hooks": "Sync", "unit-problems": "Sync",
    "health": "Status", "me": "Status",
}
TAG_INFO = [
    {"name": "Pantry", "description": "What's in stock and how each food is counted."},
    {"name": "Recipes", "description": "Have-enough checks, and putting shortfalls or single foods on the Mealie shopping list."},
    {"name": "Shopping list", "description": "Reading and changing Mealie's shopping lists. Mealie holds them; Mise keeps no copy."},
    {"name": "Cooking and put-away", "description": "Taking a recipe out of stock, and putting checked-off shopping away."},
    {"name": "Barcodes", "description": "Decoding photos and remembering which food a barcode is."},
    {"name": "Kroger", "description": "Matching the shopping list to Kroger products and adding them to a pickup cart."},
    {"name": "Activity", "description": "The shared feed of changes, with undo."},
    {"name": "Sync", "description": "Checking Mealie for I Made This and checked-off items, and the Mealie notifier hook."},
    {"name": "Status", "description": "Health and who you're signed in as."},
]


# Standard units offered when saying what one of a food's units is.
UNIT_CHOICES = ["tsp", "tbsp", "cup", "fl oz", "pint", "quart", "gallon", "ml", "l",
                "oz", "lb", "g", "kg", "piece"]


class User(BaseModel):
    id: str
    name: str
    household_slug: str
    token: str = Field(exclude=True)


class AddBody(BaseModel):
    amount: float | None = None
    amount_text: str | None = None
    """Typed amount such as "2 lb"; converted to the food's base unit."""
    location: str | None = None
    use_by: str | None = None


class UseBody(BaseModel):
    amount: float | None = None
    amount_text: str | None = None


class SetBody(BaseModel):
    amount: float | None = None
    amount_text: str | None = None


class UnitBody(BaseModel):
    name: str
    amount: float | None = None
    of: str | None = None
    """1 <name> = <amount> <of>: "1 box = 4 stick". No amount for a standard unit (gallon)."""
    buy: bool = False
    recipe: bool = False
    default_buy: bool = False
    plural: str | None = None


class SettingsBody(BaseModel):
    food_name: str = ""
    tracking: str = "presence"
    base_unit: str = "piece"
    """Only used when there's no count unit; otherwise it follows from it."""
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    units: list[UnitBody] | None = None
    """The food's own units. Left out, the saved ones stay."""
    count_unit: str | None = None
    package_text: str | None = None
    """Shorthand for one buy unit, typed: "2 lb", "1 l", "12"."""
    package_label: str | None = None
    min_amount: float | None = None
    min_text: str | None = None
    """Running low below this, typed: "1 lb", "6". Home Assistant's low-stock sensor uses it."""
    keep_stocked: bool | None = None
    """False: only when a recipe needs it (never in Low / Out). Left out, the saved choice stays."""


class KeepStockedBody(BaseModel):
    keep_stocked: bool
    """True: keep it stocked (shows in Low / Out). False: only when a recipe needs it."""


class FoodTypeBody(BaseModel):
    food_type: str | None = None
    """"Baking", or one you make up. Empty goes back to Mise's guess from the name."""


class NewFoodBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    add_to_pantry: bool = False
    """True also lists it in the pantry (as have/don't, out) so it shows up straight away."""


class MoveBody(BaseModel):
    food_id: str | None = None
    """Another Mealie food this really is."""
    name: str | None = Field(None, max_length=200)
    """Or a name: an existing Mealie food with that name, else a new one."""


class PutAwayChoice(BaseModel):
    item_id: str
    amount_text: str | None = None
    skip: bool = False


class PutAwayBody(BaseModel):
    items: list[PutAwayChoice]


class ScanBody(BaseModel):
    food_id: str
    package_text: str | None = None
    """How much is in one package, typed: "500 g", "1 l", "12"."""
    count: int = Field(1, ge=1, le=99)
    add: bool = True
    """False only remembers the barcode (the put-away screen adds it on Done)."""


class ShortfallBody(BaseModel):
    servings: float | None = None
    shopping_list_id: str | None = None


class ListFoodBody(BaseModel):
    shopping_list_id: str | None = None


class AddToListBody(BaseModel):
    text: str = Field("", max_length=300)
    """What to add, such as "2 lb onions" or "paper towels". With food_id, only the amount."""
    food_id: str | None = None


class EditListItemBody(BaseModel):
    """Only what's given changes."""

    checked: bool | None = None
    amount: str | None = Field(None, max_length=100)
    """Such as "3" or "2 lb". Empty takes the amount off."""
    note: str | None = Field(None, max_length=500)
    name: str | None = Field(None, max_length=300)
    """Only for a line that isn't linked to a food."""
    list_id: str | None = None
    """Moves it to this list."""


class RestoreBody(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)


class ListIngredientBody(BaseModel):
    food_id: str | None = None
    """The recipe's food to add, in the amount the recipe calls for."""
    text: str | None = Field(None, max_length=500)
    """Or an ingredient not linked to a food, added as written."""
    servings: float | None = None
    shopping_list_id: str | None = None


class KrogerConnectBody(BaseModel):
    origin: str
    """The address Mise is open at, such as https://nas.example.ts.net:9926. Kroger sends you back there."""


class KrogerStoreBody(BaseModel):
    store_id: str


class KrogerProductBody(BaseModel):
    upc: str = Field(pattern=r"^\d{13}$")
    description: str = Field("", max_length=300)
    size: str = Field("", max_length=100)
    each_pounds: float | None = Field(None, gt=0, le=1000)
    """Size and weight are only for working out how many to buy; not saved."""


class KrogerPickBody(BaseModel):
    key: str = Field(pattern=r"^(food|text):.", max_length=600)
    """The line's key, from the order."""
    product: KrogerProductBody
    shopping_list_id: str


class KrogerListItem(BaseModel):
    id: str
    quantity: float


class KrogerLineBody(BaseModel):
    name: str = Field(max_length=500)
    upc: str = Field(pattern=r"^\d{13}$")
    quantity: int = Field(ge=1, le=shop.MAX_PACKAGES)
    """How many packages."""
    list_items: list[KrogerListItem]
    """The Mealie items this covers, as the order gave them."""
    again: bool = False
    """True to add something that was already sent."""


class KrogerSendBody(BaseModel):
    lines: list[KrogerLineBody]


REVALIDATE = {"Cache-Control": "no-cache"}
"""Browsers may keep a copy but must check it's current: a page and a stylesheet from different versions don't fit."""


class WebFiles(StaticFiles):
    def file_response(self, *args: Any, **kwargs: Any) -> Any:
        response = super().file_response(*args, **kwargs)
        response.headers.update(REVALIDATE)
        return response


def index_html() -> str:
    """The app's page, linking its files by content, so a copy kept from an older version is never used."""
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    for name in ("styles.css", "app.js"):
        digest = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:12]
        page = page.replace(f'"/static/{name}"', f'"/static/{name}?v={digest}"')
    return page


def returns(model: type[BaseModel]) -> dict[str, Any]:
    """Document a route's 200 response as `model` without serializing through it.

    The route's dict goes out exactly as built; see mise/schemas.py.
    """
    return {"response_model": None, "responses": {200: {"model": model, "description": model.__doc__ or "OK"}}}


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    mealie: MealieClient | None = None,
    start_sync: bool | None = None,
    off: OpenFoodFacts | None = None,
    kroger: Kroger | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    db = db or Database(settings.db_path)
    if mealie is None:
        if not settings.mealie_verify_tls and not settings.mealie_ca_file:
            log.warning("MEALIE_VERIFY_TLS=false: accepting any certificate from %s", settings.mealie_url)
        mealie = MealieClient(settings.mealie_url, settings.mealie_token, verify=settings.mealie_verify)
    stock = StockService(db)
    off = off or OpenFoodFacts()
    kroger = kroger or Kroger(db, settings.kroger_client_id, settings.kroger_client_secret)
    kroger_lock = threading.Lock()
    sessions: dict[str, tuple[float, User]] = {}
    syncer = Syncer(stock, mealie, interval=settings.poll_seconds or 60, trim_lists=settings.trim_lists)
    syncer.on_shopping_items.append(lambda items: shop.forget_finished(stock, items))
    if start_sync is None:
        start_sync = bool(settings.mealie_token) and settings.poll_seconds > 0
        if not settings.mealie_token:
            log.warning("MEALIE_TOKEN isn't set, so Mise won't notice “I Made This” or checked-off items")

    bridge: HomeAssistantBridge | None = None
    if settings.mqtt_host:

        def food_names() -> dict[str, str]:
            return {f["id"]: f.get("name", "") for f in mealie.foods()}

        bridge = HomeAssistantBridge(
            stock,
            host=settings.mqtt_host,
            port=settings.mqtt_port,
            username=settings.mqtt_username,
            password=settings.mqtt_password,
            tls=settings.mqtt_tls,
            discovery_prefix=settings.mqtt_discovery_prefix,
            topic=settings.mqtt_topic,
            version=VERSION,
            food_names=food_names if settings.mealie_token else None,
            shopping_lists=mealie.shopping_lists,
            # The list comes from the Mealie poller, so only when it runs.
            shopping_list=bool(start_sync),
            sync_now=syncer.poke,
        )
        syncer.on_shopping_items.append(bridge.set_shopping_items)

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        if start_sync:
            syncer.start()
        if bridge:
            bridge.start()
        yield
        syncer.stop()
        if bridge:
            bridge.stop()

    app = FastAPI(
        title="Mise",
        version=VERSION,
        description=API_DESCRIPTION,
        openapi_tags=TAG_INFO,
        # Under /api so the web app's catch-all route never shadows them; docs are self-hosted below.
        openapi_url="/api/openapi.json",
        docs_url=None,
        redoc_url=None,
        lifespan=lifespan,
    )
    app.state.db, app.state.stock, app.state.mealie, app.state.syncer = db, stock, mealie, syncer
    app.state.homeassistant = bridge

    @app.exception_handler(StockError)
    def _stock_error(_: Request, exc: StockError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(MealieError)
    def _mealie_error(_: Request, exc: MealieError):
        status = 404 if exc.status == 404 else 502
        return JSONResponse({"detail": str(exc)}, status_code=status)

    # ---- auth ------------------------------------------------------------

    bearer = HTTPBearer(auto_error=False, scheme_name="MealieToken",
                        description="Your Mealie API token (Mealie → Profile → API Tokens).")

    def current_user(creds: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> User:
        if not creds or not creds.credentials.strip():
            raise HTTPException(401, "Sign in with your Mealie API token")
        token = creds.credentials.strip()
        key = hashlib.sha256(token.encode()).hexdigest()
        hit = sessions.get(key)
        if hit and hit[0] > time.monotonic():
            return hit[1]
        try:
            me = mealie.with_token(token).me()
        except MealieError as e:
            if e.status in (401, 403):
                raise HTTPException(401, "Mealie didn't accept that token") from e
            raise
        user = User(
            id=str(me["id"]),
            name=me.get("fullName") or me.get("username") or "someone",
            household_slug=me.get("householdSlug") or "",
            token=token,
        )
        sessions[key] = (time.monotonic() + settings.session_cache_seconds, user)
        # Remember names so "I Made This" deductions say who cooked.
        with db.tx() as conn:
            conn.execute("INSERT OR REPLACE INTO person (id, name) VALUES (?, ?)", (user.id, user.name))
        return user

    UserDep = Annotated[User, Depends(current_user)]

    def as_user(user: User) -> MealieClient:
        return mealie.with_token(user.token)

    # ---- helpers ---------------------------------------------------------

    def amount_in_base(food_id: str, food_name: str, amount: float | None, text: str | None) -> float | None:
        return stock.amount_from_text(food_id, food_name, text) if text else amount

    def food_name(user: User, food_id: str) -> str:
        s = stock.settings(food_id)
        if s.food_name:
            return s.food_name
        return as_user(user).food(food_id).get("name", "")

    def find_or_create_food(user: User, name: str) -> tuple[dict, bool]:
        """The Mealie food called `name` (any case), else a new one. (food, created)"""
        name = " ".join(name.split())
        if not name:
            raise StockError("type a name for the food")
        client = as_user(user)
        key = name.casefold()
        for f in client.foods():  # all of them: Mealie's search is fuzzy, this needs exact
            if key in ((f.get("name") or "").casefold(), (f.get("pluralName") or "").casefold()):
                return f, False
        created = client.create_food(name)
        stock.note(user.name, "settings", f"Created {name} in Mealie")
        return created, True

    # ---- API -------------------------------------------------------------

    @app.get("/api/health", **returns(api.Ok))
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/me", **returns(api.Me))
    def me(user: UserDep) -> dict:
        return user.model_dump()

    @app.get("/api/pantry", **returns(api.Pantry))
    def pantry(user: UserDep, all_foods: bool = False, q: str | None = None) -> dict:
        """Foods Mise knows about, plus (with all_foods) every Mealie food so you can start tracking one."""
        # One call for every Mealie food: gives names and Mealie's on-hand flag for tracked foods too.
        foods = as_user(user).foods()
        by_id = {f["id"]: f for f in foods}
        picked = stock.food_types()
        matches = [f["id"] for f in foods if q and q.lower() in (f.get("name") or "").lower()]
        ids = list(dict.fromkeys(stock.known_food_ids() + (list(by_id) if all_foods else matches)))
        out = []
        for fid in ids:
            f = by_id.get(fid, {})
            fs = stock.food_stock(fid, f.get("name", ""))
            d = fs.to_dict()
            known = stock.has_record(fid)
            if not known:
                d["have"] = bool(user.household_slug) and user.household_slug in (
                    f.get("householdsWithIngredientFood") or []
                )
                d["display"] = "have" if d["have"] else "out"
                d["source"] = "mealie"
            else:
                d["source"] = "mise"
            s = stock.settings(fid, fs.food_name)
            d["package_label"] = s.package_label
            d["package_amount"] = s.package_amount
            d["food_type"] = picked.get(fid) or foodtypes.guess(d["food_name"])
            d["food_type_picked"] = fid in picked
            d["status"] = _status(d, s)
            d["keep_stocked"] = s.keep_stocked
            out.append(d)
        if q:
            ql = q.lower()
            out = [d for d in out if ql in (d["food_name"] or "").lower()]
        out.sort(key=lambda d: d["food_name"].lower())
        return {"foods": out, "types": foodtypes.ordered(picked.values())}

    def _status(d: dict, s: FoodSettings) -> str:
        """out, low (below its Running low amount) or ok. Staples never run out."""
        if d["tracking"] == "staple":
            return "ok"
        if not d["have"]:
            return "out"
        if d["tracking"] == "quantity" and s.min_amount and (d["quantity"] or 0) < s.min_amount - 1e-9:
            return "low"
        return "ok"

    @app.get("/api/food-types", **returns(api.FoodTypes))
    def food_types(user: UserDep) -> dict:
        return {"types": foodtypes.ordered(stock.food_types().values())}

    @app.put("/api/foods/{food_id}/type", **returns(api.FoodTypeSet))
    def set_food_type(user: UserDep, food_id: str, body: FoodTypeBody) -> dict:
        name = food_name(user, food_id)
        t, picked = stock.set_food_type(food_id, name, body.food_type, user.name)
        return {"food_type": t, "food_type_picked": picked, "types": foodtypes.ordered(stock.food_types().values())}

    @app.post("/api/foods", **returns(api.CreatedFood))
    def create_food(user: UserDep, body: NewFoodBody) -> dict:
        """Make a new Mealie food, or use the one already called that."""
        f, created = find_or_create_food(user, body.name)
        if body.add_to_pantry and not stock.has_record(f["id"]):
            stock.save_settings(FoodSettings(food_id=f["id"], food_name=f.get("name", "")), user.name)
        return {"food_id": f["id"], "food_name": f.get("name", ""), "created": created}

    @app.post("/api/foods/{food_id}/move", **returns(api.Moved))
    def move_food(user: UserDep, food_id: str, body: MoveBody) -> dict:
        """This pantry entry is really another food (or should be called something else).

        Moves its stock, units, type and barcodes to that Mealie food, making it first if
        Mealie has no food by that name. The old Mealie food stays as it is for recipes.
        """
        old = food_name(user, food_id)
        created = False
        if body.food_id:
            target = as_user(user).food(body.food_id)
        elif body.name and body.name.strip():
            target, created = find_or_create_food(user, body.name)
        else:
            raise StockError("pick a food or type a name")
        moved = stock.move_food(food_id, target["id"], target.get("name", ""), user.name, old_name=old)
        return {"food_id": target["id"], "food_name": target.get("name", ""), "created": created, **moved}

    @app.delete("/api/foods/{food_id}", **returns(api.Removed))
    def remove_food(user: UserDep, food_id: str) -> dict:
        """Take a food out of Mise's pantry. The Mealie food itself stays, since recipes may use it."""
        return stock.forget_food(food_id, user.name, food_name(user, food_id))

    @app.get("/api/foods/{food_id}", **returns(api.Food))
    def food(user: UserDep, food_id: str) -> dict:
        name = food_name(user, food_id)
        t, picked = stock.food_type(food_id, name)
        return {
            "in_pantry": stock.has_record(food_id),
            "barcodes": stock.barcode_count(food_id),
            "food_type": t,
            "food_type_picked": picked,
            "types": foodtypes.ordered(stock.food_types().values()),
            "stock": stock.food_stock(food_id, name).to_dict(),
            "settings": stock.settings(food_id, name).to_dict(),
            "recipe_units": stock.recipe_units(food_id, name),
            "unit_choices": UNIT_CHOICES,
        }

    @app.post("/api/foods/{food_id}/starter", **returns(api.SettingsAndStock))
    def use_starter(user: UserDep, food_id: str) -> dict:
        """Switch a common food to its usual units (bought by the box, counted in sticks)."""
        name = food_name(user, food_id)
        saved = stock.apply_starter(food_id, name, user.name)
        return {"settings": saved.to_dict(), "stock": stock.food_stock(food_id, name).to_dict()}

    @app.put("/api/foods/{food_id}/settings", **returns(api.SettingsAndStock))
    def save_settings(user: UserDep, food_id: str, body: SettingsBody) -> dict:
        name = body.food_name or food_name(user, food_id)
        current = stock.settings(food_id, name)
        if body.units is not None:
            units = [FoodUnit(u.name, u.amount, u.of, u.buy, u.recipe, u.default_buy, u.plural) for u in body.units]
            count_unit = body.count_unit
        elif current.saved:
            units, count_unit = list(current.units), body.count_unit or current.count_unit
        else:
            units, count_unit = [], body.count_unit
        s = FoodSettings(
            food_id=food_id,
            food_name=name,
            tracking=body.tracking,
            base_unit=body.base_unit,  # type: ignore[arg-type]
            grams_per_cup=body.grams_per_cup,
            grams_per_piece=body.grams_per_piece,
            units=units,
            count_unit=count_unit,
            keep_stocked=current.keep_stocked if body.keep_stocked is None else body.keep_stocked,
        )
        if body.package_text:
            # The old single "usual package": becomes the default buy unit.
            parsed = parse_quantity(body.package_text)
            if parsed is None or typed_amount(body.package_text, s.conversions) is None:
                raise StockError(f"couldn't read the package size “{body.package_text}”")
            label = normalize(body.package_label or body.package_text)
            s.units = [FoodUnit(u.name, u.amount, u.of, u.buy, u.recipe, False, u.plural) for u in s.units
                       if u.name != label]
            s.units.append(FoodUnit(label, parsed[0], parsed[1] or s.count_unit or s.base_unit, buy=True,
                                    default_buy=True))
        if body.min_text:
            from .stock import _clean_units
            from .units import derive_base

            s.units = _clean_units(s.units, name)
            s.base_unit = derive_base(s.units, normalize(s.count_unit) or None, s.base_unit)
            s.min_amount = stock.amount_from_text(food_id, name, body.min_text, s)
        else:
            s.min_amount = body.min_amount
        saved = stock.save_settings(s, user.name)
        if any(p["food_id"] == food_id for p in trim.unit_problems(stock)):
            syncer.poke()  # list items waiting on this food's units: check them now
        return {"settings": saved.to_dict(), "stock": stock.food_stock(food_id, name).to_dict()}

    @app.put("/api/foods/{food_id}/keep-stocked", **returns(api.SettingsAndStock))
    def set_keep_stocked(user: UserDep, food_id: str, body: KeepStockedBody) -> dict:
        """Keep it stocked, or only when a recipe needs it. The second leaves Low / Out and Home Assistant."""
        name = food_name(user, food_id)
        saved = stock.set_keep_stocked(food_id, name, body.keep_stocked, user.name)
        return {"settings": saved.to_dict(), "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/add", **returns(api.StockChanged))
    def add(user: UserDep, food_id: str, body: AddBody) -> dict:
        name = food_name(user, food_id)
        s = stock.settings(food_id, name)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        if s.tracking == "quantity" and amount is None:
            amount = s.package_amount
        ev = stock.add(food_id, amount, user.name, food_name=name, location=body.location, use_by=body.use_by)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/use", **returns(api.StockChanged))
    def use(user: UserDep, food_id: str, body: UseBody) -> dict:
        name = food_name(user, food_id)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        ev = stock.use(food_id, amount, user.name, food_name=name)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/set", **returns(api.StockChanged))
    def set_total(user: UserDep, food_id: str, body: SetBody) -> dict:
        name = food_name(user, food_id)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        if amount is None:
            raise StockError("give an amount")
        ev = stock.set_total(food_id, amount, user.name, food_name=name)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.get("/api/recipes", **returns(api.Recipes))
    def recipes(user: UserDep, q: str | None = None) -> dict:
        items = as_user(user).recipes(q)
        return {
            "recipes": [
                {"id": r.get("id"), "slug": r.get("slug"), "name": r.get("name"), "image": r.get("image")}
                for r in items
            ]
        }

    @app.get("/api/recipes/{slug}/check", **returns(api.RecipeCheck))
    def check(user: UserDep, slug: str, servings: Annotated[float | None, Query(gt=0)] = None) -> dict:
        recipe = as_user(user).recipe(slug)
        result = check_recipe(recipe, stock, servings=servings, household_slug=user.household_slug)
        return result.to_dict()

    @app.get("/api/shopping-lists", **returns(api.ShoppingLists))
    def shopping_lists(user: UserDep) -> dict:
        lists = as_user(user).shopping_lists()
        return {
            "lists": [{"id": x["id"], "name": x.get("name")} for x in lists],
            "default": settings.shopping_list_id or (lists[0]["id"] if len(lists) == 1 else None),
        }

    def pick_list(client: MealieClient, asked: str | None) -> str:
        list_id = asked or settings.shopping_list_id
        if not list_id:
            lists = client.shopping_lists()
            if len(lists) != 1:
                raise StockError("pick which shopping list to use")
            list_id = lists[0]["id"]
        return list_id

    def put_on_list(client: MealieClient, items: list[dict]) -> tuple[list[dict], list[dict]]:
        with syncer.lock:  # so the list watcher doesn't trim what Mise just added
            resp = client.add_shopping_items(items) or {}
            created, updated = resp.get("createdItems", []), resp.get("updatedItems", [])
            syncer.mark_added(created + updated)
        return created, updated

    def listed(user: User, client: MealieClient, wanted: list[ListItem]) -> dict:
        if not wanted:
            raise StockError("nothing to add")
        created, updated = put_on_list(client, [w.item for w in wanted])
        what = ", ".join(w.text for w in wanted)
        stock.note(user.name, "listed", f"Added to the list: {what}")
        return {
            "added": len(created),
            "updated": len(updated),
            "items": [i.get("display") or "" for i in created + updated],
            "message": f"Added {what} to the shopping list",
        }

    @app.get("/api/shopping-list", **returns(api.OnTheList))
    def on_the_list(user: UserDep) -> dict:
        """What's on the household's shopping lists now (unchecked), by food, for the green list buttons."""
        foods: dict[str, list[str]] = {}
        notes: list[str] = []
        for item in as_user(user).shopping_items():
            if item.get("checked"):
                continue
            food_id = (item.get("food") or {}).get("id") or item.get("foodId")
            display = item.get("display") or item.get("note") or ""
            if food_id:
                foods.setdefault(food_id, []).append(display)
            elif (item.get("note") or "").strip():
                notes.append(item["note"].strip())
        return {"foods": foods, "notes": notes}

    # Items deleted from Mise lately, as Mealie had them, for Undo.
    deleted: dict[str, dict] = {}

    def list_change(client: MealieClient, list_id: str, message: str = "", undo: list[str] | None = None) -> dict:
        return {**listedit.view(stock, client.shopping_items(), list_id), "message": message, "undo": undo or []}

    def take_off(client: MealieClient, items: list[dict]) -> list[str]:
        if syncer.watching_lists:
            listedit.bought(stock, [i for i in items if i.get("checked")])
        client.delete_shopping_items([i["id"] for i in items])
        for i in items:
            deleted[i["id"]] = i
        while len(deleted) > 1000:
            deleted.pop(next(iter(deleted)))
        return [i["id"] for i in items]

    @app.get("/api/shopping-lists/suggest", **returns(api.GrocerySuggestions))
    def list_suggest(user: UserDep, q: Annotated[str, Query(max_length=300)]) -> dict:
        """Foods matching what's typed so far, with any amount in front of it split off."""
        client = as_user(user)
        return {"foods": listedit.suggest(q, client.foods(), client.units()) if len(q.strip()) > 1 else []}

    @app.get("/api/shopping-lists/{list_id}/items", **returns(api.GroceryList))
    def list_items(user: UserDep, list_id: str) -> dict:
        return listedit.view(stock, as_user(user).shopping_items(), list_id)

    @app.post("/api/shopping-lists/{list_id}/items", **returns(api.GroceryChange))
    def list_add(user: UserDep, list_id: str, body: AddToListBody) -> dict:
        """Add a food, or anything else as a line of text. A food with no amount goes on as what you usually buy."""
        client = as_user(user)
        item, text = listedit.new_item(stock, client, list_id, body.text, body.food_id)
        res = listed(user, client, [ListItem(item, text)])
        return list_change(client, list_id, f"Added {text}" if res["added"] else f"Added {text} to what was there")

    @app.put("/api/shopping-items/{item_id}", **returns(api.GroceryChange))
    def list_edit(user: UserDep, item_id: str, body: EditListItemBody) -> dict:
        """Check an item off, or change its amount, note or list. Returns the list it was on."""
        client = as_user(user)
        with syncer.lock:  # so the list watcher doesn't save an older copy over this
            old = listedit.find(client, item_id)
            item = listedit.edit(stock, client, old, amount=body.amount, note=body.note, name=body.name,
                                 list_id=body.list_id, checked=body.checked)
            client.update_shopping_item(item)
            if body.checked is not None and syncer.watching_lists:
                listedit.bought(stock, [item])
        return list_change(client, old["shoppingListId"])

    @app.delete("/api/shopping-items/{item_id}", **returns(api.GroceryChange))
    def list_delete(user: UserDep, item_id: str) -> dict:
        client = as_user(user)
        with syncer.lock:
            item = listedit.find(client, item_id)
            gone = take_off(client, [item])
        name = (item.get("food") or {}).get("name") or item.get("display") or item.get("note") or "item"
        return list_change(client, item["shoppingListId"], f"Deleted {name}", gone)

    @app.delete("/api/shopping-lists/{list_id}/checked", **returns(api.GroceryChange))
    def list_clear_checked(user: UserDep, list_id: str) -> dict:
        """Delete everything checked off. It still goes to Put away."""
        client = as_user(user)
        with syncer.lock:
            gone = take_off(client, [i for i in client.shopping_items()
                                     if i.get("checked") and i.get("shoppingListId") == list_id])
        return list_change(client, list_id, f"Cleared {len(gone)} item{'' if len(gone) == 1 else 's'}", gone)

    @app.post("/api/shopping-lists/{list_id}/restore", **returns(api.GroceryChange))
    def list_restore(user: UserDep, list_id: str, body: RestoreBody) -> dict:
        """Undo a delete made in Mise since it last started."""
        items = [deleted[i] for i in body.ids if i in deleted]
        if not items:
            raise StockError("that can't be undone any more")
        client = as_user(user)
        put_on_list(client, [listedit.for_restore(i) for i in items])
        for i in items:
            deleted.pop(i["id"], None)
        return list_change(client, list_id)

    @app.post("/api/foods/{food_id}/shopping-list", tags=["Recipes"], **returns(api.Listed))
    def list_food(user: UserDep, food_id: str, body: ListFoodBody) -> dict:
        """Put one food on the shopping list: counted foods as one of their usual size, others with no amount."""
        client = as_user(user)
        list_id = pick_list(client, body.shopping_list_id)
        return listed(user, client, [pantry_item(food_id, food_name(user, food_id), stock, list_id)])

    @app.post("/api/recipes/{slug}/shopping-list", **returns(api.Listed))
    def list_ingredient(user: UserDep, slug: str, body: ListIngredientBody) -> dict:
        """Put one of a recipe's foods on the shopping list in the amount the recipe calls for, even if you have it."""
        client = as_user(user)
        list_id = pick_list(client, body.shopping_list_id)
        recipe = client.recipe(slug)
        result = check_recipe(recipe, stock, servings=body.servings, household_slug=user.household_slug)
        wanted = recipe_items(recipe, result, list_id, food_id=body.food_id, text=body.text)
        if body.food_id and not wanted:
            raise StockError("that food isn't in this recipe")
        return listed(user, client, wanted)

    @app.post("/api/recipes/{slug}/shortfall", **returns(api.Shortfall))
    def add_shortfall(user: UserDep, slug: str, body: ShortfallBody) -> dict:
        client = as_user(user)
        list_id = pick_list(client, body.shopping_list_id)
        recipe = client.recipe(slug)
        result = check_recipe(recipe, stock, servings=body.servings, household_slug=user.household_slug)
        items = shortfall_items(result, stock, list_id)
        if not items:
            return {"added": 0, "updated": 0, "items": [], "message": "Nothing to add; you have everything."}
        created, updated = put_on_list(client, items)
        names = [line.food_name for line in result.lines if line.status in ("short", "missing") and line.food_id]
        stock.note(user.name, "shortfall", f"Added to the list for {result.name}: {', '.join(names)}")
        return {
            "added": len(created),
            "updated": len(updated),
            "items": [i.get("display") or "" for i in created + updated],
            "message": f"Added {len(names)} item{'s' if len(names) != 1 else ''} to the shopping list",
        }

    # ---- cooking and put-away (phase 3) ------------------------------------

    @app.post("/api/recipes/{slug}/cooked", tags=["Cooking and put-away"], **returns(api.Cooked))
    def cooked(user: UserDep, slug: str, body: ShortfallBody) -> dict:
        """Take a recipe's ingredients out by hand, e.g. for something not logged in Mealie."""
        recipe = as_user(user).recipe(slug)
        return deduct_recipe(stock, recipe, user.name, servings=body.servings)

    @app.get("/api/cooked/recent", **returns(api.RecentCooked))
    def cooked_recent(user: UserDep) -> dict:
        return {"cooked": recent_cooked(stock)}

    @app.get("/api/unit-problems", **returns(api.UnitProblems))
    def unit_problems(user: UserDep) -> dict:
        """Foods on the shopping list Mise couldn't check because a unit doesn't convert."""
        return {"problems": trim.unit_problems(stock)}

    @app.get("/api/put-away", **returns(api.PutAwayPending))
    def put_away_list(user: UserDep) -> dict:
        return {"items": putaway.pending(stock), "auto_hours": putaway.AUTO_APPLY_HOURS}

    @app.post("/api/put-away", **returns(api.PutAwayDone))
    def put_away_confirm(user: UserDep, body: PutAwayBody) -> dict:
        event = putaway.apply(stock, user.name, [c.model_dump() for c in body.items])
        return {"event": event, "items": putaway.pending(stock)}

    # ---- barcodes ------------------------------------------------------------

    @app.post(
        "/api/barcodes/decode",
        **returns(api.DecodedBarcodes),
        openapi_extra={"requestBody": {"required": True, "content": {
            "image/jpeg": {"schema": {"type": "string", "format": "binary"}},
            "image/png": {"schema": {"type": "string", "format": "binary"}},
        }}},
    )
    async def barcode_decode(user: UserDep, request: Request) -> dict:
        """Read barcodes from a photo sent as the raw request body (image/jpeg or image/png)."""
        data = await request.body()
        return {"codes": await run_in_threadpool(barcodes.decode_image, data)}

    @app.get("/api/barcodes/{code}", **returns(api.Barcode))
    def barcode_lookup(user: UserDep, code: str) -> dict:
        return barcodes.lookup(stock, off, code, as_user(user).foods())

    @app.post("/api/barcodes/{code}", **returns(api.Scanned))
    def barcode_scan(user: UserDep, code: str, body: ScanBody) -> dict:
        """Remember which food this barcode is, and (unless add is false) put it into stock."""
        name = food_name(user, body.food_id)
        new_food = not stock.settings(body.food_id, name).saved  # checked before remember() saves any units
        barcodes.remember(stock, code, body.food_id, name, body.package_text, user.name)
        event = barcodes.add_scanned(stock, user.name, code, body.food_id, name, body.count) if body.add else None
        result = barcodes.lookup(stock, off, code, [{"id": body.food_id, "name": name}])
        return {"barcode": result, "event": event, "stock": stock.food_stock(body.food_id, name).to_dict(),
                "new_food": new_food}

    # ---- Kroger pickup ---------------------------------------------------------

    @app.get("/api/kroger", **returns(api.KrogerStatus))
    def kroger_status(user: UserDep) -> dict:
        """Whether Kroger is set up, signed in and has a store."""
        return kroger.status()

    @app.post("/api/kroger/connect", **returns(api.KrogerConnect))
    def kroger_connect(user: UserDep, body: KrogerConnectBody) -> dict:
        """Start signing in to the household's Kroger account. Open the url it returns."""
        return {"url": kroger.start_sign_in(body.origin, user.name)}

    @app.get(CALLBACK_PATH, include_in_schema=False)
    def kroger_callback(state: str = "", code: str = "", error: str = "") -> HTMLResponse:
        # Kroger's page sends the browser here without Mise's token; the one-time state stands in for it.
        try:
            if error:
                raise KrogerError("Kroger didn't connect. Start again from Mise")
            kroger.finish_sign_in(state, code)
            title, text, status = "Kroger is connected", "Go back to Mise to finish.", 200
        except KrogerError as e:
            title, text, status = "Couldn't connect Kroger", f"{str(e)[:1].upper()}{str(e)[1:]}.", 400
        return HTMLResponse(
            '<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width">'
            f"<title>Mise</title><link rel=stylesheet href=/static/styles.css><main style='padding:20vh 24px;text-align:center'>"
            f"<h1>{html.escape(title)}</h1><p>{html.escape(text)}</p><p><a class=btn href='/shop'>Open Mise</a></p></main>",
            status_code=status, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"},
        )

    @app.delete("/api/kroger/connection", **returns(api.KrogerStatus))
    def kroger_disconnect(user: UserDep) -> dict:
        """Forget the household's Kroger sign-in. The store and picked products stay."""
        kroger.disconnect()
        return kroger.status()

    @app.get("/api/kroger/stores", **returns(api.KrogerStores))
    def kroger_stores(user: UserDep, zip: str) -> dict:
        return {"stores": kroger.stores(zip)}

    @app.put("/api/kroger/store", **returns(api.KrogerStatus))
    def kroger_set_store(user: UserDep, body: KrogerStoreBody) -> dict:
        """The store prices and stock come from."""
        kroger.set_store(body.store_id)
        return kroger.status()

    @app.get("/api/kroger/products", **returns(api.KrogerProducts))
    def kroger_products(user: UserDep, q: str) -> dict:
        return {"products": kroger.search(q)}

    @app.get("/api/kroger/order", **returns(api.KrogerOrder))
    def kroger_order(user: UserDep, shopping_list_id: str) -> dict:
        """A shopping list's unchecked items, each with a Kroger product and how many to buy."""
        return {"lines": shop.review(stock, kroger, as_user(user).shopping_items(), shopping_list_id)}

    @app.get("/api/kroger/order/version", **returns(api.KrogerOrderVersion))
    def kroger_order_version(user: UserDep, shopping_list_id: str) -> dict:
        """A value that changes when the order does, to check often without asking Kroger for anything."""
        items = as_user(user).shopping_items()
        return {"version": shop.version(stock, items, shopping_list_id, kroger.status())}

    @app.put("/api/kroger/pick", **returns(api.KrogerPicked))
    def kroger_pick(user: UserDep, body: KrogerPickBody) -> dict:
        """Use this product for a food from now on."""
        shop.pick(stock, body.key, body.product.model_dump())
        items = as_user(user).shopping_items()
        return {"quantity": shop.quantity_for(stock, items, body.key, body.shopping_list_id, body.product.size,
                                              body.product.each_pounds)}

    @app.post("/api/kroger/order", **returns(api.KrogerSent))
    def kroger_send(user: UserDep, body: KrogerSendBody) -> dict:
        """Add these lines to the Kroger cart for pickup. You still pick a time and pay in Kroger's app."""
        with kroger_lock:  # two phones sending at once: the second sees what the first sent
            return shop.send(stock, kroger, user.name, [line.model_dump() for line in body.lines])

    @app.post("/api/sync", **returns(api.SyncResult))
    def sync_now(user: UserDep) -> dict:
        result = syncer.run_once()
        if syncer.last_error:
            raise HTTPException(502, syncer.last_error)
        return result

    @app.get("/api/sync/status", **returns(api.SyncStatus))
    def sync_status(user: UserDep) -> dict:
        return {
            "running": start_sync,
            "last_error": syncer.last_error,
            "interval": syncer.interval,
            "home_assistant": {"enabled": bridge is not None, "connected": bool(bridge and bridge.connected)},
        }

    @app.post("/api/hooks/mealie", **returns(api.Ok))
    async def mealie_hook(request: Request) -> dict:
        """Target for a Mealie JSON notifier. The body is ignored; it only triggers a check now."""
        syncer.poke()
        return {"ok": True}

    @app.get("/api/activity", **returns(api.Activity))
    def activity(user: UserDep, before: int | None = None, limit: Annotated[int, Query(le=200)] = 50) -> dict:
        return {"events": stock.activity(limit, before)}

    @app.post("/api/activity/{event_id}/undo", **returns(api.Undone))
    def undo(user: UserDep, event_id: int) -> dict:
        return {"event": stock.undo(event_id, user.name)}

    # ---- API docs ----------------------------------------------------------

    @app.get("/api", include_in_schema=False)
    def api_root() -> Any:
        return RedirectResponse("/api/docs")

    @app.get("/api/docs", include_in_schema=False)
    def api_docs() -> Any:
        # Swagger UI from mise/static/swagger-ui, so it works on the LAN without a CDN.
        return get_swagger_ui_html(
            openapi_url=app.openapi_url,
            title="Mise API",
            swagger_js_url="/static/swagger-ui/swagger-ui-bundle.js",
            swagger_css_url="/static/swagger-ui/swagger-ui.css",
            swagger_favicon_url="/static/swagger-ui/favicon-32x32.png",
            swagger_ui_parameters={"persistAuthorization": True, "tryItOutEnabled": False},
        )

    for route in app.routes:
        if isinstance(route, APIRoute) and route.include_in_schema and not route.tags:
            route.tags = [TAGS[route.path.split("/")[2]]]

    # ---- web app ---------------------------------------------------------

    page = index_html()
    app.mount("/static", WebFiles(directory=STATIC), name="static")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> Any:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json", headers=REVALIDATE)

    @app.get("/sw.js", include_in_schema=False)
    def sw() -> Any:
        return FileResponse(STATIC / "sw.js", media_type="text/javascript", headers=REVALIDATE)

    @app.get("/{path:path}", include_in_schema=False)
    def index(path: str) -> Any:
        if path.startswith("api/"):
            raise HTTPException(404)
        return HTMLResponse(page, headers=REVALIDATE)

    return app
