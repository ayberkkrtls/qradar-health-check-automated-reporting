"""Self-contained, escaped HTML and JSON reports from a single model."""
from contextlib import contextmanager
from datetime import datetime
from html import escape
from pathlib import Path
import json
import os
import re
import uuid

from .collectors import SECTIONS

STATE = {"complete": "Tam veri", "partial": "Kısmi veri", "unavailable": "Veri yok", "skipped": "İstenmedi"}
COLORS = {"Normal": "good", "Uyarı": "warn", "Kritik": "bad", "Bilinmiyor": "unknown", "Devre dışı": "muted"}


def e(value):
    return escape(str(value), quote=True)


def number(value, decimals=0):
    if value is None:
        return "—"
    return f"{value:,.{decimals}f}".replace(",", "_").replace(".", ",").replace("_", ".")


def dt(value):
    return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M:%S %z") if value else "—"


def pill(label):
    return f'<span class="pill {COLORS.get(label, "muted")}">{e(label)}</span>'


def coverage_note(model, key):
    sec = model["coverage"]["sections"][key]
    seen = f" · {sec['seen']} görülen kayıt" if sec["seen"] is not None else ""
    return f'{e(STATE[sec["state"]])}{e(seen)}' + (f" — {e(sec['reason'])}" if sec["reason"] else "")


def percent(value):
    return f"%{number(value, 2)}" if value is not None else "—"


def render_host_health(model):
    if "host_health" not in model["coverage"]["sections"]:
        return ""
    metrics = model["metrics"]["host_health"]
    rows = ""
    for metric in metrics or []:
        avg = metric["avg_percent"]
        bar = (f'<div class="track" style="margin-top:6px"><div class="fill" style="width:{avg:.4f}%"></div></div>'
               if avg is not None else "")
        rows += (f'<tr><td><strong>{e(metric["name"])}</strong></td><td>{e(metric["label"])}</td>'
                 f'<td><strong>{percent(avg)}</strong>{bar}</td><td>{percent(metric["min_percent"])}</td>'
                 f'<td>{percent(metric["max_percent"])}</td><td>{number(metric["samples"])}</td>'
                 f'<td>{e(dt(metric.get("last_sample")))}</td>'
                 f'<td>%{metric["warning_percent"]} / %{metric["critical_percent"]}</td>'
                 f'<td>{pill(metric["decision"])}<small class="reason">{e(metric["action"])}</small></td></tr>')
    body = (f'<div class="table-wrap"><table><thead><tr><th>QRadar host</th><th>Metrik</th>'
            '<th>Ortalama</th><th>Minimum</th><th>Maksimum</th><th>Örnek</th><th>Son ölçüm (yerel)</th><th>Eşik (uyarı / kritik)</th>'
            f'<th>Karar ve kontrol</th></tr></thead><tbody>{rows}</tbody></table></div>'
            if rows else f'<p class="empty">{coverage_note(model,"host_health")}</p>')
    return (f'<section class="section technical"><div class="section-heading"><h2>QRadar sistem sağlığı</h2>'
            f'<small>{coverage_note(model,"host_health")}</small></div>{body}'
            '<p class="note">Ariel Health Metrics · sorgu anına göre son 15 dakika · yalnız görülen hostlar. '
            'CPU = 100 − IdleCpu (boşta olmayan süre, I/O beklemesi dahil olabilir). '
            'RAM = SystemMemoryUsed (uygulamaların kullandığı bellek). Minimum/maksimum gözlenen örneklerdir; '
            'karar 15 dakikalık ortalamaya ve ayarlanan eşiklere göre verilir.</p></section>')


def gibibytes(value):
    return f"{number(value / 1073741824, 2)} GiB" if value is not None else "—"


