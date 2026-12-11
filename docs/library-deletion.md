# Deleting a library

The owner can use **Library settings → Delete library**, at the bottom of the
page. It affects all members, not only the person clicking it. Administrators
do not gain deletion rights over somebody else's private library.

## Keep photos

Choose an active library you own or supply a name for a new private library.
A destination is required. Catalog transfer preserves asset/resource IDs,
absolute original paths, complete multipart resources, metadata, albums,
tags, source registrations, provenance and existing Trash deadlines.
Original files are not moved/copied/deleted. Tags with the same name use the
destination tag while preserving photo associations; same-named albums remain
separate albums. Overlapping device ledger keys are refused rather than merged.

Destination members gain access. Old library/album integration credentials are
revoked, and existing device configurations are not redirected. Account
credentials remain account credentials: source-only contributors lose access
unless they also belong to the destination.

The library appears **Transferring** until the atomic catalog transaction
completes, then disappears from navigation. A crash rolls back an incomplete
transaction; the persistent operation retries. An incoming-transfer destination
cannot itself be deleted, and uploads/asset mutations into it are temporarily
paused, until that transfer finishes. A large transaction may
hit the database timeout and require operator review; this is not an unbounded
filesystem copy or a promise of instantaneous transfer.

## Delete photos

The library appears **Deleting**. New uploads/changes and indexing are disabled;
account browsing, Trash previews, operation status and owner recovery remain
available. Photo moves use the existing same-filesystem journal/checksum/no-
overwrite protections. Original source folders, unrelated files and sidecars
that were not indexed resources are never recursively deleted.

- **Managed:** automatically permanently deleted at 30 days from each photo's
  Trash timestamp. Previously trashed photos keep their existing deadline.
- **Indexed:** moved into their source's `.photos-trash`, but never automatically
  permanently deleted. The owner must explicitly use **Trash → Empty indexed
  Trash permanently**. The request snapshots the currently trashed indexed
  assets, not photos trashed later.

The library stays **Deleting** until all retained assets have been purged.
Removal hides it and drops memberships but retains minimal catalog/tombstone/
operation records for recovery history. It is not a database-row eraser.
Completed removal retires its source registrations: historical catalog paths
remain, but are no longer scanned, health-probed, copied as active source trees
in new snapshots, or reserved against new registrations. No source folders are
deleted. Source-root relocation/detachment for an active library remains
separate future work.

## Cancel deletion and restore

While deletion is pending, the owner can cancel from Library settings or Trash.
Only surviving photos selected by that library-deletion operation are restored.
Previously trashed photos stay in Trash. Nothing overwrites a restore collision.
Failed moves retain the library's deletion state and report errors for safe retry.

Permanent deletion is irreversible once it starts on an asset. A partially
purged multipart asset is not presented as restorable. Cancellation does not
recreate expired originals or stop completion of already-started unlink intents.
Pending indexed empty requests that have not started are withdrawn.

Indexing/inference remain paused after cancellation for explicit review/resume;
revoked integrations must be configured again. The owner can create another
library if the last accessible library has been removed.

## Automatic retention and recovery

The server starts a single bounded lifecycle/managed-Trash worker. It checks
every five seconds, including startup catch-up. Each tick processes at most
eight library operations (one Trash/Restore asset each), two expired managed
assets, and two explicitly requested indexed purges. CPU/I/O still depend on
individual file size and resource-set size. Mutation/processing coordination
prevents competing uploads, moves, preview generation and restores; read-only
health/browsing remains available while lifecycle work runs.

Resource sets are checksum-verified before unlink; paths must be canonical and
under the approved storage/Trash root. A persistent unlink intent handles a
crash after file removal but before catalog completion. Shared resource paths
are unlinked only after all other nonexpired references are gone. Unexpected
files, changed checksums, symlinks, missing sources and insufficient journal
reserve fail closed. Failed purges back off for five minutes, report in Library
settings/Trash and `/ops`, and do not falsely complete library removal.

This policy applies to **all managed Trash**, not just deleting libraries.
Automatic cleanup does not expire historical renditions of active photos; the
existing explicit offline retention command still handles that policy in
bounded batches. Abandoned uploads are not silently discarded: complete
unfinished uploads/file operations before requesting library deletion.

Snapshots/backups/external copies are never purged by this worker. Snapshots
refuse unfinished permanent-deletion intents rather than capturing an
inconsistent resource set. Lifecycle state and pending operations are included
in full snapshots; restoration still requires empty destinations and matching
schema.

## Deployment review

Before deploying this migration, run `make deploy-preview` from the updated
checkout. It reads the old live schema without migrating and reports managed
Trash with verified resources already 30 days old. These photos become eligible
for automatic cleanup when the updated server starts. Review that count and
independent protection before `make update`; no typed phrase is required.

Migration 6 advances the schema: old-code rollback is refused after migration.
First validate with copied demo libraries. Local fixture/browser tests do not
prove power-loss behavior on the real media filesystem or independent recovery.
