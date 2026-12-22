"""Run the genuine ContinuousMonitor unattended with timestamped process logs."""

import argparse
import logging
import sys
import threading
import time
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run NightOwl continuous monitoring with durable process logs."
    )
    parser.add_argument(
        "--repository",
        required=True,
        help="Repository directory whose ContinuousMonitor should run.",
    )
    parser.add_argument(
        "--interval-seconds",
        type=int,
        default=300,
        help="Seconds between monitor cycles (default: 300).",
    )
    parser.add_argument(
        "--review-interval-seconds",
        type=int,
        default=1800,
        help="Seconds between scheduled full agent/Sonar reviews (default: 1800).",
    )
    parser.add_argument(
        "--duration-hours",
        type=float,
        default=0.0,
        help="Stop gracefully after this many hours; 0 means run until stopped.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    repository = Path(args.repository).expanduser().resolve()
    if not repository.is_dir():
        raise SystemExit(f"Repository directory does not exist: {repository}")

    # Import the monitor implementation from the requested repository so a
    # frozen validation checkout runs its own verified revision.
    if str(repository) not in sys.path:
        sys.path.insert(0, str(repository))

    from src.monitoring.engine import ContinuousMonitor

    logs_dir = repository / "logs"
    logs_dir.mkdir(exist_ok=True)
    process_log = logs_dir / "monitor_process.log"

    formatter = logging.Formatter(
        "%(asctime)s.%(msecs)03dZ %(levelname)s %(message)s",
        datefmt="%Y-%m-%dT%H:%M:%S",
    )
    formatter.converter = time.gmtime
    file_handler = logging.FileHandler(process_log, encoding="utf-8")
    file_handler.setFormatter(formatter)
    stream_handler = logging.StreamHandler(sys.stdout)
    stream_handler.setFormatter(formatter)
    logging.basicConfig(
        level=logging.INFO,
        handlers=[file_handler, stream_handler],
        force=True,
    )

    monitor = ContinuousMonitor(
        repository_path=str(repository),
        interval_seconds=args.interval_seconds,
        review_interval_seconds=args.review_interval_seconds,
    )

    timer = None
    if args.duration_hours and args.duration_hours > 0:
        seconds = args.duration_hours * 3600
        timer = threading.Timer(seconds, monitor.request_stop)
        timer.daemon = True
        timer.start()

    logging.info(
        "Unattended monitor starting: repository=%s interval_seconds=%s "
        "review_interval_seconds=%s duration_hours=%s",
        repository,
        args.interval_seconds,
        args.review_interval_seconds,
        args.duration_hours,
    )
    try:
        monitor.run()
    finally:
        if timer is not None:
            timer.cancel()
        logging.info("Unattended monitor process exiting.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
