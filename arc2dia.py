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
from contextlib import closing
from pathlib import Path
import argparse, base64, datetime, fcntl, hashlib, hmac, json, os, re, shutil, signal, sqlite3, subprocess, sys, time, uuid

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
    """Convert one staged database atomically. Never install a partially converted profile."""
    count = 0
    try:
        with closing(sqlite3.connect(path)) as con, con:
            tables = con.execute("select name from sqlite_master where type='table'").fetchall()
            for (name,) in tables:
                table = '"' + name.replace('"', '""') + '"'
                for column in con.execute(f'pragma table_info({table})').fetchall():
                    col = '"' + column[1].replace('"', '""') + '"'
                    where = f"typeof({col})='blob' and substr({col},1,3)=x'763130'"
                    # Some tables have no rowid. Only require one when there is data to convert.
                    if not con.execute(f'select 1 from {table} where {where} limit 1').fetchone():
                        continue
                    rows = con.execute(f'select rowid, {col} from {table} where {where}').fetchall()
                    for rid, value in rows:
                        try:
                            converted = aes_enc(dst_key, aes_dec(src_key, value))
                        except ValueError:
                            die(f"Arc could not decrypt a value in {path} ({name}.{column[1]}). "
                                "Check Arc Safe Storage and the source database. Dia was not changed.")
                        result = con.execute(f'update {table} set {col}=? where rowid=?', (converted, rid))
                        if result.rowcount != 1:
                            die(f"Could not update a unique row in {path}. Dia was not changed.")
                        count += 1
    except sqlite3.Error as e:
        die(f"Could not convert {path}: {e}. Dia was not changed.")
    return count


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


def arc_sidebar_bookmarks(arc_root):
    """{arc_profile_dir: [bookmark nodes]} from Arc favorites + pinned tabs. Best effort."""
    def obj(value):
        return value if isinstance(value, dict) else {}

    def array(value):
        return value if isinstance(value, list) else []

    def pairs(value):
        values = array(value)
        return zip(values[::2], values[1::2])

    def label(value):
        return value if isinstance(value, str) else ""

    def pid_of(profile):
        profile = obj(profile)
        custom = obj(obj(profile.get("custom")).get("_0"))
        return "Default" if "default" in profile else label(custom.get("directoryBasename"))

    def folder(name, kids):
        return {"type": "folder", "name": name, "children": kids, "date_added": chrome_time(),
                "date_modified": "0", "guid": str(uuid.uuid4())}

    def children(items, root_id, seen):
        active = {root_id} if isinstance(root_id, str) else set()

        def node(item_id, depth):
            if not isinstance(item_id, str) or item_id in active or depth > 50:
                return None
            item = items.get(item_id)
            if not item:
                return None
            data = obj(item.get("data"))
            title = label(item.get("title"))
            existing = seen.get(item_id)
            if "tab" in data:
                tab = obj(data["tab"])
                url = label(tab.get("savedURL"))
                if not url or existing:
                    return None
                result = {"type": "url", "name": title or label(tab.get("savedTitle")) or url, "url": url,
                          "date_added": chrome_time(), "guid": str(uuid.uuid4())}
                seen[item_id] = result
                return result
            if existing and existing["type"] != "folder":
                return None
            active.add(item_id)
            kids = [n for c in array(item.get("childrenIds")) if (n := node(c, depth + 1))]
            active.remove(item_id)
            if not kids:
                return None
            if existing:
                existing["children"].extend(kids)
                return None
            result = folder(title or "Folder", kids)
            seen[item_id] = result
            return result

        root = items.get(root_id, {}) if isinstance(root_id, str) else {}
        return [n for c in array(root.get("childrenIds")) if (n := node(c, 0))]

    d = obj(read_json(f"{arc_root}/StorableSidebar.json", missing={}))
    containers = []
    for cont in array(obj(d.get("sidebar")).get("containers")):
        if isinstance(cont, dict):
            items = {key: item for key, item in pairs(cont.get("items"))
                     if isinstance(key, str) and isinstance(item, dict)}
            containers.append((cont, items))

    out, seen_by_profile = {}, {}
    for cont, items in containers:
        for profile, root_id in pairs(cont.get("topAppsContainerIDs")):
            pid = pid_of(profile)
            if pid:
                kids = children(items, root_id, seen_by_profile.setdefault(pid, {}))
                if kids:
                    out.setdefault(pid, []).extend(kids)

    space_folders = {}
    for cont, items in containers:
        for space_id, space in pairs(cont.get("spaces")):
            if not isinstance(space_id, str) or not isinstance(space, dict):
                continue
            pid = pid_of(space.get("profile"))
            if not pid:
                continue
            modern = [value for key, value in pairs(space.get("newContainerIDs")) if key == {"pinned": {}}]
            legacy = [value for key, value in pairs(space.get("containerIDs")) if key == "pinned"]
            pinned = next((value for value in modern + legacy
                           if isinstance(value, str) and array(items.get(value, {}).get("childrenIds"))), None)
            kids = children(items, pinned, seen_by_profile.setdefault(pid, {}))
            if kids:
                key = (pid, space_id)
                if key not in space_folders:
                    space_folders[key] = folder(f"Arc: {label(space.get('title')) or 'Space'}", [])
                    out.setdefault(pid, []).append(space_folders[key])
                space_folders[key]["children"].extend(kids)
    return out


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
    def descendants(entries):
        for entry in entries:
            yield entry
            yield from descendants(entry.get("children", []))

    existing_ids = (str(n.get("id", "")) for n in descendants(b["roots"].values()))
    highest_id = max((int(i) for i in existing_ids if re.fullmatch(r"[0-9]+", i)), default=0)
    # Copy the imported nodes so they can be reused for another profile.
    def copy_with_id(node):
        nonlocal highest_id
        highest_id += 1
        result = dict(node, id=str(highest_id))
        if "children" in node:
            result["children"] = [copy_with_id(c) for c in node["children"]]
        return result

    bar = b["roots"]["bookmark_bar"].setdefault("children", [])
    bar[:0] = [copy_with_id(n) for n in nodes]
    write_json(f, b, indent=3)

    def count(n):
        return 1 if n["type"] == "url" else sum(count(c) for c in n.get("children", []))
    return sum(count(n) for n in nodes)


