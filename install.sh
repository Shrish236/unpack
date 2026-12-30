#!/bin/sh
# Installs Unpack, or updates it. Run it again after `git pull`.
#   ./install.sh                          uses the Unpack cloud
#   ./install.sh --server local           runs everything on this computer: database, server, website
#   ./install.sh --server https://HOST    uses your own server
# Also:  --harness kiro      don't ask anything; without it, the first install asks for your harness and the AI models
#        --only OWNER/NAME   look at this repository alone (can be repeated)
#        --invite CODE       join a team
#        --port N            with `--server local`: another port than 8000
# Remove everything again with: unpack uninstall
set -eu

UV_VERSION="0.8.22"

main() {
    SERVER="" PORT="" # what is not known here is passed on
    COUNT=$#
    while [ "$COUNT" -gt 0 ]; do
        ARG="$1"
        shift
        COUNT=$((COUNT - 1))
        case "$ARG" in
            -h | --help) usage; exit 0 ;;
            --server=*) SERVER="${ARG#*=}" ;;
            --port=*) PORT="${ARG#*=}" ;;
            --server | --port | --only | --invite | --harness)
                [ "$COUNT" -gt 0 ] || fail "$ARG needs a value."
                case "$ARG" in
                    --server) SERVER="$1" ;;
                    --port) PORT="$1" ;;
                    *) set -- "$@" "$ARG" "$1" ;;
                esac
                shift
                COUNT=$((COUNT - 1))
                ;;
            --only=* | --invite=* | --harness=* | --no-browser) set -- "$@" "$ARG" ;;
            *) fail "$ARG is not known. See ./install.sh --help" ;;
        esac
    done
    command -v curl >/dev/null || fail "Unpack needs curl."
    command -v git >/dev/null || fail "Unpack needs git."

    if [ "$SERVER" = local ]; then
        local_server "$@"
        curl -fsSL --noproxy '*' "http://localhost:$PORT/install.sh" -o "$WORK/cli.sh" || fail "The server does not answer."
        sh "$WORK/cli.sh" --this-computer "$@"
        say ""
        say "Unpack is ready: http://localhost:$PORT"
        say "Your sessions of the last 90 days appear there one by one. \`unpack status\` shows how far it is."
        say "Update: git pull && ./install.sh --server local      Remove everything: unpack uninstall"
        return
    fi
    [ -z "$PORT" ] || fail "--port is only for --server local."
    [ -n "$SERVER" ] || fail "The Unpack cloud is not open yet. To run everything on this computer: ./install.sh --server local"
    curl -fsSL "${SERVER%/}/install.sh" -o "$WORK/cli.sh" || fail "$SERVER does not answer."
    sh "$WORK/cli.sh" "$@"
}

