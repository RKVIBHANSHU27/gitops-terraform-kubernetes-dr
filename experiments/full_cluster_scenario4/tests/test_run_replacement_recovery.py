"""Check that credential prompts work with the recorded recovery steps."""

from pathlib import Path
import json
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run_replacement_recovery as recovery


class PassphraseTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("openssl"), "OpenSSL CLI required")
    def test_openssl_round_trip_with_piped_step_output(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            control = root / "recovery-control"
            control.mkdir(mode=0o700)
            source = root / "source"
            encrypted = root / "encrypted"
            restored = root / "restored"
            source.write_bytes(b"join-token-for-test\n")
            secret = "test-only-secret"

            def captured(*command):
                self.assertNotIn(secret, " ".join(map(str, command)))
                with subprocess.Popen(command, stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT, text=True) as child:
                    output = "".join(child.stdout)
                    self.assertEqual(child.wait(), 0, output)
                    self.assertNotIn(secret, output)

            with patch.object(recovery.sys, "stdin") as stdin, \
                    patch.object(recovery.getpass, "getpass", side_effect=[secret, secret, secret]):
                stdin.isatty.return_value = True
                with recovery.passphrase_file(control, "join-token", confirm=True) as password:
                    self.assertEqual(stat.S_IMODE(password.stat().st_mode), 0o600)
                    captured("openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-salt",
                             "-in", source, "-out", encrypted, "-pass", f"file:{password}")
                self.assertFalse(password.exists())
                with recovery.passphrase_file(control, "join-token") as password:
                    captured("openssl", "enc", "-d", "-aes-256-cbc", "-pbkdf2",
                             "-in", encrypted, "-out", restored, "-pass", f"file:{password}")
                self.assertFalse(password.exists())
            self.assertEqual(restored.read_bytes(), source.read_bytes())

    def test_passphrase_file_removed_when_step_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            control = Path(temp)
            with patch.object(recovery.sys, "stdin") as stdin, \
                    patch.object(recovery.getpass, "getpass", return_value="test-only-secret"):
                stdin.isatty.return_value = True
                with self.assertRaises(RuntimeError):
                    with recovery.passphrase_file(control, "registry-config") as password:
                        self.assertTrue(password.exists())
                        raise RuntimeError("recorded step failed")
                self.assertFalse(password.exists())

    def test_server_install_uses_protected_file_without_secret_argument(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            control = root / "recovery-control"
            control.mkdir(mode=0o700)
            evidence = root / "evidence"
            evidence.mkdir()
            names = []
            secret = "test-only-secret"

            def record(_evidence, name, *command):
                names.append(name)
                self.assertNotIn(secret, " ".join(map(str, command)))
                if name == "encrypt-new-token":
                    self.assertEqual(command[-2], "-pass")
                    password = Path(command[-1].removeprefix("file:"))
                    self.assertEqual(password.read_text(), secret + "\n")
                    (control / "join-token.enc").write_bytes(b"encrypted-test-token")

            with patch.object(recovery.sys, "stdin") as stdin, \
                    patch.object(recovery.getpass, "getpass", side_effect=[secret, secret]), \
                    patch.object(recovery, "step", side_effect=record):
                stdin.isatty.return_value = True
                recovery.server_install("baseline-full-cluster-1m-pilot-08-attempt03",
                                        evidence, control)
            self.assertEqual(names, ["k3s-server", "encrypt-new-token",
                                     "secure-new-token", "publish-new-token"])
            self.assertFalse((control / ".join-token-passphrase").exists())

    def test_worker_and_gitops_recovery_remove_passphrase_files(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            control = root / "recovery-control"
            control.mkdir(mode=0o700)
            evidence = root / "evidence"
            evidence.mkdir()
            trial = "gitops-full-cluster-1m-pilot-10"
            secret = "test-only-secret"
            names = []

            def download(_evidence, _name, key, destination):
                if key.endswith("backup-metadata.json"):
                    destination.write_text(json.dumps({
                        "sqlite_integrity_verified": True,
                        "s3_download_verified": True,
                        "s3_version_id": "test-version",
                        "backup_uri": f"s3://{recovery.BUCKET}/backups/{trial}/records-backup.sqlite3",
                        "backup_sha256": "a" * 64,
                    }))
                else:
                    destination.write_bytes(b"encrypted-test-data")

            def record(_evidence, name, *command):
                names.append(name)
                self.assertNotIn(secret, " ".join(map(str, command)))
                if name in ("decrypt-new-token", "decrypt-registry-config"):
                    self.assertEqual(command[-2], "-pass")
                    password = Path(command[-1].removeprefix("file:"))
                    self.assertEqual(password.read_text(), secret + "\n")
                if name == "decrypt-registry-config":
                    (control / "dockerconfig.json").write_text('{"auths":{"example":{}}}')
                if name == "repo-access":
                    self.assertEqual((control / "repo-token").read_text(), "test-repo-token")

            with patch.object(recovery.sys, "stdin") as stdin, \
                    patch.object(recovery.getpass, "getpass",
                                 side_effect=[secret, secret, "test-repo-token"]), \
                    patch.object(recovery, "step", side_effect=record), \
                    patch.object(recovery, "download", side_effect=download), \
                    patch.object(recovery.subprocess, "run") as cleanup:
                stdin.isatty.return_value = True
                recovery.worker_install(trial, evidence, control, "172.31.44.146")
                recovery.server_recover(trial, evidence, control)
            self.assertIn("decrypt-new-token", names)
            self.assertIn("decrypt-registry-config", names)
            self.assertIn("repo-access", names)
            self.assertIn("restore-application", names)
            self.assertLess(names.index("nodes-ready"),
                            names.index("install-node-exporter"))
            self.assertLess(names.index("install-node-exporter"),
                            names.index("node-exporter-ready"))
            self.assertLess(names.index("node-exporter-ready"),
                            names.index("restore-application"))
            self.assertFalse((control / ".join-token-passphrase").exists())
            self.assertFalse((control / ".registry-config-passphrase").exists())
            self.assertFalse((control / "repo-token").exists())
            self.assertFalse((control / "dockerconfig.json").exists())
            cleanup.assert_called_once()

    def test_worker_wait_requires_named_node(self):
        calls = []

        def fake_run(command, **kwargs):
            calls.append(command)
            return subprocess.CompletedProcess(command, 1 if len(calls) == 1 else 0)

        with patch.object(recovery.subprocess, "run", side_effect=fake_run), \
                patch.object(recovery.time, "sleep"):
            recovery.wait_for_worker()
        self.assertEqual(calls[0][-1], "node/k3s-worker-1")
        self.assertEqual(calls[-1][-2], "node/k3s-worker-1")

    def test_server_finish_downloads_old_evidence_then_finalizes(self):
        with tempfile.TemporaryDirectory() as temp:
            evidence = Path(temp)
            with patch.object(recovery, "step") as step, \
                    patch.object(recovery.subprocess, "run") as run:
                recovery.finish_server("baseline-full-cluster-1m-pilot-08-attempt03", evidence)
            self.assertEqual(step.call_args.args[1], "fetch-old-server-evidence")
            self.assertIn("server-evidence/", step.call_args.args[5])
            self.assertIn("server", run.call_args.args[0])

    def test_all_phase_runs_server_steps_in_order(self):
        events = []
        trial = "baseline-full-cluster-1m-pilot-08-attempt03"
        with tempfile.TemporaryDirectory() as temp, \
                patch.object(recovery.sys, "argv", ["recovery", "--trial-id", trial,
                                                       "--role", "server", "--phase", "all", "--execute"]), \
                patch.object(recovery.Path, "home", return_value=Path(temp)), \
                patch.object(recovery.os, "geteuid", return_value=1000, create=True), \
                patch.object(recovery, "require_clean_node"), \
                patch.object(recovery, "server_install", side_effect=lambda *a: events.append("install")), \
                patch.object(recovery, "wait_for_worker", side_effect=lambda: events.append("worker")), \
                patch.object(recovery, "server_recover", side_effect=lambda *a: events.append("recover")), \
                patch.object(recovery, "finish_server", side_effect=lambda *a: events.append("finish")):
            self.assertEqual(recovery.main(), 0)
        self.assertEqual(events, ["install", "worker", "recover", "finish"])


if __name__ == "__main__":
    unittest.main()
