"""Optional offline PDF export from the same sanitized reporting model.

ReportLab is imported only when PDF generation is explicitly requested.
No browser, network access, external assets or temporary credentials are used.
"""
from html import escape
from pathlib import Path
import os


class PDFError(Exception):
    """Safe operator-facing export failure (no raw renderer exceptions)."""


def _font_paths():
    windows = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    candidates = (
        (windows / "arial.ttf", windows / "arialbd.ttf"),
        (windows / "segoeui.ttf", windows / "segoeuib.ttf"),
        (Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"), Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Regular.ttf"), Path("/usr/share/fonts/truetype/liberation2/LiberationSans-Bold.ttf")),
        (Path("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf"), Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf")),
    )
    for regular, bold in candidates:
        if regular.is_file() and bold.is_file():
            return regular, bold
    raise PDFError("Türkçe destekli PDF fontu bulunamadı. Windows Arial veya Linux DejaVu Sans fontlarını kontrol edin.")


def _register_fonts():
    try:
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
    except ImportError:
        raise PDFError('PDF bağımlılığı eksik. Sanal ortamda python -m pip install ".[pdf]" komutunu çalıştırın.') from None
    regular, bold = _font_paths()
    try:
        pdfmetrics.registerFont(TTFont("HealthRegular", str(regular)))
        pdfmetrics.registerFont(TTFont("HealthBold", str(bold)))
        pdfmetrics.registerFontFamily("HealthRegular", normal="HealthRegular", bold="HealthBold", italic="HealthRegular", boldItalic="HealthBold")
    except Exception:
        raise PDFError("PDF fontları yüklenemedi. Font dosyalarını kontrol edin.") from None


def check_pdf_support():
    """Local-only preflight, before collecting any live API data."""
    _register_fonts()


def _safe(text):
    # ReportLab paragraphs parse markup. Never pass unescaped API/user text.
    return escape("".join(ch if ch >= " " or ch in "\n\t" else "\ufffd" for ch in str(text)), quote=True)


def render_pdf(model, destination):
    """Write a complete PDF; caller stages this file before publication."""
    try:
        check_pdf_support()
        _render(model, Path(destination))
    except PDFError:
        raise
    except Exception:
        raise PDFError("PDF oluşturulamadı. Rapor verisi, fontlar ve çıktı dizinini kontrol edin.") from None
    try:
        with Path(destination).open("r+b") as stream:
            if stream.read(5) != b"%PDF-":
                raise PDFError("PDF çıktısı geçersiz.")
            os.fsync(stream.fileno())
    except OSError:
        raise PDFError("PDF çıktısı okunamadı.") from None


