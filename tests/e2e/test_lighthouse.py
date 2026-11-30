import json
import shutil
import subprocess
from pathlib import Path

import pytest
from playwright.sync_api import Browser

from haatly.stores.public import StoreStatus
from tests.e2e.conftest import SCREENSHOTS, LiveSite, new_context
from tests.world import Seeder

pytestmark = pytest.mark.e2e
LIGHTHOUSE = "lighthouse@12.8.2"
TARGETS = {"performance": 0.8, "accessibility": 0.9, "best-practices": 0.9}
REPORTS = SCREENSHOTS.parent / "lighthouse"


def seed(site: LiveSite) -> str:
    async def work(seeder: Seeder) -> str:
        owner = await seeder.user("owner")
        store = await seeder.store(owner, StoreStatus.ACTIVE, published=True)
        for position in range(12):
            product = await seeder.product(
                store, title=f"Handloom saree {position}", category="sarees"
            )
            await seeder.variant(product, 150_000 + position * 1000, size="Free size", colour="red")
        return str(product.id)

    return site.seed(work)


def audit(url: str, name: str) -> dict[str, float]:
    npx = shutil.which("npx")
    if npx is None:
        pytest.fail("Node's npx is needed to run Lighthouse")
    REPORTS.mkdir(parents=True, exist_ok=True)
    output = REPORTS / f"{name}.json"
    command = [
        npx,
        "--yes",
        LIGHTHOUSE,
        url,
        "--quiet",
        "--output=json",
        f"--output-path={output}",
        "--only-categories=performance,accessibility,best-practices",
        "--chrome-flags=--headless=new --no-sandbox",
    ]
    subprocess.run(command, check=True, timeout=300, encoding="utf-8")  # noqa: S603
    report = json.loads(Path(output).read_text(encoding="utf-8"))
    return {key: report["categories"][key]["score"] for key in TARGETS}


def test_lighthouse_mobile_scores(site: LiveSite) -> None:
    product_id = seed(site)
    pages = {"home": "/", "listing": "/c/sarees", "product": f"/p/{product_id}"}
    results = {name: audit(site.origin + path, name) for name, path in pages.items()}
    summary = REPORTS / "summary.json"
    summary.write_text(json.dumps(results, indent=2), encoding="utf-8")
    misses = [
        f"{name} {key} {score:.2f} < {TARGETS[key]}"
        for name, scores in results.items()
        for key, score in scores.items()
        if score < TARGETS[key]
    ]
    assert misses == [], misses


def test_the_site_is_installable(browser: Browser, site: LiveSite) -> None:
    context = new_context(browser, site, mobile=True)
    page = context.new_page()
    page.goto("/")
    assert page.evaluate("navigator.serviceWorker.ready.then(() => true)")
    page.reload()
    page.wait_for_function("navigator.serviceWorker.controller !== null")
    session = context.new_cdp_session(page)
    errors = session.send("Page.getInstallabilityErrors")
    assert errors["installabilityErrors"] == []
    manifest = session.send("Page.getAppManifest")
    assert manifest["errors"] == []
    page.context.set_offline(True)
    page.goto("/c/kurtas")
    assert "You are offline" in page.content()
    context.close()