# --------------------------------------------------------- processes
def app_running(app):
    """Main app or any of its helper processes (network/storage services hold the databases)."""
    result = subprocess.run(["pgrep", "-f", rf"/{app}\.app/Contents/"], capture_output=True)
    if result.returncode not in (0, 1):
        die(f"Could not check whether {app} is running (pgrep exited {result.returncode}).")
    return result.returncode == 0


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
    s_ok = sum(reencrypt_db(db, arc_key, dia_key) for db in dbs)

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
    return {"secrets": s_ok, "bookmarks": bm,
            "extensions": len(kept), "skipped": skipped}


def switch_profiles(moves, backup):
    """Journal intent before each rename. A signal can arrive just after the syscall."""
    attempted = []
    handlers = {}
    rolling_back = False

    def interrupt(signum, frame):
        if not rolling_back:
            raise KeyboardInterrupt

    try:
        for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            handlers[sig] = signal.signal(sig, interrupt)
        for src, dst in moves:
            if os.path.lexists(dst):
                die(f"Refusing to overwrite {dst}")
            attempted.append((src, dst))
            os.rename(src, dst)
    except BaseException:
        rolling_back = True
        errors = []
        for src, dst in reversed(attempted):
            try:
                if not os.path.lexists(src):
                    os.rename(dst, src)
                elif os.path.lexists(dst):
                    errors.append(f"Both {src} and {dst} exist")
            except OSError as e:
                errors.append(str(e))
        if errors:
            die(f"Rollback incomplete. Keep Dia closed. Recover from {backup}. " + " / ".join(errors))
        os.rmdir(backup)
        say("Dia restored. Arc was not changed.")
        raise
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)


def display_name(value):
    # Keep browser-supplied text on one line in the assistant's confirmation protocol.
    return " ".join(str(value).splitlines())


