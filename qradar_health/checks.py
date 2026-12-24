"""Pure deterministic assessment functions."""
from datetime import datetime, timezone
from math import isfinite, isclose

LEVELS = ("Normal", "Bilinmiyor", "Uyarı", "Kritik")
DECISIONS = ("Normal", "Uyarı", "Kritik", "Bilinmiyor", "Devre dışı")


def ha_health(hosts, servers, lists_complete):
    """Interpret visible HA relationships, not replication or failover readiness."""
    def valid_id(value):
        return type(value) is int and value > 0

    def state(value):
        value = value.strip().upper() if isinstance(value, str) else None
        return value if value in ("ACTIVE", "STANDBY", "FAILED", "OFFLINE", "SYNCHRONIZING", "ONLINE") else None

    def index(rows, key):
        result, valid = {}, isinstance(rows, list)
        for row in rows if valid else []:
            if not isinstance(row, dict) or not valid_id(row.get(key)):
                valid = False
                continue
            if row[key] in result:
                result[row[key]] = None
                valid = False
            else:
                result[row[key]] = row
        return result, valid

    host_index, hosts_valid = index(hosts, "id")
    server_index, servers_valid = index(servers, "server_id")
    reliable = lists_complete and hosts_valid and servers_valid
    complete = reliable and bool(host_index)
    result = []
    for ident, host in sorted(host_index.items()):
        if host is None:
            complete = False
            continue
        name = host.get("hostname")
        name = name if isinstance(name, str) and name.strip() else f"Host {ident}"
        primary, secondary = host.get("primary_server_id"), host.get("secondary_server_id")
        def linked_status(server_id):
            server = server_index.get(server_id) if valid_id(server_id) else None
            if server and server.get("managed_host_id") == ident and type(server.get("managed_host_id")) is int:
                return state(server.get("status"))
            return None
        primary_status, secondary_status = linked_status(primary), linked_status(secondary)
        pair = valid_id(primary) and valid_id(secondary) and primary != secondary
        standalone = valid_id(primary) and "secondary_server_id" in host and secondary is None
        topology = "HA yapılandırılmış" if pair else "HA yapılandırılmamış" if standalone else "Bilinmiyor"
        usable = (reliable and (pair or standalone) and primary_status is not None
                  and (not pair or secondary_status is not None))
        if not usable:
            complete = False
            topology = "Bilinmiyor"
        decision, action = "Bilinmiyor", "HA ilişkisini ve server durumlarını System and License Management ekranında doğrula."
        if any(s in ("FAILED", "OFFLINE") for s in (primary_status, secondary_status)):
            decision, action = "Kritik", "API bir server için FAILED/OFFLINE bildiriyor; yönetim ekranında durumu doğrula."
        elif pair and primary_status == secondary_status and primary_status in ("ACTIVE", "STANDBY"):
            decision, action = "Kritik", "Her iki eş aynı rol durumunu bildiriyor; rol tutarlılığını yönetim ekranında doğrula."
        elif pair and secondary_status == "ACTIVE" and primary_status == "STANDBY":
            decision, action = "Uyarı", "İkincil ACTIVE bildiriyor; beklenen aktif rolü ve HA durumunu doğrula."
        elif "SYNCHRONIZING" in (primary_status, secondary_status):
            decision, action = "Uyarı", "Senkronizasyon durumu bildiriliyor; ilerlemeyi yönetim ekranında izle."
        elif usable and standalone and primary_status == "ACTIVE":
            decision, action = "Uygulanamaz", "İkincil server tanımlı değil; HA kontrolü bu host için uygulanamaz."
        elif usable and pair and (primary_status, secondary_status) == ("ACTIVE", "STANDBY"):
            decision, action = "Normal", "API birincili ACTIVE, ikincili STANDBY bildiriyor; replikasyon ve failover test edilmedi."
        if decision == "Bilinmiyor":
            complete = False
        result.append(dict(id=ident, name=name, topology=topology,
                           primary_server_id=primary if valid_id(primary) else None,
                           secondary_server_id=secondary if valid_id(secondary) else None,
                           primary_status=primary_status, secondary_status=secondary_status,
                           decision=decision, action=action))
    return result, complete


def valid_count(value):
    if type(value) is int:
        return 0 <= value <= 2**63-1
    return type(value) is float and isfinite(value) and 0 <= value <= 2**63-1 and int(value) == value


