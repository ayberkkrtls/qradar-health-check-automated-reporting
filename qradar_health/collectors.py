"""Normalize demo/live collections into an identical report model."""
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import json

from .checks import assess_source, DECISIONS, LEVELS, total_events, source_totals, host_health, disk_health, disk_capacity_observations, ha_health, license_capacity
from .config import Config

NOT_REQUESTED = "Bu çalıştırmada istenmedi"
DEMO_TIME = datetime.fromisoformat("2026-12-21T09:00:00+03:00")
SECTIONS = {
    "inventory": "Log kaynağı envanteri", "offenses": "Açık offense",
    "events_1h": "1 saatlik olay hacmi", "events_24h": "24 saatlik olay hacmi",
    "top_sources": "24 saatlik kaynak dağılımı",
    "host_health": "QRadar CPU ve RAM (15 dakika)",
    "disk_health": "QRadar disk bölümleri (2 saat)",
    "disk_capacity": "Seyrek disk kapasitesi (24 saatlik arama)",
    "ha_hosts": "HA managed host envanteri",
    "ha_servers": "HA server envanteri",
    "ha_health": "HA ilişkisi ve rol durumu",
    "license_pool": "Lisans havuzu (EPS/FPM)",
}


@dataclass
class Section:
    value: object = None
    state: str = "unavailable"
    reason: str = "Veri alınamadı."
    seen: int | None = None

    @classmethod
    def complete(cls, value, seen=None):
        return cls(value, "complete", "", seen)

    @classmethod
    def skipped(cls):
        return cls(None, "skipped", NOT_REQUESTED)


def demo_sections():
    path = Path(__file__).resolve().parent.parent / "fixtures" / "demo.json"
    if not path.is_file():
        # Installed wheel bundles the identical fixture as a data file.
        from importlib.resources import files
        path = files("qradar_health").joinpath("demo.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    return {
        "inventory": Section.complete(data["log_sources"], len(data["log_sources"])),
        "offenses": Section.complete(data["offenses"], len(data["offenses"])),
        **{key: Section.complete(data[key]["events"]) for key in ("events_1h", "events_24h", "top_sources")},
        "host_health": Section.complete(data["host_health"]["events"]),
        "disk_health": Section.complete(data["disk_health"]["events"]),
        "ha_hosts": Section.complete(data["ha_hosts"], len(data["ha_hosts"])),
        "ha_servers": Section.complete(data["ha_servers"], len(data["ha_servers"])),
        "ha_health": Section.skipped(),
        "license_pool": Section.complete(data["license_pool"]),
    }


def _id_records(section):
    if not isinstance(section.value, list):
        return None
    records = {}
    damaged = False
    for row in section.value:
        if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
            damaged = True
            continue
        if row["id"] in records:
            damaged = True
        else:
            records[row["id"]] = row
    if damaged:
        section.state = "partial" if records else "unavailable"
        section.reason = "Geçersiz veya yinelenen kayıt."
    section.seen = len(records)
    return list(records.values())


