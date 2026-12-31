# Sellerboard stock history loader

Downloads the **Stock history report** from [Sellerboard](https://app.sellerboard.com/)
for each date and account, and loads the rows into the `inventory_history_data` table.

## Requirements

- [uv](https://docs.astral.sh/uv/)
- A Sellerboard login with access to the accounts
- A MySQL user that can `SELECT`, `INSERT` and `UPDATE` `inventory_history_data`

## Setup

```
uv sync
uv run playwright install chromium
```

Create a `.env` file in this folder. It is ignored by git.

```
SB_EMAIL=
SB_PASSWORD=
POWERBI_DB_HOST=
POWERBI_DB_PORT=3306
POWERBI_DB_USER=
POWERBI_DB_PASSWORD=
POWERBI_DB_NAME=powerbidb
```

`SELLERBOARD_ACCOUNTS=name1,name2` is optional. Use the names exactly as the
top-right account menu shows them. The default is
`premiumcarproduct@gmail.com,Uk-AMZ,NexSeller`, processed in that order.
`NexSeller` rows get `brand_code` `Mr.cotton`, the others `Econour`.

## Usage

Load today and yesterday, for every account:

```
uv run run.py
```

Check one day first, without uploading:

```
uv run src/update_inventory_history.py --dry-run --from 2026-12-02 --to 2026-12-02
```

Then run the full load, from today back to 2026-01-01 for every account:

```
uv run src/update_inventory_history.py
```

| Option | Meaning |
| --- | --- |
| `--from YYYY-MM-DD` | First date (default 2026-01-01) |
| `--to YYYY-MM-DD` | Last date (default today); dates run newest first |
| `--account NAME` | Only this account; can be repeated |
| `--dry-run` | Download and check, no upload |
| `--show` | Open a visible browser window; by default it runs in the background |
| `--force` | Download again even if `done.log` lists the date |
| `--allow-missing-columns` | Upload even if FNSKU, reserved or sent-to-FBA is absent |

To only log in and open the report: `uv run src/login.py`

## Folders

| Path | Contents |
| --- | --- |
| `src/` | The two scripts |
| `logs/cron.log` | Every run's messages and errors, with date and time |
| `downloads/` | Report files waiting for upload, and `done.log` |
| `debug/` | Page and screenshot from the last failure |

## How it works

1. Logs in with "Keep me logged in" ticked.
2. Switches to each account and opens Reports > Stock history report.
3. Picks each date and downloads the CSV file to `downloads/<account>/`.
4. Adds rows (with the account's `brand_code`) whose SKU and marketplace are not yet stored for that date, and
   updates stored rows whose values have changed.

Rows are never deleted. Each downloaded file is deleted once
its rows are in the table, and the date is noted in `downloads/done.log`, so a
stopped run continues where it left off. Remove a line from that file to download
the date again. A dry run keeps its files.

## If it fails

- The page and a screenshot are saved in `debug/`, and the error is written to `logs/cron.log`.
  They can contain account data, so do not share them publicly.
- For a captcha or 2FA code, run with `--show` and complete it in the browser window (3 minutes).
- A "has no column for" message lists the headers the report actually has.