def license_capacity(raw, eps_day=None, compare_ariel=False):
    """Pool allocation is a configuration measure, not observed EPS/FPM usage."""
    rows, complete = [], isinstance(raw, dict)
    for key in ("eps", "fpm"):
        item = raw.get(key) if isinstance(raw, dict) else None
        item = item if isinstance(item, dict) else {}
        total, allocated = (int(item[k]) if valid_count(item.get(k)) else None for k in ("total", "allocated"))
        flag = item.get("overallocated")
        flag = flag if type(flag) is bool else None
        numbers_known = total is not None and allocated is not None
        exceeded = numbers_known and allocated > total
        consistent = numbers_known and flag is not None and flag == exceeded
        if not consistent:
            complete = False
        if flag is True or exceeded:
            decision = "Kritik"
            action = "Lisans havuzu fazla tahsis bildiriyor veya tahsis toplam kapasiteyi aşıyor. License Pool Management ekranını doğrula."
            if not consistent:
                action += " API alanları eksik veya çelişkili."
        elif not consistent:
            decision, action = "Bilinmiyor", "Lisans havuzu alanları eksik veya geçersiz; yönetim ekranından doğrula."
        elif total == 0:
            decision, action = "Uygulanamaz", "API toplam kapasiteyi sıfır bildiriyor; oran hesaplanmadı. Lisans tipini doğrula."
        else:
            decision, action = "Normal", "Tahsis toplam havuz kapasitesini aşmıyor; olay işleme hızı bu kontrolden ayrı değerlendirilir."
        rows.append(dict(name=key.upper(), unit=key.upper(), total=total, allocated=allocated,
                         overallocated=flag, unallocated=total-allocated if numbers_known else None,
                         allocation_ratio=allocated/total if numbers_known and total > 0 else None,
                         decision=decision, action=action))
    eps_total = rows[0]["total"]
    comparison = (eps_day / eps_total if compare_ariel and eps_total and eps_day is not None else None)
    return dict(pools=rows, ariel_24h_eps_to_pool_ratio=comparison, ariel_comparison_enabled=compare_ariel), complete


def assess_source(row, config, now):
    ident = row["id"]
    name = row.get("name")
    name = name if isinstance(name, str) and name else f"Kaynak {ident}"
    enabled = row.get("enabled")
    enabled = enabled if type(enabled) is bool else None
    raw = row.get("status")
    raw = raw.get("status") if isinstance(raw, dict) else None
    api = raw.upper() if isinstance(raw, str) else None
    # Only retain documented status labels, never arbitrary API diagnostics.
    api = api if api in ("SUCCESS", "WARN", "WARNING", "ERROR", "DISABLED", "N/A", "NA", "UNKNOWN") else None
    threshold = config.overrides.get(ident, config.threshold)
    last = row.get("last_event_time")
    age, local = None, None
    reasons = []
    if type(last) is int and last > 0:
        try:
            local = datetime.fromtimestamp(last / 1000, timezone.utc).astimezone(now.tzinfo)
            if last <= now.timestamp() * 1000:
                age = (now.timestamp() * 1000 - last) / 60000
            else:
                reasons.append("Son olay gelecekte; kaynak ve Console saatini kontrol et.")
        except (ValueError, OverflowError, OSError):
            pass
    if age is None and not reasons:
        reasons.append("Son olay zamanı bilinmiyor.")
    silence = "Bilinmiyor"
    if enabled is False:
        silence = decision = "Devre dışı"
        if api not in ("DISABLED", None):
            reasons.append("Etkinlik ve API durumu çelişiyor.")
        action = "Planlı devre dışı bırakma kaydını kontrol et."
    elif enabled is None:
        decision = "Bilinmiyor"
        reasons.append("Kaynağın etkinliği bilinmiyor.")
        if api == "ERROR":
            decision = "Kritik"
        elif api in ("WARN", "WARNING"):
            decision = "Uyarı"
        action = "Kaynağın etkinliğini ve API durumunu Log Source Management üzerinden doğrula."
    else:
        if age is not None:
            silence = "Kritik" if age >= threshold.critical_minutes else "Uyarı" if age >= threshold.warning_minutes else "Normal"
        decision = silence
        if silence in ("Kritik", "Uyarı"):
            bound = threshold.critical_minutes if silence == "Kritik" else threshold.warning_minutes
            reasons.append(f"Sessizlik {age:g} dakika, {silence.lower()} eşik {bound} dakika.")
        if api == "ERROR":
            decision = "Kritik"
            reasons.append("API durumu ERROR.")
        elif api in ("WARN", "WARNING"):
            if decision != "Kritik":
                decision = "Uyarı"
            reasons.append("API durumu WARN.")
        elif api != "SUCCESS":
            reasons.append("API durumu eksik veya etkinlikle çelişiyor.")
            if decision == "Normal":
                decision = "Bilinmiyor"
        if api == "SUCCESS" and silence in ("Uyarı", "Kritik"):
            reasons.append("SUCCESS, sessizlik bulgusunu ortadan kaldırmaz.")
        if silence in ("Kritik", "Uyarı"):
            bound = threshold.critical_minutes if silence == "Kritik" else threshold.warning_minutes
            action = (f"Son olay {local.strftime('%H.%M')}'da alındı. Sessizlik {age:g} dakika, "
                      f"{silence.lower()} eşik {bound} dakika. Önce Log Activity'de kaynak ID {ident} için son olayı doğrula. "
                      "Ardından beklenen çalışma takvimini ve toplama bağlantısını kontrol et.")
            if api in ("ERROR", "WARN", "WARNING"):
                action += " API durumunu da incele."
        elif decision != "Normal":
            action = f"Log Activity'de kaynak ID {ident} için son olayı ve Log Source Management durumunu doğrula."
            if local is not None and age is None:
                action += " Kaynak ve Console saatini kontrol et."
        else:
            action = "Rutin izlemeye devam et."
    return dict(id=ident, name=name, enabled=enabled, last_event=local.isoformat() if local else None,
                age_minutes=age, warning_minutes=threshold.warning_minutes, critical_minutes=threshold.critical_minutes,
                api_status=api, silence=silence, decision=decision, reasons=reasons, action=action)


