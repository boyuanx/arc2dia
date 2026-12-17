#!/usr/bin/env python3
"""arc2dia - copy every Arc profile into Dia, with extensions and their data.

What moves, per Arc profile:
  * history, cookies (logged-in sessions), site data, autofill, saved passwords
    (encrypted values are re-encrypted from Arc's keychain key to Dia's)
  * extensions: the exact version Arc runs, its settings entry re-signed so Dia
    accepts it, plus all extension data (wallet vaults, settings, IndexedDB)
  * Arc favorites + pinned tabs -> bookmarks

Safety model:
  * Arc is only ever read. Profiles are cloned out of it; nothing is written back.
  * Everything is built in a staging folder first. Dia is only touched in a final
    swap, which rolls back automatically if anything fails or you press Ctrl-C.
  * Dia's previous profiles are moved to a backup folder (deleted only after a
    successful run when --no-backup is given).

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
# SQLite files that can hold os_crypt ("v10") encrypted values.
ENCRYPTED_DBS = ["Cookies", "Extension Cookies", "Login Data", "Login Data For Account", "Web Data", "Account Web Data"]
COMPONENT_LOCATIONS = (5, 10)          # Chromium component extensions (provided by the browser itself)
KEEP_LOCATIONS = (1, 4, 8)             # Web Store / unpacked / command-line: survive in Dia as-is
EXTERNAL_LOCATIONS = (2, 3, 6, 7, 9)   # external/policy: Dia would uninstall them (and their data) on launch
STATE_KEY = "arc2dia"


class Fail(Exception):
    pass


def say(*a):
    print(*a, flush=True)


def warn(msg):
    print(f"  WARNING: {msg}", flush=True)


def die(msg):
    raise Fail(msg)


# ------------------------------------------------------------------ files
def read_json(path, missing=None):
    """Load JSON. A missing file returns `missing`; an unreadable one is an error, never silently {}."""
    if not os.path.exists(path):
        if missing is None:
            die(f"missing file: {path}")
        return missing
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        die(f"could not read {path}: {e}")


def write_json(path, obj, **kw):
    """Atomic write: temp file in the same folder, fsync, then rename over the target."""
    tmp = f"{path}.arc2dia-tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, **kw)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def under(path, root):
    rp, rr = os.path.realpath(path), os.path.realpath(root)
    return rp == rr or rp.startswith(rr + os.sep)


def profile_num(name):
    m = re.fullmatch(r"Profile (\d+)", name)
    return int(m.group(1)) if m else None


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
    if blob[:3] != b"v10":
        raise ValueError("not a v10 blob")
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
    """Re-encrypt every v10 blob in a Chromium SQLite DB. Returns (ok, failed, problems)."""
    ok = bad = 0
    problems = []
    try:
        con = sqlite3.connect(path)
        for (t,) in con.execute("select name from sqlite_master where type='table'").fetchall():
            cols = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
            for col in cols:
                try:
                    rows = con.execute(f'select rowid, "{col}" from "{t}" where typeof("{col}")=\'blob\' '
                                       f'and substr("{col}",1,3)=x\'763130\'').fetchall()
                except sqlite3.OperationalError as e:
                    # e.g. WITHOUT ROWID table: only a problem if it actually holds encrypted values
                    try:
                        n = con.execute(f'select count(*) from "{t}" where typeof("{col}")=\'blob\' '
                                        f'and substr("{col}",1,3)=x\'763130\'').fetchone()[0]
                    except sqlite3.OperationalError:
                        n = 0
                    if n:
                        bad += n
                        problems.append(f"{t}.{col}: {n} values not re-encrypted ({e})")
                    continue
                for rid, v in rows:
                    try:
                        con.execute(f'update "{t}" set "{col}"=? where rowid=?',
                                    (aes_enc(dst_key, aes_dec(src_key, v)), rid))
                        ok += 1
                    except Exception:
                        bad += 1
        con.commit()
        con.close()
    except sqlite3.Error as e:
        problems.append(f"{os.path.basename(path)}: {e}")
        bad += 1
    return ok, bad, problems


# ------------------------------------------------- Chromium pref signing
class Unsupported(Exception):
    pass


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


_ESC = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t",
        "<": "\\u003C", " ": "\\u2028", " ": "\\u2029"}


def _str(s):
    out = []
    for ch in s:
        c = ord(ch)
        if ch in _ESC:
            out.append(_ESC[ch])
        elif c < 0x20 or 0x7F <= c <= 0x9F or 0xD800 <= c <= 0xDFFF:
            # Chromium's exact escaping here isn't verified; refuse rather than sign wrongly.
            raise Unsupported(f"control character U+{c:04X}")
        else:
            out.append(ch)
    return '"' + "".join(out) + '"'


def _json(v):
    """Chromium JSONWriter output for the values we sign (sorted keys, compact)."""
    if v is None:
        return "null"
    if v is True:
        return "true"
    if v is False:
        return "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        raise Unsupported("floating-point value")  # Chromium's double formatting differs from Python's
    if isinstance(v, str):
        return _str(v)
    if isinstance(v, list):
        return "[" + ",".join(_json(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ",".join(_str(k) + ":" + _json(v[k]) for k in sorted(v)) + "}"
    raise Unsupported(type(v).__name__)


def _ser(v):
    return _json(_prune(v))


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

    def check(self, path, value, mac, enc):
        try:
            eh = aes_dec(self.key, base64.b64decode(enc))
        except Exception:
            return False
        return mac == self.mac(path, value) and eh == hashlib.sha256((path + _ser(value)).encode()).digest()

    def sign_extension(self, sp, eid):
        v = sp["extensions"]["settings"][eid]
        path = "extensions.settings." + eid
        mac, enc = self.mac(path, v), self.encrypted_hash(path, v)  # may raise Unsupported before anything changes
        macs = sp.setdefault("protection", {}).setdefault("macs", {}).setdefault("extensions", {})
        macs.setdefault("settings", {})[eid] = mac
        macs.setdefault("settings_encrypted_hash", {})[eid] = enc

    def sign_atomic(self, sp, dotted, value):
        """Set and sign an atomic tracked pref such as extensions.ui.developer_mode."""
        mac, enc = self.mac(dotted, value), self.encrypted_hash(dotted, value)
        *parents, leaf = dotted.split(".")
        node, macs = sp, sp.setdefault("protection", {}).setdefault("macs", {})
        for p in parents:
            node = node.setdefault(p, {})
            macs = macs.setdefault(p, {})
        node[leaf] = value
        macs[leaf] = mac
        macs[leaf + "_encrypted_hash"] = enc


def unsign_extension(sp, eid):
    sp.get("extensions", {}).get("settings", {}).pop(eid, None)
    for d in sp.get("protection", {}).get("macs", {}).get("extensions", {}).values():
        if isinstance(d, dict):
            d.pop(eid, None)


def self_check(signer, dia_ud, profiles):
    """Prove the signing scheme matches this Dia build by re-deriving Dia's own signatures."""
    ok = total = 0
    for p in profiles:
        sp = read_json(f"{dia_ud}/{p}/Secure Preferences", missing={})
        macs = sp.get("protection", {}).get("macs", {}).get("extensions", {})
        for eid, v in sp.get("extensions", {}).get("settings", {}).items():
            mac, enc = macs.get("settings", {}).get(eid), macs.get("settings_encrypted_hash", {}).get(eid)
            if not (mac and enc):
                continue
            try:
                good = signer.check("extensions.settings." + eid, v, mac, enc)
            except Unsupported:
                continue
            total += 1
            ok += good
    if total == 0:
        die("could not find any Dia extension signatures to check the signing scheme against.")
    if ok != total:
        die(f"this Dia version signs settings differently than expected ({ok}/{total} of Dia's own signatures "
            "reproduced). Nothing was changed. The tool needs an update for this Dia version.")
    return total


