"""swbp_js_check — do these JavaScript files parse, link and name real things? (D-290)

A JavaScript file used to be accepted by whatever text its smoke check searched
for. This runs none of the code. It parses each file and reports a syntax error
or a name declared twice; an import of a file or a name that does not exist,
also in the files that import this one; and a name used but declared nowhere,
which is an error the moment that line runs.

    python3 -m swbp_js_check [--base DIR] [--pending FILE]... --roots DIR... -- FILE...

--base holds the project as it was: a problem that was already there is not
reported again (a file that does not parse always is). --pending names files
this milestone has still to write. Exit 0 clean, 1 with findings, 3 when the
sandbox image has no node to parse with.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent


def node() -> str | None:
    """Playwright ships node; an app's own image may carry another."""
    try:
        import playwright
        bundled = Path(playwright.__file__).parent / "driver/node"
        if bundled.is_file():
            return str(bundled)
    except ImportError:
        pass
    return shutil.which("node")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", type=Path)
    parser.add_argument("--pending", action="append", default=[])
    parser.add_argument("--roots", nargs="+", required=True)
    parser.add_argument("files", nargs="+")
    args = parser.parse_args()
    binary = node()
    if binary is None:
        print("no node in the sandbox image")
        return 3
    names = [n for line in (HERE / "swbp_js_globals.txt").read_text().splitlines()
             if not line.startswith("#") for n in line.split()]
    request = {"files": args.files, "pending": args.pending, "roots": args.roots, "names": names,
               "base": str(args.base) if args.base and args.base.is_dir() else None}
    done = subprocess.run([binary, "--expose-internals", str(HERE / "swbp_js_check.cjs")],
                          input=json.dumps(request), capture_output=True, text=True)
    if done.returncode not in (0, 1):
        sys.exit(f"JavaScript check could not run: {done.stderr.strip()[-600:]}")
    print(done.stdout, end="")
    return done.returncode


if __name__ == "__main__":
    # A crash must not look like findings (1) or like a missing node (3).
    try:
        code = main()
    except Exception as error:      # noqa: BLE001 — reported, then a distinct exit status
        print(f"JavaScript check could not run: {error}")
        code = 2
    sys.exit(code)
