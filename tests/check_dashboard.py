"""Chromium acceptance test; writes only to an explicitly identified demo stack."""

import os
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def run():
    url = os.getenv("SDR_TEST_URL", "http://127.0.0.1:18680")
    chrome = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            executable_path=str(chrome) if chrome.exists() else None, headless=True
        )
        page = browser.new_page(viewport={"width": 1440, "height": 960})
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.on("console", lambda msg: errors.append(msg.text) if msg.type == "error" else None)
        page.goto(url)
        expect(page.locator("#peak")).to_contain_text("MHz", timeout=12000)
        expect(page.locator("#water-caption")).to_contain_text("řádků", timeout=12000)
        Path(".run").mkdir(exist_ok=True)
        source = page.request.get(url + "/api/status").json()["source"]
        page.screenshot(path=f".run/{source}-dashboard.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        page.click("#plus")
        assert "863–870" not in page.inner_text("#extent")
        page.click("#reset")
        page.locator("#bands button").first.click()
        expect(page.locator("#extent")).to_contain_text("430", timeout=12000)
        page.select_option("#granularity", "minute")
        expect(page.locator("#water-caption")).to_contain_text("řádků", timeout=12000)
        page.select_option("#granularity", "hour")
        page.click("nav a[href='#analyses']")
        page.wait_for_selector("#jobs")
        page.screenshot(path=f".run/{source}-analyses.png", full_page=True)
        page.click("nav a[href='#events']")
        page.wait_for_selector("#events-list")
        page.click("nav a[href='#signals']")
        page.click("#add-label")
        page.fill("#frequency", "433.920")
        page.fill("#save input[name=name]", "Test senzoru")
        if source == "demo":
            page.click("#save button.primary")
            page.wait_for_selector("#labels strong")
            assert "Test senzoru" in page.inner_text("#labels")
            page.click("#labels button")
            page.wait_for_selector("#labels .empty")
            page.click("nav a[href='#monitor']")
            page.click("#monitor .analyze")
            page.click("#request button.primary")
            page.wait_for_selector("#analyses")
            expect(page.locator("#jobs")).to_contain_text("Ruční", timeout=12000)
        else:
            page.click("#save .cancel")
        page.set_viewport_size({"width": 390, "height": 844})
        page.click("nav a[href='#monitor']")
        expect(page.locator("#monitor")).to_be_visible()
        page.select_option("#granularity", "detail")
        expect(page.locator("#water-caption")).to_contain_text("řádků", timeout=12000)
        expect(page.locator("#peak")).to_contain_text("MHz", timeout=12000)
        page.screenshot(path=f".run/{source}-mobile.png", full_page=True)
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        print(source, "browser errors:", errors)
        assert not errors, errors
        browser.close()


if __name__ == "__main__":
    run()
