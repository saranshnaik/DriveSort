"""Step 2: build plan.csv from inventory/*.json + the rules file.

LOCAL ONLY: reads JSON/YAML, writes CSVs. Never calls rclone, never touches the Drives.
Usage:  python plan.py [--rules rules.yaml] [remote ...]   (default: all accounts in rules)

Outputs (next to the rules file):
  plan.csv          account,id,kind,size,old_path,new_path,reason   (proposed moves)
  plan_skipped.csv  account,path,reason                              (seen, deliberately left alone)
"""
import collections
import csv
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # works under `python -I` too
import common  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = common.arg_parser(__doc__)
ap.add_argument("remotes", nargs="*", help="default: all accounts in the rules file")
args = ap.parse_args()
CFG, ROOT = common.load(args.rules)
INV = ROOT / "inventory"
REVIEW = CFG["review"]
INBOXES = common.inboxes(CFG)
REMOTES = args.remotes or common.remotes(CFG)


def under(path, prefix):
    return path == prefix or path.startswith(prefix + "/")


def parent(path):
    return path.rsplit("/", 1)[0] if "/" in path else ""


def join(*parts):
    return "/".join(p for p in parts if p)


def md5(e):
    return (e.get("Hashes") or {}).get("md5")


plan_rows, skip_rows = [], []