def render_disk_health(model):
    if "disk_health" not in model["coverage"]["sections"]:
        return ""
    rows = ""
    for disk in model["metrics"]["disk_health"] or []:
        high = disk["max_percent"]
        bar = (f'<div class="track" style="margin-top:6px"><div class="fill" style="width:{high:.4f}%"></div></div>'
               if high is not None else "")
        reasons = " ".join(disk["reasons"])
        capacity = gibibytes(disk["total_bytes"])
        if disk.get("capacity_observed_at"):
            label = "24 saatlik arama" if disk["total_bytes"] is not None else "Yalnız son gözlenen: " + gibibytes(disk.get("last_known_total_bytes"))
            capacity += f'<small class="reason">{e(label)} · {e(disk["capacity_observed_at"])}</small>'
        rows += (f'<tr><td><strong>{e(disk["name"])}</strong></td><td><strong>{e(disk["partition"])}</strong></td>'
                 f'<td>{capacity}</td><td>{gibibytes(disk["used_avg_bytes"])}</td>'
                 f'<td>{gibibytes(disk["estimated_free_bytes"])}</td><td>{percent(disk["avg_percent"])}</td>'
                 f'<td><strong>{percent(high)}</strong>{bar}</td><td>{number(disk["samples"])}</td>'
                 f'<td>{pill(disk["decision"])}<small class="reason">Eşik: %{disk["warning_percent"]} / %{disk["critical_percent"]}</small>'
                 f'<small class="reason">{e(disk["action"])} {e(reasons)}</small></td></tr>')
    body = (f'<div class="table-wrap"><table><thead><tr><th>QRadar host</th><th>Bölüm</th>'
            '<th>Toplam kapasite</th><th>Ort. kullanılan</th><th>Tahmini boş</th><th>Ort. doluluk</th>'
            f'<th>En yüksek doluluk</th><th>Örnek</th><th>Karar ve kontrol</th></tr></thead><tbody>{rows}</tbody></table></div>'
            if rows else f'<p class="empty">{coverage_note(model,"disk_health")}</p>')
    return (f'<section class="section technical"><div class="section-heading"><h2>Disk kapasitesi ve doluluk</h2>'
            f'<small>{coverage_note(model,"disk_health")}</small></div>{body}'
            '<p class="note">Ariel Health Metrics · son 2 saat · karar gözlenen en yüksek DiskUsage oranına göre verilir. '
            'Seyrek DiskSpaceTotal ölçümü eksikse 24 saatlik ek arama yapılabilir; 2 saatten eski kapasite yalnız geçmiş gözlem olarak gösterilir. '
            'Kapasite / ortalama kullanılan alan byte ölçümlerinden GiB olarak hesaplanır. Tahmini boş alan = toplam − ortalama kullanılan; '
            'ayrılmış dosya sistemi alanı nedeniyle kullanılabilir boş alanla aynı olmayabilir. '
            'Yalnız tam /store ve /opt bölüm adları değerlendirilir. Eksik bölüm sağlıklı kabul edilmez.</p></section>')


def render_ha_health(model):
    if "ha_health" not in model["coverage"]["sections"]:
        return ""
    rows = ""
    for r in model["metrics"]["ha_health"] or []:
        def server(role):
            ident, status = r[f"{role}_server_id"], r[f"{role}_status"]
            return f'{e(ident if ident is not None else "—")}<small class="reason">{e(status or "—")}</small>'
        rows += (f'<tr><td><strong>{e(r["name"])}</strong><small class="reason">ID {r["id"]}</small></td>'
                 f'<td>{e(r["topology"])}</td><td>{server("primary")}</td><td>{server("secondary")}</td>'
                 f'<td>{pill(r["decision"])}<small class="reason">{e(r["action"])}</small></td></tr>')
    body = ('<div class="table-wrap"><table><thead><tr><th>Managed host</th><th>HA yapılandırması</th>'
            '<th>Birincil ID / durum</th><th>İkincil ID / durum</th><th>Karar ve kontrol</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' if rows else f'<p class="empty">{coverage_note(model,"ha_health")}</p>')
    return (f'<section class="section technical"><div class="section-heading"><h2>High Availability (HA)</h2>'
            f'<small>{coverage_note(model,"ha_health")}</small></div>{body}'
            '<p class="note">Yönetim API tarafından bildirilen host/server ilişkileri ve rol durumları. '
            'Replikasyon sağlığı, veri tutarlılığı veya failover başarısı bu kontrolle kanıtlanmaz.</p></section>')


