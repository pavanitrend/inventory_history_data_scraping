"""Download Stock history reports for every account and load them into the table.

    uv run src/update_inventory_history.py --dry-run    download and check, no upload
    uv run src/update_inventory_history.py              download and upload

Options: --from YYYY-MM-DD (default 2026-01-01), --to YYYY-MM-DD (default today),
processed newest first.
--account NAME (repeatable). Accounts can also be set in .env as
SELLERBOARD_ACCOUNTS=name1,name2. Each file is deleted once its rows are in the
table, and the date is noted in downloads/done.log so a later run skips it.
Messages and errors are added to logs/cron.log.
"""
import argparse
import csv
import io
import re
import sys
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from urllib.parse import parse_qsl, urlencode

import pymysql
from playwright.sync_api import sync_playwright

from login import (REPORTS_URL, ROOT, load_env, log, log_in, open_stock_report,
                   require, run)

TABLE = "inventory_history_data"
DOWNLOADS = ROOT / "downloads"
DONE_LOG = DOWNLOADS / "done.log"  # one "account<TAB>date" line per finished date
START_DATE = date(2026, 1, 1)
# Account names exactly as in the top-right account menu, processed in this order,
# each with the brand_code of its rows.
ACCOUNTS = {
    "premiumcarproduct@gmail.com": "Econour",
    "Uk-AMZ": "Econour",
    "NexSeller": "Mr.cotton",
}
HEADER_HEIGHT = 90  # pixels; separates the header name from the menu entries

# Table column -> report header, lower-cased with spaces and symbols removed.
REQUIRED = {
    "asin": "asin",
    "sku": "sku",
    "marketplace": "marketplace",
    "fba_fbm_stock": "fbafbmstock",
    "fba_fbm_stock_value": "fbafbmstockvalue",
}
OPTIONAL = {"fnsku": "fnsku", "reserved": "reserved", "sent_to_fba": "senttofba"}
INTEGERS = {"fba_fbm_stock", "reserved", "sent_to_fba"}
ASIN = re.compile(r"[A-Z0-9]{10}")


# ---------- database ----------

def connect(env):
    require(env, "POWERBI_DB_HOST", "POWERBI_DB_USER", "POWERBI_DB_PASSWORD", "POWERBI_DB_NAME")
    return pymysql.connect(
        host=env["POWERBI_DB_HOST"],
        port=int(env.get("POWERBI_DB_PORT") or 3306),
        user=env["POWERBI_DB_USER"],
        password=env["POWERBI_DB_PASSWORD"],
        database=env["POWERBI_DB_NAME"],
        charset="utf8mb4",
    )


def blank_to_none(value):
    return None if value == "" else value


def upload(db, day, rows, brand):
    """Add new rows for this date and update the stored ones whose values changed.

    A row is the same row when its date, SKU and marketplace match, so loading a
    date again never adds it twice. SKUs are compared with their capital letters:
    "Abc" and "ABC" are different products. Only rows of the same brand_code are
    compared, so one brand never overwrites another.
    Returns (rows added, rows updated).
    """
    values = [c for c in [*REQUIRED, *OPTIONAL] if c not in ("sku", "marketplace")]
    try:
        with db.cursor() as cur:
            names = ", ".join(f"`{c}`" for c in ["id", "sku", "marketplace", *values])
            cur.execute(f"SELECT {names} FROM {TABLE} WHERE `date` = %s AND brand_code = %s",
                        (day, brand))
            stored = {}
            for row_id, sku, marketplace, *old in cur.fetchall():
                key = (str(sku), str(marketplace).lower())
                stored.setdefault(key, []).append((row_id, dict(zip(values, old))))

            # Pair each report row with one stored row. A SKU can be listed twice,
            # with and without an FNSKU, so rows with the same FNSKU pair first.
            pairs, waiting, new, changed = [], [], [], []
            for row in rows:
                key = (str(row["sku"]), str(row["marketplace"]).lower())
                candidates = stored.get(key, [])
                for i, (_, old) in enumerate(candidates):
                    if blank_to_none(old["fnsku"]) == blank_to_none(row.get("fnsku")):
                        pairs.append((row, candidates.pop(i)))
                        break
                else:
                    waiting.append((key, row))
            for key, row in waiting:
                if stored.get(key):
                    pairs.append((row, stored[key].pop(0)))
                else:
                    new.append(row)

            for row, (row_id, old) in pairs:
                # A column the report does not have keeps its stored value.
                if any(c in row and blank_to_none(row[c]) != blank_to_none(old[c])
                       for c in values):
                    changed.append((row_id, {c: row[c] for c in values if c in row}))

            for row_id, fields in changed:
                assignments = ", ".join(f"`{c}` = %s" for c in fields)
                cur.execute(f"UPDATE {TABLE} SET {assignments} WHERE id = %s",
                            (*fields.values(), row_id))

            if new:
                columns = ["date", "brand_code", *REQUIRED, *OPTIONAL]
                records = [[day, brand] + [row.get(c) for c in columns[2:]]
                           for row in new]

                cur.execute(f"SHOW COLUMNS FROM {TABLE} LIKE 'id'")
                if "auto_increment" not in cur.fetchone()[5]:
                    cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {TABLE} FOR UPDATE")
                    last_id = cur.fetchone()[0]
                    columns = ["id", *columns]
                    records = [[last_id + i, *r] for i, r in enumerate(records, 1)]

                names = ", ".join(f"`{c}`" for c in columns)
                marks = ", ".join(["%s"] * len(columns))
                cur.executemany(f"INSERT INTO {TABLE} ({names}) VALUES ({marks})", records)
        db.commit()
        return len(new), len(changed)
    except Exception:
        db.rollback()
        raise