for acct in REMOTES:
    acfg = CFG["accounts"][acct] or {}
    rules = [(re.compile(r["match"], re.I), r["dest"], r.get("reason", "rule")) for r in acfg.get("rules") or []]
    prefer = acfg.get("prefer_keep") or []
    everything = json.loads((INV / f"{acct}.json").read_text(encoding="utf-8"))
    real_paths = {e["Path"] for e in json.loads((INV / f"{acct}.noshortcuts.json").read_text(encoding="utf-8"))}
    sc_paths = {e["Path"] for e in everything} - real_paths
    sc_roots = {p for p in sc_paths if parent(p) not in sc_paths}
    items = [e for e in everything if e["Path"] in real_paths or e["Path"] in sc_roots]
    for e in items:
        e["_shortcut"] = e["Path"] in sc_roots

    owners = collections.Counter((e.get("Metadata") or {}).get("owner") for e in items if not e["IsDir"])
    me = owners.most_common(1)[0][0]
    mine = lambda e: (e.get("Metadata") or {}).get("owner") in (me, None)
    protected = list(CFG.get("protected") or []) + list(acfg.get("protected") or [])
    code_roots = list(acfg.get("code_roots") or (CFG.get("code_roots") or {}).get(acct) or [])
    is_prot = lambda p: any(under(p, x) for x in protected)
    is_code = lambda p: any(under(p, x) for x in code_roots)
    in_review = lambda p: under(p, REVIEW)

    # occupancy of final paths (Drive allows same names, we don't want to create more)
    occupied = collections.Counter(e["Path"] for e in items)
    claimed = set()          # IDs already handled (paths are NOT unique on Drive)
    moves = []

    def plan_move(e, new_path, reason):
        moves.append(dict(account=acct, id=e["ID"], kind="dir" if e["IsDir"] else "file",
                          size=max(e["Size"], 0), old_path=e["Path"], new_path=new_path, reason=reason))
        claimed.add(e["ID"])

    def skip(path, reason):
        skip_rows.append([acct, path, reason])

    # ---- 1. regenerable dirs -> _Review/Regenerable/<original path>
    regen = set(CFG.get("regenerable_dirs") or [])
    regen_dirs = [e for e in items if e["IsDir"] and e["Name"] in regen and not is_prot(e["Path"])
                  and not in_review(e["Path"])]
    regen_dirs = [e for e in regen_dirs if not any(under(e["Path"], o["Path"]) and o is not e for o in regen_dirs)]
    for e in regen_dirs:
        n = sum(1 for x in items if under(x["Path"], e["Path"]) and not x["IsDir"])
        plan_move(e, join(REVIEW, "Regenerable", e["Path"]), f"regenerable dir ({n} files)")
    regen_roots = [e["Path"] for e in regen_dirs]
    in_regen = lambda p: any(under(p, r) for r in regen_roots)

    # ---- 2. duplicates
    dcfg = {"enabled": True, "min_size": 1, **(CFG.get("duplicates") or {})}
    groups = collections.defaultdict(list)
    gnative = collections.defaultdict(list)
    for e in items:
        if e["IsDir"] or e["_shortcut"] or in_review(e["Path"]) or in_regen(e["Path"]):
            continue
        if md5(e):
            if e["Size"] >= dcfg["min_size"]:
                groups[md5(e)].append(e)
        else:
            gnative[e["Name"].lower()].append(e)

    def score(e):
        """Higher = more organized. Root/inbox worst; deeper better; 'copy'/'(1)' names worse; older better."""
        p = e["Path"]
        loose = "/" not in p or any(under(p, i) for i in INBOXES)
        copyish = bool(re.search(r"copy|\(\d+\)|_copy", e["Name"], re.I))
        return (not loose, p.count("/"), not copyish, [-ord(c) for c in e["ModTime"]], p)

    def norm(name):
        """Name with copy markers removed: 'Copy of X', 'X_copy', 'X (1)', 'X(1)(1)'."""
        n = re.sub(r"^copy of ", "", name.lower())
        n = re.sub(r"(_copy|\s*\(\d+\))+(?=\.[^.]*$|$)", "", n)
        return n

    n_dup_groups = 0
    for h, g in groups.items():
        if len(g) < 2 or not dcfg["enabled"]:
            continue
        touches = [x for x in g if is_prot(x["Path"]) or is_code(x["Path"]) or not mine(x)]
        if touches:
            why = "protected" if any(is_prot(x["Path"]) for x in touches) else \
                  "code project" if any(is_code(x["Path"]) for x in touches) else "not owned"
            for x in g:
                skip(x["Path"], f"duplicate group {h[:8]} touches {why} folder/file -> report only")
            continue
        if len({norm(x["Name"]) for x in g}) > 1:
            for x in g:
                skip(x["Path"], f"identical content (md5 {h[:8]}) but different names -> report only")
            continue
        n_dup_groups += 1
        preferred = [x for x in g if any(under(x["Path"], p) for p in prefer)]
        if preferred:                       # explicit choice in rules.yaml wins
            keep = max(preferred, key=score)
        else:
            keep = max(g, key=score)
            # nested copies: A/x beats A/sub/x (direct subfolder only); root never counts as parent
            for x in g:
                px = parent(x["Path"])
                if px and parent(parent(keep["Path"])) == px:
                    keep = x
        for x in g:
            if x is not keep:
                plan_move(x, join(REVIEW, "Duplicates", x["Path"]), f"duplicate (md5 {h[:8]})")
                moves[-1]["kept_copy"] = keep["Path"]
                moves[-1]["_kept_id"] = keep["ID"]

    # ---- 2b. folders whose files are ALL duplicates -> move the whole folder as one unit
    dup_ids = {m["id"] for m in moves if m["new_path"].startswith(join(REVIEW, "Duplicates"))}
    cands = []
    for d in items:
        if not d["IsDir"] or is_prot(d["Path"]) or is_code(d["Path"]) \
                or in_review(d["Path"]) or d["Path"] in INBOXES:
            continue
        sub = [x for x in items if under(x["Path"], d["Path"]) and x is not d]
        files_ = [x for x in sub if not x["IsDir"]]
        if files_ and all(x["ID"] in dup_ids for x in files_) and all(not x["_shortcut"] and mine(x) for x in sub):
            cands.append(d)
    outer = [d for d in cands if not any(under(d["Path"], o["Path"]) and o is not d for o in cands)]
    for d in outer:
        inside = [m for m in moves if under(m["old_path"], d["Path"])]
        kept_dirs = sorted({parent(m["kept_copy"]) for m in inside})
        for m in inside:
            moves.remove(m)
            claimed.discard(m["id"])
        plan_move(d, join(REVIEW, "Duplicates", d["Path"]),
                  f"folder contains only duplicates ({len(inside)} files) -> moved as a unit")
        moves[-1]["kept_copy"] = " ; ".join(kept_dirs)
        claimed.update(x["ID"] for x in items if under(x["Path"], d["Path"]))
    for name, g in gnative.items():
        if len(g) > 1 and any(not is_prot(x["Path"]) for x in g):
            for x in g:
                skip(x["Path"], f"probable duplicate Google-native file (same name, no md5) -> report only")

    # ---- 3. loose files in root and inbox folder(s) -> rules
    for src in CFG["sources"]:
        for e in sorted(items, key=lambda e: e["Path"].lower()):
            if parent(e["Path"]) != src or e["ID"] in claimed or e["Path"] in (REVIEW, *INBOXES):
                continue
            if src == "" and e["IsDir"]:
                continue                          # existing top-level folders stay (decision 6)
            if is_prot(e["Path"]):
                continue
            if e["_shortcut"]:
                skip(e["Path"], "shortcut -> left in place")
                continue
            if not mine(e):
                skip(e["Path"], f"owned by {e['Metadata'].get('owner')} -> left in place (decision 4)")
                continue
            if not e["IsDir"] and e["Size"] == 0:
                plan_move(e, join(REVIEW, "Unsorted", e["Name"]), "0-byte file")
                continue
            for rx, dest, reason in rules:
                if rx.search(e["Name"]):
                    plan_move(e, join(dest, e["Name"]), f"rule: {reason}")
                    break
            else:
                plan_move(e, join(REVIEW, "Unsorted", e["Name"]), "no rule matched")

    # ---- 4. name conflicts at destination -> rename with ' (2)', ' (3)'... inside the same folder
    for m in moves:
        occupied[m["old_path"]] -= 1
    for m in moves:
        target = m["new_path"]
        if occupied[target] > 0:
            stem, dot, ext = m["new_path"].rpartition(".") if "." in m["new_path"].rsplit("/", 1)[-1] else (m["new_path"], "", "")
            i = 2
            while occupied[target] > 0:
                target = f"{stem} ({i}){dot}{ext}"
                i += 1
            m["reason"] += f" | NAME CONFLICT at destination -> renamed to '{target.rsplit('/', 1)[-1]}'"
            m["new_path"] = target
        occupied[target] += 1

    # kept_copy must show where the kept file will END UP (it may itself be moved by a rule)
    final = {m["id"]: m["new_path"] for m in moves}
    for m in moves:
        if m.get("_kept_id") in final:
            m["kept_copy"] = final[m["_kept_id"]] + "  (after its own move)"
        m.pop("_kept_id", None)
    plan_rows += moves
    by_dest = collections.Counter(m["new_path"].rsplit("/", 1)[0] if "/" in m["new_path"] else "(root)"
                                  for m in moves)
    print(f"== {acct}: {len(moves)} moves ({sum(m['size'] for m in moves) / 2**20:.1f} MiB), "
          f"{n_dup_groups} duplicate groups acted on, "
          f"{sum(1 for r in skip_rows if r[0] == acct)} skipped/flagged")
    for d, n in sorted(by_dest.items()):
        print(f"   {n:4d} -> {d}")

fields = ["account", "id", "kind", "size", "old_path", "new_path", "reason", "kept_copy"]
with (ROOT / "plan.csv").open("w", newline="", encoding="utf-8-sig") as f:
    w = csv.DictWriter(f, fieldnames=fields, restval="")
    w.writeheader()
    w.writerows(plan_rows)
with (ROOT / "plan_skipped.csv").open("w", newline="", encoding="utf-8-sig") as f:
    w = csv.writer(f)
    w.writerow(["account", "path", "reason"])
    w.writerows(skip_rows)
print(f"wrote plan.csv ({len(plan_rows)} rows), plan_skipped.csv ({len(skip_rows)} rows)")
