"""📦 install.sh: installs a release binary from a stubbed `gh`, under a fake HOME.

Nothing is downloaded: `gh` and `uname` are shell stubs, and the "binary" is a script.
"""

import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

INSTALL = Path(__file__).resolve().parents[1] / "install.sh"

FAKE_BINARY = """#!/bin/sh
case "$*" in
  --version) echo "devperf 9.9.9" ;;
  "setup completion --shell zsh") echo "#compdef devperf" ;;
  "setup completion --shell bash") echo "complete -F __devperf_complete devperf" ;;
  "setup deps --warn --release") echo "⚠️  🔧 missing: az, azure-devops" ;;
  *) exit 2 ;;
esac
"""
# Copies the release's assets into -D DIR and logs its arguments, like `gh release download`.
GH = """#!/bin/sh
echo "$@" >> "$GH_LOG"
while [ $# -gt 0 ]; do [ "$1" = -D ] && dir=$2; shift; done
cp "$RELEASE"/* "$dir"/
"""
UNAME = """#!/bin/sh
[ "$1" = -m ] && echo "${FAKE_ARCH:-x86_64}" || echo "${FAKE_OS:-Linux}"
"""
# What a binary built against a newer glibc does on an older host.
BROKEN_BINARY = """#!/bin/sh
echo "devperf: /lib/x86_64-linux-gnu/libc.so.6: version 'GLIBC_2.38' not found" >&2
exit 1
"""


def _stub(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o755)


@pytest.fixture
def box(tmp_path):
    """A fake HOME, a release with a linux-x86_64 asset + SHA256SUMS, and stub gh/uname."""
    home, release, stubs = tmp_path / "home", tmp_path / "release", tmp_path / "stubs"
    for d in (home, release, stubs):
        d.mkdir()
    asset = release / "devperf-9.9.9-linux-x86_64"
    asset.write_text(FAKE_BINARY)
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    (release / "SHA256SUMS").write_text(f"{digest}  {asset.name}\n")
    _stub(stubs / "gh", GH)
    _stub(stubs / "uname", UNAME)
    _stub(stubs / "sysctl", '#!/bin/sh\necho "${FAKE_ARM64:-0}"\n')
    return tmp_path


def install(box: Path, *args: str, shell: str = "/bin/zsh", **env: str):
    path = f"{box / 'stubs'}:{os.environ['PATH']}"
    full = {
        "HOME": str(box / "home"),
        "PATH": path,
        "SHELL": shell,
        "GH_LOG": str(box / "gh.log"),
        "RELEASE": str(box / "release"),
    }
    return subprocess.run(
        ["sh", str(INSTALL), *args], env=full | env, capture_output=True, text=True
    )


def test_installs_the_latest_release_after_checking_its_sha256(box):
    done = install(box)
    assert done.returncode == 0, done.stderr
    dest = box / "home" / ".local" / "bin" / "devperf"
    assert os.access(dest, os.X_OK)
    assert "✅ 🔒 devperf-9.9.9-linux-x86_64 matches SHA256SUMS" in done.stdout
    assert f"✅ devperf 9.9.9 → {dest}" in done.stdout
    assert "isn't on PATH" in done.stdout
    gh = (box / "gh.log").read_text().split()
    assert gh[:4] == ["release", "download", "-R", "fredteumer/dev-performance"]  # no tag: latest
    assert "devperf-*-linux-x86_64" in gh and "SHA256SUMS" in gh
    assert (box / "home" / ".zfunc" / "_devperf").read_text() == "#compdef devperf\n"
    assert "⚠️  🔧 missing: az, azure-devops" in done.stdout  # the binary's own `setup deps`


def test_an_older_release_without_setup_deps_still_installs(box):
    _release(box, "devperf-9.9.9-linux-x86_64", FAKE_BINARY.replace("setup deps", "nope"))
    done = install(box)
    assert done.returncode == 0, done.stderr
    assert "💡 🔧 check the tools devperf uses with: devperf setup doctor" in done.stdout


@pytest.mark.parametrize("version", ["v0.2.0", "0.2.0"])
def test_a_version_picks_that_release(box, version):
    assert install(box, version, shell="/bin/bash").returncode == 0
    assert (box / "gh.log").read_text().startswith("release download v0.2.0 -R ")
    assert not (box / "home" / ".zfunc").exists()  # bash: no zsh completion


# bash-completion 2's loader, where install.sh and the Makefile look for it.
LOADERS = (
    "/usr/share/bash-completion/bash_completion",
    "/opt/homebrew/etc/profile.d/bash_completion.sh",
    "/usr/local/etc/profile.d/bash_completion.sh",
)


