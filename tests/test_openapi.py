"""The OpenAPI spec in the repo matches the code, and the explorer is served locally."""

from __future__ import annotations

import json

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from mise.openapi import SPEC_PATH, build_spec, render
from mise.app import STATIC


def test_committed_spec_matches_code():
    committed = SPEC_PATH.read_text(encoding="utf-8")
    assert committed == render(build_spec()), (
        "openapi.json is out of date with the routes in mise/app.py. "
        "Run `python -m mise.openapi` and commit the result."
    )


def test_spec_covers_every_api_route(client):
    spec = client.get("/api/openapi.json").json()
    routes = {
        (m.lower(), r.path)
        for r in client.app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/") and r.include_in_schema
        for m in r.methods
    }
    documented = {(m, p) for p, ops in spec["paths"].items() for m in ops}
    assert routes == documented
    hidden = {r.path for r in client.app.routes if isinstance(r, APIRoute) and not r.include_in_schema}
    assert {p for p in hidden if p.startswith("/api")} == {"/api", "/api/docs"}


def test_spec_declares_bearer_auth(client):
    spec = client.get("/api/openapi.json").json()
    assert spec["openapi"].startswith("3.")
    assert spec["components"]["securitySchemes"]["MealieToken"] == {
        "type": "http", "scheme": "bearer",
        "description": "Your Mealie API token (Mealie → Profile → API Tokens).",
    }
    assert "security" not in spec["paths"]["/api/health"]["get"]
    assert spec["paths"]["/api/pantry"]["get"]["security"] == [{"MealieToken": []}]
    assert all(op.get("tags") for ops in spec["paths"].values() for op in ops.values())


def test_docs_page_is_self_hosted(client):
    r = client.get("/api/docs")
    assert r.status_code == 200
    html = r.text
    assert "/api/openapi.json" in html
    assert "/static/swagger-ui/swagger-ui-bundle.js" in html
    assert "cdn.jsdelivr.net" not in html and "unpkg.com" not in html
    for asset in ("swagger-ui-bundle.js", "swagger-ui.css", "favicon-32x32.png"):
        assert client.get(f"/static/swagger-ui/{asset}").status_code == 200
    assert (STATIC / "swagger-ui" / "LICENSE").exists()


def test_api_redirects_to_docs(client):
    r = client.get("/api", follow_redirects=False)
    assert r.status_code == 307 and r.headers["location"] == "/api/docs"


def test_framework_default_docs_paths_are_off(client):
    # /docs and /openapi.json would load Swagger from a CDN; they fall through to the web app instead.
    assert "swagger" not in client.get("/docs").text.lower()
    assert client.get("/openapi.json").headers["content-type"].startswith("text/html")


def test_auth_still_required_and_accepted(client):
    anon = TestClient(client.app)
    assert anon.get("/api/me").status_code == 401
    assert anon.get("/api/me", headers={"Authorization": "Basic abc"}).status_code == 401
    assert anon.get("/api/me", headers={"Authorization": "bearer tok-ryan"}).json()["name"] == "Ryan"
    assert client.get("/api/me").json()["name"] == "Ryan"


def test_spec_file_is_valid_json():
    assert json.loads(SPEC_PATH.read_text(encoding="utf-8"))["info"]["title"] == "Mise"
