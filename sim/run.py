#!/usr/bin/env python3
"""Run a raw 2,048-byte image and print the trace as JSON Lines.

    python3 sim/run.py image.bin --cycles 100 --request 6:0x10 --port 5=0x00
"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from adderless_sim import Cpu, SimError  # noqa: E402
from bench import Bench  # noqa: E402


def _request(text):
    e0, vector = text.split(":")
    return int(e0, 0), int(vector, 0)


def _port(text):
    port, values = text.split("=")
    values = [int(v, 0) for v in values.split(",")]
    return int(port, 0), values[0] if len(values) == 1 else values


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("image", help="raw 2,048-byte ROM image")
    parser.add_argument("--cycles", type=int, required=True)
    parser.add_argument("--request", type=_request, action="append", default=[],
                        metavar="E0:VECTOR",
                        help="IRQ first sampled closing cycle E0, held to ACK")
    parser.add_argument("--port", type=_port, action="append", default=[],
                        metavar="P=BYTE[,BYTE...]",
                        help="bytes the peripheral on port P drives")
    args = parser.parse_args(argv)
    try:
        with open(args.image, "rb") as handle:
            cpu = Cpu(handle.read(), Bench(args.request, ports=dict(args.port)))
        for _ in range(args.cycles):
            print(json.dumps(cpu.step(), separators=(",", ":")))
    except (OSError, ValueError, SimError) as error:
        print(f"sim: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