def test_bash_gets_bash_completion_where_bash_completion_loads_it(box):
    done = install(box, shell="/usr/local/bin/bash")
    assert done.returncode == 0, done.stderr
    comp = box / "home" / ".local" / "share" / "bash-completion" / "completions" / "devperf"
    assert comp.read_text() == "complete -F __devperf_complete devperf\n"
    assert f"✅ ⌨️ bash completion → {comp}" in done.stdout
    loader = any(Path(f).is_file() for f in LOADERS)
    assert ("bash-completion isn't installed" in done.stdout) is not loader
    assert not (box / "home" / ".zfunc").exists()


def test_bash_completion_follows_xdg_data_home_and_an_existing_bashrc_line(box):
    xdg = box / "xdg"
    line = f". {xdg}/bash-completion/completions/devperf\n"
    (box / "home" / ".bashrc").write_text(line)
    done = install(box, shell="/bin/bash", XDG_DATA_HOME=str(xdg))
    assert done.returncode == 0, done.stderr
    assert (xdg / "bash-completion" / "completions" / "devperf").is_file()
    assert "bash-completion isn't installed" not in done.stdout


def test_other_shells_get_no_completion(box):
    done = install(box, shell="/usr/bin/fish")
    assert done.returncode == 0, done.stderr
    assert "tab completion is for zsh and bash, and your shell is fish: skipped" in done.stdout
    assert not (box / "home" / ".zfunc").exists()
    assert not (box / "home" / ".local" / "share").exists()


def test_a_release_without_shell_keeps_the_old_completion(box):
    old = '#!/bin/sh\ncase "$*" in\n  --version) echo "devperf 0.1.0" ;;\n'
    old += '  "setup completion") echo "#compdef devperf" ;;\n  *) exit 2 ;;\nesac\n'
    _release(box, "devperf-0.1.0-linux-x86_64", old)
    zfunc = box / "home" / ".zfunc"
    zfunc.mkdir(parents=True)
    (zfunc / "_devperf").write_text("#compdef devperf (old)\n")
    done = install(box, "v0.1.0")
    assert done.returncode == 0, done.stderr
    assert "completion --shell zsh failed: completion left as it was" in done.stdout
    assert (zfunc / "_devperf").read_text() == "#compdef devperf (old)\n"


def test_a_checksum_mismatch_installs_nothing(box):
    (box / "release" / "SHA256SUMS").write_text(f"{'0' * 64}  devperf-9.9.9-linux-x86_64\n")
    done = install(box)
    assert done.returncode == 1
    assert "doesn't match SHA256SUMS" in done.stderr
    assert not (box / "home" / ".local" / "bin" / "devperf").exists()


def test_a_platform_without_a_binary_points_at_make_install(box):
    done = install(box, FAKE_ARCH="aarch64")
    assert done.returncode == 1
    assert "no release binary for Linux arm64" in done.stderr and "make install" in done.stderr
    assert not (box / "gh.log").exists()


def test_replaces_the_make_install_link_without_touching_its_target(box):
    target = box / "uv-tool-devperf"
    target.write_text("editable install\n")
    bin_dir = box / "home" / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "devperf").symlink_to(target)
    done = install(box)
    assert done.returncode == 0, done.stderr
    assert "replacing" in done.stdout
    assert not (bin_dir / "devperf").is_symlink()
    assert target.read_text() == "editable install\n"


def _release(box: Path, name: str, text: str) -> None:
    """Make `name` the release's only binary."""
    for f in (box / "release").iterdir():
        f.unlink()
    asset = box / "release" / name
    asset.write_text(text)
    digest = hashlib.sha256(asset.read_bytes()).hexdigest()
    (box / "release" / "SHA256SUMS").write_text(f"{digest}  {name}\n")


def test_a_binary_that_cannot_run_here_leaves_the_old_install_alone(box):
    _release(box, "devperf-9.9.9-linux-x86_64", BROKEN_BINARY)
    target = box / "uv-tool-devperf"
    target.write_text("editable install\n")
    bin_dir = box / "home" / ".local" / "bin"
    bin_dir.mkdir(parents=True)
    (bin_dir / "devperf").symlink_to(target)
    done = install(box)
    assert done.returncode == 1
    assert "doesn't run here" in done.stderr and "glibc 2.35" in done.stderr
    assert (bin_dir / "devperf").is_symlink() and (bin_dir / "devperf").resolve() == target
    assert sorted(p.name for p in bin_dir.iterdir()) == ["devperf"]  # no .devperf.new left
    assert not (box / "home" / ".zfunc").exists()


