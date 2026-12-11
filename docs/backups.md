# Back up and restore collected data

```sh
audre backup
```

This creates a compressed archive in the current directory, named like
`20261209T124425-audre-backup.tar.gz` using local time. It preserves extracted
records, retained revisions, target metadata and metrics, feed coverage, schemas,
and publication provenance. Collectors can continue running; all exported tables
come from one database snapshot. Do not run schema migrations during a backup.

To choose a filename, supply a relative or absolute path. Its parent directory
must exist. For example, with an existing `/backups` directory:

```sh
audre backup /backups/collected-data.tar.gz
```

Existing files require `--force`. The old archive remains intact until its
replacement is complete. Backup writes compressed chunks directly to a temporary
file beside the destination, so it needs space for the new compressed archive;
replacement also retains the old archive until completion.

Use `--full` when you also need database-held accounts, grants, service secrets,
and run/event/diagnostic history. Archives are private files but are not encrypted.
Neither scope includes configuration, credentials files, browser sessions,
diagnostic evidence files, or the external search index. Preserve those separately
if needed for installation recovery. A backup does not delete source data.

## Restore into an empty destination

Import requires the archive's schema revision to match the installed AUDRE
migrations. An initialized destination must have that same revision and contain
no data beyond migration seed rows. Import does not merge or replace existing
datasets. SQLite, PostgreSQL, and transactional InnoDB MySQL/MariaDB databases
can exchange archives using their configured [database drivers](configuration.md#choose-database-storage).

For a separate SQLite restoration, replace the paths below with new configuration
and data directories and your existing archive:

```sh
audre init --config-dir /path/to/restore-config --data-dir /path/to/restore-data
audre import /path/to/backup.tar.gz --config-dir /path/to/restore-config
audre data list --config-dir /path/to/restore-config
```

For a server database, select its URL in the destination configuration before
importing. The database must already exist; missing AUDRE tables are created
after confirmation. Stop destination collectors, web/MCP servers, and search
workers before import, and keep them stopped until it completes.

Import validates the archive's checksums, value types, uniqueness, and table
relationships before displaying its scope, row counts, and destination. The
confirmation defaults to **No**. For an explicitly approved automated import,
add `--yes --non-interactive`. Validation uses temporary disk space for relational
key indexes, without staging extracted payloads; restoration also needs space
for the destination database and its transaction journals.

Failed data loading rolls back. Schema creation and server sequence allocation
can remain after failure, leaving an empty destination suitable for retry.
Full imports mark unfinished runs/attempts interrupted and external evidence
unavailable, rotate event cursors, and assign a fresh search index identity.

When destination search is enabled, import rebuilds it after the database commits.
If this step fails or is interrupted, the command reports that the data was
imported and exits nonzero with JSON status `search_pending`. Recover with
`audre search sync` using the same destination configuration; do not repeat the
import. See [search recovery](search.md#check-coverage-and-recover).

In the REPL, omit the `audre` prefix. Use `audre help backup` and
`audre help import` for command options.
