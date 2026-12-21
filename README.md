# arc2dia

Moves every Arc profile into Dia on a Mac, including your extensions and their data, so wallets and settings don't need to be set up again.

## What gets moved

For each Arc profile (space), the tool moves:

- History, logged-in sessions (cookies, including cookies extensions set), site data, autofill and saved passwords
- Every extension at the exact version Arc runs, with its data (wallet vaults, settings, userscripts) and its on/off state. Developer mode is turned on when Arc had it on or a profile has unpacked extensions.
- Arc's favorites (added to the top of the bookmarks bar) and pinned tabs (in an "Arc: <space name>" folder on the bookmarks bar)
- Profile names (Arc's "Person 1" becomes its space name)
- The connections that let 1Password and similar extensions talk to their desktop apps (native-messaging manifests)

**Not moved:** Arc's unpinned tabs, Arc-only features such as Boosts and Easels, per-profile browser settings such as the default search engine and file-access permissions, and extensions that another app or a policy installed. Dia would remove those on launch, so the tool skips them and tells you; their data stays in the profile.

Arc is only read, never changed.

## Before you start

1. **Turn off Dia Sync** in Dia Settings → Sync, and let it delete the synced data. If Sync stays on, Dia's servers put your old Dia profiles and extensions back on top of the migrated ones. You'll end up with duplicate profiles and extra extensions everywhere.
2. **Open Dia once.** Sign in and **skip** any "Import from Arc/Chrome" offer, then quit Dia (⌘Q). The tool needs a Dia that has been set up once. Dia's own import is not needed and causes duplicates.
3. **Update both browsers.** Dia must run the same or a newer Chromium than Arc, and the tool checks this.

## Use the macOS assistant

On macOS 13 or later, [download the latest release](https://github.com/boyuanx/arc2dia/releases/latest), unzip it, and open **Arc to Dia.app**. The app supports Apple silicon and Intel. It is ad hoc signed and has not been notarized by Apple, so macOS may block it. The app includes Python and all its dependencies. Preview and migration work offline without installing developer tools.

1. Choose **Preview** to inspect the profiles without quitting either browser.
2. Confirm that you turned off Dia Sync. **Prepare Migration** quits both browsers and refreshes the plan.
3. Review the profiles that will move into the backup. Choose **Migrate Profiles** or **Replace Dia Profiles** to proceed. You can still cancel at this point.
4. Allow both Keychain prompts. Keep both browsers closed until the report appears. Use **Open Backup in Finder** to locate the previous profiles.

The assistant always keeps the backup.

## Run from source

The following setup applies to source checkouts. The command line needs [uv](https://docs.astral.sh/uv/) or Apple’s Command Line Tools (`xcode-select --install`). Double-click **Arc2Dia.command** to compile the assistant with Apple’s tools and use the same Python setup as the CLI.

```bash
cd arc2dia
./run.sh --dry-run   # previews profiles and extensions without quitting the browsers
./run.sh             # does it (asks you to type "migrate" first)
```

- **First run:** it sets up a small private Python environment in `~/.cache/arc2dia-venv`.
- **Browsers:** it quits Arc and Dia, including their background processes, before it plans anything.
- **Keychain prompts:** macOS asks twice, for "Arc Safe Storage" and "Dia Safe Storage". Click **Allow** on both.
  - Each browser encrypts your logins with its own key, and the tool needs both keys to move them.
  - It checks Dia’s signatures and converts encrypted values in temporary copies, including saved passwords in profiles without cookies. A database conversion error stops the migration before any profiles are replaced. With no encrypted values there is no Arc key check.
- **Build, then switch:** everything is built in a staging folder first. Dia is only switched over at the very end. If a rename fails or you press Ctrl-C during the switch, the tool reverses completed moves. If recovery fails, keep Dia closed and check the reported backup path. A power loss or force kill can interrupt recovery.
- **Your old Dia profiles** are moved to `~/Library/Application Support/Dia-backup-<date>`. `--no-backup` deletes them instead, but only after a successful run.
- **Running it again** on a Dia that arc2dia already migrated replaces everything you've done in Dia since. The CLI asks you to type `replace` to confirm.

After the run, open Dia, check a profile or two, and unlock a wallet extension. When you're happy, you can turn Dia Sync back on, and it will upload only the clean set.

### Undo

1. Quit Dia.
2. In `~/Library/Application Support/Dia/User Data`, delete the migrated `Default` and `Profile N` folders.
3. Move the folders from `Dia-backup-<date>` back into that `User Data` folder.
4. Copy the backup's `Local State` over Dia's. If the backup has `StorableProfileContainers.json`, move it back into `~/Library/Application Support/Dia`.

## How it works

Like Arc, Dia is built on Chromium, so profile folders are compatible. Two things differ, and the tool handles both:

- **Encryption key.** Cookies and passwords are encrypted with the browser's keychain key (AES-128-CBC, key from PBKDF2). The tool decrypts them with Arc's key and re-encrypts them with Dia's.
- **Extension signatures.** Chromium signs each extension's settings so that tampering is detected, and silently drops an entry whose signature is wrong. Dia checks two signatures per extension:
  - an HMAC-SHA256 over this Mac's hardware UUID, the setting's name and its JSON, with an empty key
  - Dia's keychain key encrypting SHA-256 over the setting's name and its JSON

  The tool re-signs Arc's own entries this way. Before it changes anything, it proves the scheme by re-deriving Dia's own existing signatures. It refuses to sign values whose exact Chromium encoding it can't guarantee: decimal numbers and unusual control characters. Instead it skips that extension and tells you.

Because the tool keeps Arc's exact extension versions, each extension's background worker stays consistent with its stored data.

## Troubleshooting

- **A wallet opens a blank or white side panel (seen with OKX Wallet).** Dia's side panel can show some extensions blank, even though the extension itself works.
  1. Open `chrome-extension://<extension-id>/popup.html` in a tab in that profile. The ID is shown in `chrome://extensions`.
  2. Unlock the extension.
  3. In its own settings, switch the display mode from sidebar or side panel to popup.
- **An extension shows a blank or white popup.** Try toggling it off and on in `chrome://extensions`. Don't remove it: removing an extension deletes its data, including wallet vaults. If the problem stays, keep Arc and ask for help.
- **Duplicate profiles appear, or extensions you didn't have.** Dia Sync was still on. Turn it off, deleting the synced data, then run the tool again.
- **"Dia hasn't been set up yet".** Do step 2 under "Before you start".
- **The tool skipped an extension.** Its data is still in the profile. Installing it from the Chrome Web Store (same extension) usually picks the data up again. Never remove an extension you want to keep, because removing it deletes its data.

No warranty: this is tested against Arc and Dia on Chromium 159 (December 2026), using a sandbox copy of Dia's data plus the checks above. Run `--dry-run` first, and keep Arc installed until you've checked Dia.

## Build a self-contained app

Install Apple’s Command Line Tools and [uv](https://docs.astral.sh/uv/) on the build machine. The build downloads standalone CPython 3.13.11 and pinned binary packages for both architectures. The versions are in [bundle-python.sh](bundle-python.sh).

```sh
./Arc2Dia.command --release
./test-bundle.sh "build/release/Arc to Dia.app"
```

Use `./Arc2Dia.command --build` for a local build with a host-native UI in `build/Arc to Dia.app`. Rebuild after changing the scripts.

## Local checks

Run `~/.cache/arc2dia-venv/bin/python -B -m unittest -v` after the first setup. The tests use temporary profiles and synthetic keys on macOS. They never quit the browsers or read Keychain entries.
