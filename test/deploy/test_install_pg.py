"""Behavioral tests for PostgreSQL install.sh, install-pg.sh, and replace-db-to-pg.sh flows."""

from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import unittest


REPO_ROOT = Path(__file__).resolve().parents[2]
INSTALLER = REPO_ROOT / "deploy" / "install.sh"
INSTALL_PG = REPO_ROOT / "deploy" / "install-pg.sh"
REPLACE_PG = REPO_ROOT / "deploy" / "replace-db-to-pg.sh"

DEFINITIONS, DISPATCH, _ = INSTALLER.read_text(encoding="utf-8").partition('\nCOMMAND="install"\n')
if not DISPATCH:
    raise RuntimeError("Installer command dispatch marker not found")


def run_defs(body: str, extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = os.environ.copy()
    env.update(extra_env or {})
    return subprocess.run(
        ["bash", "-s"],
        input=DEFINITIONS + "\n" + body,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )


def make_exe(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def record_sqlite_source(backup: Path, database: Path) -> None:
    info = database.stat()
    (backup / "sqlite-source-path").write_text(f"{database.resolve()}\n")
    (backup / "sqlite-source-id").write_text(f"{info.st_dev}:{info.st_ino}\n")


class CragOsSyncFailureTests(unittest.TestCase):
    def test_default_crag_update_continues_when_os_asset_sync_fails(self):
        res = run_defs(
            "HOST_ARCH=amd64\nrefresh_kvm_runner_images() { :; }\n"
            "sync_crag_debian13_os() { return 1; }\ncmd_update_crag() { echo CRAG_UPDATED; }\n"
            "update_default_crag\necho \"rc=$?\"\n"
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("CRAG_UPDATED", res.stdout)
        self.assertIn("rc=0", res.stdout)
        self.assertIn("crag-os-sync", res.stdout + res.stderr)

    def test_loopback_port_probe_ignores_listener_on_other_interface(self):
        res = run_defs(
            'ss() { printf "LISTEN 0 128 192.168.1.20:6380 0.0.0.0:*\\n"; }\n'
            'python3() { return 1; }\n'
            'if is_local_port_busy 6380; then echo BUSY; else echo FREE; fi\n'
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), "FREE")

    def test_dual_redis_rejects_busy_state_redis_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text(
                "VM2API_REDIS_PORT=6379\nVM2API_REDIS_STATE_PORT=6380\n", encoding="utf-8"
            )
            (Path(tmp) / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            res = run_defs(
                f'INSTALL_DIR="{tmp}"\n'
                'docker() { [ "$1" = info ] && return 0; return 0; }\n'
                'is_local_port_busy() { [ "$1" = 6380 ]; }\n'
                'container_owns_port() { return 1; }\n'
                'REDIS_PORT_EXPLICIT=0\n'
                'resolve_local_db_ports 0 1 1\n'
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("状态 Redis 指定端口", res.stderr)

    def test_explicit_crag_os_sync_command_still_reports_failure(self):
        res = run_defs(
            "need_root() { :; }\nresolve_host_arch() { HOST_ARCH=amd64; }\n"
            "sync_crag_debian13_os() { return 1; }\ncmd_sync_crag_os || echo \"rc=$?\"\n"
        )
        self.assertIn("rc=1", res.stdout)


class InstallPgEnvAndComposeTests(unittest.TestCase):
    def test_dual_redis_port_autoselection_skips_state_redis_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text(
                "VM2API_REDIS_PORT=6379\nVM2API_REDIS_STATE_PORT=6380\n", encoding="utf-8"
            )
            (Path(tmp) / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            res = run_defs(
                f'INSTALL_DIR="{tmp}"\n'
                'docker() { [ "$1" = info ] && return 0; return 0; }\n'
                'is_local_port_busy() { [ "$1" = 6379 ]; }\n'
                'container_owns_port() { return 1; }\n'
                'REDIS_PORT_EXPLICIT=0\n'
                'resolve_local_db_ports 0 1 1\n'
                'env_get VM2API_REDIS_PORT\n'
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip().splitlines()[-1], "6381")

    def test_start_stack_starts_explicit_local_state_redis_with_external_primary(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env").write_text("REDIS_STATE_HOST=127.0.0.1\n", encoding="utf-8")
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
SERVICE_NAME=vm2api
NO_START=0
HOST_ARCH=amd64
install_mode() {{ echo image; }}
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
need_local_pg() {{ return 1; }}
need_local_redis() {{ return 1; }}
need_local_redis_state() {{ return 0; }}
resolve_local_db_ports() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
wait_local_service_ready() {{ :; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("up -d redis-state", trace.read_text(encoding="utf-8"))

    def test_keep_sqlite_rejects_pg_only_pin_before_selecting_release_assets(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "data").mkdir()
            (Path(tmp) / "data/kin.db").touch()
            res = run_defs('KEEP_SQLITE=1\nresolve_sqlite_upgrade_choice v2.0.17 image\n',
                           {"VM2API_DIR": tmp, "VM2API_SQLITE_LAST_TAG": "v2.0.16"})
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("VM2API_SQLITE_LAST_TAG", res.stderr)

    def test_env_set_preserves_query_ampersands_and_special_chars(self):
        with tempfile.TemporaryDirectory() as tmp:
            envf = Path(tmp) / ".env"
            envf.write_text("DATABASE_URL=old\nKEEP=1\n", encoding="utf-8")
            dsn = "postgresql://vm2api:p@ss&w|rd@db.example.com:5432/vm2api?sslmode=require&connect_timeout=10"
            res = run_defs(
                f'INSTALL_DIR="{tmp}"\nenv_set DATABASE_URL "$TEST_DSN"\nenv_get DATABASE_URL\n',
                extra_env={"TEST_DSN": dsn},
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), dsn)
            self.assertIn("KEEP=1", envf.read_text(encoding="utf-8"))

    def test_sqlite_upgrade_starts_only_vm2api_with_no_deps(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("VM2API_DB_DRIVER=\nPORT=8787\n", encoding="utf-8")
            (Path(tmp) / "data").mkdir()
            (Path(tmp) / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
HOST_ARCH=amd64
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
resolve_local_db_ports() {{ :; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
ensure_env
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(calls, ["pull vm2api", "up -d --no-deps vm2api"])
            self.assertIn("VM2API_DB_DRIVER=sqlite", (Path(tmp) / ".env").read_text(encoding="utf-8"))

    def test_external_database_url_and_no_redis_skip_local_containers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
HOST_ARCH=amd64
DATABASE_URL_ARG="postgresql://u:p@cloud.example.com:5432/vm2api?sslmode=require&app=vm2api"
NO_REDIS=1
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
resolve_local_db_ports() {{ :; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
ensure_env
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(calls, ["pull vm2api", "up -d --no-deps vm2api"])
            env_text = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("VM2API_DB_DRIVER=postgres", env_text)
            self.assertIn("VM2API_REDIS_DISABLED=1", env_text)
            self.assertIn("sslmode=require&app=vm2api", env_text)

    def test_local_pg_with_no_redis_starts_only_postgres_and_vm2api_no_deps(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
HOST_ARCH=amd64
NO_REDIS=1
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
resolve_local_db_ports() {{ :; }}
wait_local_service_ready() {{ echo "wait:$1" >> "{trace}"; return 0; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
ensure_env
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                calls,
                [
                    "pull postgres vm2api",
                    "up -d postgres",
                    "wait:postgres",
                    "up -d --no-deps vm2api",
                ],
            )

    def test_auto_migrate_defers_external_dsn_during_upgrade_to_protect_existing_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            (Path(tmp) / "data").mkdir()
            (Path(tmp) / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            body = f"""
INSTALL_DIR="{tmp}"
AUTO_MIGRATE=1
DATABASE_URL_ARG="postgresql://u:p@cloud.example.com:5432/vm2api?sslmode=require"
ensure_env
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("VM2API_DB_DRIVER=sqlite", env_text)
            self.assertNotIn("DATABASE_URL=postgresql://", env_text)

    def test_local_database_url_and_redis_url_still_start_local_containers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            (Path(tmp) / ".env").write_text(
                "VM2API_DB_DRIVER=postgres\n"
                "DATABASE_URL=postgresql://vm2api:secret@127.0.0.1:5432/vm2api?sslmode=disable\n"
                "REDIS_URL=redis://:secret@localhost:6379/0\n"
                "VM2API_REDIS_DISABLED=0\n",
                encoding="utf-8",
            )
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
HOST_ARCH=amd64
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
resolve_local_db_ports() {{ :; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(calls, ["pull", "up -d"])

    def test_local_data_wires_docker_compose_local_yml(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            (Path(tmp) / "docker-compose.local.yml").write_text("services: {}\n", encoding="utf-8")
            body = f"""
INSTALL_DIR="{tmp}"
LOCAL_DATA=1
PG_DATA_DIR_ARG="/mnt/data/pg"
REDIS_DATA_DIR_ARG="/mnt/data/redis"
ensure_env
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("COMPOSE_FILE=docker-compose.yml:docker-compose.local.yml", env_text)
            self.assertIn("VM2API_PG_DATA_DIR=/mnt/data/pg", env_text)
            self.assertIn("VM2API_REDIS_DATA_DIR=/mnt/data/redis", env_text)
            self.assertIn("VM2API_REDIS_STATE_DATA_DIR=/mnt/data/redis-state", env_text)

    def test_ensure_env_sets_default_dual_redis_state_port(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            res = run_defs(f'INSTALL_DIR="{tmp}"\nensure_env\n')
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (Path(tmp) / ".env").read_text(encoding="utf-8")
            self.assertIn("VM2API_REDIS_PORT=6379\n", env_text)
            self.assertIn("VM2API_REDIS_STATE_PORT=6380\n", env_text)

    def test_external_database_url_with_local_redis_starts_dual_redis_containers(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            trace = Path(tmp) / "compose.log"
            body = f"""
INSTALL_DIR="{tmp}"
HOST_ARCH=amd64
DATABASE_URL_ARG="postgresql://u:p@cloud.example.com:5432/vm2api?sslmode=require"
prepare_crag_host() {{ :; }}
prepare_docker_crag_apparmor() {{ :; }}
resolve_local_db_ports() {{ :; }}
wait_local_service_ready() {{ echo "wait:$1" >> "{trace}"; return 0; }}
wait_health() {{ :; }}
verify_db_runtime() {{ :; }}
refresh_slot_services() {{ :; }}
compose() {{ echo "$*" >> "{trace}"; return 0; }}
ensure_env
start_stack
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr)
            calls = trace.read_text(encoding="utf-8").splitlines()
            self.assertEqual(
                calls,
                [
                    "pull redis redis-state vm2api",
                    "up -d redis",
                    "wait:redis",
                    "up -d redis-state",
                    "wait:redis-state",
                    "up -d --no-deps vm2api",
                ],
            )

    def test_compose_files_enable_dual_redis_by_default(self):
        compose_text = (REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8")
        arm64_text = (REPO_ROOT / "docker-compose.arm64.yml").read_text(encoding="utf-8")
        local_text = (REPO_ROOT / "docker-compose.local.yml").read_text(encoding="utf-8")
        self.assertIn("${REDIS_CACHE_APPENDONLY:-no}", compose_text)
        self.assertIn("REDIS_STATE_HOST: ${REDIS_STATE_HOST:-127.0.0.1}", compose_text)
        self.assertIn("VM2API_REDIS_STATE_DISABLED:", compose_text)
        redis_state_section = compose_text.split("  redis-state:", 1)[1].split("  vm2api:", 1)[0]
        self.assertNotIn("profiles:", redis_state_section)
        vm2api_depends = compose_text.split("    depends_on:", 1)[1].split("    environment:", 1)[0]
        self.assertIn("redis-state:", vm2api_depends)
        self.assertIn("  redis-state:\n    platform: linux/arm64", arm64_text)
        self.assertIn("VM2API_REDIS_STATE_DATA_DIR", local_text)


class SourceUpgradeStateTests(unittest.TestCase):
    """Exercise release switching against real Git repositories, without Docker."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="vm2api source upgrade ")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.remote = self.base / "upstream"
        self.root = self.base / "installed"
        self.remote.mkdir()
        self.git(self.remote, "init", "-q", "-b", "production")
        self.git(self.remote, "config", "user.email", "fixture@invalid")
        self.git(self.remote, "config", "user.name", "Fixture")
        files = {
            ".gitignore": ".env\noperator.conf\n",
            ".dockerignore": "*.md\n",
            "Dockerfile": "FROM scratch\n",
            "VERSION": "1.2.6\n",
            "CHANGELOG.md": "release history\n",
            "docker-compose.build.yml": "old compose\n",
            "src/config/routing.json": "old routing\n",
            "src/config/claude-code-spec.json": "old Claude protocol\n",
            "src/config/agy-acp-spec.json": "old Gemini protocol\n",
        }
        for name, content in files.items():
            file = self.remote / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(content)
        self.git(self.remote, "add", ".")
        self.git(self.remote, "commit", "-qm", "old release")
        self.old = self.git(self.remote, "rev-parse", "HEAD").strip()
        self.git(self.remote, "checkout", "--detach")
        for name, content in {
            "VERSION": "1.2.7\n",
            "docker-compose.build.yml": "new compose\n",
            "src/config/claude-code-spec.json": "new Claude protocol\n",
            "src/config/agy-acp-spec.json": "new Gemini protocol\n",
        }.items():
            (self.remote / name).write_text(content)
        self.git(self.remote, "commit", "-qam", "new release")
        self.target = self.git(self.remote, "rev-parse", "HEAD").strip()
        self.git(self.remote, "tag", "v1.2.7")
        self.git(self.remote, "checkout", "production")
        self.git(self.base, "clone", "-q", str(self.remote), str(self.root))
        self.git(self.root, "config", f"url.{self.remote}.insteadOf", "https://github.com/dofastted/vm2api.git")
        (self.root / ".env").write_text("KEEP=operator\n")
        self.trace = self.base / "compose.log"
        self.scratch = self.base / "snapshots"
        self.scratch.mkdir()

    @staticmethod
    def git(root, *args):
        return subprocess.run(
            ["git", "-C", str(root), *args], check=True, text=True,
            capture_output=True, timeout=15,
        ).stdout

    def upgrade(self, body="checkout_tag v1.2.7\nstart_stack\n", **env):
        return run_defs(
            """
INSTALL_DIR="$TEST_INSTALL_DIR"
HOST_ARCH=amd64
ensure_git_safe() { :; }
prepare_crag_host() { :; }
prepare_docker_crag_apparmor() { :; }
resolve_local_db_ports() { :; }
wait_local_service_ready() { :; }
wait_health() { :; }
verify_db_runtime() { :; }
refresh_slot_services() { :; }
need_local_pg() { return "${TEST_LOCAL_PG:-1}"; }
need_local_redis() { return "${TEST_LOCAL_REDIS:-1}"; }
compose() {
  printf '%s\\n' "$*" >> "$TEST_COMPOSE_LOG"
  if [ "$1" = build ]; then
    [ -f Dockerfile.dockerignore ] || return 3
    if [ "${TEST_STAGE_DURING_BUILD:-0}" = 1 ]; then
      printf 'old compose\\n' > docker-compose.build.yml
      git add docker-compose.build.yml
      return 1
    fi
    return "${TEST_FAIL_BUILD:-0}"
  fi
  return "${TEST_FAIL_UP:-0}"
}
""" + body,
            {
                "TEST_INSTALL_DIR": str(self.root), "TEST_COMPOSE_LOG": str(self.trace),
                "TMPDIR": str(self.scratch), "VM2API_GITHUB_REPO": "dofastted/vm2api",
                **env,
            },
        )

    def calls(self):
        return self.trace.read_text().splitlines() if self.trace.exists() else []

    def test_release_fetch_preserves_local_tags_and_nonconflicting_staged_edits(self):
        self.git(self.root, "tag", "-f", "v1.2.7", self.old)
        (self.root / "src/config/routing.json").write_text("operator routing\n")
        self.git(self.root, "add", "src/config/routing.json")
        res = self.upgrade()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.7").strip(), self.old)
        self.assertEqual(self.git(self.root, "diff", "--cached", "--name-only").strip(), "src/config/routing.json")
        self.assertEqual((self.root / "src/config/agy-acp-spec.json").read_text(), "new Gemini protocol\n")
        self.assertEqual((self.root / ".dockerignore").read_text(), "*.md\n")
        self.assertFalse((self.root / "Dockerfile.dockerignore").exists())
        self.assertEqual(self.calls(), ["build vm2api", "up -d --no-build --no-deps vm2api"])

    def test_staged_edit_identical_to_target_is_not_consumed(self):
        (self.root / "docker-compose.build.yml").write_text("new compose\n")
        self.git(self.root, "add", "docker-compose.build.yml")
        res = self.upgrade()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD").strip(), self.old)
        self.assertEqual(self.git(self.root, "show", ":docker-compose.build.yml"), "new compose\n")
        self.assertEqual(self.git(self.root, "diff", "--cached", "--name-only").strip(), "docker-compose.build.yml")
        self.assertEqual(self.calls(), [])

    def test_failed_build_restores_branch_environment_and_staging(self):
        (self.root / "src/config/routing.json").write_text("operator routing\n")
        self.git(self.root, "add", "src/config/routing.json")
        (self.root / ".env").rename(self.root / "operator.env")
        (self.root / ".env").symlink_to("operator.env")
        res = self.upgrade("checkout_tag v1.2.7\nenv_set KEEP prepared\nstart_stack\n", TEST_FAIL_BUILD="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.git(self.root, "branch", "--show-current").strip(), "production")
        self.assertEqual((self.root / "VERSION").read_text(), "1.2.6\n")
        self.assertTrue((self.root / ".env").is_symlink())
        self.assertEqual((self.root / ".env").read_text(), "KEEP=operator\n")
        self.assertEqual(self.git(self.root, "diff", "--cached", "--name-only").strip(), "src/config/routing.json")
        self.assertEqual(self.calls(), ["build vm2api"])
        self.assertFalse((self.root / "Dockerfile.dockerignore").exists())
        self.assertEqual(list(self.scratch.iterdir()), [])

    def release_changing_routing(self):
        """Publish v1.2.8, a release that also changes the panel-written routing.json."""
        self.git(self.remote, "checkout", "-q", "--detach", self.target)
        (self.remote / "src/config/routing.json").write_text("new routing\n")
        self.git(self.remote, "commit", "-qam", "release that changes routing")
        self.git(self.remote, "tag", "v1.2.8")
        self.git(self.remote, "checkout", "-q", "production")

    def test_operator_routing_edit_survives_a_release_that_changes_it(self):
        self.release_changing_routing()
        (self.root / "src/config/routing.json").write_text("operator routing\n")
        res = self.upgrade("checkout_tag v1.2.8\nstart_stack\n")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.root / "src/config/routing.json").read_text(), "operator routing\n")
        self.assertEqual((self.root / "src/config/agy-acp-spec.json").read_text(), "new Gemini protocol\n")
        self.assertEqual((self.root / "VERSION").read_text(), "1.2.7\n")
        self.assertIn("src/config/routing.json", res.stderr + res.stdout)

    def test_unedited_routing_follows_a_release_that_changes_it(self):
        self.release_changing_routing()
        res = self.upgrade("checkout_tag v1.2.8\nstart_stack\n")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual((self.root / "src/config/routing.json").read_text(), "new routing\n")

    def test_failed_build_restores_an_operator_routing_edit_the_release_changed(self):
        self.release_changing_routing()
        (self.root / "src/config/routing.json").write_text("operator routing\n")
        res = self.upgrade("checkout_tag v1.2.8\nstart_stack\n", TEST_FAIL_BUILD="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.git(self.root, "branch", "--show-current").strip(), "production")
        self.assertEqual((self.root / "VERSION").read_text(), "1.2.6\n")
        self.assertEqual((self.root / "src/config/routing.json").read_text(), "operator routing\n")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_failed_recreation_keeps_target_source(self):
        res = self.upgrade(TEST_FAIL_UP="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.calls(), ["build vm2api", "up -d --no-build --no-deps vm2api"])
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_full_local_stack_keeps_full_project_scope(self):
        res = self.upgrade(TEST_LOCAL_PG="0", TEST_LOCAL_REDIS="0")
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), ["build", "up -d --no-build"])

    def test_newly_staged_edit_prevents_destructive_rollback(self):
        res = self.upgrade(TEST_STAGE_DURING_BUILD="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(self.git(self.root, "rev-parse", "HEAD").strip(), self.target)
        self.assertEqual(self.git(self.root, "show", ":docker-compose.build.yml"), "old compose\n")
        self.assertEqual(self.git(self.root, "diff", "--cached", "--name-only").strip(), "docker-compose.build.yml")
        self.assertEqual(self.calls(), ["build vm2api"])
        self.assertTrue(list(self.scratch.iterdir()))

    def test_gitfile_checkout_is_treated_as_source(self):
        (self.root / ".git").rename(self.root / ".git-real")
        (self.root / ".git").write_text("gitdir: .git-real\n")
        res = self.upgrade()
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(self.calls(), ["build vm2api", "up -d --no-build --no-deps vm2api"])

    def test_locally_edited_protocol_specs_are_rejected(self):
        spec = self.root / "src/config/agy-acp-spec.json"
        spec.write_text("operator protocol\n")
        res = self.upgrade()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(spec.read_text(), "operator protocol\n")
        self.assertEqual(self.git(self.root, "branch", "--show-current").strip(), "production")
        self.assertEqual(self.calls(), [])

    def test_ignored_file_collision_is_not_overwritten(self):
        self.git(self.remote, "checkout", "--detach", self.target)
        (self.remote / "operator.conf").write_text("release file\n")
        self.git(self.remote, "add", "-f", "operator.conf")
        self.git(self.remote, "commit", "-qm", "introduce file")
        self.git(self.remote, "tag", "-f", "v1.2.7")
        (self.root / "operator.conf").write_text("operator secret\n")
        res = self.upgrade()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual((self.root / "operator.conf").read_text(), "operator secret\n")
        self.assertEqual(self.git(self.root, "branch", "--show-current").strip(), "production")
        self.assertEqual(self.calls(), [])

    def test_release_cannot_replace_the_active_env_symlink_target(self):
        (self.root / ".env").unlink()
        (self.root / ".env").symlink_to("src/config/agy-acp-spec.json")
        res = self.upgrade()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual((self.root / ".env").read_text(), "old Gemini protocol\n")
        self.assertEqual(self.git(self.root, "branch", "--show-current").strip(), "production")
        self.assertEqual(self.calls(), [])


class InstallPgWrapperRoutingTests(unittest.TestCase):
    def run_wrapper(self, setup_dir: Path, extra_args: list[str]) -> list[str]:
        with tempfile.TemporaryDirectory() as wrapper_dir:
            wdir = Path(wrapper_dir)
            shutil.copy2(INSTALL_PG, wdir / "install-pg.sh")
            out_file = wdir / "invoked.txt"
            make_exe(
                wdir / "install.sh",
                f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "{out_file}"\n',
            )
            res = subprocess.run(
                ["bash", str(wdir / "install-pg.sh"), "--dir", str(setup_dir), *extra_args],
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            return out_file.read_text(encoding="utf-8").splitlines()

    def test_routes_fresh_existing_sqlite_systemd_and_maintenance_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            # 1. Fresh host -> install --db postgres
            self.assertEqual(
                self.run_wrapper(d, ["--no-redis"]),
                ["install", "--db", "postgres", "--dir", str(d), "--no-redis"],
            )
            # 2. Existing SQLite systemd host (no docker-compose.yml) -> db-migrate
            (d / "data").mkdir()
            (d / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            self.assertEqual(
                self.run_wrapper(d, ["--yes"]),
                ["db-migrate", "--dir", str(d), "--yes"],
            )
            # 3. Existing SQLite Docker Compose host -> upgrade --auto-migrate
            (d / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            self.assertEqual(
                self.run_wrapper(d, ["--yes"]),
                ["upgrade", "--auto-migrate", "--dir", str(d), "--yes"],
            )
            # 4. Already migrated PostgreSQL Docker host -> upgrade --db postgres
            (d / ".env").write_text("VM2API_DB_DRIVER=postgres\n", encoding="utf-8")
            self.assertEqual(
                self.run_wrapper(d, []),
                ["upgrade", "--db", "postgres", "--dir", str(d)],
            )
            # 5. Rollback & status
            self.assertEqual(self.run_wrapper(d, ["--rollback"]), ["db-rollback", "--dir", str(d)])
            self.assertEqual(self.run_wrapper(d, ["--status"]), ["db-status", "--dir", str(d)])
            self.assertEqual(
                self.run_wrapper(d, ["--check-deps"]),
                ["db-migrate", "--dir", str(d), "--check-deps"],
            )
            self.assertEqual(
                self.run_wrapper(d, ["--preflight"]),
                ["db-migrate", "--dir", str(d), "--preflight"],
            )

    def test_routes_systemd_host_with_leftover_docker_compose_to_db_migrate(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            wrapper_dir = Path(tmp) / "wrapper"
            (d / "data").mkdir(parents=True)
            (d / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            # Leftover docker-compose.yml co-existing on a live systemd/overlay host
            (d / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
            fake_bin.mkdir()
            wrapper_dir.mkdir()

            make_exe(
                fake_bin / "systemctl",
                "#!/usr/bin/env bash\nif [ \"$1\" = \"is-active\" ] || [ \"$1\" = \"is-enabled\" ]; then exit 0; fi\nexit 0\n",
            )
            make_exe(
                fake_bin / "docker",
                "#!/usr/bin/env bash\n# Only slot containers running, no vm2api control container\necho 'kin-01'\n",
            )
            shutil.copy2(INSTALL_PG, wrapper_dir / "install-pg.sh")
            out_file = wrapper_dir / "invoked.txt"
            make_exe(
                wrapper_dir / "install.sh",
                f'#!/usr/bin/env bash\nprintf "%s\\n" "$@" > "{out_file}"\n',
            )
            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            env["VM2API_SYSTEMD_DROPIN_DIR"] = str(Path(tmp) / "dropin")

            # Unmigrated SQLite on systemd + leftover docker-compose.yml -> MUST route to db-migrate (not Docker upgrade!)
            res = subprocess.run(
                ["bash", str(wrapper_dir / "install-pg.sh"), "--dir", str(d), "--yes"],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(out_file.read_text(encoding="utf-8").splitlines(), ["db-migrate", "--dir", str(d), "--yes"])

            # Once migrated via .env.postgres -> routes to db-status (never Docker upgrade!)
            (d / ".env.postgres").write_text("VM2API_DB_DRIVER=postgres\n", encoding="utf-8")
            res2 = subprocess.run(
                ["bash", str(wrapper_dir / "install-pg.sh"), "--dir", str(d)],
                env=env,
                capture_output=True,
                text=True,
                timeout=10,
            )
            self.assertEqual(res2.returncode, 0, res2.stderr)
            self.assertEqual(out_file.read_text(encoding="utf-8").splitlines(), ["db-status", "--dir", str(d)])


class ReplaceDbToPgPreflightTests(unittest.TestCase):
    def test_systemd_missing_pg_npm_deps_aborts_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            (root / "src" / "lib" / "db" / "pg").mkdir(parents=True)
            (root / "src" / "lib" / "db" / "pg" / "config.mjs").write_text("export {}\n", encoding="utf-8")
            (root / "src" / "lib" / "db" / "pg" / "pg-sync-db.mjs").write_text(
                "export const CODE = 'PG_SYNC_PROTOCOL_ERROR'\n", encoding="utf-8"
            )
            (root / "data").mkdir(parents=True)
            (root / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            (root / "package.json").write_text('{"name":"vm2api","type":"module"}\n', encoding="utf-8")
            fake_bin.mkdir()

            stop_log = Path(tmp) / "systemctl.log"
            make_exe(fake_bin / "systemctl", f'#!/usr/bin/env bash\necho "$*" >> "{stop_log}"\nexit 0\n')
            for tool in ("curl", "openssl", "python3", "psql", "pg_dump", "pg_isready"):
                make_exe(fake_bin / tool, "#!/usr/bin/env bash\nexit 0\n")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            res = subprocess.run(
                [
                    "bash",
                    str(REPLACE_PG),
                    "--dir",
                    str(root),
                    "--mode",
                    "systemd",
                    "--database-url",
                    "postgresql://u:p@127.0.0.1:5432/vm2api",
                    "--no-redis",
                    "--no-install-deps",
                    "--yes",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("pg / ioredis", res.stderr + res.stdout)
            calls = stop_log.read_text(encoding="utf-8").splitlines() if stop_log.exists() else []
            mutating = [c for c in calls if c.split()[:1] in (["stop"], ["start"], ["restart"], ["daemon-reload"])]
            self.assertEqual(mutating, [], f"must never mutate systemd service when preflight fails: {mutating}")

    def test_systemd_missing_migrator_script_aborts_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            isolated_script = Path(tmp) / "replace-db-to-pg.sh"
            shutil.copy2(REPLACE_PG, isolated_script)
            (root / "src" / "lib" / "db" / "pg").mkdir(parents=True)
            (root / "src" / "lib" / "db" / "pg" / "config.mjs").write_text("export {}\n", encoding="utf-8")
            (root / "src" / "lib" / "db" / "pg" / "pg-sync-db.mjs").write_text(
                "export const CODE = 'PG_SYNC_PROTOCOL_ERROR'\n", encoding="utf-8"
            )
            (root / "data").mkdir(parents=True)
            (root / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            fake_bin.mkdir()

            stop_log = Path(tmp) / "systemctl.log"
            make_exe(fake_bin / "systemctl", f'#!/usr/bin/env bash\necho "$*" >> "{stop_log}"\nexit 0\n')
            for tool in ("curl", "openssl", "python3", "psql", "pg_dump", "pg_isready"):
                make_exe(fake_bin / tool, "#!/usr/bin/env bash\nexit 0\n")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            res = subprocess.run(
                [
                    "bash",
                    str(isolated_script),
                    "--dir",
                    str(root),
                    "--mode",
                    "systemd",
                    "--database-url",
                    "postgresql://u:p@127.0.0.1:5432/vm2api",
                    "--no-redis",
                    "--no-install-deps",
                    "--yes",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("migrate-sqlite-to-pg.mjs", res.stderr + res.stdout)
            calls = stop_log.read_text(encoding="utf-8").splitlines() if stop_log.exists() else []
            mutating = [c for c in calls if c.split()[:1] in (["stop"], ["start"], ["restart"], ["daemon-reload"])]
            self.assertEqual(mutating, [], f"must never mutate systemd service when migrator script is missing: {mutating}")

    def test_systemd_effective_env_reads_strangler_port_and_db_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            (root / "data").mkdir(parents=True)
            custom_db = root / "data" / "custom-kin.db"
            custom_db.write_text("sqlite", encoding="utf-8")
            # Stale .env has PORT=8787, while systemd strangler.conf overrides PORT=8788 & KIN_DB_PATH
            (root / ".env").write_text("PORT=8787\nVM2API_API_KEY=old-key\n", encoding="utf-8")
            fake_bin.mkdir()

            make_exe(
                fake_bin / "systemctl",
                f"""#!/usr/bin/env bash
if [ "$1" = "show" ]; then
  if [[ "$*" == *"--property=Environment "* ]] || [[ "$*" == *"--property=Environment"* && "$*" != *"EnvironmentFiles"* ]]; then
    echo "PORT=8788 HOST=127.0.0.1 KIN_API_KEY=real-systemd-key KIN_DB_PATH={custom_db}"
  fi
  exit 0
fi
exit 0
""",
            )
            curl_log = Path(tmp) / "curl.log"
            make_exe(fake_bin / "curl", f'#!/usr/bin/env bash\necho "$*" >> "{curl_log}"\nexit 0\n')
            make_exe(fake_bin / "docker", "#!/usr/bin/env bash\nexit 0\n")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            res = subprocess.run(
                ["bash", str(REPLACE_PG), "--dir", str(root), "--mode", "systemd", "--status"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(str(custom_db), res.stdout)
            self.assertIn("http://127.0.0.1:8788/health", res.stdout)
            self.assertIn("127.0.0.1:8788/health", curl_log.read_text(encoding="utf-8"))

    def test_systemd_unsafe_pg_sync_db_aborts_before_stopping_service(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            (root / "src" / "lib" / "db" / "pg").mkdir(parents=True)
            (root / "src" / "lib" / "db" / "pg" / "config.mjs").write_text("export {}\n", encoding="utf-8")
            # Legacy pg-sync-db.mjs missing #1905 id-correlation fix
            (root / "src" / "lib" / "db" / "pg" / "pg-sync-db.mjs").write_text(
                "export class PgSyncDb {}\n", encoding="utf-8"
            )
            (root / "data").mkdir(parents=True)
            (root / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            fake_bin.mkdir()

            stop_log = Path(tmp) / "systemctl.log"
            make_exe(fake_bin / "systemctl", f'#!/usr/bin/env bash\necho "$*" >> "{stop_log}"\nexit 0\n')
            for tool in ("curl", "openssl", "python3", "psql", "pg_dump", "pg_isready"):
                make_exe(fake_bin / tool, "#!/usr/bin/env bash\nexit 0\n")

            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            res = subprocess.run(
                [
                    "bash",
                    str(REPLACE_PG),
                    "--dir",
                    str(root),
                    "--mode",
                    "systemd",
                    "--database-url",
                    "postgresql://u:p@127.0.0.1:5432/vm2api",
                    "--no-redis",
                    "--no-install-deps",
                    "--yes",
                ],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertNotEqual(res.returncode, 0)
            self.assertIn("1.4.227", res.stderr + res.stdout)
            calls = stop_log.read_text(encoding="utf-8").splitlines() if stop_log.exists() else []
            mutating = [c for c in calls if c.split()[:1] in (["stop"], ["start"], ["restart"], ["daemon-reload"])]
            self.assertEqual(mutating, [], f"must not stop service when pg-sync-db.mjs lacks #1905 fix: {mutating}")

            status_res = subprocess.run(
                ["bash", str(REPLACE_PG), "--dir", str(root), "--mode", "systemd", "--status"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(status_res.returncode, 0, status_res.stderr)
            self.assertIn("UNSAFE", status_res.stdout)

    def test_v2_native_async_pg_layout_without_pg_sync_db_passes_safety_gate(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            fake_bin = Path(tmp) / "bin"
            (root / "src" / "lib" / "db" / "pg").mkdir(parents=True)
            (root / "src" / "lib" / "db" / "pg" / "config.mjs").write_text("export {}\n", encoding="utf-8")
            (root / "src" / "lib" / "db" / "pg" / "pg-pool.mjs").write_text("export {}\n", encoding="utf-8")
            (root / "data").mkdir(parents=True)
            (root / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            fake_bin.mkdir()
            for tool in ("curl", "openssl", "python3", "psql", "pg_dump", "pg_isready", "systemctl"):
                make_exe(fake_bin / tool, "#!/usr/bin/env bash\nexit 0\n")
            env = os.environ.copy()
            env["PATH"] = f"{fake_bin}:{env.get('PATH', '')}"
            status_res = subprocess.run(
                ["bash", str(REPLACE_PG), "--dir", str(root), "--mode", "systemd", "--status"],
                env=env,
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(status_res.returncode, 0, status_res.stderr)
            self.assertIn("native-async", status_res.stdout)
            self.assertNotIn("UNSAFE", status_res.stdout)

    def test_install_upgrade_sqlite_choice_keep_migrate_and_arm64_data_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            (root / ".local" / "arm64" / "data").mkdir(parents=True)
            (root / ".local" / "arm64" / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            (root / ".env").write_text("COMPOSE_FILE=docker-compose.yml:docker-compose.arm64.yml\n", encoding="utf-8")

            # 1. Non-interactive upgrade targeting v2.0.0 without explicit choice fails closed
            fail_res = run_defs(
                f"""
INSTALL_DIR="{root}"
HOST_ARCH=arm64
is_interactive() {{ return 1; }}
resolve_sqlite_upgrade_choice v2.0.0 source
"""
            )
            self.assertNotEqual(fail_res.returncode, 0)
            self.assertIn("--migrate-pg", fail_res.stdout + fail_res.stderr)
            self.assertIn("--keep-sqlite", fail_res.stdout + fail_res.stderr)

            # 2. Upstream --keep-sqlite clamps v2.0.0 to SQLITE_LAST_TAG
            keep_res = run_defs(
                f"""
INSTALL_DIR="{root}"
HOST_ARCH=arm64
GITHUB_REPO=dofastted/vm2api
KEEP_SQLITE=1
resolve_sqlite_upgrade_choice v2.0.0 source
echo "ACTION=$UPGRADE_SQLITE_ACTION TAG=$UPGRADE_RESOLVED_TAG DATA=$(resolve_host_data_dir source)"
"""
            )
            self.assertEqual(keep_res.returncode, 0, keep_res.stderr)
            self.assertIn("ACTION=keep_sqlite", keep_res.stdout)
            self.assertIn("TAG=v1.5.160", keep_res.stdout)
            self.assertIn(".local/arm64/data", keep_res.stdout)

            # 3. --keep-sqlite + explicit --version v2.0.0 is rejected
            conflict_res = run_defs(
                f"""
INSTALL_DIR="{root}"
HOST_ARCH=arm64
KEEP_SQLITE=1
TARGET_VERSION=v2.0.0
resolve_sqlite_upgrade_choice v2.0.0 source
"""
            )
            self.assertNotEqual(conflict_res.returncode, 0)

            # 4. Saved VM2API_LEGACY_SQLITE_PIN allows non-interactive auto-keep
            (root / ".env").write_text(
                "COMPOSE_FILE=docker-compose.yml:docker-compose.arm64.yml\nVM2API_LEGACY_SQLITE_PIN=v1.5.160\n",
                encoding="utf-8",
            )
            pin_res = run_defs(
                f"""
INSTALL_DIR="{root}"
HOST_ARCH=arm64
GITHUB_REPO=dofastted/vm2api
is_interactive() {{ return 1; }}
resolve_sqlite_upgrade_choice v2.0.0 source
echo "ACTION=$UPGRADE_SQLITE_ACTION TAG=$UPGRADE_RESOLVED_TAG"
"""
            )
            self.assertEqual(pin_res.returncode, 0, pin_res.stderr)
            self.assertIn("ACTION=keep_sqlite", pin_res.stdout)
            self.assertIn("TAG=v1.5.160", pin_res.stdout)

            # 5. --migrate-pg overrides pin and selects migrate_pg action for v2.0.0
            mig_res = run_defs(
                f"""
INSTALL_DIR="{root}"
HOST_ARCH=arm64
AUTO_MIGRATE=1
resolve_sqlite_upgrade_choice v2.0.0 source
echo "ACTION=$UPGRADE_SQLITE_ACTION TAG=$UPGRADE_RESOLVED_TAG"
"""
            )
            self.assertEqual(mig_res.returncode, 0, mig_res.stderr)
            self.assertIn("ACTION=migrate_pg", mig_res.stdout)
            self.assertIn("TAG=v2.0.0", mig_res.stdout)

    def test_cmd_upgrade_v2_migrate_pg_uses_migrate_before_boot_without_starting_v2_on_sqlite(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "app"
            (root / "data").mkdir(parents=True)
            (root / "data" / "kin.db").write_text("sqlite", encoding="utf-8")
            (root / "docker-compose.yml").write_text("services:\n  vm2api:\n    image: scratch\n    environment: {VM2API_DB_DRIVER: sqlite}\n    volumes: [./data:/opt/vm2api/data]\n", encoding="utf-8")
            (root / ".env.example").write_text("PORT=8787\n", encoding="utf-8")
            (root / ".env").write_text(
                "VM2API_ADMIN_PASSWORD=keep\nVM2API_IMAGE_TAG=v1.5.160\nVM2API_DB_DRIVER=sqlite\n",
                encoding="utf-8",
            )
            (root / "VERSION").write_text("1.5.160\n", encoding="utf-8")
            trace = Path(tmp) / "trace.log"
            body = f"""
INSTALL_DIR="{root}"
HOST_ARCH=amd64
AUTO_MIGRATE=1
SYNC_WRAP=0
TARGET_VERSION=v2.0.0
has_unmigrated_sqlite() {{ OBSERVED_DB_ENGINE=sqlite; return 0; }}
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
fetch_file() {{ cp "{REPLACE_PG}" "$3"; }}
fetch_release_files() {{ echo "fetch:$1" >> "{trace}"; }}
prepare_arch_env() {{ echo "arch:$1" >> "{trace}"; }}
prepare_arm64_host() {{ :; }}
compose() {{ echo "compose:tag=${{VM2API_IMAGE_TAG:-}}:$*" >> "{trace}"; }}
start_stack() {{ echo "FORBIDDEN_START_STACK" >> "{trace}"; return 99; }}
cmd_db_migrate() {{ echo "migrate:$*" >> "{trace}"; echo "env_tag=$(env_get VM2API_IMAGE_TAG)" >> "{trace}"; : > "$VM2API_UPGRADE_SNAPSHOT_DIR/migration-committed"; }}
prepare_gemini_host() {{ echo "gemini:$1" >> "{trace}"; }}
run_upgrade_vm_maintain() {{ echo "maintain" >> "{trace}"; }}
cmd_upgrade
"""
            res = run_defs(body)
            self.assertEqual(res.returncode, 0, res.stderr + res.stdout)
            lines = trace.read_text(encoding="utf-8").splitlines()
            self.assertNotIn("FORBIDDEN_START_STACK", lines)
            self.assertEqual(lines[0], "fetch:v2.0.0")
            self.assertIn("compose:tag=v2.0.0:pull vm2api", lines)
            self.assertIn("env_tag=v1.5.160", lines)
            mig_line = next(l for l in lines if l.startswith("migrate:"))
            self.assertIn("--auto-catchup", mig_line)
            self.assertIn("--sqlite-last-tag v1.5.160", mig_line)
            self.assertIn("--target-image-tag v2.0.0", mig_line)
            self.assertLess(lines.index(mig_line), lines.index("gemini:v2.0.0"))
            self.assertLess(lines.index("gemini:v2.0.0"), lines.index("maintain"))

    def test_migration_imports_pre_upgrade_metadata_for_persistent_rollback(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            snapshot = root / "snapshot"
            backup = root / "backup"
            snapshot.mkdir()
            backup.mkdir()
            (snapshot / ".env").write_text("VM2API_IMAGE_TAG=v1.5.160\n")
            (snapshot / "VERSION").write_text("1.5.160\n")
            (snapshot / "docker-compose.yml").write_text("old compose\n")
            (root / ".env").write_text("VM2API_IMAGE_TAG=v1.5.160\n")
            (root / "VERSION").write_text("2.0.16\n")
            (root / "docker-compose.yml").write_text("new compose\n")
            body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
VM2API_UPGRADE_SNAPSHOT_DIR="{snapshot}"
snapshot_rollback_env "{backup}"
snapshot_rollback_metadata "{backup}" source
restore_rollback_metadata "{backup}"
'''
            result = subprocess.run(["bash", "-s"], input=definitions + body,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "VERSION").read_text(), "1.5.160\n")
            self.assertEqual((root / "docker-compose.yml").read_text(), "old compose\n")
            self.assertEqual((backup / ".env.bak").read_text(), "VM2API_IMAGE_TAG=v1.5.160\n")
            self.assertIn("PREV_IMAGE_TAG=v1.5.160", (backup / "pre-migrate-meta.env").read_text())

    def test_original_relative_env_link_survives_both_rollback_entry_points(self):
        definitions = REPLACE_PG.read_text().partition('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
        for from_installer in (True, False):
            with self.subTest(from_installer=from_installer), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                target = root / "host/actual.env"
                target.parent.mkdir()
                target.write_text("ADMIN=operator-value\nVM2API_DB_DRIVER=sqlite\n")
                link = root / ".env"
                link.symlink_to("host/actual.env")
                backup = root / "backup"
                backup.mkdir()
                snapshot = root / "snapshot"
                snapshot.mkdir()
                (snapshot / "links").mkdir()
                (snapshot / "links/.env").symlink_to("host/actual.env")
                (snapshot / ".env").write_bytes(target.read_bytes())
                result = subprocess.run(["bash", "-s"], input=definitions + f'''
ENV_FILE="{link}"
VM2API_UPGRADE_SNAPSHOT_DIR="{snapshot if from_installer else ''}"
snapshot_rollback_env "{backup}"
env_set VM2API_DB_DRIVER postgres
[ -L "$ENV_FILE" ] && [ "$(env_get VM2API_DB_DRIVER "{target}")" = postgres ]
rm "$ENV_FILE"
touch "$ENV_FILE"
restore_rollback_env "{backup}"
env_set VM2API_DB_DRIVER sqlite
''', capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(os.readlink(link), "host/actual.env")
                self.assertEqual(target.read_text(), "ADMIN=operator-value\nVM2API_DB_DRIVER=sqlite\n")

    def test_restore_metadata_keeps_local_tracked_changes_or_refuses_conflicting_checkout(self):
        definitions = REPLACE_PG.read_text().partition('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.run(["git", *args], cwd=root, check=True, text=True,
                                      capture_output=True).stdout.strip()
            git("init", "-q")
            config = root / "routing.json"
            config.write_text("old defaults")
            git("add", config.name)
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qm", "old")
            previous = git("rev-parse", "HEAD")
            config.write_text("new defaults")
            git("-c", "user.name=Fixture", "-c", "user.email=test@example.invalid", "commit", "-qam", "new")
            current = git("rev-parse", "HEAD")
            config.write_text("operator settings")
            backup = root / "backup"
            backup.mkdir()
            meta = backup / "pre-migrate-meta.env"
            for sha in (current, previous):
                meta.write_text(f"PREV_GIT_SHA={sha}\n")
                result = subprocess.run(["bash", "-s"], input=definitions + f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
restore_rollback_metadata "{backup}"
''', capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode == 0, sha == current, result.stderr)
                self.assertEqual(config.read_text(), "operator settings")
                self.assertEqual(git("rev-parse", "HEAD"), current)

    def test_rollback_restores_saved_image_for_single_and_bluegreen_containers(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        for active, container in (("", "vm2api"), ("blue", "vm2api-blue")):
            with self.subTest(active=active), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                backup = root / "pre-pg-migration-20260101T000000Z"
                backup.mkdir()
                (root / ".env").write_text("VM2API_IMAGE=example/original\nVM2API_IMAGE_TAG=latest\n")
                trace = root / "calls"
                body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
detect_bluegreen_active() {{ printf %s "{active}"; }}
docker() {{
  printf '%s\\n' "$*" >> "{trace}"
  case "$1 $2" in
    "inspect --format") echo sha256:original ;;
    "image inspect") echo sha256:original ;;
    tag*) : ;;
    *) return 1 ;;
  esac
}}
compose_cmd() {{
  if [ "$1" = ps ]; then echo "{container}"; elif [ "$1" = config ]; then
    printf '{{"services":{{"postgres":{{"image":"postgres:18"}},"vm2api":{{"image":"%s"}}}}}}\n' "$VM2API_ARM64_IMAGE"
  else
    printf 'start::{active}:%s:%s:%s:%s\\n' "$VM2API_IMAGE" "$VM2API_IMAGE_TAG" "$VM2API_ARM64_IMAGE" "$*" >> "{trace}"
  fi
}}
rollback_bluegreen_compose() {{
  case "$2" in
    container) echo "vm2api-$1" ;;
    inspect) echo "$VM2API_ARM64_IMAGE" ;;
    start) printf 'start:%s:%s:%s:%s:--pull never\\n' "$1" "$VM2API_IMAGE" "$VM2API_IMAGE_TAG" "$VM2API_ARM64_IMAGE" >> "{trace}" ;;
  esac
}}
snapshot_rollback_metadata "{backup}" docker
start_rollback_control_plane docker "{active}" "{backup}"
'''
                result = subprocess.run(["bash", "-s"], input=definitions + body,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode, 0, result.stderr)
                metadata = (backup / "pre-migrate-meta.env").read_text()
                saved_tag = next(line.split("=", 1)[1] for line in metadata.splitlines()
                                 if line.startswith("ROLLBACK_IMAGE_TAG="))
                self.assertIn("ROLLBACK_IMAGE_ID=sha256:original", metadata)
                calls = trace.read_text()
                self.assertIn(f"inspect --format {{{{.Image}}}} {container}", calls)
                self.assertIn(f"image inspect --format {{{{.Id}}}} {saved_tag}", calls)
                self.assertIn("vm2api-rollback.invalid/vm2api:", calls)
                self.assertIn(f":{saved_tag}:", calls)
                self.assertIn("--pull never", calls)
                self.assertEqual((root / ".env").read_text(),
                                 "VM2API_IMAGE=example/original\nVM2API_IMAGE_TAG=latest\n")

    def test_migration_refuses_to_proceed_without_verified_container_snapshot(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        for scenario in ("missing-container", "tag-failed", "incorrect-tag"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
detect_bluegreen_active() {{ :; }}
docker() {{
  case "$1 $2" in
    "inspect --format") [ "{scenario}" = missing-container ] || echo sha256:original ;;
    tag*) [ "{scenario}" != tag-failed ] ;;
    "image inspect") [ "{scenario}" = incorrect-tag ] && echo sha256:other || echo sha256:original ;;
  esac
}}
snapshot_rollback_metadata "{root}" docker
'''
                result = subprocess.run(["bash", "-s"], input=definitions + body,
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((root / "pre-migrate-meta.env").exists())

    def test_rollback_rejects_missing_or_replaced_snapshot_and_wrong_container(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        for saved, running in (("", "sha256:original"), ("sha256:other", "sha256:original"),
                               ("sha256:original", "sha256:other")):
            with self.subTest(saved=saved, running=running), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "pre-migrate-meta.env").write_text(
                    "ROLLBACK_IMAGE_TAG=vm2api-rollback.invalid/vm2api:one\n"
                    "ROLLBACK_IMAGE_ID=sha256:original\n")
                trace = root / "calls"
                body = f'''
docker() {{
  case "$1 $2" in
    "image inspect") printf %s "{saved}" ;;
    "inspect --format") printf %s "{running}" ;;
  esac
}}
compose_cmd() {{
  if [ "$1" = config ]; then echo "$VM2API_ARM64_IMAGE"; else echo start >> "{trace}"; fi
}}
rollback_bluegreen_compose() {{
  case "$2" in inspect) echo "$VM2API_ARM64_IMAGE" ;; start) echo start >> "{trace}" ;; container) echo vm2api-blue ;; esac
}}
stop_control_plane() {{ echo stop >> "{trace}"; }}
start_rollback_control_plane docker blue "{root}"
'''
                result = subprocess.run(["bash", "-s"], input=definitions + body,
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                calls = trace.read_text() if trace.exists() else ""
                if saved == "sha256:original":
                    self.assertEqual(calls, "start\nstop\n")
                else:
                    self.assertEqual(calls, "")

    def test_rollback_rejects_custom_image_before_start_and_unverifiable_legacy_backup(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        for expected in ("sha256:original", ""):
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                (root / "pre-migrate-meta.env").write_text(
                    "ROLLBACK_IMAGE_TAG=vm2api-rollback.invalid/vm2api:one\n"
                    f"ROLLBACK_IMAGE_ID={expected}\n")
                trace = root / "calls"
                body = f'''
docker() {{ echo sha256:original; }}
compose_cmd() {{ if [ "$1" = config ]; then echo '{{"services":{{"vm2api":{{"image":"custom:latest"}}}}}}'; else echo start >> "{trace}"; fi; }}
start_control_plane() {{ echo fallback >> "{trace}"; }}
start_rollback_control_plane docker "" "{root}"
'''
                result = subprocess.run(["bash", "-s"], input=definitions + body,
                                        capture_output=True, text=True, timeout=10)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(trace.exists())

    def test_bluegreen_rollback_uses_configured_compose_stack_without_pulling(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bluegreen").mkdir()
            (root / "bluegreen/bg.env").write_text(
                "BG_NAME=custom\nBG_SERVICE=control\nBG_COMPOSE_FILES='base.yml local.yml'\n")
            (root / "bluegreen/override.yml").touch()
            trace = root / "calls"
            body = f'''
INSTALL_DIR="{root}"
docker() {{
  printf '%s COLOR=%s PORT=%s NAME=%s\\n' "$*" "${{BG_COLOR:-}}" "${{BG_PORT:-}}" "${{VM2API_CONTAINER_NAME:-}}" >> "{trace}"
  case "$1 $2" in
    "ps --format") echo custom-green ;;
    "compose -p") if [ "${{*: -2:1}}" = json ]; then echo '{{"services":{{"control":{{"image":"vm2api-rollback.invalid/vm2api:one"}}}}}}'; fi ;;
  esac
}}
rollback_bluegreen_compose green inspect
rollback_bluegreen_compose green start
'''
            result = subprocess.run(["bash", "-s"], input=definitions + body,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            calls = trace.read_text()
            self.assertIn("-p custom-green -f base.yml -f local.yml", calls)
            self.assertIn(f"-f {root}/bluegreen/override.yml", calls)
            self.assertIn("config --format json control", calls)
            self.assertIn("ps --format {{.Names}}", calls)
            self.assertIn("up -d --no-deps --force-recreate --no-build --pull never control", calls)
            self.assertIn("COLOR=green PORT=8789 NAME=custom-green", calls)
            self.assertNotIn(" pull ", calls)

    def test_bluegreen_cutover_stops_the_configured_active_container(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        for stopped in (True, False):
            with self.subTest(stopped=stopped), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                state = root / "custom-state"
                state.mkdir()
                (state / "active").write_text("green\n")
                (state / "bg.env").write_text("BG_NAME=custom\n")
                trace = root / "calls"
                body = f'''
INSTALL_DIR="{root}"
BG_STATE_DIR="{state}"
docker() {{
  echo "$*" >> "{trace}"
  case "$1" in
    stop) {'return 0' if stopped else 'return 1'} ;;
    inspect) echo {'false' if stopped else 'true'} ;;
  esac
}}
active="$(detect_bluegreen_active)"
[ "$active" = green ]
stop_control_plane docker "$active"
if [ "{str(stopped).lower()}" = true ]; then start_control_plane docker "$active"; fi
echo proceed >> "{trace}"
'''
                result = subprocess.run(["bash", "-s"], input=definitions + body,
                                        capture_output=True, text=True, timeout=10)
                self.assertEqual(result.returncode == 0, stopped, result.stderr)
                calls = trace.read_text()
                self.assertIn("stop -t 60 custom-green", calls)
                self.assertIn("inspect --format {{.State.Running}} custom-green", calls)
                if stopped:
                    self.assertIn("start custom-green", calls)
                self.assertEqual("proceed" in calls, stopped)

    def test_draining_peer_blocks_cutover_without_stopping_active_writer(self):
        definitions = REPLACE_PG.read_text().partition('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bluegreen").mkdir()
            (root / "bluegreen/bg.env").write_text("BG_NAME=custom\n")
            trace = root / "calls"
            body = f'''
INSTALL_DIR="{root}"
docker() {{
  echo "$*" >> "{trace}"
  if [ "$1" = ps ]; then printf 'custom-blue\ncustom-green\n'; else return 1; fi
}}
stop_control_plane docker blue
'''
            result = subprocess.run(["bash", "-s"], input=definitions + body, text=True, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("custom-green", result.stderr)
            self.assertNotIn("stop ", trace.read_text())

    def test_rollback_renders_only_the_control_image_before_stopping_pg(self):
        if not shutil.which("docker") or subprocess.run(
            ["docker", "compose", "version"], capture_output=True,
        ).returncode:
            self.skipTest("Docker Compose CLI is unavailable")
        definitions = REPLACE_PG.read_text().partition('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "data/backups/pre-pg-migration-test"
            backup.mkdir(parents=True)
            original = backup / "docker-compose.yml.bak"
            shutil.copy(REPO_ROOT / "docker-compose.yml", original)
            (root / "docker-compose.yml").write_text("services: {vm2api: {image: current-only}}\n")
            envf = backup / ".env.bak"
            envf.write_text("POSTGRES_PASSWORD=test\nREDIS_PASSWORD=test\n")
            live_env = root / ".env"
            live_env.write_text("VM2API_DB_DRIVER=postgres\n")
            meta = backup / "pre-migrate-meta.env"
            meta.write_text("ROLLBACK_IMAGE_TAG=retained.invalid/vm2api:original\nROLLBACK_IMAGE_ID=sha256:original\n")
            (root / "data/kin.db").write_bytes(b"original sqlite")
            (backup / "kin.db").write_bytes(b"original sqlite")
            trace = root / "stop"
            body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{live_env}"
detect_mode() {{ echo docker; }}
resolve_host_data_dir() {{ echo "{root}/data"; }}
docker() {{
  if [ "$1" = image ]; then echo sha256:original; else command docker "$@"; fi
}}
stop_control_plane() {{ echo reached > "{trace}"; return 1; }}
do_rollback
'''
            def attempt():
                return subprocess.run(["bash", "-s"], input=definitions + body,
                                      capture_output=True, text=True, timeout=10)
            attempt()  # Valid saved Compose with redis/postgres dependencies renders.
            self.assertTrue(trace.exists())
            trace.unlink()
            # Selecting the dependency's image must not accidentally satisfy the check.
            (root / "docker-compose.override.yml").write_text(
                "services: {vm2api: {image: custom:latest}, redis: {image: retained.invalid/vm2api:original}}\n")
            mismatch = attempt()
            self.assertIn("custom:latest", mismatch.stderr)
            self.assertFalse(trace.exists())
            meta.write_text("ROLLBACK_IMAGE_TAG=vm2api:pre-pg-rollback\n")
            legacy = attempt()
            self.assertIn("没有镜像 ID", legacy.stderr)
            self.assertFalse(trace.exists())
            self.assertEqual(live_env.read_text(), "VM2API_DB_DRIVER=postgres\n")

    def test_nested_catchup_failure_recovers_once_and_returns_original_status(self):
        script = REPLACE_PG.read_text()
        definitions = script.partition('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
        trap = script.split("# Rollback trap if migration or restart fails\n")[1].split("# Flush WAL cleanly")[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            database = root / "custom.db"
            database.write_bytes(b"original")
            backup = root / "backup"
            backup.mkdir()
            (backup / ".env.bak").write_text("VM2API_DB_DRIVER=sqlite\n")
            (root / ".env").write_text("VM2API_DB_DRIVER=postgres\n")
            fakebin = root / "bin"
            fakebin.mkdir()
            make_exe(fakebin / "docker", f'#!/bin/bash\nprintf partial > "{database}"\nexit 23\n')
            body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
MODE=docker BG_ACTIVE="" SRC_SQLITE="{database}" MIGRATION_BACKUP_DIR="{backup}"
can_use_host_sqlite_catchup() {{ return 1; }}
stop_control_plane() {{ echo stop >> "{root}/events"; }}
start_rollback_control_plane() {{ echo restart >> "{root}/events"; }}
{trap}
run_offline_sqlite_catchup "$SRC_SQLITE" "$MIGRATION_BACKUP_DIR" docker docker
'''
            result = subprocess.run(["bash", "-s"], input=definitions + body,
                                    env=dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}"),
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 23, result.stderr + result.stdout)
            self.assertEqual((root / "events").read_text(), "stop\nrestart\n")
            self.assertEqual(database.read_bytes(), b"original")
            self.assertEqual((root / ".env").read_text(), "VM2API_DB_DRIVER=sqlite\n")
            self.assertTrue((backup / "catchup-restored").exists())

    def test_compose_cutover_resolves_custom_container_before_stopping(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "calls"
            body = f'''
compose_cmd() {{
  if [ "$1" = ps ]; then echo custom-container-id; else return 1; fi
}}
docker() {{
  echo "$*" >> "{trace}"
  if [ "$1" = inspect ]; then echo false; fi
}}
stop_control_plane docker ""
'''
            result = subprocess.run(["bash", "-s"], input=definitions + body,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("stop custom-container-id", trace.read_text())
            self.assertIn("inspect --format {{.State.Running}} custom-container-id", trace.read_text())

    def test_failed_catchup_restores_original_sqlite_and_sidecars(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "backup"
            original = backup / "pre-catchup"
            original.mkdir(parents=True)
            (backup / "catchup-started").touch()
            (original / "kin.db").write_bytes(b"original database")
            (original / "kin.db-wal").write_bytes(b"original wal")
            database = root / "kin.db"
            database.write_bytes(b"upgraded database")
            record_sqlite_source(backup, database)
            (root / "kin.db-wal").write_bytes(b"new wal")
            (root / "kin.db-shm").write_bytes(b"new shm")
            body = f'''\nrestore_pre_catchup_sqlite "{database}" "{backup}"\n'''
            result = subprocess.run(["bash", "-s"], input=definitions + body,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(database.read_bytes(), b"original database")
            self.assertEqual((root / "kin.db-wal").read_bytes(), b"original wal")
            self.assertFalse((root / "kin.db-shm").exists())

    def test_explicit_rollback_restores_catchup_once_and_preserves_later_writes(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            backup = root / "data/backups/pre-pg-migration-20260101T000000Z"
            original = backup / "pre-catchup"
            original.mkdir(parents=True)
            (backup / "pre-migrate-meta.env").touch()
            (backup / "migration-committed").touch()
            (backup / "catchup-started").touch()
            (backup / ".env.bak").write_text("VM2API_DB_DRIVER=sqlite\n")
            (original / "kin.db").write_bytes(b"original database")
            database = root / "other data/custom.db"
            database.parent.mkdir()
            database.write_bytes(b"upgraded database")
            (backup / "kin.db").write_bytes(database.read_bytes())
            default = root / "data/kin.db"
            default.write_bytes(b"unrelated database")
            record_sqlite_source(backup, database)
            (root / ".env").write_text("VM2API_DB_DRIVER=postgres\n")
            body = f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
resolve_host_data_dir() {{ echo "{root}/data"; }}
resolve_sqlite_path() {{ echo "{root}/data/kin.db"; }}
rollback_database_for_service() {{ echo "{database}"; }}
detect_mode() {{ echo docker; }}
detect_bluegreen_active() {{ :; }}
stop_control_plane() {{ :; }}
start_rollback_control_plane() {{ :; }}
restore_rollback_metadata() {{ :; }}
restore_gemini_postgres_env() {{ :; }}
curl() {{ :; }}
do_rollback
'''
            first = subprocess.run(["bash", "-s"], input=definitions + body,
                                   capture_output=True, text=True, timeout=10)
            self.assertEqual(first.returncode, 0, first.stderr)
            self.assertEqual(database.read_bytes(), b"original database")
            self.assertEqual(default.read_bytes(), b"unrelated database")
            self.assertTrue((backup / "catchup-restored").exists())
            database.write_bytes(b"new sqlite writes")
            second = subprocess.run(["bash", "-s"], input=definitions + body,
                                    capture_output=True, text=True, timeout=10)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(database.read_bytes(), b"new sqlite writes")

            # A crash during catch-up leaves no migration-committed marker.
            (backup / "migration-committed").unlink()
            (backup / "catchup-restored").unlink()
            (backup / "sqlite-restore-id").unlink()
            record_sqlite_source(backup, database)
            database.write_bytes(b"partial catchup")
            def interrupted(stopped, override=""):
                checks = f'control_plane_is_stopped() {{ return {0 if stopped else 1}; }}\nSQLITE_PATH="{override}"\n'
                return subprocess.run(["bash", "-s"], input=definitions + body.replace("\ndo_rollback\n", "\n" + checks + "do_rollback\n"),
                                      capture_output=True, text=True, timeout=10)
            self.assertNotEqual(interrupted(True, str(default)).returncode, 0)
            self.assertNotEqual(interrupted(False).returncode, 0)
            self.assertEqual(database.read_bytes(), b"partial catchup")
            # Stopped now, but these bytes are not either recorded state.
            self.assertNotEqual(interrupted(True).returncode, 0)
            self.assertEqual(database.read_bytes(), b"partial catchup")
            database.write_bytes((backup / "kin.db").read_bytes())
            restored = interrupted(True)
            self.assertEqual(restored.returncode, 0, restored.stderr)
            self.assertEqual(database.read_bytes(), b"original database")
            self.assertEqual(default.read_bytes(), b"unrelated database")

    def test_rollback_uses_latest_metadata_even_when_original_env_was_absent(self):
        definitions, marker, _ = REPLACE_PG.read_text(encoding="utf-8").partition('\nif [ "$DO_STATUS" = 1 ]; then\n')
        self.assertTrue(marker)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root / "backups/pre-pg-migration-20260101T000000Z"
            latest = root / "backups/pre-pg-migration-20260201T000000Z"
            old.mkdir(parents=True)
            latest.mkdir()
            (old / ".env.bak").write_text("OLD=1\n")
            (old / "pre-migrate-meta.env").write_text("PREV_GIT_SHA=\n")
            (old / "VERSION.bak").write_text("old\n")
            (latest / "pre-migrate-meta.env").write_text("PREV_GIT_SHA=\n")
            (latest / "upgrade-snapshot").touch()
            (latest / "kin.db").write_bytes(b"original sqlite")
            (root / "kin.db").write_bytes(b"original sqlite")
            (latest / "VERSION.bak").write_text("latest\n")
            (latest / "docker-compose.yml.bak").write_text("old compose\n")
            (root / ".env").write_text("CURRENT=1\n")
            result = subprocess.run(["bash", "-s"], input=definitions + f'''
INSTALL_DIR="{root}"
ENV_FILE="{root}/.env"
resolve_host_data_dir() {{ echo "{root}"; }}
rollback_database_for_service() {{ echo "{root}/kin.db"; }}
detect_mode() {{ echo docker; }}
detect_bluegreen_active() {{ :; }}
stop_control_plane() {{ :; }}
start_control_plane() {{ :; }}
restore_gemini_postgres_env() {{ :; }}
resolve_control_plane_port() {{ echo 8787; }}
curl() {{ :; }}
do_rollback
''', capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            self.assertEqual((root / "VERSION").read_text(), "latest\n")
            self.assertEqual((root / ".env").read_text(), "VM2API_DB_DRIVER=sqlite\n")

    def test_migration_cancel_or_failure_restores_original_assets(self):
        for scenario in ("cancel", "fail"):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                original = {".env": "VM2API_IMAGE_TAG=v1.5.160\n", "VERSION": "1.5.160\n", "docker-compose.yml": "old compose\n"}
                for name, content in original.items():
                    (root / name).write_text(content)
                body = f'''
INSTALL_DIR="{root}"
TARGET_VERSION=v2.0.16
AUTO_MIGRATE=1
need_root() {{ :; }}
require_cmds() {{ :; }}
resolve_host_arch() {{ HOST_ARCH=amd64; }}
print_banner() {{ :; }}
local_version() {{ echo 1.5.160; }}
resolve_sqlite_upgrade_choice() {{ UPGRADE_SQLITE_ACTION=migrate_pg; UPGRADE_RESOLVED_TAG="$1"; }}
fetch_file() {{ cp "{REPLACE_PG}" "$3"; }}
fetch_release_files() {{ printf '2.0.16\n' > "$INSTALL_DIR/VERSION"; printf 'new compose\n' > "$INSTALL_DIR/docker-compose.yml"; }}
prepare_arch_env() {{ :; }}
prepare_arm64_host() {{ :; }}
compose() {{ :; }}
cmd_db_migrate() {{ [ "{scenario}" = cancel ]; }}
cmd_upgrade
'''
                result = run_defs(body)
                self.assertNotEqual(result.returncode, 0, result.stderr + result.stdout)
                for name, content in original.items():
                    self.assertEqual((root / name).read_text(), content, name)

    def test_init_arm64_env_writes_pg_redis_credentials_and_driver(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake_root = Path(tmp)
            (fake_root / "deploy").mkdir()
            script_copy = fake_root / "deploy" / "init-arm64-env.py"
            shutil.copy2(REPO_ROOT / "deploy" / "init-arm64-env.py", script_copy)
            res = subprocess.run(
                ["python3", str(script_copy)],
                capture_output=True,
                text=True,
                timeout=15,
            )
            self.assertEqual(res.returncode, 0, res.stderr)
            env_text = (fake_root / ".env").read_text(encoding="utf-8")
            self.assertIn("VM2API_DB_DRIVER=postgres\n", env_text)
            self.assertIn("POSTGRES_USER=vm2api\n", env_text)
            self.assertRegex(env_text, r"POSTGRES_PASSWORD=[0-9a-f]{48}\n")
            self.assertRegex(env_text, r"REDIS_PASSWORD=[0-9a-f]{48}\n")


_REPLACE_PG_SOURCE = REPLACE_PG.read_text()
ROLLBACK_DEFINITIONS = _REPLACE_PG_SOURCE.split('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
_CLEANUP_START = _REPLACE_PG_SOURCE.index("cleanup_on_failure() {")
_CLEANUP_END = _REPLACE_PG_SOURCE.index("\n}\n", _CLEANUP_START) + 3
ROLLBACK_DEFINITIONS += "\n" + _REPLACE_PG_SOURCE[_CLEANUP_START:_CLEANUP_END]
ROLLBACK_STUBS = """
ORIGINAL_STOP="$(declare -f stop_control_plane)"
detect_mode() { echo docker; }
resolve_host_data_dir() { echo "$INSTALL_DIR/data"; }
render_rollback_service() {
  if [ "${3:-}" = database ]; then printf '%s\n' "${SQLITE_PATH:-$INSTALL_DIR/data/kin.db}"; fi
}
detect_bluegreen_active() { :; }
stop_control_plane() { echo stop >> "$INSTALL_DIR/events"; }
start_control_plane() { echo start >> "$INSTALL_DIR/events"; }
start_rollback_control_plane() { start_control_plane; }
restore_gemini_postgres_env() { :; }
curl() { return 0; }
"""


class RollbackSafetyTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="rollback fixture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "data/backups").mkdir(parents=True)
        self.env = self.root / ".env"
        self.env.write_text("VM2API_DB_DRIVER=postgres\nVM2API_IMAGE_TAG=v2.0.16\n")
        self.database = self.root / "data/kin.db"
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("CREATE TABLE accounts(value TEXT)")
            db.execute("INSERT INTO accounts VALUES ('original')")
            db.commit()

    def run_script(self, body="do_rollback"):
        env = dict(os.environ, VM2API_DIR=str(self.root))
        for key in ("COMPOSE_FILE", "COMPOSE_PATH_SEPARATOR", "VM2API_SQLITE_LAST_TAG"):
            env.pop(key, None)
        return subprocess.run(["bash", "-s"], input=ROLLBACK_DEFINITIONS + ROLLBACK_STUBS + body,
                              env=env, text=True, capture_output=True, timeout=12)

    def backup(self, stamp="20261207-120000", identity=False):
        backup = self.root / "data/backups" / ("pre-pg-migration-" + stamp)
        backup.mkdir()
        (backup / ".env.bak").write_text("VM2API_DB_DRIVER=sqlite\nVM2API_IMAGE_TAG=v1.5.160\n")
        (backup / "pre-migrate-meta.env").write_text("PREV_GIT_SHA=\n")
        shutil.copy2(self.database, backup / "kin.db")
        if identity:
            result = self.run_script(f'record_rollback_sqlite "{self.database}" "{backup}"')
            self.assertEqual(result.returncode, 0, result.stderr)
        return backup

    def assert_untouched(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((self.root / "events").exists(), result.stdout)
        self.assertIn("VM2API_DB_DRIVER=postgres", self.env.read_text())

    def test_no_backup_does_not_stop_or_switch_the_running_backend(self):
        self.assert_untouched(self.run_script())

    def test_missing_original_database_is_not_recreated_as_empty_sqlite(self):
        self.backup()
        self.database.unlink()
        self.assert_untouched(self.run_script(f'SQLITE_PATH="{self.database}"; do_rollback'))
        self.assertFalse(self.database.exists())

    def test_incomplete_latest_attempt_never_replays_an_older_backup(self):
        self.backup()
        latest = self.backup("20261207-130000")
        (latest / "snapshot-incomplete").touch()
        self.assert_untouched(self.run_script(f'SQLITE_PATH="{self.database}"; do_rollback'))

    def test_old_backup_requires_explicit_sqlite_instead_of_guessing_custom_bind(self):
        self.backup()
        custom_bind = self.root / "operator-data/custom.db"
        custom_bind.parent.mkdir()
        custom_bind.write_bytes(b"a different custom database")
        # Model Compose rendering a custom bind while the caller has not
        # explicitly identified that SQLite path.
        stubs = ROLLBACK_STUBS.replace(
            '"${SQLITE_PATH:-$INSTALL_DIR/data/kin.db}"',
            '"${SQLITE_PATH:-$INSTALL_DIR/operator-data/custom.db}"',
        )
        result = subprocess.run(
            ["bash", "-s"], input=ROLLBACK_DEFINITIONS + stubs + "do_rollback",
            env=dict(os.environ, VM2API_DIR=str(self.root)), text=True,
            capture_output=True, timeout=12,
        )
        self.assert_untouched(result)

    def test_legacy_backup_can_be_verified_with_explicit_original_path(self):
        self.backup()
        result = self.run_script(f'SQLITE_PATH="{self.database}"; do_rollback')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "events").read_text().splitlines(), ["stop", "start"])

    def test_changed_database_or_wal_keeps_pg_running(self):
        backup = self.backup(identity=True)
        with closing(sqlite3.connect(self.database)) as db:
            db.execute("INSERT INTO accounts VALUES ('new')")
            db.commit()
        self.assert_untouched(self.run_script())
        shutil.copyfile(backup / "kin.db", self.database)
        Path(str(self.database) + "-wal").write_bytes(b"new wal")
        self.assert_untouched(self.run_script())

    def test_replaced_database_with_identical_content_is_rejected(self):
        backup = self.backup(identity=True)
        self.database.rename(self.database.with_suffix(".old"))
        shutil.copyfile(backup / "kin.db", self.database)
        self.assert_untouched(self.run_script())

    def test_stop_failure_keeps_configuration_and_does_not_restart(self):
        self.backup(identity=True)
        result = self.run_script('stop_control_plane() { return 1; }; do_rollback')
        self.assert_untouched(result)

    def test_database_change_while_stopping_prevents_config_switch(self):
        self.backup(identity=True)
        result = self.run_script('''
stop_control_plane() {
  echo stop >> "$INSTALL_DIR/events"
  printf changed >> "$INSTALL_DIR/data/kin.db"
}
do_rollback
''')
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "events").read_text().splitlines(), ["stop"])
        self.assertIn("VM2API_DB_DRIVER=postgres", self.env.read_text())

    def test_catchup_snapshot_requires_manual_recovery(self):
        backup = self.backup(identity=True)
        (backup / "pre-catchup").mkdir()
        (backup / "catchup-started").touch()
        self.assert_untouched(self.run_script())

    def test_incomplete_identity_does_not_fall_back_to_legacy(self):
        backup = self.backup(identity=True)
        (backup / "sqlite-source-id").unlink()
        self.assert_untouched(self.run_script(f'SQLITE_PATH="{self.database}"; do_rollback'))

    def run_failed_migration(self, backup, failure, stubs=""):
        return self.run_script(f'''
MODE=docker
BG_ACTIVE=""
MIGRATION_COMMITTED=0
MIGRATION_BACKUP_DIR="{backup}"
SRC_SQLITE="$INSTALL_DIR/data/kin.db"
{stubs}
trap cleanup_on_failure EXIT
{failure}
''')

    def test_exit_trap_recovers_once_for_function_and_explicit_exit(self):
        backup = self.backup(identity=True)
        for failure in ('fail_inside_function() { false; }; fail_inside_function', 'exit 7'):
            with self.subTest(failure=failure):
                result = self.run_failed_migration(backup, failure)
                self.assertNotEqual(result.returncode, 0)
                events = self.root / "events"
                self.assertEqual(events.read_text().splitlines(), ["stop", "start"])
                self.assertIn("VM2API_DB_DRIVER=sqlite", self.env.read_text())
                events.unlink()
                self.env.write_text("VM2API_DB_DRIVER=postgres\n")

    def test_auto_recovery_stop_failure_keeps_pg_configuration(self):
        backup = self.backup(identity=True)
        result = self.run_failed_migration(backup, "false", 'stop_control_plane() { return 1; }')
        self.assert_untouched(result)

    def test_auto_recovery_incomplete_snapshot_keeps_service_stopped(self):
        backup = self.backup(identity=True)
        (backup / "snapshot-incomplete").touch()
        result = self.run_failed_migration(backup, "false")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.root / "events").read_text().splitlines(), ["stop"])
        self.assertIn("VM2API_DB_DRIVER=postgres", self.env.read_text())

    def test_stop_control_plane_propagates_real_command_failures(self):
        result = self.run_script('''
eval "$ORIGINAL_STOP"
compose_cmd() { return 1; }
docker() { return 1; }
stop_control_plane docker ""
''')
        self.assertNotEqual(result.returncode, 0)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=Fixture",
                                        "-c", "user.email=fixture@invalid", *args], text=True).strip()

    def test_checkout_preserves_staged_and_unstaged_operator_changes(self):
        self.git("init", "-q")
        config = self.root / "routing.json"
        config.write_text("original")
        self.git("add", "routing.json")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        config.write_text("current")
        self.git("commit", "-qam", "current")
        head = self.git("rev-parse", "HEAD")
        backup = self.backup(identity=True)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        for content in ("operator edit", "original"):
            with self.subTest(content=content):
                config.write_text(content)
                self.git("add", "routing.json")
                tree = self.git("write-tree")
                self.assert_untouched(self.run_script())
                self.assertEqual(self.git("rev-parse", "HEAD"), head)
                self.assertEqual(self.git("write-tree"), tree)
                self.assertEqual(config.read_text(), content)

        config.write_text("current")
        self.git("add", "routing.json")
        config.write_text("unstaged operator edit")
        tree = self.git("write-tree")
        self.assert_untouched(self.run_script())
        self.assertEqual(self.git("write-tree"), tree)
        self.assertEqual(config.read_text(), "unstaged operator edit")

    def test_clean_checkout_restores_saved_metadata_after_git(self):
        self.git("init", "-q")
        version = self.root / "VERSION"
        version.write_text("original")
        self.git("add", "VERSION")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        version.write_text("current")
        self.git("commit", "-qam", "current")
        backup = self.backup(identity=True)
        (backup / "VERSION.bak").write_text("saved deployment version")
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        result = self.run_script()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.git("rev-parse", "HEAD"), previous)
        self.assertEqual(version.read_text(), "saved deployment version")

    def test_checkout_refuses_to_restore_metadata_over_local_edit(self):
        # VERSION is identical in both commits, so git itself would never touch it; only the explicit
        # check keeps the later restore of VERSION.bak from silently replacing the operator's edit.
        self.git("init", "-q")
        version = self.root / "VERSION"
        routing = self.root / "routing.json"
        version.write_text("same")
        routing.write_text("original")
        self.git("add", "VERSION", "routing.json")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        routing.write_text("current")
        self.git("commit", "-qam", "current")
        head = self.git("rev-parse", "HEAD")
        backup = self.backup(identity=True)
        (backup / "VERSION.bak").write_text("saved deployment version")
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        version.write_text("operator edit")
        self.assert_untouched(self.run_script())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(version.read_text(), "operator edit")

    def test_checkout_refuses_to_change_postgres_environment_file(self):
        self.git("init", "-q")
        env_pg = self.root / ".env.postgres"
        env_pg.write_text("PG_PASSWORD=old\n")
        self.git("add", ".env.postgres")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        env_pg.write_text("PG_PASSWORD=current\n")
        self.git("commit", "-qam", "current")
        head = self.git("rev-parse", "HEAD")
        backup = self.backup(identity=True)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        self.assert_untouched(self.run_script())
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(env_pg.read_text(), "PG_PASSWORD=current\n")

    def test_checkout_never_overwrites_an_ignored_operator_file(self):
        self.git("init", "-q")
        (self.root / ".gitignore").write_text("operator.conf\n")
        local = self.root / "operator.conf"
        local.write_text("tracked in the old commit")
        self.git("add", ".gitignore")
        self.git("add", "-f", "operator.conf")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        self.git("rm", "--cached", "-q", "operator.conf")
        self.git("commit", "-qm", "current")
        head = self.git("rev-parse", "HEAD")
        backup = self.backup(identity=True)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        local.write_text("ignored operator edit")
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertEqual(local.read_text(), "ignored operator edit")
        self.assertIn("VM2API_DB_DRIVER=postgres", self.env.read_text())

    def test_checkout_refuses_untracked_file_collision(self):
        self.git("init", "-q")
        config = self.root / "routing.json"
        config.write_text("original")
        self.git("add", "routing.json")
        self.git("commit", "-qm", "original")
        previous = self.git("rev-parse", "HEAD")
        self.git("rm", "routing.json")
        self.git("commit", "-qm", "current")
        backup = self.backup(identity=True)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        config.write_text("untracked operator edit")
        self.assert_untouched(self.run_script())
        self.assertEqual(config.read_text(), "untracked operator edit")

    def test_checkout_cannot_repoint_database_parent_symlink(self):
        self.git("init", "-q")
        live = self.root / "live-db"
        live.symlink_to("old-data", target_is_directory=True)
        self.git("add", "live-db")
        self.git("commit", "-qm", "old database link")
        previous = self.git("rev-parse", "HEAD")
        live.unlink()
        live.symlink_to("data", target_is_directory=True)
        self.git("add", "live-db")
        self.git("commit", "-qm", "current database link")
        backup = self.backup(identity=True)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        result = self.run_script(f'SQLITE_PATH="{live}/kin.db"; do_rollback')
        self.assert_untouched(result)
        self.assertEqual(os.readlink(live), "data")
        # The recorded original input must also be checked without --sqlite;
        # its canonical target alone would hide the directory link.
        result = self.run_script(f'record_rollback_sqlite "{live}/kin.db" "{backup}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assert_untouched(self.run_script())

    def test_checkout_cannot_replace_ignored_database_parent_with_symlink(self):
        self.git("init", "-q")
        live = self.root / "live-db"
        live.symlink_to("old-data", target_is_directory=True)
        self.git("add", "live-db")
        self.git("commit", "-qm", "old database link")
        previous = self.git("rev-parse", "HEAD")
        self.git("rm", "live-db")
        (self.root / ".gitignore").write_text("live-db/\n")
        self.git("add", ".gitignore")
        self.git("commit", "-qm", "current database directory")
        live.mkdir()
        shutil.copyfile(self.database, live / "kin.db")
        backup = self.backup(identity=True)
        self.database = live / "kin.db"
        result = self.run_script(f'record_rollback_sqlite "{self.database}" "{backup}"')
        self.assertEqual(result.returncode, 0, result.stderr)
        (backup / "pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={previous}\n")
        self.assert_untouched(self.run_script())
        self.assertTrue(live.is_dir())
        self.assertFalse(live.is_symlink())


if __name__ == "__main__":
    unittest.main()
