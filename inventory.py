"""Step 1: READ-ONLY inventory of each Drive's My Drive.

Runs only `rclone lsjson` (a listing command; it cannot modify anything).
Usage:  python inventory.py [--rules rules.yaml] [remote ...]   (default: all accounts in rules)
Outputs per remote (next to the rules file):
  inventory/<remote>.json              full listing: hashes + metadata (owner etc.)
  inventory/<remote>.noshortcuts.json  same listing with shortcuts skipped
                                       (diff of the two = shortcut entries)
  inventory/inventory.log              commands, timings, stderr
  inventory/archive/                   previous snapshots (never overwritten)
"""
import datetime
import json
import pathlib
import subprocess
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # works under `python -I` too
import common  # noqa: E402

ap = common.arg_parser(__doc__)
ap.add_argument("remotes", nargs="*", help="rclone remotes to list (default: all accounts in the rules file)")
args = ap.parse_args()
CFG, DATA = common.load(args.rules)
REMOTES = args.remotes or common.remotes(CFG)
OUT = DATA / "inventory"
OUT.mkdir(exist_ok=True)
LOG = OUT / "inventory.log"

# Explicit, so the result doesn't depend on rclone.conf settings:
SCOPE = ["--drive-shared-with-me=false", "--drive-trashed-only=false"]


def log(msg):
    line = f"{datetime.datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def run(remote, extra, outfile):
    cmd = ["rclone", "lsjson", f"{remote}:", "-R", "--fast-list", *SCOPE, *extra]
    assert cmd[1] == "lsjson"  # guard: this script must only ever list
    log(f"RUN {' '.join(cmd)} > {outfile.name}")
    t = time.time()
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    if p.stderr.strip():
        log(f"STDERR {remote}: {p.stderr.strip()}")
    if p.returncode != 0:
        log(f"FAIL {remote} exit={p.returncode}")
        sys.exit(p.returncode)
    data = json.loads(p.stdout)
    if outfile.exists():                     # never overwrite: archive the previous snapshot
        arch = OUT / "archive"
        arch.mkdir(exist_ok=True)
        stamp = datetime.datetime.fromtimestamp(outfile.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
        outfile.rename(arch / f"{outfile.stem}.{stamp}.json")
    outfile.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    log(f"OK {remote}: {len(data)} entries in {time.time() - t:.0f}s -> {outfile}")


for r in REMOTES:
    run(r, ["--hash", "-M"], OUT / f"{r}.json")
    run(r, ["--drive-skip-shortcuts"], OUT / f"{r}.noshortcuts.json")
log("DONE")
