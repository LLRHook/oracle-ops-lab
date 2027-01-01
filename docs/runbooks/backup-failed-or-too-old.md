# Runbook: backup failed / backup too old

**Alerts:** `BackupTooOld` (no successful level 0/1 in 26 h), `ArchivelogBackupTooOld` (>3 h),
`BackupFailed` (last run of a level failed), `BackupMetricMissing` (all success timestamps missing),
`ArchivelogMetricMissing` or `DataBackupMetricMissing` (one family missing)

**Severity:** critical / warning

## Read the signal first

A failed run, a stopped timer and a missing success timestamp call for different checks.
Keep the job, instance and SID together. Two hosts can both call a database FREE.

- `BackupFailed` reports the last result for one level. Check the run log and the timer.
- `BackupTooOld` compares the freshest visible level 0 or 1 with the 26 h limit.
  `ArchivelogBackupTooOld` compares the archived redo timestamp with 3 h. Both require
  ten more minutes above the limit. A timestamp must still be visible for this check.
- With the other family still reporting, `ArchivelogMetricMissing` warns after 3 h
  of missing archive timestamps. `DataBackupMetricMissing` warns after 26 h with
  neither level 0 nor level 1 visible. Time starts at the first evaluation that sees
  the gap. Check the exporter, its textfile and the logs for that same target.
- `BackupMetricMissing` covers 30 minutes with no success timestamps anywhere.
  If one target loses **both** families and another still reports, check the scrape
  targets directly. This single-node lab has no inventory of expected SID series.

A returning series clears a missing-metric warning. Check its value, last run and log
before claiming a new backup. Only an independent restore drill tests recoverability.
[Practice this handoff offline](../backup-replay.html) with two fictional hosts.

## Diagnose

```bash
systemctl list-timers 'oracle-rman-backup@*'               # next/last run per level
systemctl status oracle-rman-backup@level1.service          # last result
journalctl -u 'oracle-rman-backup@*' --since '-2 days' -o cat
ls -lt /var/log/oracle-rman | head                           # one log per run
grep -E '^(RMAN|ORA)-' /var/log/oracle-rman/rman-level1-*.log | tail
cat /var/lib/node_exporter/textfile_collector/oracle_rman_backup.prom
curl -s localhost:9100/metrics | grep oracle_rman_backup
```

Common causes and their signatures:

| Signature in the log | Cause | Fix |
|---|---|---|
| `ORA-19809 / ORA-19804 limit exceeded for recovery files` | FRA full | see `fra-full.md` |
| `ORA-01034 ORACLE not available` | instance down during the run | fix the instance, re-run |
| `RMAN-06059 expected archived log not found` | archived log deleted by hand | `CROSSCHECK ARCHIVELOG ALL; DELETE EXPIRED ARCHIVELOG ALL;` then re-run |
| `RMAN-03009 ... ORA-27037 unable to obtain file status` | backup piece removed outside RMAN | `CROSSCHECK BACKUP; DELETE EXPIRED BACKUP;` |
| timer `inactive`, no runs | timer disabled/host rebuilt | `make deploy ARGS="--tags backup"` |
| metric missing but logs show success | textfile dir perms / node_exporter restart | check `ls -ld /var/lib/node_exporter/textfile_collector` (root:oinstall 0775) |

## Fix

1. Correct the underlying cause from the table above.
2. Re-run the failed level now, through the unit so the metric is updated the same way:
   ```bash
   make backup LEVEL=level1          # or level0 / archivelog
   ```
3. If the level 0 is older than the recovery window (7 days), run `make backup LEVEL=level0`
   so incremental chains stay short; `RESTORE DATABASE VALIDATE` (`make drill`) proves the
   result is restorable.

## Verify

`oracle_rman_backup_last_status{level="..."} 1` and a fresh
`oracle_rman_backup_last_success_timestamp_seconds`; `LIST BACKUP SUMMARY` in RMAN shows the
new set; alert clears after the `for:` window.

## Notes for a fleet

- Keep the alert threshold just above the schedule: daily level 1 at 01:00 plus jitter means
  26 h is the earliest honest "too old"; the archivelog threshold (3 h) is the real RPO alarm.
- The `.prom` file is rendered from `/var/lib/oracle-rman/*.env`; it is safe to delete the
  `.env` of a level you have retired, the next run re-renders the file.