@pytest.mark.parametrize(("arm64", "expected"), [("1", "macos-arm64"), ("0", None)])
def test_a_rosetta_shell_on_apple_silicon_gets_the_arm64_binary(box, arm64, expected):
    _release(box, "devperf-9.9.9-macos-arm64", FAKE_BINARY)
    done = install(box, FAKE_OS="Darwin", FAKE_ARCH="x86_64", FAKE_ARM64=arm64)
    if expected:
        assert done.returncode == 0, done.stderr
        assert (
            "🔧 macOS arm64" in done.stdout
            and f"devperf-*-{expected}" in (box / "gh.log").read_text()
        )
    else:  # a real Intel Mac: no binary for it
        assert done.returncode == 1 and "no release binary for macOS x86_64" in done.stderr


# ⌨️ `make completion` (and so `make install`) ------------------------------------------------

MAKEFILE_DIR = INSTALL.parent
# `uv tool dir --bin` names the stub dir, where a stub devperf prints its completion scripts.
UV = """#!/bin/sh
[ "$*" = "tool dir --bin" ] && echo "$STUBS"
"""


def make_completion(box: Path, shell: str, *args: str, **env: str):
    stubs = box / "stubs"
    _stub(stubs / "uv", UV)
    _stub(stubs / "devperf", FAKE_BINARY)
    full = {
        "HOME": str(box / "home"),
        "PATH": f"{stubs}:{os.environ['PATH']}",
        "SHELL": shell,
        "STUBS": str(stubs),
    }
    return subprocess.run(
        ["make", "-s", "-C", str(MAKEFILE_DIR), "completion", *args],
        env=full | env,
        capture_output=True,
        text=True,
    )


needs_make = pytest.mark.skipif(not shutil.which("make"), reason="make not installed")


@needs_make
def test_make_completion_writes_zsh_completion_for_zsh(box):
    done = make_completion(box, "/bin/zsh")
    assert done.returncode == 0, done.stderr
    assert (box / "home" / ".zfunc" / "_devperf").read_text() == "#compdef devperf\n"
    assert "✅ ⌨️ zsh completion → ~/.zfunc/_devperf" in done.stdout
    assert "fpath=(~/.zfunc $fpath)" in done.stdout  # no ~/.zshrc line yet


@needs_make
@pytest.mark.parametrize(("loaders", "note"), [("/no/such/loader", True), (str(INSTALL), False)])
def test_make_completion_writes_bash_completion_for_bash(box, loaders, note):
    done = make_completion(box, "/bin/bash", f"BASH_COMPLETION_LOADERS={loaders}")
    assert done.returncode == 0, done.stderr
    comp = box / "home" / ".local" / "share" / "bash-completion" / "completions" / "devperf"
    assert comp.read_text() == "complete -F __devperf_complete devperf\n"
    assert f"✅ ⌨️ bash completion → {comp}" in done.stdout
    assert ("bash-completion isn't installed, so add to ~/.bashrc:" in done.stdout) is note
    assert not (box / "home" / ".zfunc").exists()


@needs_make
def test_make_completion_follows_xdg_data_home(box):
    xdg = box / "xdg"
    done = make_completion(box, "/bin/bash", "BASH_COMPLETION_LOADERS=", XDG_DATA_HOME=str(xdg))
    assert done.returncode == 0, done.stderr
    assert (xdg / "bash-completion" / "completions" / "devperf").is_file()
    assert f". {xdg}/bash-completion/completions/devperf" in done.stdout


@needs_make
def test_make_completion_skips_other_shells(box):
    done = make_completion(box, "/usr/bin/fish")
    assert done.returncode == 0, done.stderr
    assert "tab completion is for zsh and bash, and your shell is fish: skipped" in done.stdout
    assert sorted(p.name for p in (box / "home").iterdir()) == []


# 🍎 macOS: /bin/bash is 3.2, too old for bash-completion 2, and Terminal reads ~/.bash_profile.

OLD_BASH = '#!/bin/sh\necho "3.2"\n'  # what `bash -c 'echo "${BASH_VERSINFO[0]}.…"'` prints


def _old_bash(box: Path) -> str:
    (box / "oldbash").mkdir()
    _stub(box / "oldbash" / "bash", OLD_BASH)
    return str(box / "oldbash" / "bash")


