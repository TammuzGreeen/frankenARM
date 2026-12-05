"""Protected cleanup: container client + TrueNAS snapshot/hold script + UARM helper v2.

Everything runs on disposable files under the ignored state/ directory. ZFS is a
STUB (tests/zfs_stub below); real-ZFS behaviour is NOT demonstrated here.
"""
import hashlib
import importlib.util
import json
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


client = load("pc_client", "truenas/uarm_cleanup_client.py")
helper = load("pc_helper", "scripts/uarm-released-cleanup.py")
hold = load("pc_hold", "scripts/uarm-snapshot-hold.py")

ZFS_STUB = textwrap.dedent('''\
    #!/usr/bin/env python3
    import json, os, shutil, sys
    base = os.environ["ZFS_STUB_DIR"]
    state_path = os.path.join(base, "zfs-state.json")
    control = json.load(open(os.path.join(base, "control.json")))
    state = json.load(open(state_path)) if os.path.exists(state_path) else {"snaps": {}}
    mount, dataset = control["mount"], control["dataset"]
    args = sys.argv[1:]
    def save():
        json.dump(state, open(state_path, "w"))
    if args[0] == "list":
        print(f"{dataset}\\t{mount}")
    elif args[0] == "snapshot":
        full = args[1]
        if control.get("fail_snapshot"):
            sys.exit("cannot create snapshot")
        name = full.split("@")[1]
        target = os.path.join(mount, ".zfs", "snapshot", name)
        shutil.copytree(mount, target, ignore=shutil.ignore_patterns(".zfs"))
        if control.get("empty_snapshot"):
            shutil.rmtree(target); os.makedirs(target)
        if control.get("corrupt_snapshot"):
            for dp, _d, files in os.walk(target):
                for f in files:
                    with open(os.path.join(dp, f), "r+b") as s:
                        s.seek(0); s.write(b"X")
        state["snaps"][full] = {"holds": [], "guid": str(10**15 + len(state["snaps"]))}
        save()
    elif args[0] == "hold":
        if control.get("fail_hold"):
            sys.exit("hold failed")
        tag = control.get("hold_tag", args[1])
        state["snaps"][args[2]]["holds"].append(tag); save()
    elif args[0] == "holds":
        for tag in state["snaps"][args[2]]["holds"]:
            print(f"{args[2]}\\t{tag}\\tFri Dec  5 15:00 2026")
    elif args[0] == "get":
        print(state["snaps"][args[-1]]["guid"])
    else:
        sys.exit("unsupported in stub: " + args[0])
''')

T0 = 1767225600  # ledger confirmed_at 2026-01-01T00:00:00Z
PAYLOAD = b"disposable UARM released-file fixture\n"
REL = "tv/2026-12-01/Show/Show - S01E01.mkv"


