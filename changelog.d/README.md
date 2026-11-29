# Pending changelog notes

Pull requests do not edit `CHANGELOG.md` or bump `anteroom/VERSION`. Add one
note file here instead:

```text
changelog.d/<slug>.md          # patch bump (the default)
changelog.d/<slug>.minor.md    # minor bump, only when the seller asks
changelog.d/<slug>.major.md    # major bump, only when the seller asks
```

Use your branch name as the slug, lowercased, with every run of other
characters turned into a hyphen (`t3/Fix_Thing` → `t3-fix-thing`), so two pull
requests never pick the same file. A pull request that changes `anteroom/`
without adding its note fails the **Changelog** check in Quick checks, and
`./check.sh` stops on it before the long suites (dependency-bot pull requests
are exempt; the Version workflow's release commits are not pull requests). The note holds one or more bullets in
the seller's words:

```markdown
- Keep listing-rule loading from freezing the app.
```

After the pull request merges, the **Version** workflow
(`.github/workflows/version.yml`) runs `anteroom/scripts/release-changelog.py`:
each merged pull request's notes become one version, written as the top
`## <version> — <YYYY-MM-DD>` section of `CHANGELOG.md`, and the note files are
deleted. It then starts the macOS release build for that version.