def test_install_sh_on_macos_bash_3_2_sources_the_script_from_bash_profile(box):
    _release(box, "devperf-9.9.9-macos-arm64", FAKE_BINARY)
    done = install(box, shell=_old_bash(box), FAKE_OS="Darwin", FAKE_ARCH="arm64")
    assert done.returncode == 0, done.stderr
    comp = box / "home" / ".local" / "share" / "bash-completion" / "completions" / "devperf"
    assert comp.is_file()
    assert "⚠️  bash-completion needs bash 4.2+ (yours: 3.2), so add to ~/.bash_profile:" in (
        done.stdout
    )
    assert f"    . {comp}" in done.stdout
    (box / "home" / ".bash_profile").write_text(f". {comp}\n")  # already there: no note
    again = install(box, shell=str(box / "oldbash" / "bash"), FAKE_OS="Darwin", FAKE_ARCH="arm64")
    assert again.returncode == 0 and "bash-completion needs" not in again.stdout


@needs_make
@pytest.mark.parametrize(
    ("old", "os_name", "loaders", "said"),
    [
        (
            True,
            "Darwin",
            str(INSTALL),
            "bash-completion needs bash 4.2+ (yours: 3.2), so add to ~/.bash_profile:",
        ),
        (
            False,
            "Darwin",
            "/no/such/loader",
            "bash-completion isn't installed, so add to ~/.bash_profile:",
        ),
        (
            True,
            "Linux",
            str(INSTALL),
            "bash-completion needs bash 4.2+ (yours: 3.2), so add to ~/.bashrc:",
        ),
    ],
)
def test_make_completion_sources_the_script_where_bash_completion_cannot(
    box, old, os_name, loaders, said
):
    shell = _old_bash(box) if old else "/bin/bash"
    done = make_completion(box, shell, f"BASH_COMPLETION_LOADERS={loaders}", FAKE_OS=os_name)
    assert done.returncode == 0, done.stderr
    assert said in done.stdout


def test_the_binary_smoke_test_drops_every_devperf_setting_from_the_caller():
    import re

    from devperf import config

    smoke = (INSTALL.parent / "scripts" / "smoke-binary.sh").read_text()
    dropped = set(re.findall(r"-u (DEVPERF_\w+)", smoke))
    wanted = {s.env for s in config.SETTINGS.values()} | {"DEVPERF_HOME", "DEVPERF_CONFIG"}
    assert dropped == wanted


# 🔧 ~/.local/bin on PATH: the hint names the file the login shell reads -------------------------

PATH_HINTS = [
    ("/bin/zsh", "Linux", "~/.zshrc"),
    ("/bin/zsh", "Darwin", "~/.zshrc"),
    ("/bin/bash", "Linux", "~/.bashrc"),
    ("/bin/bash", "Darwin", "~/.bash_profile"),
    ("/usr/bin/fish", "Linux", None),
    ("/usr/bin/tcsh", "Linux", "your shell's startup file"),
]


def said(rc: str | None) -> str:
    """The PATH hint's two lines for a shell's file (None: fish)."""
    if rc is None:
        return "⚠️  ~/.local/bin isn't on PATH — run once:\n    fish_add_path ~/.local/bin"
    export = 'export PATH="$HOME/.local/bin:$PATH"'
    return f"⚠️  ~/.local/bin isn't on PATH — add to {rc}:\n    {export}"


@pytest.mark.parametrize(("shell", "os_name", "rc"), PATH_HINTS)
def test_install_sh_path_hint_names_the_login_shells_file(box, shell, os_name, rc):
    arch = "arm64" if os_name == "Darwin" else "x86_64"
    if os_name == "Darwin":
        _release(box, "devperf-9.9.9-macos-arm64", FAKE_BINARY)
    done = install(box, shell=shell, FAKE_OS=os_name, FAKE_ARCH=arch)
    assert done.returncode == 0, done.stderr
    assert said(rc) in done.stdout
    assert "🌱 new here? devperf onboard" in done.stdout


@needs_make
@pytest.mark.parametrize(("shell", "os_name", "rc"), PATH_HINTS)
def test_make_path_hint_names_the_login_shells_file(box, shell, os_name, rc):
    full = {
        "HOME": str(box / "home"),
        "PATH": f"{box / 'stubs'}:/usr/bin:/bin",
        "SHELL": shell,
        "FAKE_OS": os_name,
    }
    done = subprocess.run(
        ["make", "-s", "-C", str(MAKEFILE_DIR), "path-hint"],
        env=full,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout == said(rc) + "\n"
    on_path = {**full, "PATH": f"{box / 'home' / '.local' / 'bin'}:{full['PATH']}"}
    quiet = subprocess.run(
        ["make", "-s", "-C", str(MAKEFILE_DIR), "path-hint"],
        env=on_path,
        capture_output=True,
        text=True,
    )
    assert quiet.stdout == ""
