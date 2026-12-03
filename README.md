# DriveSort

Rule-based, reversible cleanup for Google Drive "My Drive" folders, built on
[rclone](https://rclone.org). It sorts loose files in the Drive root (and an `_Inbox` folder you
drop things into) using regex rules you write. It also moves duplicates and regenerable folders
(`node_modules`, `__pycache__`, …) into a review folder. Works with any number of Google accounts.

**Nothing is ever deleted.** Every move is server-side, by file ID, logged, and reversible with a
generated undo script.

## How it works

```
inventory.py  ->  report.py  ->  plan.py  ->  execute.py --dry-run  ->  execute.py --execute
 (read-only       (summary,      (rules ->      (verifies + rclone       (moves, verifies each,
  listing)         duplicates)    plan.csv)      --dry-run)               writes undo.ps1)
```

`run.ps1` chains all of it and stops for a typed `YES` before the dry run and before moving.

| Step | Touches Drive? | Output (next to your rules file) |
|---|---|---|
| `inventory.py` | read-only (`rclone lsjson`) | `inventory/<remote>.json`, previous snapshots in `inventory/archive/` |
| `report.py` | no | `report/report.md` + CSVs: duplicates, largest, empty folders, not owned, shortcuts |
| `plan.py` | no | `plan.csv` (every proposed move + reason), `plan_skipped.csv` (seen, left alone) |
| `execute.py --dry-run` | read-only | entries in `moves.log` |
| `execute.py --execute` | **moves files** | `moves.log`, `undo.ps1` |

## Safety model

- **Scope:** only items directly in the Drive root and the inbox folder(s) are sorted. Existing
  folders are never moved, renamed or restructured. The exceptions are duplicate copies and
  regenerable folders, which go to the review folder.
- **Protected folders** (e.g. `Classroom`, `Colab Notebooks`) are never touched, nor is anything
  inside them.
- **Files you don't own** and **shortcuts** are never moved.
- **Only these rclone commands can run:** `lsjson`, `backend moveid`, `moveto`, `mkdir`. This is
  enforced in code; there is no delete path.
- **Preflight:** before moving anything, both Drives are listed again. If any planned item is no
  longer exactly where the plan says (same ID, same path, owned by you, destination free), the run
  aborts with nothing moved.
- **Undo first:** each move's reverse is written to `undo.ps1` before the move happens.
- **ID check:** after each move, the item's ID at the new path is verified. If it changed (rclone
  fell back to copy+delete instead of a server-side move), the run stops immediately.
- **Re-runnable:** items already at their destination are skipped.

## Quick start

1. **Install** rclone and Python 3.9+, then the Python dependency:
   ```
   pip install -r requirements.txt
   ```
2. **Connect your Google account(s)** to rclone: follow [SETUP.md](SETUP.md), which covers your
   own OAuth client, Testing mode and checking which account is which.
3. **Write your rules:**
   ```
   copy rules.example.yaml rules.yaml
   ```
   The keys under `accounts:` must be your rclone remote names. The template is commented
   throughout.
4. **Run it:**
   ```powershell
   .\run.ps1                              # uses .\rules.yaml
   .\run.ps1 -Rules D:\private\rules.yaml # keep rules + outputs outside the code folder
   ```
   Or step by step, on any OS:
   ```
   python inventory.py --rules rules.yaml
   python report.py    --rules rules.yaml   # read report/report.md
   python plan.py      --rules rules.yaml   # review plan.csv
   python execute.py   --rules rules.yaml --dry-run
   python execute.py   --rules rules.yaml --execute --only <ID>,<ID>   # optional pilot
   python execute.py   --rules rules.yaml --execute
   ```
5. **Review** `_Review/Unsorted` and `_Review/Duplicates` in Drive and empty them by hand when you
   are happy.

**Monthly:** drop new files into `_Inbox` (or leave them in the root) and run `.\run.ps1` again.

## Writing rules

```yaml
accounts:
  gd1:                                   # rclone remote name
    protected: [Some App Folder]         # optional, adds to the global list
    code_roots: [Projects]               # optional: never split; skipped by duplicate handling
    prefer_keep: [Documents/Scans]       # optional: duplicate copies here are the ones kept
    rules:                               # first match wins; regex on the file NAME, case-insensitive
      - {match: 'r[eé]sum[eé]|\bcv\b',  dest: Career/Resumes,     reason: resume}
      - {match: 'invoice|receipt',      dest: Documents/Finance,  reason: receipt}
```

- No matching rule: the file goes to `<review>/Unsorted`.
- A different file with the same name already at the destination: the moved file becomes
  `name (2).ext`.
- Test a rule change safely: edit `rules.yaml`, run `plan.py`, and read `plan.csv`. Nothing
  touches Drive until `execute.py --execute`.

### Duplicates

A **duplicate** is a file with the same md5 *and* the same name, ignoring `Copy of`, `_copy` and
`(1)`. The copy in the most organized place is kept:

1. A copy under a `prefer_keep` folder wins.
2. Otherwise, a copy inside a folder beats one in the root or inbox, and deeper beats shallower.
3. For `A/x` vs `A/sub/x`, the parent folder's copy wins.

The other copies move to `_Review/Duplicates/<original path>`. If *every* file in a folder is a
duplicate kept elsewhere, the whole folder moves as one unit.

These are listed in `plan_skipped.csv` but never moved:
- identical files with different names (e.g. test images that refer to each other by name)
- groups touching protected folders or code roots
- Google Docs/Sheets, which have no md5

## Undo

```powershell
.\undo.ps1          # in the folder that holds your rules file; reverses the last real run
```

Before each new real run, the previous `undo.ps1` is archived to `undo/`. Folders created by a run
are not removed, because the tool never deletes.

## rclone gotchas found while building this

- `rclone backend moveid <remote>: <ID> <remote>:<name>` **silently does nothing** when the target
  is the Drive *root* and the name is unchanged: rclone sees "same object". `undo.ps1` therefore
  moves root files back in two steps, via a temporary name.
- `rclone lsjson --stat` on a **folder** returns no ID. Look the folder up in its parent's listing
  instead.
- Drive allows several items with the same name in one folder. Path-based moves are ambiguous, so
  files move by ID.
- Google Docs/Sheets appear with an export extension (`.docx`, `.xlsx`), size `-1` and no md5.
- Google OAuth apps in **Testing** mode expire sign-ins after 7 days. Run
  `rclone config reconnect <remote>:` before a run. `execute.py` detects an expired token and stops
  before moving anything.

## Files

| File | Purpose |
|---|---|
| `inventory.py`, `report.py`, `plan.py`, `execute.py` | the pipeline (see above) |
| `common.py` | rules-file loading shared by the scripts |
| `run.ps1` | guided run with confirmations (PowerShell) |
| `rules.example.yaml` | commented template; copy it to `rules.yaml` |
| `SETUP.md` | rclone and Google OAuth setup |

Your `rules.yaml` and everything the tool writes (inventories, reports, plans, logs, undo scripts)
contain your file names and Drive IDs. They are listed in `.gitignore`, so keep them out of any
public repository.
