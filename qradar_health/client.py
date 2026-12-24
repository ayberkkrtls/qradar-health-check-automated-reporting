"""Allowlisted HTTPS endpoints; only writes temporary Ariel SELECT searches."""
from dataclasses import dataclass
from functools import partial
import hashlib
import hmac
import http.client
import json
import re
import socket
import ssl
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import HTTPSHandler, HTTPRedirectHandler, ProxyHandler, Request, build_opener
from .collectors import Section
from .config import ConfigError, validate_url

INVENTORY = "/api/config/event_sources/log_source_management/log_sources"
OFFENSES = "/api/siem/offenses"
DEPLOYMENT_HOSTS = "/api/config/deployment/hosts"
SERVERS = "/api/system/servers"
LICENSE_POOL = "/api/config/deployment/license_pool"
LICENSE_PARAMS = {"fields": "eps(total,allocated,overallocated),fpm(total,allocated,overallocated)"}
ARIEL = "/api/ariel/searches"
QUERIES = {
    "events_1h": "SELECT SUM(eventcount) AS total_events FROM events LAST 1 HOURS",
    "events_24h": "SELECT SUM(eventcount) AS total_events FROM events LAST 24 HOURS",
    "top_sources": "SELECT logsourceid, SUM(eventcount) AS total_events FROM events GROUP BY logsourceid ORDER BY total_events DESC LIMIT 10 LAST 24 HOURS",
}
HEALTH_QUERY = (
    'SELECT Hostname AS host_name, "Metric ID" AS metric_id, AVG(Value) AS avg_value, '
    'MIN(Value) AS min_value, MAX(Value) AS max_value, MAX(starttime) AS last_event, COUNT(*) AS samples '
    'FROM events WHERE devicetype=368 AND "Metric ID" IN (\'IdleCpu\', \'SystemMemoryUsed\') '
    'GROUP BY Hostname, "Metric ID" LAST 15 MINUTES'
)
DISK_QUERY = (
    'SELECT Hostname, "Metric ID", Element, AVG(Value) AS avg_value, '
    'MIN(Value) AS min_value, MAX(Value) AS max_value, COUNT(*) AS samples '
    'FROM events WHERE devicetype=368 AND "Metric ID" IN '
    "('DiskUsage', 'DiskSpaceUsed', 'DiskSpaceTotal') "
    "AND Element IN ('/store', '/opt') "
    'GROUP BY Hostname, "Metric ID", Element ORDER BY Element, "Metric ID" LAST 2 HOURS'
)
DISK_CAPACITY_QUERY = (
    'SELECT Hostname, "Metric ID", Element, AVG(Value) AS avg_value, '
    'MIN(Value) AS min_value, MAX(Value) AS max_value, COUNT(*) AS samples, '
    'MAX(starttime) AS last_sample FROM events WHERE devicetype=368 '
    "AND \"Metric ID\"='DiskSpaceTotal' AND Element IN ('/store', '/opt') "
    'GROUP BY Hostname, "Metric ID", Element LAST 24 HOURS'
)
PARAMS = {
    INVENTORY: {"fields": "id,name,enabled,last_event_time,status(status)"},
    OFFENSES: {"fields": "id,status,magnitude,start_time", "filter": 'status="OPEN"'},
    DEPLOYMENT_HOSTS: {"fields": "id,hostname,status,primary_server_id,secondary_server_id"},
    SERVERS: {"fields": "server_id,managed_host_id,hostname,status"},
}


class APIError(Exception):
    def __init__(self, message, *, stop_searches=False):
        super().__init__(message)
        self.message = message
        self.stop_searches = stop_searches


