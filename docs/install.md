# Installing devperf 📦

How to install `devperf`, what it needs, and tab completion. Back to the [README](../README.md).

## Requirements 🔧

devperf pulls with the platforms' own command-line tools and their logins:

| Tool | For | Needed |
| --- | --- | --- |
| 🐙 `gh` | GitHub data, release downloads | with a GitHub org set (`gh_org`), and to install a release |
| 🔷 `az` + its `azure-devops` extension | Azure DevOps data | with an ADO org set (`ado_org_url`) |
| 📦 `uv` | installing from source | from a checkout |
| ⌨️ `sqlite3` | tab completion of people, teams and repos | optional |

In a checkout, `make deps` checks them all (✅ with the version, or ❌/⚠️ with the install
command for your OS: `brew` on macOS, `apt`, `dnf` or `pacman` on Linux, else Homebrew if you
have it) and fails when a required one is missing, or when `gh` is older than 2.17.0;
`make deps INSTALL=1` offers to install each missing one, asking before it runs anything (the
command is shown first, `sudo` included; apt installs start with one `sudo apt-get update`, and
`gh` comes from GitHub's own apt repository). It runs before devperf is installed: it needs only
`python3` (3.9+, or `uv`), and reads the orgs from env vars only. Once devperf is installed,
`devperf setup deps [--install]` does the same with devperf's own settings. `make install`, `make install-release` and
`install.sh` list what's missing too, but only warn: a GitHub-only or ADO-only setup doesn't need
both `gh` and `az`.

## Install

Install `devperf` one of two ways. Both put it in `~/.local/bin` (if that isn't on your `PATH`,
they name the file to add it to: `~/.zshrc`, or `~/.bash_profile` for bash on macOS and
`~/.bashrc` on Linux; fish gets `fish_add_path ~/.local/bin`) and write tab completion for your login shell: zsh to `~/.zfunc/_devperf`, bash to `~/.local/share/bash-completion/completions/devperf`.

**📦 From a release (no checkout, no uv or Python).** Each release has a one-file binary for
macOS (Apple silicon) and Linux (x86_64, glibc 2.35+: Ubuntu 22.04, Debian 12 or newer), a
`SHA256SUMS` file and `install.sh`. Download with a logged-in `gh` (devperf needs it
anyway):

```sh
gh release download -R fredteumer/dev-performance -p install.sh --clobber   # latest
sh install.sh            # 📦 picks the binary for this OS, checks SHA256SUMS, installs it
sh install.sh v0.2.0     # or a given version
```

In a checkout, `make install-release [VERSION=v0.2.0]` does the same. To do it by hand, download
`devperf-<version>-<os>-<arch>` and `SHA256SUMS` with `gh release download`, check the sum
(`sha256sum -c --ignore-missing SHA256SUMS`, or `shasum -a 256 -c` on macOS), `chmod +x` it and
put it on your `PATH` as `devperf`. The binary keeps its data in `~/.local/share/devperf` (see the data
home in [configuration.md](configuration.md#data-home)). Upgrade by running the installer again.

**🔧 From source (to change the code).** Needs `uv`. Clone the repo, then:

```sh
make deps           # 🔧 gh, az (+ azure-devops), uv, sqlite3: found, or how to install them
make install        # 📦 puts `devperf` in ~/.local/bin (editable, deps pinned to uv.lock)
```

Then run `devperf onboard` (see the README's quick start).

## Platforms

It runs on **macOS** and **Linux**. Either way you need `gh` and/or `az` (with the
`azure-devops` extension) at runtime, since devperf pulls with their logins (see
Requirements above). Both installers print the OS and shell they found, what they set up, and any missing
tools. The 🌴 calendar import reads Outlook for Mac's local files, so it's macOS-only;
elsewhere `devperf data calendar` (and the daily job's calendar step) skips with a ⚠️.

## Tab completion ⌨️

`make install` writes the script for your login shell (other
shells get a note and no completion), so Tab completes drawers,
commands, flags and enum values (`--by`, `--source`, statuses). It also completes `--person`
and `roster` handles, `--team`, `--repo` (short names) and `repos state` (full names) from the
database, and each report's column names after `--sort`. The script is generated from the
CLI, so re-run `make install` (or `make completion`) after adding a command or flag; with a
release binary, re-running `install.sh` regenerates it. Database
values are live, so new people and repos complete without regenerating.

- **zsh:** `~/.zfunc/_devperf`. It needs `fpath=(~/.zfunc $fpath)` before `compinit` in
  `~/.zshrc` (make warns if it's missing).
- **bash:** `${XDG_DATA_HOME:-~/.local/share}/bash-completion/completions/devperf`, which
  [bash-completion](https://github.com/scop/bash-completion) 2 loads on first use. That needs
  bash 4.2+, so with macOS's `/bin/bash` (3.2), or without bash-completion, make (or install.sh)
  prints a line that sources the script instead: for `~/.bash_profile` on macOS (Terminal opens
  login shells) or `~/.bashrc` elsewhere. The script itself works on bash 3.2 and up.

`devperf setup completion --shell zsh|bash` prints either script (default: your login shell's).

## Releases 📦

Releases are built by `.github/workflows/release.yml` when a `vX.Y.Z` tag is pushed (the
tag must match `pyproject.toml`'s version, and the tagged commit must pass lint and tests).
`make binary` builds and smoke-tests the same binary locally for your OS (`dist/devperf`). Since
any `v*` tag publishes, a tag protection rule (Settings → Rules → Rulesets, target tags `v*`,
restrict creation to maintainers) is recommended.
