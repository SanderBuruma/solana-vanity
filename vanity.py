#!/usr/bin/env python3
"""
Solana vanity address generator.

Usage:
    python vanity.py --starts-with CAFE
    python vanity.py --ends-with pump
    python vanity.py --contains degen -i
    python vanity.py --regex "^(CAFE|DEAD)"
    python vanity.py --starts-with CAFE --count 5 --workers 16 --output results.csv

Distribution note: Solana addresses are NOT uniformly distributed across all base58
characters. The first character is skewed — '2'-'9' and 'A'-'H' appear ~3-4x more
often than expected, while 'K'-'Z' and all lowercase letters are ~20x rarer.
This means a prefix starting with 'S' or lowercase takes much longer than average.
"""
import argparse
import csv
import multiprocessing
import os
import queue
import re
import signal
import sys
import time
from multiprocessing import Event, Queue

import base58
from solders.keypair import Keypair
from solders.pubkey import Pubkey

BASE58_ALPHABET = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")
# excluded: 0 (zero), O (capital o), I (capital i), l (lowercase L)

# Approximate first-character multipliers (empirical, relative to uniform 1/58).
# Characters in RARE_FIRST_CHARS occur ~10-20x less often than the uniform expectation.
RARE_FIRST_CHARS = set("KLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")


def validate_b58(s: str, case_insensitive: bool) -> list[str]:
    """Return list of characters that can never appear in a base58 address."""
    if case_insensitive:
        invalid = [c for c in s if c.upper() not in BASE58_ALPHABET and c.lower() not in BASE58_ALPHABET]
    else:
        invalid = [c for c in s if c not in BASE58_ALPHABET]
    return invalid


def worker(
    pattern: re.Pattern,
    match_mode: str,
    target: str,
    case_insensitive: bool,
    result_queue: Queue,
    stop_event: Event,
) -> None:
    _Keypair = Keypair
    _Pubkey_from_bytes = Pubkey.from_bytes
    count = 0
    batch = 0
    try:
        while True:
            batch += 1
            if batch >= 1000:
                batch = 0
                if stop_event.is_set():
                    break
            kp = _Keypair()
            count += 1
            kp_bytes = kp.to_bytes()
            addr = str(_Pubkey_from_bytes(kp_bytes[32:]))
            if match_mode == "starts_with":
                hit = addr.lower().startswith(target) if case_insensitive else addr.startswith(target)
            elif match_mode == "ends_with":
                hit = addr.lower().endswith(target) if case_insensitive else addr.endswith(target)
            elif match_mode == "contains":
                hit = target in addr.lower() if case_insensitive else target in addr
            else:
                hit = bool(pattern.search(addr))
            if hit:
                result_queue.put(("match", kp_bytes, addr))
    finally:
        result_queue.put(("done", count))


def fmt_time(seconds: float) -> str:
    s = int(seconds)
    if s < 60:
        return f"{s}s"
    return f"{s // 60}m {s % 60}s"