# ---------- report file ----------

def normalise(header):
    return re.sub(r"[^a-z0-9]", "", str(header or "").lower())


def to_decimal(value):
    """Read 1234.5, 1,234.50, 1.234,50 or 12,50."""
    text = re.sub(r"[^0-9,.\-]", "", value)
    if text.rfind(",") > text.rfind("."):
        # A final comma is the decimal mark, unless it only groups thousands.
        if "." not in text and re.fullmatch(r"-?\d{1,3}(,\d{3})+", text):
            text = text.replace(",", "")
        else:
            text = text.replace(".", "").replace(",", ".")
    else:
        text = text.replace(",", "")
    return Decimal(text)


def convert(column, value):
    if value is None or value.strip() == "":
        return None
    if column in INTEGERS:
        return int(to_decimal(value))
    if column == "fba_fbm_stock_value":
        return to_decimal(value).quantize(Decimal("0.01"))
    return value.strip()


def read_lines(path):
    """Return the CSV's lines, whatever its encoding and separator."""
    data = path.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    header = text.split("\n", 1)[0]
    delimiter = max(";,\t", key=header.count)
    return csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)


def read_report(path, allow_missing):
    lines = read_lines(path)
    headers = [normalise(h) for h in next(lines)]

    positions = {}
    for column, header in {**REQUIRED, **OPTIONAL}.items():
        if header in headers:
            positions[column] = headers.index(header)

    rows = []
    for line in lines:
        row = {c: convert(c, line[i]) if i < len(line) else None
               for c, i in positions.items()}
        # ".missing" SKUs have the product name in the ASIN column and the ASIN
        # under FNSKU. The table stores the ASIN in both.
        if (not ASIN.fullmatch(row.get("asin") or "")
                and ASIN.fullmatch(row.get("fnsku") or "")):
            row["asin"] = row["fnsku"]
        if row.get("sku"):  # skips the "Totals" line
            rows.append(row)

    if not rows:
        return rows  # an empty report may leave out columns
    lost = [c for c in REQUIRED if c not in positions]
    optional_lost = [c for c in OPTIONAL if c not in positions]
    if optional_lost and not allow_missing:
        lost += optional_lost
    if lost:
        raise SystemExit(
            f"{path.name} has no column for: {', '.join(lost)}\n"
            f"Headers found: {headers}\n"
            "Nothing was uploaded for this date."
        )
    return rows


# ---------- download ----------

def download_report(page, day, path):
    """Download one date by setting it in the request the Download button sends.

    The page's calendar is not used: it keeps its default range (this week's
    Monday to today) whatever is selected.
    """
    open_stock_report(page)  # a fresh page clears the last download's popup
    stamp = str(int(datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()))

    def set_date(route):
        form = parse_qsl(route.request.post_data or "", keep_blank_values=True)
        form = [(key, stamp if key in ("from", "to") else value) for key, value in form]
        route.continue_(post_data=urlencode(form))

    page.route("**/export/createReport*", set_date)
    try:
        page.get_by_text(".CSV").click()
        with page.expect_download(timeout=180_000) as info:
            page.get_by_text("Download", exact=True).click()
    finally:
        page.unroute("**/export/createReport*")

    # Sellerboard names the file after the report date, so a wrong date shows here.
    name = info.value.suggested_filename
    if day.strftime("%d_%m_%Y") not in name:
        raise RuntimeError(f"Asked for {day}, but the downloaded file is {name}")
    part = path.with_suffix(".part")
    info.value.save_as(part)
    part.replace(path)  # a half-written file is never treated as downloaded


# ---------- accounts ----------

