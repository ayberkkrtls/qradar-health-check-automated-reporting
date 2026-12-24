"""Strict local configuration parsing; never print secrets."""
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
import os
import ipaddress
import re
import ssl
import tomllib


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Threshold:
    warning_minutes: int = 30
    critical_minutes: int = 120


@dataclass(frozen=True)
class PercentThreshold:
    warning: int = 80
    critical: int = 90


@dataclass(frozen=True)
class Config:
    label: str = "LAB"
    base_url: str = "https://qradar.example.invalid"
    api_version: str = "28.0"
    token_env: str = "QRADAR_SEC_TOKEN"
    ca_bundle: str = ""
    connect_ip: str = ""
    tls_legacy_x509: bool = False
    tls_peer_sha256: str = ""
    timezone: str = "Europe/Istanbul"
    output_dir: Path = Path("reports/live")
    ariel_enabled: bool = False
    offenses_enabled: bool = True
    page_size: int = 100
    max_pages: int = 200
    request_timeout_seconds: int = 20
    search_timeout_seconds: int = 180
    threshold: Threshold = Threshold()
    overrides: dict = field(default_factory=lambda: {106: Threshold(1560, 2880)})
    reference_eps: int | float = 0
    health_metrics_enabled: bool = False
    cpu_threshold: PercentThreshold = PercentThreshold()
    ram_threshold: PercentThreshold = PercentThreshold()
    disk_metrics_enabled: bool = False
    disk_usage_unit: str = "ratio"
    disk_threshold: PercentThreshold = PercentThreshold(85, 95)
    ha_enabled: bool = False
    license_enabled: bool = False
    license_compare_ariel: bool = False
    pdf_enabled: bool = False

    def token(self):
        value = os.environ.get(self.token_env, "")
        if not value.strip() or any(ord(c) < 32 or ord(c) > 126 for c in value):
            raise ConfigError("Token ortam değişkeni eksik veya geçersiz.")
        return value

    def ssl_context(self):
        self.validate_tls_options()
        try:
            context = ssl.create_default_context(cafile=self.ca_bundle or None)
            if self.tls_legacy_x509:
                # Compatibility only for legacy certificate structure. Still require
                # full CA chain, hostname, validity and a pinned peer before HTTP.
                context.verify_flags &= ~(ssl.VERIFY_X509_STRICT | ssl.VERIFY_X509_PARTIAL_CHAIN)
            return context
        except (OSError, ValueError):
            raise ConfigError("CA paketi okunamadı veya geçersiz.") from None

    def validate_tls_options(self):
        if self.connect_ip:
            try:
                ipaddress.ip_address(self.connect_ip)
                if "%" in self.connect_ip:
                    raise ValueError
            except ValueError:
                raise ConfigError("connect_ip geçerli bir IP adresi olmalıdır.") from None
        if self.tls_peer_sha256 and not re.fullmatch(r"[a-fA-F0-9]{64}", self.tls_peer_sha256):
            raise ConfigError("tls_peer_sha256 64 haneli SHA-256 olmalıdır.")
        if (self.connect_ip or self.tls_legacy_x509) and not (self.ca_bundle and self.tls_peer_sha256):
            raise ConfigError("IP yönlendirme veya X.509 uyumluluğu için yerel CA ve doğrulanmış sertifika parmak izi gerekir.")


def validate_url(value):
    try:
        p = urlsplit(value)
        if (p.scheme != "https" or not p.hostname or p.username is not None
                or p.password is not None or p.path not in ("", "/")
                or p.query or p.fragment or "?" in value or "#" in value
                or any(c.isspace() or c == "\\" for c in value)
                or (p.port is not None and p.port == 0)):
            raise ValueError
    except (ValueError, TypeError, AttributeError):
        raise ConfigError("base_url yalnızca HTTPS sunucu adresi olmalıdır.") from None
    return value.rstrip("/")


def _int(data, key, default, minimum=1):
    v = data.get(key, default)
    if type(v) is not int or v < minimum:
        raise ConfigError(f"{key}: geçersiz tam sayı.")
    return v


def _str(data, key, default, empty=False):
    v = data.get(key, default)
    if not isinstance(v, str) or (not empty and not v.strip()):
        raise ConfigError(f"{key}: geçersiz metin.")
    return v


def _bool(data, key, default):
    v = data.get(key, default)
    if type(v) is not bool:
        raise ConfigError(f"{key}: true veya false olmalıdır.")
    return v


def _threshold(data, default=Threshold()):
    w = _int(data, "warning_minutes", default.warning_minutes)
    c = _int(data, "critical_minutes", default.critical_minutes)
    if w >= c:
        raise ConfigError("Uyarı eşiği kritik eşikten küçük olmalıdır.")
    return Threshold(w, c)


