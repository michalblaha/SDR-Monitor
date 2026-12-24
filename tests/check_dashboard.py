"""Chromium acceptance test; writes only to an explicitly identified demo stack."""

import os
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright


def chat_demo(page):
    page.click("#analyses .analyze")
    page.select_option("#scope", "ism868")
    page.select_option("#period", "custom")
    start = page.input_value("#from-time")
    end = page.input_value("#to-time")
    assert start < end
    page.fill("#from-time", end)
    page.click("#request-submit")
    expect(page.locator("#request-error")).to_contain_text("24 hodin")
    page.select_option("#period", "900")
    question = "Co se změnilo na 868,35 MHz?"
    page.fill("#question", question)
    page.screenshot(path=".run/demo-question.png")
    page.click("#request-submit")
    expect(page.locator("#chat-original")).to_contain_text(question, timeout=10000)
    expect(page.locator("#chat-original")).to_contain_text("Simulovaná odpověď", timeout=20000)
    assert "#chat/question-" in page.url
    address = page.url
    page.click("#chat-original .measured summary")
    expect(page.locator("#chat-original .measured")).to_contain_text("Obsazenost")
    expect(page.locator("#chat-original .measured tbody tr").nth(3).locator("td").first).to_have_text(
        re.compile(r"\d+,\d{4} %")
    )
    page.screenshot(path=".run/demo-answer.png")
    page.click("#chat-original .measured summary")
    page.locator("#starters button").first.click()
    expect(page.locator("#followup")).to_have_value("Co nejvíc vybočuje?")
    page.fill("#followup", "Kdy bylo maximum?")
    page.press("#followup", "Shift+Enter")
    page.keyboard.insert_text("Jak často se opakovalo?")
    page.press("#followup", "Enter")
    expect(page.locator("#chat-replies")).to_contain_text("s kontextem", timeout=20000)
    expect(page.locator("#chat-replies .turn")).to_have_count(1)
    page.reload()
    expect(page.locator("#chat-replies")).to_contain_text("Jak často se opakovalo?")
    page.screenshot(path=".run/demo-chat.png")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.locator("#chat").evaluate(
        "(e) => e.scrollWidth <= e.clientWidth && e.scrollHeight <= e.clientHeight"
    )
    assert page.locator("#chat-log").evaluate("(e) => e.scrollWidth <= e.clientWidth")
    page.screenshot(path=".run/demo-chat-mobile.png")
    page.click("#chat .cancel")
    page.wait_for_url("**/#analyses")
    page.click("#only-threads")
    expect(page.locator("#jobs")).to_contain_text("Jak často se opakovalo?", timeout=10000)
    page.locator("#jobs .chat-link").first.click()
    page.wait_for_url(address)
    expect(page.locator("#chat-replies")).to_contain_text("s kontextem")
    page.go_back()
    expect(page.locator("#chat")).not_to_be_visible()
    print("New question, measurement evidence, follow-up, reload and mobile chat OK")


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
        page.click("#chart", position={"x": 180, "y": 120})
        page.click("#monitor .analyze")
        expect(page.locator("#scope")).to_have_value("ism868")
        page.click("#ask-frequency")
        expect(page.locator("#question")).to_have_value(
            re.compile(r"Jak se změnila aktivita na .* MHz.*")
        )
        page.fill("#question", "")
        page.click("#request .cancel")
        page.locator("#bands button").first.click()
        expect(page.locator("#extent")).to_contain_text("430", timeout=12000)
        page.click("#edge433")
        expect(page.locator("#extent")).to_have_text("439,704–440,500 MHz")
        expect(page.locator("#updated")).to_contain_text("Aktualizace", timeout=12000)
        page.click("#reset")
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
            chat_demo(page)
        else:
            page.click("#save .cancel")
            page.click("nav a[href='#analyses']")
            if page.locator("#jobs .chat-link").count():
                page.locator("#jobs .chat-link").first.click()
                expect(page.locator("#chat-scope")).to_contain_text("·")
                page.click("#chat .cancel")
                page.wait_for_url("**/#analyses")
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