def total_events(events):
    if isinstance(events, list) and len(events) == 1 and isinstance(events[0], dict):
        value = events[0].get("total_events")
        if valid_count(value):
            return int(value)
    return None


def source_totals(events, names):
    if not isinstance(events, list) or not events:
        return None
    seen = set()
    result = []
    for row in events:
        if not isinstance(row, dict):
            return None
        ident, value = row.get("logsourceid"), row.get("total_events")
        if type(ident) is not int or ident <= 0 or ident in seen or not valid_count(value):
            return None
        seen.add(ident)
        result.append(dict(id=ident, name=names.get(ident, f"Kaynak {ident}"), total_events=int(value)))
    return sorted(result, key=lambda x: (-x["total_events"], x["id"]))[:10]


HEALTH_METRICS = {
    "IdleCpu": ("cpu", "CPU", "cpu_threshold"),
    "SystemMemoryUsed": ("ram", "RAM", "ram_threshold"),
}


def metric_stats(fields, maximum):
    """QRadar AVG can differ from identical MIN/MAX by floating-point noise."""
    avg, low, high = (fields.get(k) for k in ("avg_value", "min_value", "max_value"))
    samples = fields.get("samples")
    if (not all(type(v) in (int, float) and 0 <= v <= maximum for v in (avg, low, high))
            or low > high or not valid_count(samples) or samples == 0):
        return None
    if ((avg < low and not isclose(avg, low, rel_tol=1e-12, abs_tol=1e-12))
            or (avg > high and not isclose(avg, high, rel_tol=1e-12, abs_tol=1e-12))):
        return None
    return min(max(avg, low), high), low, high, int(samples)


