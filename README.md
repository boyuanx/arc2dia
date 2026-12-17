# arc2dia

Moves every Arc profile into Dia on a Mac, including your extensions and their data, so wallets and settings don't need to be set up again.

## What gets moved

For each Arc profile (space), the tool moves:

- History, logged-in sessions (cookies), site data, autofill and saved passwords
- Every extension at the exact version Arc runs, with its data (wallet vaults, settings, userscripts) and its on/off state
- Arc's favorites and pinned tabs, which become bookmarks in an "Arc: <space name>" folder
- Profile names (Arc's "Person 1" becomes its space name)

Arc's unpinned tabs and Arc-only features such as Boosts and Easels are not moved. Arc is only read, never changed.

## Before you start

1. **Turn off Dia Sync** in Dia Settings → Sync, and let it delete the synced data. If Sync stays on, Dia's servers put your old Dia profiles and extensions back on top of the migrated ones. You'll end up with duplicate profiles and extra extensions everywhere.
2. **Open Dia once.** Sign in and **skip** any "Import from Arc/Chrome" offer, then quit Dia (⌘Q). The tool needs a Dia that has been set up once. Dia's own import is not needed and causes duplicates.
3. Update both browsers. Dia must run the same or a newer Chromium than Arc, and the tool checks this.

## Run

```bash
cd arc2dia
./run.sh --dry-run   # shows exactly what will happen, changes nothing
./run.sh             # does it (asks you to type "migrate" first)
```

- The first run sets up a small private Python environment in `~/.cache/arc2dia-venv`.
- The tool quits Arc and Dia if they're open.
- macOS asks twice for keychain access, for "Arc Safe Storage" and "Dia Safe Storage". Click **Allow** on both. The tool needs these keys to move your logins, because each browser encrypts cookies and passwords with its own key.
- Dia's existing profiles are moved to `~/Library/Application Support/Dia-backup-<date>`, not deleted. Use `--no-backup` to delete them instead.

After the run, open Dia, check a profile or two, and unlock a wallet extension. When you're happy, you can turn Dia Sync back on, and it will upload only the clean set.

## How it works

Like Arc, Dia is built on Chromium, so profile folders are compatible. Two things differ, and the tool handles both:

- **Encryption key.** Cookies and passwords are encrypted with the browser's keychain key (AES-128-CBC, key from PBKDF2). The tool decrypts them with Arc's key and re-encrypts them with Dia's.
- **Extension signatures.** Chromium signs each extension's settings so that tampering is detected. A copied entry gets silently dropped. Dia checks two signatures per extension:
  - an HMAC-SHA256 over this Mac's hardware UUID, the setting's name and its JSON, with an empty key
  - Dia's keychain key encrypting SHA-256 over the setting's name and its JSON

  In both, empty objects and lists are removed first, including inside lists. The tool re-signs Arc's own entries this way. Because it keeps Arc's exact extension version, each extension's background worker stays consistent with its stored data. That avoids "white screen" popups.

## Troubleshooting

- **A wallet opens a blank or white side panel (seen with OKX Wallet).** Dia's side panel can show some extensions blank. The extension itself works. Open `chrome-extension://<extension-id>/popup.html` in a tab in that profile (the ID is shown in `chrome://extensions`). Unlock it, then in the extension's own settings switch its display mode from sidebar/side panel to popup.
- **An extension shows a blank or white popup.** Try toggling it off and on in `chrome://extensions`. Don't remove it: removing an extension deletes its data, including wallet vaults. If the problem stays, keep Arc and ask for help.
- **Duplicate profiles appear, or extensions you didn't have.** Dia Sync was still on. Turn it off, deleting the synced data, then run the tool again.
- **"Dia hasn't been set up yet".** Do step 2 above.
- **An extension you need is missing.** Install it again from the Chrome Web Store in that profile. If Arc had it, its data is already there and reattaches.

No warranty: built and tested against Arc and Dia on Chromium 159 (December 2026). Run `--dry-run` first, and keep Arc installed until you've checked Dia.
