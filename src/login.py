"""Log in to Sellerboard and open the Stock history report."""
import logging
import sys
from pathlib import Path

from playwright.sync_api import TimeoutError as PlaywrightTimeout
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent  # the project folder
LOG_FILE = ROOT / "logs" / "cron.log"
LOGIN_URL = "https://app.sellerboard.com/en/auth/login"
REPORTS_URL = "https://app.sellerboard.com/en/export"


log = logging.getLogger("sellerboard")


def setup_logging():
    """Send messages to the terminal and to logs/cron.log."""
    LOG_FILE.parent.mkdir(exist_ok=True)
    logging.basicConfig(
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.FileHandler(LOG_FILE, encoding="utf-8"),
                  logging.StreamHandler(sys.stdout)],
    )
    log.setLevel(logging.INFO)


def run(main):
    """Run a script's main(), recording why it stopped if it did."""
    setup_logging()
    try:
        main()
    except SystemExit as stop:
        if not isinstance(stop.code, str):
            raise
        log.error(stop.code)
        sys.exit(1)
    except KeyboardInterrupt:
        log.warning("Stopped by user")
        sys.exit(130)
    except Exception:
        log.exception("Run failed")
        sys.exit(1)


def load_env():
    values = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip("\"'")
    return values


def require(env, *keys):
    missing = [key for key in keys if not env.get(key)]
    if missing:
        sys.exit(f"Add these to .env and save the file: {', '.join(missing)}")


def log_in(page, env):
    page.goto(LOGIN_URL, wait_until="domcontentloaded")
    try:
        page.fill("#username", env["SB_EMAIL"])
        page.fill("#password", env["SB_PASSWORD"])
    except PlaywrightTimeout:
        # Playwright's own message would copy the typed values into the log.
        sys.exit("The login form was not found.")
    # "Keep me logged in": the label covers the checkbox, so click the label.
    if not page.is_checked("#keeploggedin"):
        page.click("label[for=keeploggedin]")
    page.click("button[type=submit]")
    try:
        # Long timeout leaves room to complete a captcha or 2FA code by hand.
        page.wait_for_url(lambda url: "/auth/" not in url, timeout=180_000)
    except PlaywrightTimeout:
        sys.exit("Login did not complete. Check the credentials or any on-screen prompt.")
    log.info("Logged in: %s", page.url)


def open_stock_report(page):
    # Reports page (the "Reports" item in the Profit menu), then the report.
    page.goto(REPORTS_URL, wait_until="domcontentloaded")
    page.get_by_text("Stock history report", exact=True).click()
    page.get_by_text("Select the file format").wait_for()


def main():
    env = load_env()
    require(env, "SB_EMAIL", "SB_PASSWORD")
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=False)
        page = browser.new_page()
        log_in(page, env)
        open_stock_report(page)
        input("Press Enter to close the browser...")
        browser.close()


if __name__ == "__main__":
    run(main)