def host_health(events, config, now=None):
    """Interpret validated host metrics; preserve missing and malformed groups."""
    if not isinstance(events, list) or not events:
        return [], False
    hosts, values, invalid, damaged = set(), {}, set(), False
    for row in events:
        if not isinstance(row, dict):
            damaged = True
            continue
        fields = {str(k).lower(): v for k, v in row.items()}
        if len(fields) != len(row):
            damaged = True
            continue
        host = fields.get("host_name", fields.get("hostname"))
        metric = fields.get("metric_id", fields.get("metric id"))
        if not isinstance(host, str) or not host.strip() or host.strip().upper() in ("N/A", "NULL", "UNKNOWN"):
            damaged = True
            continue
        hosts.add(host)
        if not isinstance(metric, str) or metric not in HEALTH_METRICS:
            damaged = True
            continue
        key = (host, metric)
        if key in values or key in invalid:
            values.pop(key, None)
            invalid.add(key)
            damaged = True
            continue
        stats = metric_stats(fields, 100)
        if (fields.get("element") not in (None, "", "N/A")
                or stats is None):
            invalid.add(key)
            damaged = True
            continue
        avg, low, high, samples = stats
        if metric == "IdleCpu":
            avg, low, high = 100 - avg, 100 - high, 100 - low
        last_sample = None
        epoch = fields.get("last_event")
        if valid_count(epoch) and epoch > 0:
            try:
                stamp = datetime.fromtimestamp(epoch / 1000, timezone.utc)
                last_sample = stamp.astimezone(now.tzinfo if now else timezone.utc).isoformat()
            except (ValueError, OverflowError, OSError):
                pass
        values[key] = (avg, low, high, int(samples), last_sample)
    result = []
    for host in sorted(hosts):
        for metric, (kind, label, threshold_field) in HEALTH_METRICS.items():
            threshold = getattr(config, threshold_field)
            value = values.get((host, metric))
            if value is None:
                damaged = True
                avg = low = high = samples = last_sample = None
                decision = "Bilinmiyor"
                action = "Health Metrics kaydını ve ilgili metrik alanlarının doluluğunu doğrula."
            else:
                avg, low, high, samples, last_sample = value
                decision = ("Kritik" if avg >= threshold.critical else
                            "Uyarı" if avg >= threshold.warning else "Normal")
                if decision == "Normal":
                    action = "Rutin izlemeye devam et."
                else:
                    action = (f"Son 15 dakikanın {label} ortalaması %{avg:.2f}; "
                              f"{decision.lower()} eşiği %{threshold.critical if decision == 'Kritik' else threshold.warning}. "
                              "Health Metrics trendini ve sistem yükünü doğrula; tek ölçümle neden belirleme.")
            result.append(dict(name=host, metric=kind, label=label, avg_percent=avg,
                               min_percent=low, max_percent=high, samples=samples,
                               last_sample=last_sample,
                               warning_percent=threshold.warning, critical_percent=threshold.critical,
                               decision=decision, action=action))
    return result, bool(result) and not damaged


DISK_PARTITIONS = ("/store", "/opt")
DISK_METRICS = ("DiskUsage", "DiskSpaceUsed", "DiskSpaceTotal")


def disk_capacity_observations(events, now):
    """Validate sparse capacity samples; historical values cannot imply current free space."""
    observations, seen = {}, set()
    complete = isinstance(events, list) and bool(events)
    for row in events if isinstance(events, list) else []:
        if not isinstance(row, dict):
            complete = False
            continue
        fields = {str(k).lower(): v for k, v in row.items()}
        host, partition = fields.get("hostname"), fields.get("element")
        if (len(fields) != len(row) or not isinstance(host, str) or not host.strip()
                or host.strip().upper() in ("N/A", "NULL", "UNKNOWN")
                or partition not in DISK_PARTITIONS or fields.get("metric id") != "DiskSpaceTotal"):
            complete = False
            continue
        key = (host, partition)
        if key in seen:
            observations.pop(key, None)
            complete = False
            continue
        seen.add(key)
        stats = metric_stats(fields, 2**63-1)
        epoch = fields.get("last_sample")
        if (stats is None or stats[1] <= 0 or stats[1] != stats[2]
                or not valid_count(epoch) or epoch <= 0):
            complete = False
            continue
        age = now.timestamp() - epoch / 1000
        if not 0 <= age <= 86400:
            complete = False
            continue
        stamp = datetime.fromtimestamp(epoch / 1000, timezone.utc).astimezone(now.tzinfo)
        observations[key] = dict(stats=stats, at=stamp.isoformat(), fresh=age <= 7200)
    return observations, complete and bool(observations)


