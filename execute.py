"""Step 3: execute plan.csv with server-side rclone moves.

Usage (add --rules PATH if your rules file isn't ./rules.yaml):
  python execute.py --dry-run                 # read-only: verify + rclone --dry-run for every row
  python execute.py --execute --only ID,ID    # real moves for selected rows only (pilot)
  python execute.py --execute                 # real moves for all pending rows

Safety:
  * Only these rclone verbs can ever run: lsjson, backend moveid, moveto, mkdir (asserted).
    Nothing is deleted.
  * Preflight (read-only): sign-in check, fresh listing, every row must be exactly where the plan
    says (same ID at old_path, owned by me, destination free). Any mismatch -> abort, no moves.
    Rows whose ID is already at new_path are skipped (safe to re-run).
  * Files move by ID (`backend moveid`), folders by path (`moveto`, path verified unique).
  * Before each real move, its reverse is written to undo.ps1 (newest first).
  * After each real move, the ID at new_path is checked. If the ID changed (rclone fell back to
    copy+delete instead of a server-side move) -> STOP immediately.
  * Every action -> moves.log (append-only).
"""
import argparse
import collections
import csv
import datetime
import json
import pathlib
import shutil
import subprocess
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # works under `python -I` too
import common  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = common.arg_parser(__doc__)
g = ap.add_mutually_exclusive_group(required=True)
g.add_argument("--dry-run", action="store_true")
g.add_argument("--execute", action="store_true")
ap.add_argument("--only", default="", help="comma-separated IDs to process (pilot)")
ap.add_argument("--plan", default=None, help="plan file (default: plan.csv next to the rules file)")
args = ap.parse_args()
CFG, ROOT = common.load(args.rules)
args.plan = args.plan or str(ROOT / "plan.csv")
LOG = ROOT / "moves.log"
UNDO = ROOT / "undo.ps1"
VERIFY_DIR = ROOT / "inventory" / "verify"
PROTECTED = list(CFG.get("protected") or [])
ACCOUNT_PROTECTED = {a: list((c or {}).get("protected") or []) for a, c in CFG["accounts"].items()}
MAKE_DIRS = [*common.inboxes(CFG), CFG["review"]]
ALLOWED = {"lsjson", "backend moveid", "moveto", "mkdir"}
TS = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
DRY = args.dry_run
MODE = "DRYRUN" if DRY else "REAL"


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def log(acct, status, row=None, detail=""):
    r = row or {}
    line = "\t".join([now(), MODE, acct, status, r.get("id", ""), r.get("kind", ""),
                      r.get("old_path", ""), r.get("new_path", ""), detail.replace("\n", " | ")])
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    print(f"[{MODE}] {acct} {status}: {r.get('old_path', '')} -> {r.get('new_path', '')} {detail[:200]}")


def rclone(argv, dry=False):
    verb = "backend moveid" if argv[:2] == ["backend", "moveid"] else argv[0]
    assert verb in ALLOWED, f"refusing rclone verb {verb!r}"
    cmd = ["rclone", *argv] + (["--dry-run"] if dry else [])
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")


def under(p, prefix):
    return p == prefix or p.startswith(prefix + "/")


def parent(p):
    return p.rsplit("/", 1)[0] if "/" in p else ""


def leaf(p):
    return p.rsplit("/", 1)[-1]


def ps_quote(s):
    return "'" + s.replace("'", "''") + "'"


# ---------------------------------------------------------------- load plan
rows = list(csv.DictReader(open(args.plan, encoding="utf-8-sig")))
only = {x.strip() for x in args.only.split(",") if x.strip()}
if only:
    rows = [r for r in rows if r["id"] in only]
    missing = only - {r["id"] for r in rows}
    if missing:
        sys.exit(f"--only IDs not in plan: {missing}")
for r in rows:   # static guards
    prot = PROTECTED + ACCOUNT_PROTECTED.get(r["account"], [])
    assert r["account"] in CFG["accounts"], f"account not in rules file: {r}"
    assert not any(under(r["old_path"], p) for p in prot), f"protected source: {r}"
    assert not any(under(r["new_path"], p) for p in prot), f"protected destination: {r}"
by_acct = collections.defaultdict(list)
for r in rows:
    by_acct[r["account"]].append(r)
print(f"{MODE}: {len(rows)} rows in {len(by_acct)} account(s), plan={args.plan}")

# ---------------------------------------------------------------- preflight (read-only)
pending = {}
problems = []
for acct, rs in by_acct.items():
    p = rclone(["lsjson", f"{acct}:", "--max-depth", "1", "--files-only"])
    if p.returncode != 0:
        err = p.stderr.strip()
        if any(k in err.lower() for k in ("invalid_grant", "token", "oauth")):
            sys.exit(f"Sign-in for {acct}: has expired. Run:  rclone config reconnect {acct}:\nthen re-run.\n{err}")
        sys.exit(f"{acct}: listing failed:\n{err}")
    print(f"{acct}: fresh listing (read-only)...", flush=True)
    p = rclone(["lsjson", f"{acct}:", "-R", "--fast-list", "-M", "--drive-skip-shortcuts",
                "--drive-shared-with-me=false", "--drive-trashed-only=false"])
    if p.returncode != 0:
        sys.exit(f"{acct}: listing failed:\n{p.stderr.strip()}")
    listing = json.loads(p.stdout)
    VERIFY_DIR.mkdir(parents=True, exist_ok=True)
    (VERIFY_DIR / f"{acct}_{TS}.json").write_text(json.dumps(listing, ensure_ascii=False), encoding="utf-8")
    byid = {e["ID"]: e for e in listing}
    paths = collections.Counter(e["Path"] for e in listing)
    owners = collections.Counter((e.get("Metadata") or {}).get("owner") for e in listing if not e["IsDir"])
    me = owners.most_common(1)[0][0]
    todo = []
    for r in rs:
        e = byid.get(r["id"])
        if e and e["Path"] == r["new_path"]:
            log(acct, "ALREADY_DONE", r)
            continue
        if not e:
            problems.append((acct, r, "ID not found (deleted/trashed since plan?)"))
        elif e["Path"] != r["old_path"]:
            problems.append((acct, r, f"item is now at {e['Path']!r}"))
        elif e["IsDir"] != (r["kind"] == "dir"):
            problems.append((acct, r, "file/folder kind changed"))
        elif (e.get("Metadata") or {}).get("owner") not in (me, None):
            problems.append((acct, r, f"not owned by me ({e['Metadata'].get('owner')})"))
        elif paths[r["new_path"]] > 0:
            problems.append((acct, r, "destination path already exists"))
        elif r["kind"] == "dir" and paths[r["old_path"]] != 1:
            problems.append((acct, r, "folder path not unique, cannot move by path"))
        else:
            todo.append(r)
    pending[acct] = todo
    print(f"{acct}: {len(todo)} pending, {len(rs) - len(todo)} done/problem")

