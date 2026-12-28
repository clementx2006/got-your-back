# Got Your Back (GYB) · clementx2006 fork

GYB backs up Gmail messages to local storage through the Gmail API over HTTPS.
[clementx2006/got-your-back](https://github.com/clementx2006/got-your-back)
is an independently maintained fork of
[GAM-team/got-your-back](https://github.com/GAM-team/got-your-back),
originally written by [Jay Lee](mailto:jay0lee@gmail.com).
The [Apache License 2.0](LICENSE) and upstream copyright notices remain in place.

This fork builds on upstream **1.97**. The current fork release candidate is
**1.97+cx.5**, with planned tag **v1.97+cx.5**. See the [changelog](CHANGELOG.md)
for backup integrity changes, validation history and
[restore limitations](CHANGELOG.md#restore-reconciliation).

## macOS Apple Silicon only

**1.97+cx.5 supports macOS ARM64 only.** Intel Macs, Linux and Windows are
outside this release. Use a native Terminal session on an Apple Silicon Mac.
The installer needs Python 3.9 or later, `curl`, `tar` and `lipo` (Apple Command
Line Tools). The installed app includes its own Python runtime.

The [fork releases page](https://github.com/clementx2006/got-your-back/releases)
will host the archive and its SHA-256 file. Until both are published, use
the [local build](#local-macos-arm64-build) and [archive instructions](#archive-and-sha-256).
Use this fork's installer with the fork's assets.

### Install from a published release

Run these commands in zsh from the directory containing this fork's
[`install-gyb.sh`](install-gyb.sh). After publication you can also download
the script from the source tree at tag `v1.97+cx.5`.

```sh
zsh ./install-gyb.sh -v 1.97+cx.5
"$HOME/bin/gyb/gyb" --short-version
```

The version should be `1.97+cx.5`. The installer verifies the archive against
its matching `.sha256` file before extracting it into a temporary directory.
It checks for an ARM64 executable and runs `--short-version` in staging and
again at the final path. A missing, malformed or incorrect checksum stops
the install. Obtain both files from a trusted release. A matching checksum
alone cannot authenticate the publisher.

The installer leaves shell profiles unchanged. To run `gyb` by name, add
the following line to `~/.zshrc` and open a new Terminal window.

```sh
export PATH="$HOME/bin/gyb:$PATH"
```

For a **new account**, follow the [upstream setup guide](https://github.com/GAM-team/got-your-back/wiki)
to create a Google project and authorise GYB. The installer never starts
Google setup or prompts for credentials.

### Upgrade an existing installation

Stop running GYB jobs first. Use the same installation parent as before.
For the default location, the following command installs the latest stable
fork release. Add `-v 1.97+cx.5` to request this specific version.

```sh
zsh ./install-gyb.sh -l
"$HOME/bin/gyb/gyb" --short-version
```

For a custom location, `-d` takes the **parent** of the `gyb/` folder. Quote
paths containing spaces. This example upgrades `~/My Tools/gyb/gyb`.

```sh
zsh ./install-gyb.sh -l -d "$HOME/My Tools" -v 1.97+cx.5
"$HOME/My Tools/gyb/gyb" --short-version
```

Existing users can continue using their OAuth files without repeating setup.
Keep using the same `--config-folder` and `--local-folder` options if you
previously supplied them. The installer replaces only the executable, the
bundled `lib/` runtime and release documentation and requirements files.
Keep personal files outside those reserved paths. Configuration, OAuth files
and backups alongside the executable stay in place.

If installation fails, the installer returns a nonzero status. It restores
the previous bundle if the final check fails. An uncatchable interruption
such as power loss can leave a partial upgrade. If `.gyb-previous` remains
beside `gyb/`, keep it for recovery and inspect both directories before
retrying.

### Manual archive installation

Download these two files from the same fork release into one folder, keeping
their names unchanged.

- `gyb-1.97+cx.5-macos-aarch64.tar.xz`
- `gyb-1.97+cx.5-macos-aarch64.tar.xz.sha256`

To install the downloaded archive offline, run this from the directory
containing the installer. It uses the adjacent checksum file and the same
staging and rollback checks as an online install. You can also use this
command with a locally built archive.

```sh
zsh ./install-gyb.sh -v 1.97+cx.5 --archive "$HOME/Downloads/gyb-1.97+cx.5-macos-aarch64.tar.xz"
"$HOME/bin/gyb/gyb" --short-version
```

For a manual **fresh install without the script**, run `shasum -a 256` on
the archive and compare the full digest and filename to the single entry in
the checksum file. Stop if either differs or the checksum file is absent
or malformed. Extract the verified archive into an empty folder, run
`./gyb/gyb --short-version` there and confirm `1.97+cx.5`. Move the entire
`gyb/` folder, including `lib/`, into an unused destination and verify the
version again. Use the installer for upgrades to avoid overwriting user data.

For general usage, see the [upstream wiki](https://github.com/GAM-team/got-your-back/wiki)
and [original discussion group](https://groups.google.com/group/got-your-back).
Report fork-specific issues to [this repository](https://github.com/clementx2006/got-your-back/issues).
Keep credentials and mailbox contents out of reports.

## Verify a local backup

```sh
gyb --action verify-local --local-folder "/path/to/backup"
```

This works offline without an email address or credentials. It checks every
message listed in `msg-db.sqlite`, reports problems and prints counts by
confidence. A completed scan saves scores and UTC check times together,
leaving message files and Gmail references untouched. An interrupted scan
rolls back its database changes, including creation of the integrity table.
Exit status is 1 if any message fails or cannot be checked, and 0 after
a clean scan.

| Score | Evidence |
| --- | --- |
| 3 | SHA-256 matches the decoded raw Gmail download. This does not expire or depend on the message remaining in Gmail. |
| 2 | Without a hash, file size is within 1% of a positive Gmail `sizeEstimate`, inclusive. |
| 1 | A regular, nonempty file exists. An approximate size discrepancy alone is harmless. |
| 0 | Unverified, including incomplete reads, access errors or unusable reference data. |
| -1 | Missing, empty or non-regular file, exact original byte count mismatch, or SHA-256 mismatch. |

New raw downloads capture the estimate in the same request and record the
decoded length and SHA-256 after checking the temporary file before publication.
For older messages without a hash, normal backup saves positive Gmail size
estimates during label refresh without extra requests. Missing or invalid
estimates leave existing evidence unchanged. Run `verify-local` afterward to
check for score 2. `--fast-incremental` skips label refresh.

Synthetic chats and legacy files without Gmail evidence can reach only 1.
Verification trusts the database and never creates a reference from local bytes.
Normal backup still recovers missing or empty files and skips nonempty files.

## Compare existing mail with Gmail

```sh
gyb --email user@example.com --action backup --local-folder "/path/to/backup" --verify-online --verify-limit 100
```

Within the Gmail search results, GYB checks authoritative hashes locally.
It selects confirmed failures first, then messages without a hash, keeping
Gmail's newest-first order within each group. A local match or a valid staged
copy avoids another full download. Omit `--verify-limit` for all candidates
or use `0` for local checks only. The limit never restricts new backups,
missing or empty file recovery, or local hash checks.

A backup with `--verify-online` can exit successfully (status 0) while
reporting integrity failures. Review the warnings and run `integrity-report`
to check recorded scores, pending repairs and conflicts.

Each selected raw request also refreshes labels unless `--fast-incremental`
is set. Comparisons use the usual quota, batching and retry controls.
With `--memory-limit`, GYB uses recorded size estimates and requests
unknown-size comparisons individually. `--stats` counts online comparisons
separately from backups.

A match records the decoded Gmail SHA-256, exact length and score 3.
On mismatch GYB leaves the nonempty original in place, stages the Gmail
copy under `pending-repairs/` and records score -1. A separate local hash
detects later edits. If Gmail disagrees with a prior authoritative hash,
GYB retains the reference and both files for manual review. For missing
or empty files, automatic recovery still installs the verified download.
Any differing prior hash remains visible as a conflict.

## Review and approve repairs offline

Keep the backup idle and on a local filesystem. These actions need no
credentials or network access. `integrity-report` shows the last recorded
scores and evidence, counting messages without evidence as 0.
`repair-review` lists pending Gmail IDs and conflicts. Neither overview
scans message files.

```sh
gyb --action integrity-report --local-folder "/path/to/backup"
gyb --action repair-review --local-folder "/path/to/backup"
gyb --action repair-review --local-folder "/path/to/backup" --repair-message 18af01
```

Select an ID to check both files against the staging record and current
Gmail evidence. Review shows important headers, a short excerpt around
the first decoded plain-text difference per part, and attachment sizes
and hashes. It omits HTML and attachment contents. MIME comparison is
advisory and can be incomplete for malformed, nested or large messages.
It parses up to 4 MiB per file and shows up to 20 parts, differences first.
File hashing and repair checks still cover the entire file.

Preview selected IDs or all staged repairs without changing the backup.
Review and preview stop if a nonempty SQLite write-ahead log prevents
a read-only check. Close backup writers and retry. Keep any log files.

```sh
gyb --action repair-local --local-folder "/path/to/backup" --repair-message 18af01 --dry-run
gyb --action repair-local --local-folder "/path/to/backup" --repair-all --dry-run
```

To apply repairs, choose **one** selection method. Repeat `--repair-message`
for individual approvals or spell out `--repair-all` to approve every
eligible staged repair in this backup. A preview grants no approval.

```sh
gyb --action repair-local --local-folder "/path/to/backup" --repair-message 18af01 --repair-message 18af02
gyb --action repair-local --local-folder "/path/to/backup" --repair-all
```

GYB rechecks each proposal before installation. It refuses unsafe paths,
changed originals or evidence, and missing or altered staged files. It
saves a unique original in `quarantine/`, atomically replaces the file and
verifies it before recording score 3. Each repair commits separately.
One failure leaves other IDs eligible for processing.

Bulk and preview summaries count distinct Gmail IDs. Unstaged failures
are outside the batch. Eligible counts include later installation failures.
Previews always complete zero replacements.

- **0** means review succeeded or no repair was refused or failed.
  Reviewing a refused proposal, an empty batch and conflicts skipped by
  `--repair-all` all return 0.
- **1** indicates a missing requested ID, database error, refusal or repair
  failure, including a preview refusal or an explicitly selected conflict.
- **2** indicates invalid arguments, including mixed selection options.

If the original changed after staging, use `integrity-report` to locate both
files. For an ordinary pending repair, save a copy of the changed original
and move the staged file to a separate safe location outside the backup.
Leave the original in place and rerun `backup --verify-online` with the
message in scope. Review the new comparison before approving any repair.
Keep both copies for manual review if Gmail is unavailable or GYB reports a conflict.

Keep the backup idle during verification and repair. An interruption after
replacement can leave a pending entry alongside the installed file. Keep
the quarantine and staged copies. A subsequent `--verify-online` check can
confirm the recovered file and clear that entry without deleting either copy.

The schema stays at version 6. GYB uses `message_integrity` and adds
`pending_repairs` only when needed. Older clients may ignore these tables
and leave stale evidence or repair records if they write to the backup.
Use cx.5 for writes while repairs are pending.

## Gmail quota and performance

Starting with 1.97+cx.2, Gmail quota and batch sizes can be
configured without changing the source code.

| Option | Default | Supported values |
| --- | --- | --- |
| `--quota-per-minute` | 2400 | 60–6000 quota units/minute |
| `--batch-size` | 10 for backup; 1 for restore | 1–100, subject to action-specific caps |
| `--stats` | Disabled | Enable optional performance statistics |

The quota budget is enforced locally per GYB process using a rolling
60-second window. It does not change Google's server-side quota.
Other processes using the same Gmail account and API project may
consume additional quota.

Message reads and imports are capped at 50 operations per batch.
GYB automatically splits batches when their combined quota cost
would exceed the configured minute budget.

With the verified multipart client, raw message reads cost 60
quota units each, while minimal and metadata reads cost 20.
Batching reduces HTTP overhead but does not reduce quota consumption.

### Example configurations

Retain the cx.1 performance defaults:

```sh
gyb --email user@example.com --action backup --stats
```

Use the sustained-tested high-performance configuration:

```sh
gyb --email user@example.com --action backup --quota-per-minute 4800 --batch-size 10 --stats
```

Use a moderate increase over the default quota budget:

```sh
gyb --email user@example.com --action backup --quota-per-minute 3600 --batch-size 10 --stats
```

Higher quota settings may trigger Gmail throttling. Larger batches
may increase peak memory use, especially for messages with large
attachments. The existing retry and backoff policies remain in place.
Use `--memory-limit` when appropriate; size estimation requires
additional Gmail requests.

The default quota and backup batch size are unchanged from cx.1.
Quota settings require no database migration.

### Measured performance

Live testing on one Gmail account demonstrated the following
performance using the macOS ARM64 development environment.

| Quota/min | Batch | Messages | Messages/hour | Rate-limit results |
| ---: | ---: | ---: | ---: | ---: |
| 2400 | 10 | 317 | 2373 | 0 |
| 2400 | 40 | 317 | 1583 | 44 |
| 3000 | 10 | 317 | 2952 | 0 |
| 3600 | 10 | 317 | 3558 | 0 |
| 4800 | 10 | 317 | 4738 | 0 |
| 6000 | 10 | 317 | 5181 | 0 |
| 4800 | 10 | 2776 | 4785 | 0 |

The six 317-message backups contained matching Gmail message IDs
and SHA-256 file hashes, including the run affected by rate limiting.

The sustained 2776-message backup completed in 2088.5 seconds,
with no observed rate-limit results or retries. A subsequent
incremental run refreshed all 2776 messages in 698.1 seconds
without downloading any new messages.

A larger batch is not necessarily faster. The batch-40 test
encountered throttling and performed worse than batch 10.

A quota budget of 4800 with batch size 10 approximately doubled
measured sustained throughput compared with the default benchmark.
Results may vary by account, network, message sizes and Gmail
server-side limits. The conservative defaults remain unchanged.

### Performance statistics

The optional `--stats` flag reports per-invocation statistics to
standard error, including:

- Configured quota and requested batch size.
- Locally accounted Gmail quota units and reservations.
- Time spent waiting in the quota limiter.
- GYB retry rounds and observed rate-limit results.
- Successfully backed-up messages and refreshed labels.
- Elapsed time and average backup throughput.

Statistics include locally accounted authentication replays and
retry requests. They do not represent Google's measured quota usage.
Retry rounds count GYB-level retries, not internal HTTP replays.
Rate-limit results count affected request results, which may differ
from the number of HTTP errors.

Average quota utilisation is reported for runs lasting at least
60 seconds and can exceed 100% over finite observation periods.

Statistics are not stored in the backup database and require no
additional Gmail requests. Failed or interrupted operations also
report statistics when normal exception handling remains possible.

Detailed restore completion statistics are not included in cx.2.

## Version and update policy

- Append the [PEP 440 local version](https://packaging.python.org/en/latest/specifications/version-specifiers/#local-version-identifiers)
  `+cx.N` to the upstream base. Increment the revision within that base
  (`1.97+cx.4`, `1.97+cx.5`, …). Restart at `+cx.1` on a new base, e.g. `1.98+cx.1`.
  Prefix the application version with `v` for the GitHub tag only.
- Weekly checks select the highest stable fork version among the first 100
  releases returned by the fork API. They ignore drafts, prereleases, plain
  upstream versions and unrelated suffixes. `1.97+cx.10` sorts after `1.97+cx.2`.
  Create `noupdatecheck.txt` in the configuration folder to skip automatic checks.
- The installer uses the same numeric ordering for stable fork releases.
  Each release needs a matching `macos-aarch64.tar.xz` archive and its
  `.sha256` file. Pinned versions can have an optional leading `v`.

## Local macOS ARM64 build

The tested environment was macOS 26.7.3 on Apple Silicon, native CPython 3.15.3,
OpenSSL 4.1.1 and pip 26.3. [The build snapshot](requirements-macos-arm64.txt)
records the installed packages, including these direct dependencies.

| Package | Tested version |
| --- | --- |
| google-api-python-client | 2.204.1 |
| google-auth | 2.63.5 |
| google-auth-httplib2 | 0.4.4 |
| google-auth-oauthlib | 1.5.0 |
| httplib2 | 0.32.1 |
| packaging | 26.4 |
| PyInstaller | 6.22.3 |
| pyinstaller-hooks-contrib | 2026.11 |

The multipart recovery path is enabled only with `google-api-python-client==2.204.1`.
Other client versions use individual requests with the same quota limiter.

From the repository root, use an ARM64 Python and the macOS command line tools.
For a fresh environment, run the following setup once.

```sh
python3.15 -m venv .venv
.venv/bin/python -m pip install -r requirements-macos-arm64.txt
```

Run the remaining blocks in the same shell. Build into a fresh staging folder
so the archive contains only the application, bundled dependencies and release
documentation. The following tests and smoke checks work offline.
The separate `--version` diagnostic attempts a live TLS connection to Google.

```sh
set -e
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -v
mkdir -p dist
out=$(mktemp -d dist/gyb-release.XXXXXXXX)
unset codesign_identity
export PYINSTALLER_CONFIG_DIR="$PWD/$out/cache" PYINSTALLER_BUILD_ONEDIR=yes
.venv/bin/python -m PyInstaller --clean --distpath "$out/stage" --workpath "$out/build" gyb.spec
app="$out/stage/gyb"
file "$app/gyb"
test "$(lipo -archs "$app/gyb")" = arm64
codesign --verify --strict "$app/gyb"
"$app/gyb" --help >/dev/null
version=$("$app/gyb" --short-version)
test "$version" = "1.97+cx.5"
test "$version" = "$(.venv/bin/python gyb.py --short-version)"
```

This is an ad hoc signed, one-directory build. Local signature verification
does not establish Developer ID signing, notarisation or Gatekeeper acceptance
on another Mac.

## Archive and SHA-256

Use the existing `macos-aarch64` asset naming convention. Preserve the top-level
`gyb/` directory. Create and check the checksum in the archive's directory so it
can be verified again after moving both files.

```sh
cp LICENSE README.md CHANGELOG.md requirements-macos-arm64.txt requirements.txt "$app/"
archive="gyb-$version-macos-aarch64.tar.xz"
COPYFILE_DISABLE=1 tar -cJf "$out/$archive" -C "$out/stage" gyb
(
  cd "$out"
  shasum -a 256 "$archive" > "$archive.sha256"
  shasum -a 256 -c "$archive.sha256"
  mkdir verify
  tar -xJf "$archive" -C verify
  cd verify
  test "$(./gyb/gyb --short-version)" = "$version"
  ./gyb/gyb --help >/dev/null
  codesign --verify --strict ./gyb/gyb
)
echo "$out/$archive"
```

## Automated builds

The macOS ARM64 release workflow builds, tests and generates signed
build attestations for release artifacts.

Archives produced by this workflow can be verified using their SHA-256 checksums
and GitHub CLI. Set the archive, release version and expected
source commit independently before verification:

```sh
gh attestation verify "$ARCHIVE" \
  --repo clementx2006/got-your-back \
  --signer-workflow clementx2006/got-your-back/.github/workflows/release.yml \
  --source-ref "refs/tags/v$VERSION" \
  --source-digest "$APPROVED_COMMIT" \
  --deny-self-hosted-runners
```

See the [release workflow](.github/workflows/release.yml)
for implementation details.
