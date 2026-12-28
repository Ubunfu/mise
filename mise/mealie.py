"""Every call Mise makes to Mealie lives here, so a Mealie API change is one fix.

Checked against Mealie v3.31 (mealie/routes and mealie/schema). Mealie's JSON
uses camelCase field names.
"""

from __future__ import annotations

import ssl
from typing import Any

import httpx


class MealieError(Exception):
    def __init__(self, status: int, message: str):
        """status 0 means Mealie couldn't be reached at all."""
        super().__init__(message[:1].upper() + message[1:] if status == 0 else f"Mealie returned {status}: {message}")
        self.status = status


class MealieClient:
    def __init__(
        self,
        base_url: str,
        token: str,
        transport: httpx.BaseTransport | None = None,
        timeout: float = 15,
        verify: bool | ssl.SSLContext = True,
    ):
        self.base_url = base_url.rstrip("/")
        self.client = httpx.Client(
            base_url=self.base_url + "/api",
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            transport=transport,
            timeout=timeout,
            verify=verify,
        )

    def with_token(self, token: str) -> MealieClient:
        """A client acting as a specific person, so Mealie records who did what."""
        return MealieClient(self.base_url, token, transport=self.client._transport)

    def close(self) -> None:
        self.client.close()

    def _req(self, method: str, path: str, **kw) -> Any:
        try:
            r = self.client.request(method, path, **kw)
        except httpx.TransportError as e:
            if "CERTIFICATE_VERIFY_FAILED" in str(e):
                raise MealieError(
                    0,
                    f"can't trust Mealie's certificate at {self.base_url} ({e}). For a self-signed certificate, "
                    "set MEALIE_CA_FILE to the certificate's PEM file, or MEALIE_VERIFY_TLS=false",
                ) from e
            # DNS failure, refused connection, timeout: say where we tried, not a 500.
            raise MealieError(
                0,
                f"can't reach Mealie at {self.base_url} ({e}). Check MEALIE_URL: use the address "
                "you open Mealie with in a browser, such as http://192.168.1.10:30001",
            ) from e
        if r.status_code >= 400:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise MealieError(r.status_code, str(detail)[:300])
        return r.json() if r.content else None

    def _all(self, path: str, params: dict | None = None) -> list[dict]:
        params = {"perPage": -1, "page": 1, **(params or {})}
        data = self._req("GET", path, params=params)
        return data.get("items", []) if isinstance(data, dict) else data

    # users
    def me(self) -> dict:
        return self._req("GET", "/users/self")

    # recipes
    def recipes(self, search: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"orderBy": "name", "orderDirection": "asc"}
        if search:
            params["search"] = search
        return self._all("/recipes", params)

    def recipe(self, slug: str) -> dict:
        return self._req("GET", f"/recipes/{slug}")

    # foods and units
    def foods(self, search: str | None = None) -> list[dict]:
        params: dict[str, Any] = {"orderBy": "name", "orderDirection": "asc"}
        if search:
            params["search"] = search
        return self._all("/foods", params)

    def food(self, food_id: str) -> dict:
        return self._req("GET", f"/foods/{food_id}")

    def create_food(self, name: str) -> dict:
        """A new Mealie food (v3.31: POST /foods takes CreateIngredientFood, only name is required)."""
        return self._req("POST", "/foods", json={"name": name})

    def units(self) -> list[dict]:
        return self._all("/units")

    # shopping lists
    def shopping_lists(self) -> list[dict]:
        return self._all("/households/shopping/lists")

    def add_shopping_items(self, items: list[dict]) -> dict:
        """Create items; Mealie merges each into a matching unchecked item on the list."""
        return self._req("POST", "/households/shopping/items/create-bulk", json=items)

    def timeline_made_events(self, limit: int = 50) -> list[dict]:
        """Recent "I Made This" entries, newest first.

        Mealie's "I Made This" dialog saves a recipe timeline event of type "comment"
        (v3.31: frontend RecipeLastMade.vue); system and info events are Mealie's own.
        """
        data = self._req(
            "GET",
            "/recipes/timeline/events",
            params={
                "queryFilter": 'event_type = "comment"',
                "orderBy": "created_at",
                "orderDirection": "desc",
                "perPage": limit,
                "page": 1,
            },
        )
        return data.get("items", []) if isinstance(data, dict) else []

    def shopping_items(self) -> list[dict]:
        """Every item on the household's shopping lists, checked or not."""
        return self._all("/households/shopping/items")

    def update_shopping_item(self, item: dict) -> dict:
        """Save an item as read from Mealie, with changes (v3.31: PUT takes ShoppingListItemUpdate)."""
        return self._req("PUT", f"/households/shopping/items/{item['id']}", json=item)

    def shopping_item(self, item_id: str) -> dict:
        return self._req("GET", f"/households/shopping/items/{item_id}")

    def delete_shopping_items(self, item_ids: list[str]) -> None:
        for i in range(0, len(item_ids), 50):  # ids go in the address, which can't be endless
            self._req("DELETE", "/households/shopping/items", params={"ids": item_ids[i:i + 50]})

    def delete_shopping_item(self, item_id: str) -> None:
        self._req("DELETE", f"/households/shopping/items/{item_id}")
