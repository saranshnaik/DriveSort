"""Step 1b: build the inventory report from inventory/*.json (local files only, no rclone).

Usage:  python report.py [--rules rules.yaml] [remote ...]   (default: all accounts in rules)
Outputs (next to the rules file):
  report/report.md              human summary per account
  report/duplicates.csv         every duplicate group (md5, and name+size for Google-native)
  report/largest.csv            50 largest files per account
  report/empty_folders.csv      folders with no files anywhere beneath them
  report/not_owned.csv          files/folders owned by someone else
  report/shortcuts.csv          entries that only exist via a Drive shortcut
"""
import collections
import csv
import itertools
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))   # works under `python -I` too
import common  # noqa: E402

sys.stdout.reconfigure(encoding="utf-8")
ap = common.arg_parser(__doc__)
ap.add_argument("remotes", nargs="*", help="default: all accounts in the rules file")
args = ap.parse_args()
CFG, DATA = common.load(args.rules)
INV = DATA / "inventory"
OUT = DATA / "report"
OUT.mkdir(exist_ok=True)
REMOTES = args.remotes or common.remotes(CFG)

CATEGORIES = {
    "Documents": {"pdf", "doc", "docx", "odt", "rtf", "txt", "md", "tex", "epub"},
    "Spreadsheets": {"xls", "xlsx", "csv", "ods", "tsv"},
    "Presentations": {"ppt", "pptx", "odp", "key"},
    "Images": {"jpg", "jpeg", "png", "gif", "heic", "webp", "bmp", "tif", "tiff", "svg", "raw", "dng"},
    "Videos": {"mp4", "mov", "mkv", "avi", "webm", "m4v", "3gp", "wmv"},
    "Audio": {"mp3", "wav", "m4a", "aac", "flac", "ogg", "opus", "amr"},
    "Archives": {"zip", "rar", "7z", "tar", "gz", "tgz", "bz2", "xz"},
    "Code/Data": {"py", "ipynb", "c", "cpp", "h", "java", "js", "ts", "html", "css", "json",
                  "xml", "sql", "m", "r", "sh", "ps1", "yaml", "yml", "jar", "class", "o"},
    "Apps/Installers": {"exe", "msi", "apk", "dmg", "iso"},
}
EXT2CAT = {e: c for c, exts in CATEGORIES.items() for e in exts}


def human(n):
    n = float(n)
    for u in ["B", "KiB", "MiB", "GiB", "TiB"]:
        if n < 1024 or u == "TiB":
            return f"{n:.1f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1024


def ext(name):
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def md5(e):
    return (e.get("Hashes") or {}).get("md5")


def is_gnative(e):
    """Google Docs/Sheets/Slides/etc: no md5, exported as a virtual file."""
    return not e["IsDir"] and not md5(e)


def category(e):
    if is_gnative(e):
        ct = (e.get("Metadata") or {}).get("content-type", "")
        kind = ct.rsplit(".", 1)[-1] if "google-apps" in ct else "unknown"
        return f"Google {kind}"
    return EXT2CAT.get(ext(e["Name"]), "Other")


def load(r):
    full = json.loads((INV / f"{r}.json").read_text(encoding="utf-8"))
    nos = {e["Path"] for e in json.loads((INV / f"{r}.noshortcuts.json").read_text(encoding="utf-8"))}
    return full, nos


def write_csv(name, header, rows):
    with (OUT / name).open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(header)
        w.writerows(rows)


md = ["# Drive inventory report", ""]
all_files = {}          # remote -> list of file entries
dup_rows, big_rows, empty_rows, notown_rows, short_rows = [], [], [], [], []