# ------------------------------------------------------- Arc sidebar
def chrome_time():
    return str(int((time.time() + 11644473600) * 1_000_000))


_ids = [100]


def _nid():
    _ids[0] += 1
    return str(_ids[0])


def arc_sidebar_bookmarks(arc_root):
    """{arc_profile_dir: [bookmark nodes]} from Arc favorites + pinned tabs. Best effort."""
    f = f"{arc_root}/StorableSidebar.json"
    try:
        d = read_json(f, missing={})
        conts = [c for c in d.get("sidebar", {}).get("containers", []) if isinstance(c, dict) and "spaces" in c]
        if not conts:
            return {}
        cont = conts[0]
        it = cont.get("items", [])
        items = {it[i]: it[i + 1] for i in range(0, len(it) - 1, 2) if isinstance(it[i], str) and isinstance(it[i + 1], dict)}

        def pid_of(prof):
            if not isinstance(prof, dict):
                return None
            return "Default" if "default" in prof else prof.get("custom", {}).get("_0", {}).get("directoryBasename")

        def node(iid, depth=0):
            x = items.get(iid)
            if not x or depth > 50:
                return None
            data, title = x.get("data") or {}, x.get("title")
            if "tab" in data:
                url = (data.get("tab") or {}).get("savedURL")
                if not url:
                    return None
                return {"type": "url", "name": title or data["tab"].get("savedTitle") or url, "url": url,
                        "date_added": chrome_time(), "guid": str(uuid.uuid4()), "id": _nid()}
            kids = [n for n in (node(c, depth + 1) for c in x.get("childrenIds") or []) if n]
            if not kids:
                return None
            return {"type": "folder", "name": title or "Folder", "children": kids, "date_added": chrome_time(),
                    "date_modified": "0", "guid": str(uuid.uuid4()), "id": _nid()}

        def children(cid):
            x = items.get(cid)
            return [n for n in (node(c) for c in x.get("childrenIds") or []) if n] if x else []

        out = {}
        ta = cont.get("topAppsContainerIDs", [])
        for i in range(0, len(ta) - 1, 2):
            pid = pid_of(ta[i])
            if pid:
                out.setdefault(pid, []).extend(children(ta[i + 1]))
        sp = cont.get("spaces", [])
        for s in (sp[i] for i in range(1, len(sp), 2) if isinstance(sp[i], dict)):
            pid = pid_of(s.get("profile"))
            cids = s.get("containerIDs") or []
            pinned = next((cids[i + 1] for i in range(len(cids) - 1) if cids[i] == "pinned"), None)
            kids = children(pinned)
            if pid and kids:
                out.setdefault(pid, []).append({"type": "folder", "name": f"Arc: {s.get('title') or 'Space'}",
                                                "children": kids, "date_added": chrome_time(), "date_modified": "0",
                                                "guid": str(uuid.uuid4()), "id": _nid()})
        return out
    except Fail:
        raise
    except Exception as e:
        warn(f"could not read Arc's pinned tabs/favorites ({e}); bookmarks from the Arc sidebar are skipped.")
        return {}


