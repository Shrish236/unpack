#!/bin/sh
# Removes Unpack from this computer with everything it stored, also when an installation is broken or was made by hand
# with the developer commands. Kiro's own sessions and your repositories are never touched.
#   ./uninstall.sh          asks first
#   ./uninstall.sh --yes    does not ask
set -u

HOME_DIR="${UNPACK_HOME:-$HOME/.local/share/unpack}"
STATE_DIR="${UNPACK_STATE_DIR:-$HOME/.local/state/unpack}"
CONFIG_DIR="$HOME/.config/unpack"
HERE="$(cd "$(dirname "$0")" && pwd)"

say() { printf '%s\n' "$*"; }

say "This removes Unpack from this computer: the programs, the settings, the sign-in, the local server"
say "and its database with all results. Kiro's own sessions and your repositories are not touched."
if [ "${1:-}" != --yes ]; then
    printf 'Go on? [y/N] '
    read -r ANSWER || ANSWER=""
    case "$ANSWER" in y | Y | yes) ;; *) say "Nothing was removed."; exit 1 ;; esac
fi

DB_LEFT=""
if command -v docker >/dev/null; then
    docker info >/dev/null 2>&1 || { say "Start Docker first: the database is in it. Nothing was removed."; exit 1; }
fi

# The installed program also ends the sign-in and empties the key store.
PROGRAM="$HOME_DIR/current/bin/unpack"
[ ! -x "$PROGRAM" ] || "$PROGRAM" uninstall --yes >/dev/null 2>&1 || true

# Then whatever is still there.
for NAME in agent server worker; do
    if [ "$(uname -s)" = Darwin ]; then
        launchctl bootout "gui/$(id -u)/dev.unpack.$NAME" 2>/dev/null
        rm -f "$HOME/Library/LaunchAgents/dev.unpack.$NAME.plist"
    else
        UNIT="unpack-$NAME.service"
        [ "$NAME" != agent ] || UNIT="unpack.service"
        [ ! -f "$HOME/.config/systemd/user/$UNIT" ] || systemctl --user disable --now "$UNIT" 2>/dev/null
        rm -f "$HOME/.config/systemd/user/$UNIT"
    fi
done
# Where there is no service manager, the installer started them itself.
for FILE in "$HOME_DIR"/server/*.pid; do
    [ -f "$FILE" ] || continue
    PID="$(cat "$FILE")"
    case "$(ps -o command= -p "$PID" 2>/dev/null)" in *"$HOME_DIR/server"*) kill "$PID" ;; esac
done
if command -v docker >/dev/null; then
    docker rm -f unpack-local-db >/dev/null 2>&1
    docker volume rm unpack-local-db >/dev/null 2>&1
    # Set up by hand from this folder: `docker compose up -d postgres`
    OWN="label=com.docker.compose.project.working_dir=$HERE"
    if [ -n "$(docker ps -aq --filter "$OWN")" ] || docker volume inspect "$(basename "$HERE" | tr '[:upper:]' '[:lower:]')_postgres_data" >/dev/null 2>&1; then
        MADE=""
        [ -f "$HERE/.env" ] || { : >"$HERE/.env"; MADE="yes"; } # compose wants the file
        (cd "$HERE" && docker compose down --volumes --remove-orphans >/dev/null 2>&1) || DB_LEFT="yes"
        [ -z "$MADE" ] || rm -f "$HERE/.env"
    fi
fi
LINK="$HOME/.local/bin/unpack"
if [ -L "$LINK" ]; then
    case "$(readlink "$LINK")" in "$HOME_DIR"/*) rm -f "$LINK" ;; esac
fi
for FOLDER in "$HOME_DIR" "$STATE_DIR" "$CONFIG_DIR"; do
    case "$FOLDER" in */*unpack*) rm -rf "$FOLDER" ;; esac # never a folder that is not ours
done

[ -z "$DB_LEFT" ] || say "The database made with \`docker compose\` could not be removed. Try: docker compose down --volumes"
say "Unpack is removed. You can delete this folder now."
if curl -s --noproxy '*' -o /dev/null --max-time 2 http://localhost:8000/healthz; then
    say "A server you started by hand still runs on port 8000. End it with Ctrl+C in its terminal, and the worker too."
fi
