#!/usr/bin/env python3
"""Write a CrowdSec AppSec rule file that allows exactly what tinyCRM serves.

Everything the app answers is listed here by method and path: the API (from
``app.openapi()``, prefixed with ``/api`` because the WAF sees the public path,
before the ingress strips the prefix), the API routes that are hidden from the
schema, and the React frontend. A request to anything else -- ``/wp-admin``,
``/.env`` -- matches the rule. Nothing is validated beyond path and method;
Pydantic already validates bodies.

The file is committed as ``charts/tinycrm/files/crowdsec-appsec-rules.yaml`` and
shipped inside the Helm chart, so it is versioned with the app. A backend test
fails when it differs from this script's output.

Usage:
    python scripts/export_appsec_rules.py > ../charts/tinycrm/files/crowdsec-appsec-rules.yaml
"""

import re
import sys
from pathlib import Path
from typing import Any

import yaml

# Run directly (`python scripts/export_appsec_rules.py`) and Python puts this
# script's directory on sys.path, not the backend root -- so `app` wouldn't
# import.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.main import app  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
VALUES_FILE = REPO_ROOT / "charts" / "tinycrm" / "values.yaml"

RULE_NAME = "niecke/tinycrm-unknown-path"

# The ingress sends /api/* to the backend with the prefix stripped.
API_PREFIX = "/api"

# Routes registered with include_in_schema=False, so absent from the OpenAPI
# paths. (GET /tags/ is hidden too; the optional trailing slash covers it.)
HIDDEN_API_ROUTES: dict[str, set[str]] = {
    "GET": {"/calendar/{token}.ics", "/google/callback"},
    # A client may probe the feed with HEAD; allowed so the token in the path
    # does not end up in WAF alerts.
    "HEAD": {"/calendar/{token}.ics"},
    # Brevo's inbound-mail webhook (app/routers/inbound_mail.py).
    "POST": {"/inbound-mail/brevo"},
}

# The frontend allowances are read from their sources, so adding or removing a
# page or a file in public/ shows up when the rule file is regenerated (and the
# staleness test fails until it is):
#   pages -> FileRoutesByFullPath in frontend-next/src/routeTree.gen.ts
#            (`$param` becomes {param}; /x and /x/ end up as one regex)
#   files -> every file of frontend-next/public/, served as it is
ROUTE_TREE = REPO_ROOT / "frontend-next" / "src" / "routeTree.gen.ts"
PUBLIC_DIR = REPO_ROOT / "frontend-next" / "public"


def frontend_pages() -> list[str]:
    source = ROUTE_TREE.read_text()
    block = source.split("export interface FileRoutesByFullPath {")[1].split("}")[0]
    pages = [re.sub(r"\$(\w+)", r"{\1}", p) for p in re.findall(r"'([^']+)':", block)]
    assert pages, f"no routes found in {ROUTE_TREE}"
    return sorted(set(pages))


def frontend_public_files() -> list[str]:
    files = [
        "/" + p.relative_to(PUBLIC_DIR).as_posix() for p in PUBLIC_DIR.rglob("*") if p.is_file()
    ]
    assert files, f"no files found in {PUBLIC_DIR}"
    return sorted(files)


# Not in public/ (or the route tree): index.html comes from the build, config.json is mounted by
# the chart, version.json is written by the Dockerfile, and assets/ holds the
# hashed bundles.
FRONTEND_GENERATED = [
    "/index.html",
    "/config.json",
    "/version.json",
    "/assets/{file}",
]

FRONTEND_METHODS = ("GET", "HEAD")

# The old /next/ preview prefix, redirected by frontend-next/Caddyfile.
LEGACY_PREVIEW_EXACT = "/next"
LEGACY_PREVIEW_REGEX = r"\A/next/.*\z"

# Anything else is flagged, whatever the path.
KNOWN_METHODS = ("DELETE", "GET", "HEAD", "PATCH", "POST", "PUT")