def main() -> None:
    cpu_count = multiprocessing.cpu_count()

    parser = argparse.ArgumentParser(
        description="Solana vanity address generator",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""examples:
  %(prog)s --starts-with CAFE
  %(prog)s --ends-with 42
  %(prog)s --contains moon -i
  %(prog)s --regex "^(CAFE|DEAD)"
  %(prog)s --starts-with CAFE --count 5 -w 16 --output wallets.csv

base58 excludes: 0 (zero), O (capital o), I (capital i), l (lowercase L)

distribution note: addresses starting with K-Z or any lowercase letter are ~20x
rarer than those starting with 2-9 or A-H — expect much longer search times.
        """,
    )
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--starts-with", metavar="PREFIX", help="address starts with PREFIX")
    group.add_argument("--ends-with", metavar="SUFFIX", help="address ends with SUFFIX")
    group.add_argument("--contains", metavar="STRING", help="address contains STRING")
    group.add_argument("--regex", metavar="PATTERN", help="custom regex pattern")
    parser.add_argument("-i", "--case-insensitive", action="store_true")
    parser.add_argument("-n", "--count", type=int, default=1, metavar="N",
                        help="stop after finding N matches (default: 1)")
    parser.add_argument("-w", "--workers", type=int, default=cpu_count,
                        help=f"parallel workers (default: {cpu_count})")
    parser.add_argument("-o", "--output", default="vanity.csv", metavar="FILE",
                        help="CSV output file (default: vanity.csv, appends if exists)")
    args = parser.parse_args()

    flags = re.IGNORECASE if args.case_insensitive else 0
    literal = args.starts_with or args.ends_with or args.contains
    if literal:
        invalid = validate_b58(literal, args.case_insensitive)
        if invalid:
            bad = "".join(sorted(set(invalid)))
            print(f"error: '{bad}' cannot appear in a base58 address (base58 excludes: 0, O, I, l)")
            sys.exit(1)

    if args.starts_with and args.starts_with[0] in RARE_FIRST_CHARS and not args.case_insensitive:
        print(f"warning: '{args.starts_with[0]}' is a rare first character (~20x rarer than 2-9/A-H prefix)")

    if args.starts_with:
        raw = f"^{re.escape(args.starts_with)}"
        match_mode = "starts_with"
        target = args.starts_with.lower() if args.case_insensitive else args.starts_with
    elif args.ends_with:
        raw = f"{re.escape(args.ends_with)}$"
        match_mode = "ends_with"
        target = args.ends_with.lower() if args.case_insensitive else args.ends_with
    elif args.contains:
        raw = re.escape(args.contains)
        match_mode = "contains"
        target = args.contains.lower() if args.case_insensitive else args.contains
    else:
        raw = args.regex
        match_mode = "regex"
        target = ""
    pattern = re.compile(raw, flags)

    result_queue: Queue = Queue()
    stop_event = Event()

    print(f"Pattern: {pattern.pattern}  |  target: {args.count}  |  workers: {args.workers}  |  output: {args.output}")
    print("Ctrl+C to abort\n")
    start = time.monotonic()

    procs = [
        multiprocessing.Process(
            target=worker,
            args=(pattern, match_mode, target, args.case_insensitive, result_queue, stop_event),
            daemon=True,
        )
        for _ in range(args.workers)
    ]
    for p in procs:
        p.start()

    def abort(sig, frame):
        stop_event.set()
        for p in procs:
            p.terminate()
        sys.exit("\nAborted.")

    signal.signal(signal.SIGINT, abort)

    write_header = not os.path.exists(args.output) or os.path.getsize(args.output) == 0
    matches = []

    with open(args.output, "a", newline="") as csvfile:
        writer = csv.writer(csvfile)
        if write_header:
            writer.writerow(["public_key", "private_key_b58"])

        total_done = 0
        total_keys = 0
        last_heartbeat = start

        while len(matches) < args.count or total_done < args.workers:
            try:
                msg = result_queue.get(timeout=10)
            except queue.Empty:
                elapsed = time.monotonic() - start
                print(f"  still searching... {fmt_time(elapsed)} elapsed", flush=True)
                last_heartbeat = time.monotonic()
                continue

            if msg[0] == "match" and len(matches) < args.count:
                _, kp_bytes, pubkey = msg
                privkey_b58 = base58.b58encode(kp_bytes).decode()
                matches.append((pubkey, privkey_b58))
                writer.writerow([pubkey, privkey_b58])
                csvfile.flush()
                elapsed = time.monotonic() - start
                print(f"[{len(matches)}/{args.count}] {pubkey}  ({elapsed:.2f}s)", flush=True)
                if len(matches) >= args.count:
                    stop_event.set()

            elif msg[0] == "done":
                total_done += 1
                total_keys += msg[1]

    for p in procs:
        p.join()

    elapsed = time.monotonic() - start
    print(f"\nDone — {len(matches)} match(es) saved to {args.output}  [{elapsed:.2f}s, {total_keys:,} keys, {total_keys/elapsed:,.0f} keys/s]")


if __name__ == "__main__":
    multiprocessing.freeze_support()
    main()