def build_model(sections, config, now, mode, inventory_only=False):
    # Older callers may provide only the V1 sections.
    sections.setdefault("host_health", Section.skipped())
    sections.setdefault("disk_health", Section.skipped())
    sections.setdefault("disk_capacity", Section.skipped())
    for key in ("ha_hosts", "ha_servers", "ha_health"):
        sections.setdefault(key, Section.skipped())
    sections.setdefault("license_pool", Section.skipped())
    inventory = _id_records(sections["inventory"])
    sources = [assess_source(row, config, now) for row in inventory] if inventory is not None else None
    if sources is not None:
        summary = dict(total=len(sources), enabled=sum(s["enabled"] is True for s in sources),
                       enabled_unknown=sum(s["enabled"] is None for s in sources),
                       **{key: sum(s["decision"] == value for s in sources)
                          for key, value in zip(("normal", "warning", "critical", "unknown", "disabled"), DECISIONS)})
        health = max((s["decision"] for s in sources if s["decision"] in LEVELS),
                     key=LEVELS.index, default="Bilinmiyor")
        if health == "Normal" and sections["inventory"].state != "complete":
            health = "Bilinmiyor"
    else:
        summary, health = None, "Bilinmiyor"

    offense_records = _id_records(sections["offenses"])
    offenses = None
    if offense_records is not None:
        offenses = []
        for row in offense_records:
            if row.get("status") == "OPEN":
                m = row.get("magnitude")
                m = m if type(m) is int and 0 <= m <= 10 else None
                offenses.append(dict(id=row["id"], magnitude=m))
                if m is None:
                    sections["offenses"].state = "partial"
                    sections["offenses"].reason = "Bazı açık offense magnitude değerleri bilinmiyor."
            elif row.get("status") not in ("CLOSED", "HIDDEN"):
                sections["offenses"].state = "partial"
                sections["offenses"].reason = "Bazı offense durumları bilinmiyor."
        offenses.sort(key=lambda x: (-(x["magnitude"] if x["magnitude"] is not None else -1), x["id"]))

    def measured(key, parser):
        section = sections[key]
        if section.state != "complete":
            return None
        value = parser(section.value)
        if value is None:
            section.state, section.reason = "unavailable", "Boş, null veya geçersiz Ariel sonucu."
        return value

    one = measured("events_1h", total_events)
    day = measured("events_24h", total_events)
    top = measured("top_sources", lambda rows: source_totals(rows, {s["id"]: s["name"] for s in sources or []}))
    eps_day = day / 86400 if day is not None else None
    findings = [dict(level=s["decision"], id=s["id"], name=s["name"], action=s["action"])
                for s in sources or [] if s["decision"] in ("Kritik", "Uyarı", "Bilinmiyor")]
    findings.sort(key=lambda x: (-LEVELS.index(x["level"]), x["id"]))
    hardware_section = sections["host_health"]
    hardware = None
    if hardware_section.state == "complete":
        raw_count = len(hardware_section.value) if isinstance(hardware_section.value, list) else 0
        hardware, complete = host_health(hardware_section.value, config, now)
        valid = sum(row["avg_percent"] is not None for row in hardware)
        hardware_section.seen = valid
        if not complete:
            hardware_section.state = "partial" if valid else "unavailable"
            hardware_section.reason = (
                "Son 15 dakika Ariel CPU/RAM sorgusu boş sonuç döndürdü."
                if raw_count == 0 else
                f"Ariel {raw_count} grup döndürdü; {valid} geçerli CPU/RAM ölçümü bulundu. Eksik veya geçersiz grupları doğrula."
            )
        # Do not keep an unvalidated raw response in a usable partial section.
        hardware_section.value = hardware if valid else None
        if not hardware:
            hardware = None
    if hardware_section.state != "skipped":
        decisions = [row["decision"] for row in hardware or []]
        if hardware_section.state != "complete":
            decisions.append("Bilinmiyor")
        health = max([health, *decisions], key=LEVELS.index)
    findings.extend(dict(level=row["decision"], id=None, name=f'{row["name"]} · {row["label"]}',
                         action=row["action"])
                    for row in hardware or [] if row["decision"] != "Normal")
    disk_section = sections["disk_health"]
    capacity_section = sections["disk_capacity"]
    capacity_observations = {}
    if capacity_section.state == "complete":
        capacity_observations, valid_capacity = disk_capacity_observations(capacity_section.value, now)
        capacity_section.seen = len(capacity_observations)
        capacity_section.value = capacity_observations or None
        if not valid_capacity:
            capacity_section.state = "partial" if capacity_observations else "unavailable"
            capacity_section.reason = "24 saatlik kapasite aramasında eksik, geçersiz veya değişken ölçüm."
    disks = None
    if disk_section.state != "skipped":
        hosts = {row["name"] for row in hardware or []}
        collected = disk_section.state == "complete"
        disks, complete = disk_health(disk_section.value if collected else [], config, hosts, capacity_observations)
        valid = sum(any(row[k] is not None for k in ("avg_percent", "used_avg_bytes", "total_bytes")) for row in disks)
        if collected:
            disk_section.seen = valid
            if not complete:
                disk_section.state = "partial" if valid else "unavailable"
                disk_section.reason = "Bazı beklenen /store veya /opt ölçümleri eksik ya da geçersiz."
            disk_section.value = disks if valid else None
        decisions = [row["decision"] for row in disks]
        if disk_section.state != "complete":
            decisions.append("Bilinmiyor")
        health = max([health, *decisions], key=LEVELS.index)
        findings.extend(dict(level=row["decision"], id=None,
                             name=f'{row["name"]} · {row["partition"]}', action=row["action"])
                        for row in disks if row["decision"] != "Normal")
        if not disks:
            disks = None
    ha = None
    hosts, servers = sections["ha_hosts"], sections["ha_servers"]
    if hosts.state != "skipped" or servers.state != "skipped":
        ha, complete = ha_health(hosts.value, servers.value, hosts.state == servers.state == "complete")
        sections["ha_health"] = (Section.complete(ha, len(ha)) if complete else
                                 Section(ha or None, "partial" if ha else "unavailable",
                                         "HA ilişkisi, server durumu veya liste tamlığı doğrulanamadı.", len(ha)))
        decisions = [r["decision"] for r in ha if r["decision"] in LEVELS]
        if not complete:
            decisions.append("Bilinmiyor")
        health = max([health, *decisions], key=LEVELS.index)
        findings.extend(dict(level=r["decision"], id=r["id"], name=r["name"], action=r["action"])
                        for r in ha if r["decision"] in ("Kritik", "Uyarı", "Bilinmiyor"))
        ha = ha or None
    license_pool = None
    license_section = sections["license_pool"]
    if license_section.state != "skipped":
        license_pool, complete = license_capacity(license_section.value, eps_day, config.license_compare_ariel)
        pools = license_pool["pools"]
        valid = sum(any(r[k] is not None for k in ("total", "allocated", "overallocated")) for r in pools)
        if license_section.state == "complete":
            license_section.seen = valid
            if not complete:
                license_section.state = "partial" if valid else "unavailable"
                license_section.reason = "Lisans havuzu alanları eksik, geçersiz veya çelişkili."
            license_section.value = license_pool if valid else None
        decisions = [r["decision"] for r in pools if r["decision"] in LEVELS]
        if license_section.state != "complete":
            decisions.append("Bilinmiyor")
        health = max([health, *decisions], key=LEVELS.index)
        findings.extend(dict(level=r["decision"], id=None, name=f'{r["name"]} lisans havuzu', action=r["action"])
                        for r in pools if r["decision"] in ("Kritik", "Uyarı", "Bilinmiyor"))
    findings.sort(key=lambda x: -LEVELS.index(x["level"]))
    coverage = {key: dict(state=sec.state, reason=sec.reason, seen=sec.seen)
                for key, sec in sections.items() if key != "disk_capacity" or sec.state != "skipped"}
    errors = [dict(section=key, reason=sec.reason) for key, sec in sections.items()
              if sec.state in ("partial", "unavailable")]
    requested = [s for s in sections.values() if s.state != "skipped"]
    usable = any(s.state == "complete" or (s.state == "partial" and s.value)
                 for s in requested)
    status = "complete" if all(s.state == "complete" for s in requested) else "partial" if usable else "unavailable"
    model = dict(
        schema_version="1.4", mode=mode, generated_at=now.isoformat(),
        scope=dict(instance=config.label, api_version=config.api_version if mode == "live" else None,
                   collection="inventory-only" if inventory_only else "full", visibility="Token yetki kapsamı" if mode == "live" else "Sentetik veri",
                   health=health, tls_profile=("X.509 uyumluluk modu + SHA-256 sabitleme" if config.tls_legacy_x509 else "Standart TLS") if mode == "live" else None),
        coverage=dict(status=status, sections=coverage),
        metrics=dict(sources=summary, events_1h=one, events_24h=day,
                     eps_1h=one / 3600 if one is not None else None, eps_24h=eps_day,
                     reference_eps=config.reference_eps or None,
                     reference_ratio=eps_day / config.reference_eps if eps_day is not None and config.reference_eps > 0 else None,
                     open_offenses=len(offenses) if offenses is not None else None,
                     high_magnitude_offenses=[o for o in offenses if o["magnitude"] is not None and o["magnitude"] >= 8] if offenses is not None else None,
                     top_sources=top, host_health=hardware, host_health_window_minutes=15,
                     disk_health=disks, disk_health_window_minutes=120, ha_health=ha, license_pool=license_pool),
        findings=findings, errors=errors, sources=sources, offenses=offenses)
    return model


