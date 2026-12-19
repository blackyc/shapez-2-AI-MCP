"""CLI: validate every design under knowledge/designs (standard library only).

Usage: python tools/validate_designs.py [--root knowledge/designs]
Exit code 0 = all designs valid, 1 = at least one issue.
"""

import argparse
import os
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import designs  # noqa: E402


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate shapez 2 design layouts")
    parser.add_argument("--root", default=os.path.join(ROOT_DIR, "knowledge", "designs"))
    args = parser.parse_args(argv)
    if not os.path.isdir(args.root):
        print("no designs directory: %s" % args.root)
        return 0
    entries = designs.list_designs(args.root)
    if not entries:
        print("no designs found in %s" % args.root)
        return 0
    failures = 0
    for entry in entries:
        if "error" in entry:
            failures += 1
            print("FAIL %s: %s" % (entry.get("id"), entry.get("error")))
            continue
        issues = entry.get("issues") or []
        if issues:
            failures += 1
            print("FAIL %s: %s" % (entry["id"], "; ".join(issues)))
            continue
        print("OK   %s (%d buildings, %sx%s)" % (
            entry["id"], entry.get("building_count", 0),
            (entry.get("size") or {}).get("width", "?"), (entry.get("size") or {}).get("height", "?")))
    print("%d design(s), %d invalid" % (len(entries), failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
