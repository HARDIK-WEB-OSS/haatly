import hashlib
import json
from functools import cache
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Request
from fastapi import Path as PathParam
from fastapi.responses import HTMLResponse, JSONResponse, Response
from pydantic_settings import BaseSettings, SettingsConfigDict

from haatly.web.adapters.render import BASE_POLICY, ENV, HERE, security_headers

STATIC = HERE / "static"
TYPES = {
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".png": "image/png",
    ".svg": "image/svg+xml",
    ".webmanifest": "application/manifest+json",
}
LONG_CACHE = "public, max-age=604800"


class AndroidSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="HAATLY_", env_file=".env", extra="ignore", hide_input_in_errors=True
    )

    android_package: str = "in.haatly.app"
    android_cert_sha256: str = ""

    @property
    def fingerprints(self) -> list[str]:
        return [
            item.strip().upper() for item in self.android_cert_sha256.split(",") if item.strip()
        ]


@cache
def static_bytes(relative: str) -> bytes:
    target = (STATIC / relative).resolve()
    if STATIC.resolve() not in target.parents or not target.is_file():
        raise FileNotFoundError(relative)
    return target.read_bytes()


@cache
def asset_version() -> str:
    digest = hashlib.sha256()
    for name in ("app.css", "app.js", "htmx.min.js"):
        digest.update(static_bytes(name))
    return digest.hexdigest()[:12]


router = APIRouter(include_in_schema=False)


@router.get("/static/{relative:path}")
async def static(relative: Annotated[str, PathParam(max_length=120)]) -> Response:
    suffix = Path(relative).suffix
    if suffix not in TYPES:
        return Response(status_code=404)
    try:
        body = static_bytes(relative)
    except FileNotFoundError:
        return Response(status_code=404)
    headers = {"Cache-Control": LONG_CACHE, "X-Content-Type-Options": "nosniff"}
    return Response(body, media_type=TYPES[suffix], headers=headers)


@router.get("/sw.js")
async def service_worker() -> Response:
    text = static_bytes("sw.js").decode("utf-8").replace("__VERSION__", asset_version())
    headers = {
        "Cache-Control": "no-cache",
        "Service-Worker-Allowed": "/",
        "X-Content-Type-Options": "nosniff",
    }
    return Response(text, media_type=TYPES[".js"], headers=headers)


@router.get("/manifest.webmanifest")
async def manifest() -> Response:
    body = {
        "name": "Haatly",
        "short_name": "Haatly",
        "description": "Shop from local sellers you trust.",
        "id": "/",
        "start_url": "/?source=pwa",
        "scope": "/",
        "display": "standalone",
        "orientation": "portrait",
        "background_color": "#ffffff",
        "theme_color": "#a3155a",
        "categories": ["shopping", "lifestyle"],
        "icons": [
            {"src": "/static/icons/icon-192.png", "sizes": "192x192", "type": "image/png"},
            {"src": "/static/icons/icon-512.png", "sizes": "512x512", "type": "image/png"},
            {
                "src": "/static/icons/maskable-512.png",
                "sizes": "512x512",
                "type": "image/png",
                "purpose": "maskable",
            },
        ],
    }
    headers = {"Cache-Control": "public, max-age=3600"}
    return Response(json.dumps(body), media_type=TYPES[".webmanifest"], headers=headers)


@router.get("/offline")
async def offline() -> HTMLResponse:
    body = ENV.get_template("offline.html").render()
    headers = security_headers(BASE_POLICY, private=False)
    return HTMLResponse(body, headers=headers)


@router.get("/.well-known/assetlinks.json")
async def asset_links(request: Request) -> JSONResponse:
    android: AndroidSettings = request.app.state.android
    statements = []
    if android.fingerprints:
        statements.append(
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": android.android_package,
                    "sha256_cert_fingerprints": android.fingerprints,
                },
            }
        )
    return JSONResponse(statements, headers={"Cache-Control": "public, max-age=3600"})
