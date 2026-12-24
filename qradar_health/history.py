"""Read locally published reports; trends never mix demo with live or partial metrics."""
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from pathlib import Path
import json


@dataclass(frozen=True)
class ReportRecord:
    folder: Path
    generated_at: datetime
    mode: str
    instance: str
    collection: str
    coverage: str
    model: dict

    @property
    def html(self):
        return self.folder / "report.html"

    @property
    def pdf(self):
        return self.folder / "report.pdf"

    @property
    def has_pdf(self):
        """An old demo PDF must never masquerade as part of a newer report."""
        try:
            if self.pdf.is_symlink() or not self.pdf.is_file():
                return False
            return self.mode == "live" or self.pdf.stat().st_mtime_ns >= (self.folder / "report.json").stat().st_mtime_ns
        except OSError:
            return False


@dataclass(frozen=True)
class History:
    records: tuple[ReportRecord, ...]
    skipped: int = 0


def load_record(folder, expected_mode=None):
    """Accept a locally published JSON report only, never a staging directory."""
    folder = Path(folder)
    try:
        source = folder / "report.json"
        if folder.is_symlink() or source.is_symlink() or source.stat().st_size > 64 * 1024 * 1024:
            return None
        raw = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return None
        mode = raw.get("mode")
        if mode not in ("live", "demo") or (expected_mode and mode != expected_mode):
            return None
        stamp = datetime.fromisoformat(raw["generated_at"])
        if stamp.tzinfo is None or stamp.utcoffset() is None:
            return None
        scope, coverage, metrics = raw["scope"], raw["coverage"], raw["metrics"]
        if not all(isinstance(obj, dict) for obj in (scope, coverage, metrics, coverage.get("sections"))):
            return None
        if not isinstance(scope.get("health", ""), str):
            return None
        for key in ("host_health", "disk_health", "ha_health"):
            if metrics.get(key) is not None and not isinstance(metrics[key], list):
                return None
        instance = scope.get("instance")
        if not isinstance(instance, str) or not instance.strip():
            return None
        status = coverage.get("status")
        if status not in ("complete", "partial", "unavailable"):
            return None
        return ReportRecord(folder.resolve(), stamp, mode, instance, str(scope.get("collection", "full")), status, raw)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None


def read_history(root, expected_mode=None):
    """One report root at a time; inaccessible/malformed reports remain skipped."""
    root = Path(root)
    records, skipped = [], 0
    try:
        if not root.is_dir():
            return History(())
        if (root / "report.json").is_file():
            folders = [root]
        else:
            folders = []
            for p in root.iterdir():
                if p.name.startswith("."):
                    continue
                try:
                    if p.is_dir() and not p.is_symlink():
                        folders.append(p)
                except OSError:
                    skipped += 1
    except OSError:
        return History((), 1)
    for folder in folders:
        record = load_record(folder, expected_mode)
        if record is None:
            skipped += 1
        else:
            records.append(record)
    records.sort(key=lambda r: (r.generated_at, str(r.folder)), reverse=True)
    return History(tuple(records), skipped)


METRICS = {
    "eps_1h": ("events_1h", "eps_1h"),
    "eps_24h": ("events_24h", "eps_24h"),
    "open_offenses": ("offenses", "open_offenses"),
    "critical_sources": ("inventory", "critical"),
    "warning_sources": ("inventory", "warning"),
    "total_sources": ("inventory", "total"),
    "cpu_avg": ("host_health", "avg_percent"),
    "ram_avg": ("host_health", "avg_percent"),
    "store_max": ("disk_health", "max_percent"),
    "opt_max": ("disk_health", "max_percent"),
}


def _number(value):
    if type(value) is int:
        return value if 0 <= value <= 2**63-1 else None
    return value if type(value) is float and isfinite(value) and 0 <= value <= 2**63-1 else None


def metric_value(record, metric, *, complete_only=True, host=None):
    """Unknown, skipped and partial checks produce gaps, never fabricated zero."""
    section, key = METRICS[metric]
    raw = record.model
    entry = raw["coverage"]["sections"].get(section, {})
    allowed = ("complete",) if complete_only else ("complete", "partial")
    if not isinstance(entry, dict) or entry.get("state") not in allowed:
        return None
    if section == "inventory":
        summary = raw["metrics"].get("sources")
        value = summary.get(key) if isinstance(summary, dict) else None
    elif section in ("host_health", "disk_health"):
        rows = raw["metrics"].get(section)
        if not isinstance(rows, list) or not host:
            return None
        field, expected = ("metric", "cpu" if metric == "cpu_avg" else "ram") if section == "host_health" else ("partition", "/store" if metric == "store_max" else "/opt")
        matches = [r for r in rows if isinstance(r, dict) and r.get("name") == host and r.get(field) == expected]
        value = matches[0].get(key) if len(matches) == 1 else None
        number = _number(value)
        return number if number is not None and number <= 100 else None
    else:
        value = raw["metrics"].get(key)
    return _number(value)


def comparable_records(history, selected, limit=20):
    """Use same mode and configured environment label, up to the selected report."""
    if selected is None:
        return ()
    matches = [r for r in history if r.mode == selected.mode and r.instance == selected.instance
               and r.generated_at <= selected.generated_at]
    return tuple(sorted(matches, key=lambda r: r.generated_at)[-max(1, limit):])


def host_names(records):
    names = set()
    for record in records:
        for section in ("host_health", "disk_health"):
            rows = record.model["metrics"].get(section)
            if isinstance(rows, list):
                names.update(r["name"] for r in rows if isinstance(r, dict) and isinstance(r.get("name"), str) and r["name"].strip())
    return tuple(sorted(names, key=str.casefold))


def series(records, metric, *, host=None):
    return tuple((r.generated_at, metric_value(r, metric, host=host)) for r in records)


def change(points):
    """Compare only the last two report positions; missing values prevent a delta."""
    if len(points) < 2 or points[-1][1] is None or points[-2][1] is None:
        return None
    return points[-1][1] - points[-2][1]
