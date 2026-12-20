"""The CrowdSec AppSec allowlist (scripts/export_appsec_rules.py).

No database is needed. The evaluator below applies the committed rule file the
way CrowdSec does -- a rule matches when every condition of its `and` group
holds, `not` inverts a single condition -- so the tests can ask "would this
request be flagged?". It is a model of the engine, not proof: CI does not start
CrowdSec.
"""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts

from app.main import app
from scripts import export_appsec_rules as gen

REPO_ROOT = Path(__file__).resolve().parents[2]
RULE_FILE = REPO_ROOT / "charts" / "tinycrm" / "files" / "crowdsec-appsec-rules.yaml"
ROUTE_TREE = REPO_ROOT / "frontend-next" / "src" / "routeTree.gen.ts"
PUBLIC_DIR = REPO_ROOT / "frontend-next" / "public"
REGENERATE = (
    "cd backend && uv run python scripts/export_appsec_rules.py"
    " > ../charts/tinycrm/files/crowdsec-appsec-rules.yaml"
)

HOST = gen.ingress_host()
SAMPLE_ID = "6f0c1d2e-3a4b-4c5d-8e9f-0a1b2c3d4e5f"  # fixed: xdist needs stable test ids

# Production does not serve these (api_docs_urls in app/main.py).
DOCS_PATHS = {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}


def _matches(match: dict[str, Any], value: str) -> bool:
    if match["type"] == "equals":
        result = value == match["value"]
    else:
        # Coraza compiles with (?sm). Python's re has no \z before 3.14.
        result = re.search(match["value"].replace(r"\z", r"\Z"), value, re.S | re.M) is not None
    return bool(result != bool(match.get("not", False)))


def flagged(method: str, path: str, host: str = HOST) -> bool:
    """True when some rule of the committed file matches the request."""
    rules = yaml.safe_load(RULE_FILE.read_text())["rules"]
    for rule in rules:
        for condition in rule["and"]:
            zone = condition["zones"][0]
            value = {"METHOD": method, "URI": path, "HEADERS": host}[zone]
            if not _matches(condition["match"], value):
                break
        else:
            return True
    return False


def allowed(method: str, path: str, host: str = HOST) -> bool:
    return not flagged(method, path, host)


def _concrete(path_format: str) -> str:
    """Fill the {params} of a route with a sample value."""
    return re.sub(r"\{[^}]+\}", "abc", path_format)


def _routes() -> list[tuple[str, str]]:
    return _unlisted(app, allowed_check=False)


def _unlisted(target: FastAPI, *, allowed_check: bool = True) -> list[tuple[str, str]]:
    """(method, concrete path) of every route; with allowed_check, only the flagged."""
    out: list[tuple[str, str]] = []
    for ctx in iter_route_contexts(target.routes):
        if ctx.path_format is None or ctx.path_format in DOCS_PATHS:
            continue
        for method in ctx.methods or ():
            # Production serves the API under /api (the ingress strips it).
            path = _concrete(gen.API_PREFIX + ctx.path_format)
            if not allowed_check or flagged(method, path):
                out.append((method, path))
    return out


def test_rule_file_matches_generator_output() -> None:
    fresh = gen.render(gen.build_allowlist(), gen.ingress_host())
    assert RULE_FILE.read_text() == fresh, (
        f"{RULE_FILE.relative_to(REPO_ROOT)} is out of date. Regenerate it:\n  {REGENERATE}"
    )


def test_render_is_deterministic() -> None:
    first = gen.render(gen.build_allowlist(), HOST)
    assert first == gen.render(gen.build_allowlist(), HOST)
    assert "&id" not in first and "*id" not in first  # no YAML anchors


def test_every_app_route_is_allowed() -> None:
    routes = _routes()
    # Included routers must be expanded, or this test checks almost nothing.
    assert ("GET", "/api/contacts/") in routes
    assert ("GET", "/api/contacts/abc") in routes
    assert ("GET", "/api/calendar/abc.ics") in routes  # include_in_schema=False
    assert len(routes) > 100
    missing = [r for r in routes if flagged(*r)]
    assert not missing, (
        f"Routes the rule file does not allow; regenerate it:\n  {REGENERATE}\n{missing}"
    )


def test_a_route_missing_from_the_file_is_reported() -> None:
    other = FastAPI()

    @other.get("/brand-new-route")
    def brand_new() -> None: ...

    assert _unlisted(other) == [("GET", "/api/brand-new-route")]


def _react_paths() -> list[str]:
    source = ROUTE_TREE.read_text()
    block = source.split("export interface FileRoutesByFullPath {")[1].split("}")[0]
    return [re.sub(r"\$\w+", "abc", p) for p in re.findall(r"'([^']+)':", block)]


def test_every_react_route_and_public_file_is_allowed() -> None:
    pages = _react_paths()
    assert len(pages) > 50
    files = [
        "/" + p.relative_to(PUBLIC_DIR).as_posix() for p in PUBLIC_DIR.rglob("*") if p.is_file()
    ]
    assert "/icons/icon-192.png" in files
    extra = ["/index.html", "/config.json", "/version.json", "/assets/index-abc123.js", "/next"]
    for path in pages + files + extra:
        for method in ("GET", "HEAD"):
            assert allowed(method, path), f"{method} {path} would be flagged; regenerate the file"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/wp-admin"),
        ("GET", "/.env"),
        ("GET", "/api/docs"),
        ("GET", "/health"),
        ("GET", "/docs"),
        ("PUT", f"/api/contacts/{SAMPLE_ID}"),
        ("POST", "/contacts"),
        ("TRACE", "/"),
        ("GET", "/assets/a/b"),
        ("GET", "/wp-admin\n/api/health"),
        ("GET", "/api/health\n/wp-admin"),
    ],
)
def test_unknown_requests_are_flagged(method: str, path: str) -> None:
    assert flagged(method, path)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/health"),
        ("GET", "/api/health/"),
        ("POST", "/api/contacts/"),
        ("PATCH", f"/api/contacts/{SAMPLE_ID}"),
        ("GET", "/contacts/abc/edit"),
        ("GET", "/next/contacts"),
    ],
)
def test_known_requests_are_allowed(method: str, path: str) -> None:
    assert allowed(method, path)


def test_other_hosts_are_never_flagged() -> None:
    assert allowed("GET", "/wp-admin", host="other.example.org")
    assert flagged("GET", "/wp-admin", host=HOST + ":443")
    assert flagged("GET", "/wp-admin", host=HOST.upper())


def test_calendar_feed_allows_head() -> None:
    assert allowed("HEAD", "/api/calendar/abc.ics")
    assert allowed("GET", "/api/calendar/abc.ics")


def test_host_with_trailing_dot_is_still_covered() -> None:
    assert flagged("GET", "/wp-admin", host=HOST + ".")
    assert flagged("GET", "/wp-admin", host=HOST + ".:443")
    assert allowed("GET", "/api/health", host=HOST + ".")


def test_frontend_allowances_come_from_their_sources() -> None:
    assert gen.frontend_pages() == sorted(set(gen.frontend_pages()))
    assert "/account/blocked-companies" in gen.frontend_pages()
    assert "/contacts/{contactId}/edit" in gen.frontend_pages()
    assert "/icons/icon-192.png" in gen.frontend_public_files()
