"""Profile ownership migration and rollback manifest safety."""
import json
import os
import shutil
import subprocess
from contextlib import contextmanager
import sys
import tempfile
import unittest
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
spec = spec_from_file_location("gemini_host_uid", ROOT / "scripts/gemini-host.py")
impl = module_from_spec(spec)
spec.loader.exec_module(impl)


class ProfileUidMigration(unittest.TestCase):
    def test_upstream_uid_range_rejects_existing_users_and_groups(self):
        def lookup(uid):
            if uid == 29042:
                return object()
            raise KeyError(uid)
        with patch.object(impl.pwd, "getpwuid", side_effect=lookup):
            with self.assertRaisesRegex(RuntimeError, "host user"):
                impl.check_profile_uid_range(29000)
        with patch.object(impl.pwd, "getpwuid", side_effect=KeyError), patch.object(impl.grp, "getgrall", return_value=[SimpleNamespace(gr_gid=29256)]):
            with self.assertRaisesRegex(RuntimeError, "host group"):
                impl.check_profile_uid_range(29000)

    def test_migrates_contents_before_home_without_following_links(self):
        with tempfile.TemporaryDirectory() as temporary:
            profile = Path(temporary) / "profile"
            home = profile / "home"
            (home / ".gemini").mkdir(parents=True)
            token = home / ".gemini" / "token"
            token.write_text("credential")
            outside = Path(temporary) / "outside"
            outside.write_text("outside")
            (home / "link").symlink_to(outside)
            changed = []
            def fake_chown(fd, uid, gid):
                changed.append((os.fstat(fd).st_ino, uid, gid))
            uid = os.getuid()
            with patch.object(impl, "check_root_owned"), patch.object(impl.os, "fchown", fake_chown):
                impl.migrate_profile_uid(profile, uid, uid + 8, uid + 8)
            self.assertEqual([item[0] for item in changed], [token.stat().st_ino, (home / ".gemini").stat().st_ino, home.stat().st_ino])
            self.assertNotIn(outside.stat().st_ino, [item[0] for item in changed])
            self.assertEqual(token.read_text(), "credential")

    def test_rejects_hard_links_before_changing_any_owner(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            home = root / "profile/home"
            home.mkdir(parents=True)
            (home / "token").write_text("credential")
            os.link(home / "token", root / "outside")
            with patch.object(impl, "check_root_owned"), patch.object(impl.os, "fchown") as chown:
                with self.assertRaisesRegex(RuntimeError, "linked"):
                    impl.migrate_profile_uid(root / "profile", os.getuid(), os.getuid() + 8, os.getuid() + 8)
                chown.assert_not_called()
            self.assertEqual((root / "outside").read_text(), "credential")

    def test_rejects_mismatched_group_before_changing_any_owner(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "profile/home"
            home.mkdir(parents=True)
            token = home / "token"
            token.write_text("credential")
            token_inode = token.stat().st_ino
            original_fstat = os.fstat
            def fake_fstat(fd):
                info = original_fstat(fd)
                if info.st_ino == token_inode:
                    values = list(info)
                    values[5] = info.st_gid + 1
                    return os.stat_result(values)
                return info
            with patch.object(impl, "check_root_owned"), patch.object(impl.os, "fstat", fake_fstat), patch.object(impl.os, "fchown") as chown:
                with self.assertRaisesRegex(RuntimeError, "ownership"):
                    impl.migrate_profile_uid(home.parent, os.getuid(), os.getuid() + 8, os.getuid() + 8)
                chown.assert_not_called()

    def test_interrupted_migration_can_retry_and_restore(self):
        with tempfile.TemporaryDirectory() as temporary:
            home = Path(temporary) / "profile/home"
            (home / ".gemini").mkdir(parents=True)
            (home / ".gemini/token").write_text("credential")
            original_fstat = os.fstat
            owners = {}
            uid = os.getuid()
            calls = 0
            interrupt = True
            def fake_fstat(fd):
                info = original_fstat(fd)
                if info.st_ino in owners:
                    values = list(info)
                    values[4] = values[5] = owners[info.st_ino]
                    return os.stat_result(values)
                return info
            def fake_chown(fd, new_uid, gid):
                nonlocal calls
                calls += 1
                if interrupt and calls == 2:
                    raise OSError("interrupted")
                owners[original_fstat(fd).st_ino] = new_uid
            with patch.object(impl, "check_root_owned"), patch.object(impl.os, "fstat", fake_fstat), patch.object(impl.os, "fchown", fake_chown):
                with self.assertRaisesRegex(OSError, "interrupted"):
                    impl.migrate_profile_uid(home.parent, uid, uid + 8, uid + 8)
                self.assertNotIn(home.stat().st_ino, owners)
                interrupt = False
                impl.migrate_profile_uid(home.parent, uid, uid + 8, uid + 8)
                self.assertEqual(set(owners.values()), {uid + 8})
                impl.migrate_profile_uid(home.parent, uid, uid + 8, uid)
                self.assertEqual(set(owners.values()), {uid})

    @contextmanager
    def migration_host(self, state, manifest, owners):
        real_stat, real_lstat = os.fstat, Path.lstat
        def owned(info):
            if info.st_ino not in owners:
                return info
            values = list(info)
            values[4] = values[5] = owners[info.st_ino]
            return os.stat_result(values)
        def invoke(action):
            argv = ["gemini-host.py", "--profile-uid-migration", action, "--state", str(state),
                    "--uid-base", "29000", "--manifest", str(manifest)]
            with patch.object(sys, "argv", argv):
                impl.profile_uid_migration_main()
        with (patch.object(impl.os, "geteuid", return_value=0), patch.object(impl, "check_root_owned"),
              patch.object(impl, "read_root_file", side_effect=lambda p, limit: p.read_bytes()),
              patch.object(impl, "check_profile_uid_range"),
              patch.object(Path, "lstat", lambda p: owned(real_lstat(p))),
              patch.object(impl.os, "fstat", lambda fd: owned(real_stat(fd))),
              patch.object(impl.os, "fchown", side_effect=lambda fd, uid, gid: owners.update({real_stat(fd).st_ino: uid})) as chown):
            yield invoke, chown

    def test_snapshot_restore_and_replaced_profile_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, manifest = root / "state", root / "manifest.json"
            identifier, profile = "gemini-" + "1" * 24, "a" * 32
            home = state / identifier / profile / "home"
            home.mkdir(parents=True)
            credential = home / "token"
            credential.write_text("token")
            (state / "environments.json").write_text(json.dumps({identifier: {"id": identifier, "slot": 8, "profile": profile}}))
            owners = {p.stat().st_ino: 29000 for p in (home, credential)}
            with self.migration_host(state, manifest, owners) as (invoke, chown):
                invoke("snapshot")
                invoke("restore")
                chown.assert_not_called()
                invoke("upstream")
                self.assertEqual(set(owners.values()), {29008})
                invoke("restore")
                self.assertEqual(set(owners.values()), {29000})
                invoke("upstream")
                invoke("legacy")
                self.assertEqual(set(owners.values()), {29000})
                self.assertEqual(credential.read_text(), "token")
                home.rename(home.with_name("old"))
                home.mkdir()
                owners[home.stat().st_ino] = 29008
                with self.assertRaisesRegex(RuntimeError, "changed since snapshot"):
                    invoke("restore")

    def test_license_migrates_and_restores_with_or_without_profile(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, manifest = root / "state", root / "manifest.json"
            envs, owners, targets = {}, {}, {}
            for slot, profile in ((8, None), (9, "a" * 32)):
                ident = "gemini-" + str(slot) * 24
                envs[ident] = {"id": ident, "slot": slot, "profile": profile}
                dirs = [state / ident / "crag-license"]
                if profile:
                    dirs += [state / ident / profile / "home"]
                for directory in dirs:
                    directory.mkdir(parents=True, mode=0o700)
                    credential = directory / "token"
                    credential.write_text("original credential")
                    for path in (directory, credential):
                        ino = path.stat().st_ino
                        owners[ino], targets[ino] = 29000 + slot % 8, 29000 + slot
            (state / "environments.json").write_text(json.dumps(envs))
            original = dict(owners)
            with self.migration_host(state, manifest, owners) as (invoke, _):
                invoke("snapshot")
                invoke("upstream")
                self.assertEqual(owners, targets)
                invoke("restore")
                self.assertEqual(owners, original)
                self.assertTrue(all(p.read_text() == "original credential" for p in state.rglob("token")))

    def test_batch_preflight_failure_leaves_all_owners_and_restores_without_rechecking(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, manifest = root / "state", root / "manifest.json"
            envs, owners = {}, {}
            for slot in (8, 9):
                ident = "gemini-" + str(slot) * 24
                envs[ident] = {"id": ident, "slot": slot}
                directory = state / ident / "crag-license"
                directory.mkdir(parents=True, mode=0o700)
                token = directory / "token"
                token.write_bytes(b"token")
                if slot == 9:
                    os.link(token, root / "link")
                for p in (directory, token):
                    owners[p.stat().st_ino] = 29000 + slot % 8
            (state / "environments.json").write_text(json.dumps(envs))
            with self.migration_host(state, manifest, owners) as (invoke, chown):
                invoke("snapshot")
                with self.assertRaisesRegex(RuntimeError, "linked"):
                    invoke("upstream")
                invoke("restore")
                chown.assert_not_called()

    def test_partial_apply_journals_only_affected_trees_even_if_root_owner_is_unchanged(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, manifest = root / "state", root / "manifest.json"
            ident = "gemini-" + "8" * 24
            home = state / ident / "crag-license"
            home.mkdir(parents=True, mode=0o700)
            token = home / "token"
            token.write_text("original")
            (state / "environments.json").write_text(json.dumps({ident: {"id": ident, "slot": 8}}))
            owners = {p.stat().st_ino: 29000 for p in (home, token)}
            with self.migration_host(state, manifest, owners) as (invoke, chown):
                invoke("snapshot")
                update = chown.side_effect
                def interrupt(fd, uid, gid):
                    if os.fstat(fd).st_ino == home.stat().st_ino:
                        raise OSError("interrupted")
                    update(fd, uid, gid)
                chown.side_effect = interrupt
                with self.assertRaisesRegex(OSError, "interrupted"):
                    invoke("upstream")
                self.assertEqual(owners[token.stat().st_ino], 29008)
                chown.side_effect = update
                invoke("restore")
                self.assertEqual(set(owners.values()), {29000})

    def test_failed_owner_fsync_keeps_journal_until_retry_flushes_same_uid(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state, manifest = root / "state", root / "manifest.json"
            ident = "gemini-" + "9"*24
            directory = state/ident/"crag-license"
            directory.mkdir(parents=True)
            token = directory/"token"
            token.write_text("credential")
            (state/"environments.json").write_text(json.dumps({ident: {"id": ident, "slot": 9}}))
            owners = {p.stat().st_ino: 29001 for p in (directory, token)}
            with self.migration_host(state, manifest, owners) as (invoke, _):
                invoke("snapshot")
                invoke("upstream")
                real_sync = os.fsync
                def refuse(fd):
                    if os.fstat(fd).st_ino == token.stat().st_ino:
                        raise OSError("inode fsync failed")
                    real_sync(fd)
                with patch.object(impl.os, "fsync", refuse):
                    for _ in range(2):
                        with self.assertRaisesRegex(OSError, "inode fsync failed"):
                            invoke("restore")
                        self.assertEqual(owners[token.stat().st_ino], 29001)
                        self.assertEqual(json.loads(manifest.read_text())["touched"], [0])
                invoke("restore")
                self.assertEqual(json.loads(manifest.read_text())["touched"], [])
                self.assertEqual(set(owners.values()), {29001})

    def test_first_upstream_install_accepts_only_bootstrap_state_without_migration_helper(self):
        script = (ROOT / "deploy/install.sh").read_text().split('\nCOMMAND="install"\n')[0]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir()
            (state / "maintenance.lock").touch()
            candidate = root / "upstream.py"
            candidate.write_text("class Host:\n    def env_uid(self, env):\n        return self.uid_base + (env['slot'] % 256)\n")
            def prepare():
                return subprocess.run(["bash", "-s"], text=True, capture_output=True, timeout=10,
                    input=script + '\nprofile_uid_helper= profile_uid_exec_start=\n'
                        + 'prepare_gemini_profile_uid_migration "$ROOT/upstream.py" "$ROOT/old.py" '
                          '"python --state $ROOT/state --uid-base 29000" "" "$ROOT/manifest"\n',
                    env=dict(os.environ, ROOT=str(root)))
            result = prepare()
            self.assertEqual(result.returncode, 0, result.stderr)
            # An unrecognised old binary cannot own profiles in an empty
            # bootstrap state; real data below must still fail closed.
            (root / "old.py").write_text("class Host: pass\n")
            self.assertEqual(prepare().returncode, 0)
            (state / "environments.json").write_text("{ }\n")
            self.assertEqual(prepare().returncode, 0)
            (state / "environments.json").write_text('{"unknown": true}')
            self.assertNotEqual(prepare().returncode, 0)
            (state / "environments.json").unlink()
            (state / "gemini-orphan").mkdir()
            self.assertNotEqual(prepare().returncode, 0)
            (state / "gemini-orphan").rmdir()
            (state / "maintenance.lock").unlink()
            (state / "maintenance.lock").symlink_to(root / "outside")
            self.assertNotEqual(prepare().returncode, 0)

    def test_direct_eight_slot_upstream_hosts_are_sources_only(self):
        script = (ROOT / "deploy/install.sh").read_text().split('\nCOMMAND="install"\n')[0]
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "installed.py"
            for name, limit, expected in (("Login", 8, "legacy"), ("Agy", 8, "legacy"), ("Agy", 16, "unknown")):
                source.write_text(f'''MAX_ENVIRONMENTS = {limit}
class {name}:
    def __init__(self, host, environment):
        self.slot = environment["slot"]
        self.uid = host.uid_base + self.slot
class Host:
    def __init__(self, slot):
        if not 0 <= slot < MAX_ENVIRONMENTS: raise ValueError
''')
                inspected = subprocess.run(["bash", "-s", "--", str(source)], check=True,
                    input=script + '\ngemini_profile_uid_capabilities "$1"\ngemini_profile_uid_capabilities "$1" target\n',
                    text=True, capture_output=True, timeout=5)
                self.assertEqual(inspected.stdout.splitlines(), [expected + " none", "unknown none"])

    @unittest.skipUnless(os.geteuid() == 0, "uses real root-owned profile trees")
    def test_installer_power_loss_replays_uid_for_installed_release(self):
        # Use a private root-owned ancestor, just as /var/lib would be on a host.
        parent = Path.home()
        if any(p.stat().st_uid or p.stat().st_mode & 0o022 for p in (parent, *parent.parents)):
            self.skipTest("requires a trusted fixture parent")
        definitions = (ROOT / "deploy/install.sh").read_text().split('\nCOMMAND="install"\n')[0]
        for version, owner in (("original", 29001), ("partial_candidate", 29009), ("unknown", None),
                               ("operator_dependency", None), ("no_profiles", 29001)):
            with self.subTest(version=version), tempfile.TemporaryDirectory(dir=parent) as tmp:
                root = Path(tmp)
                env_id, attempt = "gemini-" + "a"*24, "b"*32
                state, host, backup = root/"state", root/"host", root/"host/.prepare-backup.fixture"
                home = state/env_id/attempt/"home"
                home.mkdir(parents=True)
                token = home/"token"
                token.write_text("fixture")
                for file in (token, home):
                    os.chown(file, 29001, 29001)
                (state/"environments.json").write_text(json.dumps({} if version == "no_profiles" else
                                                                  {env_id: {"id": env_id, "slot": 9, "profile": attempt}}))
                (state/"maintenance.lock").touch(mode=0o600)
                (host/"scripts").mkdir(parents=True)
                live = host/"scripts/gemini-host.py"
                live.write_text("class Host:\n    def env_uid(self, env):\n        return self.uid_base + (env['slot'] % 8)\n")
                backup.mkdir(mode=0o700)
                original = backup/"runtime/scripts/gemini-host.py"
                original.parent.mkdir(parents=True)
                shutil.copyfile(live, original)
                # Only systemd is mocked; the boot command, lock, manifest,
                # credential and UID conversion are the installed code.
                bin_dir = root/"bin"
                bin_dir.mkdir()
                control = bin_dir/"systemctl"
                control.write_text(f"#!/bin/sh\necho 'python -I {live} --state {state} --uid-base 29000'\n")
                control.chmod(0o755)
                bus = bin_dir / "busctl"
                bus.write_text(f"""#!/usr/bin/python3
import json, os, sys
mode = os.getenv('TEST_UNIT_MODE', '')
if sys.argv[-1] == 'ExecStart':
    args = ['/usr/bin/python3','-I',{str(live)!r},'--state',{str(state)!r},'--uid-base','29000']
    if mode == 'custom': args[2:2] = ['/operator/host.py', '--diagnostic-path']
    entries = [] if mode == 'fresh' else [[args[0], args, False, *([0]*7)]]
else:
    marker = {str(host/'.prepare-uid-recovery')!r}
    args = ['/bin/sh', '-ec', f'if test -e {{marker}}; then exec /bin/bash {{marker}}; fi']
    entries = [] if mode == 'reset' or not os.path.exists({str(root/'host.service.d/90-vm2api-prepare-uid.conf')!r}) else [[args[0],args,False,*([0]*7)]]
print(json.dumps({{'type':'a(sasbttttuii)','data':entries}}))
""")
                bus.chmod(0o755)
                env = {**os.environ, "PATH": str(bin_dir)+":"+os.environ["PATH"], "FIX": tmp, "REPO": str(ROOT)}
                killed = subprocess.run(["bash", "-s"], text=True, capture_output=True, env=env,
                    input=definitions + '''
host_dir="$FIX/host" unit="$FIX/host.service" runtime_backup="$host_dir/.prepare-backup.fixture"
staging="$REPO"; files=(unit scripts/gemini-host.py scripts/gemini_agy_patch.py scripts/gemini_host_apparmor.py)
profile_uid_helper="" profile_uid_exec_start="" uid_recovery_armed=0
before="python -I $host_dir/scripts/gemini-host.py --state $FIX/state --uid-base 29000"
prepare_gemini_profile_uid_migration "$REPO/scripts/gemini-host.py" "$runtime_backup/runtime/scripts/gemini-host.py" \
  "$before" "$before" "$runtime_backup/profile-uids.json" arm_gemini_uid_recovery
kill -KILL "$BASHPID"
''', timeout=30)
                self.assertEqual(killed.returncode, -9, killed.stderr)
                self.assertEqual(token.stat().st_uid, 29001 if version == "no_profiles" else 29009)
                if version in {"partial_candidate", "operator_dependency", "no_profiles"}:
                    shutil.copyfile(ROOT/"scripts/gemini-host.py", live)
                    # Only the main program has landed, as on a direct upgrade
                    # from a release without the new adjacent Python modules.
                    boot = subprocess.run(["python3", "-I", str(live), "--help"], capture_output=True)
                    self.assertNotEqual(boot.returncode, 0)
                    self.assertIn(b"gemini_agy_patch", boot.stderr)
                    os.chown(token, 29001, 29001)
                    if version == "operator_dependency":
                        (host/"scripts/gemini_agy_patch.py").write_text("# changed by operator\n")
                elif version == "unknown":
                    live.write_text("incomplete runtime")
                hook = (root/"host.service.d/90-vm2api-prepare-uid.conf").read_text().split("ExecStartPre=", 1)[1].strip()
                resumed = subprocess.run(["bash", "-c", hook], env=env, text=True, capture_output=True, timeout=30)
                if owner is None:
                    self.assertNotEqual(resumed.returncode, 0)
                    self.assertTrue((host/".prepare-uid-recovery").exists())
                    if version == "operator_dependency":
                        self.assertEqual((host/"scripts/gemini_agy_patch.py").read_text(), "# changed by operator\n")
                else:
                    self.assertEqual(resumed.returncode, 0, resumed.stderr)
                    self.assertFalse((host/".prepare-uid-recovery").exists())
                    self.assertEqual(home.stat().st_uid, owner)
                    self.assertEqual(token.stat().st_uid, owner)
                    if version in {"partial_candidate", "no_profiles"}:
                        boot = subprocess.run(["python3", "-I", str(live), "--help"], capture_output=True)
                        self.assertEqual(boot.returncode, 0, boot.stderr)
                        self.assertEqual((host/"scripts/gemini_agy_patch.py").read_bytes(),
                                         (ROOT/"scripts/gemini_agy_patch.py").read_bytes())

                if version == "original":
                    for mode in ("fresh", "custom", "reset"):
                        with self.subTest(unit=mode):
                            other = host/(".prepare-backup."+mode)
                            other.mkdir(mode=0o700)
                            (other/"runtime/scripts").mkdir(parents=True)
                            shutil.copyfile(live, other/"runtime/scripts/gemini-host.py")
                            rejected = subprocess.run(["bash", "-s"], text=True, capture_output=True,
                                env={**env, "TEST_UNIT_MODE": mode}, timeout=30, input=definitions + '''
host_dir="$FIX/host" unit="$FIX/host.service" runtime_backup="$host_dir/.prepare-backup.$TEST_UNIT_MODE"
staging="$REPO"; files=(unit scripts/gemini-host.py scripts/gemini_agy_patch.py scripts/gemini_host_apparmor.py)
profile_uid_helper="" profile_uid_exec_start="" uid_recovery_armed=0
before="python -I $host_dir/scripts/gemini-host.py --state $FIX/state --uid-base 29000"
prepare_gemini_profile_uid_migration "$REPO/scripts/gemini-host.py" "$runtime_backup/runtime/scripts/gemini-host.py" \
  "$before" "$before" "$runtime_backup/profile-uids.json" arm_gemini_uid_recovery
''')
                            self.assertNotEqual(rejected.returncode, 0)
                            self.assertFalse((host/".prepare-uid-recovery").exists())
                            self.assertEqual(json.loads((other/"profile-uids.json").read_text())["touched"], [])
                            self.assertEqual(token.stat().st_uid, 29001)


if __name__ == "__main__":
    unittest.main()