def collect_live(client, config, inventory_only=False):
    from .client import INVENTORY, OFFENSES, DEPLOYMENT_HOSTS, SERVERS, QUERIES, HEALTH_QUERY, DISK_QUERY, DISK_CAPACITY_QUERY, APIError
    sections = {key: Section.skipped() for key in SECTIONS}
    sections["inventory"] = client.paginate(INVENTORY)
    if inventory_only:
        return sections
    if config.offenses_enabled:
        sections["offenses"] = client.paginate(OFFENSES)
    if config.ha_enabled:
        sections["ha_hosts"] = client.paginate(DEPLOYMENT_HOSTS)
        sections["ha_servers"] = client.paginate(SERVERS)
    if config.license_enabled:
        sections["license_pool"] = client.license_pool()
    if config.ariel_enabled:
        stopped = False
        queries = dict(QUERIES)
        if config.health_metrics_enabled:
            queries["host_health"] = HEALTH_QUERY
        if config.disk_metrics_enabled:
            queries["disk_health"] = DISK_QUERY
        for key, query in queries.items():
            if stopped:
                sections[key] = Section(reason="Önceki Ariel araması belirsiz sonuçlandı; yeni sorgu başlatılmadı.")
                continue
            try:
                sections[key] = Section.complete(client.ariel(query))
            except APIError as exc:
                sections[key] = Section(reason=exc.message)
                stopped = exc.stop_searches or client.auth_failed
        # The large-window query is conditional: only for a visible mount with
        # usage data but no recent capacity group. Never run after an uncertain search.
        if not stopped and sections["disk_health"].state == "complete":
            disks, _ = disk_health(sections["disk_health"].value, config)
            if any(r["total_bytes"] is None and r["total_samples"] is None
                   and (r["avg_percent"] is not None or r["used_avg_bytes"] is not None) for r in disks):
                try:
                    sections["disk_capacity"] = Section.complete(client.ariel(DISK_CAPACITY_QUERY))
                except APIError as exc:
                    sections["disk_capacity"] = Section(reason=exc.message)
    return sections


def demo_model():
    return build_model(demo_sections(), Config(label="QRadar Demo", health_metrics_enabled=True, disk_metrics_enabled=True, ha_enabled=True,
                                               license_enabled=True, license_compare_ariel=True), DEMO_TIME, "demo")