def add_bookmarks(pdir, nodes):
    if not nodes:
        return 0
    f = f"{pdir}/Bookmarks"
    b = read_json(f, missing={})
    b.pop("checksum", None)
    if "roots" not in b:
        def root(name, guid, i):
            return {"children": [], "date_added": chrome_time(), "date_modified": "0", "guid": guid,
                    "id": i, "name": name, "type": "folder"}
        b = {"roots": {"bookmark_bar": root("Bookmarks bar", "0bc5d13f-2cba-5d74-951f-3f233fe6c908", "1"),
                       "other": root("Other bookmarks", "82b081ec-3dd3-529c-8475-ab6c344590dd", "2"),
                       "synced": root("Mobile bookmarks", "4cf2e351-0e85-532b-bb37-df045d8f8d0f", "3")},
             "version": 1}
    b["roots"]["bookmark_bar"].setdefault("children", []).extend(nodes)
    write_json(f, b, indent=3)

    def count(n):
        return 1 if n["type"] == "url" else sum(count(c) for c in n.get("children", []))
    return sum(count(n) for n in nodes)


# --------------------------------------------------------- processes
def app_running(app):
    """Main app or any of its helper processes (network/storage services hold the databases)."""
    return subprocess.run(["pgrep", "-f", f"/{app}.app/Contents/"], capture_output=True).returncode == 0