def render_license_pool(model):
    if "license_pool" not in model["coverage"]["sections"]:
        return ""
    pool = model["metrics"]["license_pool"]
    rows = ""
    for r in pool["pools"] if pool else []:
        ratio = r["allocation_ratio"]
        flag = "Evet" if r["overallocated"] is True else "Hayır" if r["overallocated"] is False else "—"
        bar = (f'<div class="track" style="margin-top:6px"><div class="fill" style="width:{min(100, ratio*100):.4f}%"></div></div>'
               if ratio is not None else "")
        rows += (f'<tr><td><strong>{e(r["name"])}</strong></td><td>{number(r["total"])}</td>'
                 f'<td>{number(r["allocated"])}</td><td>{number(r["unallocated"])}</td>'
                 f'<td>{percent(ratio*100 if ratio is not None else None)}{bar}</td><td>{flag}</td>'
                 f'<td>{pill(r["decision"])}<small class="reason">{e(r["action"])}</small></td></tr>')
    body = ('<div class="table-wrap"><table><thead><tr><th>Birim</th><th>Toplam lisans</th><th>Tahsis edilen</th>'
            '<th>Tahsis edilmemiş (fark)</th><th>Tahsis oranı</th><th>API fazla tahsis</th><th>Karar ve kontrol</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>' if rows else f'<p class="empty">{coverage_note(model,"license_pool")}</p>')
    comparison = ""
    if pool and pool["ariel_comparison_enabled"]:
        ratio = pool["ariel_24h_eps_to_pool_ratio"]
        comparison = (f'<p class="note"><strong>24 saatlik Ariel ortalaması / EPS lisans havuzu:</strong> '
                      f'{percent(ratio*100 if ratio is not None else None)} · aynı kapsam kullanıcı tarafından onaylandı varsayımı. '
                      'Anlık giriş hızını, lisans ihlalini veya tepe EPS’yi kanıtlamaz.</p>')
    elif pool:
        comparison = '<p class="note">Ariel / lisans karşılaştırması, kapsamlara ilişkin doğrulama yapılana kadar kapalıdır.</p>'
    return (f'<section class="section technical"><div class="section-heading"><h2>Lisans kapasitesi</h2>'
            f'<small>{coverage_note(model,"license_pool")}</small></div>{body}'
            '<p class="note">Deployment lisans havuzu · EPS ve FPM tahsisleri. Tahsis, gerçekleşen trafik kullanımı değildir. '
            'Tahsis edilmemiş fark negatifse kapasite aşan tahsisi gösterir.</p>'+comparison+'</section>')


