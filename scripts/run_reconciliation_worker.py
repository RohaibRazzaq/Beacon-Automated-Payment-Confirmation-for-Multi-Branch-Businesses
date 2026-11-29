"""Standalone CLI runner for Beacon's database-backed reconciliation worker."""

import argparse
import json
from pathlib import Path
import sys
import time

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.reconciliation_worker import run_merchant_reconciliation_sweep


def run_once(
    *, batch_size: int = 50, max_attempts: int = 5, stale_after_seconds: int = 60
) -> dict[str, object]:
    """Execute one bounded reconciliation pass across all merchants."""
    settings = get_settings()
    with SessionLocal() as db:
        result = run_merchant_reconciliation_sweep(
            db,
            merchant_id=None,
            stale_after_seconds=stale_after_seconds,
            batch_size=batch_size,
            max_attempts=max_attempts,
            settings=settings,
        )
    return result.to_dict()


def main() -> None:
    """Parse CLI arguments and run either once or on a bounded interval."""
    parser = argparse.ArgumentParser(description="Beacon Reconciliation Worker")
    parser.add_argument(
        "--once",
        action="store_true",
        help="Run a single bounded reconciliation sweep and exit.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=10.0,
        help="Polling interval in seconds when not using --once (default: 10).",
    )
    parser.add_argument(
        "--batch-size",
        type=int,
        default=50,
        help="Maximum tasks to process per sweep (default: 50).",
    )
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=5,
        help="Maximum bounded attempts per task (default: 5).",
    )
    args = parser.parse_args()

    if args.once:
        summary = run_once(
            batch_size=args.batch_size,
            max_attempts=args.max_attempts,
        )
        print(json.dumps(summary, indent=2))
        return

    print(
        f"Starting Beacon reconciliation worker loop (interval={args.interval}s, "
        f"batch_size={args.batch_size}, max_attempts={args.max_attempts}). Press Ctrl+C to stop."
    )
    try:
        while True:
            summary = run_once(
                batch_size=args.batch_size,
                max_attempts=args.max_attempts,
            )
            print(json.dumps(summary))
            time.sleep(max(1.0, args.interval))
    except KeyboardInterrupt:
        print("Beacon reconciliation worker stopped cleanly.")


if __name__ == "__main__":
    main()
