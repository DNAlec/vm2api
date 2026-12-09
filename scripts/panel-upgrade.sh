#!/bin/sh
set -eu

ROOT=$1
PROJECT=$2
CONTAINER=$3
PREVIOUS_ID=$4
TAG=$5
ARCH=$6
shift 6
cd "$ROOT"
is_release_tag() {
  case "$1" in *[!v0-9a-z.-]*) return 1 ;; esac
  printf '%s\n' "$1" | grep -Eq '^v[0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9}(-nekocloud\.[0-9]{1,9})?$'
}
if ! is_release_tag "$TAG"; then
  echo 'Invalid release tag' >&2
  exit 1
fi
RELEASE_REPO=${VM2API_GITHUB_REPO:-DNAlec/vm2api}
if ! printf '%s\n' "$RELEASE_REPO" | grep -Eq '^[A-Za-z0-9][A-Za-z0-9_.-]*/[A-Za-z0-9][A-Za-z0-9_.-]*$'; then
  echo 'Invalid VM2API_GITHUB_REPO' >&2
  exit 1
fi

NL='
'
ROOT_REAL=$(pwd -P)
COMPOSE_ARGS=''
COMPOSE_FILE_LIST=''
ENV_DEST="$ROOT/.env"
EXPLICIT_ENV_FILES=''
PRIOR_ENV_ARGS=''
CHECK_ENV_FILE=''
validate_env_path() {
  [ -f "$1" ] || return 1
  canonical=$(readlink -f -- "$1") || return 1
  case "$canonical" in "$ROOT_REAL"/*) return 0 ;; *) return 1 ;; esac
}
while [ "${1:-}" = --env-file ]; do
  [ "$#" -ge 2 ] && validate_env_path "$2" || {
    echo 'Cannot replay the original --env-file; update on the host with its original Compose files.' >&2; exit 1;
  }
  case "$2" in *"$NL"*) exit 1 ;; esac
  if [ -n "$EXPLICIT_ENV_FILES" ]; then PRIOR_ENV_ARGS="$PRIOR_ENV_ARGS${NL}--env-file${NL}$ENV_DEST"; fi
  EXPLICIT_ENV_FILES="$EXPLICIT_ENV_FILES${NL}$2"
  # Later --env-file entries override earlier ones. Persist only to the last
  # file, so that the original deployment command resolves the same settings.
  ENV_DEST="$2"
  shift 2
done
validate_env_files() (
  set -f; IFS="$NL"
  # The standard service also references .env as a service env_file even when
  # project interpolation was launched with a separate --env-file list.
  [ ! -L "$ROOT/.env" ] || validate_env_path "$ROOT/.env" || return 1
  for file in $EXPLICIT_ENV_FILES; do validate_env_path "$file" || return 1; done
  [ ! -L "$ENV_DEST" ] || validate_env_path "$ENV_DEST"
)
validate_env_files || { echo 'Environment file link is not accessible inside the project.' >&2; exit 1; }

HAS_ARM64=no
HAS_BUILD=no
for file do
  case "$file" in *"$NL"*) exit 1 ;; esac
  COMPOSE_ARGS="$COMPOSE_ARGS${NL}-f${NL}$file"
  COMPOSE_FILE_LIST="${COMPOSE_FILE_LIST:+$COMPOSE_FILE_LIST:}$file"
  case "$file" in
    "$ROOT/docker-compose.arm64.yml"|docker-compose.arm64.yml) HAS_ARM64=yes ;;
    "$ROOT/docker-compose.build.yml"|docker-compose.build.yml) HAS_BUILD=yes ;;
  esac
done

DATA_DIR="data"
[ "$HAS_ARM64" = no ] || DATA_DIR=".local/arm64/data"

semver_ge() {
  a="${1#v}"
  b="${2#v}"
  a="${a%%-*}"
  b="${b%%-*}"
  a1=$(printf '%s' "$a" | awk -F. '{print ($1+0)}')
  a2=$(printf '%s' "$a" | awk -F. '{print ($2+0)}')
  a3=$(printf '%s' "$a" | awk -F. '{print ($3+0)}')
  b1=$(printf '%s' "$b" | awk -F. '{print ($1+0)}')
  b2=$(printf '%s' "$b" | awk -F. '{print ($2+0)}')
  b3=$(printf '%s' "$b" | awk -F. '{print ($3+0)}')
  [ "$a1" -gt "$b1" ] && return 0
  [ "$a1" -lt "$b1" ] && return 1
  [ "$a2" -gt "$b2" ] && return 0
  [ "$a2" -lt "$b2" ] && return 1
  [ "$a3" -ge "$b3" ]
}

env_value() {
  values=$(compose config --environment) || return 1
  printf '%s\n' "$values" | awk -v key="$1" 'index($0,key "=")==1 {print substr($0,length(key)+2); exit}'
}

compose() (
  # Newline is excluded from labelled paths. Keep spaces and glob characters
  # literal, and let repeated -f options take precedence over COMPOSE_FILE.
  set -f; IFS="$NL"
  set -- $COMPOSE_ARGS "$@"
  if [ -n "$EXPLICIT_ENV_FILES" ]; then
    set -- $PRIOR_ENV_ARGS --env-file "${CHECK_ENV_FILE:-$ENV_DEST}" "$@"
  fi
  env -u DOCKER_DEFAULT_PLATFORM -u VM2API_DB_DRIVER -u DB_DRIVER \
    -u VM2API_DATABASE_URL -u DATABASE_URL docker compose \
    --project-directory "$ROOT" --project-name "$PROJECT" "$@"
)

# Inspect the interpolation environment rather than the service's built-in
# postgres default: that default alone cannot establish that kin.db was migrated.
resolve_db_state() {
  DB_STATE=unset
  # A deployment can bind its database outside this checkout. The engine of
  # the backend that scheduled this helper is independent of that file path.
  [ -n "${VM2API_PANEL_DB_ENGINE:-}" ] || [ -f "$DATA_DIR/kin.db" ] || semver_ge "$TAG" "$PG_ONLY_MIN_VERSION" || return 0
  config_env=$(compose config --environment) || { echo 'Cannot resolve Compose database settings.' >&2; exit 1; }
  DB_STATE=$(printf '%s\n' "$config_env" | awk '
    /^VM2API_DB_DRIVER=/ { driver=tolower(substr($0,index($0,"=")+1)) }
    /^(VM2API_DATABASE_URL|DATABASE_URL)=postgres(ql)?:\/\// { pg_url=1 }
    END {
      if (driver=="sqlite" || driver=="sqlite3") print "sqlite"
      else if (driver=="pg" || driver=="postgres" || driver=="postgresql" || pg_url) print "postgres"
      else print "unset"
    }
  ')
  unset config_env
  intent=$DB_STATE
  evidence=$(service_db_state '') || return 1
  DB_STATE=${evidence%%:*}
  if [ "$DB_STATE" = postgres ] && [ "$intent" = sqlite ]; then
    echo 'The Compose service conflicts with the configured SQLite driver; reconcile the deployment on the host.' >&2
    return 1
  fi
  if [ "$DB_STATE" = postgres ] && [ "$intent" != postgres ] && [ "${VM2API_PANEL_DB_ENGINE:-}" != postgres ]; then
    # A literal service setting or service-level env_file also establishes PG
    # intent. The unexpanded built-in ${VM2API_DB_DRIVER:-postgres} does not.
    literal=$(service_db_state "${evidence#*:}" --no-interpolate) || return 1
    [ "${literal%%:*}" = postgres ] || DB_STATE=unset
  fi
}

service_db_state() {
  evidence_keys=$1; shift
  require_connection=no
  if [ "${VM2API_PANEL_DB_ENGINE:-}" = postgres ] && semver_ge "$TAG" "$PG_ONLY_MIN_VERSION"; then require_connection=yes; fi
  rendered=$(compose config "$@" --format json vm2api) || return 1
  printf '%s' "$rendered" | docker exec -i "$CONTAINER" node -e '
    const { environment = {}, env_file = [] } = JSON.parse(require("node:fs").readFileSync(0, "utf8")).services.vm2api
    const driverKey = environment.VM2API_DB_DRIVER ? "VM2API_DB_DRIVER" : "DB_DRIVER"
    const driver = String(environment[driverKey] || "").trim().toLowerCase()
    const keys = [driverKey, "VM2API_DATABASE_URL", "DATABASE_URL"]
    // A PG backend can use separate connection fields instead of a URL.
    // Older Compose files also supplied default PG hosts to SQLite, so only
    // accept a host on its own when the running backend has confirmed PG.
    if (process.argv[2] === "postgres") keys.push("VM2API_PG_HOST", "DATABASE_HOST", "PGHOST")
    const pg = (key) => key.endsWith("_DRIVER") ? ["postgres", "postgresql", "pg"].includes(String(environment[key] || "").trim().toLowerCase()) : key.endsWith("HOST") ? Boolean(String(environment[key] || "").trim()) : /^postgres(ql)?:\/\//.test(environment[key])
    if (process.argv[3] === "yes" && !["sqlite", "sqlite3"].includes(driver)) {
      const url = environment.VM2API_DATABASE_URL || environment.DATABASE_URL
      if (url ? !/^postgres(ql)?:\/\//.test(url) : !keys.some(key => key.endsWith("HOST") && pg(key))) {
        console.error("The target service lacks PostgreSQL connection settings; the running backend was kept.")
        process.exit(1)
      }
    }
    // --no-interpolate retains env_file paths rather than expanding the files.
    // A PG key present in the rendered service and absent from its raw overrides
    // must have come from the service env_file. An unrelated env_file is not proof.
    const evidence = process.argv[1]
      ? process.argv[1].split(",").filter(key => pg(key) || (!Object.hasOwn(environment, key) && env_file.length > 0))
      : keys.filter(pg)
    console.log(["sqlite", "sqlite3"].includes(driver) ? "sqlite" : evidence.length ? "postgres:" + evidence.join(",") : "unset")
  ' "$evidence_keys" "${VM2API_PANEL_DB_ENGINE:-}" "$require_connection"
}

PG_ONLY_MIN_VERSION="${VM2API_PG_ONLY_MIN_VERSION:-2.0.0}"
SQLITE_LAST_TAG="${VM2API_SQLITE_LAST_TAG:-v1.5.160}"
check_db_upgrade() {
  resolve_db_state || { echo 'Cannot resolve Compose database settings.' >&2; exit 1; }
  case "${VM2API_PANEL_DB_ENGINE:-}:$DB_STATE" in
    postgres:postgres|sqlite:sqlite|sqlite:unset|:*) ;;
    *) echo 'The Compose database does not match the running backend; reconcile the deployment on the host before upgrading.' >&2; exit 1 ;;
  esac
  [ "$DB_STATE" != postgres ] && semver_ge "$TAG" "$PG_ONLY_MIN_VERSION" || return 0
  echo "Refusing in-panel upgrade to $TAG: PostgreSQL is not confirmed for the target service." >&2
  echo "Target $TAG requires PostgreSQL 18 + Redis 8. Run on the host instead:" >&2
  echo "  Migrate to PG18 + Redis 8: curl -sSL https://raw.githubusercontent.com/$RELEASE_REPO/main/deploy/install.sh | sudo env VM2API_GITHUB_REPO=$RELEASE_REPO bash -s -- upgrade --migrate-pg --version $TAG" >&2
  keep_label="current installed version"
  keep_env=""
  if [ -n "${VM2API_SQLITE_LAST_TAG:-}" ]; then
    if ! is_release_tag "$SQLITE_LAST_TAG" || semver_ge "$SQLITE_LAST_TAG" "$PG_ONLY_MIN_VERSION"; then
      echo 'Invalid VM2API_SQLITE_LAST_TAG' >&2
      exit 78
    fi
    keep_label="$SQLITE_LAST_TAG"
    keep_env=" VM2API_SQLITE_LAST_TAG=$SQLITE_LAST_TAG"
  elif [ "$(printf '%s' "$RELEASE_REPO" | tr '[:upper:]' '[:lower:]')" = dofastted/vm2api ]; then
    case "$(env_value VM2API_IMAGE | tr '[:upper:]' '[:lower:]')" in ''|ghcr.io/dofastted/vm2api) keep_label="$SQLITE_LAST_TAG" ;; esac
  fi
  echo "  Keep SQLite ($keep_label): curl -sSL https://raw.githubusercontent.com/$RELEASE_REPO/main/deploy/install.sh | sudo env VM2API_GITHUB_REPO=$RELEASE_REPO$keep_env bash -s -- upgrade --keep-sqlite" >&2
  exit 78
}
check_db_upgrade

IMAGE_TAG=''
DEFAULT_FORK_IMAGE=''
TARGET_IMAGE_ID=''

# Use temporary image overrides until verification, or until failure handling
# detects that Compose has already replaced the control-plane container.
compose_target() {
  if [ -n "${IMAGE_TAG:-}" ]; then
    if [ -n "${DEFAULT_FORK_IMAGE:-}" ]; then
      VM2API_IMAGE="$DEFAULT_FORK_IMAGE" VM2API_IMAGE_TAG="$IMAGE_TAG" compose "$@"
    else
      VM2API_IMAGE_TAG="$IMAGE_TAG" compose "$@"
    fi
  else
    compose "$@"
  fi
}

write_image_settings() {
  awk -v image="$DEFAULT_FORK_IMAGE" -v tag="$IMAGE_TAG" '
    /^[[:space:]]*(export[[:space:]]+)?VM2API_IMAGE[[:space:]]*=/ && image!="" {
      if (!seen_image++) print "VM2API_IMAGE=" image
      next
    }
    /^[[:space:]]*(export[[:space:]]+)?VM2API_IMAGE_TAG[[:space:]]*=/ {
      if (!seen_tag++) print "VM2API_IMAGE_TAG=" tag
      next
    }
    {print}
    END {
      if (image!="" && !seen_image) print "VM2API_IMAGE=" image
      if (!seen_tag) print "VM2API_IMAGE_TAG=" tag
    }
  ' "$1" > "$2"
}

rendered_image() {
  model=$(compose "$@" config --format json vm2api) || return 1
  printf '%s' "$model" | docker exec -i "$CONTAINER" node -e '
    const image=JSON.parse(require("node:fs").readFileSync(0,"utf8")).services.vm2api.image
    if (!image) process.exit(1); console.log(image)
  '
}

persist_image_config() (
  # Stage alongside the actual file. sed -i would sever an operator's link,
  # and a fixed .bak path could overwrite a backup belonging to the operator.
  validate_env_files || return 1
  dest=$ENV_DEST
  if [ -L "$dest" ]; then
    [ -f "$dest" ] && dest=$(readlink -f "$dest") || { echo 'Invalid environment symlink.' >&2; return 1; }
  fi
  [ ! -e "$dest" ] || [ -f "$dest" ] || return 1
  stage=$(mktemp "${dest}.XXXXXXXX") || return 1
  trap 'rm -f -- "$stage"' EXIT
  input=/dev/null
  if [ -f "$dest" ]; then
    cp -p -- "$dest" "$stage" || return 1
    input=$dest
  fi
  write_image_settings "$input" "$stage" || return 1
  if [ "${1:-}" = check ]; then
    # Interpolation in an earlier --env-file can capture the old tag. Compare
    # the actual images before pulling or recreating; never overwrite the wrong
    # layer and leave the next host-side 'up' pointing at a different image.
    if [ -n "$DEFAULT_FORK_IMAGE" ]; then
      target=$(VM2API_IMAGE="$DEFAULT_FORK_IMAGE" VM2API_IMAGE_TAG="$IMAGE_TAG" rendered_image) || return 1
    else
      target=$(VM2API_IMAGE_TAG="$IMAGE_TAG" rendered_image) || return 1
    fi
    durable=$(CHECK_ENV_FILE="$stage" rendered_image) || return 1
    case "$target" in *:"$IMAGE_TAG") [ "$target" = "$durable" ] ;; *) return 1 ;; esac
  else
    mv -f -- "$stage" "$dest"
  fi
)

staged_checkout_is_safe() (
  # checkout can silently consume a staged edit already identical to the new
  # commit. A failed build followed by checkout of the old ref would lose it.
  staged=$(mktemp) || return 1
  trap 'rm -f -- "$staged"' EXIT
  git diff --cached --name-only --no-renames -z "$1" -- > "$staged" || return 1
  [ ! -s "$staged" ] || xargs -0 git --literal-pathspecs diff --quiet "$1" "$2" -- < "$staged"
)

environment_path_is_safe() (
  # Git does not follow a pathspec through a symlink. Check every link that
  # resolves the path (including links in link targets), then the actual file.
  dir=$ROOT_REAL
  case "$1" in "$ROOT"/*) rest=${1#"$ROOT"/} ;; *) return 1 ;; esac
  hops=0
  while [ -n "$rest" ]; do
    part=${rest%%/*}
    if [ "$part" = "$rest" ]; then rest=''; else rest=${rest#*/}; fi
    case "$part" in
      ''|.) continue ;;
      ..) [ "$dir" != "$ROOT_REAL" ] || return 1; dir=${dir%/*}; continue ;;
    esac
    entry="$dir/$part"
    if [ -L "$entry" ]; then
      git --literal-pathspecs diff --quiet "$SOURCE_HEAD" "$SOURCE_TARGET" -- "$entry" || return 1
      hops=$((hops+1)); [ "$hops" -le 40 ] || return 1
      # Preserve trailing newlines long enough to reject an ambiguous link.
      link=$(readlink -- "$entry" && printf '.') || return 1
      link=${link%.}; link=${link%"$NL"}
      case "$link" in
        *"$NL"*) return 1 ;;
        "$ROOT_REAL"/*) dir=$ROOT_REAL; link=${link#"$ROOT_REAL"/} ;;
        "$ROOT_REAL") dir=$ROOT_REAL; link=. ;;
        /*) return 1 ;;
      esac
      rest="$link${rest:+/$rest}"
    elif [ -n "$rest" ]; then
      # An untracked env file may live below a directory that the target tag
      # converts to a symlink. Its own path need not occur in either commit.
      target_entry=$(git --literal-pathspecs ls-tree "$SOURCE_TARGET" -- "$entry") || return 1
      case "$target_entry" in ''|'040000 '*) ;; *) return 1 ;; esac
      dir=$entry
    else
      git --literal-pathspecs diff --quiet "$SOURCE_HEAD" "$SOURCE_TARGET" -- "$entry" || return 1
    fi
  done
)

environment_checkout_is_safe() (
  set -f; IFS="$NL"
  for file in "$ROOT/.env" $EXPLICIT_ENV_FILES; do environment_path_is_safe "$file" || return 1; done
)

restore_source() {
  # Do not reset a branch moved by somebody else during the build.
  if [ "$(git rev-parse HEAD)" != "$SOURCE_TARGET" ]; then
    echo 'Source HEAD changed during the upgrade; leaving it for manual recovery.' >&2
    return 1
  fi
  staged_checkout_is_safe "$SOURCE_TARGET" "$SOURCE_HEAD" || {
    echo 'Rollback would consume a staged change made during the upgrade; the index was kept.' >&2; return 1;
  }
  if [ -n "$SOURCE_BRANCH" ]; then
    [ "$(git rev-parse "refs/heads/$SOURCE_BRANCH")" = "$SOURCE_HEAD" ] || return 1
    git checkout --no-overwrite-ignore "$SOURCE_BRANCH" || return 1
  else
    git checkout --no-overwrite-ignore --detach "$SOURCE_HEAD" || return 1
  fi
  echo 'Restored the previous source checkout.' >&2
}

finish_upgrade_on_failure() {
  result=$?
  trap - EXIT
  remove_env_backup=yes
  if [ "$result" -ne 0 ]; then
    running_id=$(docker inspect --format '{{.Id}}' "$CONTAINER" 2>/dev/null || true)
    running_image=$(docker inspect --format '{{.Image}}' "$CONTAINER" 2>/dev/null || true)
    if [ "$RECREATE_ATTEMPTED" = yes ] && [ -n "$running_id" ] && [ "$running_id" != "$PREVIOUS_ID" ]; then
      if [ -n "$IMAGE_TAG" ]; then
        # A replacement can still run the old image (e.g. a pinned override).
        # Persist VERSION only after the backend itself confirms the release.
        version_status=0
        probe version "$TAG" || version_status=$?
        if [ "$version_status" = 0 ]; then
          echo 'Upgrade failed after container replacement; recording the verified running version.' >&2
          if ! persist_image_config || ! printf '%s\n' "${TAG#v}" > VERSION; then
            echo 'Could not record the verified version; inspect the running container and .env manually.' >&2
          fi
        elif [ "$version_status" != 2 ] && [ -n "$TARGET_IMAGE_ID" ] && [ "$running_image" = "$TARGET_IMAGE_ID" ] && [ "$running_image" != "$PREVIOUS_IMAGE" ]; then
          echo 'Replacement runs the pulled target image; recording its image settings, but the backend version could not be verified.' >&2
          persist_image_config || echo 'Could not record target image configuration; inspect the running container and .env manually.' >&2
        else
          echo 'Could not confirm the requested release is running; preserving the previous image settings and VERSION.' >&2
        fi
      fi
    elif [ "$RECREATE_ATTEMPTED" = yes ] && [ -z "$running_id" ]; then
      remove_env_backup=no
      echo 'Could not determine the running container; inspect the container and .env manually.' >&2
    elif [ -n "$SQLITE_ENV_BACKUP" ]; then
      if [ "$SQLITE_ENV_EXISTED" = yes ]; then
        validate_env_files && cp -p "$SQLITE_ENV_BACKUP" "$ENV_DEST" || remove_env_backup=no
      else
        rm -f "$ENV_DEST" || remove_env_backup=no
      fi
    fi
    if [ "$SOURCE_SWITCHED" = yes ] && { [ "$RECREATE_ATTEMPTED" = no ] || [ "$running_id" = "$PREVIOUS_ID" ]; }; then
      restore_source || echo "Could not restore previous source $SOURCE_HEAD; inspect local Git changes." >&2
    fi
  fi
  if [ -n "$SQLITE_ENV_BACKUP" ]; then
    if [ "$remove_env_backup" = yes ]; then rm -f "$SQLITE_ENV_BACKUP"
    else echo "Previous .env backup retained at $SQLITE_ENV_BACKUP." >&2; fi
  fi
  exit "$result"
}

# Use the HTTP server's kernel client, so this also catches auth/protocol regressions.
# Busy kernels may have no idle slots; process health still has to survive the update.
probe() {
  docker exec "$CONTAINER" node --input-type=module -e '
    const [mode, target, baseline = "[]"] = process.argv.slice(1)
    const port = process.env.PORT || "8787"
    const base = `http://127.0.0.1:${port}`
    const key = process.env.KIN_API_KEY || process.env.VM2API_API_KEY || ""
    const refill = Number(process.env.KIN_RATE_REFILL || 1)
    const interval = Number.isFinite(refill) && refill > 0 ? Math.min(30000, Math.ceil(1000 / refill)) : 1000
    const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
    let nextRequestAt = 0

    async function json(path) {
      for (let attempt = 0; ; attempt++) {
        await sleep(Math.max(0, nextRequestAt - Date.now()))
        nextRequestAt = Date.now() + interval
        const res = await fetch(`${base}${path}`, {
          headers: { Authorization: `Bearer ${key}` },
          signal: AbortSignal.timeout(12000),
        })
        if (res.ok) {
          const body = await res.json()
          return body.data || body
        }
        const retryAfter = res.headers.get("retry-after")
        await res.body?.cancel()
        if (res.status !== 429 || attempt >= 3) throw new Error(`${path}: HTTP ${res.status}`)

        const retryMs = retryAfter === null ? 0 : /^\d+$/.test(retryAfter)
          ? Number(retryAfter) * 1000
          : Date.parse(retryAfter) - Date.now()
        const delay = Math.max(interval, 2000 * 2 ** attempt, Number.isFinite(retryMs) ? retryMs : 0)
        if (delay > 30000) throw new Error(`${path}: HTTP 429; Retry-After exceeds the 30s probe retry limit`)
        console.error(`${path}: HTTP 429; retrying in ${delay}ms`)
        nextRequestAt = Date.now() + delay
      }
    }
    function kernelHealthy(detail) {
      const kernel = detail.kernel
      const health = kernel?.codex_health || kernel?.rust_health || kernel?.go_health
      return health?.status === 200 && health.process_up !== false && health.healthy !== false
    }
    try {
      if (mode === "snapshot") {
        const list = await json("/api/panel/vms")
        const vms = Array.isArray(list) ? list : list.items
        if (!Array.isArray(vms)) throw new Error("Invalid slot list")
        const healthy = []
        for (const vm of vms.filter(vm => vm.status === "running")) {
          if (kernelHealthy(await json(`/api/panel/vms/${encodeURIComponent(vm.id)}`))) {
            healthy.push(vm.id)
          }
        }
        console.log(JSON.stringify(healthy))
      } else {
        const health = await fetch(`${base}/health`, { signal: AbortSignal.timeout(4000) })
        if (!health.ok) throw new Error(`Backend health: HTTP ${health.status}`)
        const version = await json("/api/panel/version")
        // Older fork releases reported an empty current_tag for a fork VERSION.
        const raw = String(version.current || "").trim()
        const reported = version.current_tag || (raw.startsWith("v") ? raw : "v" + raw)
        if (reported !== target) {
          console.error(`Backend still at ${reported}`)
          process.exit(2)
        }
        for (const id of JSON.parse(baseline)) {
          if (!kernelHealthy(await json(`/api/panel/vms/${encodeURIComponent(id)}`))) {
            throw new Error(`Previously healthy slot ${id} failed kernel verification`)
          }
        }
      }
    } catch (error) {
      console.error(error.message)
      process.exit(1)
    }
  ' "$@"
}

source_staged_checkout_safe() (
  staged=$(mktemp) || return 1
  trap 'rm -f "$staged"' EXIT
  git diff --cached --name-only --no-renames -z "$1" -- > "$staged" || return 1
  [ ! -s "$staged" ] || xargs -0 git --literal-pathspecs diff --quiet "$1" "$2" -- < "$staged"
)

source_environment_checkout_safe() (
  # Check every link, including links in directory targets, before checkout.
  # The helper can only replay paths available through its project mount.
  dir=$(pwd -P); base=$dir; rest=.env; hops=0
  while [ -n "$rest" ]; do
    part=${rest%%/*}
    if [ "$part" = "$rest" ]; then rest=''; else rest=${rest#*/}; fi
    case "$part" in
      ''|.) continue ;;
      ..) [ "$dir" != "$base" ] || return 1; dir=${dir%/*}; continue ;;
    esac
    entry="$dir/$part"
    if [ -L "$entry" ]; then
      git --literal-pathspecs diff --quiet "$1" "$2" -- "$entry" || return 1
      hops=$((hops+1)); [ "$hops" -le 40 ] || return 1
      link=$(readlink -- "$entry" && printf '.') || return 1
      link=${link%?}
      link=${link%?}
      case "$link" in
        "$base"/*) dir=$base; link=${link#"$base"/} ;;
        "$base") dir=$base; link=. ;;
        /*) return 1 ;;
      esac
      rest="$link${rest:+/$rest}"
    elif [ -n "$rest" ]; then
      target=$(git --literal-pathspecs ls-tree "$2" -- "$entry") || return 1
      case "$target" in ''|'040000 '*) ;; *) return 1 ;; esac
      dir=$entry
    else
      git --literal-pathspecs diff --quiet "$1" "$2" -- "$entry" || return 1
    fi
  done
)

# Tracked defaults that the panel rewrites at runtime. A plain checkout refuses to switch when the
# operator edited one of them and the release changed it too, so set the edit aside, let the checkout
# take the release version, then put the edit back (the loader merges new defaults over it).
OPERATOR_CONFIG_FILES='src/config/routing.json src/config/intercept-rules.json src/config/distill-rules.json'

operator_config_set_aside() {
  for f in $OPERATOR_CONFIG_FILES; do
    [ -f "$f" ] && ! git diff --quiet -- "$f" && git diff --cached --quiet -- "$f" &&
      ! git diff --quiet "$1" "$2" -- "$f" || continue
    mkdir -p "$SOURCE_SNAPSHOT/operator-config/${f%/*}" &&
      cp -p "$f" "$SOURCE_SNAPSHOT/operator-config/$f" &&
      git checkout -- "$f" || return 1
  done
}

operator_config_put_back() {
  for f in $OPERATOR_CONFIG_FILES; do
    [ -f "$SOURCE_SNAPSHOT/operator-config/$f" ] || continue
    cp -p "$SOURCE_SNAPSHOT/operator-config/$f" "$f" || return 1
    echo "Kept the operator-modified $f; the release also changed it." >&2
  done
}

operator_config_reset_to_index() {
  for f in $OPERATOR_CONFIG_FILES; do
    [ -f "$SOURCE_SNAPSHOT/operator-config/$f" ] || continue
    git checkout -- "$f" || return 1
  done
}

finish_source_upgrade() {
  status=$?
  trap - EXIT
  restored=yes
  running_id=''
  if [ "$status" -ne 0 ] && [ "$SOURCE_SWITCHED" = yes ] && [ "$RECREATE_ATTEMPTED" = yes ]; then
    running_id=$(docker inspect --format '{{.Id}}' "$CONTAINER" 2>/dev/null || true)
  fi
  if [ "$status" -ne 0 ] && [ "$SOURCE_SWITCHED" = yes ] && [ "$RECREATE_ATTEMPTED" = no ]; then
    if [ "$(git rev-parse HEAD)" != "$SOURCE_TARGET" ] ||
       ! source_staged_checkout_safe "$SOURCE_TARGET" "$SOURCE_HEAD" ||
       ! source_environment_checkout_safe "$SOURCE_TARGET" "$SOURCE_HEAD"; then
      restored=no
    else
      operator_config_reset_to_index || restored=no
      if [ "$restored" = no ]; then :
      elif [ -n "$SOURCE_BRANCH" ]; then
        [ "$(git rev-parse "refs/heads/$SOURCE_BRANCH")" = "$SOURCE_HEAD" ] &&
          git checkout --no-overwrite-ignore "$SOURCE_BRANCH" || restored=no
      else
        git checkout --no-overwrite-ignore --detach "$SOURCE_HEAD" || restored=no
      fi
    fi
    if [ "$restored" = yes ]; then
      operator_config_put_back || restored=no
    fi
    if [ "$restored" = yes ]; then echo 'Restored the previous source checkout and .env.' >&2
    else echo "Could not safely restore source; preserved snapshot: $SOURCE_SNAPSHOT" >&2; fi
  fi
  if [ "$status" -ne 0 ] && [ "$SOURCE_SWITCHED" = yes ] &&
     { [ "$RECREATE_ATTEMPTED" = no ] || [ "$running_id" = "$PREVIOUS_ID" ]; }; then
    if [ -f "$SOURCE_SNAPSHOT/env" ]; then cp -p "$SOURCE_SNAPSHOT/env" .env || restored=no
    else rm -f .env || restored=no; fi
  fi
  if [ "$status" -ne 0 ] && [ "$SOURCE_SWITCHED" = no ]; then
    operator_config_put_back || restored=no
  fi
  if [ -n "$SQLITE_ENV_BACKUP" ]; then
    if [ "$status" -ne 0 ] && [ "$RECREATE_ATTEMPTED" = yes ] &&
       { [ -z "$running_id" ] || [ "$running_id" != "$PREVIOUS_ID" ]; }; then
      echo "SQLite protection remains in the environment because container replacement may have occurred." >&2
    else
      rm -f "$SQLITE_ENV_BACKUP"
    fi
  fi
  [ "$restored" != yes ] || rm -rf "$SOURCE_SNAPSHOT"
  exit "$status"
}

# Let the update request return before replacing its own HTTP server.
sleep 2
BASELINE=$(probe snapshot "$TAG")
echo "Recording healthy slot kernels before upgrade: $BASELINE"
PREVIOUS_IMAGE=''
SQLITE_ENV_BACKUP=''
SQLITE_ENV_EXISTED=no
SOURCE_SWITCHED=no
RECREATE_ATTEMPTED=no
trap finish_upgrade_on_failure EXIT
if [ -e .git ]; then
  if [ "$ARCH" = arm64 ]; then
    [ "$HAS_ARM64" = yes ] || { echo 'ARM64 source install lacks docker-compose.arm64.yml' >&2; exit 1; }
  fi
  export GIT_TERMINAL_PROMPT=0
  command -v git >/dev/null || apk add --no-cache git >/dev/null
  git config --global --add safe.directory "$ROOT"
  SOURCE_HEAD=$(git rev-parse --verify HEAD)
  SOURCE_BRANCH=$(git symbolic-ref -q --short HEAD || true)
  SOURCE_SWITCHED=no
  RECREATE_ATTEMPTED=no
  SOURCE_SNAPSHOT=$(mktemp -d)
  trap finish_source_upgrade EXIT
  if [ -e .env ] || [ -L .env ]; then
    [ -f .env ] && cp -pL .env "$SOURCE_SNAPSHOT/env" || exit 1
  fi
  # Resolve the requested upstream tag without replacing same-named local tags.
  # Use the install's own remote (mirrors and forks); fall back to the official repository only without one.
  SOURCE_REMOTE=$(git remote get-url origin 2>/dev/null || true)
  [ -n "$SOURCE_REMOTE" ] || SOURCE_REMOTE=https://github.com/dofastted/vm2api.git
  git fetch --no-tags "$SOURCE_REMOTE" "refs/tags/$TAG"
  SOURCE_TARGET=$(git rev-parse --verify 'FETCH_HEAD^{commit}')
  if ! git diff --quiet -- src/config/claude-code-spec.json src/config/agy-acp-spec.json ||
     ! git diff --cached --quiet -- src/config/claude-code-spec.json src/config/agy-acp-spec.json; then
    echo 'Release protocol specs have local changes; reconcile them before upgrading.' >&2
    exit 1
  fi
  source_staged_checkout_safe "$SOURCE_HEAD" "$SOURCE_TARGET" || { echo 'The target changes staged paths; reconcile the index before upgrading.' >&2; exit 1; }
  source_environment_checkout_safe "$SOURCE_HEAD" "$SOURCE_TARGET" || { echo 'The target changes the active .env or its links.' >&2; exit 1; }
  # Git carries non-conflicting operator changes. Clean defaults, including
  # every protocol spec, must advance with the release instead of being copied back.
  operator_config_set_aside "$SOURCE_HEAD" "$SOURCE_TARGET" || exit 1
  git checkout --no-overwrite-ignore --detach "$SOURCE_TARGET"
  SOURCE_SWITCHED=yes
  operator_config_put_back || exit 1
  if [ "$ARCH" = amd64 ]; then
    case ":$COMPOSE_FILE_LIST:" in
      *":$ROOT/docker-compose.build.yml:"*) ;;
      *)
        COMPOSE_FILE_LIST="$COMPOSE_FILE_LIST:$ROOT/docker-compose.build.yml"
        COMPOSE_ARGS="$COMPOSE_ARGS${NL}-f${NL}$ROOT/docker-compose.build.yml"
        ;;
    esac
  fi
  (
    ignore=Dockerfile.dockerignore
    [ "$ARCH" != arm64 ] || ignore=deploy/Dockerfile.arm64-control.dockerignore
    if [ -f "${ignore%.dockerignore}" ] && [ -f .dockerignore ] && grep -Fqx '*.md' .dockerignore &&
       ! grep -Fqx '!CHANGELOG.md' .dockerignore && [ ! -e "$ignore" ] && [ ! -L "$ignore" ]; then
      (set -C; : > "$ignore") || exit 1
      trap 'rm -f -- "$ignore"' EXIT
      cat .dockerignore > "$ignore"
      printf '\n!CHANGELOG.md\n' >> "$ignore"
    fi
    compose build vm2api
  )
else
  IMAGE_TAG=$TAG
  [ "$ARCH" != arm64 ] || IMAGE_TAG=$TAG-arm64
  # Newer fork installs persist the image repository. Older installs may rely
  # on Compose's upstream default; select the fork image for those installs.
  DEFAULT_FORK_IMAGE=''
  IMAGE_CONFIG=$(env_value VM2API_IMAGE)
  if [ "$(printf '%s' "$RELEASE_REPO" | tr '[:upper:]' '[:lower:]')" = dnalec/vm2api ] && [ -z "$IMAGE_CONFIG" ]; then
    DEFAULT_FORK_IMAGE=ghcr.io/dnalec/vm2api
  fi
  if [ -n "$EXPLICIT_ENV_FILES" ] && ! persist_image_config check; then
    echo 'Cannot persist the target image with the original --env-file order; update using the original Compose invocation on the host.' >&2
    exit 1
  fi
  # Pull with temporary overrides so a failed download leaves .env intact.
  compose_target pull vm2api
  # Image upgrades do not refresh Compose files. Add only the bind missing
  # from the effective configuration; leave operator files and mounts alone.
  CONFIG=$(compose_target config --format json vm2api)
  SERVICE_CONFIG=$(printf '%s' "$CONFIG" | docker exec -i "$CONTAINER" node -e '
    try {
      const { image, volumes = [] } = JSON.parse(require("node:fs").readFileSync(0, "utf8")).services.vm2api
      console.log(volumes.some(({ target }) => target === "/run/crag-host-machine-id") ? "yes" : "no")
      console.log(image || "")
    } catch {
      console.error("Could not inspect the vm2api Compose mounts")
      process.exit(1)
    }
  ')
  unset CONFIG
  HAS_CRAG_BIND=$(printf '%s\n' "$SERVICE_CONFIG" | head -n 1)
  IMAGE_REF=$(printf '%s\n' "$SERVICE_CONFIG" | sed -n '2p')
  case "$IMAGE_REF" in
    *:"$IMAGE_TAG") TARGET_IMAGE_ID=$(docker image inspect --format '{{.Id}}' "$IMAGE_REF") ;;
  esac
  if [ "$HAS_CRAG_BIND" = no ]; then
    # Keep the overlay on disk: Compose records its path for later panel upgrades.
    CRAG_BIND_FILE=$(mktemp "$ROOT/.vm2api-crag-host-machine-id.XXXXXX")
    cat > "$CRAG_BIND_FILE" <<'EOF'
services:
  vm2api:
    volumes:
      - type: bind
        source: "${VM2API_CRAG_HOST_ID_FILE:-/etc/machine-id}"
        target: /run/crag-host-machine-id
        read_only: true
        bind:
          create_host_path: false
EOF
    chmod 0644 "$CRAG_BIND_FILE"
    COMPOSE_ARGS="$COMPOSE_ARGS${NL}-f${NL}$CRAG_BIND_FILE"
  fi
fi

if [ -n "$IMAGE_TAG" ]; then
  PREVIOUS_IMAGE=$(docker inspect --format '{{.Image}}' "$CONTAINER")
fi

# Protect existing SQLite deployments from Compose's PostgreSQL default. Save
# .env before adding the setting, so a failure before replacement can undo it.
if [ "${VM2API_PANEL_DB_ENGINE:-}" = sqlite ] || [ -f "$DATA_DIR/kin.db" ]; then
  if [ "$DB_STATE" = unset ]; then
    backup_file=$(mktemp "$ROOT/.vm2api-env-backup.XXXXXX")
    if [ -f "$ENV_DEST" ]; then
      if ! cp -p "$ENV_DEST" "$backup_file"; then
        rm -f "$backup_file"
        exit 1
      fi
      SQLITE_ENV_EXISTED=yes
    fi
    SQLITE_ENV_BACKUP=$backup_file
    printf '\nVM2API_DB_DRIVER=sqlite\n' >> "$ENV_DEST"
    if [ "${VM2API_PANEL_DB_ENGINE:-}" = sqlite ]; then
      pinned=$(service_db_state '') && [ "${pinned%%:*}" = sqlite ] || {
        echo 'The service does not honor the SQLite pin; upgrade cancelled.' >&2; exit 1;
      }
    fi
  fi
fi

resolve_stop_grace_seconds() {
  raw="${VM2API_STOP_GRACE_SECONDS:-${VM2API_STOP_GRACE_PERIOD:-}}"
  if [ -z "$raw" ] && [ -f .env ]; then
    raw=$(awk -F= '/^[[:space:]]*(VM2API_STOP_GRACE_SECONDS|VM2API_STOP_GRACE_PERIOD)[[:space:]]*=/ {
      val=substr($0, index($0, "=") + 1)
      sub(/^[[:space:]]+/, "", val)
      sub(/[[:space:]]*(#.*)?$/, "", val)
      gsub(/^["'\'']|["'\'']$/, "", val)
      last=val
    } END { if (last != "") print last }' .env 2>/dev/null || true)
  fi
  raw="${raw%s}"
  case "$raw" in
    ''|*[!0-9]*) printf '45\n' ;;
    *)
      if [ "$raw" -gt 0 ]; then
        printf '%s\n' "$raw"
      else
        printf '45\n'
      fi
      ;;
  esac
}

STOP_GRACE_SECONDS=$(resolve_stop_grace_seconds)
RECREATE_ATTEMPTED=yes
compose_target up -d --no-deps --force-recreate -t "$STOP_GRACE_SECONDS" vm2api
CURRENT_ID=$(docker inspect --format '{{.Id}}' "$CONTAINER")
if [ "$CURRENT_ID" = "$PREVIOUS_ID" ]; then
  echo 'Compose did not replace the running control plane' >&2
  exit 1
fi
[ -z "$SQLITE_ENV_BACKUP" ] || rm -f "$SQLITE_ENV_BACKUP"
SQLITE_ENV_BACKUP=''
if [ -z "$IMAGE_TAG" ]; then trap - EXIT; fi

# Check the backend and previously healthy slots, rather than trusting VERSION.
attempt=0
while [ "$attempt" -lt 45 ]; do
  if probe verify "$TAG" "$BASELINE"; then
    if [ -n "$IMAGE_TAG" ]; then
      persist_image_config
      printf '%s\n' "${TAG#v}" > VERSION
      trap - EXIT
    else
      [ -e .git ] || printf '%s\n' "${TAG#v}" > VERSION
    fi
    # Sync pinned crag-debian13 OS assets into host-mounted share/os/crag-debian13 (#2784).
    if [ "$ARCH" = amd64 ] && docker exec "$CONTAINER" test -f /opt/vm2api/scripts/fetch-payload.mjs >/dev/null 2>&1; then
      if ! docker exec "$CONTAINER" node /opt/vm2api/scripts/fetch-payload.mjs --dest /opt/vm2api --manifest /opt/vm2api/deploy/payload.json --check --crag-debian13 --if-pinned >/dev/null 2>&1; then
        echo "Syncing crag-debian13 OS assets..."
        if ! docker exec "$CONTAINER" node /opt/vm2api/scripts/fetch-payload.mjs --dest /opt/vm2api --manifest /opt/vm2api/deploy/payload.json --crag-debian13 --if-pinned; then
          echo "WARNING: crag-debian13 OS asset sync reported an error; retry via fetch-payload.mjs --crag-debian13" >&2
        fi
      fi
    fi
    # Sync CRAG kernel and native Claude Code across slots (hits local cache when
    # the upgraded image already unpacked the pinned release) before fleet-services.
    if ! docker exec "$CONTAINER" test -f /opt/vm2api/scripts/update-crag.mjs >/dev/null 2>&1; then
      echo "CRAG upgrade helper is not present in the control plane; skipping CRAG/Claude Code sync" >&2
    elif [ "$ARCH" = amd64 ]; then
      echo "Syncing CRAG kernel and native Claude Code across slots..."
      if ! docker exec "$CONTAINER" node /opt/vm2api/scripts/update-crag.mjs /opt/vm2api; then
        echo "WARNING: CRAG/Claude Code slot sync reported an error; inspect per-slot state and retry via panel or update-crag.mjs" >&2
      fi
    fi
    # Slot payloads through the new server (it alone holds the cluster links):
    # local slots take the new kernel/cli-node files, node slots move onto a
    # rebuilt slot image, then every slot restarts kin-worker/kin-egress.
    # Older control-plane images may not carry the helper yet; retry on the
    # next image update instead of invalidating an otherwise verified upgrade.
    if ! docker exec "$CONTAINER" test -f /opt/vm2api/scripts/fleet-services.mjs >/dev/null 2>&1; then
      echo "Slot refresh helper is not present in the control plane; retry after the next image update" >&2
    elif ! docker exec "$CONTAINER" node /opt/vm2api/scripts/fleet-services.mjs; then
      echo "Slot payload/service refresh failed; inspect the per-slot report" >&2
      exit 1
    fi
    if ! docker exec "$CONTAINER" test -f /opt/vm2api/scripts/vm-maintain.mjs >/dev/null 2>&1; then
      echo "VM maintenance helper is not present in the control plane; retry after the next image update" >&2
    elif ! docker exec "$CONTAINER" node /opt/vm2api/scripts/vm-maintain.mjs /opt/vm2api --apply --components=inventory,config,disk,runtime,circuit; then
      echo "VM maintenance/disk remediation failed; inspect the per-VM report" >&2
      exit 1
    fi
    echo "Control plane restarted and verified at $TAG"
    echo "Previously healthy slot kernels verified: $BASELINE"
    exit 0
  fi
  attempt=$((attempt + 1))
  sleep 2
done
echo "Control plane or previously healthy slot kernels did not become healthy at $TAG" >&2
exit 1
