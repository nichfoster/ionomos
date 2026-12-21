"""Optional browser check. Set CYSARC_PACK to a local static build. Every web request is intercepted."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from ionomos import downstream

ROOT = "https://cysteine-atlas.pages.dev/"


def make_report(folder):
    table = folder / "comparison.tsv"
    table.write_text(
        "Protein ID\tGene Name\tA_log2 fold change\tA_p.val\tA_p.adj\tB_log2 fold change\tB_p.val\tB_p.adj\n"
        "sp|P04406|G3P_HUMAN|C152\tGAPDH\t4\t1e-8\t1e-7\t-2\t0.001\t0.01\n"
        "P00533\tEGFR\t-3\t1e-6\t1e-5\t3\t1e-8\t1e-7\n"
        "P04406;P00533\tGAPDH\t2\t0.001\t0.01\t2\t0.001\t0.01\n"
        "unknown\tP04406\t1\t0.1\t0.2\t2\t0.001\t0.01\n"
        "P00000\tAbsent\t0.5\t0.3\t0.4\t0.5\t0.3\t0.4\n"
        "P04406-2\tGAPDH\t-2\t0.002\t0.01\t1\t0.01\t0.04\n"
    )
    return downstream.analyze(folder / "out", table=table, analysis_cfg={"enrichment": False}).report


@pytest.mark.skipif(not os.getenv("CYSARC_PACK"), reason="needs a local CysARC pack")
def test_report_to_local_atlas(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    pack = Path(os.environ["CYSARC_PACK"]).resolve()
    report = make_report(tmp_path)
    requests, errors = [], []

    def serve(route):
        url = route.request.url
        if url.startswith(ROOT):
            path = (pack / (urlsplit(url).path.lstrip("/") or "index.html")).resolve()
            requests.append(url)
            if path.is_relative_to(pack) and path.is_file():
                return route.fulfill(path=path)
            return route.fulfill(status=404)
        if url.startswith("file:"):
            return route.continue_()
        route.abort()

    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM_PATH"))
        context = browser.new_context(service_workers="block")
        context.route("**/*", serve)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(report.as_uri())
        option = page.get_by_role("checkbox", name="Open CysARC")
        link = page.locator("#cysarc-link")
        status = page.locator("#cysarc-status")

        def row(i):
            return page.locator(f"#table tr[data-i='{i}']")

        def extreme(side):
            svg = page.locator("#volcano svg").first
            svg.evaluate("svg => window.scrollBy(0, svg.getBoundingClientRect().top - 175)")
            xy = svg.evaluate("""(svg, side) => {
                const dots = [...svg.querySelectorAll('circle')].sort((a,b) => a.cx.baseVal.value-b.cx.baseVal.value);
                const box = dots.at(side).getBoundingClientRect();
                return [box.x + box.width/2, box.y + box.height/2];
            }""", side)
            page.mouse.click(*xy)

        assert not option.is_checked()
        extreme(-1)
        assert page.locator("#detail .id").inner_text() == "sp|P04406|G3P_HUMAN|C152"
        assert link.get_attribute("href") == ROOT + "#/protein/P04406"
        assert {"noopener", "noreferrer"} <= set(link.get_attribute("rel").split())
        assert not requests
        option.focus()
        page.keyboard.press("Space")
        with page.expect_popup() as popup:
            extreme(-1)
        atlas = popup.value
        atlas.get_by_role("heading", name="GAPDH P04406").wait_for(timeout=5000)
        assert atlas.evaluate("!window.opener && !document.referrer")
        atlas.close()

        # A drag in web mode still only zooms.
        rect = page.locator('#volcano rect[fill="transparent"]').last.bounding_box()
        x, y = rect["x"] + 85, rect["y"] + 65
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 190, y + 160, steps=6)
        page.mouse.up()
        page.get_by_role("button", name="Reset zoom").click()
        assert len(context.pages) == 1
        page.locator("#sigonly").uncheck()
        row(0).focus()
        page.keyboard.press("Shift+Enter")
        assert page.locator("#pins .chip").count() == 1
        row(2).press("Enter")
        assert "no single" in status.inner_text() and not link.count()
        row(3).press("Space")
        assert not link.count() and len(context.pages) == 1
        page.locator("#table th[data-k=id]").click()
        with page.expect_popup() as popup:
            row(1).press("Enter")
        atlas = popup.value
        atlas.get_by_role("heading", name="EGFR P00533").wait_for(timeout=5000)
        atlas.close()
        assert page.evaluate("document.activeElement.dataset.i") == "1"
        page.locator("#comp").select_option(index=1)
        context.set_offline(True)
        page.wait_for_function("!navigator.onLine")
        extreme(-1)
        assert "Offline" in status.inner_text() and "P00533" in link.inner_text()
        context.set_offline(False)
        assert len(context.pages) == 1
        option.uncheck()
        row(4).press("Space")
        with page.expect_popup() as popup:
            link.press("Enter")
        atlas = popup.value
        atlas.get_by_text("No probe-labeled cysteines for this accession", exact=False).wait_for(timeout=5000)
        atlas.close()
        assert "P00000" in link.inner_text()
        row(5).press("Space")
        with page.expect_popup() as popup:
            link.press("Enter")
        atlas = popup.value
        atlas.locator(".isonote").wait_for(timeout=5000)
        assert "#/protein/P04406?iso=P04406-2" in atlas.url
        atlas.close()
        # Two coincident points in comparison B. Neither protein may open automatically.
        option.check()
        page.locator("#volcano svg").first.evaluate("svg => window.scrollBy(0, svg.getBoundingClientRect().top - 175)")
        xy = page.locator("#volcano svg").first.evaluate("""svg => {
            const points = [...svg.querySelectorAll("circle")].filter(p => p.getAttribute("fill") !== "none");
            const match = points.find(a => points.some(b => a !== b && a.cx.baseVal.value === b.cx.baseVal.value
                && a.cy.baseVal.value === b.cy.baseVal.value));
            const box = match.getBoundingClientRect();
            return [box.x + box.width/2, box.y + box.height/2];
        }""")
        page.mouse.click(*xy)
        assert "Overlapping" in status.inner_text() and not link.count()
        page.evaluate("() => { window.open = () => { throw new Error('Blocked'); }; }")
        row(0).press("Space")
        assert "Could not open" in status.inner_text() and "P04406" in link.inner_text()
        assert len(context.pages) == 1
        page.reload()
        assert not option.is_checked()
        assert len(context.pages) == 1

        # Exercise the shared MA renderer using the standard simulation with abundance values.
        page.goto((Path(__file__).parent / "js" / "fixture.html").as_uri())
        page.locator("#ma").click()
        extreme(-1)
        assert page.locator("#detail .id").inner_text() in link.inner_text()
        assert len(context.pages) == 1
        assert not errors
        browser.close()
