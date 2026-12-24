# Scheduling reports

The application supports unattended CLI execution; the desktop GUI is not required for a scheduled run. It does not create scheduled tasks automatically.

First test the offline demo, configuration validation, inventory-only run, and full live run manually with the same account and working directory as the intended scheduled task.

## Windows Task Scheduler

Example installation: `C:\Tools\qradar-health-check`.

- Trigger: daily, at the required local time.
- Program: `C:\Tools\qradar-health-check\.venv\Scripts\python.exe`.
- Arguments: `-m qradar_health run --config config/lab.toml --live`.
- Start in: `C:\Tools\qradar-health-check`.
- Run with a dedicated, least-privilege account. Configure the scheduler to avoid overlapping instances.

Use the organization's approved secret-management process to supply the configured SEC token environment variable to the task process. Do not insert credentials in the task arguments or exported task XML.

## Linux cron

Example installation: `/opt/qradar-health-check`.

```cron
CRON_TZ=Europe/Istanbul
0 9 * * * cd /opt/qradar-health-check && .venv/bin/python -m qradar_health run --config config/lab.toml --live
```

Check whether the installed cron supports `CRON_TZ` and adapt the schedule to the server's time zone if necessary. Supply secrets to the process through an approved secure wrapper; do not include the token in the crontab.

## Result handling

- Exit code 0: complete report.
- Exit code 2: report generated with partial coverage; review the missing sections.
- Exit code 1: configuration, publication, or collection failure / unavailable data.

Each environment requires a distinct output root. Reports are published locally and the application uses a lock to prevent overlapping writes. Do not remove a lock unless you have verified there is no active process.

For scheduled PDF output, install the optional `pdf` extra and verify an offline PDF demo before using `--pdf` or the local `[report].pdf_enabled` setting.