local_server() {
    cd "$(dirname "$0")"
    [ -f server/alembic.ini ] || fail "Run this from the Unpack folder that you cloned."
    command -v docker >/dev/null || fail "The database needs Docker: https://docs.docker.com/get-docker/"
    docker info >/dev/null 2>&1 || fail "Docker is not running. Start it and try again."
    HOME_DIR="${UNPACK_HOME:-$HOME/.local/share/unpack}"
    TARGET="$HOME_DIR/server"
    PYTHON="$TARGET/venv/bin/python"
    if [ -z "$PORT" ]; then
        PORT="$(sed -n 's|^UNPACK_BASE_URL=http://localhost:||p' "$TARGET/.env" 2>/dev/null || true)"
        PORT="${PORT:-8000}"
    fi
    case "$PORT" in *[!0-9]*) fail "--port needs a number." ;; esac
    # Ours answers with its own home folder's settings; anything else on this port is a stranger.
    if curl -s --noproxy '*' -o /dev/null --max-time 3 "http://localhost:$PORT/" && ! grep -qs "^UNPACK_BASE_URL=http://localhost:$PORT\$" "$TARGET/.env"; then
        fail "Another program uses port $PORT, perhaps an Unpack server you started by hand. Stop it, or add --port 8010."
    fi
    find_uv
    # Asked before anything is built. 3 means that Unpack can't be used here yet; anything else is left to the setup at the end.
    "$UV" run --quiet --no-project --python ">=3.12" python -m cli.harness --this-computer "$@" || [ $? -ne 3 ] || exit 1

    # Built first. If this fails, a running server stays as it is.
    say "1/4  Building the website"
    website
    say "2/4  Building the CLI"
    "$UV" build --quiet --wheel --out-dir "$WORK/cli" packaging/cli || fail "The CLI could not be built."

    say "3/4  Installing the server"
    mkdir -p "$TARGET"
    chmod 700 "$TARGET"
    [ ! -x "$PYTHON" ] || [ ! -f "$TARGET/.env" ] || (cd "$TARGET/app" 2>/dev/null && "$PYTHON" -m cli.local_server stop) || true
    rm -rf "$TARGET/app"
    mkdir -p "$TARGET/app/web" "$TARGET/app/dist" "$TARGET/app/packaging"
    cp -R server cli unpack_core pyproject.toml README.md "$TARGET/app/"
    cp packaging/install.sh "$TARGET/app/packaging/"
    cp -R "$WORK/web" "$TARGET/app/web/dist"
    cp -R "$WORK/cli" "$TARGET/app/dist/cli"
    [ -x "$PYTHON" ] || "$UV" venv --quiet --python ">=3.12" "$TARGET/venv" || fail "Python 3.12 could not be set up."
    "$UV" pip install --quiet --python "$PYTHON" -e "$TARGET/app" || fail "The server could not be installed."

    say "4/4  Starting the database, the server and the worker"
    cd "$TARGET/app"
    "$PYTHON" -m cli.local_server configure --port "$PORT"
    ln -sfn ../.env .env
    "$PYTHON" -m cli.local_server start
}

# With the Node of this computer if it is new enough, otherwise inside Docker. If the first way fails, the other one is tried.
website() {
    LOG="$WORK/website.log"
    : >"$LOG"
    NODE="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
    if [ "$NODE" -ge 22 ] && command -v npm >/dev/null; then
        if (cd web && npm ci --no-audit --no-fund && npx vite build --logLevel error --emptyOutDir --outDir "$WORK/web") >"$LOG" 2>&1; then
            return
        fi
        say "     The Node $(node -v) of this computer could not build it:"
        reason
        say "     Trying inside Docker instead. This can take a few minutes."
        rm -rf "$WORK/web"
    fi
    if docker build --target web-builder -t unpack-web-build -f server/Dockerfile . >"$LOG" 2>&1 &&
        BOX="$(docker create unpack-web-build 2>>"$LOG")" && docker cp "$BOX:/web/dist" "$WORK/web" >>"$LOG" 2>&1; then
        docker rm "$BOX" >/dev/null
        docker rmi unpack-web-build >/dev/null
        return
    fi
    say "     Docker could not build it:"
    reason
    fail "The website could not be built. The lines above say why."
}

reason() { tail -n 15 "$LOG" | sed 's/^/     | /'; }

find_uv() {
    if command -v uv >/dev/null; then
        UV="$(command -v uv)"
    elif [ -x "$HOME_DIR/bin/uv" ]; then
        UV="$HOME_DIR/bin/uv"
    else
        say "Downloading uv, which sets up Python for Unpack"
        mkdir -p "$HOME_DIR/bin"
        curl -fsSL "https://astral.sh/uv/$UV_VERSION/install.sh" -o "$WORK/uv.sh" || fail "uv could not be downloaded."
        UV_UNMANAGED_INSTALL="$HOME_DIR/bin" sh "$WORK/uv.sh" >/dev/null 2>&1 || fail "uv could not be installed."
        UV="$HOME_DIR/bin/uv"
    fi
}

usage() { sed -n '2,/^set /p' "$0" | sed '$d; s/^# \{0,1\}//'; }

say() { printf '%s\n' "$*"; }

fail() {
    printf 'Unpack: %s\n' "$*" >&2
    exit 1
}

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
trap 'exit 130' INT TERM
main "$@"
