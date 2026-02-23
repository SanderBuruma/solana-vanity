#!/usr/bin/env python3
"""
Benchmark vanity.py by running --ends-with t32 --count 50.
Reports avg mining rate (keys/s).
"""
import re
import subprocess
import sys
import time
import os

SCRIPT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vanity.py")
PYTHON = os.path.join(os.path.dirname(os.path.abspath(__file__)), "venv/bin/python")
OUT = "/tmp/vanity_bench.csv"

# P(ends_with "t32") ≈ (1/58)^3 — used as fallback rate estimate
EXPECTED_KEYS_PER_MATCH = 58 ** 3


def run(workers=None):
    cmd = [PYTHON, SCRIPT, "--ends-with", "t32", "--count", "50", "-o", OUT]
    if workers:
        cmd += ["-w", str(workers)]

    print(f"Command: {' '.join(cmd)}\n{'─' * 60}")
    t0 = time.monotonic()
    result = subprocess.run(cmd, capture_output=True, text=True)
    wall = time.monotonic() - t0

    output = result.stdout
    print(output)

    # Parse keys/s from output line added in Round 1:
    # "Done — 50 match(es) saved to ... [12.34s, 9,755,600 keys, 64,002 keys/s]"
    m = re.search(r"([\d,]+)\s+keys/s", output)
    if m:
        rate = int(m.group(1).replace(",", ""))
        print(f"{'─' * 60}\nAvg mining rate: {rate:,} keys/s")
        return rate

    # Fallback: estimate from wall time assuming expected probability
    est_total = 50 * EXPECTED_KEYS_PER_MATCH  # ~9.75 M
    rate = int(est_total / wall)
    print(f"{'─' * 60}\nAvg mining rate (estimated): {rate:,} keys/s  [wall: {wall:.2f}s]")
    return rate


if __name__ == "__main__":
    workers = int(sys.argv[1]) if len(sys.argv) > 1 else None
    run(workers)
