#!/usr/bin/env python3
"""arc2dia - copy every Arc profile into Dia, with extensions and their data.

What moves, per Arc profile:
  * history, cookies (logged-in sessions), site data, autofill, saved passwords
    (cookies/passwords are re-encrypted from Arc's keychain key to Dia's)
  * extensions: the exact version Arc runs, its settings entry re-signed so Dia
    accepts it, plus all extension data (wallet vaults, settings, IndexedDB)
  * Arc pinned tabs + favorites -> bookmarks ("Arc: <space name>" folders)

Run ./run.sh (it sets up the one dependency). See README.md.
"""
import argparse, base64, datetime, hashlib, hmac, json, os, re, shutil, sqlite3, subprocess, sys, time, uuid

try:
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
except ImportError:
    sys.exit("Missing the 'cryptography' package. Start the tool with ./run.sh instead.")

AS = os.path.expanduser("~/Library/Application Support")
CACHE_DIRS = ["Cache", "Code Cache", "GPUCache", "DawnGraphiteCache", "DawnWebGPUCache", "GrShaderCache", "ShaderCache"]
ENCRYPTED_DBS = ["Cookies", "Login Data", "Login Data For Account", "Web Data"]
COMPONENT_LOCATIONS = (5, 10)  # Chromium component / external component extensions


def say(*a):
    print(*a, flush=True)


def die(msg):
    sys.exit(f"\nERROR: {msg}")