def render_html(model):
    m, scope = model["metrics"], model["scope"]
    data = m["sources"]
    labels = [("normal", "Normal"), ("warning", "Uyarı"), ("critical", "Kritik"), ("unknown", "Bilinmiyor"), ("disabled", "Devre dışı")]
    mode = "DEMO • Sentetik veri" if model["mode"] == "demo" else "CANLI • QRadar REST"
    scope_name = "Yalnız envanter" if scope["collection"] == "inventory-only" else "Günlük sağlık raporu"
    coverage = STATE[model["coverage"]["status"]]
    top_actions = model["findings"][:3]
    if top_actions:
        actions = "".join(f'<li><div>{pill(a["level"])} <strong>{e(a["name"])}</strong></div><p>{e(a["action"])}</p></li>' for a in top_actions)
    else:
        actions = "<li>Öncelikli kaynak bulgusu bulunmadı; veri kapsamını kontrol edin.</li>"
    # Only collected findings are shown; missing controls are separately visible.
    missing = "".join(f'<li><strong>{e(SECTIONS[k])}:</strong> {coverage_note(model,k)}</li>'
                      for k, s in model["coverage"]["sections"].items() if s["state"] != "complete")
    missing = missing or "<li>İstenen kontrollerin tümü alındı.</li>"
    state_cards = "".join(f'<div class="status-card {COLORS[label]}"><b>{number(data[key] if data is not None else None)}</b><span>{e(label)}</span></div>' for key, label in labels)
    if data and data["total"]:
        segment = "".join(f'<span class="{COLORS[label]}" style="flex:{data[key]}"></span>' for key, label in labels if data[key])
    else:
        segment = '<span class="muted" style="flex:1"></span>'
    cards = ""
    for label, value, sub in [
        ("Toplam kaynak", data["total"] if data else None, ("Kısmi veri · " if model["coverage"]["sections"]["inventory"]["state"] == "partial" else "") + (f'{data["enabled"]} etkin · {data["enabled_unknown"]} etkinliği bilinmeyen' if data else "Ölçüm yok")),
        ("Son 1 saat", m["eps_1h"], f'{number(m["events_1h"])} olay · {coverage_note(model,"events_1h")}' ),
        ("Son 24 saat", m["eps_24h"], f'{number(m["events_24h"])} olay · {coverage_note(model,"events_24h")}' ),
        ("Açık offense", m["open_offenses"], coverage_note(model, "offenses"))]:
        unit = " <small>EPS</small>" if label.startswith("Son") else ""
        # Coverage note is already escaped; the rest is generated from numbers.
        cards += f'<div class="metric"><span>{e(label)}</span><div class="metric-value">{number(value, 2 if value is not None and value % 1 else 0)}{unit}</div><p>{sub}</p></div>'
    bars = ""
    if m["top_sources"]:
        max_count = max(s["total_events"] for s in m["top_sources"]) or 1
        for s in m["top_sources"]:
            width = s["total_events"] / max_count * 100
            bars += f'<div class="bar-row"><div class="bar-label"><b>{e(s["name"])}</b><small>ID {s["id"]}</small></div><div class="track"><div class="fill" style="width:{width:.4f}%"></div></div><strong>{number(s["total_events"])}</strong></div>'
    else:
        bars = f'<p class="empty">{coverage_note(model,"top_sources")}</p>'
    high = m["high_magnitude_offenses"]
    high_html = "".join(f'<li><strong>Offense #{o["id"]}</strong><span class="pill bad">Magnitude {o["magnitude"]}</span></li>' for o in high or [])
    if not high_html:
        high_html = "<li>" + ("Görülen kayıtlarda yüksek magnitude yok." if high is not None else coverage_note(model,"offenses")) + "</li>"
    offense_rows = "".join(f'<tr><td>#{o["id"]}</td><td>{number(o["magnitude"])}</td></tr>' for o in model["offenses"] or [])
    offense_table = f'<table class="offense-table"><thead><tr><th>ID</th><th>Magnitude</th></tr></thead><tbody>{offense_rows}</tbody></table>' if offense_rows else ""
    reference = ""
    if m["reference_eps"] is not None:
        reference = f'<p class="note">Kullanıcı referansı: {number(m["reference_eps"])} EPS · 24 saatlik ortalama / referans: {number(m["reference_ratio"] * 100 if m["reference_ratio"] is not None else None,1)}% (aynı kapsam varsayımı).</p>'
    rows = ""
    for s in sorted(model["sources"] or [], key=lambda x: x["id"]):
        reasons = " ".join(s["reasons"])
        rows += f'''<tr><td>{s["id"]}</td><td><strong>{e(s["name"])}</strong></td><td>{e(dt(s["last_event"]))}</td>
<td>{number(s["age_minutes"], 1 if s["age_minutes"] is not None and s["age_minutes"] % 1 else 0)} dk<br><small>{e(s["silence"])}</small></td>
<td>{s["warning_minutes"]} / {s["critical_minutes"]} dk</td><td>{e(s["api_status"] or "Bilinmiyor")}</td>
<td>{pill(s["decision"])}</td><td>{e(s["action"])}<small class="reason">{e(reasons)}</small></td></tr>'''
    if not rows:
        rows = '<tr><td colspan="8">' + coverage_note(model, "inventory") + '</td></tr>'
    return f'''<!doctype html>
<html lang="tr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>QRadar Health Check • {e(scope["instance"])}</title><style>
:root{{--ink:#142a42;--secondary:#52647a;--line:#dce4ee;--bg:#eef2f7;--surface:#fff;--accent:#146b89;--good:#18764a;--warn:#9b5907;--bad:#a92c42;--unknown:#606b82;--muted:#7b8596}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 "Segoe UI",Arial,sans-serif}}main{{max-width:1320px;margin:0 auto;padding:30px 34px 42px}}h1,h2,h3,p{{margin:0}}h1{{font-size:34px;line-height:1.16;letter-spacing:-1.2px}}h2{{font-size:19px;letter-spacing:-.3px}}h3{{font-size:15px}}small{{font-size:12px;color:var(--secondary)}}header{{background:linear-gradient(115deg,#142a42,#234761);color:#fff;padding:30px 34px 27px;border-radius:14px;display:flex;gap:24px;justify-content:space-between;align-items:flex-start}}.kicker{{color:#a9dbee;font-size:12px;font-weight:700;letter-spacing:1.5px;text-transform:uppercase;margin-bottom:9px}}header p{{margin-top:9px;color:#e3edf5}}.mode{{font-size:12px;font-weight:700;padding:8px 12px;background:#fff3d5;color:#714313;border-radius:5px;white-space:nowrap}}.meta{{display:flex;gap:22px;flex-wrap:wrap;margin-top:19px;font-size:13px;color:#e3edf5}}.meta strong{{color:white}}.section{{background:var(--surface);border:1px solid var(--line);border-radius:12px;padding:22px;margin-top:18px;box-shadow:0 2px 8px #142a4207}}.section-heading{{display:flex;justify-content:space-between;align-items:center;gap:14px;margin-bottom:16px}}.sub{{color:var(--secondary);font-size:13px;margin-top:6px}}.grid{{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:14px;margin-top:18px}}.metric{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:18px;border-top:3px solid #3687a2;min-width:0}}.metric>span{{font-size:13px;font-weight:600;color:var(--secondary)}}.metric-value{{font-size:33px;font-weight:750;letter-spacing:-1.3px;margin:6px 0}}.metric-value small{{letter-spacing:0;font-size:14px}}.metric p{{font-size:12px;color:var(--secondary);overflow-wrap:anywhere}}.split{{display:grid;grid-template-columns:1.65fr 1fr;gap:18px;align-items:start}}.actions{{list-style:none;padding:0;margin:0;display:grid;gap:10px;counter-reset:actions}}.actions li{{border-left:3px solid var(--accent);padding:9px 12px;background:#f5f8fb;border-radius:4px;overflow-wrap:anywhere}}.actions li:first-child{{border-left-color:var(--bad)}}.actions p{{font-size:13px;color:var(--secondary);margin-top:5px}}.pill{{display:inline-block;padding:3px 9px;border-radius:5px;font-size:12px;font-weight:700;white-space:nowrap}}.good{{color:var(--good);background:#e5f4eb}}.warn{{color:var(--warn);background:#fff0d4}}.bad{{color:var(--bad);background:#fce8ec}}.unknown{{color:var(--unknown);background:#edf0f6}}.muted{{color:var(--muted);background:#f0f2f5}}.coverage-list{{margin:8px 0 0;padding-left:18px;color:var(--secondary);font-size:13px}}.coverage-list li{{margin:8px 0}}.status-grid{{display:grid;grid-template-columns:repeat(5,1fr);gap:9px;margin-bottom:14px}}.status-card{{border-radius:7px;padding:11px 12px;display:flex;flex-direction:column}}.status-card b{{font-size:25px}}.status-card span{{font-size:12px;font-weight:600}}.segments{{height:10px;display:flex;gap:3px;border-radius:4px;overflow:hidden}}.segments .good{{background:#4ea379}}.segments .warn{{background:#edb650}}.segments .bad{{background:#ce586c}}.segments .unknown{{background:#8f9db4}}.segments .muted{{background:#c5cbd4}}.bar-row{{display:grid;grid-template-columns:minmax(110px,1fr) 2fr 105px;align-items:center;gap:10px;margin:14px 0}}.bar-row strong{{text-align:right;font-size:13px;font-variant-numeric:tabular-nums}}.bar-label{{display:flex;flex-direction:column;font-size:13px;overflow-wrap:anywhere}}.track{{height:13px;background:#e9eff5;border-radius:4px;overflow:hidden}}.fill{{height:100%;background:linear-gradient(90deg,#226b8c,#55a5ba);border-radius:4px}}.offense-list{{padding:0;list-style:none;margin:12px 0}}.offense-list li{{display:flex;align-items:center;justify-content:space-between;gap:8px;padding:10px;background:#f5f8fb;border-radius:5px;margin-top:7px}}.note{{margin-top:12px;color:var(--secondary);font-size:12px}}.table-wrap{{overflow:auto}}table{{width:100%;border-collapse:collapse;font-size:12px;text-align:left}}th{{background:#f0f4f8;color:#354c62;font-weight:700;padding:10px 9px}}td{{padding:11px 9px;border-bottom:1px solid var(--line);vertical-align:top;overflow-wrap:anywhere}}tr:last-child td{{border-bottom:none}}td:nth-child(3){{min-width:105px}}.reason{{display:block;margin-top:5px}}.offense-table td:nth-child(3){{min-width:0}}.empty{{padding:14px;background:#f1f4f7;border-radius:6px;color:var(--secondary)}}footer{{font-size:12px;color:var(--secondary);display:flex;justify-content:space-between;gap:16px;margin-top:20px}}@media(max-width:770px){{main{{padding:14px}}header{{padding:22px;flex-direction:column}}.grid{{grid-template-columns:repeat(2,minmax(0,1fr))}}.split{{grid-template-columns:1fr}}.status-grid{{grid-template-columns:repeat(3,1fr)}}.bar-row{{grid-template-columns:1fr 1.3fr 85px}}}}@page{{size:A4 landscape;margin:12mm}}@media print{{body{{background:white;font-size:11px;-webkit-print-color-adjust:exact;print-color-adjust:exact}}main{{padding:0;max-width:none}}header{{padding:18px;border-radius:5px}}h1{{font-size:24px}}.section{{box-shadow:none;padding:12px;margin-top:10px}}.grid{{gap:8px;margin-top:10px;grid-template-columns:repeat(4,1fr)}}.metric{{padding:10px}}.metric-value{{font-size:23px}}.split{{gap:10px;grid-template-columns:1.65fr 1fr}}.section:not(.technical),.metric,tr{{break-inside:avoid}}.technical{{break-inside:auto}}thead{{display:table-header-group}}.table-wrap{{overflow:visible}}table{{font-size:10px}}td,th{{padding:6px}}}}
</style></head><body><main>
<header><div><div class="kicker">QRadar · SIEM operasyonları</div><h1>Günlük Sağlık Raporu</h1><p>{e(scope["instance"])} · {e(scope_name)}</p><div class="meta"><span>Veri zamanı <strong>{e(dt(model["generated_at"]))}</strong></span><span>Kapsam <strong>{e(scope["visibility"])}</strong></span>{f'<span>API <strong>{e(scope["api_version"])}</strong></span>' if scope["api_version"] else ''}</div></div><div class="mode">{e(mode)}</div></header>
<div class="split"><section class="section"><div class="section-heading"><h2>Öncelikli aksiyonlar</h2>{pill(scope["health"])}</div><ol class="actions">{actions}</ol><p class="note">Sessizlik, veri kaybı veya kesintinin nedeni için tek başına kanıt değildir.</p></section>
<section class="section"><div class="section-heading"><h2>Veri kapsamı</h2><span class="pill {"good" if coverage=="Tam veri" else "unknown"}">{e(coverage)}</span></div><ul class="coverage-list">{missing}</ul><p class="note">Bulgu seviyesi ve veri kapsamı ayrı değerlendirilir. Eksik ölçüm sıfır değildir.</p></section></div>
<section class="section"><div class="section-heading"><h2>Log kaynağı durumları</h2><small>{coverage_note(model,"inventory")}</small></div><div class="status-grid">{state_cards}</div><div class="segments" aria-hidden="true">{segment}</div></section>
{render_host_health(model)}
{render_disk_health(model)}
{render_ha_health(model)}
{render_license_pool(model)}
<h2 style="margin-top:25px">Ariel kayıtlarına göre ortalama EPS</h2><div class="grid">{cards}</div>
<p class="note">EPS değerleri 3.600 ve 86.400 saniyelik ortalamalardır; anlık giriş hızı, tepe EPS veya lisans ihlali ölçümü değildir.</p>{reference}
<div class="split"><section class="section"><div class="section-heading"><h2>24 saat · En yoğun 10 kaynak</h2><small>Olay adedi</small></div>{bars}</section>
<section class="section"><div class="section-heading"><h2>Açık offense'ler</h2><span class="pill muted">Anlık fotoğraf</span></div><h3>Magnitude ≥ 8</h3><ul class="offense-list">{high_html}</ul>{offense_table}<p class="note">Offense önceliği sistem sağlığından bağımsızdır.</p></section></div>
<section class="section technical"><div class="section-heading"><h2>Teknik kaynak envanteri</h2><small>Eşik: uyarı / kritik</small></div><div class="table-wrap"><table><thead><tr><th>ID</th><th>Kaynak</th><th>Son olay (yerel)</th><th>Sessizlik</th><th>Eşik</th><th>API durumu</th><th>Karar</th><th>Önerilen kontrol</th></tr></thead><tbody>{rows}</tbody></table></div></section>
<footer><span>QRadar Health Check · v{e(model["schema_version"])}</span><span>Yazdır → PDF olarak kaydet</span></footer></main></body></html>'''


