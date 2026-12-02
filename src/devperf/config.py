"""🔧 Settings: one table (`SETTINGS`), resolved per key as env var > config file > default.

CLI flags beat all three (they're applied by the command, or, for `--db`, by setting
DEVPERF_DB). The config file is `<data home>/config.toml` (DEVPERF_CONFIG overrides the path),
a flat TOML table read once per process. The data home itself never comes from the file.
"""

import contextlib
import json
import math
import os
import re
import sys
import tempfile
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

# The source checkout when installed editable (`make install`); meaningless for a wheel install.
REPO_ROOT = Path(__file__).resolve().parents[2]
# 📦 A release binary (PyInstaller): the code runs from a temp extraction dir, not a checkout.
FROZEN = bool(getattr(sys, "frozen", False))
OUTLOOK_PROFILE = (
    "Library/Group Containers/UBF8T346G9.Office/Outlook/Outlook 15 Profiles/Main Identity/Osa"
)
FILE_NAME = "config.toml"


class ConfigError(ValueError):
    """A setting (or the config file) that can't be used; the message names where it came from."""


def checkout() -> Path | None:
    """The source checkout devperf runs from (editable install), else None (wheel or binary)."""
    if FROZEN or not (REPO_ROOT / "pyproject.toml").is_file():
        return None
    return REPO_ROOT


def data_home_source() -> tuple[Path, str]:
    """🗄️ The data home and why: DEVPERF_HOME, else a checkout's data/, else XDG. Never the file."""
    if home := os.environ.get("DEVPERF_HOME"):
        return Path(home).expanduser(), "env DEVPERF_HOME"
    if (repo := checkout()) and (repo / "data").is_dir():
        return repo / "data", "the checkout's data/"
    xdg = os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share"
    return Path(xdg).expanduser() / "devperf", "XDG data dir"


def data_home() -> Path:
    """🗄️ Where the DB, raw pulls and config.toml live: DEVPERF_HOME, else a checkout's data/,
    else XDG."""
    return data_home_source()[0]


def config_file() -> Path:
    """🔧 The config file: DEVPERF_CONFIG, else <data home>/config.toml (it may not exist)."""
    if path := os.environ.get("DEVPERF_CONFIG"):
        return Path(path).expanduser()
    return data_home() / FILE_NAME


# ---------------------------------------------------------------------------------------------
# Defaults that need computing


LOCALTIME = Path("/etc/localtime")
TIMEZONE_FILE = Path("/etc/timezone")  # Debian and friends
# The zone name after a zoneinfo folder: …/zoneinfo/Europe/Berlin (Linux),
# /var/db/timezone/zoneinfo/Australia/Sydney → …/zoneinfo.default/Australia/Sydney (macOS).
ZONE_PATH = re.compile(r"zoneinfo[^/]*/(?:posix/|right/)?(.+)$")


def _zone_in(path: str) -> str:
    m = ZONE_PATH.search(path)
    return m[1] if m else ""


@cache
def system_zone() -> str | None:
    """🌴 This machine's IANA time zone: TZ, else where /etc/localtime links (one level, then the
    final target), else /etc/timezone; None when none of them names a zone."""
    candidates = [os.environ.get("TZ", "").removeprefix(":")]
    with contextlib.suppress(OSError):
        candidates.append(_zone_in(os.readlink(LOCALTIME)))
    candidates.append(_zone_in(os.path.realpath(LOCALTIME)))
    with contextlib.suppress(OSError, UnicodeDecodeError):
        candidates.append(TIMEZONE_FILE.read_text().strip())
    for name in candidates:
        if name and not name.startswith("/") and _zone_ok(name):
            return name
    return None


def _zone_ok(name: str) -> bool:
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return False
    return True


def today() -> date:
    """Today, for defaults (tests move it)."""
    return date.today()


def _default_notes() -> Path:
    if home := os.environ.get("DEVPERF_HOME"):
        return Path(home).expanduser() / "1x1"
    if (repo := checkout()) and (repo / "1x1").is_dir():
        return repo / "1x1"
    return data_home() / "1x1"


# ---------------------------------------------------------------------------------------------
# The settings table


@dataclass(frozen=True)
class Setting:
    key: str  # the config.toml key; the env var is DEVPERF_<KEY>
    kind: str  # path · text · url · date · int · float · hours · tz · bool
    default: Callable[[], Any]
    help: str
    low: float | None = None  # numbers: inclusive bounds
    high: float | None = None
    above: bool = False  # low is exclusive

    @property
    def env(self) -> str:
        return f"DEVPERF_{self.key.upper()}"


def _home(name: str) -> Callable[[], Path]:
    return lambda: data_home() / name


