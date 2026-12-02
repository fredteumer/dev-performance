# Security policy 🔒

devperf keeps data about people (a roster, status history, activity, calendar free/busy, 1:1 notes)
and runs with your GitHub and Azure DevOps logins, so security reports are taken seriously.

## Reporting a vulnerability

**Please don't open a public issue.** Report it privately through GitHub's private vulnerability
reporting: the repository's **Security** tab → **Report a vulnerability**
([direct link](https://github.com/fredteumer/dev-performance/security/advisories/new)).

If private reporting isn't available, open an issue that only asks for a private contact, with
no details of the problem, and wait for a maintainer to reach you.

Include what you found, the devperf version (`devperf --version`) and OS, and the steps to
reproduce it, with fictional data only (see [CONTRIBUTING.md](CONTRIBUTING.md)). Never attach a
real database, roster, raw API page or token. The conversation and the fix happen in the private
advisory, and the details are published once a fixed release is out.

## In scope

- **Data leaks:** anything that sends roster, activity, calendar or 1:1 note data anywhere other
  than the local data home; puts in the database what devperf promises not to store there (bodies
  of PRs, issues, comments or commit messages, calendar subjects, locations or attendees, 1:1 note
  text); or writes 1:1 note text to a file or pipe.
- **Token handling:** a `gh` or `az` token written to disk, logged (including with
  `DEVPERF_VERBOSE`), put in an error message, or sent to a host other than the GitHub or Azure
  DevOps API.
- **Injection through tab completion:** a value from the database (a handle, team or repo name)
  that runs code or commands when completed in zsh or bash.
- **The installer and release binaries:** `install.sh` or `make install-release` installing a
  binary that doesn't match the release's `SHA256SUMS`, running something other than what it
  downloaded, or replacing a working install with a broken one; anything in the release workflow
  that lets someone other than a maintainer publish a release.
- **Command or SQL injection** from data pulled from GitHub or Azure DevOps (repo names, titles,
  branch names) into a shell, `sqlite3`, launchd or systemd units.

## Out of scope

- Who can read your data home: it's a folder on your machine, protected by your OS account. Keep
  it (and the raw API cache, which holds full responses) on an encrypted disk.
- What your GitHub or Azure DevOps permissions let your login see. devperf reads only what
  your `gh` and `az` logins can already read.
- Outlook's own local cache, which devperf reads but doesn't create.

## Supported versions

Fixes go into the latest release. Upgrade by running `install.sh` again, or `git pull` and
`make install` from source.
