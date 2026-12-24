"""Command-line entry point."""
import argparse
from datetime import datetime
from pathlib import Path
import sys
from zoneinfo import ZoneInfo

from .collectors import build_model, demo_model, collect_live
from .config import ConfigError, load_config
from .report import output_lock, publish
from .pdf_export import PDFError, check_pdf_support


class ArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        # Don't echo arbitrary arguments (they may contain accidentally pasted secrets).
        self.print_usage(sys.stderr)
        self.exit(1, "Geçersiz komut veya eksik argüman. --help ile kullanımı kontrol edin.\n")


def parser():
    p = ArgumentParser(description="QRadar Health Check & Automated Reporting")
    commands = p.add_subparsers(dest="command", required=True)
    d = commands.add_parser("demo", help="Tamamen çevrimdışı sentetik rapor")
    d.add_argument("--out", type=Path, default=Path("reports/demo"))
    d.add_argument("--pdf", action="store_true", help="İsteğe bağlı PDF raporu üret")
    c = commands.add_parser("check-config", help="Sadece yerel ayar doğrulaması")
    c.add_argument("--config", required=True, type=Path)
    r = commands.add_parser("run", help="QRadar REST API üzerinden veri toplama")
    r.add_argument("--config", required=True, type=Path)
    r.add_argument("--live", action="store_true", required=True, help="Canlı bağlantıya açık izin")
    r.add_argument("--inventory-only", action="store_true")
    r.add_argument("--pdf", action="store_true", help="İsteğe bağlı PDF raporu üret")
    g = commands.add_parser("gui", help="Yerel masaüstü arayüzünü aç")
    g.add_argument("--config", type=Path, default=None, help="İsteğe bağlı yerel TOML ayarı")
    return p


def _mode_directory(root, mode):
    marker = root / ".qradar-health-mode"
    forbidden = Path("reports/live" if mode == "demo" else "reports/demo").resolve()
    if root == forbidden or forbidden in root.parents or root in forbidden.parents:
        raise ConfigError("Demo ve canlı rapor dizinleri ayrı olmalıdır.")
    for candidate in (root, *root.parents):
        previous = candidate / marker.name
        if previous.is_file() and previous.read_text(encoding="utf-8").strip() != mode:
            raise ConfigError("Bu dizin farklı çalışma moduna ayrılmış.")
    if not marker.exists():
        marker.write_text(mode, encoding="utf-8")


def _redact(value, token, field=None):
    # Only dynamic text can contain server-echoed credentials. Keep schema enums intact.
    if isinstance(value, str) and field in ("name", "instance"):
        return value.replace(token, "[GİZLİ]")
    if isinstance(value, list):
        return [_redact(x, token, field) for x in value]
    if isinstance(value, dict):
        return {k: _redact(v, token, k) for k, v in value.items()}
    return value


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        if args.command == "gui":
            try:
                from .gui import launch
                return launch(args.config)
            except ImportError:
                print("Masaüstü arayüzü için Tkinter gerekir. Linux'ta python3-tk paketini kontrol edin.", file=sys.stderr)
                return 1
        if args.command == "demo":
            root = args.out.resolve()
            with output_lock(root):
                _mode_directory(root, "demo")
                target = publish(demo_model(), root, pdf=args.pdf)
            print(f"DEMO • Sentetik veri — {target / 'report.html'}")
            if args.pdf:
                print(f"PDF: {target / 'report.pdf'}")
            return 0
        cfg = load_config(args.config)
        pdf_requested = cfg.pdf_enabled or getattr(args, "pdf", False)
        if pdf_requested:
            check_pdf_support()
        if args.command == "check-config":
            print("Yerel ayarlar, token varlığı ve TLS güven deposu doğrulandı. Ağ isteği yapılmadı.")
            if pdf_requested:
                print("Yerel PDF bağımlılığı ve fontlar doğrulandı.")
            if cfg.tls_legacy_x509:
                print("Lab X.509 uyumluluk modu: CA zinciri, sunucu adı ve sertifika parmak izi doğrulaması zorunludur.")
            return 0
        from .client import Client
        client = Client(cfg)
        root = cfg.output_dir.resolve()
        with output_lock(root):
            _mode_directory(root, "live")
            now = datetime.now(ZoneInfo(cfg.timezone))
            sections = collect_live(client, cfg, args.inventory_only)
            model = _redact(build_model(sections, cfg, now, "live", args.inventory_only), cfg.token())
            target = publish(model, root, pdf=pdf_requested)
        status = model["coverage"]["status"]
        print(f"Rapor: {target / 'report.html'}")
        if pdf_requested:
            print(f"PDF: {target / 'report.pdf'}")
        for error in model["errors"]:
            print(f"Eksik kontrol: {error['section']} — {error['reason']}", file=sys.stderr)
        return {"complete": 0, "partial": 2, "unavailable": 1}[status]
    except PDFError as exc:
        print(f"PDF hatası: {exc} Yeni rapor yayımlanmadı.", file=sys.stderr)
    except ConfigError as exc:
        print(f"Ayar hatası: {exc}", file=sys.stderr)
    except FileExistsError:
        print("Çalışma kilidi veya çıktı dizini mevcut. Başka çalıştırma olup olmadığını kontrol edin.", file=sys.stderr)
    except (OSError, ValueError):
        print("Yerel dosya veya rapor işlemi başarısız.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