def quit_app(app, wait=60):
    subprocess.run(["osascript", "-e", f'tell application "{app}" to quit'], capture_output=True)
    for _ in range(wait):
        if not app_running(app):
            return True
        time.sleep(1)
    return False


# ------------------------------------------------------ Arc inspection
def chromium_version(user_data):
    try:
        with open(f"{user_data}/Last Version", encoding="utf-8") as f:
            return tuple(int(x) for x in f.read().strip().split("."))
    except Exception:
        return None


def arc_profiles(arc_ud):
    ic = read_json(f"{arc_ud}/Local State").get("profile", {}).get("info_cache", {})
    out = []
    for d, v in ic.items():
        name = (v or {}).get("name") or ""
        if name.startswith("__ARC") or not os.path.isdir(f"{arc_ud}/{d}"):
            continue  # Arc's hidden system profile / stale entries
        if d != "Default" and profile_num(d) is None:
            warn(f"skipping Arc profile folder with an unexpected name: {d!r}")
            continue
        out.append(d)
    return sorted(out, key=lambda d: (d != "Default", profile_num(d) or 0))


def arc_profile_label(arc_root, arc_ic, d):
    """Prefer Arc's space title over placeholder profile names like 'Person 1'."""
    name = (arc_ic.get(d) or {}).get("name") or d
    if re.fullmatch(r"Person \d+", name):
        try:
            sb = read_json(f"{arc_root}/StorableSidebar.json", missing={})
            for c in sb.get("sidebar", {}).get("containers", []):
                sp = c.get("spaces", []) if isinstance(c, dict) else []
                for s in (sp[i] for i in range(1, len(sp), 2) if isinstance(sp[i], dict)):
                    prof = s.get("profile") or {}
                    pid = "Default" if "default" in prof else prof.get("custom", {}).get("_0", {}).get("directoryBasename")
                    if pid == d and s.get("title"):
                        return s["title"]
        except Exception:
            pass
    return name


def ext_root(pdir, e):
    p = e.get("path") or ""
    return p if os.path.isabs(p) else f"{pdir}/Extensions/{p}"


def user_extensions(pdir):
    """Installed, non-component extensions: {id: settings entry}. Secure Preferences wins."""
    sec = read_json(f"{pdir}/Secure Preferences", missing={}).get("extensions", {}).get("settings", {})
    reg = read_json(f"{pdir}/Preferences", missing={}).get("extensions", {}).get("settings", {})
    out = {}
    for eid in set(sec) | set(reg):
        e = sec.get(eid) or reg.get(eid)
        if not isinstance(e, dict) or e.get("location") in COMPONENT_LOCATIONS or not e.get("path"):
            continue
        if os.path.isdir(ext_root(pdir, e)):
            out[eid] = e
    return out


def ext_name(pdir, e):
    try:
        root = ext_root(pdir, e)
        man = e.get("manifest") or read_json(f"{root}/manifest.json")
        n = man.get("name", "")
        if n.startswith("__MSG_"):
            for loc in ("en", "en_US", man.get("default_locale", "en")):
                msgs = read_json(f"{root}/_locales/{loc}/messages.json", missing={})
                if msgs:
                    n = {k.lower(): v for k, v in msgs.items()}.get(n[6:-2].lower(), {}).get("message", n)
                    break
        return n or "?"
    except Exception:
        return "?"


def ext_label(pdir, e):
    s = ext_name(pdir, e)
    if e.get("disable_reasons"):
        s += " (off)"
    if e.get("location") in EXTERNAL_LOCATIONS and not (e.get("location") == 6 and e.get("from_webstore")):
        s += " [external: skipped]"
    return s


