#!/usr/bin/env python3
"""Sandbox entrypoint: hand the bind file to the grader, nothing more.

The live bot (bot.py) runs on my own machine during the race week.
Inside the grader sandbox there is no network and no key, so this
program only copies PREDICTED.json where the scorer expects it.
"""

import os
import shutil
import sys


def find_bind_file():
    # In the sandbox the repo lands at /bot; locally it sits next to me.
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (os.path.join(here, "PREDICTED.json"), "/bot/PREDICTED.json"):
        if os.path.exists(candidate):
            return candidate
    return None


def main():
    source = find_bind_file()
    if source is None:
        print("PREDICTED.json not found", file=sys.stderr)
        return 1
    out_dir = "/output" if os.path.isdir("/output") else os.path.join(os.getcwd(), "output")
    os.makedirs(out_dir, exist_ok=True)
    shutil.copyfile(source, os.path.join(out_dir, "PREDICTED.json"))
    print("copied PREDICTED.json to", out_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