# --------------------------------------------------------------- main
def overlaps(left, right):
    left, right = Path(left).resolve(), Path(right).resolve()
    return (left.samefile(right) or any(parent.samefile(left) for parent in right.parents)
            or any(parent.samefile(right) for parent in left.parents))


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
    # Compare filesystem identities, including ancestors on case-insensitive volumes.
    if overlaps(arc_ud, dia_ud):
        die("Arc and Dia data folders overlap; refusing.")
    if a.dry_run:
        return migrate(a, arc_root, dia_root, arc_ud, dia_ud)
    fd = os.open(dia_ud, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            die("Another migration is already using this Dia folder.")
        return migrate(a, arc_root, dia_root, arc_ud, dia_ud)
    finally:
        os.close(fd)


def migrate(a, arc_root, dia_root, arc_ud, dia_ud):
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

    av, dv = chromium_version(arc_ud), chromium_version(dia_ud)
    if not av or not dv:
        die("Could not verify Chromium versions. Open and quit both browsers, then try again.")
    if av > dv:
        die(f"Arc runs Chromium {'.'.join(map(str, av))} but Dia runs {'.'.join(map(str, dv))}. "
            "Update Dia first (Dia > Check for Updates).")

    # ---- plan
    arc_ic = read_json(f"{arc_ud}/Local State").get("profile", {}).get("info_cache", {})
    profiles = arc_profiles(arc_ud)
    if not profiles:
        die("no Arc profiles found")
    for p in profiles:
        source = f"{arc_ud}/{p}"
        if os.path.islink(source) and overlaps(source, dia_ud):
            die(f"Arc profile {p} overlaps Dia's data folder. Refusing to replace it.")
    dia_ls = read_json(f"{dia_ud}/Local State")
    dia_ic = dia_ls.get("profile", {}).get("info_cache", {})
    deleted = set(dia_ls.get("profiles", {}).get("profile_basenames_deleted", []))
    existing = sorted((x for x in os.listdir(dia_ud) if x == "Default" or profile_num(x) is not None),
                      key=lambda x: (x != "Default", profile_num(x) or 0))

    # Dia needs a Default profile; others keep Arc's folder names unless Dia has that name queued for deletion.
    dest, used, n = {}, set(), 1
    for i, p in enumerate(profiles):
        if i == 0:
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
        say(f"  {display_name(labels[p]):28} {p:10} -> Dia '{dest[p]}'   extensions: {', '.join(map(display_name, names)) or 'none'}")
    action = "DELETED after a successful run" if a.no_backup else "moved to a backup folder"
    say(f"\n  These Dia profiles will be {action}:")
    for x in existing:
        say(f"    - {display_name((dia_ic.get(x) or {}).get('name') or '?')} ({x})")
    if not existing:
        say("    (none)")
    say("  Arc itself is only read, never changed.")
    prior = dia_ls.get(STATE_KEY)
    if prior:
        say(f"\n  NOTE: this Dia was already migrated by arc2dia on {display_name(prior.get('migrated_at', '?'))}.")
        say("  Running again REPLACES everything you've done in Dia since then (it goes to the backup).")
    say("\n  BEFORE YOU CONTINUE: Dia Sync must be OFF (Dia Settings > Sync). If it is on, Dia's servers")
    say("  push your old Dia profiles and extensions back on top of the migrated ones.")
    if a.dry_run:
        say("\nDry run: nothing changed.")
        return 0
    word = "replace" if prior else "migrate"
    if getattr(a, "gui", False):
        say(f"ARC2DIA_CONFIRM {word}")
        answer = sys.stdin.readline()
    else:
        answer = word if a.yes else input(f"\nType '{word}' to continue: ")
    if answer.strip().lower() != word:
        die("cancelled; nothing changed.")

    def check_plan():
        if not a.test_no_quit:
            for app in ("Arc", "Dia"):
                if app_running(app):
                    die(f"{app} was started again. Close it and review a new migration plan.")
        if (read_json(f"{dia_ud}/Local State") != dia_ls or
                read_json(f"{arc_ud}/Local State").get("profile", {}).get("info_cache", {}) != arc_ic):
            die("The browser profiles changed. Review a new migration plan.")

    check_plan()
    # ---- validation (nothing has been changed yet)
    say("\nReading keychain keys (click 'Allow' on both macOS prompts)...")
    arc_key = storage_key(keychain_password("Arc Safe Storage", "Arc"))
    dia_key = storage_key(keychain_password("Dia Safe Storage", "Dia"))
    signer = Signer(dia_key)
    n_sig = self_check(signer, dia_ud, existing)
    say(f"  Signing scheme verified against {n_sig} of Dia's own signatures.")
    # Validate the Arc key on every encrypted value in staging, including password-only profiles.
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
    os.mkdir(staging, mode=0o700)
    report = []
    try:
        # ---- build everything in staging (Dia untouched)
        for p in profiles:
            src = os.path.realpath(f"{arc_ud}/{p}")
            if os.path.islink(f"{arc_ud}/{p}"):
                warn(f"{p} is a symlink; copying from its target {src} (read-only).")
            say(f"\nPreparing {display_name(labels[p])} ...")
            arc_sp = read_json(f"{src}/Secure Preferences", missing={})
            arc_dev = bool(arc_sp.get("extensions", {}).get("ui", {}).get("developer_mode"))
            r = build_profile(src, f"{staging}/{dest[p]}", staging, base_sp, signer, arc_key, dia_key,
                              bookmarks.get(p, []), arc_dev)
            report.append((labels[p], dest[p], r))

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
        write_json(f"{staging}/Local State", ls)
        if not any(r["secrets"] for _, _, r in report):
            say("No encrypted values found. Arc key verification was unnecessary.")

        # A manifest must be fully copied before it can become visible in Dia.
        nm_src, nm_dst = f"{arc_ud}/NativeMessagingHosts", f"{dia_ud}/NativeMessagingHosts"
        nm_stage = f"{staging}/NativeMessagingHosts"
        nm_copied = []
        if os.path.isdir(nm_src):
            if os.path.islink(nm_dst):
                die("Dia's NativeMessagingHosts is a symlink. Refusing to write through it.")
            os.mkdir(nm_stage)
            for f in sorted(os.listdir(nm_src)):
                if f.endswith(".json") and not os.path.lexists(f"{nm_dst}/{f}"):
                    shutil.copy2(f"{nm_src}/{f}", f"{nm_stage}/{f}")
                    nm_copied.append(f)

        check_plan()
        os.mkdir(backup, mode=0o700)
        moves = [(f"{dia_ud}/{x}", f"{backup}/{x}") for x in existing]
        spc = f"{dia_root}/StorableProfileContainers.json"
        if os.path.lexists(spc):
            moves.append((spc, f"{backup}/StorableProfileContainers.json"))
        moves.extend((f"{staging}/{x}", f"{dia_ud}/{x}") for x in dest.values())
        if nm_copied:
            if os.path.isdir(nm_dst):
                moves.extend((f"{nm_stage}/{f}", f"{nm_dst}/{f}") for f in nm_copied)
            else:
                moves.append((nm_stage, nm_dst))
        moves.extend([(f"{dia_ud}/Local State", f"{backup}/Local State"),
                      (f"{staging}/Local State", f"{dia_ud}/Local State")])
        switch_profiles(moves, backup)
    finally:
        shutil.rmtree(staging, ignore_errors=True)

    # ---- report
    say("\nMigration complete.")
    say(f"  {'profile':28} {'folder':11} {'secrets':>8} {'bookmarks':>9} {'extensions':>10}")
    for label, folder, r in report:
        say(f"  {display_name(label):28} {folder:11} {r['secrets']:8} {r['bookmarks']:9} {r['extensions']:10}")
    for label, _, r in report:
        for name, why in r["skipped"]:
            warn(f"{display_name(label)}: extension '{display_name(name)}' not migrated: {why}. Its data is still in the profile; "
                 "install it from the Chrome Web Store to use it.")
    if nm_copied:
        say("\nDesktop-app connections copied from Arc (native-messaging manifests):")
        for f in nm_copied:
            try:
                prog = read_json(f"{dia_ud}/NativeMessagingHosts/{f}").get("path", "")
            except (Fail, AttributeError):
                prog = ""
            note = "" if isinstance(prog, str) and prog and os.path.exists(prog) else "  (its program isn't installed; harmless leftover)"
            say(f"  - {display_name(f)}{note}")
    if not a.no_backup:
        say(f"\nDia's previous profiles are in: {backup}")
        say("To undo: quit Dia, delete the migrated profile folders in Dia's 'User Data', move the folders from")
        say("the backup back, and copy the backup's 'Local State' over Dia's.")
    say("\nOpen Dia and check a profile or two (unlock one wallet extension).")
    say("When happy, you can turn Dia Sync back on; it will upload this clean set.")
    if a.no_backup:
        try:
            shutil.rmtree(backup)
        except OSError as e:
            warn(f"Migration succeeded but backup cleanup failed at {backup}: {e}")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Copy all Arc profiles (with extensions + their data) into Dia.")
    ap.add_argument("--dry-run", action="store_true", help="show what would happen, change nothing")
    ap.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    ap.add_argument("--no-backup", action="store_true",
                    help="delete Dia's previous profiles after a successful run instead of keeping a backup")
    ap.add_argument("--gui", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--arc-dir", default=f"{AS}/Arc", help=argparse.SUPPRESS)
    ap.add_argument("--dia-dir", default=f"{AS}/Dia", help=argparse.SUPPRESS)
    ap.add_argument("--test-no-quit", action="store_true", help=argparse.SUPPRESS)  # sandbox tests only
    a = ap.parse_args()
    try:
        sys.exit(run(a))
    except (Fail, OSError, subprocess.CalledProcessError, EOFError) as e:
        sys.exit(f"\nERROR: {e}")
    except KeyboardInterrupt:
        sys.exit("\nInterrupted. Check the migration status above before opening Dia.")


if __name__ == "__main__":
    main()