class Harness(unittest.TestCase):
    def setUp(self):
        state = ROOT / "state"
        state.mkdir(exist_ok=True)
        self.tmp = tempfile.TemporaryDirectory(prefix="protected-cleanup-", dir=state)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        ancestors = {(p.stat().st_dev, p.stat().st_ino) for p in self.root.parents}
        original = helper.trusted

        def fixture_trusted(info, directory=False):
            if directory and (info.st_dev, info.st_ino) in ancestors:
                return
            return original(info, directory)

        patcher = mock.patch.object(helper, "trusted", side_effect=fixture_trusted)
        patcher.start()
        self.addCleanup(patcher.stop)
        # UARM source tree (helper root)
        self.released = self.root / "released"
        self.source = self.released / REL
        for d in (self.released, *reversed(self.source.parents[:len(Path(REL).parts) - 1])):
            d.mkdir(mode=0o700, exist_ok=True)
        self.source.write_bytes(PAYLOAD)
        self.source.chmod(0o600)
        os.utime(self.source, ns=(1_700_000_000_000_000_000,) * 2)
        # NAS dataset mount with the pulled copy
        self.mount = self.root / "nas-xeno"
        self.dest = self.mount / "tv" / "2026-12-01" / "Show" / "Show - S01E01.mkv"
        self.dest.parent.mkdir(parents=True)
        self.dest.write_bytes(PAYLOAD)
        # stub zfs
        self.stub_dir = self.root / "stub"
        self.stub_dir.mkdir()
        (self.stub_dir / "zfs").write_text(ZFS_STUB)
        (self.stub_dir / "zfs").chmod(0o755)
        self.set_control()
        os.environ["ZFS_STUB_DIR"] = str(self.stub_dir)
        self.addCleanup(os.environ.pop, "ZFS_STUB_DIR", None)
        # keys / spool / used
        self.key_file = self.root / "proof.key"
        self.key_file.write_bytes(b"k" * 48)
        self.key_file.chmod(0o600)
        self.used = self.root / "used"
        self.used.mkdir(mode=0o700)
        self.spool = self.root / "spool"
        self.config = {"spool": str(self.spool), "key_file": str(self.key_file),
                       "zfs": str(self.stub_dir / "zfs"), "client_uid": os.getuid(),
                       "client_gid": os.getgid(),
                       "categories": {"tv": str(self.mount / "tv")}}
        # ledger
        self.db = str(self.root / "transfers.sqlite")
        self.digest = hashlib.sha256(PAYLOAD).hexdigest()
        info = self.source.stat()
        with sqlite3.connect(self.db) as db:
            db.execute("""CREATE TABLE transferred (category TEXT, relative_path TEXT,
                source_size INTEGER, source_mtime_ns INTEGER, target_path TEXT,
                checksum TEXT, confirmed_at TEXT, PRIMARY KEY(category, relative_path))""")
            db.execute("""CREATE TABLE uarm_cleanup_client_history (category TEXT,
                relative_path TEXT, status TEXT, completed_at TEXT,
                PRIMARY KEY(category, relative_path))""")
            db.execute("INSERT INTO transferred VALUES (?,?,?,?,?,?,?)",
                       ("tv", REL, info.st_size, info.st_mtime_ns, str(self.dest),
                        self.digest, "2026-01-01T00:00:00+00:00"))
        self.ssh_calls = []
        self.args = SimpleNamespace(
            db=self.db, host="media-cleaner@uarm", port=22, key="key", known_hosts="kh",
            ssh_bin="ssh", ssh_timeout=60, spool=str(self.spool), enable_delete=True,
            dry_run=False,
            layout={"tv": {"snap_root": str(self.mount), "subdir": "tv"}})
        self.now = T0 + 7200
        patcher = mock.patch.object(client, "ssh_delete", side_effect=self.fake_ssh)
        patcher.start()
        self.addCleanup(patcher.stop)

    # -- plumbing --------------------------------------------------------
    def set_control(self, **extra):
        control = {"mount": str(self.mount), "dataset": "niffler/multimedia/jellyfin-xeno"}
        control.update(extra)
        (self.stub_dir / "control.json").write_text(json.dumps(control))

    def fake_ssh(self, args, relative, size, mtime_ns, sha256, confirmation):
        """Run the REAL helper v2 against the fixture tree, as the SSH endpoint would."""
        self.ssh_calls.append(confirmation)
        try:
            request, proof = helper.request_v2_from(json.dumps({
                "v": 2, "relative_path": relative, "size": size, "mtime_ns": mtime_ns,
                "sha256": sha256, "proof": confirmation}))
            outcome = helper.delete_v2(request, proof, root=str(self.released),
                                       key_path=str(self.key_file),
                                       used_dir=str(self.used), now=self.now)
            return 0, {"v": 2, "status": outcome}
        except helper.Refused as error:
            return 1, {"v": 2, "status": "refused", "reason": str(error)}
        except (ValueError, OSError) as error:
            return 1, {"v": 2, "status": "error", "error": error.__class__.__name__}

    def client_run(self):
        out = []
        with mock.patch("builtins.print", side_effect=lambda *a, **k: out.append(" ".join(map(str, a)))):
            client.run(self.args, now=self.now)
        return "\n".join(out)

    def host_run(self):
        hold.run(self.config, now=self.now)

    def cycle(self):
        """One container pass followed by one host-script pass; returns container output."""
        self.now += 1
        out = self.client_run()
        self.now += 1
        self.host_run()
        return out

    def drive(self, rounds=8):
        outputs = []
        for _ in range(rounds):
            outputs.append(self.cycle())
            if self.history():
                break
        return "\n".join(outputs)

    def history(self):
        with sqlite3.connect(self.db) as db:
            return db.execute("SELECT status FROM uarm_cleanup_client_history").fetchall()

    def stub_state(self):
        return json.loads((self.stub_dir / "zfs-state.json").read_text())

    def assert_all_retained(self):
        self.assertEqual(self.source.read_bytes(), PAYLOAD)
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)
        self.assertEqual(self.history(), [])

    def proof_for(self, directory):
        files = [p for p in (self.spool / directory).iterdir() if not p.name.startswith(".")]
        self.assertEqual(len(files), 1)
        return json.loads(files[0].read_text())