for r in REMOTES:
    everything, nos = load(r)
    shortcut_paths = {e["Path"] for e in everything} - nos
    # Shortcut roots = the shortcut objects themselves (they live in My Drive and can be moved).
    # Everything beneath a shortcut belongs elsewhere -> excluded from all stats.
    sc_roots = sorted(p for p in shortcut_paths
                      if not any(p.startswith(q + "/") for q in shortcut_paths if q != p))
    full = [e for e in everything if e["Path"] in nos]
    files = [e for e in full if not e["IsDir"]]
    dirs = [e for e in full if e["IsDir"]]
    all_files[r] = files

    owners = collections.Counter((e.get("Metadata") or {}).get("owner") for e in files)
    me = owners.most_common(1)[0][0] if owners else None
    size = sum(max(e["Size"], 0) for e in files)
    sc_size = sum(max(e["Size"], 0) for e in everything if e["Path"] in shortcut_paths and not e["IsDir"])

    md += [f"## {r}:  (owner: {me})", "",
           f"- Files: **{len(files):,}**  |  Folders: **{len(dirs):,}**  |  "
           f"Size (excl. Google-native, which use no quota): **{human(size)}**",
           f"- Shortcuts in My Drive: **{len(sc_roots)}** (pointing to {len(shortcut_paths) - len(sc_roots):,} "
           f"entries / {human(sc_size)} elsewhere — excluded from stats below)"]
    md += [f"  - `{p}`" for p in sc_roots[:20]]
    md.append("")

    # --- type breakdown
    cat = collections.defaultdict(lambda: [0, 0])
    for e in files:
        c = cat[category(e)]
        c[0] += 1
        c[1] += max(e["Size"], 0)
    md += ["### Type breakdown", "", "| Type | Files | Size |", "|---|---:|---:|"]
    for c, (n, s) in sorted(cat.items(), key=lambda kv: -kv[1][1]):
        md.append(f"| {c} | {n:,} | {human(s)} |")
    other_ext = collections.Counter(ext(e["Name"]) or "(none)" for e in files if category(e) == "Other")
    if other_ext:
        md += ["", "Top 'Other' extensions: " + ", ".join(f"{x} ({n})" for x, n in other_ext.most_common(15))]

    # --- top-level clutter
    top_files = [e for e in files if "/" not in e["Path"]]
    top_dirs = [e for e in dirs if "/" not in e["Path"]]
    md += ["", "### Top level", "",
           f"- {len(top_dirs)} folders, **{len(top_files)} loose files** at the root", "",
           "Top-level folders (files beneath / size):", ""]
    for d in sorted(top_dirs, key=lambda d: d["Name"].lower()):
        sub = [e for e in files if e["Path"].startswith(d["Path"] + "/")]
        md.append(f"- `{d['Name']}` — {len(sub):,} files, {human(sum(max(e['Size'], 0) for e in sub))}")
    if top_files:
        md += ["", "Loose root files by type: " + ", ".join(
            f"{c} ({n})" for c, n in collections.Counter(category(e) for e in top_files).most_common())]

    # --- largest
    largest = sorted(files, key=lambda e: -e["Size"])[:50]
    big_rows += [[r, e["Path"], e["Size"], human(e["Size"])] for e in largest]
    md += ["", "### 10 largest files (50 in largest.csv)", ""]
    md += [f"- {human(e['Size'])} — `{e['Path']}`" for e in largest[:10]]

    # --- duplicates within account
    groups = collections.defaultdict(list)
    for e in files:
        key = ("md5", md5(e)) if md5(e) else ("name+size", e["Name"].lower(), e["Size"])
        groups[key].append(e)
    dups = {k: v for k, v in groups.items() if len(v) > 1}
    wasted = sum(max(v[0]["Size"], 0) * (len(v) - 1) for v in dups.values())
    n_md5 = sum(1 for k in dups if k[0] == "md5")
    md += ["", "### Duplicates within account", "",
           f"- {n_md5} md5 groups + {len(dups) - n_md5} Google-native name+size groups; "
           f"{sum(len(v) - 1 for v in dups.values())} redundant copies, **{human(wasted)}** reclaimable",
           "- Note: Google-native files report size -1, so their 'name+size' match is effectively "
           "name-only → *probable* duplicates, to be checked by hand"]
    for gid, (k, v) in enumerate(sorted(dups.items(), key=lambda kv: -max(kv[1][0]['Size'], 0) * len(kv[1]))):
        for e in v:
            dup_rows.append([f"{r}-{gid}", k[0], r, e["Path"], e["Size"], md5(e) or ""])

    # --- empty folders (no files anywhere beneath)
    has_files = set()
    for p in [e["Path"] for e in files] + sc_roots:  # a shortcut counts as content
        parts = p.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            has_files.add("/".join(parts[:i]))
    empty = [d["Path"] for d in dirs if d["Path"] not in has_files]
    # report only the outermost empty folder of each empty subtree
    empty_set = set(empty)
    outer = [p for p in empty if not any(p.startswith(q + "/") for q in empty_set if q != p)]
    empty_rows += [[r, p] for p in sorted(outer)]
    md += ["", f"### Empty folders: {len(outer)} (outermost; {len(empty)} incl. nested) — see empty_folders.csv"]

    # --- not owned by me
    notown = [e for e in full if (e.get("Metadata") or {}).get("owner") not in (me, None)]
    notown_rows += [[r, e["Path"], "folder" if e["IsDir"] else "file", e["Metadata"]["owner"]]
                    for e in notown]
    nown_owners = collections.Counter(e["Metadata"]["owner"] for e in notown)
    md += ["", f"### Not owned by me (directly in My Drive, excl. shortcuts): {len(notown):,} entries"]
    md += [f"- {o}: {n}" for o, n in nown_owners.most_common(10)]

    short_rows += [[r, p, "shortcut" if p in sc_roots else "inside shortcut"] for p in sorted(shortcut_paths)]
    md.append("")

# --- duplicates across accounts, every pair (md5 + Google-native name+size)
def keyset(fs):
    d = collections.defaultdict(list)
    for e in fs:
        d[("md5", md5(e)) if md5(e) else ("name+size", e["Name"].lower(), e["Size"])].append(e)
    return d


if len(REMOTES) > 1:
    md += ["## Across accounts", ""]
for a, b in itertools.combinations(REMOTES, 2):
    ka, kb = keyset(all_files[a]), keyset(all_files[b])
    shared = set(ka) & set(kb)
    size = sum(max(ka[k][0]["Size"], 0) for k in shared)
    md += [f"- {len(shared)} files exist in both {a}: and {b}: ({human(size)}); "
           f"listed in duplicates.csv as `cross-{a}-{b}-*`"]
    for gid, k in enumerate(sorted(shared, key=lambda k: -max(ka[k][0]["Size"], 0))):
        for r, fs in ((a, ka[k]), (b, kb[k])):
            for e in fs:
                dup_rows.append([f"cross-{a}-{b}-{gid}", k[0], r, e["Path"], e["Size"], md5(e) or ""])

write_csv("duplicates.csv", ["group", "match", "account", "path", "size", "md5"], dup_rows)
write_csv("largest.csv", ["account", "path", "size_bytes", "size"], big_rows)
write_csv("empty_folders.csv", ["account", "path"], empty_rows)
write_csv("not_owned.csv", ["account", "path", "kind", "owner"], notown_rows)
write_csv("shortcuts.csv", ["account", "path", "role"], short_rows)
(OUT / "report.md").write_text("\n".join(md), encoding="utf-8")
print("\n".join(md))
