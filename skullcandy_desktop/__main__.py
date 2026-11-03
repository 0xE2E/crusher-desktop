# Skullcandy/crusher Desktop Companion — command-line entry point.

import argparse
import asyncio
import logging
import sys

from .server import main


def run() -> int:
    parser = argparse.ArgumentParser(description="Local desktop companion for your Skullcandy headphones.")
    parser.add_argument("--address", required=True, help="Bluetooth MAC address of your headphones")
    parser.add_argument("--port", type=int, default=8088, help="local web UI port (default 8088)")
    parser.add_argument("--heartbeat", type=float, default=5.0, help="keep-alive interval in seconds (default 5)")
    parser.add_argument("--debug", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        asyncio.run(main(args.address, args.port, args.heartbeat))
    except KeyboardInterrupt:
        print("\nbye")
    return 0


if __name__ == "__main__":
    sys.exit(run())