def _percent_threshold(data, metric, default=PercentThreshold()):
    w = _int(data, f"{metric}_warning_percent", default.warning)
    c = _int(data, f"{metric}_critical_percent", default.critical)
    if not 0 < w < c <= 100:
        raise ConfigError(f"{metric}: eşikler 0 < uyarı < kritik <= 100 olmalıdır.")
    return PercentThreshold(w, c)


def load_config(path, *, check_local=True):
    try:
        with Path(path).open("rb") as f:
            data = tomllib.load(f)
        i, c, s, cap, h, rep = (data.get(k, {}) for k in ("instance", "collection", "silence", "capacity", "health", "report"))
        if not all(isinstance(v, dict) for v in (i, c, s, cap, h, rep)):
            raise ConfigError("TOML bölüm biçimi geçersiz.")
        default = Config()
        threshold = _threshold(s)
        overrides = {}
        for k, v in s.get("overrides", {}).items():
            if not k.isdecimal() or int(k) <= 0 or not isinstance(v, dict):
                raise ConfigError("Kaynak eşik anahtarı geçersiz.")
            overrides[int(k)] = _threshold(v, threshold)
        version = _str(i, "api_version", default.api_version)
        if not re.fullmatch(r"\d+\.\d+", version):
            raise ConfigError("api_version sürüm dizesi olmalıdır.")
        token_env = _str(i, "token_env", default.token_env)
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token_env):
            raise ConfigError("token_env geçersiz.")
        tz = _str(i, "timezone", default.timezone)
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            raise ConfigError("Saat dilimi bulunamadı; tzdata kurulumunu kontrol edin.") from None
        output = Path(_str(i, "output_dir", str(default.output_dir))).resolve()
        if output == Path("reports/demo").resolve() or Path("reports/demo").resolve() in output.parents:
            raise ConfigError("Canlı çıktı demo dizininden ayrı olmalıdır.")
        ref = cap.get("reference_eps", 0)
        import math
        if type(ref) not in (int, float) or not math.isfinite(ref) or ref < 0:
            raise ConfigError("reference_eps negatif veya geçersiz.")
        cfg = Config(
            label=_str(i, "label", default.label), base_url=validate_url(_str(i, "base_url", default.base_url)),
            api_version=version, token_env=token_env, ca_bundle=_str(i, "ca_bundle", "", empty=True),
            connect_ip=_str(i, "connect_ip", "", empty=True),
            tls_legacy_x509=_bool(i, "tls_legacy_x509", False),
            tls_peer_sha256=_str(i, "tls_peer_sha256", "", empty=True).lower(),
            timezone=tz, output_dir=output, ariel_enabled=_bool(c, "ariel_enabled", False),
            offenses_enabled=_bool(c, "offenses_enabled", True), page_size=_int(c, "page_size", 100),
            max_pages=_int(c, "max_pages", 200), request_timeout_seconds=_int(c, "request_timeout_seconds", 20),
            search_timeout_seconds=_int(c, "search_timeout_seconds", 180),
            threshold=threshold, overrides=overrides, reference_eps=ref,
            health_metrics_enabled=_bool(h, "enabled", False),
            cpu_threshold=_percent_threshold(h, "cpu"), ram_threshold=_percent_threshold(h, "ram"),
            disk_metrics_enabled=_bool(h, "disk_enabled", False),
            disk_usage_unit=_str(h, "disk_usage_unit", default.disk_usage_unit),
            disk_threshold=_percent_threshold(h, "disk", default.disk_threshold),
            ha_enabled=_bool(h, "ha_enabled", False),
            license_enabled=_bool(cap, "license_enabled", False),
            license_compare_ariel=_bool(cap, "license_compare_ariel", False),
            pdf_enabled=_bool(rep, "pdf_enabled", False))
        if cfg.disk_usage_unit not in ("ratio", "percent"):
            raise ConfigError("disk_usage_unit: ratio veya percent olmalıdır.")
        if (cfg.health_metrics_enabled or cfg.disk_metrics_enabled) and not cfg.ariel_enabled:
            raise ConfigError("Health Metrics için ariel_enabled = true gerekir.")
        if cfg.license_compare_ariel and not (cfg.license_enabled and cfg.ariel_enabled):
            raise ConfigError("Lisans/Ariel karşılaştırması için license_enabled ve ariel_enabled gerekir.")
        cfg.validate_tls_options()
        if check_local:
            cfg.token()
            cfg.ssl_context()
        return cfg
    except ConfigError:
        raise
    except (OSError, ValueError, TypeError, AttributeError, OverflowError):
        raise ConfigError("Ayar dosyası okunamadı veya TOML biçimi geçersiz.") from None
