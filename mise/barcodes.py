"""Barcodes: read one from a photo, look the product up on Open Food Facts, and
remember which Mealie food and package size it is.

The first scan of a product asks which food it is (with a guess) and how much is
in the package (from Open Food Facts when it knows). After that the same barcode
goes straight in. Package sizes are stored as typed text ("500 g", "12") and
converted to the food's base unit each time, so changing a food's settings later
still works.
"""

from __future__ import annotations

import io
import logging
import re
from typing import Any

import httpx

from .stock import StockError, StockService
from .units import FoodUnit, format_amount, normalize, parse_amount, parse_quantity

log = logging.getLogger("mise.barcodes")

OFF_URL = "https://world.openfoodfacts.org"
OFF_FIELDS = "code,product_name,product_name_en,generic_name,brands,quantity,product_quantity,product_quantity_unit"
USER_AGENT = "Mise/0.4 (self-hosted pantry add-on for Mealie)"
MAX_IMAGE_BYTES = 15 * 1024 * 1024


class BarcodeError(StockError):
    """Shown to the person as-is (a 400, like other stock errors)."""


# ---- reading barcodes -------------------------------------------------------


def clean_code(text: str) -> str:
    """Digits only, with 12-digit UPC-A written as the equivalent 13-digit EAN."""
    code = re.sub(r"\D", "", text or "")
    if not 6 <= len(code) <= 14:
        raise BarcodeError("a barcode is the 8 to 13 digit number under the stripes")
    return "0" + code if len(code) == 12 else code


def decode_image(data: bytes) -> list[str]:
    """Product barcodes found in a photo, best first. Empty when none can be read."""
    if not data:
        raise BarcodeError("the photo was empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise BarcodeError("that photo is too large")
    import zxingcpp
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img).convert("L")
    except (UnidentifiedImageError, OSError) as e:
        raise BarcodeError("couldn't open that photo; try again as a JPEG or PNG") from e
    # Phone photos are big; barcode readers do better on a sensible size.
    if max(img.size) > 2000:
        img.thumbnail((2000, 2000))
    formats = [zxingcpp.BarcodeFormat.EAN13, zxingcpp.BarcodeFormat.EAN8, zxingcpp.BarcodeFormat.UPCA, zxingcpp.BarcodeFormat.UPCE]
    found = zxingcpp.read_barcodes(img, formats=formats)
    codes: list[str] = []
    for b in found:
        try:
            code = clean_code(b.text)
        except BarcodeError:
            continue
        if code not in codes:
            codes.append(code)
    return codes


# ---- Open Food Facts ---------------------------------------------------------


class OpenFoodFacts:
    """Read-only product lookups. Sends only the barcode; no account or personal data."""

    def __init__(self, base_url: str = OFF_URL, transport: httpx.BaseTransport | None = None, timeout: float = 8):
        self.client = httpx.Client(
            base_url=base_url.rstrip("/"),
            headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
            transport=transport,
            timeout=timeout,
        )

    def product(self, code: str) -> dict | None:
        """The product, or None if Open Food Facts doesn't have it. Raises BarcodeError if it can't be reached."""
        try:
            r = self.client.get(f"/api/v2/product/{code}.json", params={"fields": OFF_FIELDS})
        except httpx.TransportError as e:
            raise BarcodeError(f"couldn't reach Open Food Facts ({e})") from e
        if r.status_code == 404:
            return None
        if r.status_code >= 400:
            raise BarcodeError(f"Open Food Facts returned {r.status_code}")
        try:
            data = r.json()
        except ValueError as e:
            raise BarcodeError("Open Food Facts sent something unreadable") from e
        if not data.get("status") or not isinstance(data.get("product"), dict):
            return None
        return data["product"]


_MULTI = re.compile(r"^\s*(\d+)\s*[x×*]\s*(.+)$", re.I)


def package_text(product: dict) -> str:
    """The package size as text Mise can read ("400 g", "1.5 l", "12"), or "" if unclear."""
    pq, pu = product.get("product_quantity"), (product.get("product_quantity_unit") or "").strip().lower()
    try:
        pqf = float(pq) if pq not in (None, "") else None
    except (TypeError, ValueError):
        pqf = None
    if pqf and pu and parse_amount(f"{pqf:g} {pu}"):
        return f"{pqf:g} {pu}"
    q = (product.get("quantity") or "").strip().lower().replace(",", ".")
    if not q:
        return ""
    m = _MULTI.match(q)
    if m:
        inner = parse_amount(m.group(2))
        if inner:
            value, base = inner
            return format_amount(int(m.group(1)) * value, base)
    if parse_amount(q):
        return q
    # "12 eggs", "6 rolls": a plain count of things.
    m = re.match(r"^\s*(\d+)\s+[a-z]", q)
    if m:
        return m.group(1)
    return ""


