# Changelog

## 1.97+cx.6 (2026-12-29)

- Add offline `health-report` with separate exit codes for problems and incomplete checks.
- Add `snapshot-db` with validated SQLite snapshots and configurable retention (14 by default).

## 1.97+cx.5 (included in 1.97+cx.6)

- Review pending repairs and compare message contents offline with `repair-review`.
- Approve eligible staged repairs with `repair-local --repair-all` or preview either selection with `--dry-run`.
- Report conflicts, quarantine paths and recovery steps when a replacement cannot be recorded.

## 1.97+cx.4 (included in 1.97+cx.6)

- Add optional `--verify-online` and `--verify-limit` to backup. Check known
  hashes locally and compare failures first using the label refresh request.
- Stage mismatches without replacing nonempty files. Retain conflicting
  Gmail references in an optional schema-6 `pending_repairs` table.
- Add offline `integrity-report` and explicit `repair-local --repair-message ID`
  with quarantine, atomic replacement and readback verification.

## 1.97+cx.3 (included in 1.97+cx.6)

- Verify new raw Gmail downloads before atomic publication and record
  SHA-256, exact length and Gmail size estimate without extra requests.
- Add offline `verify-local` checks, failure details and confidence counts.
- Capture size estimates for unhashed mail during normal label refresh so
  `verify-local` can award score 2 without extra Gmail requests.
- Add an optional schema-6 integrity table. Existing backups remain usable
  without hashes. Restore and missing or empty file recovery are unchanged.

## 1.97+cx.2 (2026-12-13)

Configurable Gmail quota and performance controls, building on cx.1.

### Performance and quota

- Add `--quota-per-minute` with a default of 2400 and an accepted
  range of 60–6000 units per minute.
- Split batches according to both operation count and quota cost.
- Raise the maximum read batch size from 10 to 50 while retaining
  the existing default of 10.
- Preserve existing retry, backoff, authentication replay accounting
  and per-message checkpointing behaviour.
- Add optional `--stats` reporting for locally accounted quota,
  limiter waiting time, retries, rate-limit results, backup progress
  and throughput.

### Compatibility

- No backup database schema changes or migration requirements.
- Existing quota and batch defaults remain unchanged.
- macOS ARM64 remains the supported release platform.
- Existing restore reconciliation limitations remain applicable.

### Validation

All 88 offline regression tests passed during development.

Live validation completed successfully:

- Six independent 317-message backups across different quota
  and batch settings.
- Matching message IDs and SHA-256 hashes across all six backups,
  with no missing or duplicate files or database UID discrepancies.
- Successful recovery from 44 rate-limited results in the
  batch-40 benchmark.
- Maximum configured quota of 6000 tested without observed throttling.
- Sustained backup of 2776 messages at 4800 quota units/minute
  and batch size 10, achieving 4785 messages/hour.
- Incremental refresh of all 2776 messages without new downloads.
- Zero retries or observed rate-limit results in both sustained
  and incremental runs.

A total of 4678 message downloads and 2776 label refreshes
were completed during live testing.

The default quota remains 2400 and the default backup batch
size remains 10.

The standalone macOS ARM64 build passed executable architecture,
local code signature, version consistency and command-line help
verification. All 88 offline regression tests passed after the
version bump. The uncompressed application occupies approximately
40 MB.

Fresh installation and upgrade from the published cx.1 release
passed using the local archive installer. SHA-256 verification
confirmed preservation of test user files. Installer rollback
directory cleanup also passed.

The application is ad hoc signed, not Apple-notarised.

## 1.97+cx.1 (2026-12-13)

First independent clementx2006 build based on GAM-team GYB 1.97.
The quota and integrity changes below were merged at
[`7b138b9`](https://github.com/clementx2006/got-your-back/commit/7b138b9b565133a70a7c66bc685f88e1549bad63).

### Gmail quota and retries

- Pace dispatches against a rolling **2,400 units per minute** budget per
  process. Account for each request in a batch, retries and authentication
  replays. Charge 60 units for raw or full message reads and 20 for minimal
  or metadata reads.
- Respect quota cooldowns and retry eligible failed reads with bounded
  backoff. Keep successful items when other parts of a batch fail. Separate
  read retries from write recovery to avoid blindly repeating imports.

### Backup integrity

- Deduplicate message IDs, verify response IDs and validate payloads before
  saving. Write to a temporary file beside the destination, flush and sync it,
  then replace the destination atomically. Commit each successful message.
- Repair missing or empty message files while preserving the existing
  database identity and restore checkpoints. Count successful saves in
  backup progress.
- Refresh labels only after a successful read for the right message.
  A successful response without labels clears that message's labels.
  A failed refresh preserves the previous labels.

### Fork packaging and updates

- Use `1.97+cx.1` for the application and reserve `v1.97+cx.1` for the GitHub
  release. Preserve numeric Windows file and product versions.
- Check the fork's releases using PEP 440 ordering. Filter out upstream and
  unrelated tags. Keep `--short-version` offline for build and archive checks.

### Validation

Previous validation of the merged work included 54 passing regression tests
and a standalone macOS ARM64 executable. The following live backup checks
were reported successful before release preparation.

| Check | Result |
| --- | --- |
| Initial backup | 97 messages |
| Sustained backup | 3,020 messages |
| Incremental backup and label refresh | Passed |
| Interruption and recovery | Passed |
| Additional production backup | 5,370 messages |
| Full 2026 catch-up | Completed |

All 65 offline regression tests passed during release preparation, including
11 new version and update checks. The local macOS ARM64 build passed
`--help`, `--short-version` and ad hoc signature verification. The live
backups were not repeated. See the [build instructions](README.md#local-macos-arm64-build)
for the tested dependencies and verification steps.

### Restore reconciliation

Gmail can accept an import before the client loses the response or exits
without recording the local checkpoint. GYB records confirmed imports,
including successful siblings in a partial batch. An unconfirmed item may
still be present in the destination. There is no automatic reconciliation
between the resume database and the target mailbox.

**Check the destination before resuming an interrupted or ambiguous restore.**
Keep the resume database and compare affected messages with the originals.
A retry can create duplicates. `--noresume` discards recorded progress and
starts over. Offline tests cover selected failure paths. Live restores,
Windows and Linux builds, and Apple notarisation remain unverified.