def _render(model, path):
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.platypus import SimpleDocTemplate, Paragraph, LongTable, Table, TableStyle, Spacer, Flowable, KeepTogether
    from .collectors import SECTIONS
    from .report import STATE, number, dt, percent, gibibytes

    m, scope = model["metrics"], model["scope"]
    navy, ink, slate = map(colors.HexColor, ("#142a42", "#1e3447", "#52677a"))
    teal, pale, line = map(colors.HexColor, ("#247d99", "#eef4f8", "#d8e2ea"))
    states = {"Normal": "#176444", "Uyarı": "#865400", "Kritik": "#ac2c40", "Bilinmiyor": "#495f77", "Devre dışı": "#576574"}
    page_width, page_height = landscape(A4)
    margin = 32
    width = page_width - 2 * margin
    styles = {
        "body": ParagraphStyle("Body", fontName="HealthRegular", fontSize=9.5, leading=13, textColor=ink, splitLongWords=1),
        "cell": ParagraphStyle("Cell", fontName="HealthRegular", fontSize=8.5, leading=11.5, textColor=ink, splitLongWords=1),
        "th": ParagraphStyle("TH", fontName="HealthBold", fontSize=8.5, leading=11.5, textColor=navy, splitLongWords=1),
        "note": ParagraphStyle("Note", fontName="HealthRegular", fontSize=8.5, leading=12, textColor=slate, spaceAfter=5, splitLongWords=1),
        "heading": ParagraphStyle("Heading", fontName="HealthBold", fontSize=13, leading=17, textColor=navy, spaceBefore=12, spaceAfter=5, keepWithNext=1),
        "title": ParagraphStyle("Title", fontName="HealthBold", fontSize=25, leading=30, textColor=colors.white, splitLongWords=1),
        "header": ParagraphStyle("Header", fontName="HealthRegular", fontSize=10, leading=15, textColor=colors.HexColor("#e0edf6"), splitLongWords=1),
        "kpi": ParagraphStyle("KPI", fontName="HealthBold", fontSize=21, leading=25, textColor=navy, splitLongWords=1),
        "action": ParagraphStyle("Action", fontName="HealthRegular", fontSize=9, leading=13, textColor=ink, splitLongWords=1),
    }
    story = []

    def p(text, style="body"):
        return Paragraph(_safe(text).replace("\n", "<br/>"), styles[style])

    def note(text):
        story.append(p(text, "note"))

    def heading(title, key=None):
        story.append(p(title, "heading"))
        if key is not None:
            note(coverage(key))

    def coverage(key):
        sec = model["coverage"]["sections"].get(key)
        if sec is None:
            return "Bu çalıştırmada istenmedi"
        parts = [STATE[sec["state"]]]
        if sec["seen"] is not None:
            parts.append(f'{sec["seen"]} görülen kayıt')
        if sec["reason"]:
            parts.append(sec["reason"])
        return " - ".join(parts)

    def decision(label, extra=""):
        text = f'<font color="{states.get(label, "#52677a")}"><b>{_safe(label)}</b></font>'
        if extra:
            text += "<br/>" + _safe(extra).replace("\n", "<br/>")
        return Paragraph(text, styles["cell"])

    def table(headers, rows, weights=None, padding=6):
        if not rows:
            return
        weights = weights or [1] * len(headers)
        cols = [width * w / sum(weights) for w in weights]
        cells = [[p(x, "th") for x in headers]] + [[v if isinstance(v, Flowable) else p(v, "cell") for v in row] for row in rows]
        t = LongTable(cells, colWidths=cols, repeatRows=1, splitByRow=1, splitInRow=1, hAlign="LEFT")
        t.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, 0), pale),
                               ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
                               ("LINEBELOW", (0, 0), (-1, 0), 0.8, teal),
                               ("LINEBELOW", (0, 1), (-1, -1), 0.35, line),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"),
                               ("LEFTPADDING", (0, 0), (-1, -1), 7), ("RIGHTPADDING", (0, 0), (-1, -1), 7),
                               ("TOPPADDING", (0, 0), (-1, -1), padding), ("BOTTOMPADDING", (0, 0), (-1, -1), padding)]))
        story.append(t)

    class Bar(Flowable):
        def __init__(self, ratio):
            super().__init__()
            self.ratio = max(0, min(1, ratio))
            self.height = 12

        def wrap(self, availWidth, availHeight):
            self.width = availWidth
            return availWidth, self.height

        def draw(self):
            self.canv.setFillColor(pale)
            self.canv.roundRect(0, 1, self.width, 10, 3, stroke=0, fill=1)
            if self.ratio:
                self.canv.setFillColor(teal)
                self.canv.rect(0, 1, self.width * self.ratio, 10, stroke=0, fill=1)

    mode = "DEMO • Sentetik veri" if model["mode"] == "demo" else "CANLI • QRadar REST"
    banner = Table([[p("QRadar Health Check", "title")],
                    [p(mode + "  |  " + scope["instance"] + "  |  " + dt(model["generated_at"]), "header")],
                    [p(f'Kapsam: {"Yalnız envanter" if scope["collection"] == "inventory-only" else "Günlük sağlık raporu"}  |  {scope["visibility"]}  |  API: {scope.get("api_version") or "-"}  |  Veri: {STATE[model["coverage"]["status"]]}  |  Sağlık: {scope["health"]}', "header")]], colWidths=[width], hAlign="LEFT")
    banner.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), navy), ("LEFTPADDING", (0, 0), (-1, -1), 15),
                                ("RIGHTPADDING", (0, 0), (-1, -1), 15), ("TOPPADDING", (0, 0), (-1, 0), 13),
                                ("BOTTOMPADDING", (0, -1), (-1, -1), 13)]))
    story.append(banner)
    story.append(Spacer(1, 9))
    sources = m["sources"]
    def value(key):
        v = m[key]
        return number(v, 2 if v is not None and v % 1 else 0)
    cards = [("Log kaynakları", number(sources["total"] if sources else None), f'{sources["enabled"]} etkin / {sources["enabled_unknown"]} etkinliği bilinmeyen' if sources else "Ölçüm yok"),
             ("Son 1 saat", value("eps_1h") + " EPS", number(m["events_1h"]) + " olay"),
             ("Son 24 saat", value("eps_24h") + " EPS", number(m["events_24h"]) + " olay"),
             ("Açık offense", number(m["open_offenses"]), "Çalışma anındaki görünür kayıtlar")]
    tiles = Table([[(p(label, "th"), p(v, "kpi"), p(sub, "note")) for label, v, sub in cards]], colWidths=[width/4]*4, hAlign="LEFT")
    tiles.setStyle(TableStyle([("BACKGROUND", (0, 0), (-1, -1), pale), ("GRID", (0, 0), (-1, -1), 1.5, colors.white),
                               ("VALIGN", (0, 0), (-1, -1), "TOP"), ("TOPPADDING", (0, 0), (-1, -1), 10), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)]))
    story.append(tiles)
    note("Ariel kayıtlarına göre ortalama EPS; anlık giriş hızını, tepe EPS'yi veya lisans ihlalini kanıtlamaz.")
    if m["reference_eps"] is not None:
        note(f'Kullanıcı referansı: {number(m["reference_eps"])} EPS; 24 saat ortalama / referans: {percent(m["reference_ratio"] * 100 if m["reference_ratio"] is not None else None)} (aynı kapsam varsayımı).')
    heading("Log kaynağı durumları", "inventory")
    labels = [("normal", "Normal"), ("warning", "Uyarı"), ("critical", "Kritik"), ("unknown", "Bilinmiyor"), ("disabled", "Devre dışı")]
    table([label for _, label in labels], [[Paragraph(f'<font color="{states[label]}"><b>{_safe(number(sources[key] if sources else None))}</b></font>', styles["body"]) for key, label in labels]])
    heading("Öncelikli aksiyonlar")
    actions = model["findings"][:3]
    if actions:
        table(["Öncelik", "Kaynak / kontrol", "Önerilen aksiyon"],
              [[decision(a["level"]), a["name"], a["action"]] for a in actions], [1, 2, 6])
    else:
        note("Öncelikli bulgu bulunmadı; veri kapsamını kontrol edin.")
    heading("Veri kapsamı ve eksik kontroller")
    missing = [(SECTIONS.get(key, key), coverage(key)) for key, s in model["coverage"]["sections"].items() if s["state"] != "complete"]
    if missing:
        table(["Kontrol", "Kapsam / gerekçe"], missing, [3, 5])
    else:
        note("İstenen kontrollerin tümü alındı.")
    if scope.get("tls_profile"):
        note("TLS: " + scope["tls_profile"])

    heading("QRadar sistem sağlığı - CPU ve RAM", "host_health")
    table(["Host", "Metrik", "Ort.", "Min.", "Maks.", "Örnek", "Son ölçüm", "Eşik uyarı/kritik", "Karar ve kontrol"],
          [[r["name"], r["label"], percent(r["avg_percent"]), percent(r["min_percent"]), percent(r["max_percent"]), number(r["samples"]), dt(r.get("last_sample")), f'%{r["warning_percent"]} / %{r["critical_percent"]}', decision(r["decision"], r["action"])] for r in m["host_health"] or []], [1.25,.8,.8,.8,.8,.65,1.5,1,3.1])
    note("Son 15 dakika; CPU = 100 - IdleCpu. RAM = SystemMemoryUsed. Minimum/maksimum gözlenen örnekler, karar ortalamaya göre. Yalnız görülen hostlar.")
    heading("Disk kapasitesi ve doluluk", "disk_health")
    disk_rows = []
    for r in m["disk_health"] or []:
        total = gibibytes(r["total_bytes"])
        if r.get("capacity_observed_at"):
            total += "\n" + ("24 saatlik arama: " if r["total_bytes"] is not None else "Yalnız son gözlenen: " + gibibytes(r.get("last_known_total_bytes")) + " ") + dt(r["capacity_observed_at"])
        disk_rows.append([r["name"], r["partition"], total, gibibytes(r["used_avg_bytes"]), gibibytes(r["estimated_free_bytes"]), percent(r["avg_percent"]), percent(r["max_percent"]), number(r["samples"]), decision(r["decision"], f'Eşik %{r["warning_percent"]} / %{r["critical_percent"]}. {r["action"]} ' + " ".join(r["reasons"]))])
    table(["Host", "Bölüm", "Toplam", "Ort. kullanılan", "Tahmini boş", "Ort. %", "Maks. %", "Örnek", "Karar ve kontrol"], disk_rows, [1.4,.75,1.3,1.1,1.1,.8,.8,.65,3.3])
    note("Son 2 saat, karar maksimum DiskUsage. Seyrek kapasite için 24 saatlik ek arama yapılabilir; 2 saatten eski kapasite güncel boş alanı hesaplatmaz. Tahmini boş alan gerçekte kullanılabilir alanla aynı olmayabilir. Yalnız tam /store ve /opt.")
    heading("High Availability (HA)", "ha_health")
    table(["Managed host", "Yapılandırma", "Birincil ID / durum", "İkincil ID / durum", "Karar ve kontrol"],
          [[f'{r["name"]}\nID {r["id"]}', r["topology"], f'{r["primary_server_id"] if r["primary_server_id"] is not None else "-"} / {r["primary_status"] or "-"}', f'{r["secondary_server_id"] if r["secondary_server_id"] is not None else "-"} / {r["secondary_status"] or "-"}', decision(r["decision"], r["action"])] for r in m["ha_health"] or []], [1.2,1.6,1.1,1.1,4])
    note("API'nin bildirdiği rol ve ilişki; replikasyon, veri tutarlılığı veya failover başarısı kanıtı değildir.")
    heading("Lisans kapasitesi", "license_pool")
    pool = m["license_pool"]
    table(["Birim", "Toplam", "Tahsis", "Tahsis edilmemiş", "Tahsis oranı", "Fazla tahsis", "Karar ve kontrol"],
          [[r["name"], number(r["total"]), number(r["allocated"]), number(r["unallocated"]), percent(r["allocation_ratio"]*100 if r["allocation_ratio"] is not None else None), "Evet" if r["overallocated"] is True else "Hayır" if r["overallocated"] is False else "-", decision(r["decision"], r["action"])] for r in pool["pools"]] if pool else [], [1,1,1,1.2,1.1,1.1,3.8], padding=5)
    note("EPS/FPM tahsisi, gerçekleşen trafik değildir. Negatif fark aşan tahsisi gösterir.")
    if pool:
        if pool["ariel_comparison_enabled"]:
            ratio = pool["ariel_24h_eps_to_pool_ratio"]
            note(f'24 saat Ariel ortalaması / EPS havuzu: {percent(ratio*100 if ratio is not None else None)} (aynı kapsam onayı varsayımı). Lisans ihlali veya tepe EPS göstergesi değildir.')
        else:
            note("Ariel / lisans karşılaştırması kapalıdır.")

    heading("24 saat - En yoğun 10 kaynak", "top_sources")
    if m["top_sources"]:
        maximum = max(r["total_events"] for r in m["top_sources"]) or 1
        table(["Kaynak", "Olay hacmi (göreli)", "Olay adedi"], [[f'{r["name"]} (ID {r["id"]})', Bar(r["total_events"]/maximum), number(r["total_events"])] for r in m["top_sources"]], [2.2,4,1.2], padding=5)
    note("En yoğun kaynakların toplamı genel olay toplamı yerine kullanılmaz.")
    offense_start = len(story)
    heading("Açık offense'ler", "offenses")
    note("Magnitude ≥ 8 yüksek öncelik olarak listelenir. Offense'ler sistem sağlığından ayrı değerlendirilir.")
    table(["Offense ID", "Magnitude", "Öncelik"], [[r["id"], number(r["magnitude"]), decision("Yüksek" if r["magnitude"] is not None and r["magnitude"] >= 8 else "-")] for r in model["offenses"] or []], [1,1,3], padding=4)
    if len(model["offenses"] or []) <= 10:
        story[offense_start:] = [KeepTogether(story[offense_start:])]
    heading("Teknik kaynak envanteri", "inventory")
    table(["ID", "Log kaynağı", "Son olay (yerel)", "Sessizlik", "Uyarı / kritik", "API durumu", "Karar", "Önerilen kontrol"],
          [[r["id"], r["name"], dt(r["last_event"]), f'{number(r["age_minutes"], 1 if r["age_minutes"] is not None and r["age_minutes"] % 1 else 0)} dk\n{r["silence"]}', f'{r["warning_minutes"]} / {r["critical_minutes"]} dk', r["api_status"] or "Bilinmiyor", decision(r["decision"]), r["action"] + " " + " ".join(r["reasons"])] for r in sorted(model["sources"] or [], key=lambda x: x["id"])], [.55,1.2,1.55,1,1.05,1,1,3.5])

    def decorate(canvas, doc):
        canvas.saveState()
        canvas.setStrokeColor(line)
        canvas.line(margin, 23, page_width-margin, 23)
        canvas.setFont("HealthRegular", 8)
        canvas.setFillColor(slate)
        canvas.drawString(margin, 12, f'QRadar Health Check | {mode} | {dt(model["generated_at"])}')
        canvas.drawRightString(page_width-margin, 12, f'Sayfa {doc.page}')
        canvas.restoreState()

    doc = SimpleDocTemplate(str(path), pagesize=(page_width, page_height), leftMargin=margin-6,
                            rightMargin=margin-6, topMargin=30, bottomMargin=35,
                            title="QRadar Health Check", author="QRadar Health Check")
    doc.build(story, onFirstPage=decorate, onLaterPages=decorate)