# ---------------------------------------------------------- building
def build_profile(src, d, staging, base_sp, signer, arc_key, dia_key, bookmarks, arc_dev_mode):
    """Clone one Arc profile into staging folder `d` and convert it for Dia. Never writes to `src`."""
    if os.path.lexists(d):
        die(f"staging target already exists: {d}")
    subprocess.run(["cp", "-cR", src.rstrip("/") + "/", d], check=True)  # APFS clone of the contents
    if os.path.islink(d) or not under(d, staging):
        die(f"refusing to modify {d}: it resolves outside the staging folder")
    # Links inside a profile would let writes reach Arc's folder: drop them.
    for root, dirs, files in os.walk(d):
        for n in dirs + files:
            p = os.path.join(root, n)
            if os.path.islink(p):
                os.unlink(p)
                warn(f"removed a symlink inside the copied profile: {os.path.relpath(p, d)}")
    for c in CACHE_DIRS:
        shutil.rmtree(f"{d}/{c}", ignore_errors=True)

    # secrets
    dbs = [f"{d}/{n}" for n in ENCRYPTED_DBS if os.path.exists(f"{d}/{n}")]
    ext_storage = f"{d}/Storage/ext"
    if os.path.isdir(ext_storage):
        for root, _, files in os.walk(ext_storage):
            if "Cookies" in files:
                dbs.append(os.path.join(root, "Cookies"))
    s_ok = s_bad = 0
    problems = []
    for db in dbs:
        o, b, pr = reencrypt_db(db, arc_key, dia_key)
        s_ok += o
        s_bad += b
        problems += [f"{os.path.relpath(db, d)}: {x}" for x in pr]

    bm = add_bookmarks(d, bookmarks)

    # extensions: Arc's own entries (from the copied files), re-signed for Dia
    sp = json.loads(json.dumps(base_sp))
    kept, skipped = [], []
    for eid, e in user_extensions(d).items():
        e = json.loads(json.dumps(e))
        loc = e.get("location")
        if loc == 6 and e.get("from_webstore"):
            e["location"] = 1  # web-store extension installed via external prefs: keep as a normal install
        elif loc in EXTERNAL_LOCATIONS or loc not in KEEP_LOCATIONS:
            skipped.append((ext_name(d, e), "installed by another app or policy; Dia would remove it"))
            continue
        p = e.get("path", "")
        if os.path.isabs(p) and under(p, src):  # absolute path into Arc's own profile -> make it relative
            rel = os.path.relpath(os.path.realpath(p), os.path.realpath(f"{src}/Extensions"))
            if not rel.startswith(".."):
                e["path"] = rel
        sp["extensions"]["settings"][eid] = e
        try:
            signer.sign_extension(sp, eid)
            kept.append(eid)
        except Unsupported as why:
            unsign_extension(sp, eid)
            skipped.append((ext_name(d, e), f"settings contain values this tool can't sign safely ({why})"))
    needs_dev = arc_dev_mode or any(sp["extensions"]["settings"][k].get("location") in (4, 8) for k in kept)
    if needs_dev:
        signer.sign_atomic(sp, "extensions.ui.developer_mode", True)
    write_json(f"{d}/Secure Preferences", sp)
    pr = read_json(f"{d}/Preferences", missing={})
    pr.get("extensions", {}).pop("settings", None)  # entries live (signed) in Secure Preferences
    write_json(f"{d}/Preferences", pr)
    return {"secrets": s_ok, "secret_failures": s_bad, "problems": problems, "bookmarks": bm,
            "extensions": len(kept), "skipped": skipped}