def product_name(product: dict | None) -> str:
    if not product:
        return ""
    return (product.get("product_name") or product.get("product_name_en") or product.get("generic_name") or "").strip()


def _words(text: str) -> list[str]:
    return [normalize(w).rstrip("s") for w in re.findall(r"[a-zà-ÿ]+", (text or "").lower())]


def guess_foods(name: str, foods: list[dict], limit: int = 5) -> list[dict]:
    """Mealie foods whose name appears in the product name, longest match first."""
    words = _words(name)
    if not words:
        return []
    scored = []
    for f in foods:
        fw = _words(f.get("name") or "")
        if not fw:
            continue
        n = len(fw)
        if any(words[i : i + n] == fw for i in range(len(words) - n + 1)):
            scored.append((-sum(len(w) for w in fw), (f.get("name") or "").lower(), f))
    scored.sort(key=lambda t: (t[0], t[1]))
    return [{"id": f["id"], "name": f.get("name", "")} for _, _, f in scored[:limit]]


# ---- remembered barcodes -----------------------------------------------------


def known(stock: StockService, code: str) -> dict | None:
    rows = stock.db.query("SELECT * FROM barcode WHERE code = ?", (code,))
    return dict(rows[0]) if rows else None


def lookup(stock: StockService, off: OpenFoodFacts, code: str, foods: list[dict]) -> dict:
    """Everything the scan screen needs for a barcode. Asks Open Food Facts only the first time."""
    code = clean_code(code)
    row = known(stock, code)
    off_error = None
    if row is None:
        product = None
        try:
            product = off.product(code)
        except BarcodeError as e:
            off_error = str(e)
            log.warning("Open Food Facts lookup for %s failed: %s", code, e)
        if off_error is None:
            # Remember the answer (even "not found") so we don't ask again.
            with stock.db.tx() as conn:
                conn.execute(
                    """INSERT OR IGNORE INTO barcode (code, product_name, brand, quantity_text, package_text, off_found)
                       VALUES (?, ?, ?, ?, ?, ?)""",
                    (
                        code,
                        product_name(product),
                        ((product or {}).get("brands") or "").split(",")[0].strip(),
                        ((product or {}).get("quantity") or "").strip(),
                        package_text(product) if product else "",
                        1 if product else 0,
                    ),
                )
            row = known(stock, code)
    row = row or {"code": code, "product_name": "", "brand": "", "quantity_text": "", "package_text": "", "off_found": 0}
    by_id = {f["id"]: f for f in foods}
    food_id = row.get("food_id")
    food = by_id.get(food_id) if food_id else None
    out: dict[str, Any] = {
        "code": code,
        "product_name": row["product_name"],
        "brand": row["brand"],
        "quantity_text": row["quantity_text"],
        "package_text": row["package_text"],
        "found": bool(row["off_found"]),
        "off_error": off_error,
        "matched": bool(food_id and food),
        "food_id": food_id if food else None,
        "food_name": (food or {}).get("name", ""),
        "suggestions": [] if food else guess_foods(row["product_name"], foods),
    }
    out["unit_name"] = row.get("unit_name") if food else None
    if food:
        s = stock.settings(food_id, out["food_name"])
        out["tracking"] = s.tracking
        out["base_unit"] = s.base_unit
        out["amount"] = _amount(stock, food_id, out["food_name"], row) if s.tracking == "quantity" else None
        out["amount_text"] = s.fmt(out["amount"]) if out["amount"] else ""
    return out


def _amount(stock: StockService, food_id: str, food_name: str, row: dict) -> float | None:
    """How much one of this barcode's package is, in the food's base unit."""
    s = stock.settings(food_id, food_name)
    if row.get("unit_name"):
        v = s.conversions.value_of(row["unit_name"])
        if v:
            return v
    if row.get("package_text"):
        return stock.amount_from_text(food_id, food_name, row["package_text"], s)
    return s.package_amount