@dataclass
class Response:
    status: int
    headers: dict
    body: bytes


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RoutedHTTPSConnection(http.client.HTTPSConnection):
    """Connect to the configured IP but authenticate the HTTPS URL hostname."""

    def __init__(self, host, *, connect_ip, expected_sha256, context, **kwargs):
        if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
            raise APIError("TLS sunucu adı ve sertifika doğrulaması zorunludur.")
        super().__init__(host, context=context, **kwargs)
        self.connect_ip = connect_ip
        self.expected_sha256 = expected_sha256.lower()
        self.tls_context = context

    def connect(self):
        if self._tunnel_host is not None:
            raise APIError("Bu bağlantıda proxy tüneli kullanılamaz.")
        raw = socket.create_connection((self.connect_ip or self.host, self.port),
                                       self.timeout, self.source_address)
        peer = None
        try:
            peer = self.tls_context.wrap_socket(raw, server_hostname=self.host)
            if self.expected_sha256:
                fingerprint = hashlib.sha256(peer.getpeercert(binary_form=True)).hexdigest()
                if not hmac.compare_digest(fingerprint, self.expected_sha256):
                    raise ssl.SSLCertVerificationError("Beklenen sertifika parmak izi eşleşmedi.")
            # Only after verified TLS and PIN may HTTP (and SEC header) be sent.
            self.sock = peer
        except BaseException:
            (peer if peer is not None else raw).close()
            raise


class RoutedHTTPSHandler(HTTPSHandler):
    def __init__(self, context, connect_ip, expected_sha256):
        super().__init__(context=context)
        self.verified_context = context
        self.connection_factory = partial(RoutedHTTPSConnection, connect_ip=connect_ip,
                                          expected_sha256=expected_sha256)

    def https_open(self, req):
        return self.do_open(self.connection_factory, req, context=self.verified_context)


class HTTPSTransport:
    def __init__(self, context, *, connect_ip="", expected_sha256=""):
        handler = RoutedHTTPSHandler(context, connect_ip, expected_sha256) if connect_ip or expected_sha256 else HTTPSHandler(context=context)
        self.opener = build_opener(ProxyHandler({}), handler, NoRedirect())

    def __call__(self, method, url, headers, timeout):
        req = Request(url, headers=headers, method=method)
        try:
            with self.opener.open(req, timeout=timeout) as response:
                return Response(response.status, {"Content-Range": response.headers.get("Content-Range", "")}, response.read())
        except HTTPError as exc:
            try:
                return Response(exc.code, {}, b"")
            finally:
                exc.close()
        except (ssl.SSLError, URLError, OSError) as exc:
            reason = exc.reason if isinstance(exc, URLError) else exc
            if isinstance(reason, ssl.SSLError):
                raise APIError("TLS sertifikası veya sunucu adı doğrulanamadı.", stop_searches=True) from None
            raise APIError("HTTPS bağlantısı başarısız veya zaman aşımına uğradı.", stop_searches=True) from None