def find_text(page, text, in_header):
    for item in page.get_by_text(text, exact=True).all():
        box = item.bounding_box() if item.is_visible() else None
        if box and (box["y"] < HEADER_HEIGHT) == in_header:
            return item
    return None


def switch_account(page, name, accounts):
    """Pick an account in the top-right menu, then reopen the report."""
    page.goto(REPORTS_URL, wait_until="networkidle")
    if not find_text(page, name, in_header=True):
        known = dict.fromkeys([*accounts, *ACCOUNTS, "Summary Dashboard"])
        current = next(filter(None, (find_text(page, n, True) for n in known)), None)
        if not current:
            raise RuntimeError("Account menu not found in the header")
        current.click()
        page.get_by_text("Logged in as").wait_for()
        entry = find_text(page, name, in_header=False)
        if not entry:
            raise RuntimeError(f"Account '{name}' is not in the menu")
        entry.click()
        page.wait_for_timeout(3000)
        page.wait_for_load_state("networkidle")
        page.goto(REPORTS_URL, wait_until="networkidle")
        if not find_text(page, name, in_header=True):
            raise RuntimeError(f"Could not confirm the switch to '{name}'")
    open_stock_report(page)
    log.info(f"--- Account: {name}")


# ---------- main ----------

def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--from", dest="start", type=date.fromisoformat, default=START_DATE)
    parser.add_argument("--to", dest="end", type=date.fromisoformat,
                        default=date.today())
    parser.add_argument("--account", action="append", help="only this account")
    parser.add_argument("--dry-run", action="store_true", help="download only, no upload")
    parser.add_argument("--show", action="store_true",
                        help="open a visible browser window (needs a screen)")
    parser.add_argument("--force", action="store_true",
                        help="download again even if done.log lists the date")
    parser.add_argument("--allow-missing-columns", action="store_true",
                        help="upload even if FNSKU, reserved or sent-to-FBA is absent")
    args = parser.parse_args()

    env = load_env()
    require(env, "SB_EMAIL", "SB_PASSWORD")
    from_env = [a.strip() for a in env.get("SELLERBOARD_ACCOUNTS", "").split(",") if a.strip()]
    accounts = args.account or from_env or list(ACCOUNTS)
    unknown = [a for a in accounts if a not in ACCOUNTS]
    if unknown:
        sys.exit(f"Unknown account: {', '.join(unknown)}. Known: {', '.join(ACCOUNTS)}")
    # Newest first: from the end date back to the start date.
    days = [args.end - timedelta(days=i) for i in range((args.end - args.start).days + 1)]
    log.info(f"{len(days)} date(s) x {len(accounts)} account(s): {', '.join(accounts)}")
    if not args.dry_run:
        connect(env).close()  # stop early if the database settings are wrong

    done = set()
    if DONE_LOG.exists() and not args.dry_run:
        done = set(DONE_LOG.read_text(encoding="utf-8").splitlines())

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.show)
        page = browser.new_page(accept_downloads=True, viewport={"width": 1600, "height": 900})
        log_in(page, env)

        for account in accounts:
            folder = DOWNLOADS / re.sub(r"[^A-Za-z0-9._@-]+", "_", account)
            folder.mkdir(parents=True, exist_ok=True)
            day = None
            try:
                switch_account(page, account, accounts)
                for day in days:
                    key = f"{account}\t{day}"
                    if key in done and not args.force:
                        continue
                    path = folder / f"stock_history_{day.isoformat()}.csv"
                    if args.force or not path.exists():
                        download_report(page, day, path)
                    rows = read_report(path, args.allow_missing_columns)
                    if not rows:
                        log.info(f"{day}: report is empty")
                    elif args.dry_run:
                        log.info(f"{day}: {len(rows)} rows (dry run), first: {rows[0]}")
                    else:
                        with connect(env) as db:
                            added, updated = upload(db, day, rows, ACCOUNTS[account])
                            log.info(f"{day}: added {added}, updated {updated}, "
                                     f"of {len(rows)} rows")
                    if not args.dry_run:
                        if key not in done:
                            with DONE_LOG.open("a", encoding="utf-8") as done_file:
                                done_file.write(key + "\n")
                        path.unlink()  # only reached after the upload succeeded
            except Exception:
                (ROOT / "debug").mkdir(exist_ok=True)
                (ROOT / "debug" / "debug_page.html").write_text(page.content(), encoding="utf-8")
                page.screenshot(path=ROOT / "debug" / "debug_page.png")
                log.error(f"Failed: account {account}, date {day}. Saved debug/debug_page.html/.png.")
                raise
        browser.close()
    log.info("Finished")


if __name__ == "__main__":
    run(main)
