"""Load today's and yesterday's Stock history report for every account: uv run run.py"""
import sys
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from login import run
from update_inventory_history import main

if __name__ == "__main__":
    today = date.today()
    yesterday = today - timedelta(days=1)
    # Options typed after run.py, such as --dry-run, still apply.
    sys.argv[1:] = ["--from", yesterday.isoformat(), "--to", today.isoformat(),
                    "--force", *sys.argv[1:]]
    run(main)