class Client:
    def __init__(self, config, *, transport=None, sleep=time.sleep, clock=time.monotonic):
        self.config = config
        self.base_url = validate_url(config.base_url)
        if urlsplit(self.base_url).hostname.lower().rstrip(".").endswith(".invalid") and transport is None:
            raise ConfigError("Örnek adresle canlı istek yapılamaz.")
        self._token = config.token()
        self.transport = transport if transport is not None else HTTPSTransport(
            config.ssl_context(), connect_ip=config.connect_ip, expected_sha256=config.tls_peer_sha256)
        self.sleep, self.clock = sleep, clock
        self.auth_failed = False

    def _timeout(self, deadline):
        if deadline is None:
            return self.config.request_timeout_seconds
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise APIError("Ariel zaman aşımı; sunucudaki arama hâlâ çalışıyor olabilir.", stop_searches=True)
        return min(remaining, self.config.request_timeout_seconds)

    def _wait(self, seconds, deadline):
        if deadline is not None:
            seconds = min(seconds, self._timeout(deadline))
        self.sleep(seconds)

    def request(self, method, path, *, params=None, headers=None, deadline=None):
        list_ok = (method == "GET" and path in PARAMS and params == PARAMS[path]
                   and (path not in (DEPLOYMENT_HOSTS, SERVERS) or self.config.ha_enabled))
        license_ok = method == "GET" and path == LICENSE_POOL and params == LICENSE_PARAMS and self.config.license_enabled
        search_ok = method == "POST" and path == ARIEL and isinstance(params, dict) and set(params) == {"query_expression"} and (
            params["query_expression"] in QUERIES.values()
            or (self.config.health_metrics_enabled and self.config.ariel_enabled and params["query_expression"] == HEALTH_QUERY)
            or (self.config.disk_metrics_enabled and self.config.ariel_enabled and params["query_expression"] in (DISK_QUERY, DISK_CAPACITY_QUERY)))
        poll_ok = method == "GET" and re.fullmatch(r"/api/ariel/searches/[A-Za-z0-9_-]{1,128}(?:/results)?", path) and not params
        if not (list_ok or license_ok or search_ok or poll_ok):
            raise APIError("İzin verilmeyen API işlemi.")
        if self.auth_failed:
            raise APIError("Kimlik doğrulama hatası (401); yeni istek durduruldu.", stop_searches=True)
        outgoing = {"SEC": self._token, "Version": self.config.api_version, "Accept": "application/json"}
        if headers:
            if not list_ok or set(headers) != {"Range"} or not re.fullmatch(r"items=\d+-\d+", headers["Range"]):
                raise APIError("İzin verilmeyen istek başlığı.")
            outgoing.update(headers)
        url = self.base_url + path + ("?" + urlencode(params) if params else "")
        for attempt in range(3 if method == "GET" else 1):
            timeout = self._timeout(deadline)
            try:
                response = self.transport(method, url, outgoing, timeout)
            except APIError:
                raise
            except ssl.SSLError:
                raise APIError("TLS sertifikası doğrulanamadı.", stop_searches=True) from None
            except (OSError, ValueError):
                raise APIError("HTTPS bağlantısı başarısız.", stop_searches=True) from None
            status = response.status
            if status == 401:
                self.auth_failed = True
                raise APIError("Kimlik doğrulama hatası (401); yeni istek durduruldu.", stop_searches=True)
            if status == 403:
                raise APIError("Erişim yetkisi yok (403).", stop_searches=bool(poll_ok))
            if 300 <= status < 400:
                raise APIError("HTTP yönlendirmesi reddedildi.", stop_searches=True)
            if status == 429 or 500 <= status < 600:
                if method == "GET" and attempt < 2:
                    self._wait(2 ** attempt, deadline)
                    continue
                raise APIError(f"Geçici HTTP hatası ({status}); istek tamamlanamadı.", stop_searches=True)
            if not 200 <= status < 300:
                raise APIError(f"HTTP isteği başarısız ({status}).", stop_searches=not list_ok)
            if license_ok and status != 200:
                raise APIError("Lisans havuzu yanıtı tamamlanamadı.")
            self._timeout(deadline)
            try:
                body = json.loads(response.body)
            except (ValueError, UnicodeError, TypeError):
                raise APIError("API geçersiz JSON döndürdü.", stop_searches=not list_ok) from None
            return body, response.headers
        raise APIError("İstek tamamlanamadı.")

    def license_pool(self):
        try:
            body, _ = self.request("GET", LICENSE_POOL, params=LICENSE_PARAMS)
        except APIError as exc:
            return Section(reason=exc.message)
        if not isinstance(body, dict):
            return Section(reason="Lisans havuzu yanıtı geçersiz.")
        # Retain only documented numeric and boolean fields; no license keys or raw metadata.
        return Section.complete({key: {field: body[key][field] for field in ("total", "allocated", "overallocated")
                                      if field in body[key]}
                                 for key in ("eps", "fpm") if isinstance(body.get(key), dict)})

    def paginate(self, path):
        if path not in PARAMS:
            raise APIError("İzin verilmeyen liste yolu.")
        records, start, total = {}, 0, None

        def incomplete(reason):
            return Section(list(records.values()) if records else None,
                           "partial" if records else "unavailable", reason, len(records))

        for _ in range(self.config.max_pages):
            end = start + self.config.page_size - 1
            try:
                body, headers = self.request("GET", path, params=PARAMS[path], headers={"Range": f"items={start}-{end}"})
            except APIError as exc:
                return incomplete(exc.message)
            if not isinstance(body, list):
                return incomplete("Liste yanıtı geçersiz.")
            repeat = False
            id_key = "server_id" if path == SERVERS else "id"
            for row in body:
                if not isinstance(row, dict) or type(row.get(id_key)) is not int or row[id_key] <= 0:
                    repeat = True
                    continue
                ident = row[id_key]
                if ident in records:
                    repeat = True
                elif path == INVENTORY:
                    status = row.get("status")
                    records[ident] = {k: row.get(k) for k in ("id", "name", "enabled", "last_event_time")}
                    records[ident]["status"] = {"status": status.get("status")} if isinstance(status, dict) else None
                elif path == OFFENSES:
                    records[ident] = {k: row.get(k) for k in ("id", "status", "magnitude", "start_time")}
                else:
                    # Keep missing fields distinct from an explicitly null HA peer.
                    records[ident] = {k: row[k] for k in PARAMS[path]["fields"].split(",") if k in row}
            if repeat:
                return incomplete("Yinelenen veya geçersiz sayfa kaydı.")
            header = next((v for k, v in headers.items() if k.lower() == "content-range"), "")
            empty = re.fullmatch(r"items\s+\*/(\d+)", header or "")
            match = re.fullmatch(r"items\s+(\d+)-(\d+)/(\d+)", header or "")
            if empty and not body and int(empty[1]) == start and (total is None or total == start) and len(records) == start:
                return Section.complete(list(records.values()), len(records))
            if not match:
                return Section(list(records.values()) if records else None, "partial",
                               "Content-Range yok veya geçersiz; liste tamlığı doğrulanamadı.", len(records))
            first, last, current_total = map(int, match.groups())
            if total is not None and current_total != total:
                return incomplete("Sayfalama sırasında toplam kayıt sayısı değişti.")
            total = current_total
            if first != start or last < first or last > end or last >= total or last-first+1 != len(body):
                return incomplete("Content-Range ile dönen kayıtlar uyuşmuyor.")
            start = last + 1
            if start == total:
                return Section.complete(list(records.values()), len(records))
        return incomplete("Sayfa sınırına ulaşıldı.")

    def ariel(self, query):
        deadline = self.clock() + self.config.search_timeout_seconds
        body, _ = self.request("POST", ARIEL, params={"query_expression": query}, deadline=deadline)
        search_id = body.get("search_id") if isinstance(body, dict) else None
        if not isinstance(search_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", search_id):
            raise APIError("Ariel arama kimliği eksik veya geçersiz.", stop_searches=True)
        path = f"{ARIEL}/{search_id}"
        interval = 2
        while True:
            body, _ = self.request("GET", path, deadline=deadline)
            state = body.get("status") if isinstance(body, dict) else None
            if state == "COMPLETED":
                body, _ = self.request("GET", path + "/results", deadline=deadline)
                if not isinstance(body, dict) or not isinstance(body.get("events"), list):
                    raise APIError("Ariel sonuç biçimi geçersiz.", stop_searches=True)
                return body["events"]
            if state == "ERROR":
                raise APIError("Ariel araması hata ile sonlandı (ERROR).")
            if state == "CANCELED":
                raise APIError("Ariel araması iptal edildi (CANCELED).")
            if state not in ("WAIT", "EXECUTE", "SORTING"):
                raise APIError("Ariel araması beklenmeyen durumda.", stop_searches=True)
            self._wait(interval, deadline)
            interval = min(interval * 2, 10)
