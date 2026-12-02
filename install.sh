#!/bin/sh
# 📦 Install a prebuilt devperf release binary into ~/.local/bin: no checkout, uv or Python needed.
#   ./install.sh [vX.Y.Z]        (default: the latest release; `make install-release VERSION=…`)
# The download goes through a logged-in `gh` (devperf needs gh anyway), public repo or private.
# Without a checkout: gh release download -R fredteumer/dev-performance -p install.sh && sh install.sh
set -eu

repo=fredteumer/dev-performance
tag=${1:-}
case "$tag" in "" | v*) ;; *) tag=v$tag ;; esac
bin_dir=$HOME/.local/bin
dest=$bin_dir/devperf
shell=$(basename "${SHELL:-sh}")

fail() {
  echo "❌ $*" >&2
  exit 1
}

case "$(uname -s)" in Darwin) os=macos name=macOS ;; Linux) os=linux name=Linux ;; *) os=$(uname -s) name=$os ;; esac
case "$(uname -m)" in arm64 | aarch64) arch=arm64 ;; x86_64 | amd64) arch=x86_64 ;; *) arch=$(uname -m) ;; esac
# A shell under Rosetta on Apple silicon reports x86_64; the Mac itself is arm64.
if [ "$os-$arch" = macos-x86_64 ] && [ "$(sysctl -n hw.optional.arm64 2> /dev/null)" = 1 ]; then
  arch=arm64
fi
echo "🔧 $name $arch, shell $shell"
case "$os-$arch" in
  macos-arm64 | linux-x86_64) ;;
  *) fail "no release binary for $name $arch (only macOS arm64 and Linux x86_64): build from source with make install" ;;
esac
# 🔧 The one check before there's a binary: gh downloads it. The hints are deps.py's for gh
# (tests/test_deps.py keeps them equal); the installed binary checks everything else below.
gh_hint() {
  has() { command -v "$1" > /dev/null 2>&1; }
  brew="brew install gh"
  if [ "$os" = macos ]; then
    if has brew; then echo "$brew"; else echo "install Homebrew first (https://brew.sh), then $brew"; fi
  elif has apt; then
    echo "see https://github.com/cli/cli/blob/trunk/docs/install_linux.md#debian"
  elif has dnf; then
    echo "sudo dnf install gh"
  elif has pacman; then
    echo "sudo pacman -Syu --needed github-cli"
  elif has brew; then
    echo "$brew"
  else
    echo "see https://cli.github.com"
  fi
}
command -v gh > /dev/null 2>&1 || fail "needs the GitHub CLI, logged in: $(gh_hint), then gh auth login"

tmp=$(mktemp -d)
new=$bin_dir/.devperf.new
trap 'rm -rf "$tmp"; rm -f "$new"' EXIT
trap 'exit 1' HUP INT TERM
echo "🐙 downloading ${tag:-the latest release} of devperf for $os-$arch"
gh release download ${tag:+"$tag"} -R "$repo" -D "$tmp" -p "devperf-*-$os-$arch" -p SHA256SUMS ||
  fail "download failed: is gh logged in (gh auth status) with access to $repo, and does release ${tag:-latest} exist?"

set -- "$tmp"/devperf-*-"$os-$arch"
[ $# -eq 1 ] && [ -f "$1" ] || fail "expected one devperf-*-$os-$arch asset, got: $*"
asset=$(basename "$1")
want=$(awk -v f="$asset" '$2 == f || $2 == "*" f { print $1 }' "$tmp/SHA256SUMS")
[ -n "$want" ] || fail "SHA256SUMS has no line for $asset"
if command -v sha256sum > /dev/null 2>&1; then
  got=$(sha256sum "$tmp/$asset" | cut -d' ' -f1)
else
  got=$(shasum -a 256 "$tmp/$asset" | cut -d' ' -f1)
fi
[ "$got" = "$want" ] || fail "🔒 $asset doesn't match SHA256SUMS (got $got, want $want): not installed"
echo "✅ 🔒 $asset matches SHA256SUMS"

mkdir -p "$bin_dir"
cp "$tmp/$asset" "$new"
chmod 755 "$new"
# Run it before it replaces anything: a binary this host can't run must not break a working install.
if ! version=$("$new" --version); then
  case "$os" in
    linux) why="it needs glibc 2.35 or newer (yours: $(ldd --version 2> /dev/null | head -1))" ;;
    *) why="see the error above" ;;
  esac
  fail "$asset doesn't run here, so $dest was left as it was: $why. Build from source with make install"