@contextmanager
def output_lock(root):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    lock = root / ".qradar-health.lock"
    fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    try:
        with os.fdopen(fd, "w") as stream:
            stream.write(str(os.getpid()))
        yield
    finally:
        lock.unlink(missing_ok=True)


@contextmanager
def report_staging(root):
    """Stage beside the final report, retaining the output directory ACL on Windows.

    tempfile.mkdtemp uses mode 0o700, which Python 3.13+ translates to a
    restrictive Windows ACL retained when the directory is renamed. An elevated
    scheduled/interactive run can therefore publish a path an ordinary browser
    cannot read. Inherit the existing output directory permissions instead.
    On POSIX keep the owner-only staging mode. Never modify the parent's ACL.
    """
    root = Path(root)
    for _ in range(32):
        staging = root / f".stage-{uuid.uuid4().hex}"
        try:
            staging.mkdir(mode=0o777 if os.name == "nt" else 0o700)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError("Geçici rapor dizini oluşturulamadı.")
    try:
        yield staging
    finally:
        # A successful live publication renamed this path away. Otherwise
        # remove only report files we own; never recursively delete a directory.
        if staging.is_dir():
            for filename in ("report.html", "report.json", "report.pdf"):
                (staging / filename).unlink(missing_ok=True)
            staging.rmdir()


def publish(model, root, *, pdf=False):
    """Caller holds lock. Live report directory is published with one rename."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    live = model["mode"] == "live"
    target = root
    if live:
        # Local, human-readable date and time; the full ISO offset remains in JSON.
        stamp = datetime.fromisoformat(model["generated_at"]).strftime("%Y-%m-%d_%H-%M-%S")
        target = root / stamp
        index = 2
        while target.exists():
            target = root / f"{stamp}_{index:02d}"
            index += 1
    html = render_html(model)
    data = json.dumps(model, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
    with report_staging(root) as staging:
        for filename, content in (("report.html", html), ("report.json", data)):
            with (staging / filename).open("w", encoding="utf-8", newline="\n") as f:
                f.write(content)
                f.flush()
                os.fsync(f.fileno())
        if pdf:
            from .pdf_export import render_pdf
            render_pdf(model, staging / "report.pdf")
        if live:
            if target.exists():
                raise FileExistsError("Rapor dizini zaten mevcut.")
            staging.rename(target)
        else:
            # Atomic file replacement; all requested documents are fully rendered first.
            for filename in ("report.html", "report.json", "report.pdf") if pdf else ("report.html", "report.json"):
                os.replace(staging / filename, target / filename)
    return target