if problems:
    for acct, r, why in problems:
        log(acct, "PREFLIGHT_FAIL", r, why)
    sys.exit(f"ABORTED: {len(problems)} row(s) don't match the Drive any more. Nothing was moved. "
             f"Re-run inventory + plan.")

# ---------------------------------------------------------------- undo file
undo_lines = []
if not DRY and any(pending.values()):
    if UNDO.exists():                       # keep previous run's undo, never overwrite it
        (ROOT / "undo").mkdir(exist_ok=True)
        shutil.move(str(UNDO), ROOT / "undo" / f"undo_before_{TS}.ps1")


def write_undo():
    head = [f"# DriveSort undo for run {TS}. Moves items back (newest first). Review before running.",
            "# Created folders (_Inbox, _Review, new destination folders) are NOT removed (never-delete rule).",
            "$ErrorActionPreference = 'Continue'", ""]
    UNDO.write_text("\n".join(head + list(reversed(undo_lines))) + "\n", encoding="utf-8-sig")


# ---------------------------------------------------------------- execute
stopped = False
for acct, todo in pending.items():
    if stopped or not todo:
        continue
    for d in MAKE_DIRS:
        p = rclone(["mkdir", f"{acct}:{d}"], dry=DRY)
        log(acct, "MKDIR_OK" if p.returncode == 0 else "MKDIR_FAIL", {"new_path": d}, p.stderr.strip())
    for r in todo:
        old, new = r["old_path"], r["new_path"]
        if r["kind"] == "file":
            # unchanged name -> "folder/" form (keeps the Drive name exactly, also for Google Docs)
            dest = f"{acct}:{parent(new)}/" if leaf(old) == leaf(new) else f"{acct}:{new}"
            back = f"{acct}:{parent(old)}/" if (leaf(old) == leaf(new) and parent(old)) else f"{acct}:{old}"
            cmd = ["backend", "moveid", f"{acct}:", r["id"], dest]
            if parent(old):
                undo_cmd = f"rclone backend moveid {acct}: {r['id']} {ps_quote(back)}   # {new} -> {old}"
            else:
                # moveid to the ROOT under the file's own name is silently a no-op (rclone sees
                # "same object"), so go via a temporary name, then rename back. Both by ID.
                stem, dot, ext = leaf(old).rpartition(".") if "." in leaf(old) else (leaf(old), "", "")
                tmp = f"{stem}.drivesort-undo{dot}{ext}"
                undo_cmd = (f"rclone backend moveid {acct}: {r['id']} {ps_quote(acct + ':' + leaf(old))}   # step 2: rename back\n"
                            f"rclone backend moveid {acct}: {r['id']} {ps_quote(acct + ':' + tmp)}   # step 1: {new} -> root (temp name)")
        else:
            cmd = ["moveto", f"{acct}:{old}", f"{acct}:{new}"]
            undo_cmd = f"rclone moveto {ps_quote(acct + ':' + new)} {ps_quote(acct + ':' + old)}   # folder"
        if not DRY:
            undo_lines.append(undo_cmd)
            write_undo()                    # undo is on disk BEFORE the move happens
        p = rclone(cmd, dry=DRY)
        if p.returncode != 0:
            log(acct, "FAIL", r, p.stderr.strip())
            continue
        if DRY:
            log(acct, "WOULD_MOVE", r, p.stderr.strip())
            continue
        got = None
        if r["kind"] == "file":
            s = rclone(["lsjson", "--stat", f"{acct}:{new}"])
            try:
                got = json.loads(s.stdout).get("ID")
            except Exception:
                pass
        else:   # `--stat` on a folder returns no ID -> look it up in its parent's listing
            s = rclone(["lsjson", "--dirs-only", f"{acct}:{parent(new)}"])
            try:
                got = next((e["ID"] for e in json.loads(s.stdout) if e["Name"] == leaf(new)), None)
            except Exception:
                pass
        if got != r["id"]:
            log(acct, "CRITICAL_ID_CHANGED", r, f"expected {r['id']} got {got}; {s.stderr.strip()}")
            print("STOPPED: item ID changed after move (not a server-side move). Check Drive trash. "
                  "Nothing further will be moved.")
            stopped = True
            break
        log(acct, "MOVED", r)

if not DRY and undo_lines:
    print(f"undo script: {UNDO}")
print("STOPPED" if stopped else "DONE")
sys.exit(3 if stopped else 0)
