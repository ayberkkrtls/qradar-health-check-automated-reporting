# QRadar Health Check & Automated Reporting

A local, read-only health monitoring and reporting application for IBM QRadar SIEM. Built for SIEM consultants and SOC teams that need a repeatable way to review deployment health, investigate data gaps, and produce shareable operational reports.

**Version 1.7.0 · Python 3.11+ · Windows / Linux · Turkish desktop UI and reports**

![Desktop dashboard with synthetic demo data](docs/screenshots/dashboard.png)

*Screenshots use synthetic demonstration data and a constructed sample history, not actual customer or lab telemetry.*

## Features

| Area | Checks |
| --- | --- |
| Log source health | Inventory, enabled state, collection status, last-event silence and per-source thresholds |
| Event activity | Average EPS over 1-hour and 24-hour windows, total event volume and top log sources |
| Offenses | Open offenses and high-magnitude offenses |
| Infrastructure | CPU and memory utilization, /store and /opt measurements, high-availability topology |
| Capacity | Deployment EPS/FPM license pool and allocation |
| Reporting | Local HTML and JSON, optional PDF, prioritized findings and recommended verification steps |
| History | Previous reports and timestamp-based trend graphs, isolated by environment and collection mode |

Missing or incomplete observations are explicitly marked. They are not silently treated as zero or healthy. Health checks depend on the permissions, API version, and Health Metrics data of the target deployment.

## Architecture

```mermaid
flowchart LR
    A[Desktop UI / CLI] --> B[Validated local TOML configuration]
    B --> C[QRadar REST API and Ariel]
    C --> D[Health checks and coverage evaluation]
    D --> E[HTML / JSON / optional PDF]
    E --> F[Local report history and trends]
```

The desktop application uses Tkinter and runs on the operator's workstation, outside the QRadar appliance. It does not install agents, change system configuration, close offenses, send email, or perform automated remediation. Authorized Ariel searches use the API's search lifecycle to retrieve telemetry.

## Quick start

Clone the repository:

```bash
git clone https://github.com/ayberkkrtls/qradar-health-check-automated-reporting.git
cd qradar-health-check-automated-reporting
```

### Windows (PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m qradar_health gui
```

To launch without a console window, use `pythonw.exe` from the virtual environment with `QRadar-Health-Check.pyw`. The local shortcut is not included because Python installation paths vary between computers.

### Linux

Python 3.11+ and Tkinter are required for the desktop GUI (for example, `python3-tk` on Debian/Ubuntu). CLI reporting does not require a graphical display.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
.venv/bin/python -m qradar_health gui
```

## Try the offline demo

No QRadar instance, token or network connection is required.

```bash
python -m qradar_health demo --out reports/demo
```

Open `reports/demo/report.html` in your browser, or use **Rapor Oluştur → Demo raporu oluştur** in the desktop application. The demo contains fixed, synthetic fixtures and is never mixed with live report history.

## Connect an authorized QRadar deployment

1. Copy `config/lab.example.toml` to `config/lab.toml`.
2. Set your HTTPS console URL, environment label, supported API version, local CA bundle (if required), and output directory.
3. Use a least-privilege Authorized Service token with the relevant read-only visibility. Enable optional collection modules only after validating that deployment's supported API and metrics.
4. Open the GUI, select the configuration file, enter the token in the masked field, and select **Canlı rapor oluştur**.

Alternatively, provide the token using the locally configured environment variable (default: `QRADAR_SEC_TOKEN`) through your approved secret-management process, then run:

```bash
python -m qradar_health check-config --config config/lab.toml
python -m qradar_health run --config config/lab.toml --live --inventory-only
python -m qradar_health run --config config/lab.toml --live
```

The sample endpoint is intentionally invalid. The GUI makes no connection until a live run is explicitly requested. TLS certificate validation is enabled; an optional compatibility profile for authorized labs requires a local CA and independently verified peer certificate fingerprint. Do not put a real token in the TOML file, command arguments, or Git history.

## Reports and trend analysis

Live reports are saved in timestamped directories under the configured local report root. The application supports:

- Review of the latest report and its health/coverage findings.
- Selection of an older report, direct opening of available HTML/PDF files, and history filtering.
- Comparison of recorded EPS, offense counts, source health, CPU, memory, and disk observations within the same configured environment and report mode.
- Inspection of individual observations on the trend chart. Missing measurements remain gaps.

![Trend analysis with synthetic historical observations](docs/screenshots/trends.png)

Optional native PDF generation:

```bash
python -m pip install ".[pdf]"
python -m qradar_health demo --out reports/demo --pdf
```

A compatible locally installed font is required. HTML and JSON generation remain available without ReportLab.

## Testing and project structure

```bash
python -m unittest discover -s tests -v
```

The test suite covers health decisions, mock HTTP responses, API pagination and timeouts, safe report publication, TLS configuration, demo/live separation, history, and desktop behavior. GUI tests require a graphical display; PDF tests require the optional PDF dependencies. Live integration was exercised against an authorized QRadar lab using API 29.0; compatibility with other deployments must be verified.

```text
qradar_health/     collection, validation, checks, reports, GUI and trends
config/            safe example configuration
fixtures/          synthetic fixtures
tests/             automated tests
docs/              scheduling guidance and synthetic screenshots
QRadar-Health-Check.pyw  Windows GUI launcher
```

For daily unattended runs, see [Scheduling](docs/scheduling.md). No scheduler is installed automatically.

## Security and limitations

- This is an independently developed monitoring utility, not an official IBM product.
- Use only with deployments you are authorized to monitor. See [Security considerations](SECURITY.md).
- Real configuration, certificates, credentials, reports, and customer identifiers must remain local.
- The current version accepts individual environment configuration files and isolates their output; a persistent multi-customer registry, built-in scheduler, installer, and SMTP distribution are not implemented.
- EPS is an observed average, not peak throughput or proof of license compliance. Missing Health Metrics and insufficient visibility affect coverage.