# ---------------------------------------------------------------- crypto
def keychain_password(service, account):
    r = subprocess.run(["security", "find-generic-password", "-w", "-s", service, "-a", account],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die(f"could not read '{service}' from the keychain (click Allow when macOS asks).")
    return r.stdout.strip()


def storage_key(password):
    return hashlib.pbkdf2_hmac("sha1", password.encode(), b"saltysalt", 1003, 16)


IV = b" " * 16


def aes_dec(key, blob):
    d = Cipher(algorithms.AES(key), modes.CBC(IV)).decryptor()
    p = d.update(blob[3:]) + d.finalize()
    u = padding.PKCS7(128).unpadder()
    return u.update(p) + u.finalize()


def aes_enc(key, data):
    p = padding.PKCS7(128).padder()
    data = p.update(data) + p.finalize()
    e = Cipher(algorithms.AES(key), modes.CBC(IV)).encryptor()
    return b"v10" + e.update(data) + e.finalize()


def reencrypt_db(path, src_key, dst_key):
    """Re-encrypt every v10 blob in a Chromium SQLite DB. Returns (ok, failed)."""
    if not os.path.exists(path):
        return 0, 0
    con = sqlite3.connect(path)
    ok = bad = 0
    for (t,) in con.execute("select name from sqlite_master where type='table'").fetchall():
        for col in [r[1] for r in con.execute(f'pragma table_info("{t}")')]:
            try:
                rows = con.execute(f'select rowid, "{col}" from "{t}" where typeof("{col}")=\'blob\' '
                                   f'and substr("{col}",1,3)=x\'763130\'').fetchall()
            except sqlite3.OperationalError:
                continue
            for rid, v in rows:
                try:
                    con.execute(f'update "{t}" set "{col}"=? where rowid=?', (aes_enc(dst_key, aes_dec(src_key, v)), rid))
                    ok += 1
                except Exception:
                    bad += 1
    con.commit()
    con.close()
    return ok, bad


# ------------------------------------------------- Chromium pref signing
def machine_uuid():
    io = subprocess.run(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"], capture_output=True, text=True).stdout
    m = re.search(r'"IOPlatformUUID" = "([^"]+)"', io)
    if not m:
        die("could not read this Mac's hardware UUID")
    return m.group(1)


def _prune(v):
    """Chromium drops empty dicts/lists (also inside lists) before hashing."""
    if isinstance(v, dict):
        out = {}
        for k, x in v.items():
            x = _prune(x)
            if isinstance(x, (dict, list)) and not x:
                continue
            out[k] = x
        return out
    if isinstance(v, list):
        out = []
        for x in v:
            x = _prune(x)
            if isinstance(x, (dict, list)) and not x:
                continue
            out.append(x)
        return out
    return v


def _ser(v):
    return json.dumps(_prune(v), sort_keys=True, separators=(",", ":"), ensure_ascii=False).replace("<", "\\u003C")


class Signer:
    """Produces the two signatures Dia checks for each tracked pref:
    HMAC-SHA256(key="", device_id + path + json) and
    os_crypt(SHA256(path + json)) with Dia's keychain key."""

    def __init__(self, dia_key):
        self.key, self.uuid = dia_key, machine_uuid()

    def mac(self, path, value):
        return hmac.new(b"", (self.uuid + path + _ser(value)).encode(), hashlib.sha256).hexdigest().upper()

    def encrypted_hash(self, path, value):
        return base64.b64encode(aes_enc(self.key, hashlib.sha256((path + _ser(value)).encode()).digest())).decode()

    def verify_extension(self, secure_prefs, eid):
        v = secure_prefs["extensions"]["settings"][eid]
        macs = secure_prefs["protection"]["macs"]["extensions"]
        path = "extensions.settings." + eid
        try:
            eh = aes_dec(self.key, base64.b64decode(macs["settings_encrypted_hash"][eid]))
        except Exception:
            return False
        return macs["settings"].get(eid) == self.mac(path, v) and eh == hashlib.sha256((path + _ser(v)).encode()).digest()

    def sign_extension(self, secure_prefs, eid):
        v = secure_prefs["extensions"]["settings"][eid]
        path = "extensions.settings." + eid
        macs = secure_prefs.setdefault("protection", {}).setdefault("macs", {}).setdefault("extensions", {})
        macs.setdefault("settings", {})[eid] = self.mac(path, v)
        macs.setdefault("settings_encrypted_hash", {})[eid] = self.encrypted_hash(path, v)


# ------------------------------------------------------- Arc sidebar
def chrome_time():
    return str(int((time.time() + 11644473600) * 1_000_000))


_ids = [100]


def _nid():
    _ids[0] += 1
    return str(_ids[0])


def arc_sidebar_bookmarks(arc_root):
    """{profile_dir: [bookmark nodes]} built from Arc favorites + pinned tabs."""
    f = f"{arc_root}/StorableSidebar.json"
    if not os.path.exists(f):
        return {}
    d = json.load(open(f))
    conts = [c for c in d.get("sidebar", {}).get("containers", []) if "spaces" in c]
    if not conts:
        return {}
    cont = conts[0]
    it = cont.get("items", [])
    items = {it[i]: it[i + 1] for i in range(0, len(it) - 1, 2) if isinstance(it[i], str)}

    def pid_of(prof):
        return "Default" if "default" in prof else prof.get("custom", {}).get("_0", {}).get("directoryBasename")

    def node(iid):
        x = items.get(iid)
        if not x:
            return None
        data, title = x.get("data", {}), x.get("title")
        if "tab" in data:
            url = data["tab"].get("savedURL")
            if not url:
                return None
            return {"type": "url", "name": title or data["tab"].get("savedTitle") or url, "url": url,
                    "date_added": chrome_time(), "guid": str(uuid.uuid4()), "id": _nid()}
        kids = [n for n in (node(c) for c in x.get("childrenIds", [])) if n]
        if not kids:
            return None
        return {"type": "folder", "name": title or "Folder", "children": kids, "date_added": chrome_time(),
                "date_modified": "0", "guid": str(uuid.uuid4()), "id": _nid()}

    def children(cid):
        x = items.get(cid)
        return [n for n in (node(c) for c in x.get("childrenIds", [])) if n] if x else []

    out = {}
    ta = cont.get("topAppsContainerIDs", [])
    for i in range(0, len(ta) - 1, 2):
        if isinstance(ta[i], dict):
            out.setdefault(pid_of(ta[i]), []).extend(children(ta[i + 1]))
    sp = cont.get("spaces", [])
    for s in (sp[i] for i in range(1, len(sp), 2) if isinstance(sp[i], dict)):
        pid = pid_of(s.get("profile", {}))
        cids = s.get("containerIDs", [])
        pinned = next((cids[i + 1] for i in range(len(cids) - 1) if cids[i] == "pinned"), None)
        kids = children(pinned)
        if kids:
            out.setdefault(pid, []).append({"type": "folder", "name": f"Arc: {s.get('title') or 'Space'}",
                                            "children": kids, "date_added": chrome_time(), "date_modified": "0",
                                            "guid": str(uuid.uuid4()), "id": _nid()})
    return out


def add_bookmarks(pdir, nodes):
    if not nodes:
        return 0
    f = f"{pdir}/Bookmarks"
    if os.path.exists(f):
        b = json.load(open(f))
        b.pop("checksum", None)
    else:
        def root(name, guid, i):
            return {"children": [], "date_added": chrome_time(), "date_modified": "0", "guid": guid,
                    "id": i, "name": name, "type": "folder"}
        b = {"roots": {"bookmark_bar": root("Bookmarks bar", "0bc5d13f-2cba-5d74-951f-3f233fe6c908", "1"),
                       "other": root("Other bookmarks", "82b081ec-3dd3-529c-8475-ab6c344590dd", "2"),
                       "synced": root("Mobile bookmarks", "4cf2e351-0e85-532b-bb37-df045d8f8d0f", "3")},
             "version": 1}
    b["roots"]["bookmark_bar"]["children"].extend(nodes)
    json.dump(b, open(f, "w"), indent=3)

    def count(n):
        return 1 if n["type"] == "url" else sum(count(c) for c in n.get("children", []))
    return sum(count(n) for n in nodes)


# ------------------------------------------------------------ helpers
def running(app):
    return subprocess.run(["pgrep", "-x", app], capture_output=True).returncode == 0


def quit_app(app):
    subprocess.run(["osascript", "-e", f'tell application "{app}" to quit'], capture_output=True)
    for _ in range(40):
        if not running(app):
            return True
        time.sleep(1)
    return not running(app)


def load_json(p, default=None):
    try:
        return json.load(open(p))
    except Exception:
        return default


def chromium_major(user_data):
    try:
        return int(open(f"{user_data}/Last Version").read().strip().split(".")[0])
    except Exception:
        return None


def arc_profiles(arc_ud):
    ic = load_json(f"{arc_ud}/Local State", {}).get("profile", {}).get("info_cache", {})
    out = []
    for d, v in ic.items():
        if v.get("name", "").startswith("__ARC") or not os.path.isdir(f"{arc_ud}/{d}"):
            continue  # Arc's hidden system profile
        out.append(d)
    return sorted(out, key=lambda d: (d != "Default", int(d.split()[-1]) if d.startswith("Profile ") else 0))


def arc_profile_label(arc_root, arc_ud, d):
    """Prefer Arc's space title over placeholder profile names like 'Person 1'."""
    name = load_json(f"{arc_ud}/Local State", {})["profile"]["info_cache"][d].get("name") or d
    if re.fullmatch(r"Person \d+", name):
        sb = load_json(f"{arc_root}/StorableSidebar.json", {})
        for c in sb.get("sidebar", {}).get("containers", []):
            sp = c.get("spaces", [])
            for s in (sp[i] for i in range(1, len(sp), 2) if isinstance(sp[i], dict)):
                prof = s.get("profile", {})
                pid = "Default" if "default" in prof else prof.get("custom", {}).get("_0", {}).get("directoryBasename")
                if pid == d and s.get("title"):
                    return s["title"]
    return name


def user_extensions(pdir):
    """Arc's installed (non-component) extensions: {id: settings entry}."""
    s = {}
    for f in ("Preferences", "Secure Preferences"):
        for eid, e in load_json(f"{pdir}/{f}", {}).get("extensions", {}).get("settings", {}).items():
            s.setdefault(eid, {}).update(e)
    out = {}
    for eid, e in s.items():
        if e.get("location") in COMPONENT_LOCATIONS or not e.get("path"):
            continue
        path = e["path"] if os.path.isabs(e["path"]) else f"{pdir}/Extensions/{e['path']}"
        if os.path.isdir(path):
            out[eid] = e
    return out


def ext_name(pdir, e):
    try:
        root = e["path"] if os.path.isabs(e["path"]) else f"{pdir}/Extensions/{e['path']}"
        man = e.get("manifest") or json.load(open(f"{root}/manifest.json"))
        n = man.get("name", "")
        if n.startswith("__MSG_"):
            for loc in ("en", "en_US", man.get("default_locale", "en")):
                msgs = load_json(f"{root}/_locales/{loc}/messages.json")
                if msgs:
                    n = {k.lower(): v for k, v in msgs.items()}.get(n[6:-2].lower(), {}).get("message", n)
                    break
        return n
    except Exception:
        return "?"


# --------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser(description="Copy all Arc profiles (with extensions + their data) into Dia.")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    ap.add_argument("--no-backup", action="store_true", help="delete Dia's existing profiles instead of moving them to a backup folder")
    ap.add_argument("--arc-dir", default=f"{AS}/Arc", help=argparse.SUPPRESS)
    ap.add_argument("--dia-dir", default=f"{AS}/Dia", help=argparse.SUPPRESS)
    ap.add_argument("--no-quit", action="store_true", help=argparse.SUPPRESS)
    a = ap.parse_args()

    arc_root, dia_root = a.arc_dir, a.dia_dir
    arc_ud, dia_ud = f"{arc_root}/User Data", f"{dia_root}/User Data"

    # ---- preflight
    if sys.platform != "darwin":
        die("macOS only.")
    if not os.path.exists(f"{arc_ud}/Local State"):
        die(f"no Arc data found at {arc_ud}")
    if not os.path.exists(f"{dia_ud}/Local State") or not os.path.exists(f"{dia_ud}/Default/Secure Preferences"):
        die("Dia hasn't been set up yet. Open Dia once, sign in, SKIP any import offer, then quit Dia and run this again.")
    am, dm = chromium_major(arc_ud), chromium_major(dia_ud)
    if am and dm and am > dm:
        die(f"Arc runs Chromium {am} but Dia runs {dm}. Update Dia first (Dia > Check for Updates).")

    profiles = arc_profiles(arc_ud)
    if not profiles:
        die("no Arc profiles found")
    dia_ls = load_json(f"{dia_ud}/Local State", {})
    deleted = set(dia_ls.get("profiles", {}).get("profile_basenames_deleted", []))

    # Destination folder names: keep Arc's, but never a name Dia has queued for deletion.
    dest, used, n = {}, set(), 1
    for p in profiles:
        name = p
        if name in deleted or name in used:
            while f"Profile {n}" in deleted or f"Profile {n}" in used or f"Profile {n}" in profiles:
                n += 1
            name = f"Profile {n}"
        dest[p] = name
        used.add(name)

    say("\nArc -> Dia plan")
    say("================")
    plan = []
    for p in profiles:
        label = arc_profile_label(arc_root, arc_ud, p)
        exts = user_extensions(f"{arc_ud}/{p}")
        names = sorted(ext_name(f"{arc_ud}/{p}", e) + (" (off)" if e.get("disable_reasons") else "") for e in exts.values())
        plan.append((p, label, exts))
        say(f"  {label:28} {p:10} -> Dia '{dest[p]}'   extensions: {', '.join(names) or 'none'}")
    existing = sorted(x for x in os.listdir(dia_ud) if x == "Default" or x.startswith("Profile "))
    say(f"\n  Dia's current profiles ({len(existing)}) will be {'DELETED' if a.no_backup else 'moved to a backup folder'}.")
    say("  Arc itself is only read, never changed.")
    say("\n  BEFORE YOU CONTINUE: Dia Sync must be OFF (Dia Settings > Sync). If it is on, Dia's servers")
    say("  push your old Dia profiles and extensions back on top of the migrated ones.")
    if a.dry_run:
        say("\nDry run: nothing changed.")
        return
    if not a.yes and input("\nType 'migrate' to continue: ").strip().lower() != "migrate":
        die("cancelled")

    # ---- quit browsers (copying live databases corrupts them)
    for app in ("Arc", "Dia") if not a.no_quit else ():
        if running(app) and not quit_app(app):
            die(f"please quit {app} (Cmd+Q) and run again")

    say("\nReading keychain keys (click 'Allow' on both macOS prompts)...")
    arc_key = storage_key(keychain_password("Arc Safe Storage", "Arc"))
    dia_key = storage_key(keychain_password("Dia Safe Storage", "Dia"))
    signer = Signer(dia_key)

    # ---- base Secure Preferences from Dia's own fresh Default (valid Dia signatures)
    base_sp = load_json(f"{dia_ud}/Default/Secure Preferences")
    bset = base_sp.setdefault("extensions", {}).setdefault("settings", {})
    for eid in [e for e, v in bset.items() if v.get("location") not in COMPONENT_LOCATIONS]:
        bset.pop(eid)
        for d in base_sp.get("protection", {}).get("macs", {}).get("extensions", {}).values():
            if isinstance(d, dict):
                d.pop(eid, None)

    # ---- back up / clear Dia profiles
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{dia_root}-backup-{stamp}"
    if not a.no_backup:
        os.makedirs(backup)
        shutil.copy2(f"{dia_ud}/Local State", f"{backup}/Local State")
    for x in existing:
        if a.no_backup:
            shutil.rmtree(f"{dia_ud}/{x}")
        else:
            shutil.move(f"{dia_ud}/{x}", f"{backup}/{x}")
    for f in ("StorableProfileContainers.json",):
        if os.path.exists(f"{dia_root}/{f}"):
            if a.no_backup:
                os.remove(f"{dia_root}/{f}")
            else:
                shutil.move(f"{dia_root}/{f}", f"{backup}/{f}")
    if not a.no_backup:
        say(f"Old Dia profiles backed up to: {backup}")

    bookmarks = arc_sidebar_bookmarks(arc_root)
    arc_ic = load_json(f"{arc_ud}/Local State")["profile"]["info_cache"]
    info_cache, report = {}, []

    for p, label, exts in plan:
        d = f"{dia_ud}/{dest[p]}"
        say(f"\nCopying {label} ...")
        subprocess.run(["cp", "-cR", f"{arc_ud}/{p}", d], check=True)  # APFS clone: fast, no extra space
        for c in CACHE_DIRS:
            shutil.rmtree(f"{d}/{c}", ignore_errors=True)
        crypt = {db: reencrypt_db(f"{d}/{db}", arc_key, dia_key) for db in ENCRYPTED_DBS}
        fails = sum(b for _, b in crypt.values())
        bm = add_bookmarks(d, bookmarks.get(p, []))

        # extensions: Arc's own entry + files (same version => service worker DB stays consistent), signed for Dia
        sp = json.loads(json.dumps(base_sp))
        for eid, e in exts.items():
            sp["extensions"]["settings"][eid] = e
            signer.sign_extension(sp, eid)
            assert signer.verify_extension(sp, eid)
        json.dump(sp, open(f"{d}/Secure Preferences", "w"))
        pr = load_json(f"{d}/Preferences", {})
        pr.get("extensions", {}).pop("settings", None)  # settings live in Secure Preferences
        json.dump(pr, open(f"{d}/Preferences", "w"))

        e = dict(arc_ic.get(p, {}))
        e["name"], e["is_using_default_name"] = label, False
        info_cache[dest[p]] = e
        report.append((label, dest[p], sum(o for o, _ in crypt.values()), fails, bm, len(exts)))

    # ---- Local State
    dia_ls = load_json(f"{dia_ud}/Local State")
    pr = dia_ls.setdefault("profile", {})
    pr["info_cache"] = info_cache
    pr["profiles_order"] = [dest[p] for p in profiles]
    pr["last_used"] = dest[profiles[0]]
    pr["last_active_profiles"] = [dest[profiles[0]]]
    nums = [int(x.split()[-1]) for x in info_cache if x.startswith("Profile ")]
    pr["profiles_created"] = max([pr.get("profiles_created", 0)] + [x + 1 for x in nums])
    dia_ls.setdefault("profiles", {})["profile_basenames_deleted"] = []
    json.dump(dia_ls, open(f"{dia_ud}/Local State", "w"))

    say("\nDone.")
    say(f"  {'profile':28} {'folder':11} {'secrets':>8} {'failed':>6} {'bookmarks':>9} {'extensions':>10}")
    for r in report:
        say(f"  {r[0]:28} {r[1]:11} {r[2]:8} {r[3]:6} {r[4]:9} {r[5]:10}")
    say("\nOpen Dia and check a profile or two (unlock one wallet extension).")
    say("When happy, you can turn Dia Sync back on; it will upload this clean set.")


if __name__ == "__main__":
    main()
