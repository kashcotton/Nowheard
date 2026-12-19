#!/bin/sh
set -eu

IMAGE="${NOWHEARD_IMAGE:-ghcr.io/kashcotton/nowheard:latest}"
NAME="nowheard"
OLD="nowheard-previous"
DATA="nowheard_data"
BROWSER="nowheard_browser"
LABEL="com.nowheard.installer"
SITE="https://nowheard.pages.dev"
DOCKER="docker"
SETUP=""
PORT=""

say() { printf '%s\n' "$*"; }
fail() { printf '\n%s\n' "$*" >&2; exit 1; }

d() { $DOCKER "$@"; }

usage() {
  say "Install or update:  curl -fsSL $SITE/install.sh | sh"
  say "Choose the port:    curl -fsSL $SITE/install.sh | sh -s -- --port 8080"
  say "Uninstall:          curl -fsSL $SITE/install.sh | sh -s -- --uninstall"
  say "Delete history too: curl -fsSL $SITE/install.sh | sh -s -- --uninstall --delete-data"
}

need_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    if [ "$(uname -s)" = "Darwin" ]; then
      fail "Nowheard needs Docker. Install Docker Desktop from https://docs.docker.com/desktop/setup/install/mac-install/, open it once, then run this command again."
    fi
    fail "Nowheard needs Docker. Install it with Docker's own script, then run this command again:

  curl -fsSL https://get.docker.com | sh

On a NAS, install Docker or Container Manager from its app store instead."
  fi
  if problem=$(docker info 2>&1 >/dev/null) && docker info >/dev/null 2>&1; then
    return
  fi
  case "$problem" in
    *"permission denied"*)
      command -v sudo >/dev/null 2>&1 || fail "Your user can't use Docker. Run this command again as root."
      say "Docker needs administrator access, so you may be asked for your password."
      DOCKER="sudo docker"
      d info >/dev/null 2>&1 || fail "Docker didn't respond. Check that it's running, then try again."
      ;;
    *) fail "Docker is installed but isn't running. Start it, then run this command again." ;;
  esac
}

check_machine() {
  case "$(d info --format '{{.Architecture}}')" in
    x86_64 | amd64 | aarch64 | arm64) ;;
    *) fail "Nowheard needs a 64-bit system. On a Raspberry Pi, install the 64-bit version of Raspberry Pi OS." ;;
  esac
}