SETTINGS: dict[str, Setting] = {
    s.key: s
    for s in [
        Setting("db", "path", _home("devperf.db"), "🗄️ database path (also --db)"),
        Setting("raw_dir", "path", _home("raw"), "🔁 raw API pages"),
        Setting("roster", "path", _home("roster.csv"), "👥 roster CSV for devperf roster import"),
        Setting("repos_file", "path", _home("repos.txt"), "📚 repo scope file"),
        Setting("notes", "path", _default_notes, "📓 1:1 notes folder, one <handle>.md each"),
        Setting(
            "outlook_logs",
            "path",
            lambda: Path.home() / OUTLOOK_PROFILE,
            "🌴 Outlook for Mac's free/busy log folder",
        ),
        Setting("gh_org", "text", lambda: "", "🐙 GitHub org to pull; unset = skipped"),
        Setting("ado_org_url", "url", lambda: "", "🔷 ADO organisation URL; unset = skipped"),
        Setting(
            "backfill_since",
            "date",
            lambda: f"{today().year}-01-01",
            "🔁 first backfill start",
        ),
        Setting("tracking_start", "date", lambda: None, "📊 start of the tracked period"),
        Setting("dormant_days", "int", lambda: 60, "📚 days without a push before dormant", 1),
        Setting(
            "score_spread",
            "float",
            lambda: 0.15,
            "🏆 score points per SD around 1.00",
            0,
            above=True,
        ),
        Setting("rate_prior_n", "float", lambda: 5.0, "🏆 rate shrinkage, in PRs (0 = off)", 0),
        Setting("min_availability", "float", lambda: 0.20, "🌴 availability to be ranked", 0, 1),
        Setting("work_hours", "hours", lambda: "09:00-17:00", "🌴 default working hours"),
        Setting("work_tz", "tz", lambda: system_zone() or "UTC", "🌴 time zone of working hours"),
        Setting("focus_min_h", "float", lambda: 2.0, "🌴 shortest focus block (hours)", 0),
        Setting("verbose", "bool", lambda: False, "🌐 log every HTTP request"),
        Setting(
            "onboard_skipped",
            "text",
            lambda: "",
            "🌱 devperf onboard steps you chose to skip (scope, schedule), comma-separated",
        ),
    ]
}
# Not settings; named so `setup config set` can say why.
NOT_IN_FILE = {
    "home": "the data home holds config.toml, so it can't come from it: set DEVPERF_HOME",
    "config": "the config file's own path: set DEVPERF_CONFIG",
}


def show(value: Any) -> str:
    """A value as `setup config` prints it."""
    if value is None or value == "":
        return "none"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


# ---------------------------------------------------------------------------------------------
# Parsing one value

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
FALSE = {"", "0", "false", "no", "off"}  # any other text is on: DEVPERF_VERBOSE=1, =yes, …
CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _number(s: Setting, raw: Any) -> float:
    what = "a whole number" if s.kind == "int" else "a number"
    if s.high is not None:
        what += f" between {s.low:g} and {s.high:g}"
    elif s.low is not None:
        what += f" {'>' if s.above else '≥'} {s.low:g}"
    if isinstance(raw, bool) or not isinstance(raw, int | float | str):
        raise ValueError(f"must be {what}")
    try:
        n = float(raw) if s.kind == "float" else _whole(raw)
    except ValueError:
        raise ValueError(f"must be {what}") from None
    low_ok = s.low is None or (n > s.low if s.above else n >= s.low)
    if not math.isfinite(n) or not low_ok or (s.high is not None and n > s.high):
        raise ValueError(f"must be {what}")
    return n


def _whole(raw: Any) -> int:
    if isinstance(raw, float):
        if not raw.is_integer():
            raise ValueError
        return int(raw)
    return int(raw)


def parse(s: Setting, raw: Any, base: Path | None = None) -> Any:
    """`raw` (an env string, a TOML value or a CLI argument) as the setting's type, else
    ValueError saying what it must be. Relative paths are resolved against `base` (the config
    file's folder) when given."""
    if s.kind in ("int", "float"):
        n = _number(s, raw)
        return int(n) if s.kind == "int" else n
    if s.kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, str):
            return raw.strip().lower() not in FALSE
        raise ValueError("must be true or false")
    if s.kind == "date":
        if isinstance(raw, date):  # a bare TOML date: backfill_since = 2026-01-01
            return raw.isoformat()
        if isinstance(raw, str) and DATE_RE.match(raw.strip()):
            try:
                return date.fromisoformat(raw.strip()).isoformat()
            except ValueError:
                pass
        raise ValueError("must be a date, YYYY-MM-DD")
    if not isinstance(raw, str):
        raise ValueError("must be a string")
    value = raw.strip()
    if CONTROL.search(value):
        raise ValueError("must not contain control characters")
    if s.kind == "path":
        if not value:
            raise ValueError("must be a path")
        path = Path(value).expanduser()
        return base / path if base and not path.is_absolute() else path
    if s.kind == "url" and value and not value.startswith(("https://", "http://")):
        raise ValueError("must be a URL like https://dev.azure.com/<org>")
    if s.kind == "tz" and not _zone_ok(value):
        raise ValueError("must be an IANA time zone like Europe/Berlin")
    if s.kind == "hours":
        from devperf import workhours  # imports this module

        try:
            workhours.parse(value)
        except ValueError:
            raise ValueError(
                "must be working hours like 09:00-17:00 or 'mon-thu 08:00-17:00, fri 08:00-12:00'"
            ) from None
    return value


