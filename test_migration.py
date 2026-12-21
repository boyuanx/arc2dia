"""Integration checks using disposable profiles and synthetic Keychain values."""
import io
import os
import signal
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import arc2dia as m


class MigrationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.arc = self.root / "Arc" / "User Data"
        self.dia = self.root / "Dia" / "User Data"
        self.args = SimpleNamespace(arc_dir=str(self.arc.parent), dia_dir=str(self.dia.parent),
                                    test_no_quit=True, dry_run=False, yes=True, no_backup=False, gui=False)
        self.log = io.StringIO()
        for context in (redirect_stdout(self.log), patch.object(m, "machine_uuid", return_value="fixture"),
                        patch.object(m, "keychain_password", side_effect=lambda service, account: account)):
            context.__enter__()
            self.addCleanup(context.__exit__, None, None, None)
        for ud in (self.arc, self.dia):
            p = ud / "Default"
            p.mkdir(parents=True)
            (p / "marker").write_text(ud.parent.name)
            (ud / "Last Version").write_text("159.0.1.2")
            m.write_json(ud / "Local State", {"profile": {"info_cache": {"Default": {"name": ud.parent.name}}}})
            sp = {"extensions": {"settings": {"component": {"location": 5}}}}
            m.Signer(m.storage_key(ud.parent.name)).sign_extension(sp, "component")
            m.write_json(p / "Secure Preferences", sp)
        (self.dia.parent / "StorableProfileContainers.json").write_text("{}")
        hosts = self.arc / "NativeMessagingHosts"
        hosts.mkdir()
        (hosts / "one.json").write_text("{}")
        self.old_state = (self.dia / "Local State").read_bytes()

    def assert_original(self):
        self.assertEqual((self.dia / "Default/marker").read_text(), "Dia")
        self.assertEqual((self.dia / "Local State").read_bytes(), self.old_state)
        self.assertEqual((self.dia.parent / "StorableProfileContainers.json").read_text(), "{}")
        self.assertFalse((self.dia / "NativeMessagingHosts/one.json").exists())
        self.assertFalse(list(self.dia.glob(".arc2dia-staging-*")))
        self.assertEqual((self.arc / "Default/marker").read_text(), "Arc")

    def passwords(self, key):
        with closing(sqlite3.connect(self.arc / "Default/Login Data")) as db, db:
            db.execute("CREATE TABLE logins (password_value BLOB)")
            db.execute("INSERT INTO logins VALUES (?)", (m.aes_enc(m.storage_key(key), b"fixture"),))

    def test_password_only_profile(self):
        self.passwords("Arc")
        self.assertEqual(m.run(self.args), 0)
        for ud in (self.dia, self.arc):
            with closing(sqlite3.connect(ud / "Default/Login Data")) as db:
                value, = db.execute("SELECT password_value FROM logins").fetchone()
                self.assertEqual(m.aes_dec(m.storage_key(ud.parent.name), value), b"fixture")
        backup, = self.root.glob("Dia-backup-*")
        self.assertEqual((backup / "Default/marker").read_text(), "Dia")
        self.assertEqual((backup / "Local State").read_bytes(), self.old_state)
        self.assertTrue((self.dia / "NativeMessagingHosts/one.json").exists())

    def test_wrong_key_without_cookies(self):
        self.passwords("wrong")
        with self.assertRaisesRegex(m.Fail, "decrypt"):
            m.run(self.args)
        self.assert_original()

    def test_corrupt_db_no_backup(self):
        self.args.no_backup = True
        (self.arc / "Default/Login Data").write_bytes(b"corrupt" * 200)
        with self.assertRaisesRegex(m.Fail, "convert"):
            m.run(self.args)
        self.assert_original()

    def test_no_backup_after_success(self):
        self.args.no_backup = True
        self.assertEqual(m.run(self.args), 0)
        self.assertFalse(list(self.root.glob("Dia-backup-*")))
        self.assertEqual((self.dia / "Default/marker").read_text(), "Arc")

    def test_interrupt_each_rename(self):
        rename = os.rename
        for index in range(1, 7):
            with self.subTest(index=index):
                calls = []
                def interrupt(src, dst):
                    rename(src, dst)
                    calls.append(src)
                    if len(calls) == index:
                        raise KeyboardInterrupt()
                with patch.object(os, "rename", interrupt), self.assertRaises(KeyboardInterrupt):
                    m.run(self.args)
                self.assert_original()
                self.assertFalse(list(self.root.glob("Dia-backup-*")))

    def test_termination_during_swap(self):
        rename = os.rename
        previous = signal.getsignal(signal.SIGTERM)
        def terminate(src, dst):
            rename(src, dst)
            if ".arc2dia-staging-" in src and dst.endswith("/Default"):
                self.assertNotEqual(signal.getsignal(signal.SIGTERM), signal.SIG_DFL)
                signal.raise_signal(signal.SIGTERM)
        with patch.object(os, "rename", terminate), self.assertRaises(KeyboardInterrupt):
            m.run(self.args)
        self.assertEqual(signal.getsignal(signal.SIGTERM), previous)
        self.assert_original()

    def test_rollback_failure_reports_backup(self):
        rename = os.rename
        def fail(src, dst):
            if dst.endswith("/Default") and "Dia-backup-" not in dst:
                raise OSError("rename failed")
            rename(src, dst)
        with patch.object(os, "rename", fail), self.assertRaisesRegex(m.Fail, "Rollback incomplete.*Dia-backup"):
            m.run(self.args)
        self.assertNotIn("Dia restored", self.log.getvalue())
        backup, = self.root.glob("Dia-backup-*")
        self.assertEqual((backup / "Default/marker").read_text(), "Dia")

    def test_partial_manifest(self):
        def partial(src, dst):
            Path(dst).write_text("{")
            raise OSError("disk full")
        with patch.object(m.shutil, "copy2", partial), self.assertRaisesRegex(OSError, "disk full"):
            m.run(self.args)
        self.assert_original()

    def test_gui_cancellation_before_keychain(self):
        self.args.gui = True
        with patch("sys.stdin", io.StringIO("\n")), self.assertRaisesRegex(m.Fail, "cancelled"):
            m.run(self.args)
        self.assertIn("\nARC2DIA_CONFIRM migrate\n", self.log.getvalue())
        m.keychain_password.assert_not_called()
        self.assert_original()

    def test_gui_replace_and_changed_plan(self):
        self.args.gui = True
        state = self.dia / "Local State"
        data = m.read_json(state)
        data[m.STATE_KEY] = {"migrated_at": "earlier"}
        m.write_json(state, data)
        def change():
            data["profile"]["info_cache"]["Default"]["name"] = "Changed"
            m.write_json(state, data)
            return "replace\n"
        with patch("sys.stdin.readline", side_effect=change), self.assertRaisesRegex(m.Fail, "profiles changed"):
            m.run(self.args)
        self.assertIn("\nARC2DIA_CONFIRM replace\n", self.log.getvalue())
        m.keychain_password.assert_not_called()

    def test_version_patch(self):
        (self.arc / "Last Version").write_text("159.0.1.3")
        with self.assertRaisesRegex(m.Fail, "Update Dia"):
            m.run(self.args)
        self.assert_original()

    def test_alias(self):
        alias = self.root / "arc"
        if not alias.exists():
            alias.symlink_to(self.arc.parent)
        self.args.dia_dir = str(alias)
        with self.assertRaisesRegex(m.Fail, "overlap"):
            m.run(self.args)
        self.assert_original()

    def test_process_check_errors(self):
        with patch.object(m.subprocess, "run", return_value=SimpleNamespace(returncode=2)):
            with self.assertRaisesRegex(m.Fail, "pgrep"):
                m.app_running("Dia")
