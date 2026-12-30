#!/bin/sh
# Installs Unpack for this user, signs in, and starts it in the background.
#   curl -fsSL @SERVER@/install.sh | sh
#   curl -fsSL @SERVER@/install.sh | sh -s -- --invite CODE
#   curl -fsSL @SERVER@/install.sh | sh -s -- --only OWNER/NAME     (watch only this repository; can be repeated)
# Needs no administrator rights. Remove everything again with: unpack uninstall
set -eu

SERVER="@SERVER@"
VERSION="@VERSION@"
SHA256="@SHA256@"
UV_VERSION="0.8.22"

main() {
    HOME_DIR="${UNPACK_HOME:-$HOME/.local/share/unpack}"
    BIN_DIR="$HOME/.local/bin"
    TARGET="$HOME_DIR/versions/$VERSION"

    case "$(uname -s)" in
        Darwin | Linux) ;;
        *) fail "Unpack works on macOS and Linux for now." ;;
    esac
    command -v curl >/dev/null || fail "Unpack needs curl."
    command -v git >/dev/null || fail "Unpack needs git."

    WORK="$(mktemp -d)"
    trap cleanup EXIT
    trap 'exit 130' INT TERM

    say "Downloading Unpack $VERSION"
    WHEEL="$WORK/unpack_cli-$VERSION-py3-none-any.whl"
    curl -fsSL --retry 3 -o "$WHEEL" "$SERVER/cli/unpack_cli-$VERSION-py3-none-any.whl" || fail "The download failed."
    [ "$(checksum "$WHEEL")" = "$SHA256" ] || fail "The download is damaged. Nothing was installed."

    find_uv
    say "Installing"
    mkdir -p "$HOME_DIR/versions" "$BIN_DIR"
    # The new version is built next to any old one, and used only once it runs.
    NEW="$TARGET"
    rm -rf "$TARGET"
    "$UV" venv --quiet --python ">=3.12" "$TARGET" || fail "Python 3.12 could not be set up."
    "$UV" pip install --quiet --python "$TARGET/bin/python" "$WHEEL" || fail "The install failed."
    "$TARGET/bin/unpack" --version >/dev/null || fail "The installed CLI does not start."
    # Asked before the new version is used, and with -I, so that no `cli` folder of the current directory is taken for ours. 3 means that Unpack can't be used here yet; then it is removed again.
    "$TARGET/bin/python" -I -m cli.harness "$@" || [ $? -ne 3 ] || exit 1
    NEW=""

    ln -sfn "$TARGET" "$HOME_DIR/current"
    if [ -e "$BIN_DIR/unpack" ] && [ ! -L "$BIN_DIR/unpack" ]; then
        say "Note: $BIN_DIR/unpack is another program and was left alone. Use $HOME_DIR/current/bin/unpack"
    else
        ln -sfn "$HOME_DIR/current/bin/unpack" "$BIN_DIR/unpack"
    fi
    "$HOME_DIR/current/bin/unpack" setup --server "$SERVER" "$@" || {
        say "Unpack is installed but not signed in yet. To finish, run: $HOME_DIR/current/bin/unpack setup --server $SERVER"
        exit 1
    }
    case ":$PATH:" in *":$BIN_DIR:"*) return ;; esac
    case "${SHELL:-}" in
        */zsh) ADD="echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.zshrc" ;;
        */bash) ADD="echo 'export PATH=\"$BIN_DIR:\$PATH\"' >> ~/.bashrc" ;;
        */fish) ADD="fish_add_path $BIN_DIR" ;;
        *) say "Your terminal doesn't know the \`unpack\` command yet. Add $BIN_DIR to your PATH." && return ;;
    esac
    say "Your terminal doesn't know the \`unpack\` command yet. Run this once, then open a new terminal:"
    say "  $ADD"
}

say() { printf '%s\n' "$*"; }

fail() {
    printf 'Unpack: %s\n' "$*" >&2
    exit 1
}

cleanup() {
    rm -rf "$WORK"
    [ -z "${NEW:-}" ] || rm -rf "$NEW"
}

checksum() {
    if command -v sha256sum >/dev/null; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d ' ' -f 1
}

# uv sets up Python itself where the system has none that is new enough.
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

# Everything runs from here, so a download cut off half-way does nothing.
main "$@"
