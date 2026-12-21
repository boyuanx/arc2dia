# Arc to Dia user guide

[Get started](../README.md#get-started) · [Restore your previous profiles](#restore-your-previous-profiles) · [Troubleshooting](#troubleshooting) · [Run from source](#run-from-source)

## What gets copied

Each Arc profile becomes a Dia profile. Several spaces can share a profile.
For a placeholder name like **Person 1**, the assistant looks for a matching
space title. It copies history, cookies (including extension cookies), site
data, autofill and saved passwords. Some sites may ask you to sign in again.

Favorites appear first on the bookmarks bar, followed by folders for pinned
tabs, one per space. Unpinned tabs, Boosts and Easels stay in Arc. Check your
default search engine and file access permissions in Dia after migration.

The assistant copies supported extensions at the versions installed in Arc
to keep their background workers and stored data together. It preserves each
extension’s on or off state. Developer mode turns on if it was enabled in Arc
or if the profile has unpacked extensions. The assistant also copies missing
native messaging manifests so extensions such as 1Password can connect to
their desktop apps.

Dia can remove extensions installed by another app or managed by a policy.
The assistant skips those entries and reports them. It keeps their data in
the copied profile.

## Review and confirm

Dia needs the same Chromium version as Arc or newer. Open Dia once, sign in,
skip its import offer and turn off Sync as described in [Get started](../README.md#get-started).

**Preview** leaves both browsers running. **Prepare Migration** quits Arc,
Dia and their background processes, then refreshes the plan. Review which
profiles will move to the backup. Choose **Cancel** to stop or **Migrate
Profiles** to proceed. If you’ve migrated before, the button says
**Replace Dia Profiles**.

Each browser uses its own Keychain key to protect logins. When macOS asks
for **Arc Safe Storage** and **Dia Safe Storage**, choose **Allow** for both.
Keep the browsers closed until the report appears.

## Restore your previous profiles

The assistant keeps your previous Dia profiles in
`~/Library/Application Support/Dia-backup-<date>`. Choose **Open Backup in
Finder** after migration, or press ⇧⌘G in Finder and enter
`~/Library/Application Support` to find the backup for the run you want to undo.

1. Quit Dia. Keep Sync off while you restore the backup.
2. In `~/Library/Application Support/Dia/User Data`, move the migrated
   `Default`, `Profile N` folders and `Local State` file to a separate folder
   outside Dia so you can recover any newer changes.
3. Copy the backed-up profile folders and `Local State` into `User Data`.
4. If the backup includes `StorableProfileContainers.json`, save any current
   copy elsewhere, then copy the backup file into `~/Library/Application Support/Dia`.
5. Reopen Dia and check the restored profiles before turning Sync back on.

These steps restore the profile folders and settings. Native messaging
manifests copied into `User Data/NativeMessagingHosts` remain in place.

## Troubleshooting

**Dia hasn’t been set up yet.** Open Dia, sign in, skip its import offer and
quit with ⌘Q. Try the preview again.

**Duplicate profiles or unexpected extensions.** Check Dia Sync. If it’s on,
turn it off and let Dia delete the synced data. Save any changes you made in
Dia before running the migration again.

**A wallet opens a blank side panel.** This can happen with OKX Wallet.
Find the extension ID in `chrome://extensions`. In that same profile, open
`chrome-extension://<extension-id>/popup.html`, unlock the wallet and switch
the extension’s display mode from side panel to popup if available.

**An extension shows a blank popup.** Try turning it off and back on in
`chrome://extensions`. Removing an extension can delete its data, including
wallet vaults. If the problem persists, keep Arc installed and
[ask for help](https://github.com/boyuanx/arc2dia/issues).

**The assistant skipped an extension.** Check the report for the reason.
If the same extension is available from the Chrome Web Store, installing
it in the matching profile may restore access to the copied data.

**The switch was interrupted.** The assistant prepares temporary copies first.
If a rename fails or you press Ctrl-C during the switch, it tries to reverse
the completed moves. Power loss or a forced quit can interrupt recovery.
If restoration is incomplete, keep Dia closed, preserve the backup and the
remaining files, and check the paths in the error report before moving anything.

## How it works

Both browsers use Chromium. The assistant converts saved logins and extension
settings in temporary copies of Arc’s profiles before switching Dia over.

- **Cookies and passwords.** The assistant decrypts supported values with
  Arc’s key and encrypts them with Dia’s key using AES-128-CBC and a key
  derived with PBKDF2. It checks every encrypted value it converts, including
  passwords in profiles with no cookies. A conversion error stops migration
  before the profile switch. With no encrypted values, there’s no Arc key check.
- **Extension settings.** The assistant checks its signing method against
  Dia’s existing signatures. It recreates an HMAC-SHA256 with an empty key
  over the Mac’s hardware UUID, setting name and JSON. It also encrypts the
  SHA-256 digest of the setting name and JSON with Dia’s key. If it can’t
  reproduce Chromium’s encoding for a value such as a decimal number or an
  unusual control character, it skips that extension and reports it.

Earlier compatibility testing used Arc and a sandbox copy of Dia on Chromium
159. Browser updates can change these formats. Keep Arc installed while you
check your migrated profiles.

## Run from source

The [downloadable app](https://github.com/boyuanx/arc2dia/releases/latest)
already includes Python. For the command line, install [uv](https://docs.astral.sh/uv/)
or Apple’s Command Line Tools (`xcode-select --install`). The first run needs
internet access to set up `~/.cache/arc2dia-venv`.

```bash
cd arc2dia
./run.sh --dry-run
./run.sh
```

The dry run previews the plan without quitting the browsers. The second
command quits both browsers and asks you to type `migrate` or, on a repeat
run, `replace`. The CLI keeps a backup by default. **`--no-backup` deletes
your previous Dia profiles after a successful run.**

To use the assistant from a source checkout, double-click **Arc2Dia.command**.
It compiles the window with Apple’s Command Line Tools and uses the same
Python environment as the CLI.

## Build a self-contained app

Install Apple’s Command Line Tools and [uv](https://docs.astral.sh/uv/) on the
build machine. The build downloads standalone CPython 3.13.11 and the pinned
binary packages in [bundle-python.sh](../bundle-python.sh) for both architectures.

```sh
./Arc2Dia.command --release
./test-bundle.sh "build/release/Arc to Dia.app"
```

Use `./Arc2Dia.command --build` for a local build with a host-native UI in
`build/Arc to Dia.app`. Rebuild after changing the scripts.

## Local checks

After running the CLI once, use
`~/.cache/arc2dia-venv/bin/python -B -m unittest -v`. The tests use temporary
profiles and synthetic keys. They don’t quit browsers or read Keychain entries.
