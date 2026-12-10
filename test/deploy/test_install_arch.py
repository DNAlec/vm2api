"""Install script architecture helpers and ARM64 image-mode compose env."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest


INSTALLER = Path(__file__).resolve().parents[2] / "deploy" / "install.sh"
DEFINITIONS, DISPATCH, _ = INSTALLER.read_text().partition('\nCOMMAND="install"\n')
if not DISPATCH:
    raise RuntimeError("Installer command dispatch marker not found")


def run_defs(body, extra_env=None):
    env = os.environ.copy()
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", "-s"],
        input=DEFINITIONS + body,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
    )


def compose_file_in_env(env_path: Path) -> str | None:
    if not env_path.is_file():
        return None
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("COMPOSE_FILE="):
            return line.split("=", 1)[1]
    return None


def run_prepare_arch_env(tmp: str, *, host_arch: str, mode: str) -> subprocess.CompletedProcess:
    script = (
        DEFINITIONS
        + f'INSTALL_DIR="{tmp}"\n'
        + f"HOST_ARCH={host_arch}\n"
        + f'prepare_arch_env {mode}\n'
    )
    return subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True, timeout=10)


class DockerVersionTests(unittest.TestCase):
    def test_minimum_engine_version(self):
        cases = {"20.10.0": 0, "20.10.24+dfsg1": 0, "24.0.7": 0, "27.3.1": 0,
                 "20.9.1": 1, "19.03.15": 1, "": 1, "unknown": 1}
        for version, expected in cases.items():
            result = run_defs(f'docker_version_ok "{version}"')
            self.assertEqual(result.returncode, expected, version)


class ArchMappingTests(unittest.TestCase):
    def test_profile_uid_layout_and_migration_paths(self):
        def host(slots, actions=()):
            choices = repr(tuple(actions))
            return (f"SLOTS = {slots}\n"
                    "class Host:\n"
                    "    def env_uid(self, env):\n"
                    "        return self.uid_base + (env['slot'] % SLOTS)\n" +
                    (f"def cli(parser):\n    parser.add_argument('--profile-uid-migration', choices={choices})\n" if actions else ""))

        full = ("snapshot", "restore", "legacy", "upstream")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old, candidate, state, log = (root / name for name in ("old.py", "candidate.py", "state", "actions"))
            state.mkdir()
            for old_slots, candidate_slots, old_actions, candidate_actions, expected_helper, expected_action in (
                (8, 256, (), full, "candidate.py", "upstream"),
                (256, 8, full, (), "old.py", "legacy"),
                (8, 8, (), full, "candidate.py", "legacy"),
            ):
                with self.subTest(old=old_slots, candidate=candidate_slots):
                    old.write_text(host(old_slots, old_actions))
                    candidate.write_text(host(candidate_slots, candidate_actions))
                    log.unlink(missing_ok=True)
                    result = run_defs('''
gemini_profile_uid_snapshot() { printf '%s %s %s\\n' "${1##*/}" "$4" "$2" >> "$TEST_LOG"; }
profile_uid_helper='' profile_uid_exec_start=''
prepare_gemini_profile_uid_migration "$TEST_CANDIDATE" "$TEST_OLD" \
  "python --state $TEST_STATE --uid-base 29000" \
  "python --state $TEST_STATE --uid-base 29001" "$TEST_LOG.manifest"
''', {"TEST_CANDIDATE": str(candidate), "TEST_OLD": str(old), "TEST_STATE": str(state), "TEST_LOG": str(log)})
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(log.read_text().splitlines(), [
                        f"{expected_helper} snapshot python --state {state} --uid-base 29001",
                        f"{expected_helper} {expected_action} python --state {state} --uid-base 29001",
                    ])

            # A deleted service can leave state: use the target unit's arguments.
            old.unlink()
            candidate.write_text(host(256, full))
            log.unlink()
            result = run_defs('''
gemini_profile_uid_snapshot() { printf '%s %s\\n' "$4" "$2" >> "$TEST_LOG"; }
profile_uid_helper='' profile_uid_exec_start=''
prepare_gemini_profile_uid_migration "$TEST_CANDIDATE" "$TEST_OLD" \
  "python --state $TEST_STATE --uid-base 29000" '' "$TEST_LOG.manifest"
''', {"TEST_CANDIDATE": str(candidate), "TEST_OLD": str(old), "TEST_STATE": str(state), "TEST_LOG": str(log)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(log.read_text().splitlines(), [
                f"snapshot python --state {state} --uid-base 29000",
                f"upstream python --state {state} --uid-base 29000",
            ])

            # A failed conversion leaves the helper and effective arguments
            # available to the installer's rollback trap.
            log.unlink()
            result = run_defs('''
gemini_profile_uid_snapshot() {
  printf '%s %s %s\\n' "${1##*/}" "$4" "$2" >> "$TEST_LOG"
  [ "$4" != upstream ]
}
profile_uid_helper='' profile_uid_exec_start=''
if ! prepare_gemini_profile_uid_migration "$TEST_CANDIDATE" "$TEST_OLD" \
  "python --state $TEST_STATE --uid-base 29000" '' "$TEST_LOG.manifest"; then
  gemini_profile_uid_snapshot "$profile_uid_helper" "$profile_uid_exec_start" "$TEST_LOG.manifest" restore
fi
''', {"TEST_CANDIDATE": str(candidate), "TEST_OLD": str(old), "TEST_STATE": str(state), "TEST_LOG": str(log)})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(log.read_text().splitlines(), [
                f"candidate.py snapshot python --state {state} --uid-base 29000",
                f"candidate.py upstream python --state {state} --uid-base 29000",
                f"candidate.py restore python --state {state} --uid-base 29000",
            ])

            # Unknown layouts and helpers lacking a needed action fail before mutation.
            (state / 'operator-data').touch()
            for old_source, candidate_source in ((host(16, full), host(256, full)),
                                                 (host(8), host(256, ("snapshot", "restore", "legacy")))):
                old.write_text(old_source)
                candidate.write_text(candidate_source)
                log.unlink(missing_ok=True)
                result = run_defs('''
gemini_profile_uid_snapshot() { echo invoked >> "$TEST_LOG"; }
profile_uid_helper='' profile_uid_exec_start=''
prepare_gemini_profile_uid_migration "$TEST_CANDIDATE" "$TEST_OLD" \
  "python --state $TEST_STATE --uid-base 29000" \
  "python --state $TEST_STATE --uid-base 29000" "$TEST_LOG.manifest"
''', {"TEST_CANDIDATE": str(candidate), "TEST_OLD": str(old), "TEST_STATE": str(state), "TEST_LOG": str(log)})
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(log.exists())

    def test_profile_uid_service_arguments_must_still_match_after_reload(self):
        result = run_defs('''
gemini_profile_uid_args_match 'python --state /var/lib/a --uid-base=29000' \
  'argv[]=/usr/bin/python --state=/var/lib/a --uid-base 29000' || exit 1
gemini_profile_uid_args_match 'python --state /var/lib/a --uid-base 29000' \
  'python --state /var/lib/b --uid-base 29000' && exit 1
gemini_profile_uid_args_match 'python --state /var/lib/a --uid-base 29000' \
  'python --state /var/lib/a --uid-base 29001' && exit 1
exit 0
''')
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_profile_uid_snapshot_uses_effective_service_arguments(self):
        result = run_defs('''
python3() { printf '%s\\n' "$@"; }
gemini_profile_uid_snapshot /candidate/scripts/gemini-host.py \
  'argv[]=/usr/bin/python3 --state /var/lib/gemini --uid-base=29000' \
  /backup/profile-uids.json snapshot
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.splitlines(), [
            "-I", "/candidate/scripts/gemini-host.py", "--profile-uid-migration",
            "snapshot", "--state", "/var/lib/gemini", "--uid-base", "29000",
            "--manifest", "/backup/profile-uids.json",
        ])

        result = run_defs('''
python3() { echo invoked; }
gemini_profile_uid_snapshot /candidate/scripts/gemini-host.py \
  'argv[]=/usr/bin/python3 --state /var/lib/gemini' /backup/profile-uids.json snapshot
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("invoked", result.stdout)

    def test_arch_of_maps_common_uname_spellings(self):
        for machine, expected in (
            ("x86_64", "amd64"),
            ("amd64", "amd64"),
            ("aarch64", "arm64"),
            ("arm64", "arm64"),
            ("ARM64", "arm64"),
            ("i686", ""),
        ):
            with self.subTest(machine=machine):
                result = run_defs(f'arch_of "{machine}"')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

    def test_image_tag_for_arm64_pins_single_arch_release(self):
        result = run_defs('HOST_ARCH=arm64; image_tag_for "v1.4.04"')
        self.assertEqual(result.stdout.strip(), "v1.4.04-arm64")

    def test_fork_release_tag_and_arch_are_accepted_by_cli(self):
        for tag in ("v2.0.16-nekocloud.1", "v2.0.16-nekocloud.1-arm64"):
            result = subprocess.run(
                ["bash", str(INSTALLER), "upgrade", "--version", tag, "--help"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        for tag in ("v2.0.16-nekocloud", "v2.0.16-nekocloud.1/../../main"):
            result = subprocess.run(
                ["bash", str(INSTALLER), "upgrade", "--version", tag, "--help"],
                capture_output=True, text=True, timeout=10,
            )
            self.assertNotEqual(result.returncode, 0, tag)

    def test_prepare_gemini_accepts_installed_fork_version(self):
        tail = INSTALLER.read_text().split('\nCOMMAND="install"\n', 1)[1]
        overrides = '''
need_root() { :; }
resolve_host_arch() { :; }
local_version() { echo 2.0.16-nekocloud.1; }
install_mode() { echo image; }
prepare_gemini_host() { printf '%s\\n' "$*"; }
'''
        result = subprocess.run(
            ["bash", "-s", "--", "prepare-gemini"],
            input=DEFINITIONS + overrides + '\nCOMMAND="install"\n' + tail,
            capture_output=True, text=True, timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "v2.0.16-nekocloud.1 image required")

    def test_gemini_maintenance_accepts_fork_tag_before_host_checks(self):
        result = run_defs('''
command() { if [ "$1" = -v ] && [ "$2" = systemctl ]; then return 1; fi; builtin command "$@"; }
prepare_gemini_maintenance v2.0.16-nekocloud.1 image
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("systemd", result.stderr)
        self.assertNotIn("固定发行标签", result.stderr)

    def test_release_fallback_chooses_latest_fork_revision(self):
        result = run_defs('''
github_api() { return 1; }
git() { printf '%s\\n' 'a refs/tags/v2.0.16-nekocloud.2' 'b refs/tags/v2.0.16-nekocloud.10' 'c refs/tags/v2.0.16' 'd refs/tags/unsafe/v2.0.999'; }
latest_release_tag
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "v2.0.16-nekocloud.10")

    def test_release_source_matches_installed_image_or_explicit_selection(self):
        tail = INSTALLER.read_text().split('\nCOMMAND="install"\n', 1)[1]
        script = DEFINITIONS + '\ncmd_status() { printf "%s\\n" "$GITHUB_REPO"; }\n' + '\nCOMMAND="install"\n' + tail
        for content, override, expected in (
            (None, None, "DNAlec/vm2api"),
            ("VM2API_IMAGE=ghcr.io/dnalec/vm2api\n", None, "DNAlec/vm2api"),
            ("VM2API_IMAGE_TAG=v1.5.160\n", None, "DNAlec/vm2api"),
            ("VM2API_GITHUB_REPO=example/repo\n", None, "example/repo"),
            ('export VM2API_GITHUB_REPO="example/repo" # installed fork\n', None, "example/repo"),
            ("VM2API_GITHUB_REPO=example/repo\n", "DNAlec/vm2api", "DNAlec/vm2api"),
        ):
            with self.subTest(content=content, override=override), tempfile.TemporaryDirectory() as tmp:
                if content is not None:
                    (Path(tmp) / ".env").write_text(content, encoding="utf-8")
                env = os.environ.copy()
                env.pop("VM2API_GITHUB_REPO", None)
                env["VM2API_DIR"] = tmp
                if override is not None:
                    env["VM2API_GITHUB_REPO"] = override
                result = subprocess.run(["bash", "-s", "--", "status"], input=script, env=env,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

    def test_fresh_fork_image_install_persists_source_and_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            result = run_defs(f'INSTALL_DIR="{tmp}"\nHOST_ARCH=amd64\nensure_env image\n')
            self.assertEqual(result.returncode, 0, result.stderr)
            env = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("VM2API_GITHUB_REPO=DNAlec/vm2api", env)
            self.assertIn("VM2API_IMAGE=ghcr.io/dnalec/vm2api", env)

    def test_exported_compose_settings_survive_install_with_leftover_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data/kin.db").touch()
            envf = root / ".env"
            envf.write_text('  export VM2API_DB_DRIVER = "postgres" # active\n'
                            "export VM2API_IMAGE='mirror.example/control'\n"
                            "export VM2API_GITHUB_REPO='custom/release'\n")
            result = run_defs('''
HOST_ARCH=amd64
GITHUB_REPO="$(env_get VM2API_GITHUB_REPO)"
! has_unmigrated_sqlite image || exit 2
ensure_env image
for key in VM2API_DB_DRIVER VM2API_IMAGE VM2API_GITHUB_REPO; do env_get "$key"; echo; done
''', {"VM2API_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines()[-3:], ["postgres", "mirror.example/control", "custom/release"])
            self.assertEqual(envf.read_text().count("VM2API_GITHUB_REPO"), 1)

    def test_migrate_uses_repository_of_forwarded_install_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            default, selected = root / "default", root / "selected"
            for place, repo in ((default, "first/one"), (selected, "second/two")):
                place.mkdir()
                (place / ".env").write_text(f"export VM2API_GITHUB_REPO={repo}\n")
            helper = selected / "fixture.sh"
            helper.write_text('printf "%s\\n" "$VM2API_GITHUB_REPO" "$@"\n')
            tail = INSTALLER.read_text().split('\nCOMMAND="install"\n', 1)[1]
            script = DEFINITIONS + '\nneed_root() { :; }\nensure_migrate_script() { echo "$INSTALL_DIR/fixture.sh"; }\nCOMMAND="install"\n' + tail
            env = {**os.environ, "VM2API_DIR": str(default)}
            env.pop("VM2API_GITHUB_REPO", None)
            result = subprocess.run(["bash", "-s", "--", "db-migrate", "--dry-run", "--dir", str(selected)],
                                    input=script, env=env, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["second/two", "--dir", str(selected), "--dry-run"])

    def test_interpolated_postgres_settings_are_not_replaced_by_sqlite_defaults(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Docker Compose is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data/kin.db").touch()
            (root / ".env").write_text('ENGINE=postgres\nORG=custom\n'
                                      'export VM2API_DB_DRIVER="${ENGINE}"\n'
                                      'export VM2API_GITHUB_REPO="${ORG}/repo"\n')
            result = run_defs('''
GITHUB_REPO="$(compose_setting VM2API_GITHUB_REPO)"
resolve_sqlite_upgrade_choice v2.0.17 image
[ "$UPGRADE_SQLITE_ACTION" = normal ] && [ "$GITHUB_REPO" = custom/repo ] || exit 2
ensure_env image
''', {"VM2API_DIR": tmp, "VM2API_GITHUB_REPO": ""})
            self.assertEqual(result.returncode, 0, result.stderr)
            env = (root / ".env").read_text()
            self.assertIn('export VM2API_DB_DRIVER="${ENGINE}"', env)
            self.assertIn('export VM2API_GITHUB_REPO="${ORG}/repo"', env)

    def test_existing_image_install_fills_empty_image_but_preserves_explicit_image(self):
        for before, expected in (("", "ghcr.io/dnalec/vm2api"), ("example/custom", "example/custom")):
            with self.subTest(before=before), tempfile.TemporaryDirectory() as tmp:
                (Path(tmp) / ".env").write_text(f"VM2API_IMAGE={before}\n", encoding="utf-8")
                result = run_defs(f'INSTALL_DIR="{tmp}"\nHOST_ARCH=amd64\nensure_env image\n')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(f"VM2API_IMAGE={expected}\n", (Path(tmp) / ".env").read_text(encoding="utf-8"))

    def test_interpolated_arm_overlay_requires_migration_and_skips_sqlite_dependencies(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Docker Compose is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".local/arm64/data").mkdir(parents=True)
            (root / ".local/arm64/data/kin.db").touch()
            (root / ".env").write_text("ARCH_OVERLAY=docker-compose.arm64.yml\n"
                                      "COMPOSE_FILE=docker-compose.yml:${ARCH_OVERLAY}\n"
                                      "ENGINE=sqlite\nVM2API_DB_DRIVER=${ENGINE}\n")
            result = run_defs('''
unset COMPOSE_FILE
HOST_ARCH=arm64
has_unmigrated_sqlite image
if need_local_pg || need_local_redis; then exit 5; fi
KEEP_SQLITE=1
resolve_sqlite_upgrade_choice v2.0.16 image
[ "$UPGRADE_SQLITE_ACTION" = keep_current_sqlite ]
''', {"VM2API_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_interpolated_local_urls_and_unresolvable_dependencies(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Docker Compose is not installed")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            envf = root / ".env"
            envf.write_text("VM2API_DB_DRIVER=postgres\nLOCAL_DB=postgresql://127.0.0.1/vm2api\n"
                            "DATABASE_URL=${LOCAL_DB}\nLOCAL_CACHE=redis://localhost:6379\nREDIS_URL=${LOCAL_CACHE}\n")
            result = run_defs("need_local_pg\nneed_local_redis\n", {"VM2API_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)
            envf.write_text("VM2API_DB_DRIVER=postgres\nREDIS_URL=${MISSING:?supply a URL}\n")
            result = run_defs('''
prepare_crag_host() { :; }; prepare_docker_crag_apparmor() { :; }
start_stack
''', {"VM2API_DIR": tmp, "MISSING": ""})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("无法解析 Redis 服务配置", result.stderr)

    def test_compose_file_without_arm64_override_keeps_custom_overlay(self):
        cases = (
            (
                "docker-compose.yml:docker-compose.arm64.yml",
                "docker-compose.yml",
            ),
            (
                "docker-compose.yml:docker-compose.arm64.yml:my-extra.yml",
                "docker-compose.yml:my-extra.yml",
            ),
            (
                "/opt/vm2api/docker-compose.yml:/opt/vm2api/docker-compose.arm64.yml:/opt/vm2api/my-extra.yml",
                "/opt/vm2api/docker-compose.yml:/opt/vm2api/my-extra.yml",
            ),
        )
        for before, expected in cases:
            with self.subTest(before=before):
                result = run_defs(f'compose_file_without_arm64_override "{before}"')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.strip(), expected)

    def test_image_mode_arm64_strips_only_arm64_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / ".env"
            envf.write_text(
                "COMPOSE_FILE=docker-compose.yml:docker-compose.arm64.yml:my-extra.yml\n",
                encoding="utf-8",
            )
            result = run_prepare_arch_env(tmp, host_arch="arm64", mode="image")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                compose_file_in_env(envf),
                "docker-compose.yml:my-extra.yml",
            )

    def test_image_mode_arm64_empty_compose_file_stays_unset(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / ".env"
            envf.write_text("VM2API_IMAGE_TAG=v1.2.0-arm64\n", encoding="utf-8")
            result = run_prepare_arch_env(tmp, host_arch="arm64", mode="image")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIsNone(compose_file_in_env(envf))

    def test_image_mode_amd64_leaves_compose_file_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / ".env"
            original = "docker-compose.yml:docker-compose.arm64.yml:my-extra.yml"
            envf.write_text(f"COMPOSE_FILE={original}\n", encoding="utf-8")
            result = run_prepare_arch_env(tmp, host_arch="amd64", mode="image")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(compose_file_in_env(envf), original)

    def test_source_mode_arm64_still_sets_compose_file_when_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / ".env"
            envf.write_text("PORT=8787\n", encoding="utf-8")
            (Path(tmp) / "docker-compose.arm64.yml").write_text("services: {}\n", encoding="utf-8")
            result = run_prepare_arch_env(tmp, host_arch="arm64", mode="source")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                compose_file_in_env(envf),
                "docker-compose.yml:docker-compose.arm64.yml",
            )

    def test_prepare_arch_env_includes_compose_override_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")
            envf = Path(tmp) / ".env"
            envf.write_text("COMPOSE_FILE=docker-compose.yml:docker-compose.local.yml\n", encoding="utf-8")
            result = run_prepare_arch_env(tmp, host_arch="amd64", mode="image")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                compose_file_in_env(envf),
                "docker-compose.yml:docker-compose.local.yml:docker-compose.override.yml",
            )

        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "docker-compose.override.yml").write_text("services: {}\n", encoding="utf-8")
            envf = Path(tmp) / ".env"
            envf.write_text("PORT=8787\n", encoding="utf-8")
            result = run_prepare_arch_env(tmp, host_arch="amd64", mode="source")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                compose_file_in_env(envf),
                "docker-compose.yml:docker-compose.build.yml:docker-compose.override.yml",
            )


class ImageTagRollbackTests(unittest.TestCase):
    """#1220: a failed image pull must not leave .env pointing at a missing tag."""

    def run_upgrade_pull(self, tmp: str, *, pull_ok: bool) -> subprocess.CompletedProcess:
        script = (
            DEFINITIONS
            + f'INSTALL_DIR="{tmp}"\nHOST_ARCH=amd64\n'
            + "prepare_crag_host() { :; }\nprepare_docker_crag_apparmor() { :; }\n"
            + "wait_health() { :; }\nrefresh_slot_services() { :; }\n"
            + f"compose() {{ [ \"$1\" = pull ] && return {0 if pull_ok else 1}; return 0; }}\n"
            + 'set_image_tag "v9.9.9"\nstart_stack\n'
        )
        return subprocess.run(["bash", "-s"], input=script, capture_output=True, text=True, timeout=10)

    def image_tag(self, tmp: str) -> str | None:
        for line in (Path(tmp) / ".env").read_text(encoding="utf-8").splitlines():
            if line.startswith("VM2API_IMAGE_TAG="):
                return line.split("=", 1)[1]
        return None

    def test_failed_pull_restores_previous_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("PORT=8787\nVM2API_IMAGE_TAG=v1.4.130-amd64\n")
            result = self.run_upgrade_pull(tmp, pull_ok=False)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(self.image_tag(tmp), "v1.4.130-amd64")

    def test_successful_pull_keeps_new_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("VM2API_IMAGE_TAG=v1.4.130-amd64\n")
            result = self.run_upgrade_pull(tmp, pull_ok=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(self.image_tag(tmp), "v9.9.9")

    def test_failed_fresh_install_without_previous_tag_is_left_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("PORT=8787\n")
            result = self.run_upgrade_pull(tmp, pull_ok=False)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(self.image_tag(tmp), "v9.9.9")


class ReleaseOrderingTests(unittest.TestCase):
    def test_check_compares_base_and_fork_revision(self):
        for current, latest, expected in (
            ("2.0.16-nekocloud.1", "v2.0.15-nekocloud.9", "当前版本高于最新发行版"),
            ("2.0.16-nekocloud.10", "v2.0.16-nekocloud.2", "当前版本高于最新发行版"),
            ("2.0.16", "v2.0.16-nekocloud.1", "有新版本"),
            ("2.0.16-nekocloud.1", "v2.0.16-nekocloud.1", "已是最新"),
            ("custom", "v2.0.16", "无法比较当前版本"),
        ):
            with self.subTest(current=current, latest=latest):
                result = run_defs(f'''
local_version() {{ echo {current}; }}
latest_release_tag() {{ echo {latest}; }}
release_notes() {{ :; }}
cmd_check
''')
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn(expected, result.stdout)

    def test_upgrade_blocks_implicit_downgrade_but_allows_explicit_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "docker-compose.yml").write_text("services: {}\n")
            for explicit in (False, True):
                result = run_defs(f'''
INSTALL_DIR="{tmp}"
TARGET_VERSION={"v2.0.15-nekocloud.1" if explicit else ""}
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 2.0.16-nekocloud.1; }}
latest_release_tag() {{ echo v2.0.15-nekocloud.1; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=; UPGRADE_RESOLVED_TAG="$1"; }}
fetch_release_files() {{ echo fetch-reached; exit 42; }}
cmd_upgrade
''')
                if explicit:
                    self.assertEqual(result.returncode, 42, result.stderr)
                    self.assertIn("fetch-reached", result.stdout)
                else:
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("已取消自动升级", result.stdout)
                    self.assertNotIn("fetch-reached", result.stdout)

    def test_failed_upgrade_pull_restores_unset_image_and_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docker-compose.yml").write_text("services: {}\n")
            (root / ".env").write_text("PORT=8787\n")
            (root / "VERSION").write_text("2.0.15\n")
            result = run_defs(f'''
INSTALL_DIR="{tmp}"
TARGET_VERSION=v2.0.16-nekocloud.1
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 2.0.15; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=; UPGRADE_RESOLVED_TAG="$1"; }}
fetch_release_files() {{ printf '2.0.16-nekocloud.1\n' > "$INSTALL_DIR/VERSION"; }}
prepare_arch_env() {{ :; }}
prepare_arm64_host() {{ :; }}
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
release_notes() {{ :; }}
compose() {{ return 1; }}
cmd_upgrade
''')
            self.assertNotEqual(result.returncode, 0)
            env = (root / ".env").read_text()
            self.assertEqual(env, "PORT=8787\n")
            self.assertEqual((root / "VERSION").read_text(), "2.0.15\n")

    def test_failed_migration_prefetch_restores_image_and_preserves_old_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "docker-compose.yml").write_text("services: {}\n")
            (root / ".env").write_text("VM2API_IMAGE_TAG=v1.5.160\n")
            (root / "VERSION").write_text("1.5.160\n")
            result = run_defs(f'''
INSTALL_DIR="{tmp}"
TARGET_VERSION=v2.0.16-nekocloud.1
AUTO_MIGRATE=1
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 1.5.160; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=migrate_pg; UPGRADE_RESOLVED_TAG="$1"; }}
fetch_file() {{ cp "{INSTALLER.parent / 'replace-db-to-pg.sh'}" "$3"; }}
fetch_release_files() {{ printf '2.0.16-nekocloud.1\n' > "$INSTALL_DIR/VERSION"; }}
prepare_arch_env() {{ :; }}
prepare_arm64_host() {{ :; }}
compose() {{ touch "$INSTALL_DIR/prefetch"; return 1; }}
cmd_upgrade
''')
            self.assertNotEqual(result.returncode, 0)
            self.assertTrue((root / "prefetch").exists())
            env = (root / ".env").read_text()
            self.assertEqual(env, "VM2API_IMAGE_TAG=v1.5.160\n")
            self.assertEqual((root / "VERSION").read_text(), "1.5.160\n")

    def test_upgrade_replaces_installed_helper_without_bound_sqlite_recovery(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            deploy = root / "deploy"
            deploy.mkdir()
            old = deploy / "replace-db-to-pg.sh"
            old.write_text("# VM2API_UPGRADE_SNAPSHOT_PROTOCOL=1\n# VM2API_BOUND_SQLITE_ROLLBACK=1\n")
            for downloaded, should_accept in ((old, False), (INSTALLER.parent / old.name, True)):
                with self.subTest(should_accept=should_accept):
                    result = run_defs(f'''
INSTALL_DIR="{root}"
TMPDIR="{root}"
UPGRADE_SQLITE_ACTION=migrate_pg
fetch_file() {{ cp "{downloaded}" "$3"; }}
trap finish_upgrade_snapshot EXIT
snapshot_upgrade_state v2.0.16
cmp "$UPGRADE_SNAPSHOT_DIR/migrate.sh" "{INSTALLER.parent / old.name}"
''')
                    self.assertEqual(result.returncode == 0, should_accept, result.stderr)
                    if not should_accept:
                        self.assertIn("不支持绑定原数据库", result.stderr)

    def test_upgrade_snapshot_restores_failed_preparation_and_failed_start(self):
        for scenario in ("prepare", "start", "start_changed", "start_unknown", "success", "no_start"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                original = {".env": "PORT=8787\n", "VERSION": "2.0.15\n", "docker-compose.yml": "old compose\n"}
                for name, content in original.items():
                    (root / name).write_text(content)
                trace = root / "trace"
                result = run_defs(f'''
INSTALL_DIR="{tmp}"
TMPDIR="{tmp}"
TARGET_VERSION=v2.0.16
NO_START={int(scenario == "no_start")}
SYNC_WRAP=0
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 2.0.15; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=; UPGRADE_RESOLVED_TAG="$1"; }}
fetch_release_files() {{ printf "new compose\n" > "$INSTALL_DIR/docker-compose.yml"; printf "2.0.16\n" > "$INSTALL_DIR/VERSION"; }}
prepare_arch_env() {{ :; }}
prepare_arm64_host() {{ [ "{scenario}" != prepare ]; }}
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
release_notes() {{ :; }}
need_local_pg() {{ return 1; }}
need_local_redis() {{ return 1; }}
resolve_local_db_ports() {{ :; }}
docker() {{
  if [ "$1" = ps ]; then printf '["custom-project-cid","%s"]\n' "$INSTALL_DIR"; return; fi
  if [ "$1" = exec ]; then [ "$2" = custom-project-cid ] && echo postgres; return; fi
  [ "${{!#}}" = custom-project-cid ] || return 1
  if [ "$2" = --type ]; then echo '[{{"Config":{{"Env":["VM2API_DB_DRIVER=postgres","DATABASE_HOST=localhost"]}}}}]'; return; fi
  if [ "{scenario}" = start_unknown ]; then return 1; elif [ "{scenario}" = start_changed ] && [ -f "{tmp}/failed" ]; then echo 'new-container 2026-01-02'; else echo 'old-container 2026-01-01'; fi; }}
compose() {{ if [ "$1" = config ]; then echo '{{"services":{{"vm2api":{{"environment":{{"VM2API_DB_DRIVER":"postgres","DATABASE_HOST":"localhost"}}}}}}}}'; return; fi; printf '%s\n' "$*" >> "{trace}"; if [ "$*" = 'ps -a -q vm2api' ]; then echo custom-project-cid; elif [[ "{scenario}" == start* ]] && [ "$1" = up ] && [ ! -f "{tmp}/failed" ]; then touch "{tmp}/failed"; return 1; fi; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
prepare_gemini_host() {{ :; }}
run_upgrade_vm_maintain() {{ :; }}
print_login_banner() {{ :; }}
cmd_upgrade
''')
                self.assertEqual(result.returncode == 0, scenario in ("success", "no_start"), result.stderr + result.stdout)
                if scenario in ("prepare", "start"):
                    for name, content in original.items():
                        self.assertEqual((root / name).read_text(), content, name)
                    if scenario == "start":
                        self.assertEqual(trace.read_text().splitlines().count("up -d --no-deps vm2api"), 2)
                    else:
                        self.assertFalse(trace.exists())
                else:
                    self.assertEqual((root / "VERSION").read_text(), "2.0.16\n")
                    self.assertEqual((root / "docker-compose.yml").read_text(), "new compose\n")
                    if scenario == "no_start":
                        self.assertFalse(trace.exists())
                    if scenario in ("start_changed", "start_unknown"):
                        snapshots = list(root.glob("vm2api-upgrade.*"))
                        self.assertEqual(len(snapshots), 1)
                        self.assertEqual((snapshots[0] / "VERSION").read_text(), "2.0.15\n")
                        self.assertEqual(trace.read_text().splitlines().count("up -d --no-deps vm2api"), 1)

    def test_failed_source_upgrade_restores_checkout_and_modified_compose(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()
            git("init", "-q")
            git("config", "user.email", "test@example.com")
            git("config", "user.name", "Test")
            (root / "docker-compose.yml").write_text("tracked compose\n")
            (root / "VERSION").write_text("2.0.15\n")
            git("add", "VERSION", "docker-compose.yml")
            git("commit", "-qm", "old")
            original_head, original_branch = git("rev-parse", "HEAD"), git("branch", "--show-current")
            (root / "VERSION").write_text("2.0.16\n")
            (root / "docker-compose.yml").write_text("new compose\n")
            git("commit", "-qam", "new")
            target_head = git("rev-parse", "HEAD")
            git("reset", "--hard", original_head)
            (root / "docker-compose.yml").write_text("custom compose\n")
            (root / ".env").write_text("PORT=8787\n")
            result = run_defs(f'''
INSTALL_DIR="{tmp}"
TARGET_VERSION=v2.0.16
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 2.0.15; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=; UPGRADE_RESOLVED_TAG="$1"; }}
checkout_tag() {{ SOURCE_UPGRADE_TARGET={target_head}; git -C "$INSTALL_DIR" checkout -fq --detach {target_head}; }}
prepare_arch_env() {{ :; }}
prepare_arm64_host() {{ return 1; }}
release_notes() {{ :; }}
cmd_upgrade
''')
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(git("rev-parse", "HEAD"), original_head, result.stdout + result.stderr)
            self.assertEqual(git("branch", "--show-current"), original_branch)
            self.assertEqual((root / "docker-compose.yml").read_text(), "custom compose\n")
            self.assertEqual((root / "VERSION").read_text(), "2.0.15\n")
            self.assertEqual((root / ".env").read_text(), "PORT=8787\n")

    def test_incomplete_snapshot_never_restores_or_deletes_original_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in (".env", "VERSION", "docker-compose.yml"):
                (root / name).write_text(name)
            result = run_defs(f'''
INSTALL_DIR="{tmp}"
UPGRADE_SQLITE_ACTION=
cp() {{ case "$*" in *VERSION*) return 1 ;; esac; command cp "$@"; }}
trap finish_upgrade_snapshot EXIT
snapshot_upgrade_state v2.0.16
''')
            self.assertNotEqual(result.returncode, 0)
            for name in (".env", "VERSION", "docker-compose.yml"):
                self.assertEqual((root / name).read_text(), name)

    def test_checkout_fetches_exact_tag_from_selected_repo_and_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".git").mkdir()
            for failure in (False, True):
                trace = root / "trace"
                trace.write_text("")
                result = run_defs(f'''
INSTALL_DIR="{tmp}"
GITHUB_REPO=example/fork
ensure_git_safe() {{ :; }}
source_upgrade_begin() {{ SOURCE_UPGRADE_SNAPSHOT=; SOURCE_UPGRADE_READY=0; }}
source_staged_checkout_safe() {{ :; }}
source_environment_checkout_safe() {{ :; }}
git() {{ printf '%s\\n' "$*" >> "{trace}"; case "$1" in fetch) return {1 if failure else 0} ;; rev-parse) echo abc123 ;; esac; }}
checkout_tag v2.0.16-nekocloud.1
''')
                self.assertEqual(result.returncode, int(failure), result.stderr)
                calls = trace.read_text().splitlines()
                self.assertEqual(calls[0], "fetch --no-tags https://github.com/example/fork.git refs/tags/v2.0.16-nekocloud.1")
                self.assertEqual(len(calls), 1 if failure else 6)
                if not failure:
                    self.assertEqual(calls[-1], "checkout --no-overwrite-ignore --detach abc123")

    def test_unreachable_tag_and_checkout_conflict_preserve_index_and_worktree(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()
            git("init", "-q")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "test@example.com")
            routing = root / "routing.json"
            routing.write_text("upstream defaults\n")
            git("add", "routing.json")
            git("commit", "-qm", "defaults")
            old_head, branch = git("rev-parse", "HEAD"), git("branch", "--show-current")
            routing.write_text("updated upstream defaults\n")
            git("commit", "-qam", "target")
            git("tag", "v2.0.16")
            git("reset", "--hard", old_head)
            routing.write_text("staged operator config\n")
            git("add", "routing.json")
            routing.write_text("working operator config\n")
            for tag in ("v2.0.17", "v2.0.16"):
                with self.subTest(tag=tag):
                    result = run_defs(f'''
INSTALL_DIR="{root}"
GITHUB_REPO=fixture/releases
ensure_git_safe() {{ :; }}
UPGRADE_SQLITE_ACTION=normal
trap finish_upgrade_snapshot EXIT
snapshot_upgrade_state {tag}
checkout_tag {tag}
''', {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{root.as_uri()}.insteadOf",
      "GIT_CONFIG_VALUE_0": "https://github.com/fixture/releases.git"})
                    self.assertNotEqual(result.returncode, 0, result.stderr)
                    self.assertEqual(git("rev-parse", "HEAD"), old_head)
                    self.assertEqual(git("branch", "--show-current"), branch)
                    self.assertEqual(git("show", ":routing.json"), "staged operator config")
                    self.assertEqual(routing.read_text(), "working operator config\n")

    def test_upgrade_snapshot_restores_linked_env_and_its_content(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config = root / "config/production.env"
            config.parent.mkdir()
            config.write_bytes(b"PORT=8787\n# keep original\n")
            config.chmod(0o640)
            link = root / ".env"
            link.symlink_to("config/production.env")
            result = run_defs(f'''
INSTALL_DIR="{root}"
UPGRADE_SQLITE_ACTION=normal
trap finish_upgrade_snapshot EXIT
snapshot_upgrade_state v2.0.16
env_set PORT 9999
test -L "$INSTALL_DIR/.env" && grep -q '^PORT=9999$' "$INSTALL_DIR/config/production.env" || exit 12
rm "$INSTALL_DIR/.env"
echo 'replacement' > "$INSTALL_DIR/.env"
exit 7
''')
            self.assertEqual(result.returncode, 7, result.stderr)
            self.assertEqual(os.readlink(link), "config/production.env")
            self.assertEqual(config.read_bytes(), b"PORT=8787\n# keep original\n")
            self.assertEqual(config.stat().st_mode & 0o777, 0o640)

    def test_changelog_shows_only_releases_including_numeric_fork_revisions(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "CHANGELOG.md"
            log.write_text("\n".join(f"## {v} — date\nnotes\n" for v in
                                     ("2.0.17", "2.0.16-nekocloud.10", "2.0.16-nekocloud.2", "2.0.16")))
            result = run_defs(f'print_changelog_slice "{log}" v2.0.16-nekocloud.2 v2.0.16-nekocloud.10')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.strip(), "## 2.0.16-nekocloud.10 — date\nnotes")

    def test_checkout_uses_selected_repository_without_replacing_same_local_tag(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args, cwd=None):
                return subprocess.run(["git", *args], cwd=cwd, check=True, text=True,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout.strip()
            upstream = root / "upstream"
            fork = root / "fork"
            for repo, value in ((upstream, "upstream"), (fork, "fork")):
                repo.mkdir()
                git("init", "-q", cwd=repo)
                git("config", "user.email", "test@example.com", cwd=repo)
                git("config", "user.name", "Test", cwd=repo)
                (repo / "source").write_text(value)
                git("add", "source", cwd=repo)
                git("commit", "-qm", value, cwd=repo)
                git("tag", "v2.0.16", cwd=repo)
            install = root / "install"
            git("clone", "-q", str(upstream), str(install))
            env = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{fork.as_uri()}.insteadOf",
                   "GIT_CONFIG_VALUE_0": "https://github.com/example/fork.git"}
            result = run_defs(f'''
INSTALL_DIR="{install}"
GITHUB_REPO=example/fork
ensure_git_safe() {{ :; }}
checkout_tag v2.0.16
''', env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((install / "source").read_text(), "fork")
            self.assertEqual(git("rev-parse", "HEAD", cwd=install), git("rev-parse", "HEAD", cwd=fork))
            self.assertEqual(git("rev-parse", "v2.0.16", cwd=install), git("rev-parse", "HEAD", cwd=upstream))


if __name__ == "__main__":
    unittest.main()
