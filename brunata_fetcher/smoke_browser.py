"""Offline image-build check for Playwright Node and Chromium runtime libraries."""
from playwright.sync_api import sync_playwright


def main() -> None:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(
            headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"]
        )
        try:
            page = browser.new_page()
            page.set_content("<title>Brunata build check</title><p>ok</p>")
            assert page.title() == "Brunata build check"
            assert page.locator("p").inner_text() == "ok"
        finally:
            browser.close()
    print("Browser smoke passed: Node, Chromium and offline page rendering")


if __name__ == "__main__":
    main()