# --------------------------------------------------------------- main
def run(a):
    arc_root, dia_root = os.path.abspath(a.arc_dir), os.path.abspath(a.dia_dir)
    arc_ud, dia_ud = f"{arc_root}/User Data", f"{dia_root}/User Data"

    # ---- static preflight
    if sys.platform != "darwin":
        die("macOS only.")
    if not os.path.exists(f"{arc_ud}/Local State"):
        die(f"no Arc data found at {arc_ud}")
    if not os.path.exists(f"{dia_ud}/Local State") or not os.path.exists(f"{dia_ud}/Default/Secure Preferences"):
        die("Dia hasn't been set up yet. Open Dia once, sign in, SKIP any import offer, then quit Dia and run this again.")
    if os.path.realpath(arc_ud) == os.path.realpath(dia_ud) or under(dia_ud, arc_ud) or under(arc_ud, dia_ud):
        die("Arc and Dia data folders overlap; refusing.")
    av, dv = chromium_version(arc_ud), chromium_version(dia_ud)
    if av and dv:
        if av[0] > dv[0]:
            die(f"Arc runs Chromium {av[0]} but Dia runs {dv[0]}. Update Dia first (Dia > Check for Updates).")
    else:
        warn("couldn't read the Chromium versions of Arc/Dia; make sure Dia is at least as new as Arc.")

    # ---- quit browsers first so the plan reflects what will actually be copied
    if a.test_no_quit:
        warn("test mode: not quitting or checking browsers")
    elif not a.dry_run:
        for app in ("Arc", "Dia"):
            if app_running(app):
                say(f"Quitting {app}...")
                if not quit_app(app):
                    die(f"{app} is still running. Quit it (Cmd+Q), wait a few seconds, and run again.")
    else:
        for app in ("Arc", "Dia"):
            if app_running(app):
                warn(f"{app} is running; the real run will quit it first.")

    # ---- plan
    arc_ic = read_json(f"{arc_ud}/Local State").get("profile", {}).get("info_cache", {})
    profiles = arc_profiles(arc_ud)
    if not profiles:
        die("no Arc profiles found")
    dia_ls = read_json(f"{dia_ud}/Local State")
    dia_ic = dia_ls.get("profile", {}).get("info_cache", {})
    deleted = set(dia_ls.get("profiles", {}).get("profile_basenames_deleted", []))
    existing = sorted((x for x in os.listdir(dia_ud) if x == "Default" or profile_num(x) is not None),
                      key=lambda x: (x != "Default", profile_num(x) or 0))

    # Dia needs a Default profile; others keep Arc's folder names unless Dia has that name queued for deletion.
    dest, used, n = {}, set(), 1
    order = profiles if "Default" in profiles else profiles  # first profile becomes Default if Arc has none
    for i, p in enumerate(order):
        if i == 0 and "Default" not in profiles:
            name = "Default"
        elif p == "Default":
            name = "Default"
        else:
            name = p
            if name in deleted or name in used:
                while f"Profile {n}" in deleted or f"Profile {n}" in used or f"Profile {n}" in profiles:
                    n += 1
                name = f"Profile {n}"
        dest[p] = name
        used.add(name)

    say("\nArc -> Dia plan")
    say("================")
    labels = {}
    for p in profiles:
        labels[p] = arc_profile_label(arc_root, arc_ic, p)
        exts = user_extensions(f"{arc_ud}/{p}")
        names = sorted(ext_label(f"{arc_ud}/{p}", e) for e in exts.values())
        say(f"  {labels[p]:28} {p:10} -> Dia '{dest[p]}'   extensions: {', '.join(names) or 'none'}")
    action = "DELETED after a successful run" if a.no_backup else "moved to a backup folder"
    say(f"\n  These Dia profiles will be {action}:")
    for x in existing:
        say(f"    - {(dia_ic.get(x) or {}).get('name') or '?'} ({x})")
    if not existing:
        say("    (none)")
    say("  Arc itself is only read, never changed.")
    prior = dia_ls.get(STATE_KEY)
    if prior:
        say(f"\n  NOTE: this Dia was already migrated by arc2dia on {prior.get('migrated_at', '?')}.")
        say("  Running again REPLACES everything you've done in Dia since then (it goes to the backup).")
    say("\n  BEFORE YOU CONTINUE: Dia Sync must be OFF (Dia Settings > Sync). If it is on, Dia's servers")
    say("  push your old Dia profiles and extensions back on top of the migrated ones.")
    if a.dry_run:
        say("\nDry run: nothing changed.")
        return 0
    word = "replace" if prior else "migrate"
    if not a.yes and input(f"\nType '{word}' to continue: ").strip().lower() != word:
        die("cancelled; nothing changed.")

    # ---- validation (nothing has been changed yet)
    say("\nReading keychain keys (click 'Allow' on both macOS prompts)...")
    arc_key = storage_key(keychain_password("Arc Safe Storage", "Arc"))
    dia_key = storage_key(keychain_password("Dia Safe Storage", "Dia"))
    signer = Signer(dia_key)
    n_sig = self_check(signer, dia_ud, existing)
    say(f"  Signing scheme verified against {n_sig} of Dia's own signatures.")
    sample = 0
    for p in profiles:
        c = f"{arc_ud}/{p}/Cookies"
        if not os.path.exists(c):
            continue
        con = sqlite3.connect(f"file:{c}?mode=ro&immutable=1", uri=True)
        blobs = [r[0] for r in con.execute("select encrypted_value from cookies where substr(encrypted_value,1,3)=x'763130' limit 20")]
        con.close()
        if blobs:
            good = 0
            for b in blobs:
                try:
                    aes_dec(arc_key, b)
                    good += 1
                except Exception:
                    pass
            if not good:
                die("Arc's keychain key doesn't decrypt Arc's cookies; nothing was changed.")
            sample += good
            break
    if sample:
        say("  Arc's keychain key verified.")
    base_sp = read_json(f"{dia_ud}/Default/Secure Preferences")
    bset = base_sp.setdefault("extensions", {}).setdefault("settings", {})
    for eid in [e for e, v in bset.items() if (v or {}).get("location") not in COMPONENT_LOCATIONS]:
        unsign_extension(base_sp, eid)
    bookmarks = arc_sidebar_bookmarks(arc_root)

    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    staging = f"{dia_ud}/.arc2dia-staging-{stamp}"
    backup = f"{dia_root}-backup-{stamp}"
    k = 1
    while os.path.lexists(staging) or os.path.lexists(backup):
        k += 1
        staging = f"{dia_ud}/.arc2dia-staging-{stamp}-{k}"
        backup = f"{dia_root}-backup-{stamp}-{k}"
    os.makedirs(staging)
    report = []
    try:
        # ---- build everything in staging (Dia untouched)
        for p in profiles:
            src = os.path.realpath(f"{arc_ud}/{p}")
            if os.path.islink(f"{arc_ud}/{p}"):
                warn(f"{p} is a symlink; copying from its target {src} (read-only).")
            say(f"\nPreparing {labels[p]} ...")
            arc_sp = read_json(f"{src}/Secure Preferences", missing={})
            arc_dev = bool(arc_sp.get("extensions", {}).get("ui", {}).get("developer_mode"))
            r = build_profile(src, f"{staging}/{dest[p]}", staging, base_sp, signer, arc_key, dia_key,
                              bookmarks.get(p, []), arc_dev)
            report.append((labels[p], dest[p], r))

        # ---- swap into Dia (rolled back on any failure)
        for app in () if a.test_no_quit else ("Arc", "Dia"):
            if app_running(app):
                die(f"{app} was started again during the migration; nothing in Dia was changed.")
        os.makedirs(backup)
        shutil.copy2(f"{dia_ud}/Local State", f"{backup}/Local State")
        moved_out, moved_in, nm_copied = [], [], []
        try:
            for x in existing:
                os.rename(f"{dia_ud}/{x}", f"{backup}/{x}")
                moved_out.append((f"{dia_ud}/{x}", f"{backup}/{x}"))
            spc = f"{dia_root}/StorableProfileContainers.json"
            if os.path.exists(spc):
                os.rename(spc, f"{backup}/StorableProfileContainers.json")
                moved_out.append((spc, f"{backup}/StorableProfileContainers.json"))
            for p in profiles:
                target = f"{dia_ud}/{dest[p]}"
                if os.path.lexists(target):
                    die(f"{target} still exists after moving Dia's profiles aside")
                os.rename(f"{staging}/{dest[p]}", target)
                moved_in.append(target)

            # native messaging hosts (lets 1Password etc. talk to their desktop apps)
            nm_src, nm_dst = f"{arc_ud}/NativeMessagingHosts", f"{dia_ud}/NativeMessagingHosts"
            if os.path.isdir(nm_src):
                os.makedirs(nm_dst, exist_ok=True)
                for f in sorted(os.listdir(nm_src)):
                    if f.endswith(".json") and not os.path.lexists(f"{nm_dst}/{f}"):
                        shutil.copy2(f"{nm_src}/{f}", f"{nm_dst}/{f}")
                        nm_copied.append(f)

            # Local State
            ls = read_json(f"{dia_ud}/Local State")
            info = {}
            for p in profiles:
                e = dict(arc_ic.get(p) or {})
                e.update({"name": labels[p], "is_using_default_name": False, "is_ephemeral": False,
                          "force_signin_profile_locked": False})
                info[dest[p]] = e
            pr = ls.setdefault("profile", {})
            pr["info_cache"] = info
            pr["profiles_order"] = [dest[p] for p in profiles]
            pr["last_used"] = "Default"
            pr["last_active_profiles"] = ["Default"]
            nums = [profile_num(x) for x in info if profile_num(x) is not None]
            pr["profiles_created"] = max([pr.get("profiles_created", 0)] + [x + 1 for x in nums])
            ls.setdefault("profiles", {})["profile_basenames_deleted"] = []
            ls[STATE_KEY] = {"migrated_at": stamp, "backup": None if a.no_backup else backup}
            write_json(f"{dia_ud}/Local State", ls)
        except BaseException:
            say("\nSomething went wrong while switching Dia over; restoring Dia as it was...")
            for t in reversed(moved_in):
                shutil.rmtree(t, ignore_errors=True)
            for f in nm_copied:
                try:
                    os.remove(f"{dia_ud}/NativeMessagingHosts/{f}")
                except OSError:
                    pass
            for orig, bk in reversed(moved_out):
                if os.path.lexists(bk) and not os.path.lexists(orig):
                    os.rename(bk, orig)
            shutil.copy2(f"{backup}/Local State", f"{dia_ud}/Local State")
            if set(os.listdir(backup)) <= {"Local State"}:
                shutil.rmtree(backup, ignore_errors=True)  # nothing left in it after the restore
            say("Dia restored. Arc was not changed.")
            raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    if a.no_backup:
        shutil.rmtree(backup, ignore_errors=True)

    # ---- report
    say("\nDone.")
    say(f"  {'profile':28} {'folder':11} {'secrets':>8} {'failed':>6} {'bookmarks':>9} {'extensions':>10}")
    failures = 0
    for label, folder, r in report:
        say(f"  {label:28} {folder:11} {r['secrets']:8} {r['secret_failures']:6} {r['bookmarks']:9} {r['extensions']:10}")
        failures += r["secret_failures"]
    for label, _, r in report:
        for name, why in r["skipped"]:
            warn(f"{label}: extension '{name}' not migrated: {why}. Its data is still in the profile; "
                 "install it from the Chrome Web Store to use it.")
        for pr_ in r["problems"]:
            warn(f"{label}: {pr_}")
    if failures:
        warn(f"{failures} encrypted values (cookies/passwords) could not be moved; those sites may need a new login.")
    if nm_copied:
        say("\nDesktop-app connections copied from Arc (native-messaging manifests):")
        for f in nm_copied:
            try:
                prog = read_json(f"{dia_ud}/NativeMessagingHosts/{f}").get("path", "")
            except Fail:
                prog = ""
            note = "" if prog and os.path.exists(prog) else "  (its program isn't installed; harmless leftover)"
            say(f"  - {f}{note}")
    if not a.no_backup:
        say(f"\nDia's previous profiles are in: {backup}")
        say("To undo: quit Dia, delete the migrated profile folders in Dia's 'User Data', move the folders from")
        say("the backup back, and copy the backup's 'Local State' over Dia's.")
    say("\nOpen Dia and check a profile or two (unlock one wallet extension).")
    say("When happy, you can turn Dia Sync back on; it will upload this clean set.")
    return 2 if failures else 0


def main():
    ap = argparse.ArgumentParser(description="Copy all Arc profiles (with extensions + their data) into Dia.")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    ap.add_argument("--no-backup", action="store_true",
                    help="delete Dia's previous profiles after a successful run instead of keeping a backup")
    ap.add_argument("--arc-dir", default=f"{AS}/Arc", help=argparse.SUPPRESS)
    ap.add_argument("--dia-dir", default=f"{AS}/Dia", help=argparse.SUPPRESS)
    ap.add_argument("--test-no-quit", action="store_true", help=argparse.SUPPRESS)  # sandbox tests only
    a = ap.parse_args()
    try:
        sys.exit(run(a))
    except Fail as e:
        sys.exit(f"\nERROR: {e}")
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Dia was restored (or never changed). Arc was not changed.")


if __name__ == "__main__":
    main()