fi
if [ -L "$dest" ]; then
  echo "💡 replacing $dest, the link from make install (make install switches back)"
fi
mv -f "$new" "$dest" # a rename: replaces a link itself, never its target
echo "✅ $version → $dest"
# 🔧 Warn (never fail) about missing tools: a GitHub-only or ADO-only setup needs only one of gh/az.
# A release older than `setup deps` doesn't know the command; doctor still checks the tools.
"$dest" setup deps --warn --release 2> /dev/null ||
  echo "💡 🔧 check the tools devperf uses with: devperf setup doctor"

case ":$PATH:" in
  *":$bin_dir:"*) ;;
  *)
    # zsh reads ~/.zshrc; macOS Terminal opens bash as a login shell, which reads ~/.bash_profile.
    case "$shell-$os" in
      zsh-*) rc="~/.zshrc" ;;
      bash-macos) rc="~/.bash_profile" ;;
      bash-*) rc="~/.bashrc" ;;
      fish-*) rc= ;; # fish has its own command for it
      *) rc="your shell's startup file" ;;
    esac
    if [ -z "$rc" ]; then
      echo "⚠️  ~/.local/bin isn't on PATH — run once:"
      echo '    fish_add_path ~/.local/bin'
    else
      echo "⚠️  ~/.local/bin isn't on PATH — add to $rc:"
      echo '    export PATH="$HOME/.local/bin:$PATH"'
    fi
    ;;
esac
case "$shell" in
  zsh) comp_dir=$HOME/.zfunc comp=_devperf ;;
  # bash-completion 2 (a Linux package, or Homebrew's bash-completion@2) loads it lazily.
  bash) comp_dir=${XDG_DATA_HOME:-$HOME/.local/share}/bash-completion/completions comp=devperf ;;
  *) comp_dir= comp= ;;
esac
if [ -z "$comp" ]; then
  echo "⚠️  ⌨️ tab completion is for zsh and bash, and your shell is $shell: skipped"
# Written aside first: a failure (say, a release older than --shell) keeps the old script.
elif ! "$dest" setup completion --shell "$shell" > "$tmp/completion"; then
  echo "⚠️  ⌨️ devperf setup completion --shell $shell failed: completion left as it was"
  comp=
else
  mkdir -p "$comp_dir"
  mv -f "$tmp/completion" "$comp_dir/$comp"
  echo "✅ ⌨️ $shell completion → $comp_dir/$comp"
fi
if [ "$comp" = devperf ]; then
  # macOS Terminal opens login shells, which read ~/.bash_profile rather than ~/.bashrc.
  case "$os" in macos) rc=.bash_profile ;; *) rc=.bashrc ;; esac
  # bash-completion 2 needs bash 4.2+, and macOS's /bin/bash is 3.2: source the script instead.
  bash_v=$("$SHELL" -c 'echo "${BASH_VERSINFO[0]}.${BASH_VERSINFO[1]}"' 2> /dev/null || true)
  case "$bash_v" in
    [0-3].* | 4.[01]) why="bash-completion needs bash 4.2+ (yours: $bash_v)" ;;
    *)
      why="bash-completion isn't installed"
      for f in /usr/share/bash-completion/bash_completion \
        /opt/homebrew/etc/profile.d/bash_completion.sh /usr/local/etc/profile.d/bash_completion.sh; do
        if [ -r "$f" ]; then why=; fi
      done
      ;;
  esac
  if [ -n "$why" ] && ! grep -qs 'bash-completion/completions/devperf' "$HOME/$rc"; then
    echo "⚠️  $why, so add to ~/$rc:"
    echo "    . $comp_dir/devperf"
  fi
elif [ "$comp" = _devperf ]; then
  grep -qs '\.zfunc' "$HOME/.zshrc" || {
    echo "⚠️  add to ~/.zshrc, before compinit:"
    echo '    fpath=(~/.zfunc $fpath)'
  }
  # compinit -C trusts its cache, so drop a dump that predates _devperf (rebuilt on next shell).
  for d in "$HOME"/.zcompdump*; do
    if [ -f "$d" ] && ! grep -qs "'devperf'" "$d"; then rm -f "$d"; fi
  done
fi
case "$os" in macos) job=launchd ;; *) job="a systemd user timer" ;; esac
echo "💡 🔁 for a daily sync ($job), run: devperf setup schedule [--at 07:00]"
echo "🌱 new here? devperf onboard walks through the setup, step by step"
