<div align="center">
  <img src="AppIcon.png" width="136" alt="Arc to Dia">
  <h1>Move your Arc profiles to Dia</h1>
  <p>Bring your logins, extensions and pinned tabs with you.<br>
  Arc to Dia copies your profiles on your Mac and leaves Arc untouched.</p>
  <p><a href="https://github.com/boyuanx/arc2dia/releases/download/v0.2.0/Arc-to-Dia-v0.2.0-macOS-universal.zip"><img src="docs/download.svg" alt="Download for macOS" width="240"></a></p>
  <p><a href="#supported-macs">Supported Macs</a> &nbsp; · &nbsp; <a href="docs/guide.md">User guide</a> &nbsp; · &nbsp; <a href="CHANGELOG.md">What’s new</a></p>
</div>

## What comes with you?

**Your profiles.** Keep work and personal browsing separate. Each Arc profile
gets its own history, saved passwords, cookies and site data in Dia.

**Your extensions.** Bring the versions you use in Arc, along with their
settings, wallet vaults and userscripts. Extensions you turned off stay off.

**Your sidebar.** Find favorites at the start of the bookmarks bar. Each space
with pinned tabs gets a folder named after it, such as **Arc: Work**.

<details>
<summary><strong>What stays in Arc?</strong></summary>

Unpinned tabs, Boosts, Easels and some browser preferences stay in Arc.
The assistant lists extensions it skips, including those managed by a policy.
See [what gets copied](docs/guide.md#what-gets-copied) for details.

</details>

## Supported Macs

Arc to Dia runs on **macOS 13 or later** on Apple silicon and Intel Macs.
The download includes everything you need to migrate offline.

[Version 0.2.0](https://github.com/boyuanx/arc2dia/releases/tag/v0.2.0) is
ad hoc signed. Apple hasn’t notarized it, so macOS may block it from opening.

## Get started

**The assistant replaces your current Dia profiles and keeps a backup.**
If you migrate again, changes you’ve made in Dia move into the new backup.

1. Update both browsers. Open Dia, sign in and skip the import offer.
2. In **Dia Settings → Sync**, turn off Sync and let Dia delete its synced
   data. Leaving Sync on can bring back old profiles and duplicate extensions.
3. Unzip the download, open **Arc to Dia.app** and choose **Preview**.
   You can review your profiles while both browsers are open.
4. Check **Dia Sync is off** and choose **Prepare Migration**. Both browsers
   will quit. Review the final plan before you confirm.
5. Allow both Keychain prompts. Keep Arc and Dia closed until the report appears.

Choose **Open Backup in Finder** to locate your previous profiles. Open Dia
and check your logins, bookmarks and extensions before turning Sync back on.
Keep Arc installed until you’ve checked everything.

[Restore your previous profiles](docs/guide.md#restore-your-previous-profiles) ·
[Troubleshooting](docs/guide.md#troubleshooting) ·
[Run from source](docs/guide.md#run-from-source)