def disk_health(events, config, observed_hosts=(), capacity_observations=None):
    """Keep exact mount groups separate; never infer /store from a child path."""
    hosts = set(observed_hosts)
    values, invalid, damaged = {}, set(), False
    scale = {"ratio": 100, "percent": 1}.get(config.disk_usage_unit)
    if scale is None:
        return [], False
    for row in events if isinstance(events, list) else []:
        if not isinstance(row, dict):
            damaged = True
            continue
        fields = {str(k).lower(): v for k, v in row.items()}
        if len(fields) != len(row):
            damaged = True
            continue
        host, metric, partition = (fields.get(k) for k in ("hostname", "metric id", "element"))
        if not isinstance(host, str) or not host.strip() or host.strip().upper() in ("N/A", "NULL", "UNKNOWN"):
            damaged = True
            continue
        hosts.add(host)
        if partition not in DISK_PARTITIONS or metric not in DISK_METRICS:
            damaged = True
            continue
        key = (host, partition, metric)
        stats = metric_stats(fields, 100 / scale if metric == "DiskUsage" else 2**63-1)
        if key in values or key in invalid or stats is None:
            values.pop(key, None)
            invalid.add(key)
            damaged = True
            continue
        values[key] = stats
    result = []
    threshold = config.disk_threshold
    for host in sorted(hosts):
        for partition in DISK_PARTITIONS:
            usage, used, total = (values.get((host, partition, metric)) for metric in DISK_METRICS)
            avg = low = high = samples = used_bytes = total_bytes = free_bytes = byte_percent = None
            historical_total = capacity_at = None
            capacity_window_minutes = 120
            reasons = []
            if usage is None:
                reasons.append("DiskUsage ölçümü eksik veya geçersiz.")
            else:
                avg, low, high = (v * scale for v in usage[:3])
                samples = usage[3]
            if used is None:
                reasons.append("DiskSpaceUsed ölçümü eksik veya geçersiz.")
            else:
                used_bytes = used[0]
            # Only a missing group is eligible; do not mask contradictory current rows.
            supplemental = (capacity_observations or {}).get((host, partition))
            if (total is None and (host, partition, "DiskSpaceTotal") not in invalid
                    and (usage is not None or used is not None) and supplemental):
                historical_total = supplemental["stats"][0]
                capacity_at = supplemental["at"]
                capacity_window_minutes = 1440
                if supplemental["fresh"]:
                    total = supplemental["stats"]
                else:
                    reasons.append("Son kapasite örneği 2 saatten eski; güncel kapasite ve boş alan hesaplanmadı.")
            if total is None or total[1] <= 0:
                reasons.append("DiskSpaceTotal ölçümü eksik veya geçersiz.")
            elif total[1] != total[2]:
                reasons.append("Ölçüm aralığında disk kapasitesi değişmiş; tek kapasite varsayılmadı.")
            else:
                total_bytes = total[0]
            if used_bytes is not None and total_bytes is not None:
                if used[2] > total_bytes:
                    reasons.append("Kullanım kapasiteyi aşıyor; byte ölçümleri tutarsız.")
                    used_bytes = None
                else:
                    free_bytes = total_bytes - used_bytes
                    byte_percent = 100 * used_bytes / total_bytes
            # Known alerts survive missing capacity; incomplete data never appears green.
            if high is not None and high >= threshold.critical:
                decision = "Kritik"
            elif high is not None and high >= threshold.warning:
                decision = "Uyarı"
            elif reasons:
                decision = "Bilinmiyor"
            else:
                decision = "Normal"
            if reasons:
                damaged = True
            if decision in ("Kritik", "Uyarı"):
                action = (f"Son 2 saatte {partition} bölümünde gözlenen en yüksek doluluk %{high:.2f}. "
                          "Health Metrics trendini, gerçek bölüm kapasitesini ve saklama planını doğrula.")
            elif reasons:
                action = ("Tam bölüm adı ve Health Metrics ölçümlerini doğrula. Alt dizin veya Docker overlay verisini ikame etme.")
            else:
                action = "Rutin izlemeye devam et."
            result.append(dict(name=host, partition=partition, avg_percent=avg, min_percent=low,
                               max_percent=high, samples=samples, used_avg_bytes=used_bytes,
                               total_bytes=total_bytes, estimated_free_bytes=free_bytes,
                               byte_usage_percent=byte_percent, used_samples=used[3] if used else None,
                               total_samples=total[3] if total else None,
                               last_known_total_bytes=historical_total, capacity_observed_at=capacity_at,
                               capacity_search_minutes=capacity_window_minutes,
                               warning_percent=threshold.warning, critical_percent=threshold.critical,
                               decision=decision, reasons=reasons, action=action))
    return result, bool(result) and not damaged