# ---------------------------------------------------------------------------------------------
# The file

_FILES: dict[Path, dict[str, Any]] = {}


def reload() -> None:
    """Forget the cached file, so the next read sees edits (tests, `setup config set`)."""
    _FILES.clear()


def read_file(path: Path | None = None) -> dict[str, Any]:
    """The config file's table ({} when there's none), read once per process and path."""
    path = path or config_file()
    if path not in _FILES:
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except (OSError, UnicodeDecodeError) as e:
            raise ConfigError(f"can't read config file {path}: {e}") from None
        try:
            _FILES[path] = tomllib.loads(text)
        except tomllib.TOMLDecodeError as e:
            raise ConfigError(f"config file {path} isn't valid TOML: {e}") from None
    return _FILES[path]


@dataclass
class Resolved:
    setting: Setting
    value: Any
    source: str  # flag · env · file · default
    where: str = ""  # the env var or the file
    shadowed: bool = False  # the file sets it too, but env wins


# Settings given on the command line (key → (flag, value)), e.g. --db: they beat everything.
FLAGS: dict[str, tuple[str, str]] = {}


def from_flag(key: str, flag: str, raw: str) -> None:
    """Record a CLI flag's value for `key` (the root callback does this for --db)."""
    FLAGS[key] = (flag, raw)


def resolve(key: str) -> Resolved:
    """One setting's value and where it came from: flag > env var > config file > default."""
    s = SETTINGS[key]
    if key in FLAGS:
        flag, raw = FLAGS[key]
        try:
            return Resolved(s, parse(s, raw), "flag", flag)
        except ValueError as e:
            raise ConfigError(f"{flag} {e}, got {raw!r}") from None
    raw_env = os.environ.get(s.env, "")
    in_file = None
    if raw_env:
        try:
            value = parse(s, raw_env)
        except ValueError as e:
            raise ConfigError(f"{s.env} {e}, got {raw_env!r}") from None
        path = config_file()
        try:
            in_file = key in read_file(path)
        except ConfigError:
            in_file = False
        return Resolved(s, value, "env", s.env, bool(in_file))
    path = config_file()
    table = read_file(path)
    if key in table:
        try:
            value = parse(s, table[key], path.parent)
        except ValueError as e:
            raise ConfigError(f"{key} in {path} {e}, got {table[key]!r}") from None
        return Resolved(s, value, "file", str(path))
    return Resolved(s, s.default(), "default")


def get(key: str) -> Any:
    """🔧 A setting's value (env var > config file > default); ConfigError if it's invalid."""
    return resolve(key).value


def problems() -> list[str]:
    """Why settings can't be used: an unreadable file, or bad values (env or file)."""
    try:
        read_file()
    except ConfigError as e:
        return [str(e)]
    out = []
    for key in SETTINGS:
        try:
            resolve(key)
        except ConfigError as e:
            out.append(str(e))
    return out


def unknown_keys() -> list[str]:
    """Keys in the config file that aren't settings (ignored), each with why."""
    try:
        table = read_file()
    except ConfigError:
        return []
    return [
        f"{key}: {NOT_IN_FILE.get(key, 'not a devperf setting, ignored')}"
        for key in table
        if key not in SETTINGS
    ]


def rows() -> list[tuple[str, str, str, str | None]]:
    """(key, value, source, problem) per setting, the data home first, for `setup config`."""
    home, why = data_home_source()
    out: list[tuple[str, str, str, str | None]] = [
        ("home", str(home), why + " (never the file)", None)
    ]
    for key in SETTINGS:
        try:
            r = resolve(key)
        except ConfigError as e:
            out.append((key, "", "", str(e)))
            continue
        source = {"flag": f"flag {r.where}", "env": f"env {r.where}", "file": "file"}.get(
            r.source, "default"
        )
        if r.shadowed:
            source += " (overrides the file)"
        if key == "work_tz" and r.source == "default" and system_zone() is None:
            source += " (no system zone found)"
        out.append((key, show(r.value), source, None))
    return out


