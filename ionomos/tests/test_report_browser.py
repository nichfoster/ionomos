"""Optional browser check of the report's layout. Set CHROMIUM_PATH to a Chrome, Edge or Chromium executable and
install Playwright. Nothing is loaded from the web."""
import os

import pytest

from ionomos import downstream

LONG = "a-long-condition-name_24h_10uM vs another-long-condition-name_175-vs-DMSO_24h_DMSO"


@pytest.mark.skipif(not os.getenv("CHROMIUM_PATH"), reason="needs CHROMIUM_PATH")
def test_long_comparison_names_stay_inside_the_page_and_the_panel(tmp_path):
    playwright = pytest.importorskip("playwright.sync_api")
    table = tmp_path / "comparison.tsv"
    table.write_text(f"Protein ID\tGene Name\t{LONG}_log2 fold change\t{LONG}_p.val\t{LONG}_p.adj\n"
                     "P04406\tGAPDH\t4\t1e-8\t1e-7\nP00533\tEGFR\t-3\t1e-6\t1e-5\nP60709\tACTB\t0.1\t0.5\t0.6\n")
    report = downstream.analyze(tmp_path / "out", table=table, analysis_cfg={"enrichment": False}).report
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=os.environ["CHROMIUM_PATH"])
        for width in (390, 1440):
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.goto(report.as_uri())
            page.locator("#table tbody tr[data-i]").first.click()
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), width
            assert page.evaluate("""() => {
                const card = document.querySelector('#detail').parentElement.getBoundingClientRect();
                return [...document.querySelectorAll('#detail table')].every(
                    (t) => t.getBoundingClientRect().right <= card.right);
            }"""), width
            page.close()
        browser.close()