def label(row: dict) -> str:
    brand, product = (row.get("brand") or "").strip(), (row.get("product_name") or "").strip()
    name = product if brand.lower() in product.lower() else f"{brand} {product}".strip()
    name = name or row["code"]
    return f"{name} {row['package_text']}".strip() if row.get("package_text") else name


def remember(stock: StockService, code: str, food_id: str, food_name: str, package: str | None,
             user: str = "Mise") -> dict:
    """Save which food a barcode is and which of its buy units it is.

    The package size ("454 g", "4" sticks, "1 box") picks the matching buy unit, or
    becomes a new one, so the next scan, the Add screen and the shopping list all
    know this size.
    """
    code = clean_code(code)
    package = (package or "").strip()
    s = stock.settings(food_id, food_name)
    unit_name = None
    if s.tracking == "quantity":
        if not package and not s.default_buy:
            raise BarcodeError(_how_much(s, food_name))
        if package:
            amount = stock.amount_from_text(food_id, food_name, package, s)  # raises a readable error
            unit_name = _buy_unit_for(stock, s, package, amount, user)
        else:
            unit_name = s.default_buy.name  # type: ignore[union-attr]
    with stock.db.tx() as conn:
        conn.execute(
            """INSERT INTO barcode (code, food_id, package_text, unit_name) VALUES (?, ?, ?, ?)
               ON CONFLICT (code) DO UPDATE SET food_id = excluded.food_id, package_text = excluded.package_text,
                   unit_name = excluded.unit_name, updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')""",
            (code, food_id, package, unit_name),
        )
    return known(stock, code)  # type: ignore[return-value]


def _how_much(s, food_name: str) -> str:
    """Ask in what the food is counted in: "how many sticks are in this package?"."""
    from .stock import count_label

    if s.stepper_like:
        return f"how many {count_label(s)} are in this package?"
    return f"how much {food_name or 'food'} is in this package?"


def _buy_unit_for(stock: StockService, s, text: str, amount: float, user: str) -> str:
    """The buy unit this size is: an existing one within 3%, else a new one named after the size."""
    conv = s.conversions
    for u in s.units:
        v = conv.value_of(u.name)
        if u.buy and v and abs(v - amount) <= 0.03 * v:
            return u.name
    whole = conv.find(text)
    qty, rest = parse_quantity(text) or (1.0, "")
    if whole is not None:
        name = whole.name  # "5 lb bag"
    elif not rest:
        name = f"{qty:g}-pack"  # a bare count: 12 of what it's counted in
    elif conv.find(rest) is not None and qty == 1:
        name = conv.find(rest).name  # type: ignore[union-attr]  # "1 stick"
    elif conv.find(rest) is not None:
        name = f"{qty:g}-{conv.find(rest).name} pack"  # type: ignore[union-attr]
    else:
        name = f"{qty:g} {rest}"  # "454 g", "16 oz"
    existing = conv.find(name)
    if existing is not None:
        s.units = [FoodUnit(u.name, u.amount, u.of, True, u.recipe, u.default_buy, u.plural) if u is existing else u
                   for u in s.units]
    else:
        of = (conv.find(rest).name if rest and conv.find(rest) else rest) or s.count_unit or s.base_unit  # type: ignore[union-attr]
        s.units = [*s.units, FoodUnit(name, qty, of, buy=True)]
    stock.save_settings(s, user)
    return name


def add_scanned(stock: StockService, user: str, code: str, food_id: str, food_name: str, count: int = 1) -> dict:
    """Put `count` of a remembered barcode's package into stock as one undoable event."""
    row = known(stock, code)
    if not row or row.get("food_id") != food_id:
        raise BarcodeError("scan the barcode again")
    if count < 1:
        raise BarcodeError("add at least one")
    s = stock.settings(food_id, food_name)
    name = s.food_name or food_name
    what = f"{count} × {label(row)}" if count > 1 else label(row)
    if s.tracking == "staple":
        raise BarcodeError(f"{name} is a staple, so Mise doesn't count it")
    if s.tracking == "presence":
        return stock.apply_batch(user, "bought", f"Scanned {what}: {name} on hand", presents=[food_id])
    each = _amount(stock, food_id, name, row)
    if not each:
        raise BarcodeError(_how_much(s, name))
    total = each * count
    return stock.apply_batch(user, "bought", f"Scanned {what}: {s.fmt(total)} {name}", adds=[(food_id, total)])
