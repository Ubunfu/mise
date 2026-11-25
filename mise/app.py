"""HTTP API and the pantry web app.

Each person signs in with their own Mealie API token (Mealie → Profile → API
Tokens). Mise checks it against Mealie, uses it for that person's Mealie
writes, and records their name in the activity feed.
"""


import hashlib
import logging
import time
from pathlib import Path
from typing import Annotated, Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .check import check_recipe, shortfall_items
from .config import Settings, get_settings
from .db import Database
from .mealie import MealieClient, MealieError
from .stock import FoodSettings, StockError, StockService
from .units import convert_natural, parse_amount

STATIC = Path(__file__).parent / "static"
log = logging.getLogger("mise")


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


class SettingsBody(BaseModel):
    food_name: str = ""
    tracking: str = "presence"
    base_unit: str = "piece"
    grams_per_cup: float | None = None
    grams_per_piece: float | None = None
    unit_overrides: dict[str, float] = {}
    package_text: str | None = None
    """Usual package, typed: "2 lb", "1 l", "12"."""
    package_label: str | None = None
    min_amount: float | None = None


class ShortfallBody(BaseModel):
    servings: float | None = None
    shopping_list_id: str | None = None


def create_app(
    settings: Settings | None = None,
    db: Database | None = None,
    mealie: MealieClient | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    db = db or Database(settings.db_path)
    if mealie is None:
        if not settings.mealie_verify_tls and not settings.mealie_ca_file:
            log.warning("MEALIE_VERIFY_TLS=false: accepting any certificate from %s", settings.mealie_url)
        mealie = MealieClient(settings.mealie_url, settings.mealie_token, verify=settings.mealie_verify)
    stock = StockService(db)
    sessions: dict[str, tuple[float, User]] = {}

    app = FastAPI(title="Mise", version="0.1.0")
    app.state.db, app.state.stock, app.state.mealie = db, stock, mealie

    @app.exception_handler(StockError)
    def _stock_error(_: Request, exc: StockError):
        return JSONResponse({"detail": str(exc)}, status_code=400)

    @app.exception_handler(MealieError)
    def _mealie_error(_: Request, exc: MealieError):
        status = 404 if exc.status == 404 else 502
        return JSONResponse({"detail": str(exc)}, status_code=status)

    # ---- auth ------------------------------------------------------------

    def current_user(authorization: Annotated[str | None, Header()] = None) -> User:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, "Sign in with your Mealie API token")
        token = authorization[7:].strip()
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
        return user

    UserDep = Annotated[User, Depends(current_user)]

    def as_user(user: User) -> MealieClient:
        return mealie.with_token(user.token)

    # ---- helpers ---------------------------------------------------------

    def amount_in_base(food_id: str, food_name: str, amount: float | None, text: str | None) -> float | None:
        if text:
            parsed = parse_amount(text)
            if parsed is None:
                raise StockError(f"couldn't read the amount “{text}”; try something like 2 lb, 500 g or 3")
            value, kind = parsed
            s = stock.settings(food_id, food_name)
            converted = convert_natural(value, kind, s.conversions)
            if converted is None:
                raise StockError(
                    f"{food_name or 'this food'} is counted in {s.base_unit}; add its grams per cup or piece to use {text}"
                )
            return converted
        return amount

    def food_name(user: User, food_id: str) -> str:
        s = stock.settings(food_id)
        if s.food_name:
            return s.food_name
        return as_user(user).food(food_id).get("name", "")

    # ---- API -------------------------------------------------------------

    @app.get("/api/health")
    def health() -> dict:
        return {"ok": True}

    @app.get("/api/me")
    def me(user: UserDep) -> dict:
        return user.model_dump()

    @app.get("/api/pantry")
    def pantry(user: UserDep, all_foods: bool = False, q: str | None = None) -> dict:
        """Foods Mise knows about, plus (with all_foods) every Mealie food so you can start tracking one."""
        # One call for every Mealie food: gives names and Mealie's on-hand flag for tracked foods too.
        foods = as_user(user).foods()
        by_id = {f["id"]: f for f in foods}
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
            out.append(d)
        if q:
            ql = q.lower()
            out = [d for d in out if ql in (d["food_name"] or "").lower()]
        out.sort(key=lambda d: ({"quantity": 0, "presence": 1, "staple": 2}[d["tracking"]], d["food_name"].lower()))
        return {"foods": out}

    @app.get("/api/foods/{food_id}")
    def food(user: UserDep, food_id: str) -> dict:
        name = food_name(user, food_id)
        return {
            "stock": stock.food_stock(food_id, name).to_dict(),
            "settings": stock.settings(food_id, name).to_dict(),
        }

    @app.put("/api/foods/{food_id}/settings")
    def save_settings(user: UserDep, food_id: str, body: SettingsBody) -> dict:
        name = body.food_name or food_name(user, food_id)
        package_amount = None
        if body.package_text:
            draft = FoodSettings(
                food_id, name, body.tracking, body.base_unit, body.grams_per_cup, body.grams_per_piece  # type: ignore[arg-type]
            )
            parsed = parse_amount(body.package_text)
            if parsed is None:
                raise StockError(f"couldn't read the package size “{body.package_text}”")
            value, kind = parsed
            package_amount = convert_natural(value, kind, draft.conversions)
            if package_amount is None:
                raise StockError("the package size needs grams per cup or piece to convert")
        s = FoodSettings(
            food_id=food_id,
            food_name=name,
            tracking=body.tracking,
            base_unit=body.base_unit,  # type: ignore[arg-type]
            grams_per_cup=body.grams_per_cup,
            grams_per_piece=body.grams_per_piece,
            unit_overrides={k.strip().lower(): v for k, v in body.unit_overrides.items()},
            package_amount=package_amount,
            package_label=body.package_label or (body.package_text.strip() if body.package_text else None),
            min_amount=body.min_amount,
        )
        saved = stock.save_settings(s, user.name)
        return {"settings": saved.to_dict(), "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/add")
    def add(user: UserDep, food_id: str, body: AddBody) -> dict:
        name = food_name(user, food_id)
        s = stock.settings(food_id, name)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        if s.tracking == "quantity" and amount is None:
            amount = s.package_amount
        ev = stock.add(food_id, amount, user.name, food_name=name, location=body.location, use_by=body.use_by)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/use")
    def use(user: UserDep, food_id: str, body: UseBody) -> dict:
        name = food_name(user, food_id)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        ev = stock.use(food_id, amount, user.name, food_name=name)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.post("/api/foods/{food_id}/set")
    def set_total(user: UserDep, food_id: str, body: SetBody) -> dict:
        name = food_name(user, food_id)
        amount = amount_in_base(food_id, name, body.amount, body.amount_text)
        if amount is None:
            raise StockError("give an amount")
        ev = stock.set_total(food_id, amount, user.name, food_name=name)
        return {"event": ev, "stock": stock.food_stock(food_id, name).to_dict()}

    @app.get("/api/recipes")
    def recipes(user: UserDep, q: str | None = None) -> dict:
        items = as_user(user).recipes(q)
        return {
            "recipes": [
                {"id": r.get("id"), "slug": r.get("slug"), "name": r.get("name"), "image": r.get("image")}
                for r in items
            ]
        }

    @app.get("/api/recipes/{slug}/check")
    def check(user: UserDep, slug: str, servings: Annotated[float | None, Query(gt=0)] = None) -> dict:
        recipe = as_user(user).recipe(slug)
        result = check_recipe(recipe, stock, servings=servings, household_slug=user.household_slug)
        return result.to_dict()

    @app.get("/api/shopping-lists")
    def shopping_lists(user: UserDep) -> dict:
        lists = as_user(user).shopping_lists()
        return {
            "lists": [{"id": x["id"], "name": x.get("name")} for x in lists],
            "default": settings.shopping_list_id or (lists[0]["id"] if len(lists) == 1 else None),
        }

    @app.post("/api/recipes/{slug}/shortfall")
    def add_shortfall(user: UserDep, slug: str, body: ShortfallBody) -> dict:
        client = as_user(user)
        list_id = body.shopping_list_id or settings.shopping_list_id
        if not list_id:
            lists = client.shopping_lists()
            if len(lists) != 1:
                raise StockError("pick which shopping list to use")
            list_id = lists[0]["id"]
        recipe = client.recipe(slug)
        result = check_recipe(recipe, stock, servings=body.servings, household_slug=user.household_slug)
        items = shortfall_items(result, stock, list_id)
        if not items:
            return {"added": 0, "updated": 0, "items": [], "message": "Nothing to add; you have everything."}
        resp = client.add_shopping_items(items) or {}
        created, updated = resp.get("createdItems", []), resp.get("updatedItems", [])
        names = [line.food_name for line in result.lines if line.status in ("short", "missing") and line.food_id]
        stock.note(user.name, "shortfall", f"Added to the list for {result.name}: {', '.join(names)}")
        return {
            "added": len(created),
            "updated": len(updated),
            "items": [i.get("display") or "" for i in created + updated],
            "message": f"Added {len(names)} item{'s' if len(names) != 1 else ''} to the shopping list",
        }

    @app.get("/api/activity")
    def activity(user: UserDep, before: int | None = None, limit: Annotated[int, Query(le=200)] = 50) -> dict:
        return {"events": stock.activity(limit, before)}

    @app.post("/api/activity/{event_id}/undo")
    def undo(user: UserDep, event_id: int) -> dict:
        return {"event": stock.undo(event_id, user.name)}

    # ---- web app ---------------------------------------------------------

    app.mount("/static", StaticFiles(directory=STATIC), name="static")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def manifest() -> Any:
        return FileResponse(STATIC / "manifest.webmanifest", media_type="application/manifest+json")

    @app.get("/sw.js", include_in_schema=False)
    def sw() -> Any:
        return FileResponse(STATIC / "sw.js", media_type="text/javascript")

    @app.get("/{path:path}", include_in_schema=False)
    def index(path: str) -> Any:
        if path.startswith("api/"):
            raise HTTPException(404)
        return FileResponse(STATIC / "index.html")

    return app
