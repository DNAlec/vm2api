"""Failure scenarios must not change a live deployment or replay stale SQLite."""
import os
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[2] / "deploy/replace-db-to-pg.sh"
DEFS = SCRIPT.read_text().split('\nif [ "$DO_STATUS" = 1 ]; then\n')[0]
STUBS = """
detect_mode() { echo docker; }
detect_bluegreen_active() { :; }
resolve_host_data_dir() { echo "$INSTALL_DIR/data"; }
rollback_database_for_service() { echo "$INSTALL_DIR/data/kin.db"; }
control_plane_is_stopped() { return 0; }
stop_control_plane() { echo stop >> "$INSTALL_DIR/events"; }
start_rollback_control_plane() { echo start >> "$INSTALL_DIR/events"; }
restore_gemini_postgres_env() { :; }
curl() { :; }
"""


class RollbackSafety(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="rollback fixture ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.envfile = self.root / ".env"
        self.envfile.write_text("VM2API_DB_DRIVER=postgres\n")
        self.backups = self.root / "data/backups"
        self.backups.mkdir(parents=True)
        with sqlite3.connect(self.root / "data/kin.db") as conn:
            conn.execute("CREATE TABLE original(value)")
            conn.execute("INSERT INTO original VALUES ('operator row')")

    def backup(self, date="20260201"):
        last = self.backups / ("pre-pg-migration-" + date)
        last.mkdir()
        (last / ".env.bak").write_text("VM2API_DB_DRIVER=sqlite\n")
        shutil.copyfile(self.root / "data/kin.db", last / "kin.db")
        return last

    def run_script(self, body="do_rollback", script=None, args=()):
        env = os.environ.copy()
        for key in ("COMPOSE_FILE", "COMPOSE_PATH_SEPARATOR", "VM2API_SQLITE_LAST_TAG",
                    "VM2API_PG_ONLY_MIN_VERSION"):
            env.pop(key, None)
        env["VM2API_DIR"] = str(self.root)
        text = DEFS + STUBS + "\n" + body
        if script:
            script.write_text(text)
        return subprocess.run(["bash", str(script) if script else "-s", *args],
                              input=None if script else text, env=env, text=True,
                              capture_output=True, timeout=12)

    def assert_untouched(self, result):
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertFalse((self.root / "events").exists(), result.stderr)
        self.assertEqual(self.envfile.read_text(), "VM2API_DB_DRIVER=postgres\n")

    def test_no_complete_backup(self):
        self.assert_untouched(self.run_script())
        (self.backup() / "snapshot-incomplete").touch()
        self.assert_untouched(self.run_script())

    def test_incomplete_latest_backup_never_falls_back_to_older_migration(self):
        self.backup("20260101")
        newest = self.backup()
        (newest / "snapshot-incomplete").touch()
        self.assert_untouched(self.run_script())

    def test_failed_plain_migration_preserves_config_when_source_database_changes(self):
        backup = self.backup()
        database = self.root / "data/kin.db"
        trap = SCRIPT.read_text().split("# Rollback trap if migration or restart fails\n")[1].split("# Flush WAL cleanly")[0]
        body = f'''
MODE=docker BG_ACTIVE="" SRC_SQLITE="{database}" MIGRATION_BACKUP_DIR="{backup}"
record_sqlite_identity "$SRC_SQLITE" "$MIGRATION_BACKUP_DIR"
{trap}
printf changed > "$SRC_SQLITE"
exit 23
'''
        result = self.run_script(body)
        self.assertNotEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "events").read_text(), "stop\n")
        self.assertEqual(self.envfile.read_text(), "VM2API_DB_DRIVER=postgres\n")
        self.assertEqual(database.read_bytes(), b"changed")

    def test_plain_migration_never_starts_an_empty_or_replaced_sqlite(self):
        saved = self.backup()
        db = self.root / "data/kin.db"
        recorded = self.run_script(f'record_sqlite_identity "{db}" "{saved}"')
        self.assertEqual(recorded.returncode, 0, recorded.stderr)
        db.rename(db.with_name("moved.db"))
        self.assert_untouched(self.run_script())
        shutil.copyfile(saved/"kin.db", db)  # identical contents, different inode
        self.assert_untouched(self.run_script())
        db.unlink()
        db.with_name("moved.db").rename(db)
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO original VALUES ('new row')")
        self.assert_untouched(self.run_script())

    def test_script_bound_to_older_backup_refuses_instead_of_replaying_latest(self):
        old = self.backup("20260101")
        new = self.backup()
        self.assert_untouched(self.run_script(script=old / "rollback.sh", args=("--rollback",)))
        result = self.run_script(script=new / "rollback.sh", args=("--rollback",))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "events").read_text(), "stop\nstart\n")

    def test_checkout_conflicts_refused_while_pg_is_up(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root),
                                            "-c", "user.email=test@example.invalid",
                                            "-c", "user.name=fixture", *args], text=True).strip()
        git("init", "-q")
        config = self.root / "routing.json"
        config.write_text("original\n")
        git("add", "routing.json")
        git("commit", "-qm", "original")
        original = git("rev-parse", "HEAD")
        config.write_text("new release\n")
        git("commit", "-qam", "new")
        current = git("rev-parse", "HEAD")
        (self.backup() / "pre-migrate-meta.env").write_text("PREV_GIT_SHA=" + original + "\n")
        config.write_text("operator\n")
        for staged in (False, True):
            if staged:
                git("add", "routing.json")
            self.assert_untouched(self.run_script())
            self.assertEqual(config.read_text(), "operator\n")
            self.assertEqual(git("rev-parse", "HEAD"), current)
        # Git would allow checkout and silently consume this staged edit:
        # the index already has exactly the contents of the rollback target.
        config.write_text("original\n")
        git("add", "routing.json")
        index = git("write-tree")
        for action in ("verify", "apply"):
            res = self.run_script(f'rollback_git_checkout "{self.backups}/pre-pg-migration-20260201" {action}')
            self.assert_untouched(res)
            self.assertEqual(git("write-tree"), index)
            self.assertEqual(git("rev-parse", "HEAD"), current)
            self.assertEqual(git("diff","--cached","--name-only"), "routing.json")

    def test_compose_export_interpolation_separator_and_absolute_base(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"],
                                                        capture_output=True).returncode:
            self.skipTest("Docker Compose CLI unavailable")
        backup = self.backup()
        base = self.root / "docker-compose.yml"
        base.write_text("services: {vm2api: {image: pg:current}}\n")
        (backup / "docker-compose.yml.bak").write_text(
            'services: {vm2api: {image: "${VM2API_IMAGE}:${VM2API_IMAGE_TAG}"}}\n')
        (self.root / "site.yml").write_text("services: {vm2api: {image: site:pinned}}\n")
        (backup / ".env.bak").write_text(
            f'export PRIMARY="{base}"\nexport SITE=site.yml\n'
            'export COMPOSE_FILE="${PRIMARY}@${SITE}"\nexport COMPOSE_PATH_SEPARATOR=@\n')
        (backup / "pre-migrate-meta.env").write_text(
            "ROLLBACK_IMAGE_TAG=kept.invalid/app:previous\nROLLBACK_IMAGE_ID=id\n")
        result = self.run_script("""
docker() { if [ "$1" = image ]; then echo id; else command docker "$@"; fi; }
do_rollback
""")
        self.assert_untouched(result)
        self.assertIn("site:pinned", result.stderr)

    def test_checkout_would_change_active_compose_overlay(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Docker Compose CLI unavailable")
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=fixture",
                                           "-c", "user.email=fixture@example.invalid", *args], text=True).strip()
        base, overlay = self.root/"docker-compose.yml", self.root/"site.yml"
        git("init", "-q")
        base.write_text('services: {vm2api: {image: "${VM2API_IMAGE:-site}:${VM2API_IMAGE_TAG:-default}"}}\n')
        overlay.write_text('services: {vm2api: {image: fixed:old}}\n')
        git("add", base.name, overlay.name)
        git("commit", "-qm", "old")
        old = git("rev-parse", "HEAD")
        overlay.write_text('services: {vm2api: {labels: {site: current}}}\n')
        git("commit", "-qam", "current")
        current = git("rev-parse", "HEAD")
        backup = self.backup()
        (backup/".env.bak").write_text("COMPOSE_FILE=docker-compose.yml:site.yml\n")
        (backup/"pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={old}\nROLLBACK_IMAGE_TAG=save:old\nROLLBACK_IMAGE_ID=fixture\n")
        result = self.run_script('docker() { if [ "$1" = image ]; then echo fixture; else command docker "$@"; fi; }\ndo_rollback')
        self.assert_untouched(result)
        self.assertEqual(git("rev-parse","HEAD"), current)
        self.assertIn("site.yml", result.stderr)

    def test_host_and_docker_migrators_use_the_same_bound_sqlite(self):
        actual = self.root/".local/arm64/data"
        actual.mkdir(parents=True)
        inspect = [{"Config": {"WorkingDir": "/opt/vm2api", "Env": ["KIN_DATA_DIR=/opt/vm2api/data"],
                               "Labels": {"com.docker.compose.project.working_dir": str(self.root)}},
                    "Mounts": [{"Source": str(actual), "Destination": "/opt/vm2api/data", "Type": "bind"}]}]
        (self.root/"inspect.json").write_text(json.dumps(inspect))
        (actual/"kin.db").write_bytes(b"active fixture")
        # The SQL helper must ignore the stale data/kin.db. The container
        # reader must not depend on the migrator image's own data mount.
        result = self.run_script('''
compose_cmd() { [ "$*" = "ps --all -q vm2api" ] && echo original-id; }
docker() { [ "$*" = "inspect --type container original-id" ] && cat "$INSTALL_DIR/inspect.json"; }
src="$(resolve_sqlite_path docker)"
echo "$src"
migrator_compose_cmd() { printf '%s\\n' "$@" > "$INSTALL_DIR/args"; }
run_sqlite_preflight docker "$src"
''')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(str(actual/"kin.db"), result.stdout)
        args = (self.root/"args").read_text().splitlines()
        self.assertIn(f"{actual}:/tmp/vm2api-migrate-src:ro", args)
        self.assertIn("/tmp/vm2api-migrate-src/kin.db", args)

    def test_foreign_compose_project_or_unowned_store_is_never_operated_on(self):
        body = '''
compose_cli() { if [ "$1" = config ]; then echo '{"name":"production"}'; else echo touched >> "$INSTALL_DIR/events"; fi; }
docker() { case "$1" in ps) cat "$INSTALL_DIR/inventory";; inspect) echo '<no value> <no value>';; esac; }
compose_cmd up -d vm2api
'''
        for item in (["production", str(self.root/"other/production"), "postgres"],
                     ["renamed", str(self.root), "vm2api"]):
            (self.root/"inventory").write_text(json.dumps(item)+"\n")
            self.assert_untouched(self.run_script(body))
        res = self.run_script('docker() { echo "<no value> <no value>"; }; require_owned_standalone_store vm2api-postgres postgres')
        self.assert_untouched(res)

    def test_service_env_file_previews_exact_database_for_cutover_and_rollback(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("Docker Compose CLI unavailable")
        saved = self.backup()
        live = "VM2API_DB_DRIVER=sqlite\nKIN_DB_PATH=/opt/vm2api/data/stale.db\n"
        self.envfile.write_text(live)
        (saved/".env.bak").write_text("VM2API_DB_DRIVER=sqlite\nKIN_DB_PATH=/opt/vm2api/data/original.db\n")
        compose = self.root/"docker-compose.yml"
        base = ('services:\n  vm2api:\n    image: fixture\n    env_file: [.env]\n'
                '    volumes: [./data:/opt/vm2api/data]\n')
        compose.write_text(base)
        res = self.run_script(f'render_rollback_service "" "{saved}" database')
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertEqual(res.stdout.strip(), str(self.root/"data/original.db"))
        command = 'verify_docker_pg_cutover "" postgres://fixture/imported'
        res = self.run_script(command)
        self.assertEqual(res.returncode, 0, res.stderr)
        for fixed in ["VM2API_DB_DRIVER: sqlite", 'VM2API_DATABASE_URL: "postgres://existing/wrong-db"']:
            compose.write_text(base + "    environment: {" + fixed + "}\n")
            res = self.run_script(command)
            self.assertNotEqual(res.returncode, 0)
            self.assertNotIn("postgres://", res.stderr)
        self.assertEqual(self.envfile.read_text(), live)

    def test_checkout_guard_checks_links_in_directory_targets(self):
        def git(*args):
            return subprocess.check_output(["git", "-C", str(self.root), "-c", "user.name=fixture",
                                            "-c", "user.email=fixture@example.invalid", *args], text=True).strip()
        git("init", "-q")
        for directory in ("a","b"):
            path = self.root/directory
            path.mkdir()
            (path/"env").write_text("VM2API_DB_DRIVER=sqlite\n")
        (self.root/"current").symlink_to("second")
        second = self.root/"second"
        second.symlink_to("a")
        git("add", "a", "b", "current", "second")
        git("commit", "-qm", "original")
        prev = git("rev-parse", "HEAD")
        second.unlink()
        second.symlink_to("b")
        git("commit", "-qam", "retarget second link")
        saved = self.backup()
        (saved/"pre-migrate-meta.env").write_text(f"PREV_GIT_SHA={prev}\n")
        res = self.run_script(f'guard_rollback_checkout_file "{saved}" "$INSTALL_DIR/current/env"')
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("second", res.stderr)

    def test_systemd_file_wins_and_running_pg_prevents_import(self):
        pg = self.root/"effective service.env"
        pg.write_text("VM2API_DB_DRIVER=postgres\n")
        res = self.run_script('''
systemctl() { case "$*" in *EnvironmentFiles*) printf '%s (ignore_errors=no)\\n' "$INSTALL_DIR/effective service.env";;
  *Environment*) echo 'VM2API_DB_DRIVER=sqlite';; esac; }
systemd_database_driver''')
        self.assertEqual(res.stdout.strip(), "postgres", res.stderr)
        # The actual process still has a PostgreSQL host even though its
        # on-disk config has since been switched to explicit SQLite.
        res = self.run_script('''
PGHOST=fixture sleep 10 & fixture_pid=$!
trap 'kill "$fixture_pid" 2>/dev/null || true; wait "$fixture_pid" 2>/dev/null || true' EXIT
systemctl() { case "$*" in *MainPID*) echo "$fixture_pid";; *EnvironmentFiles*) :;; *Environment*) echo 'VM2API_DB_DRIVER=sqlite';; esac; }
systemd_database_driver systemd_live_env_get''')
        self.assertEqual(res.stdout.strip(), "postgres", res.stderr)

    def test_stopped_sqlite_with_new_writes_retained_even_on_same_inode(self):
        backup = self.backup()
        db = self.root / "data/kin.db"
        before = backup / "pre-catchup"
        before.mkdir()
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE entries(value)")
        shutil.copyfile(db, before / "kin.db")
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO entries VALUES ('migration')")
        shutil.copyfile(db, backup / "kin.db")
        info = db.stat()
        (backup / "sqlite-source-path").write_text(str(db) + "\n")
        (backup / "sqlite-source-id").write_text(f"{info.st_dev}:{info.st_ino}\n")
        (backup / "catchup-started").touch()
        self.envfile.write_text("VM2API_DB_DRIVER=sqlite\n")
        # Resume SQLite in WAL mode, commit, and keep the connection open so
        # the durable WAL survives. The mocked control plane is now stopped.
        conn = sqlite3.connect(db)
        self.addCleanup(conn.close)
        conn.execute("PRAGMA journal_mode=WAL")
        # Capture just the main file in its WAL mode: a main-file-only check
        # would match, despite an actual committed row in the WAL.
        shutil.copyfile(db, backup / "kin.db")
        conn.execute("INSERT INTO entries VALUES ('operator write')")
        conn.commit()
        self.assertEqual(db.stat().st_ino, info.st_ino)
        result = self.run_script()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.root / "events").exists())
        self.assertEqual(conn.execute("SELECT value FROM entries").fetchall(), [
            ("migration",), ("operator write",)])

    def test_wal_changed_between_preflight_and_stop(self):
        backup = self.backup()
        db = self.root / "data/kin.db"
        db.write_bytes(b"caught up")
        (backup / "kin.db").write_bytes(db.read_bytes())
        (backup / "pre-catchup").mkdir()
        (backup / "pre-catchup/kin.db").write_bytes(b"original")
        (backup / "catchup-started").touch()
        (backup / "sqlite-source-path").write_text(str(db) + "\n")
        info = db.stat()
        (backup / "sqlite-source-id").write_text(f"{info.st_dev}:{info.st_ino}\n")
        result = self.run_script("""
running_control_plane_for_retry() { echo original-container-id; }
stop_control_plane() { printf 'new write' > "$INSTALL_DIR/data/kin.db-wal"; }
docker() { [ "$1" = start ] && printf '%s' "$2" > "$INSTALL_DIR/resumed"; }
do_rollback
""")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(db.read_bytes(), b"caught up")
        self.assertEqual(Path(str(db) + "-wal").read_bytes(), b"new write")
        self.assertEqual(self.envfile.read_text(), "VM2API_DB_DRIVER=postgres\n")
        self.assertEqual((self.root / "resumed").read_text(), "original-container-id")

    def test_offline_runner_pin_must_support_sqlite(self):
        for tag in ("v2.0.0", "v2.0.16-nekocloud.1", "latest"):
            result = self.run_script(":", script=self.root / "fixture.sh",
                                     args=("--sqlite-last-tag", tag))
            self.assertIn("SQLite 兼容版本", result.stderr)
            self.assert_untouched(result)
