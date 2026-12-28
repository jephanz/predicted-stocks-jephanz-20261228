#!/usr/bin/env python3
"""Sandbox entrypoint for the predicted-stocks-week-01 entry.

The make.fun sandbox runs this file offline, twice, and expects a
byte-identical PREDICTED.json in the output directory each time.  All
scoring data is read by the house directly from predicted.gg; the only
job here is to hand over the bind receipt exactly as committed.

Directories come from the environment so the same file can be exercised
locally against temporary folders:

    MAKEFUN_BOT_DIR     where the repository is mounted (default /bot)
    MAKEFUN_OUTPUT_DIR  where results are collected   (default /output)

The copy is a plain byte-for-byte transfer: no re-serialisation, no
timestamps, no randomness.  Anything already sitting in the output
directory is left alone.
"""

import os
import shutil
import sys

RECEIPT_NAME = "PREDICTED.json"


def receipt_paths():
    """Resolve (source, destination) for the bind receipt."""
    bot_dir = os.environ.get("MAKEFUN_BOT_DIR") or "/bot"
    output_dir = os.environ.get("MAKEFUN_OUTPUT_DIR") or "/output"
    return (
        os.path.join(bot_dir, RECEIPT_NAME),
        os.path.join(output_dir, RECEIPT_NAME),
    )


def copy_receipt(source, destination):
    """Copy the receipt bytes verbatim, creating the output dir if needed."""
    with open(source, "rb") as handle:
        payload = handle.read()
    if not payload.strip():
        raise ValueError("PREDICTED.json is empty; refusing to hand over a blank receipt")
    parent = os.path.dirname(os.path.abspath(destination))
    os.makedirs(parent, exist_ok=True)
    # Write via a sibling temp name then rename, so a reader never sees a
    # half-written receipt if the sandbox kills us mid-copy.
    staging = destination + ".staging"
    with open(staging, "wb") as handle:
        handle.write(payload)
    os.replace(staging, destination)
    return len(payload)


def main():
    source, destination = receipt_paths()
    try:
        size = copy_receipt(source, destination)
    except FileNotFoundError:
        print(f"missing bind receipt: {source}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"could not copy bind receipt: {exc}", file=sys.stderr)
        return 1
    print(f"copied {RECEIPT_NAME} ({size} bytes) to {destination}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