# ---------------------------------------------------------------------------------------------
# Writing the file: `devperf setup config set/unset` (and `devperf onboard`)

KEY_LINE = r"^[ \t]*(?:{k}|\"{k}\"|'{k}')[ \t]*="


def _toml(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return repr(value)
    return json.dumps(str(value), ensure_ascii=False)  # a valid TOML basic string


def _check_key(key: str) -> Setting:
    if key in NOT_IN_FILE:
        raise ConfigError(f"{key}: {NOT_IN_FILE[key]}")
    if key not in SETTINGS:
        raise ConfigError(f"unknown setting {key!r}; one of: {', '.join(SETTINGS)}")
    return SETTINGS[key]


def _edit(path: Path, key: str, line: str | None) -> None:
    """Replace, add (line) or drop (None) `key`'s line, keeping every other line and comment."""
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    before = read_file(path)  # refuses a file that doesn't parse
    lines = old.splitlines(keepends=True)
    table_at = next((i for i, x in enumerate(lines) if x.lstrip().startswith("[")), len(lines))
    pattern = re.compile(KEY_LINE.format(k=re.escape(key)))
    at = next((i for i in range(table_at) if pattern.match(lines[i])), None)
    new = [f"{line}\n"] if line is not None else []
    if at is not None:
        if new:
            new = [f"{line}{_comment(lines[at])}\n"]
        lines[at : at + 1] = new
    else:
        if table_at and not lines[table_at - 1].endswith("\n"):
            lines[table_at - 1] += "\n"
        lines[table_at:table_at] = new
    text = "".join(lines)
    want = {k: v for k, v in before.items() if k != key}
    try:
        if line is not None:
            want[key] = tomllib.loads(line)[key]
        ok = tomllib.loads(text) == want
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:  # a multi-line value, say: don't guess
        raise ConfigError(f"can't edit {key} in {path} safely; edit the file by hand")
    _write(path, text)


def _comment(line: str) -> str:
    """A key line's trailing `# comment` (with the spaces before it), else ""."""
    body = line.rstrip("\r\n")
    try:
        whole = tomllib.loads(body)
    except tomllib.TOMLDecodeError:
        return ""
    for i, ch in enumerate(body):
        if ch != "#":
            continue
        try:
            if tomllib.loads(body[:i]) == whole:  # this # isn't inside the value
                return body[len(body[:i].rstrip()) :]
        except tomllib.TOMLDecodeError:
            continue
    return ""


def _write(path: Path, text: str) -> None:
    """Atomically: a temp file in the same folder, then a rename. Keeps the file's mode, and
    writes through a symlink to its target rather than replacing the link."""
    path = Path(os.path.realpath(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    reload()


def set_value(key: str, raw: str) -> Any:
    """Validate `raw` for `key` and write it to the config file; returns the value stored."""
    s = _check_key(key)
    path = config_file()
    try:
        value = parse(s, raw)
    except ValueError as e:
        raise ConfigError(f"{key} {e}, got {raw!r}") from None
    if s.kind == "path":  # relative to where you are, not to the file
        value = Path(os.path.abspath(value))
    _edit(path, key, f"{key} = {_toml(str(value) if s.kind == 'path' else value)}")
    return value


def unset_value(key: str) -> bool:
    """Drop `key` from the config file; False if it wasn't there. Unknown keys can be dropped."""
    path = config_file()
    if key not in read_file(path):
        if key not in NOT_IN_FILE:
            _check_key(key)
        return False
    _edit(path, key, None)
    return True


# ---------------------------------------------------------------------------------------------
# Named accessors


def rate_prior_n() -> float:
    """🏆 Rank rates (⏪ reverted, 🔁 push-back) are pulled toward the cohort's pooled rate as if
    each person had this many more PRs at that rate: a number ≥ 0, else ConfigError (a
    ValueError), raised where rank runs."""
    return get("rate_prior_n")


def raw_dir() -> Path:
    return get("raw_dir")


def db_path() -> Path:
    return get("db")


def notes_dir() -> Path:
    """📓 1:1 notes, one <handle>.md each: DEVPERF_NOTES, the file's `notes`, $DEVPERF_HOME/1x1,
    a checkout's 1x1/, else <data home>/1x1."""
    return get("notes")


def outlook_logs() -> Path:
    """🌴 Outlook for Mac's service-log folder (free/busy); DEVPERF_OUTLOOK_LOGS overrides."""
    return get("outlook_logs")


def roster_csv() -> Path:
    return get("roster")


def repos_file() -> Path:
    """📚 The repo scope file (one pattern per line): DEVPERF_REPOS_FILE, the file's
    `repos_file`, else <data home>/repos.txt."""
    return get("repos_file")
