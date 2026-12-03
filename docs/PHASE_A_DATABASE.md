# Phase A — Database Foundation

**Version:** builds on 3.8.3  
**Scope:** PostgreSQL + Alembic + backup/restore  
**Out of scope:** global CLI, identity sync, permissions parity, node ops

**Runtime model:** one PostgreSQL `DATABASE_URL` per process, auto-provisioned by
`pgclock.sh install`. PostgreSQL is the only supported database; the app refuses to
start without it. There is no dual-write / dual-runtime path.

---

## Phase 0 — Baseline (required before cutover)

```bash
# Ensure schema exists (creates/stamps Alembic on current DATABASE_URL)
.venv/bin/python -m scripts.alembic_upgrade

# Create production baseline: ZIP backup (pg_dump) + configs + git/version + restore verify
.venv/bin/python -m scripts.phase0_baseline --note "pre-phase-a"
```

Artifacts land in `data/baselines/phase0-<timestamp>/`:

| File | Purpose |
|------|---------|
| `BASELINE.json` | Git commit, version, hashes, restore verification |
| `pgclock-backup-*.zip` | Full archive |
| `config/env` | `.env` snapshot |
| `config/web_admin.json` | Owner credentials (if present) |

Restore verification is a **sandbox dry-run** (live data is not overwritten).

---

## Phase A — PostgreSQL production setup

**Default path:** `bash pgclock.sh install` installs PostgreSQL packages, starts
the service, creates role/database `pgclock`, and writes `DATABASE_URL` into `.env`.

Optional override (managed/remote Postgres):

```bash
export PGCLOCK_DATABASE_URL="postgresql+asyncpg://user:SECRET@host:5432/db"
bash pgclock.sh install
```

Manual provision (if you are not using the installer):

```bash
sudo bash scripts/setup_postgres.sh pgclock pgclock
# prints DATABASE_URL=postgresql+asyncpg://...
.venv/bin/python -m scripts.alembic_upgrade
```

Recommended `.env`:

```env
DATABASE_URL="postgresql+asyncpg://pgclock:SECRET@127.0.0.1:5432/pgclock"
```

---

## Alembic

```bash
.venv/bin/python -m scripts.alembic_upgrade          # upgrade head
.venv/bin/python -m scripts.alembic_upgrade --current
.venv/bin/python -m scripts.alembic_upgrade --downgrade
```

Baseline revision: `0001_baseline` (full schema from `app.db.models` + `uq_wallet_referral_reason`).

`init_db()` on startup:

1. If tables exist but `alembic_version` missing → check the head schema is present → `stamp head`
2. Else → `alembic upgrade head`
3. `create_all` only as emergency fallback (empty DB / `PGCLOCK_ALLOW_CREATE_ALL=1`)

---

## Backup / restore

| Engine | Archive member | Tool |
|--------|----------------|------|
| PostgreSQL | `data/postgres.dump` | `pg_dump -Fc` / `pg_restore` |

The manifest records `db_engine: postgresql` and the exact row count of every table, taken from the
dump's own snapshot. Every archive also carries `secrets/web_secret`, the key the stored PasarGuard
credentials are encrypted with. Restore **refuses** an archive without a PostgreSQL dump.

A restore (`app/services/backup_restore.py`) needs nothing from the admin:

1. It checks free disk space (deleting old safety backups if needed), extracts the archive inside
   `data/`, picks an installed `pg_restore` that can read the dump and copies the restored files
   next to their targets. Nothing live changes yet.
2. It holds bot updates, scheduled jobs and customer web requests (`restore_gate.py`) and takes a
   safety backup.
3. It drops every object the panel role owns and applies the dump in **one transaction**, committing
   only when every table has the row count recorded in the manifest. A backup from an older version
   therefore restores onto a newer schema. A lost lock race is retried.
4. It runs `alembic upgrade head`, adopts the backup's `WEB_SECRET` when the restored credentials
   need it, and swaps the files in by rename.

Any failure after step 3 puts the files and the safety backup back by itself. The journal
`data/backup_restore_journal.json` records every step: a restore cut off by a crash is undone on the
next start, and restored data the service cannot start on (three failed starts) is rolled back too.

---

## Rollback

1. Stop service  
2. Restore the database from a backup ZIP (`pgclock restore <backup_id>` or the panel's backup page)  
3. Start service  

Alembic downgrade: `.venv/bin/python -m scripts.alembic_upgrade --downgrade` (drops baseline schema — destructive).