class ProtectedCleanupTests(Harness):
    def test_full_flow_deletes_source_only_after_held_verified_snapshot(self):
        self.drive()
        self.assertEqual(self.history(), [("deleted",)])
        self.assertFalse(self.source.exists())
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)
        state = self.stub_state()["snaps"]
        self.assertEqual(len(state), 1)
        snap = next(iter(state))
        self.assertEqual(state[snap]["holds"], ["uarm-cleanup"], "hold must persist")
        self.assertIn("@uarm-cleanup-", snap)
        snap_name = snap.split("@")[1]
        self.assertEqual((self.mount / ".zfs/snapshot" / snap_name / "tv/2026-12-01/Show"
                          / "Show - S01E01.mkv").read_bytes(), PAYLOAD)
        self.assertEqual(len(self.ssh_calls), 1)
        # Re-running changes nothing and sends nothing more.
        self.cycle()
        self.assertEqual(len(self.ssh_calls), 1)
        self.assertEqual(len(self.stub_state()["snaps"]), 1)

    def test_flag_off_has_no_side_effects(self):
        self.args.enable_delete, self.args.dry_run = False, True
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        self.assertFalse(self.spool.exists() and any(self.spool.rglob("*.json")))
        self.assertFalse((self.stub_dir / "zfs-state.json").exists())
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def test_two_hour_delay_not_reached_then_reached(self):
        self.now = T0 + 7198        # cycle() advances one second first
        self.cycle()
        self.assertFalse(self.spool.exists() and any(self.spool.rglob("*.json")))
        self.assertFalse((self.stub_dir / "zfs-state.json").exists())
        self.assert_all_retained()
        self.now = T0 + 7199
        self.cycle()
        self.assertEqual(len(list((self.spool / "requests").glob("*.json"))), 1)
        self.assert_all_retained()

    def test_missing_hold_retains_source(self):
        self.set_control(hold_tag="some-other-tag")  # hold applied under a wrong tag
        self.drive(6)
        self.assertEqual(self.ssh_calls, [])
        self.assertEqual(self.proof_for("proofs")["kind"], "rejected")
        self.assert_all_retained()

    def test_hold_creation_failure_retains_source(self):
        self.set_control(fail_hold=True)
        self.drive(4)
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def snapshot_count(self):
        path = self.stub_dir / "zfs-state.json"
        return len(json.loads(path.read_text())["snaps"]) if path.exists() else 0

    def test_unreadable_file_in_snapshot_leaves_exactly_one_snapshot(self):
        self.set_control(empty_snapshot=True)      # e.g. .zfs automount not reachable
        for _ in range(6):
            self.cycle()
        self.assertEqual(self.snapshot_count(), 1, "no new snapshot per cron run")
        self.assertEqual(self.proof_for("proofs")["reason"], "snapshot_file_unreadable")
        self.assertIn("snapshot", self.proof_for("proofs"))
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def test_failed_hold_leaves_exactly_one_snapshot(self):
        self.set_control(fail_hold=True)
        for _ in range(6):
            self.cycle()
        self.assertEqual(self.snapshot_count(), 1)
        self.assertEqual(self.proof_for("proofs")["reason"], "snapshot_hold_failed")
        self.assert_all_retained()

    def test_wrong_hold_tag_leaves_exactly_one_snapshot(self):
        self.set_control(hold_tag="some-other-tag")
        for _ in range(6):
            self.cycle()
        self.assertEqual(self.snapshot_count(), 1)
        self.assert_all_retained()

    def test_failed_snapshot_creates_nothing_and_may_retry(self):
        self.set_control(fail_snapshot=True)
        for _ in range(3):
            self.cycle()
        self.assertEqual(self.snapshot_count(), 0)
        self.set_control()
        self.drive()
        self.assertEqual(self.history(), [("deleted",)])

    def test_operator_retry_after_rejection_needs_request_removal(self):
        self.set_control(empty_snapshot=True)
        for _ in range(3):
            self.cycle()
        rid = self.proof_for("proofs")["request_id"]
        self.set_control()
        for _ in range(3):
            self.cycle()
        self.assertEqual(self.snapshot_count(), 1, "still terminal until an operator acts")
        (self.spool / "requests" / f"{rid}.json").unlink()
        (self.spool / "proofs" / f"{rid}.json").unlink()
        self.drive()
        self.assertEqual(self.history(), [("deleted",)])
        self.assertEqual(self.snapshot_count(), 2)

    def test_hold_lost_before_confirmation_retains_source(self):
        self.cycle()                        # request -> held proof
        self.assertTrue(list((self.spool / "proofs").glob("*.json")))
        state = self.stub_state()
        for snap in state["snaps"].values():
            snap["holds"] = []                 # someone released the hold
        (self.stub_dir / "zfs-state.json").write_text(json.dumps(state))
        self.drive(5)
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def test_snapshot_replaced_before_confirmation_retains_source(self):
        self.cycle()
        state = self.stub_state()
        for snap in state["snaps"].values():
            snap["guid"] = "999"
        (self.stub_dir / "zfs-state.json").write_text(json.dumps(state))
        self.drive(5)
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def test_hash_mismatch_inside_snapshot_is_rejected_by_host_script(self):
        self.set_control(corrupt_snapshot=True)
        out = self.drive(5)
        self.assertEqual(self.ssh_calls, [])
        self.assertEqual(self.proof_for("proofs")["reason"], "snapshot_hash_mismatch")
        self.assertIn("host script rejected", out)
        self.assert_all_retained()

    def test_hash_mismatch_inside_snapshot_is_caught_by_container_independently(self):
        self.cycle()   # request, then held proof
        proof = self.proof_for("proofs")
        victim = (self.mount / ".zfs/snapshot" / proof["snap_name"] / "tv/2026-12-01/Show"
                  / "Show - S01E01.mkv")
        victim.write_bytes(b"Y" * len(PAYLOAD))
        # the container's read-only view disagrees with the ledger: nothing is sent
        self.now += 1
        err = []
        with mock.patch("sys.stderr.write", side_effect=err.append), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: err.append(" ".join(map(str, a)))):
            client.run(self.args, now=self.now)
        self.assertIn("file inside the held snapshot does not match", "".join(err))
        self.assertEqual(self.ssh_calls, [])
        self.assert_all_retained()

    def test_source_hash_mismatch_makes_helper_refuse(self):
        # Confirmation is produced, then the UARM source changes (same size).
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        self.assertTrue(list((self.spool / "confirmations").glob("*.json")))
        mtime = self.source.stat().st_mtime_ns
        self.source.write_bytes(b"Z" * len(PAYLOAD))
        os.utime(self.source, ns=(mtime, mtime))
        self.cycle()
        self.assertEqual(len(self.ssh_calls), 1)
        self.assertEqual(self.source.read_bytes(), b"Z" * len(PAYLOAD))
        self.assertFalse((self.released / ".cleanup-pending").exists())
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)
        self.assertEqual(self.history(), [])

    def test_interrupted_delete_retains_bytes_and_blocks_retry(self):
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        real_unlink = os.unlink

        def interrupted(path, *a, **k):
            if path == "media":
                raise OSError("simulated crash during unlink")
            return real_unlink(path, *a, **k)

        with mock.patch.object(helper.os, "unlink", side_effect=interrupted):
            self.cycle()
        self.assertEqual(self.history(), [])
        retained = self.released / ".cleanup-pending" / "media"
        self.assertEqual(retained.read_bytes(), PAYLOAD, "bytes survive interruption")
        self.assertEqual(self.dest.read_bytes(), PAYLOAD)
        self.assertEqual(self.stub_state()["snaps"][next(iter(self.stub_state()["snaps"]))]["holds"],
                         ["uarm-cleanup"])
        calls = len(self.ssh_calls)
        self.drive(6)   # fresh confirmations are refused: pending needs local recovery
        self.assertEqual(self.history(), [])
        self.assertEqual(retained.read_bytes(), PAYLOAD)
        self.assertGreaterEqual(len(self.ssh_calls), calls)

    def test_replayed_confirmation_is_refused(self):
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        confirmation = self.proof_for("confirmations")
        self.cycle()                               # real deletion consumes the nonce
        self.assertFalse(self.source.exists())
        self.source.write_bytes(PAYLOAD)           # same file re-published at the same path
        self.source.chmod(0o600)
        info = self.source.stat()
        request = helper.request_from(json.dumps({
            "v": 1, "relative_path": REL, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns, "sha256": self.digest}))
        with self.assertRaises(helper.Refused) as raised:
            helper.delete_v2(request, confirmation, root=str(self.released),
                             key_path=str(self.key_file), used_dir=str(self.used),
                             now=self.now)
        self.assertEqual(str(raised.exception), "proof_replayed")
        self.assertTrue(self.source.exists())

    def test_forged_and_mismatched_proofs_are_refused(self):
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        good = self.proof_for("confirmations")
        info = self.source.stat()
        base = {"v": 1, "relative_path": REL, "size": info.st_size,
                "mtime_ns": info.st_mtime_ns, "sha256": self.digest}

        def attempt(proof, request=None, now=None):
            try:
                helper.delete_v2(helper.request_from(json.dumps(request or base)), proof,
                                 root=str(self.released), key_path=str(self.key_file),
                                 used_dir=str(self.used), now=now or self.now)
            except helper.Refused as error:
                return str(error)
            self.fail("proof was accepted")

        tampered = dict(good, snapshot=good["snapshot"].replace("uarm-cleanup", "uarm-cleanup"),
                        guid="1")
        self.assertEqual(attempt(tampered), "proof_forged")
        self.assertEqual(attempt(dict(good, tag="other")), "proof_forged")
        wrong_key = dict(good); wrong_key["mac"] = hold.sign(b"x" * 48, wrong_key)
        self.assertEqual(attempt(wrong_key), "proof_forged")
        # Correctly keyed by an attacker who has the key is out of scope, but a valid
        # MAC for a different file must still not authorize this one.
        other = dict(good, relative_path="tv/2026-12-01/Show/Other.mkv")
        other["mac"] = hold.sign(self.key_file.read_bytes().strip(), other)
        self.assertEqual(attempt(other), "proof_mismatch")
        wrong_hold = dict(good, tag="not-held"); wrong_hold["mac"] = hold.sign(self.key_file.read_bytes().strip(), wrong_hold)
        self.assertEqual(attempt(wrong_hold), "proof_wrong_hold")
        bad_snap = dict(good, snapshot="x@y", snap_name="y"); bad_snap["mac"] = hold.sign(self.key_file.read_bytes().strip(), bad_snap)
        self.assertEqual(attempt(bad_snap), "proof_snapshot")
        self.assertEqual(attempt(good, now=good["issued_at"] + 901), "proof_expired")
        self.assertEqual(attempt({"v": 2}), "proof_fields")
        self.assertTrue(self.source.exists())
        self.assertEqual(list(self.used.iterdir()), [], "refused proofs burn no nonce")

    def test_client_never_sends_stale_confirmation(self):
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        self.now += 601                      # confirmation older than the client limit
        out = self.client_run()
        self.assertIn("recheck-requested", out)
        self.assertEqual(self.ssh_calls, [])

    def test_host_script_rejects_tampered_requests(self):
        self.config["spool"] = str(self.spool)
        hold.ensure_spool(self.config)
        requests = self.spool / "requests"
        base = {"v": 1, "category": "tv", "relative_path": REL,
                "size": len(PAYLOAD), "sha256": self.digest}
        cases = {
            "wrong digest": dict(base, sha256="0" * 64),
            "traversal": dict(base, relative_path="tv/../../etc/passwd"),
            "hidden": dict(base, relative_path="tv/.x/y.mkv"),
            "unknown category": dict(base, category="evil", relative_path="evil/x.mkv"),
            "missing file": dict(base, relative_path="tv/none/missing.mkv"),
        }
        for number, doc in enumerate(cases.values()):
            rid = f"{number:032x}"
            (requests / f"{rid}.json").write_text(json.dumps(dict(doc, id=rid)))
        self.host_run()
        proofs = sorted((self.spool / "proofs").glob("*.json"))
        self.assertEqual(len(proofs), len(cases))
        self.assertTrue(all(json.loads(p.read_text())["kind"] == "rejected" for p in proofs))
        self.assertFalse((self.stub_dir / "zfs-state.json").exists(), "no snapshot for bad requests")

    def test_symlinked_destination_is_not_followed(self):
        link_target = self.root / "elsewhere.mkv"
        link_target.write_bytes(PAYLOAD)
        self.dest.unlink()
        self.dest.symlink_to(link_target)
        self.drive(4)
        self.assertEqual(self.ssh_calls, [])
        self.assertTrue(self.source.exists())

    def test_host_script_cannot_release_holds_or_destroy(self):
        text = (ROOT / "scripts/uarm-snapshot-hold.py").read_text()
        for forbidden in ('"release"', '"destroy"', "'release'", "'destroy'", "rollback"):
            self.assertNotIn(forbidden, text)

    def test_helper_cli_commands(self):
        script = str(ROOT / "scripts/uarm-released-cleanup.py")

        def run(command, data=b"{}"):
            env = {"PATH": os.environ["PATH"]}
            if command:
                env["SSH_ORIGINAL_COMMAND"] = command
            done = subprocess.run([sys.executable, "-I", script], input=data,
                                  capture_output=True, env=env)
            return done.returncode, json.loads(done.stdout)

        code, reply = run("delete-v3")
        self.assertEqual((code, reply["status"]), (1, "error"))
        code, reply = run(None)
        self.assertEqual((code, reply["status"]), (1, "error"))
        code, reply = run("delete-v2", b"not json")
        self.assertEqual((code, reply["status"]), (1, "error"))
        v1 = json.dumps({"v": 1, "relative_path": REL, "size": 1, "mtime_ns": 1,
                         "sha256": self.digest}).encode()
        code, reply = run("delete-v1", v1)
        self.assertEqual((code, reply["status"], reply["reason"]),
                         (1, "skipped", "destination_not_protected"))

    def test_untrusted_key_file_is_refused(self):
        for _ in range(2):          # request+held, verify+recheck+confirmation
            self.cycle()
        confirmation = self.proof_for("confirmations")
        self.key_file.chmod(0o644)
        info = self.source.stat()
        request = helper.request_from(json.dumps({
            "v": 1, "relative_path": REL, "size": info.st_size,
            "mtime_ns": info.st_mtime_ns, "sha256": self.digest}))
        with self.assertRaises(helper.Refused):
            helper.delete_v2(request, confirmation, root=str(self.released),
                             key_path=str(self.key_file), used_dir=str(self.used), now=self.now)
        self.assertTrue(self.source.exists())

    def test_ssh_command_line_is_pinned_and_noninteractive(self):
        captured = {}

        def fake_run(command, **kwargs):
            captured["command"], captured["kwargs"] = command, kwargs
            return SimpleNamespace(returncode=0, stdout=b'{"status":"deleted"}')

        args = SimpleNamespace(ssh_bin="/tools/ssh", key="/ssh/id", port=22,
                               known_hosts="/ssh/kh", host="media-cleaner@uarm", ssh_timeout=5)
        # ssh_delete is patched in setUp; load a pristine module copy.
        real = load("pc_client2", "truenas/uarm_cleanup_client.py")
        with mock.patch.object(real.subprocess, "run", side_effect=fake_run):
            code, reply = real.ssh_delete(args, REL, 1, 2, "a" * 64, {"x": 1})
        command = captured["command"]
        self.assertEqual(command[-2:], ["media-cleaner@uarm", "delete-v2"])
        for option in ("BatchMode=yes", "StrictHostKeyChecking=yes",
                       "UserKnownHostsFile=/ssh/kh", "IdentitiesOnly=yes"):
            self.assertIn(option, command)
        self.assertEqual((code, reply["status"]), (0, "deleted"))
        self.assertLessEqual(len(captured["kwargs"]["input"]), 16384)


if __name__ == "__main__":
    unittest.main()