exists() { d container inspect "$1" >/dev/null 2>&1; }
running() { [ "$(d container inspect -f '{{.State.Running}}' "$1" 2>/dev/null)" = "true" ]; }
ours() { [ "$(d container inspect -f "{{index .Config.Labels \"$LABEL\"}}" "$1" 2>/dev/null)" = "1" ]; }

check_other_installs() {
  if exists "$NAME" && ! ours "$NAME"; then
    other="$NAME"
  else
    other=$(d ps -a --filter "ancestor=$IMAGE" --format '{{.Names}}' | grep -vx -e "$NAME" -e "$OLD" | head -n 1 || true)
  fi
  [ -z "$other" ] || fail "Nowheard is already installed here another way (container \"$other\"). Update it where you set it up, such as Docker Compose, Portainer, or Coolify. Nothing was changed."
}

port_of() { d container inspect -f '{{(index (index .HostConfig.PortBindings "5000/tcp") 0).HostPort}}' "$1" 2>/dev/null || true; }

port_busy() {
  command -v curl >/dev/null 2>&1 || return 1
  for host in 127.0.0.1 localhost; do
    code=0
    curl -s -o /dev/null --connect-timeout 1 --max-time 2 "http://$host:$1" || code=$?
    [ "$code" = 7 ] || return 0
  done
  return 1
}

time_zone() {
  zone=""
  if [ -L /etc/localtime ]; then
    zone=$(readlink /etc/localtime | sed -n 's|.*zoneinfo/||p')
  fi
  if [ -z "$zone" ] && [ -r /etc/timezone ]; then
    zone=$(head -n 1 /etc/timezone)
  fi
  printf '%s' "${zone:-UTC}"
}

create() {
  d run -d --name "$NAME" --label "$LABEL=1" --restart unless-stopped --shm-size 1g \
    --log-driver json-file --log-opt max-size=10m --log-opt max-file=3 \
    -p "$1:5000" -e "TZ=$(time_zone)" \
    -v "$DATA:/app/data" -v "$BROWSER:/app/browser_data" "$IMAGE" 2>&1
}

start_new() {
  if [ -n "$PORT" ]; then
    choices="$PORT"
  else
    choices="5000 5001 5002 5003 5004 5005 5006 5007 5008 5009 5010"
  fi
  for port in $choices; do
    if port_busy "$port"; then
      continue
    fi
    if output=$(create "$port"); then
      PORT="$port"
      return 0
    fi
    d rm -f "$NAME" >/dev/null 2>&1 || true
    case "$output" in
      *"already allocated"* | *"already in use"* | *"not available"*) ;;
      *) say "$output" >&2; return 1 ;;
    esac
  done
  say "Port ${PORT:-5000 to 5010} is already in use. Pick another by adding: | sh -s -- --port 8080" >&2
  return 1
}

wait_until_ready() {
  tries=0
  while [ "$tries" -lt 60 ]; do
    if d exec "$NAME" python3 -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5000/health', timeout=3)" >/dev/null 2>&1; then
      return 0
    fi
    [ "$(d container inspect -f '{{.RestartCount}}' "$NAME" 2>/dev/null || echo 9)" -lt 3 ] || return 1
    tries=$((tries + 1))
    sleep 2
  done
  return 1
}

data_tool() {
  d run --rm --network none -v "$DATA:/app/data" --entrypoint python3 "$1" -c '
import os, pathlib, sqlite3, sys, time
data = pathlib.Path("/app/data")
live, folder = data / "airscrobble.db", data / "backups"
def copy(a, b):
    src, dst = sqlite3.connect(str(a)), sqlite3.connect(str(b))
    src.backup(dst)
    dst.close()
    src.close()
if sys.argv[1] == "save":
    if live.exists():
        folder.mkdir(exist_ok=True)
        target = folder / time.strftime("before-update-%Y%m%d-%H%M%S.db")
        copy(live, target)
        os.chmod(target, 0o600)
        for old in sorted(folder.glob("before-update-*.db"))[:-3]:
            old.unlink()
        print(target.name)
else:
    name = sys.argv[2]
    copy(sorted(folder.glob("before-update-*.db"))[-1] if name == "latest" else folder / name, live)
' "$2" "${3:-}"
}

address() {
  host=""
  if [ "$(uname -s)" = "Darwin" ]; then
    host=$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)
  elif command -v ip >/dev/null 2>&1; then
    host=$(ip route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p' | head -n 1)
  fi
  printf '%s' "$host"
}

setup_path() { [ -z "$SETUP" ] || printf '/login?code=%s' "$SETUP"; }

show_links() {
  host=$(address)
  SETUP=$(d exec "$NAME" sh -c 'cat /app/data/.setup-code 2>/dev/null' || true)
  say ""
  say "  On this computer:     http://localhost:$PORT$(setup_path)"
  [ -z "$host" ] || say "  From another device:  http://$host:$PORT$(setup_path)"
  say ""
  [ -z "$SETUP" ] || say "Open the link to create your account. If it asks for a setup code, enter $SETUP."
}

recover_interrupted() {
  if exists "$OLD"; then
    say "Finishing an update that was interrupted…"
    if running "$NAME" && wait_until_ready; then
      d rm -f "$OLD" >/dev/null
    else
      if exists "$NAME"; then
        d rm -f "$NAME" >/dev/null
        data_tool "$(d container inspect -f '{{.Image}}' "$OLD")" restore latest
      fi
      d rename "$OLD" "$NAME"
      d start "$NAME" >/dev/null
    fi
  fi
}

cancel_early() {
  trap - INT TERM HUP
  d start "$NAME" >/dev/null 2>&1 || true
  fail "Update stopped. Nowheard is still on the version you had."
}

go_back() {
  trap '' INT TERM HUP
  if [ "${3:-}" = "stopped" ]; then
    say "Stopping the update and putting the previous version back…" >&2
  else
    say "The new version didn't start, so the previous one is being put back." >&2
    d logs --tail 15 "$NAME" >&2 2>&1 || true
  fi
  d rm -f "$NAME" >/dev/null 2>&1 || true
  if [ -n "$2" ]; then
    data_tool "$1" restore "$2" || say "Your data copy is saved as backups/$2 in the $DATA volume." >&2
  fi
  d rename "$OLD" "$NAME"
  d start "$NAME" >/dev/null
  [ "${3:-}" != "stopped" ] || fail "Nowheard is back on the version you had. Nothing was lost."
  fail "Nowheard is back on the version you had. Nothing was lost. Please report this at https://github.com/kashcotton/Nowheard/issues"
}

install_or_update() {
  recover_interrupted
  check_other_installs
  say "Downloading Nowheard. The first time can take a few minutes."
  d pull "$IMAGE" || fail "The download didn't finish. Check your internet connection and free disk space, then try again. Nothing was changed."

  if ! exists "$NAME"; then
    d volume inspect "$DATA" >/dev/null 2>&1 && had_data=1 || had_data=""
    start_new || fail "Nowheard couldn't start. Nothing else was changed."
    say "Starting…"
    if ! wait_until_ready; then
      d logs --tail 30 "$NAME" >&2 2>&1 || true
      d rm -f "$NAME" >/dev/null 2>&1 || true
      fail "Nowheard didn't start. Please report the lines above at https://github.com/kashcotton/Nowheard/issues"
    fi
    say ""
    say "Nowheard is running."
    show_links
    if [ -n "$had_data" ]; then
      say "Your existing history was found and kept."
    elif [ -z "$SETUP" ]; then
      say "Open it now and create your account. Until you do, anyone who can reach that address could."
    fi
    return
  fi

  current=$(port_of "$NAME")
  previous=$(d container inspect -f '{{.Image}}' "$NAME")
  latest=$(d image inspect -f '{{.Id}}' "$IMAGE")
  if [ "$previous" = "$latest" ] && [ "${PORT:-$current}" = "$current" ]; then
    running "$NAME" || d start "$NAME" >/dev/null
    PORT="$current"
    say "Nowheard is already up to date."
    show_links
    return
  fi

  PORT="${PORT:-$current}"
  if [ "$PORT" != "$current" ] && port_busy "$PORT"; then
    fail "Port $PORT is already in use. Nothing was changed."
  fi
  say "Saving a copy of your data…"
  trap cancel_early INT TERM HUP
  d stop -t 30 "$NAME" >/dev/null
  if ! saved=$(data_tool "$previous" save); then
    d start "$NAME" >/dev/null
    fail "Your data couldn't be copied, so the update was cancelled. Nowheard is still on the version you had."
  fi
  trap '' INT TERM HUP
  d rename "$NAME" "$OLD"
  trap 'go_back "$previous" "$saved" stopped' INT TERM HUP
  say "Updating…"
  if ! start_new || ! wait_until_ready; then
    go_back "$previous" "$saved"
  fi
  trap '' INT TERM HUP
  d rm "$OLD" >/dev/null
  trap - INT TERM HUP
  [ "$previous" = "$latest" ] || d image rm "$previous" >/dev/null 2>&1 || true
  say ""
  say "Nowheard is updated and running. All your data was kept."
  show_links
}

uninstall() {
  recover_interrupted
  if [ "$1" = 1 ]; then
    if exists "$NAME" && ! ours "$NAME"; then
      check_other_installs
    fi
    if ! { true </dev/tty; } 2>/dev/null; then
      fail "Deleting your history needs a terminal to confirm. Nothing was changed."
    fi
    printf 'This permanently deletes your listening history, accounts, and settings.\nType DELETE to continue: '
    read -r answer </dev/tty || answer=""
    [ "$answer" = "DELETE" ] || fail "Cancelled. Nothing was changed."
  fi
  if exists "$NAME"; then
    ours "$NAME" || check_other_installs
    d stop -t 30 "$NAME" >/dev/null
    d rm "$NAME" >/dev/null
    say "Nowheard was removed."
  else
    say "Nowheard isn't installed here."
  fi
  d image rm "$IMAGE" >/dev/null 2>&1 || true
  if [ "$1" = 1 ]; then
    for volume in "$DATA" "$BROWSER"; do
      if d volume inspect "$volume" >/dev/null 2>&1; then
        d volume rm "$volume" >/dev/null
      fi
    done
    say "Your history and settings were deleted."
  elif d volume inspect "$DATA" >/dev/null 2>&1; then
    say "Your history is still saved. Install again any time to pick up where you left off."
  fi
}

main() {
  action="install"
  wipe=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --uninstall) action="uninstall" ;;
      --delete-data) wipe=1 ;;
      --port)
        [ "$#" -gt 1 ] || fail "Add a port number after --port."
        PORT="$2"
        shift
        ;;
      -h | --help) usage; exit 0 ;;
      *) usage >&2; fail "Unknown option: $1" ;;
    esac
    shift
  done
  case "$PORT" in
    *[!0-9]* | ??????*) fail "The port has to be a number from 1 to 65535." ;;
  esac
  if [ -n "$PORT" ] && { [ "$PORT" -lt 1 ] || [ "$PORT" -gt 65535 ]; }; then
    fail "The port has to be a number from 1 to 65535."
  fi
  if [ "$wipe" = 1 ] && [ "$action" != "uninstall" ]; then
    fail "--delete-data only works together with --uninstall. Nothing was changed."
  fi
  need_docker
  if [ "$action" = "uninstall" ]; then
    uninstall "$wipe"
  else
    check_machine
    install_or_update
  fi
}

main "$@"