def template_to_regex(template: str) -> str:
    """`/contacts/{id}` -> `\\A/contacts/[^/]+/?\\z`.

    \\A and \\z, not ^ and $: CrowdSec compiles patterns with (?m), where $
    also matches before a newline, so "/wp-admin\\n/api/health" would pass.
    The trailing slash is optional because FastAPI redirects between the forms.
    """
    parts = re.split(r"\{[^}]+\}", template)
    body = "[^/]+".join(re.escape(part) for part in parts)
    return rf"\A{body.rstrip('/')}/?\z" if body != "/" else r"\A/?\z"


def _api_methods() -> dict[str, set[str]]:
    """Method -> API path templates (with the /api prefix)."""
    found: dict[str, set[str]] = {}
    paths: dict[str, Any] = app.openapi()["paths"]
    for path, operations in paths.items():
        for method in operations:
            found.setdefault(method.upper(), set()).add(API_PREFIX + path)
    for method, hidden in HIDDEN_API_ROUTES.items():
        found.setdefault(method, set()).update(API_PREFIX + p for p in hidden)
    return found


def build_allowlist() -> dict[str, set[str]]:
    """Method -> the set of regexes a path may match."""
    allowed: dict[str, set[str]] = {}
    for method, templates in _api_methods().items():
        allowed.setdefault(method, set()).update(template_to_regex(t) for t in templates)
    frontend = frontend_pages() + frontend_public_files() + FRONTEND_GENERATED
    for method in FRONTEND_METHODS:
        bucket = allowed.setdefault(method, set())
        bucket.update(template_to_regex(t) for t in frontend)
        bucket.add(rf"\A{re.escape(LEGACY_PREVIEW_EXACT)}\z")
        bucket.add(LEGACY_PREVIEW_REGEX)
    return allowed


def ingress_host() -> str:
    values = yaml.safe_load(VALUES_FILE.read_text())
    host = values["ingress"]["host"]
    assert isinstance(host, str) and host
    return host


def _host_condition(host: str) -> dict[str, Any]:
    # The Host header may carry a port and a trailing dot (the absolute form).
    # One AppSec engine can serve several sites; without this condition the
    # rule would flag all of them.
    return {
        "zones": ["HEADERS"],
        "variables": ["Host"],
        "match": {"type": "regex", "value": rf"(?i)\A{re.escape(host)}\.?(?::[0-9]+)?\z"},
    }


def render(allowlist: dict[str, set[str]], host: str) -> str:
    rules: list[dict[str, Any]] = [
        {  # a method the app never uses
            "and": [
                _host_condition(host),
                {
                    "zones": ["METHOD"],
                    "match": {
                        "type": "regex",
                        "value": r"\A(?:" + "|".join(KNOWN_METHODS) + r")\z",
                        "not": True,
                    },
                },
            ]
        }
    ]
    # One rule per method: `not` exists on a single match but not on a group,
    # and CrowdSec expands and/or trees to at most 50 groups.
    for method in sorted(allowlist):
        rules.append(
            {
                "and": [
                    _host_condition(host),
                    {"zones": ["METHOD"], "match": {"type": "equals", "value": method}},
                    *(
                        {
                            "zones": ["URI"],
                            "match": {"type": "regex", "value": regex, "not": True},
                        }
                        for regex in sorted(allowlist[method])
                    ),
                ]
            }
        )
    document = {
        "name": RULE_NAME,
        "description": "tinyCRM: path or method not in the allowlist",
        "rules": rules,
    }

    class Dumper(yaml.SafeDumper):
        def ignore_aliases(self, data: Any) -> bool:
            # The Host condition repeats; anchors would make the file unreadable.
            return True

    header = "# Generated by backend/scripts/export_appsec_rules.py -- do not edit.\n"
    return header + yaml.dump(
        document, Dumper=Dumper, sort_keys=False, width=1_000_000, allow_unicode=True
    )


def main() -> None:
    sys.stdout.write(render(build_allowlist(), ingress_host()))


if __name__ == "__main__":
    main()
