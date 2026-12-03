# rclone setup (example: two accounts, gd1: and gd2:)

Goal: one rclone remote per Google account (here `gd1` and `gd2`), with full Drive scope
(needed to move files server-side). Any names work; they must match the keys under
`accounts:` in your rules file. One account is fine too: just skip Step 4.

---

## Step 1 — Install rclone

```powershell
winget install Rclone.Rclone          # Windows
# brew install rclone                 # macOS
# curl https://rclone.org/install.sh | sudo bash   # Linux
```

Close and reopen the terminal (and your editor), then check:

```powershell
rclone version
```

---

## Step 2 — Create your own Google OAuth client (recommended, ~10 min)

rclone's built-in client ID is shared by all users and gets throttled. Your own is faster
and more reliable. You only need **one** client for both accounts.

1. Go to https://console.cloud.google.com/ and sign in (either account is fine).
2. Top bar → project picker → **New Project** → name it `rclone-drivesort` → Create. Select it.
3. **APIs & Services → Library** → search "Google Drive API" → **Enable**.
4. **APIs & Services → OAuth consent screen** (may be called "Google Auth Platform"):
   - User type: **External** → Create.
   - App name: `rclone-drivesort`; support email and developer email: yours. Save.
   - Scopes: skip (rclone requests them itself).
   - **Audience / Test users**: add **both** Google account emails.
5. **Leave the app in "Testing" mode** (don't publish; Google now requires homepage and
   privacy-policy URLs for production).
   - Consequence: Google expires the sign-in after **7 days**. Fine for the initial
     cleanup. Before each monthly run: `rclone config reconnect gd1:` and `gd2:`.
   - Alternative with no expiry: leave client_id/secret blank (rclone's shared client;
     slower, may hit rate limits on large listings).
6. **Clients (Credentials) → Create credentials → OAuth client ID**:
   - Application type: **Desktop app**, name `rclone`.
   - Copy the **Client ID** and **Client secret**. Keep them private.

> If an account is a Google Workspace (work/school) account, its admin may block
> unverified apps. If sign-in is refused for that account, configure that remote with
> client_id/client_secret left blank (rclone's built-in client).

---

## Step 3 — Create remote `gd1`

Tip: before starting, open your default browser and make sure you can pick the right
account (or sign out of the other one), because rclone opens the browser for sign-in.

```powershell
rclone config
```

Answer the prompts like this (wording varies slightly by version):

| Prompt | Answer |
|---|---|
| `n) New remote` | `n` |
| name | `gd1` |
| Storage | `drive` (or the number shown for "Google Drive") |
| client_id | paste your Client ID (blank = shared rclone ID) |
| client_secret | paste your Client secret |
| scope | `1` → `drive` (full access — required to move files) |
| service_account_file | Enter (blank) |
| Edit advanced config? | `n` |
| Use web browser to automatically authenticate? | `y` |
| *(browser opens)* | choose **account #1** → "Google hasn't verified this app" → **Advanced → Go to rclone-drivesort** → **Allow** |
| Configure this as a Shared Drive (Team Drive)? | `n` (we want My Drive) |
| Keep this remote? | `y` |

Then `q` to quit the config menu.

## Step 4 — Create remote `gd2`

Repeat Step 3 exactly, with name `gd2`. In the browser, click **"Use another account"**
and sign in with **account #2**. (Most common mistake: the browser silently reuses
account #1. Step 5 catches this.)

---

## Step 5 — Verify (all read-only)

```powershell
rclone listremotes               # expect: gd1:  gd2:
# Which account is each remote? (Drive doesn't support `rclone config userinfo`)
# Shows the owner email of top-level files -> must differ between gd1 and gd2.
(rclone lsjson gd1: -M --files-only --max-depth 1 | ConvertFrom-Json).Metadata.owner | Group-Object
(rclone lsjson gd2: -M --files-only --max-depth 1 | ConvertFrom-Json).Metadata.owner | Group-Object
rclone about gd1:                # quota / used space
rclone about gd2:
rclone lsd gd1:                  # top-level folders of My Drive
rclone lsd gd2:
```

If both show the same email: `rclone config reconnect gd2:` and pick the
other account.

---

## Resulting config (for reference)

Location: `%APPDATA%\rclone\rclone.conf` (`rclone config file` prints it).

```ini
[gd1]
type = drive
client_id = 1234567890-xxxx.apps.googleusercontent.com
client_secret = GOCSPX-xxxx
scope = drive
token = {"access_token":"...","refresh_token":"...","expiry":"..."}
team_drive =

[gd2]
type = drive
client_id = (same as gd1)
client_secret = (same as gd1)
scope = drive
token = {...different token...}
team_drive =
```

Defaults that matter for this project (leave as-is):
- `shared_with_me = false` → only My Drive is listed (Shared-with-me skipped).
- `trashed_only = false`, and trash is excluded from listings by default.
- Google Docs/Sheets/Slides appear as virtual files (e.g. `.docx`) with no md5 — expected.

**Security:** `rclone.conf` holds tokens that give full access to both Drives. Don't commit
or share it. Optional: encrypt it via `rclone config` → `s` → set password (then scripts
need `$env:RCLONE_CONFIG_PASS`).

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `rclone` not found after install | reopen terminal; or `winget list rclone` |
| Browser didn't open | copy the `http://127.0.0.1:53682/auth?...` URL from the terminal into the browser |
| `invalid_grant` / token expired | normal after 7 days in Testing mode → `rclone config reconnect gd1:` (and/or `gd2:`) |
| "Access blocked: app not verified" / "has not completed verification" | add that email as a Test user (Audience page) |
| Can't publish: "homepage url and privacy policy url are required" | don't publish; stay in Testing (Step 2.5) |
| `403 rateLimitExceeded` | you're on the shared client ID → add your own (Step 2), `rclone config` → edit remote |
| Wrong account on a remote | `rclone config reconnect gdX:` and choose the right account |
