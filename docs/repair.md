# Repairing a GYB backup

Stop other GYB jobs and keep the backup on a local filesystem. Review,
preview and repair work offline without Gmail credentials. They use the
copies already downloaded by an online check. Recovery steps that use
`backup --verify-online` need a Gmail connection and credentials.

## Find and review a message

```sh
gyb --action integrity-report --local-folder "/path/to/backup"
gyb --action repair-review --local-folder "/path/to/backup"
gyb --action repair-review --local-folder "/path/to/backup" --repair-message 18af01
```

`integrity-report` shows the last recorded scores, counts, percentages,
paths and repair evidence. Messages without evidence count as 0.
`repair-review` counts pending Gmail IDs and conflicts and lists up to
50 IDs. Neither overview reads the message files.

Use a Gmail ID from the overview to check the original EML and the staged
copy in `pending-repairs/`. Review shows their paths, sizes and SHA-256
hashes, whether the recorded Gmail evidence or original has changed,
and why GYB would accept or refuse the repair.

Review compares Subject, From, To, Date and Message-ID. It names up to
10 other changed headers and reports changes to MIME parts and their
order. It shows short excerpts around the first difference in each
decoded plain-text part, plus attachment names, sizes and hashes.
It omits HTML and attachment contents. A difference outside these fields
can still change the file hash.

MIME review helps you decide whether to approve a repair. It never
determines eligibility. GYB reads headers independently from the first
256 KiB of each file, parses messages up to 40 MiB each and displays up
to 20 parts, differences first. Malformed headers, nested messages and
limits on lines, headers, boundaries, parts or nesting can make a
comparison incomplete. The warning identifies the affected file.
File verification still covers the entire message.

## Preview and approve

Choose one or more Gmail IDs, or use `--repair-all` to select all eligible
staged repairs in this backup. The two selection methods cannot be mixed.
Preview first by adding `--dry-run`.

```sh
gyb --action repair-local --local-folder "/path/to/backup" --repair-message 18af01 --dry-run
gyb --action repair-local --local-folder "/path/to/backup" --repair-all --dry-run
```

Preview checks the proposal, both files and directory access without
writing anything. It cannot guarantee that disk space, permissions or
locks will allow installation. A preview grants no approval.

To apply your selection, run **one** of these commands.

```sh
gyb --action repair-local --local-folder "/path/to/backup" --repair-message 18af01 --repair-message 18af02
gyb --action repair-local --local-folder "/path/to/backup" --repair-all
```

GYB rechecks each proposal under a database write lock. It refuses unsafe
paths, changed originals or evidence, and missing or altered staged files.
It saves a unique original in `quarantine/`, verifies both temporary copies,
atomically replaces the EML and checks the installed file before recording
score 3. Each repair commits separately. GYB removes the staged file only
after commit. If removal fails, it reports the leftover path and continues.

## Conflicts and failed repairs

- **Conflict.** A new download disagrees with a historical Gmail hash or
  there are competing proposals for one ID. Bulk repair skips the ID.
  Keep all available copies for manual review. Automatic recovery of a
  missing or empty file may already have installed a new copy. The prior
  hash remains in the conflict report even if there is no staged file.
- **Changed original.** GYB refuses any change since staging, even if the
  current file matches Gmail. For an ordinary pending repair, use
  `integrity-report` to locate both files. Save a copy of the changed
  original and move the staged file to a safe location outside the backup.
  Leave the original in place. Rerun `backup --verify-online` with that
  message in scope and review any new proposal. If Gmail is unavailable,
  preserve both copies.
- **Failure before replacement.** Fix the reported problem and preview
  again. If GYB already made a quarantine copy, the error gives its path.
  A retry saves a separate copy.
- **Replacement without a recorded repair, or interruption.** Check
  the installed file and keep the quarantine and staged copies. Run
  `backup --verify-online` with the message in scope. It can verify the
  installed file and clear a matching pending entry without deleting
  either copy. Offline repair cannot finish the database update.
- **Database busy or awaiting recovery.** Stop all backup jobs. If GYB
  cannot acquire the write lock, it stops the batch and reports how
  many IDs remain. Review and preview stop if SQLite needs to recover
  a rollback journal or a write-ahead log is nonempty. Preserve the
  database and its journal, WAL and shared-memory files together.
  Never delete these files to force a review. On a writable local backup,
  `gyb --action verify-local --local-folder "/path/to/backup"` lets SQLite
  recover and updates verification scores. Retry the preview afterward.

## Summary and exit status

Bulk runs and previews count distinct Gmail IDs considered, eligible
repairs, completed repairs, refusals or failures, and skipped conflicts.
Unstaged failures are outside the batch. Eligible counts include later
installation failures. Previews complete zero replacements. A failure
on one message leaves other messages eligible for processing.

| Code | Meaning |
| --- | --- |
| 0 | Review succeeded or no repair was refused or failed. Reviewing a refused proposal, an empty batch and skipped bulk conflicts all return 0. |
| 1 | Missing requested ID, database error, refusal or failure. Includes preview refusals and explicitly selected conflicts. |
| 2 | Invalid arguments, including mixed selection options. |
| 4 | Interrupted with Ctrl-C. Bulk repair and preview print a partial summary. Check the message in progress before retrying. |

The backup stays at schema version 6. GYB uses `message_integrity` and
adds `pending_repairs` only when needed. Older clients may ignore these
tables and leave stale evidence or repair records. Use cx.5 or later for writes
while repairs are pending.
