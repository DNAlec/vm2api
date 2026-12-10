"""Exercise the install command at the Git and Compose boundaries without a daemon."""
from contextlib import closing
from pathlib import Path
import json
import shutil
import sqlite3
import subprocess
import tempfile
import unittest

from test_install_arch import INSTALLER, run_defs


# Real Compose interpolation and service-env-file resolution, isolated Docker
# inventory: no unit test lists or contacts an actual running control plane.
DOCKER_INVENTORY = """
docker() {
  case "$1" in
    compose) command docker "$@" ;;
    ps)
      [[ "$*" == *"com.docker.compose.project.working_dir"* && "$*" == *"label=com.docker.compose.service=vm2api"* ]] || return 7
      if [ -f "$INSTALL_DIR/inspect.json" ]; then printf '["own-container","%s"]\n' "$INSTALL_DIR"; fi ;;
    inspect) [ "$*" = 'inspect --type container own-container' ] && cat "$INSTALL_DIR/inspect.json" ;;
    exec) [ "$2" = own-container ] && cat "$INSTALL_DIR/live-engine" ;;
    *) return 8 ;;
  esac
}
"""


class CliUpgradeSafetyTests(unittest.TestCase):
    def test_source_upgrade_preserves_ignored_files_and_preexisting_staged_edits(self):
        for ignored in (False, True):
            with self.subTest(ignored=ignored), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                def git(*args):
                    return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()
                git("init", "-q", "-b", "running")
                git("config", "user.name", "Fixture")
                git("config", "user.email", "fixture@invalid")
                (root / ".gitignore").write_text("operator.conf\n")
                path = root / ("operator.conf" if ignored else "routing.json")
                if not ignored:
                    path.write_text("running")
                git("add", ".")
                git("commit", "-qm", "running")
                git("switch", "-qc", "release")
                path.write_text("released")
                git("add", "-f", path.name)
                git("commit", "-qm", "new")
                git("tag", "v2.0.16")
                git("switch", "-q", "running")
                path.write_text("operator" if ignored else "released")
                if not ignored:
                    git("add", path.name)
                before = path.read_text(), git("diff", "--cached"), git("rev-parse", "HEAD")
                result = run_defs('ensure_git_safe() { :; }; checkout_tag v2.0.16',
                    {"VM2API_DIR": tmp, "VM2API_GITHUB_REPO": "fixture/release",
                     "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{root.as_uri()}.insteadOf",
                     "GIT_CONFIG_VALUE_0": "https://github.com/fixture/release.git"})
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual((path.read_text(), git("diff", "--cached"), git("rev-parse", "HEAD")), before)

    def test_pg_install_or_upgrade_refuses_sqlite_and_conflicting_overlay_before_mutation(self):
        if not shutil.which("docker") or subprocess.run(["docker", "compose", "version"], capture_output=True).returncode:
            self.skipTest("requires Docker Compose config")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "persistent").mkdir()
            with closing(sqlite3.connect(root / "persistent/kin.db")) as db:
                db.execute("CREATE TABLE existing(value TEXT)")
            (root / "docker-compose.yml").write_text('services:\n  vm2api:\n    image: scratch\n'
                '    environment: {VM2API_DB_DRIVER: "${VM2API_DB_DRIVER:-auto}"}\n'
                '    volumes: [./persistent:/opt/vm2api/data]\n')
            (root / "docker-compose.override.yml").write_text('services:\n  vm2api:\n    environment: {VM2API_DB_DRIVER: sqlite}\n')
            for driver in ("sqlite", "postgres"):
                for entry in ("cmd_install", "cmd_upgrade"):
                    env = f"VM2API_DB_DRIVER={driver}\n"
                    (root / ".env").write_text(env)
                    result = run_defs(DOCKER_INVENTORY + '''
need_root() { :; }; require_cmds() { :; }; resolve_host_arch() { HOST_ARCH=amd64; }
is_interactive() { return 1; }; fetch_release_files() { touch "$INSTALL_DIR/mutated"; }
start_stack() { touch "$INSTALL_DIR/mutated"; exit 81; }
TARGET_VERSION=v2.0.16
''' + entry, {"VM2API_DIR": tmp})
                    self.assertNotEqual(result.returncode, 0, entry)
                    self.assertFalse((root / "mutated").exists())
                    self.assertEqual((root / ".env").read_text(), env)

    def test_source_checkout_preserves_tracked_env_and_every_link_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def git(*args):
                return subprocess.check_output(["git", "-C", tmp, *args], text=True).strip()
            git("init", "-qb", "running")
            git("config", "user.name", "Fixture")
            git("config", "user.email", "fixture@invalid")
            for directory in ("a", "b"):
                (root / directory).mkdir()
                (root / directory / "production.env").write_text("DB=" + directory)
            (root / "config").symlink_to("a", target_is_directory=True)
            env = root / ".env"
            env.symlink_to("config/production.env")
            git("add", ".")
            git("commit", "-qm", "running")
            baseline = git("rev-parse", "HEAD")
            for changed in (".env", "config", "a/production.env"):
                with self.subTest(changed=changed):
                    git("switch", "-qC", "release", "running")
                    path = root / changed
                    if path.is_symlink():
                        path.unlink()
                        path.symlink_to("b" if changed == "config" else "b/production.env")
                    else:
                        path.write_text("DB=b")
                    git("add", changed)
                    git("commit", "-qm", "change active environment")
                    git("tag", "-f", "v2.0.16")
                    git("switch", "-q", "running")
                    result = run_defs('ensure_git_safe() { :; }; checkout_tag v2.0.16', {
                        "VM2API_DIR": tmp, "VM2API_GITHUB_REPO": "fixture/release",
                        "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{root.as_uri()}.insteadOf",
                        "GIT_CONFIG_VALUE_0": "https://github.com/fixture/release.git"})
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(git("rev-parse", "HEAD"), baseline)
                    self.assertEqual(env.read_text(), "DB=a")

    def test_service_postgres_declaration_survives_leftover_sqlite(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data/kin.db").touch()
            cases = [("env_file: deploy.env", "VM2API_DB_DRIVER=postgres", ""),
                     ("env_file: deploy.env", "VM2API_DATABASE_URL=postgresql://fixture/db", ""),
                     ("environment: {DB_DRIVER: postgresql}", "", ""),
                     ('environment: {VM2API_DB_DRIVER: "${ENGINE}"}', "", "ENGINE=postgres")]
            for declaration, service_env, dot_env in cases:
                with self.subTest(declaration=declaration, service_env=service_env):
                    (root / "docker-compose.yml").write_text("services:\n  vm2api:\n    image: scratch\n    " + declaration + "\n    volumes: [./data:/opt/vm2api/data]\n")
                    (root / ".env").write_text(dot_env + "\n")
                    (root / "deploy.env").write_text(service_env + "\n")
                    result = run_defs(DOCKER_INVENTORY + """
require_compatible_database v2.0.16 image
ensure_env image
[ "$(env_get VM2API_DB_DRIVER)" = postgres ]
""", {"VM2API_DIR": tmp})
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_split_postgres_settings_need_migration_evidence(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "data/kin.db").touch()
            (root / ".env").write_text("VM2API_DB_DRIVER=auto\n")
            model = ('services:\n  vm2api:\n    image: scratch\n'
                     '    environment: {VM2API_DB_DRIVER: auto, DATABASE_HOST: "${DB_HOST:-127.0.0.1}", DATABASE_DBNAME: tenant}\n'
                     '    volumes: [./data:/opt/vm2api/data]\n')
            (root / "docker-compose.yml").write_text(model)
            gate = DOCKER_INVENTORY + "require_compatible_database v2.0.16 image"
            self.assertNotEqual(run_defs(gate, {"VM2API_DIR": tmp}).returncode, 0)
            (root / "live-engine").write_text("postgres")
            for key in ("VM2API_PG_HOST", "DATABASE_HOST", "PGHOST"):
                for database, expected in (("tenant", 0), ("other", 1)):
                    with self.subTest(key=key, database=database):
                        cfg = {"Env":["VM2API_DB_DRIVER=auto",key+"=127.0.0.1","PGDATABASE="+database]}
                        (root / "inspect.json").write_text(json.dumps([{"Config":cfg,"State":{"Running":True}}]))
                        result = run_defs(gate, {"VM2API_DIR": tmp})
                        self.assertEqual(result.returncode, expected, result.stderr)
            (root / "inspect.json").unlink()
            (root / "docker-compose.yml").write_text(model.replace("DB_HOST:-","DATABASE_HOST:-"))
            (root / ".env").write_text("VM2API_DB_DRIVER=auto\nDATABASE_HOST=cluster.internal\n")
            result = run_defs(gate, {"VM2API_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)

    def test_pg_only_target_requires_working_connection_configuration_before_replacement(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / ".env").write_text("VM2API_DB_DRIVER=postgres\n")
            (root / "live-engine").write_text("postgres")
            (root / "inspect.json").write_text(json.dumps([{"Config":{"Env":["VM2API_DB_DRIVER=postgres","DATABASE_HOST=pg"]}}]))
            for version, host, expected in (("v2.0.16", "", 1),("v1.5.160", "", 0),("v2.0.16", ", PGHOST: pg", 0)):
                (root / "docker-compose.yml").write_text("services:\n  vm2api:\n    image: scratch\n"
                    "    environment: {VM2API_DB_DRIVER: postgres"+host+"}\n")
                result = run_defs(DOCKER_INVENTORY + f"require_compatible_database {version} image boot", {"VM2API_DIR": tmp})
                self.assertEqual(result.returncode, expected, result.stderr)

    def test_reinstall_restores_release_files_when_target_database_check_fails(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original = {
                ".env": "VM2API_DB_DRIVER=postgres\nVM2API_IMAGE_TAG=v2.0.15\n",
                "VERSION": "2.0.15\n",
                "docker-compose.yml": "services:\n  vm2api:\n    image: scratch\n    environment: {VM2API_DB_DRIVER: postgres, PGHOST: database}\n",
                "docker-compose.yml.bak": "operator backup\n",
                "deploy/install-pg.sh": "old helper\n",
            }
            (root / "deploy").mkdir()
            for file, value in original.items():
                (root / file).write_text(value)
            (root / "live-engine").write_text("postgres")
            (root / "inspect.json").write_text(json.dumps([{"Config":{"Env":["VM2API_DB_DRIVER=postgres","PGHOST=database"]}}]))
            result = run_defs(DOCKER_INVENTORY + '''
need_root() { :; }; require_cmds() { :; }; resolve_host_arch() { HOST_ARCH=amd64; }
fetch_file() {
  if [ "$2" = docker-compose.yml ]; then
    printf 'services:\\n  vm2api:\\n    image: scratch\\n    environment: {VM2API_DB_DRIVER: postgres}\\n' > "$3"
  else echo candidate > "$3"; fi
}
ensure_env() { :; }; prepare_arch_env() { :; }; start_stack() { touch "$INSTALL_DIR/recreated"; }
TARGET_VERSION=v2.0.16; cmd_install
''', {"VM2API_DIR": tmp})
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("缺少连接串", result.stderr)
            self.assertFalse((root / "recreated").exists())
            self.assertFalse((root / "scripts/migrate-sqlite-to-pg.mjs").exists())
            for file, value in original.items():
                self.assertEqual((root / file).read_text(), value, file)

    def test_start_uses_effective_service_connections_to_choose_local_dependencies(self):
        self.require_compose()
        cases = [
            ("VM2API_DATABASE_URL=postgresql://db.remote/app\nVM2API_REDIS_HOST=cache.remote\n", True, []),
            ("DATABASE_HOST=postgres\nREDIS_URL=redis://redis:6379/0\n", True, ["postgres","redis"]),
            ("PGHOST=127.0.0.1\nREDIS_URL=redis://localhost:6379/0\n", False, []),
            ("DATABASE_HOST=remote.internal\nVM2API_DATABASE_URL=postgresql://postgres/app\nVM2API_REDIS_DISABLED=yes\n", True, ["postgres"]),
        ]
        for content, defined, expected in cases:
            with self.subTest(content=content), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                project = "services:\n  vm2api:\n    image: scratch\n    env_file: service.env\n"
                if "redis" in expected:
                    project += "    environment:\n      REDIS_STATE_HOST: 127.0.0.1\n"
                if defined:
                    project += "  postgres:\n    image: scratch\n  redis:\n    image: scratch\n  redis-state:\n    image: scratch\n"
                (root / "docker-compose.yml").write_text(project)
                (root / ".env").write_text("VM2API_DB_DRIVER=postgres\n")
                (root / "service.env").write_text(content)
                result = run_defs("""
compose() { if [ "$1" = config ]; then command docker compose "$@"; else echo "$*" >> "$INSTALL_DIR/calls"; fi; }
prepare_crag_host() { :; }; prepare_docker_crag_apparmor() { :; }
resolve_local_db_ports() { echo "$*" > "$INSTALL_DIR/ports"; }; wait_local_service_ready() { :; }
wait_health() { :; }; verify_db_runtime() { :; }; refresh_slot_services() { :; }
start_stack
""", {"VM2API_DIR": tmp})
                self.assertEqual(result.returncode, 0, result.stderr)
                local_state = "redis" in expected
                self.assertEqual((root / "ports").read_text().strip(),
                                 f"{int('postgres' in expected)} {int('redis' in expected)} {int(local_state)}")
                calls = (root / "calls").read_text().splitlines()
                services = expected + (["redis-state"] if local_state else [])
                if "postgres" in services and "redis" in services and "redis-state" in services:
                    self.assertEqual(calls, ["pull", "up -d"])
                else:
                    self.assertEqual(calls, ["pull "+" ".join(services+["vm2api"]),
                                             *["up -d "+s for s in services], "up -d --no-deps vm2api"])

    def test_runtime_database_and_mount_drift_refuse_migration_or_normal_upgrade(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "data").mkdir()
            (root / "other").mkdir()
            for directory in ("data", "other"):
                (root / directory / "kin.db").touch()
            (root / "docker-compose.yml").write_text('services:\n  vm2api:\n    image: scratch\n    environment: {VM2API_DB_DRIVER: "${VM2API_DB_DRIVER:-postgres}"}\n    volumes: [./data:/opt/vm2api/data]\n')
            for live, container, disk, mount in [
                ("sqlite", "", "postgres", "data"), ("postgres", "postgres", "sqlite", "data"),
                ("sqlite", "sqlite", "sqlite", "other"), ("sqlite", "postgres", "postgres", "data"),
            ]:
                with self.subTest(live=live, container=container, disk=disk, mount=mount):
                    (root / ".env").write_text("VM2API_DB_DRIVER="+disk+"\n")
                    mounted = [{"Type":"bind","Source":str(root / mount),"Destination":"/opt/vm2api/data"}]
                    (root / "inspect.json").write_text(json.dumps([{"Config":{"Env":["VM2API_DB_DRIVER="+container]}, "Mounts":mounted}]))
                    (root / "live-engine").write_text(live)
                    for cmd in ("require_compatible_database v2.0.16 image", "AUTO_MIGRATE=1; resolve_sqlite_upgrade_choice v2.0.16 image"):
                        result = run_defs(DOCKER_INVENTORY + cmd, {"VM2API_DIR": tmp})
                        self.assertNotEqual(result.returncode, 0, result.stdout)
                        self.assertIn("不一致" if mount == "data" else "不同的 SQLite 文件", result.stderr)

    def test_first_source_install_previews_uninitialized_checkout_and_protects_old_binds(self):
        self.require_compose()
        for custom_db, missing_file in ((False, False), (True, False), (False, True)):
            with self.subTest(custom_db=custom_db, missing_file=missing_file), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                for name in ("docker-compose.yml", ".env.example"):
                    shutil.copyfile(INSTALLER.parent.parent / name, root / name)
                subprocess.run(["git", "init", "-q", tmp], check=True)
                subprocess.run(["git", "-C", tmp, "add", "docker-compose.yml", ".env.example"], check=True)
                subprocess.run(["git", "-C", tmp, "-c", "user.name=Fixture", "-c",
                                "user.email=fixture@invalid", "commit", "-qm", "initial checkout"], check=True)
                if custom_db:
                    (root / "legacy").mkdir()
                    (root / "legacy/kin.db").touch()
                    (root / "docker-compose.override.yml").write_text("services:\n  vm2api:\n    volumes: [./legacy:/opt/vm2api/data]\n")
                if missing_file:
                    (root / "docker-compose.override.yml").write_text("services:\n  vm2api:\n    env_file: [operator-secrets.env]\n")
                result = run_defs(DOCKER_INVENTORY + """
need_root() { :; }; require_cmds() { :; }; resolve_host_arch() { HOST_ARCH=amd64; }
fresh_clone() { touch "$INSTALL_DIR/prepared"; }; ensure_git_safe() { :; }
prepare_arch_env() { :; }; prepare_arm64_host() { :; }; start_stack() { touch "$INSTALL_DIR/started"; }
print_login_banner() { :; }; NO_START=1; TARGET_VERSION=v2.0.16
cmd_install
""", {"VM2API_DIR": tmp})
                clean = not custom_db and not missing_file
                self.assertEqual(result.returncode == 0, clean, result.stderr)
                for name in ("prepared", "started", ".env"):
                    self.assertEqual((root / name).exists(), clean, name)

    def require_compose(self):
        if not shutil.which("docker") or subprocess.run(["docker","compose","version"], capture_output=True).returncode:
            self.skipTest("requires Docker Compose config")

    def test_slot_maintenance_uses_own_project_container_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            result = run_defs('''
docker() {
  if [ "$1" = ps ]; then
    [[ "$*" == *"com.docker.compose.project.working_dir"* &&
       "$*" == *"label=com.docker.compose.service=vm2api"* && "$*" == *"label=com.docker.compose.oneoff=False"* ]] || return 1
    printf '["tenant-cid","%s"]\n' "$INSTALL_DIR"; return
  fi
  echo "$1:$2" >> "$INSTALL_DIR/trace"; [ "$2" = tenant-cid ]
}
refresh_slot_services
''', {"VM2API_DIR": tmp})
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((Path(tmp) / "trace").read_text().splitlines(), ["exec:tenant-cid"] * 2)

    def test_container_discovery_resolves_deployment_aliases_and_rejects_ambiguity(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            root, foreign = base / "first/production", base / "second/production"
            root.mkdir(parents=True); foreign.mkdir(parents=True)
            alias, foreign_alias = base / "old name", base / "other name"
            alias.symlink_to(root); foreign_alias.symlink_to(foreign)
            for cli_dir, labelled_dirs, rc, output in [
                (alias, [foreign_alias, root], 0, "cid-1"), (root, [alias, foreign_alias], 0, "cid-0"),
                (alias, [foreign_alias], 0, ""), (root, [alias, root], 1, ""),
            ]:
                with self.subTest(cli_dir=cli_dir, labelled_dirs=labelled_dirs):
                    (root / "inventory").write_text("".join(json.dumps([f"cid-{i}", str(path)]) + "\n"
                                                            for i, path in enumerate(labelled_dirs)))
                    result = run_defs('''
docker() {
  [[ "$*" == *"label=com.docker.compose.service=vm2api"* && "$*" == *"label=com.docker.compose.oneoff=False"* &&
     "$*" != *"label=com.docker.compose.project.working_dir="* ]] || return 1
  cat "$INSTALL_DIR/inventory"
}
database_control_container
''', {"VM2API_DIR": str(cli_dir)})
                    self.assertEqual(result.returncode, rc, result.stderr)
                    self.assertEqual(result.stdout.strip(), output)

    def test_compose_mutations_check_project_name_and_working_directory(self):
        self.require_compose()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp) / "first/production"
            foreign = Path(temp) / "second/production"
            for path in (root, foreign):
                path.mkdir(parents=True)
            (root / "docker-compose.yml").write_text("services: {vm2api: {image: fixture/control}}\n")
            env = {"VM2API_DIR": str(root), "COMPOSE_PROJECT_NAME": "tenant"}
            for name, directory, service, permitted in (
                ("tenant", foreign, "postgres", False), ("old-project", root, "vm2api", False),
                ("tenant", "", "vm2api", False), ("tenant", root, "vm2api", True),
                ("unrelated", foreign, "vm2api", True),
            ):
                (root / "inventory").write_text(json.dumps([name, str(directory), service]) + "\n")
                for operation in ("up -d vm2api", "down"):
                    with self.subTest(name=name, directory=directory, operation=operation):
                        (root / "trace").unlink(missing_ok=True)
                        result = run_defs('''
cd "$INSTALL_DIR"
docker() {
  [[ "$1" = ps && "$*" == *"label=com.docker.compose.project"* && "$*" == *"project.working_dir"* ]] || return 1
  cat inventory
}
compose_cli() {
  if [ "$1" = config ]; then command docker compose "$@"; else echo "$*" >> trace; fi
}
compose ''' + operation, env)
                        self.assertEqual(result.returncode == 0, permitted, result.stderr)
                        self.assertEqual((root / "trace").exists(), permitted)

    def test_postgres_and_redis_probes_never_fall_back_to_foreign_global_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for svc in ("postgres", "redis"):
                for has_owner in (False, True):
                    (root / "trace").unlink(missing_ok=True)
                    result = run_defs('''
env_get() { [ "$1" != REDIS_PASSWORD ] || printf fixture-password; }
sleep() { :; }
docker() {
  if [ "$1" = ps ]; then
    if [[ "$*" == *"com.docker.compose.project.working_dir"* &&
          "$*" == *"label=com.docker.compose.service=$SVC"* && "$*" == *"label=com.docker.compose.oneoff=False"* ]]; then
      printf '["other-service","/other/deployment"]\n'
      [ "$OWN" = 0 ] || printf '["own-service","%s"]\n' "$INSTALL_DIR"
    else return 1; fi
    return 0
  fi
  echo "$1:$2" >> "$INSTALL_DIR/trace"; [ "$2" = own-service ] || return 1
  [ "$SVC" != redis ] || echo PONG
}
wait_local_service_ready "$SVC"
''', {"VM2API_DIR": tmp, "OWN": str(int(has_owner)), "SVC": svc})
                    self.assertEqual(result.returncode == 0, has_owner or svc == "redis", result.stderr)
                    self.assertEqual((root / "trace").read_text().splitlines() if (root / "trace").exists() else [],
                                     ["exec:own-service"] if has_owner else [])


class SourceBuildRecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="source build ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.git("init", "-qb", "running")
        self.git("config", "user.name", "Fixture")
        self.git("config", "user.email", "fixture@invalid")
        for name, content in {".gitignore": ".env\n", ".dockerignore": "*.md\n",
                              "Dockerfile": "FROM scratch\n", "VERSION": "2.0.15\n",
                              "CHANGELOG.md": "releases\n", "docker-compose.yml": "compose\n",
                              "routing.json": "default\n", "release.txt": "old\n"}.items():
            (self.root / name).write_text(content)
        self.git("add", ".")
        self.git("commit", "-qm", "old")
        self.original = self.git("rev-parse", "HEAD")
        (self.root / "VERSION").write_text("2.0.16\n")
        (self.root / "release.txt").write_text("new\n")
        self.git("commit", "-qam", "new")
        self.target = self.git("rev-parse", "HEAD")
        self.git("tag", "v2.0.16")
        self.git("checkout", "-q", self.original, "--detach")
        self.git("branch", "-f", "running", self.original)
        self.git("checkout", "-q", "running")
        (self.root / ".env").write_text("KEEP=operator\n")
        (self.root / "routing.json").write_text("operator\n")
        self.git("add", "routing.json")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args], text=True, stderr=subprocess.DEVNULL).strip()

    def run_upgrade(self, *, fail_build=False, full_stack=False, fail_recreate=False,
                    stage_during_build=False, change_env_during_build=False):
        body = r'''
HOST_ARCH=amd64
ensure_git_safe() { :; }
prepare_crag_host() { :; }; prepare_docker_crag_apparmor() { :; }
resolve_local_db_ports() { :; }; wait_local_service_ready() { :; }
wait_health() { :; }; verify_db_runtime() { :; }; refresh_slot_services() { :; }
need_local_pg() { [ "$FULL_STACK" = 1 ]; }; need_local_redis() { [ "$FULL_STACK" = 1 ]; }
need_local_redis_state() { [ "$FULL_STACK" = 1 ]; }
upgrade_container_identity() { if [ -f "$INSTALL_DIR/recreated" ]; then echo new; else echo old; fi; }
compose() {
  echo "$*" >> "$INSTALL_DIR/calls"
  if [ "$1" = build ] || [[ "$*" == *--build* ]]; then
    if [ "$CHANGE_ENV_DURING_BUILD" = 1 ]; then
      rm "$INSTALL_DIR/.env"
      ln -s release.txt "$INSTALL_DIR/.env"
      return 1
    fi
    if [ "$STAGE_DURING_BUILD" = 1 ]; then
      echo old > "$INSTALL_DIR/release.txt"
      git -C "$INSTALL_DIR" add release.txt
      return 1
    fi
    [ "$FAIL_BUILD" != 1 ] || return 1
  fi
  if [ "$1" = up ]; then
    touch "$INSTALL_DIR/recreated"
    [ "$FAIL_RECREATE" != 1 ]
  fi
}
trap finish_upgrade_snapshot EXIT
snapshot_upgrade_state v2.0.16
checkout_tag v2.0.16
env_set KEEP prepared
start_stack
commit_upgrade_snapshot
'''
        return run_defs(body, {"VM2API_DIR": str(self.root), "VM2API_GITHUB_REPO": "fixture/source",
            "GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": f"url.{self.root.as_uri()}.insteadOf",
            "GIT_CONFIG_VALUE_0": "https://github.com/fixture/source.git",
            "FAIL_BUILD": str(int(fail_build)), "FULL_STACK": str(int(full_stack)),
            "FAIL_RECREATE": str(int(fail_recreate)), "STAGE_DURING_BUILD": str(int(stage_during_build)),
            "CHANGE_ENV_DURING_BUILD": str(int(change_env_during_build))})

    def test_build_failure_restores_source_env_and_preserves_staging_without_recreating(self):
        result = self.run_upgrade(fail_build=True)
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.original)
        self.assertEqual(self.git("branch", "--show-current"), "running")
        self.assertEqual((self.root / ".env").read_text(), "KEEP=operator\n")
        self.assertEqual(self.git("diff", "--cached", "--name-only"), "routing.json")
        self.assertEqual((self.root / ".dockerignore").read_text(), "*.md\n")
        self.assertFalse((self.root / "Dockerfile.dockerignore").exists())
        self.assertFalse((self.root / "recreated").exists())
        self.assertEqual((self.root / "calls").read_text(), "build vm2api\n")

    def test_successful_full_local_stack_preserves_project_scope_and_ignore_file(self):
        result = self.run_upgrade(full_stack=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual((self.root / "calls").read_text(), "build\nup -d --no-build\n")
        self.assertEqual((self.root / ".dockerignore").read_text(), "*.md\n")
        self.assertFalse((self.root / "Dockerfile.dockerignore").exists())

    def test_failed_recreation_keeps_source_matching_the_new_container(self):
        result = self.run_upgrade(fail_recreate=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.target)
        self.assertEqual((self.root / "calls").read_text(), "build vm2api\nup -d --no-build --no-deps vm2api\n")

    def test_changed_environment_link_prevents_recovery_from_overwriting_its_target(self):
        result = self.run_upgrade(change_env_during_build=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.target)
        self.assertTrue((self.root / ".env").is_symlink())
        self.assertEqual((self.root / "release.txt").read_text(), "new\n")

    def test_newly_staged_build_edit_is_not_consumed_by_recovery(self):
        result = self.run_upgrade(stage_during_build=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.git("rev-parse", "HEAD"), self.target)
        self.assertIn("release.txt", self.git("diff", "--cached", "--name-only"))
        self.assertFalse((self.root / "recreated").exists())


if __name__ == "__main__":
    unittest.main()
