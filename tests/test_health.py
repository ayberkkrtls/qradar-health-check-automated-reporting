import json
import os
import ssl
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from dataclasses import replace
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit, parse_qs

from qradar_health.__main__ import main
from qradar_health.checks import assess_source, total_events, source_totals, host_health, disk_health, disk_capacity_observations, ha_health, license_capacity
from qradar_health.client import Client, Response, APIError, INVENTORY, OFFENSES, ARIEL, QUERIES, HEALTH_QUERY, DISK_QUERY, DISK_CAPACITY_QUERY, NoRedirect, DEPLOYMENT_HOSTS, SERVERS, PARAMS, LICENSE_POOL, LICENSE_PARAMS
from qradar_health.collectors import DEMO_TIME, demo_model, collect_live, build_model, Section
from qradar_health.config import Config, ConfigError, load_config, validate_url
from qradar_health.report import render_html, output_lock, publish, report_staging

FAKE_TOKEN = "test-only-secret-QRadar"
NOW = DEMO_TIME

def row(ident=101, minutes=2, enabled=True, api="SUCCESS", name="Kaynak"):
    return {"id": ident, "name": name, "enabled": enabled,
            "last_event_time": int((NOW - timedelta(minutes=minutes)).timestamp()*1000) if minutes is not None else None,
            "status": {"status": api}}

def response(body=None, code=200, header=None):
    return Response(code, {"Content-Range": header} if header is not None else {}, json.dumps(body).encode())

class Fake:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
    def __call__(self, method, url, headers, timeout):
        self.calls.append((method, url, dict(headers), timeout))
        if not self.responses:
            raise AssertionError("Unexpected request")
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

class Clock:
    def __init__(self):
        self.now = 0
        self.sleeps = []
    def __call__(self):
        return self.now
    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

class ClientTests(unittest.TestCase):
    def setUp(self):
        self.env = patch.dict(os.environ, {"QRADAR_SEC_TOKEN": FAKE_TOKEN})
        self.env.start()
        self.addCleanup(self.env.stop)
    def make(self, *items, **opts):
        fake, clock = Fake(*items), Clock()
        return Client(replace(Config(), **opts), transport=fake, sleep=clock.sleep, clock=clock), fake, clock
    def test_245_sources(self):
        c,f,_ = self.make(response([row(i) for i in range(1,101)],header="items 0-99/245"),
                          response([row(i) for i in range(101,201)],header="items 100-199/245"),
                          response([row(i) for i in range(201,246)],header="items 200-244/245"))
        s=c.paginate(INVENTORY)
        self.assertEqual((s.state,s.seen),("complete",245))
        self.assertEqual([x[2]["Range"] for x in f.calls],["items=0-99","items=100-199","items=200-299"])
        self.assertEqual(f.calls[0][2]["SEC"],FAKE_TOKEN)
        self.assertEqual(f.calls[0][2]["Version"],"28.0")
        self.assertEqual(parse_qs(urlsplit(f.calls[0][1]).query)["fields"],["id,name,enabled,last_event_time,status(status)"])
    def test_next_from_returned_index(self):
        c,f,_=self.make(response([row(1)],header="items 0-0/2"),response([row(2)],header="items 1-1/2"))
        self.assertEqual(c.paginate(INVENTORY).seen,2)
        self.assertEqual(f.calls[1][2]["Range"],"items=1-100")
    def test_second_page_403(self):
        c,f,_=self.make(response([row(1)],header="items 0-0/2"),response(code=403))
        s=c.paginate(INVENTORY)
        self.assertEqual((s.state,s.seen),("partial",1))
        self.assertEqual(len(f.calls),2)
        model=build_model({"inventory":s,**{k:Section.skipped() for k in ("offenses","events_1h","events_24h","top_sources")}},Config(),NOW,"live",True)
        self.assertEqual(model["coverage"]["status"],"partial")
    def test_empty_verified_and_unverified(self):
        for header, state in [("items */0","complete"),(None,"partial")]:
            with self.subTest(header=header):
                c,_,_=self.make(response([],header=header))
                self.assertEqual(c.paginate(INVENTORY).state,state)
    def test_missing_header_with_rows(self):
        c,_,_=self.make(response([row(1)]))
        self.assertEqual(c.paginate(INVENTORY).state,"partial")
    def test_changed_total(self):
        c,_,_=self.make(response([row(1)],header="items 0-0/2"),response([row(2)],header="items 1-1/3"))
        self.assertEqual(c.paginate(INVENTORY).state,"partial")
    def test_repeated_page(self):
        c,f,_=self.make(response([row(1)],header="items 0-0/2"),response([row(1)],header="items 1-1/2"))
        s=c.paginate(INVENTORY)
        self.assertEqual((s.state,s.seen,len(f.calls)),("partial",1,2))
    def test_page_limit(self):
        c,f,_=self.make(response([row(1)],header="items 0-0/2"),max_pages=1)
        self.assertEqual(c.paginate(INVENTORY).state,"partial")
        self.assertEqual(len(f.calls),1)
    def test_bad_range(self):
        c,_,_=self.make(response([row(1)],header="items 0-9/10"))
        self.assertEqual(c.paginate(INVENTORY).state,"partial")
    def test_retry_get(self):
        c,f,clock=self.make(response(code=429), response(code=503), response([],header="items */0"))
        self.assertEqual(c.paginate(INVENTORY).state,"complete")
        self.assertEqual(clock.sleeps,[1,2])
        self.assertEqual(len(f.calls),3)
    def test_retry_limit(self):
        c,f,_=self.make(response(code=503),response(code=503),response(code=503))
        self.assertEqual(c.paginate(INVENTORY).state,"unavailable")
        self.assertEqual(len(f.calls),3)
    def test_offense_filter(self):
        c,f,_=self.make(response([],header="items */0"))
        c.paginate(OFFENSES)
        self.assertEqual(parse_qs(urlsplit(f.calls[0][1]).query)["filter"],['status="OPEN"'])
    def test_401_stops_all(self):
        c,f,_=self.make(response(FAKE_TOKEN,code=401),ariel_enabled=True)
        model=build_model(collect_live(c,c.config),c.config,NOW,"live")
        self.assertEqual(len(f.calls),1)
        self.assertEqual(model["coverage"]["status"],"unavailable")
        self.assertNotIn(FAKE_TOKEN,json.dumps(model))
    def test_tls_error(self):
        c,f,_=self.make(ssl.SSLCertVerificationError(FAKE_TOKEN))
        s=c.paginate(INVENTORY)
        self.assertIn("TLS",s.reason)
        self.assertNotIn(FAKE_TOKEN,s.reason)
        self.assertEqual(len(f.calls),1)
        ctx=Config().ssl_context()
        self.assertTrue(ctx.check_hostname)
        self.assertEqual(ctx.verify_mode,ssl.CERT_REQUIRED)
    def test_redirect_refused(self):
        c,f,_=self.make(Response(302,{"Location":"https://untrusted.invalid"},b""))
        self.assertIn("yönlendirmesi",c.paginate(INVENTORY).reason)
        self.assertEqual(len(f.calls),1)
        self.assertIsNone(NoRedirect().redirect_request(None,None,302,None,None,None))
    def test_allowlist(self):
        c,f,_=self.make()
        for method,path in [("DELETE",INVENTORY),("POST",OFFENSES),("GET","/api/other"),("GET",ARIEL+"/../offenses")]:
            with self.subTest(path=path),self.assertRaises(APIError):
                c.request(method,path)
        with self.assertRaises(APIError):
            c.ariel("SELECT * FROM events")
        self.assertFalse(f.calls)
    def test_ariel_wait_success(self):
        c,f,clock=self.make(response({"search_id":"s-1"},201),response({"status":"WAIT"}),response({"status":"EXECUTE"}),response({"status":"SORTING"}),response({"status":"COMPLETED"}),response({"events":[{"total_events":0}]}))
        self.assertEqual(c.ariel(QUERIES["events_1h"]),[{"total_events":0}])
        self.assertEqual(clock.sleeps,[2,4,8])
        self.assertEqual([x[0] for x in f.calls],["POST","GET","GET","GET","GET","GET"])
        self.assertEqual(parse_qs(urlsplit(f.calls[0][1]).query)["query_expression"],[QUERIES["events_1h"]])
        self.assertTrue(f.calls[-1][1].endswith("/s-1/results"))
    def test_ariel_terminal_states(self):
        for state, message in [("CANCELED","CANCELED"),("ERROR","ERROR"),("OTHER","beklenmeyen")]:
            with self.subTest(state=state):
                c,f,_=self.make(response({"search_id":"s"},201),response({"status":state}))
                with self.assertRaisesRegex(APIError,message):
                    c.ariel(QUERIES["events_1h"])
                self.assertEqual(len(f.calls),2)
    def test_ariel_timeout_stops_later_searches(self):
        c,f,clock=self.make(response([],header="items */0"), response({"search_id":"s"},201),response({"status":"WAIT"}), ariel_enabled=True,offenses_enabled=False,search_timeout_seconds=1)
        result=collect_live(c,c.config)
        self.assertIn("zaman aşımı",result["events_1h"].reason)
        self.assertIn("başlatılmadı",result["events_24h"].reason)
        self.assertEqual(sum(x[0]=="POST" for x in f.calls),1)
        self.assertEqual(clock.now,1)
    def test_ariel_bad_json(self):
        c,f,_=self.make(response({"search_id":"s"},201),Response(200,{},b"{invalid"))
        with self.assertRaisesRegex(APIError,"JSON"):
            c.ariel(QUERIES["events_1h"])
        self.assertEqual(len(f.calls),2)
    def test_ariel_post_no_retry(self):
        c,f,_=self.make(response(code=503))
        with self.assertRaises(APIError):
            c.ariel(QUERIES["events_1h"])
        self.assertEqual(len(f.calls),1)
    def test_ariel_bad_search_id(self):
        c,f,_=self.make(response({"search_id":"../evil"},201))
        with self.assertRaises(APIError):
            c.ariel(QUERIES["events_1h"])
        self.assertEqual(len(f.calls),1)
    def test_inventory_only(self):
        c,f,_=self.make(response([row(1)],header="items 0-0/1"),ariel_enabled=True)
        model=build_model(collect_live(c,c.config,True),c.config,NOW,"live",True)
        self.assertEqual(len(f.calls),1)
        self.assertIsNone(model["metrics"]["open_offenses"])
        self.assertEqual(model["coverage"]["status"],"complete")
        self.assertIn("Bu çalıştırmada istenmedi",render_html(model))
    def test_full_live_mock(self):
        items=[response([row(101)],header="items 0-0/1"),response([{"id":1,"status":"OPEN","magnitude":9},{"id":2,"status":"CLOSED","magnitude":10}],header="items 0-1/2")]
        for result in [[{"total_events":3600000}],[{"total_events":69120000}],[{"logsourceid":101,"total_events":50000000}]]:
            items += [response({"search_id":"s"},201),response({"status":"COMPLETED"}),response({"events":result})]
        c,f,_=self.make(*items,ariel_enabled=True)
        m=build_model(collect_live(c,c.config),c.config,NOW,"live")
        self.assertEqual(m["coverage"]["status"],"complete")
        self.assertEqual((m["metrics"]["eps_1h"],m["metrics"]["eps_24h"],m["metrics"]["open_offenses"]),(1000,800,1))
        self.assertEqual(sum(x[0]=="POST" for x in f.calls),3)
    def test_partial_preserves_critical_and_does_not_invent_zeros(self):
        c,_,_=self.make(response([row(103,180)],header="items 0-0/2"),response(code=403),response(code=403))
        m=build_model(collect_live(c,c.config),c.config,NOW,"live")
        self.assertEqual(m["scope"]["health"],"Kritik")
        self.assertEqual(m["coverage"]["status"],"partial")
        self.assertEqual(m["metrics"]["sources"]["critical"],1)
        self.assertIsNone(m["metrics"]["open_offenses"])
        self.assertIn("Kısmi veri",render_html(m))

class RuleTests(unittest.TestCase):
    def test_boundaries(self):
        for minutes,label in [(29,"Normal"),(30,"Uyarı"),(119,"Uyarı"),(120,"Kritik")]:
            with self.subTest(minutes=minutes):
                self.assertEqual(assess_source(row(minutes=minutes),Config(),NOW)["decision"],label)
    def test_daily_override(self):
        self.assertEqual(assess_source(row(106,600),Config(),NOW)["decision"],"Normal")
        self.assertEqual(assess_source(row(106,1560),Config(),NOW)["decision"],"Uyarı")
        self.assertEqual(assess_source(row(106,2880),Config(),NOW)["decision"],"Kritik")
    def test_disabled(self):
        self.assertEqual(assess_source(row(minutes=500,enabled=False,api="ERROR"),Config(),NOW)["decision"],"Devre dışı")
    def test_missing_and_future(self):
        for minutes in [None,-1]:
            s=assess_source(row(minutes=minutes),Config(),NOW)
            self.assertEqual(s["decision"],"Bilinmiyor")
            self.assertIsNone(s["age_minutes"])
        self.assertIn("saatini",s["action"])
    def test_invalid_times(self):
        for invalid in [0,-1,"bad",True,10**1000]:
            r=row()
            r["last_event_time"]=invalid
            self.assertEqual(assess_source(r,Config(),NOW)["decision"],"Bilinmiyor")
    def test_api_error_recent_and_double(self):
        for minutes in [2,180,None]:
            s=assess_source(row(minutes=minutes,api="ERROR"),Config(),NOW)
            self.assertEqual(s["decision"],"Kritik")
            self.assertIn("API durumu ERROR.",s["reasons"])
        self.assertEqual(assess_source(row(minutes=2,api="WARN"),Config(),NOW)["decision"],"Uyarı")
    def test_api_missing_does_not_look_green(self):
        self.assertEqual(assess_source(row(api=None),Config(),NOW)["decision"],"Bilinmiyor")
        self.assertEqual(assess_source(row(minutes=180,api=None),Config(),NOW)["decision"],"Kritik")
        self.assertIsNone(assess_source(row(enabled=None),Config(),NOW)["enabled"])
    def test_null_and_zero(self):
        for value in [None,[],[{"total_events":None}],[{"total_events":"0"}]]:
            self.assertIsNone(total_events(value))
        self.assertEqual(total_events([{"total_events":0}]),0)
        self.assertIsNone(source_totals([],{}))
        self.assertEqual(source_totals([{"logsourceid":42,"total_events":0}],{})[0]["total_events"],0)
    def test_model_null_vs_zero(self):
        sections={"inventory":Section.complete([]),"offenses":Section.skipped(),
                  "events_1h":Section.complete([{"total_events":None}]),
                  "events_24h":Section.complete([{"total_events":0}]),
                  "top_sources":Section.skipped()}
        m=build_model(sections,Config(reference_eps=1000),NOW,"live")
        self.assertIsNone(m["metrics"]["eps_1h"])
        self.assertEqual(m["metrics"]["eps_24h"],0)
        self.assertEqual(m["metrics"]["reference_ratio"],0)
        self.assertEqual(m["coverage"]["status"],"partial")
        self.assertTrue(m["coverage"]["sections"]["events_1h"]["reason"])

class DemoTests(unittest.TestCase):
    def test_offline_demo_values_and_html(self):
        with tempfile.TemporaryDirectory() as folder, patch("socket.create_connection",side_effect=AssertionError("network disabled")),patch("socket.socket.connect",side_effect=AssertionError("network disabled")),patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}),redirect_stdout(StringIO()):
            self.assertEqual(main(["demo","--out",folder]),0)
            m=json.loads((Path(folder)/"report.json").read_text(encoding="utf-8"))
            h=(Path(folder)/"report.html").read_text(encoding="utf-8")
        self.assertEqual(m["mode"],"demo")
        self.assertEqual(m["generated_at"],"2026-12-21T09:00:00+03:00")
        self.assertEqual(m["metrics"]["sources"],dict(total=6,enabled=5,enabled_unknown=0,normal=2,warning=1,critical=1,unknown=1,disabled=1))
        self.assertEqual([m["metrics"][x] for x in ["events_1h","events_24h","eps_1h","eps_24h","open_offenses"]],[3600000,69120000,1000,800,3])
        self.assertEqual(m["metrics"]["high_magnitude_offenses"],[{"id":201,"magnitude":9}])
        self.assertEqual(m["findings"][0]["id"],103)
        self.assertIn("Son olay 06.00'da alındı. Sessizlik 180 dakika, kritik eşik 120 dakika.",m["findings"][0]["action"])
        for text in ["DEMO • Sentetik veri","3.600.000","69.120.000","1.000","800","DB-AUDIT","Devre dışı","Bilinmiyor","Magnitude 9","Ariel kayıtlarına göre ortalama EPS"]:
            self.assertIn(text,h)
        self.assertNotIn(FAKE_TOKEN,h)
        self.assertNotIn("<script",h)
    def test_escape(self):
        m=demo_model()
        m["sources"][0]["name"]="<script>alert(1)</script>"
        h=render_html(m)
        self.assertNotIn("<script>",h)
        self.assertIn("&lt;script&gt;",h)
    def test_lock(self):
        with tempfile.TemporaryDirectory() as folder,output_lock(folder):
            with self.assertRaises(FileExistsError):
                with output_lock(folder):
                    pass
    def test_live_publish(self):
        with tempfile.TemporaryDirectory() as folder,output_lock(folder):
            m=demo_model()
            m["mode"]="live"
            target=publish(m,folder)
            self.assertEqual(target.parent,Path(folder))
            self.assertEqual(target.name,"2026-12-21_09-00-00")
            self.assertTrue((target/"report.html").is_file())
            self.assertTrue((target/"report.json").is_file())
            self.assertFalse(list(Path(folder).glob(".stage-*")))
            second=publish(m,folder)
            self.assertEqual(second.name,"2026-12-21_09-00-00_02")
            self.assertTrue((target/"report.html").is_file())
            self.assertEqual(json.loads((second/"report.json").read_text(encoding="utf-8"))["generated_at"],m["generated_at"])
    def test_report_stage_mode_and_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            with patch("qradar_health.report.os.mkdir",wraps=os.mkdir) as mkdir:
                with report_staging(root) as stage:
                    (stage/"report.html").write_text("sentetik",encoding="utf-8")
                    (stage/"report.json").write_text("{}",encoding="utf-8")
                    self.assertEqual(stage.parent,root)
                    self.assertTrue(stage.name.startswith(".stage-"))
                calls=[c for c in mkdir.call_args_list if Path(c.args[0]).name.startswith(".stage-")]
                self.assertEqual(len(calls),1)
                self.assertEqual(calls[0].args[1],0o777 if os.name=="nt" else 0o700)
                self.assertFalse(stage.exists())

    def test_publish_failure_does_not_leave_live_report(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            model=demo_model()
            model["mode"]="live"
            with patch("qradar_health.report.os.fsync",side_effect=OSError("mock failure")):
                with self.assertRaises(OSError):
                    publish(model,root)
            self.assertEqual(list(root.iterdir()),[])
    def test_packaged_fixture_matches(self):
        self.assertEqual(Path("fixtures/demo.json").read_bytes(),Path("qradar_health/demo.json").read_bytes())
    def test_secret_echo_redacted(self):
        from qradar_health.__main__ import _redact
        m=demo_model()
        m["sources"][0]["name"]=FAKE_TOKEN
        m["scope"]["instance"]=FAKE_TOKEN
        m=_redact(m,FAKE_TOKEN)
        self.assertNotIn(FAKE_TOKEN,render_html(m))
        self.assertNotIn(FAKE_TOKEN,json.dumps(m))
    def test_html_structure(self):
        from html.parser import HTMLParser
        tags, externals = [], []
        class Inspector(HTMLParser):
            def handle_starttag(self, tag, attrs):
                tags.append(tag)
                externals.extend(v for k,v in attrs if k in ("href","src") and v and v.startswith(("https:","http:","//")))
        html=render_html(demo_model())
        inspector=Inspector()
        inspector.feed(html)
        inspector.close()
        self.assertEqual(tags.count("table"),6)
        self.assertEqual(tags.count("tr"),22)
        self.assertNotIn("script",tags)
        self.assertEqual(externals,[])
        self.assertIn("@page{size:A4 landscape",html)

class ConfigTests(unittest.TestCase):
    def test_url_rejects_extra(self):
        for url in ["http://example.test","https://user@host","https://host/api","https://host?q=x","https://host#x","https://host?","https://host\\evil"]:
            with self.subTest(url=url),self.assertRaises(ConfigError):
                validate_url(url)
    def test_local_config(self):
        with patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo),patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}),patch("socket.create_connection",side_effect=AssertionError("network disabled")),redirect_stdout(StringIO()) as out:
            self.assertEqual(main(["check-config","--config","config/lab.example.toml"]),0)
            self.assertNotIn(FAKE_TOKEN,out.getvalue())
    def test_invalid_threshold_and_version(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        for text in [example.replace("warning_minutes = 30","warning_minutes = 120"),example.replace('"28.0"',"28.0"),example.replace("page_size = 100","page_size = 0")]:
            with tempfile.TemporaryDirectory() as folder,patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo):
                p=Path(folder)/"test.toml"
                p.write_text(text,encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config(p,check_local=False)
    def test_example_no_real_connection(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            with self.assertRaises(ConfigError):
                Client(Config())
    def test_missing_token(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":""}):
            with self.assertRaises(ConfigError):
                Config().token()
    def test_missing_ca(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ConfigError):
                replace(Config(),ca_bundle=str(Path(folder)/"absent.pem")).ssl_context()
    def test_run_requires_explicit_live(self):
        with self.assertRaises(SystemExit) as exc, redirect_stderr(StringIO()):
            main(["run","--config","config/lab.example.toml"])
        self.assertEqual(exc.exception.code,1)

    def test_legacy_requires_ca_and_verified_pin(self):
        for cfg in (replace(Config(),tls_legacy_x509=True),
                    replace(Config(),connect_ip="192.0.2.1"),
                    replace(Config(),connect_ip="not-an-ip",ca_bundle="ca.pem",tls_peer_sha256="a"*64),
                    replace(Config(),ca_bundle="ca.pem",tls_peer_sha256="invalid")):
            with self.subTest(cfg=cfg),self.assertRaises(ConfigError):
                cfg.validate_tls_options()

    def test_legacy_context_keeps_required_validation(self):
        ctx=ssl.create_default_context()
        cfg=replace(Config(),ca_bundle="ca.pem",tls_legacy_x509=True,tls_peer_sha256="a"*64)
        with patch("qradar_health.config.ssl.create_default_context",return_value=ctx):
            actual=cfg.ssl_context()
        self.assertTrue(actual.check_hostname)
        self.assertEqual(actual.verify_mode,ssl.CERT_REQUIRED)
        self.assertFalse(actual.verify_flags & ssl.VERIFY_X509_STRICT)
        self.assertFalse(actual.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN)

    def test_routed_connection_cert_name_and_pin(self):
        from unittest.mock import Mock
        from hashlib import sha256
        from qradar_health.client import RoutedHTTPSConnection
        ctx=ssl.create_default_context()
        raw, peer=Mock(),Mock()
        peer.getpeercert.return_value=b"synthetic-server-cert"
        pin=sha256(b"synthetic-server-cert").hexdigest()
        for value,match in ((pin,True),("f"*64,False)):
            with self.subTest(match=match),patch("qradar_health.client.socket.create_connection",return_value=raw) as create,patch.object(ssl.SSLContext,"wrap_socket",return_value=peer) as wrap:
                connection=RoutedHTTPSConnection("qradar.example.test:8443",connect_ip="192.0.2.1",expected_sha256=value,context=ctx,timeout=5)
                if match:
                    connection.connect()
                    self.assertIs(connection.sock,peer)
                else:
                    with self.assertRaises(ssl.SSLCertVerificationError):
                        connection.connect()
                    self.assertIsNone(connection.sock)
                    peer.close.assert_called()
                create.assert_called_once_with(("192.0.2.1",8443),5,None)
                wrap.assert_called_once_with(raw,server_hostname="qradar.example.test")

class HostHealthTests(unittest.TestCase):
    @staticmethod
    def metric(metric_id, avg, low=None, high=None, host="DEMO-HOST", samples=24.0):
        return {"Hostname":host, "Metric ID":metric_id, "Element":"N/A",
                "avg_value":avg, "min_value":avg if low is None else low,
                "max_value":avg if high is None else high, "samples":samples}

    def test_cpu_inverse_and_limits(self):
        result, complete = host_health([self.metric("IdleCpu", 20, 5, 40), self.metric("SystemMemoryUsed", 90)], Config())
        self.assertTrue(complete)
        cpu, ram = result
        self.assertEqual((cpu["avg_percent"],cpu["min_percent"],cpu["max_percent"]),(80,60,95))
        self.assertEqual((cpu["decision"],ram["decision"]),("Uyarı","Kritik"))
        self.assertEqual(cpu["samples"],24)

    def test_explicit_aliases_and_last_sample(self):
        timestamp=float((NOW-timedelta(minutes=1)).timestamp()*1000)
        raw=[{"host_name":"HOST-A","metric_id":metric,"avg_value":value,"min_value":value,
              "max_value":value,"samples":12.0,"last_event":timestamp}
             for metric,value in [("IdleCpu",95),("SystemMemoryUsed",72)]]
        result,complete=host_health(raw,Config(),NOW)
        self.assertTrue(complete)
        self.assertEqual(result[0]["avg_percent"],5)
        self.assertEqual(result[1]["last_sample"],(NOW-timedelta(minutes=1)).isoformat())
        raw[0]["last_event"]="invalid"
        result,_=host_health(raw,Config(),NOW)
        self.assertIsNone(result[0]["last_sample"])
        self.assertNotIn("Element",HEALTH_QUERY)
        self.assertIn("MAX(starttime) AS last_event",HEALTH_QUERY)

    def test_health_empty_vs_invalid_group_reason(self):
        def model_for(value):
            sections={"inventory":Section.complete([row()]),"offenses":Section.skipped(),
                      "events_1h":Section.skipped(),"events_24h":Section.skipped(),"top_sources":Section.skipped(),
                      "host_health":Section.complete(value)}
            return build_model(sections,Config(),NOW,"live")
        empty=model_for([])
        invalid=model_for([{"unexpected":FAKE_TOKEN}])
        self.assertIn("boş sonuç",empty["coverage"]["sections"]["host_health"]["reason"])
        self.assertIn("1 grup",invalid["coverage"]["sections"]["host_health"]["reason"])
        self.assertNotIn(FAKE_TOKEN,json.dumps(invalid))

    def test_normal_average_with_high_peak_and_zero(self):
        result, complete = host_health([self.metric("IdleCpu", 100),self.metric("SystemMemoryUsed", 79, 50, 99)], Config())
        self.assertTrue(complete)
        self.assertEqual(result[0]["avg_percent"],0)
        self.assertEqual(result[1]["decision"],"Normal")
        self.assertEqual(result[1]["max_percent"],99)

    def test_each_host_missing_or_duplicate_is_unknown(self):
        rows=[self.metric("IdleCpu", 12, host="a"), self.metric("IdleCpu", 60, host="b"),
              self.metric("IdleCpu", 20, host="b"),self.metric("SystemMemoryUsed", 95, host="b")]
        result, complete=host_health(rows,Config())
        self.assertFalse(complete)
        self.assertEqual([m["decision"] for m in result],["Uyarı","Bilinmiyor","Bilinmiyor","Kritik"])
        self.assertIsNone(result[2]["avg_percent"])

    def test_invalid_null_nan_types_and_sample_counts(self):
        for key, values in [("avg_value",[None, float("nan"), 101, -1, "80", True]),
                            ("samples",[0, -1, 2.5, "24", None]),
                            ("min_value",[90]),("max_value",[70])]:
            for val in values:
                with self.subTest(key=key,val=val):
                    bad=self.metric("SystemMemoryUsed",80)
                    bad[key]=val
                    result, complete=host_health([bad,self.metric("IdleCpu",94)],Config())
                    self.assertFalse(complete)
                    self.assertIsNone(result[1]["avg_percent"])

    def test_empty_or_failed_response_and_partial_critical(self):
        for sec in [Section.complete([]), Section(reason="Ariel hatası")]:
            sections={"inventory":Section.complete([row()]),"offenses":Section.skipped(),
                      "events_1h":Section.skipped(),"events_24h":Section.skipped(),
                      "top_sources":Section.skipped(),"host_health":sec}
            model=build_model(sections,Config(),NOW,"live")
            self.assertEqual(model["coverage"]["status"],"partial")
            self.assertEqual(model["scope"]["health"],"Bilinmiyor")
            self.assertIn("Veri yok",render_html(model))
        sections["host_health"]=Section.complete([self.metric("SystemMemoryUsed",95)])
        model=build_model(sections,Config(),NOW,"live")
        self.assertEqual(model["coverage"]["sections"]["host_health"]["state"],"partial")
        self.assertEqual(model["scope"]["health"],"Kritik")
        self.assertEqual(model["findings"][0]["level"],"Kritik")

    def test_demo_host_html_and_secret_escape(self):
        from qradar_health.__main__ import _redact
        model=demo_model()
        metrics=model["metrics"]["host_health"]
        self.assertEqual([m["avg_percent"] for m in metrics],[35,83])
        self.assertEqual(model["findings"][0]["id"],103)
        html=render_html(model)
        for value in ("QRadar sistem sağlığı","DEMO-CONSOLE","%35,00","%83,00","%80 / %90"):
            self.assertIn(value,html)
        metrics[0]["name"]="<script>"+FAKE_TOKEN+"</script>"
        html=render_html(_redact(model,FAKE_TOKEN))
        self.assertNotIn("<script>",html)
        self.assertNotIn(FAKE_TOKEN,html)
        self.assertIn("&lt;script&gt;",html)

    def test_query_disabled_and_enabled(self):
        with patch.dict(os.environ, {"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            fake=Fake()
            c=Client(Config(ariel_enabled=True),transport=fake)
            with self.assertRaises(APIError):
                c.ariel(HEALTH_QUERY)
            self.assertFalse(fake.calls)
            cfg=Config(ariel_enabled=True,health_metrics_enabled=True,offenses_enabled=False)
            items=[response([row()],header="items 0-0/1")]
            for result in [[{"total_events":3600}],[{"total_events":86400}],
                           [{"logsourceid":101,"total_events":86400}],
                           [self.metric("IdleCpu",95),self.metric("SystemMemoryUsed",72)]]:
                items.extend([response({"search_id":"s"},201),response({"status":"COMPLETED"}),response({"events":result})])
            fake=Fake(*items)
            c=Client(cfg,transport=fake)
            model=build_model(collect_live(c,cfg),cfg,NOW,"live")
            self.assertEqual(model["coverage"]["status"],"complete")
            posts=[parse_qs(urlsplit(call[1]).query)["query_expression"][0] for call in fake.calls if call[0]=="POST"]
            self.assertEqual(posts,[*QUERIES.values(),HEALTH_QUERY])
            self.assertEqual(model["metrics"]["host_health"][0]["avg_percent"],5)

    def test_inventory_only_and_timeout_skip_host_query(self):
        cfg=Config(ariel_enabled=True,health_metrics_enabled=True,offenses_enabled=False,search_timeout_seconds=1)
        with patch.dict(os.environ, {"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            fake=Fake(response([],header="items */0"))
            c=Client(cfg,transport=fake)
            self.assertEqual(collect_live(c,cfg,True)["host_health"].state,"skipped")
            self.assertEqual(len(fake.calls),1)
            clock=Clock()
            fake=Fake(response([],header="items */0"),response({"search_id":"s"},201),response({"status":"WAIT"}))
            c=Client(cfg,transport=fake,clock=clock,sleep=clock.sleep)
            self.assertIn("başlatılmadı",collect_live(c,cfg)["host_health"].reason)
            self.assertEqual(sum(x[0]=="POST" for x in fake.calls),1)

    def test_config_thresholds_and_ariel_dependency(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder,patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo):
            path=Path(folder)/"test.toml"
            path.write_text(example.replace("ariel_enabled = false","ariel_enabled = true").replace("enabled = false\ncpu_warning","enabled = true\ncpu_warning").replace("cpu_warning_percent = 80","cpu_warning_percent = 70"),encoding="utf-8")
            cfg=load_config(path,check_local=False)
            self.assertTrue(cfg.health_metrics_enabled)
            self.assertEqual(cfg.cpu_threshold.warning,70)
            for bad in [example.replace("enabled = false\ncpu_warning","enabled = true\ncpu_warning"),
                        example.replace("cpu_warning_percent = 80","cpu_warning_percent = 90"),
                        example.replace("ram_critical_percent = 90","ram_critical_percent = 101")]:
                path.write_text(bad,encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config(path,check_local=False)


class DiskHealthTests(unittest.TestCase):
    @staticmethod
    def metric(metric_id, value, partition="/opt", host="DEMO-HOST", low=None, high=None, samples=24.0):
        return {"Hostname":host,"Metric ID":metric_id,"Element":partition,"avg_value":value,
                "min_value":value if low is None else low,"max_value":value if high is None else high,
                "samples":samples}

    def disk(self, partition="/opt", ratio=.32, used=320, total=1000):
        return [self.metric("DiskUsage",ratio,partition),
                self.metric("DiskSpaceUsed",used,partition),
                self.metric("DiskSpaceTotal",total,partition,samples=1)]

    def test_ratio_capacity_and_missing_store(self):
        rows=self.disk()
        rows[0]["avg_value"]=.32000000000000006
        metrics,complete=disk_health(rows,Config())
        self.assertFalse(complete)
        store,opt=metrics
        self.assertEqual(store["partition"],"/store")
        self.assertEqual(store["decision"],"Bilinmiyor")
        self.assertIsNone(store["avg_percent"])
        self.assertEqual((opt["total_bytes"],opt["used_avg_bytes"],opt["estimated_free_bytes"]),(1000,320,680))
        self.assertEqual(opt["avg_percent"],32)
        self.assertEqual(opt["byte_usage_percent"],32)
        self.assertEqual(opt["decision"],"Normal")

    def capacity(self, minutes=60, **changes):
        result = self.metric("DiskSpaceTotal", 1000, samples=1)
        result["last_sample"] = int((NOW - timedelta(minutes=minutes)).timestamp()*1000)
        result.update(changes)
        return result

    def test_sparse_capacity_recent_and_stale(self):
        for minutes, expected in ((60, 1000), (120, 1000), (121, None), (1440, None)):
            with self.subTest(minutes=minutes):
                capacity, valid = disk_capacity_observations([self.capacity(minutes)], NOW)
                self.assertTrue(valid)
                disks, complete = disk_health(self.disk()[:2], Config(), capacity_observations=capacity)
                opt = disks[1]
                self.assertFalse(complete)  # /store is still missing.
                self.assertEqual(opt["total_bytes"], expected)
                self.assertEqual(opt["last_known_total_bytes"], 1000)
                self.assertEqual(opt["capacity_search_minutes"], 1440)
                self.assertEqual(opt["estimated_free_bytes"], 680 if expected else None)
                self.assertEqual(opt["decision"], "Normal" if expected else "Bilinmiyor")

    def test_sparse_capacity_invalid_or_conflicting(self):
        cases = ([self.capacity(-1)], [self.capacity(1441)], [self.capacity(last_sample=None)],
                 [self.capacity(max_value=1100)], [self.capacity(Element="/store/docker-data")],
                 [self.capacity(), self.capacity()])
        for rows in cases:
            with self.subTest(rows=rows):
                cap, valid = disk_capacity_observations(rows, NOW)
                self.assertFalse(valid)
                self.assertEqual(cap, {})
        cap, _ = disk_capacity_observations([self.capacity()], NOW)
        rows = self.disk()
        rows[2]["max_value"] = 1100
        self.assertIsNone(disk_health(rows, Config(), capacity_observations=cap)[0][1]["total_bytes"])

    def test_sparse_capacity_query_and_html(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(ariel_enabled=True,disk_metrics_enabled=True,offenses_enabled=False)
            base=[response([row()],header="items 0-0/1")]
            for result in [[{"total_events":3600}],[{"total_events":86400}],
                           [{"logsourceid":101,"total_events":86400}],self.disk()[:2], [self.capacity(180)]]:
                base.extend([response({"search_id":"s"},201),response({"status":"COMPLETED"}),response({"events":result})])
            fake=Fake(*base)
            model=build_model(collect_live(Client(cfg,transport=fake),cfg),cfg,NOW,"live")
            queries=[parse_qs(urlsplit(call[1]).query)["query_expression"][0] for call in fake.calls if call[0]=="POST"]
            self.assertEqual(queries,[*QUERIES.values(),DISK_QUERY,DISK_CAPACITY_QUERY])
            self.assertEqual(model["coverage"]["sections"]["disk_capacity"]["state"],"complete")
            self.assertEqual(model["coverage"]["status"],"partial")
            self.assertIn("Yalnız son gözlenen",render_html(model))
            self.assertIsNone(model["metrics"]["disk_health"][1]["estimated_free_bytes"])
            blocked=Fake()
            with self.assertRaises(APIError):
                Client(Config(ariel_enabled=True),transport=blocked).ariel(DISK_CAPACITY_QUERY)
            self.assertEqual(blocked.calls,[])

    def test_sparse_capacity_permission_error_retains_usage(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(ariel_enabled=True,disk_metrics_enabled=True,offenses_enabled=False)
            base=[response([row()],header="items 0-0/1")]
            for result in [[{"total_events":3600}],[{"total_events":86400}],
                           [{"logsourceid":101,"total_events":86400}],self.disk(ratio=.96)[:2]]:
                base.extend([response({"search_id":"s"},201),response({"status":"COMPLETED"}),response({"events":result})])
            base.append(response({"ignored":FAKE_TOKEN},403))
            fake=Fake(*base)
            model=build_model(collect_live(Client(cfg,transport=fake),cfg),cfg,NOW,"live")
            self.assertEqual(sum(call[0]=="POST" for call in fake.calls),5)
            self.assertEqual(model["coverage"]["sections"]["disk_capacity"]["state"],"unavailable")
            self.assertEqual(model["metrics"]["disk_health"][1]["decision"],"Kritik")
            self.assertNotIn(FAKE_TOKEN,json.dumps(model))

    def test_sparse_capacity_not_requested_for_demo(self):
        report=demo_model()
        self.assertEqual(report["coverage"]["status"],"complete")
        self.assertNotIn("disk_capacity",report["coverage"]["sections"])

    def test_peak_thresholds_and_percent_unit(self):
        for high,decision in [(84.99,"Normal"),(85,"Uyarı"),(94.99,"Uyarı"),(95,"Kritik")]:
            with self.subTest(high=high):
                rows=self.disk("/store",ratio=80,used=800)+self.disk(ratio=32)
                rows[0]["max_value"]=high
                result,complete=disk_health(rows,Config(disk_usage_unit="percent"))
                self.assertTrue(complete)
                self.assertEqual(result[0]["decision"],decision)
                self.assertEqual(result[0]["max_percent"],high)

    def test_exact_mount_and_observed_hosts(self):
        rows=self.disk("/store/docker-data/overlay")+self.disk("/storetmp")+self.disk()
        result,complete=disk_health(rows,Config(),["OTHER-HOST"])
        self.assertFalse(complete)
        self.assertEqual(len(result),4)
        self.assertEqual([r["partition"] for r in result],["/store","/opt","/store","/opt"])
        self.assertIsNone(result[0]["avg_percent"])
        self.assertEqual(result[1]["avg_percent"],32)
        self.assertEqual(result[2]["decision"],"Bilinmiyor")

    def test_zero_vs_missing_and_capacity_change(self):
        rows=self.disk("/store",ratio=0,used=0)+self.disk()
        result,complete=disk_health(rows,Config())
        self.assertTrue(complete)
        self.assertEqual(result[0]["estimated_free_bytes"],1000)
        self.assertEqual(result[0]["avg_percent"],0)
        rows[2]["max_value"]=1100
        result,complete=disk_health(rows,Config())
        self.assertFalse(complete)
        self.assertIsNone(result[0]["total_bytes"])
        self.assertIsNone(result[0]["estimated_free_bytes"])
        self.assertEqual(result[0]["decision"],"Bilinmiyor")

    def test_invalid_duplicates_and_preserve_critical(self):
        rows=self.disk("/store",ratio=.96,used=1200)+self.disk()
        rows.append(self.metric("DiskUsage",.12))
        result,complete=disk_health(rows,Config())
        self.assertFalse(complete)
        self.assertEqual(result[0]["decision"],"Kritik")
        self.assertIsNone(result[0]["estimated_free_bytes"])
        self.assertIsNone(result[0]["used_avg_bytes"])
        self.assertIsNone(result[1]["avg_percent"])
        for value in (None,True,"0.32",float("nan"),1.1,-.01):
            with self.subTest(value=value):
                result,complete=disk_health([self.metric("DiskUsage",value)],Config())
                self.assertFalse(complete)
                self.assertIsNone(result[1]["avg_percent"])

    def test_partial_model_html(self):
        sections={"inventory":Section.complete([row()]),"offenses":Section.skipped(),
                  "events_1h":Section.skipped(),"events_24h":Section.skipped(),"top_sources":Section.skipped(),
                  "disk_health":Section.complete(self.disk())}
        model=build_model(sections,Config(),NOW,"live")
        self.assertEqual(model["coverage"]["status"],"partial")
        self.assertEqual(model["scope"]["health"],"Bilinmiyor")
        html=render_html(model)
        for value in ("Disk kapasitesi ve doluluk","/store","/opt","%32,00","Bilinmiyor","Tahmini boş"):
            self.assertIn(value,html)
        model["metrics"]["disk_health"][1]["name"]="<script>"+FAKE_TOKEN+"</script>"
        from qradar_health.__main__ import _redact
        html=render_html(_redact(model,FAKE_TOKEN))
        self.assertNotIn("<script>",html)
        self.assertNotIn(FAKE_TOKEN,html)

    def test_unavailable_keeps_expected_observed_host(self):
        sections={"inventory":Section.complete([row()]),"offenses":Section.skipped(),
                  "events_1h":Section.skipped(),"events_24h":Section.skipped(),"top_sources":Section.skipped(),
                  "host_health":Section.complete([HostHealthTests.metric("IdleCpu",90),HostHealthTests.metric("SystemMemoryUsed",50)]),
                  "disk_health":Section(reason="Ariel hatası")}
        model=build_model(sections,Config(),NOW,"live")
        self.assertEqual(model["coverage"]["sections"]["disk_health"]["state"],"unavailable")
        self.assertEqual(len(model["metrics"]["disk_health"]),2)
        self.assertTrue(all(r["decision"]=="Bilinmiyor" for r in model["metrics"]["disk_health"]))

    def test_disk_allowlist_and_full_mock(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            fake=Fake()
            c=Client(Config(ariel_enabled=True),transport=fake)
            with self.assertRaises(APIError):
                c.ariel(DISK_QUERY)
            self.assertEqual(fake.calls,[])
            cfg=Config(ariel_enabled=True,disk_metrics_enabled=True,offenses_enabled=False)
            items=[response([row()],header="items 0-0/1")]
            for result in [[{"total_events":3600}],[{"total_events":86400}],
                           [{"logsourceid":101,"total_events":86400}],self.disk()]:
                items.extend([response({"search_id":"s"},201),response({"status":"COMPLETED"}),response({"events":result})])
            fake=Fake(*items)
            c=Client(cfg,transport=fake)
            model=build_model(collect_live(c,cfg),cfg,NOW,"live")
            self.assertEqual(model["coverage"]["status"],"partial")
            queries=[parse_qs(urlsplit(call[1]).query)["query_expression"][0] for call in fake.calls if call[0]=="POST"]
            self.assertEqual(queries,[*QUERIES.values(),DISK_QUERY])
            self.assertEqual(model["metrics"]["disk_health"][1]["avg_percent"],32)

    def test_config_disk_validation(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder,patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo):
            path=Path(folder)/"test.toml"
            valid=example.replace("ariel_enabled = false","ariel_enabled = true").replace("disk_enabled = false","disk_enabled = true")
            path.write_text(valid,encoding="utf-8")
            self.assertTrue(load_config(path,check_local=False).disk_metrics_enabled)
            for invalid in (valid.replace('disk_usage_unit = "ratio"','disk_usage_unit = "bad"'),
                            valid.replace("disk_warning_percent = 85","disk_warning_percent = 95"),
                            valid.replace("ariel_enabled = true","ariel_enabled = false")):
                path.write_text(invalid,encoding="utf-8")
                with self.assertRaises(ConfigError):
                    load_config(path,check_local=False)


class HAHealthTests(unittest.TestCase):
    @staticmethod
    def host(secondary=602):
        return {"id":501,"hostname":"DEMO-HOST","status":"Active","primary_server_id":601,"secondary_server_id":secondary}

    @staticmethod
    def server(ident=601, status="ACTIVE", host=501):
        return {"server_id":ident,"managed_host_id":host,"status":status}

    def test_explicit_null_and_missing_peer(self):
        host=self.host(None)
        rows,complete=ha_health([host],[self.server()],True)
        self.assertTrue(complete)
        self.assertEqual((rows[0]["topology"],rows[0]["decision"]),("HA yapılandırılmamış","Uygulanamaz"))
        del host["secondary_server_id"]
        rows,complete=ha_health([host],[self.server()],True)
        self.assertFalse(complete)
        self.assertEqual(rows[0]["decision"],"Bilinmiyor")

    def test_pair_role_states(self):
        for primary,secondary,expected in [("ACTIVE","STANDBY","Normal"),("STANDBY","ACTIVE","Uyarı"),
                ("ACTIVE","FAILED","Kritik"),("ACTIVE","OFFLINE","Kritik"),("ACTIVE","ACTIVE","Kritik"),
                ("STANDBY","STANDBY","Kritik"),("ACTIVE","SYNCHRONIZING","Uyarı"),("ACTIVE","ONLINE","Bilinmiyor")]:
            with self.subTest(primary=primary,secondary=secondary):
                rows, complete=ha_health([self.host()],[self.server(status=primary),self.server(602,secondary)],True)
                self.assertEqual(rows[0]["decision"],expected)
                self.assertEqual(complete,expected!="Bilinmiyor")

    def test_missing_or_mismatched_relationship(self):
        for hosts,servers,full in [([self.host()],[self.server()],True),
                ([self.host()],[self.server(),self.server(602,"STANDBY",502)],True),
                ([self.host(601)],[self.server()],True),
                ([self.host(None)],[self.server()],False),
                ([self.host()],[self.server(),self.server(602,"STANDBY"),self.server(602,"ACTIVE")],True),
                ([self.host()],[self.server(),self.server(602,"unexpected-secret")],True)]:
            rows,complete=ha_health(hosts,servers,full)
            self.assertFalse(complete)
            self.assertEqual(rows[0]["decision"],"Bilinmiyor")
            self.assertNotIn("unexpected-secret",json.dumps(rows))

    def test_known_critical_preserved_with_partial_data(self):
        rows,complete=ha_health([self.host()],[self.server(status="FAILED")],False)
        self.assertFalse(complete)
        self.assertEqual(rows[0]["decision"],"Kritik")
        self.assertEqual(ha_health([],[],True),([],False))

    def test_real_shape_mock_and_inventory_only(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(ha_enabled=True,offenses_enabled=False)
            fake=Fake(response([row()],header="items 0-0/1"),response([self.host(None)],header="items 0-0/1"),
                      response([dict(self.server(),ignored=FAKE_TOKEN)],header="items 0-0/1"))
            c=Client(cfg,transport=fake)
            sections=collect_live(c,cfg)
            self.assertNotIn("ignored",sections["ha_servers"].value[0])
            model=build_model(sections,cfg,NOW,"live")
            self.assertEqual(model["coverage"]["status"],"complete")
            self.assertEqual(model["metrics"]["ha_health"][0]["decision"],"Uygulanamaz")
            self.assertEqual(model["scope"]["health"],"Normal")
            self.assertEqual([(call[0],urlsplit(call[1]).path) for call in fake.calls],
                             [("GET",INVENTORY),("GET",DEPLOYMENT_HOSTS),("GET",SERVERS)])
            self.assertEqual(parse_qs(urlsplit(fake.calls[2][1]).query)["fields"],[PARAMS[SERVERS]["fields"]])
            f=Fake(response([row()],header="items 0-0/1"))
            sections=collect_live(Client(cfg,transport=f),cfg,True)
            self.assertEqual(sections["ha_hosts"].state,"skipped")
            self.assertEqual(len(f.calls),1)

    def test_permission_denied_and_partial_server_page(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(ha_enabled=True,offenses_enabled=False,page_size=1)
            fake=Fake(response([row()],header="items 0-0/1"),response([self.host()],header="items 0-0/1"),
                      response([self.server(status="FAILED")],header="items 0-0/2"),response(code=403))
            model=build_model(collect_live(Client(cfg,transport=fake),cfg),cfg,NOW,"live")
            self.assertEqual(model["coverage"]["status"],"partial")
            self.assertEqual(model["coverage"]["sections"]["ha_servers"]["state"],"partial")
            self.assertEqual(model["metrics"]["ha_health"][0]["decision"],"Kritik")

    def test_disabled_and_write_allowlist(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            fake=Fake()
            for cfg,method,path in [(Config(),"GET",SERVERS),(Config(ha_enabled=True),"POST",SERVERS),
                                    (Config(ha_enabled=True),"DELETE",DEPLOYMENT_HOSTS)]:
                with self.assertRaises(APIError):
                    Client(cfg,transport=fake).request(method,path,params=PARAMS[path])
            self.assertEqual(fake.calls,[])

    def test_server_pagination_uses_server_id_and_duplicates(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(ha_enabled=True,page_size=1)
            for second,expected in [(self.server(602,"STANDBY"),"complete"),(self.server(),"partial")]:
                fake=Fake(response([self.server()],header="items 0-0/2"),response([second],header="items 1-1/2"))
                sec=Client(cfg,transport=fake).paginate(SERVERS)
                self.assertEqual(sec.state,expected)
                self.assertEqual(len(fake.calls),2)

    def test_ha_html_escape_and_secret(self):
        from qradar_health.__main__ import _redact
        model=demo_model()
        model["metrics"]["ha_health"][0]["name"]="<script>"+FAKE_TOKEN+"</script>"
        model=_redact(model,FAKE_TOKEN)
        html=render_html(model)
        self.assertIn("&lt;script&gt;",html)
        self.assertNotIn("<script>",html)
        self.assertNotIn(FAKE_TOKEN,json.dumps(model)+html)
        self.assertIn("High Availability (HA)",html)

    def test_config_ha_independent_of_ariel(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder,patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo):
            path=Path(folder)/"test.toml"
            path.write_text(example.replace("ha_enabled = false","ha_enabled = true"),encoding="utf-8")
            cfg=load_config(path,check_local=False)
            self.assertTrue(cfg.ha_enabled)
            self.assertFalse(cfg.ariel_enabled)
            path.write_text(example.replace("ha_enabled = false",'ha_enabled = "true"'),encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path,check_local=False)


class LicenseCapacityTests(unittest.TestCase):
    @staticmethod
    def pool(total=1500, allocated=1200, flag=False):
        return {"eps":{"total":total,"allocated":allocated,"overallocated":flag},
                "fpm":{"total":50000,"allocated":30000,"overallocated":False}}

    def test_allocation_not_traffic_and_scope_opt_in(self):
        result,complete=license_capacity(self.pool(),800,True)
        self.assertTrue(complete)
        eps=result["pools"][0]
        self.assertEqual((eps["total"],eps["allocated"],eps["unallocated"],eps["allocation_ratio"],eps["decision"]),(1500,1200,300,.8,"Normal"))
        self.assertAlmostEqual(result["ariel_24h_eps_to_pool_ratio"],800/1500)
        self.assertIsNone(license_capacity(self.pool(),800,False)[0]["ariel_24h_eps_to_pool_ratio"])
        self.assertEqual(license_capacity(self.pool(),0,True)[0]["ariel_24h_eps_to_pool_ratio"],0)
        self.assertIsNone(license_capacity(self.pool(),None,True)[0]["ariel_24h_eps_to_pool_ratio"])

    def test_excess_allocation_and_flag_disagreement(self):
        for total,allocated,flag,expected_complete in [(100,110,True,True),(100,110,False,False),(100,90,True,False),(100,None,True,False)]:
            with self.subTest(total=total,allocated=allocated,flag=flag):
                result,complete=license_capacity(self.pool(total,allocated,flag))
                self.assertEqual(complete,expected_complete)
                self.assertEqual(result["pools"][0]["decision"],"Kritik")

    def test_zero_null_wrong_type_and_missing(self):
        result,complete=license_capacity(self.pool(0,0),100,True)
        self.assertTrue(complete)
        self.assertEqual(result["pools"][0]["decision"],"Uygulanamaz")
        self.assertIsNone(result["pools"][0]["allocation_ratio"])
        self.assertIsNone(result["ariel_24h_eps_to_pool_ratio"])
        for bad in (None,True,-1,1.5,"1500",float("nan"),float("inf")):
            result,complete=license_capacity(self.pool(bad,0))
            self.assertFalse(complete)
            self.assertIsNone(result["pools"][0]["total"])
            self.assertEqual(result["pools"][0]["decision"],"Bilinmiyor")
        self.assertFalse(license_capacity({"eps":{"total":100,"allocated":50,"overallocated":False}})[1])

    def test_single_get_no_range_and_secret_discarded(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(license_enabled=True,offenses_enabled=False)
            raw=self.pool()
            raw["license_key"]=FAKE_TOKEN
            raw["eps"]["other"]=FAKE_TOKEN
            f=Fake(response([row()],header="items 0-0/1"),response(raw))
            model=build_model(collect_live(Client(cfg,transport=f),cfg),cfg,NOW,"live")
            self.assertEqual(model["coverage"]["status"],"complete")
            self.assertEqual([(i[0],urlsplit(i[1]).path) for i in f.calls],[("GET",INVENTORY),("GET",LICENSE_POOL)])
            self.assertEqual(parse_qs(urlsplit(f.calls[-1][1]).query)["fields"],[LICENSE_PARAMS["fields"]])
            self.assertNotIn("Range",f.calls[-1][2])
            self.assertNotIn(FAKE_TOKEN,json.dumps(model)+render_html(model))

    def test_partial_and_failed_license_section(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(license_enabled=True,offenses_enabled=False)
            for reply,expected in [(response(code=403),"unavailable"),(response(code=206,body=self.pool()),"unavailable"),
                                   (response([]),"unavailable"),(response({"eps":{"total":100,"allocated":110,"overallocated":False}}),"partial")]:
                f=Fake(response([row()],header="items 0-0/1"),reply)
                model=build_model(collect_live(Client(cfg,transport=f),cfg),cfg,NOW,"live")
                self.assertEqual(model["coverage"]["sections"]["license_pool"]["state"],expected)
                self.assertEqual(model["coverage"]["status"],"partial")
                self.assertEqual(model["scope"]["health"],"Kritik" if expected=="partial" else "Bilinmiyor")
                self.assertEqual(len(f.calls),2)

    def test_license_401_stops_further_http(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            cfg=Config(license_enabled=True,ariel_enabled=True,offenses_enabled=False)
            f=Fake(response([row()],header="items 0-0/1"),response(code=401))
            c=Client(cfg,transport=f)
            sections=collect_live(c,cfg)
            self.assertTrue(c.auth_failed)
            self.assertEqual(len(f.calls),2)
            self.assertIn("401",sections["license_pool"].reason)
            self.assertEqual(sections["events_1h"].state,"unavailable")

    def test_allowlist_disabled_write_extra_fields_range_and_inventory_only(self):
        with patch.dict(os.environ,{"QRADAR_SEC_TOKEN":FAKE_TOKEN}):
            fake=Fake()
            for cfg,method,params,headers in [(Config(),"GET",LICENSE_PARAMS,None),
                    (Config(license_enabled=True),"POST",LICENSE_PARAMS,None),
                    (Config(license_enabled=True),"GET",{"fields":"*"},None),
                    (Config(license_enabled=True),"GET",LICENSE_PARAMS,{"Range":"items=0-99"})]:
                with self.assertRaises(APIError):
                    Client(cfg,transport=fake).request(method,LICENSE_POOL,params=params,headers=headers)
            self.assertFalse(fake.calls)
            f=Fake(response([row()],header="items 0-0/1"))
            cfg=Config(license_enabled=True)
            self.assertEqual(collect_live(Client(cfg,transport=f),cfg,True)["license_pool"].state,"skipped")
            self.assertEqual(len(f.calls),1)

    def test_config_and_demo(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder,patch("qradar_health.config.ZoneInfo",return_value=NOW.tzinfo):
            path=Path(folder)/"test.toml"
            path.write_text(example.replace("license_enabled = false","license_enabled = true"),encoding="utf-8")
            self.assertTrue(load_config(path,check_local=False).license_enabled)
            path.write_text(example.replace("license_compare_ariel = false","license_compare_ariel = true"),encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path,check_local=False)
        model=demo_model()
        self.assertEqual(model["metrics"]["license_pool"]["pools"][0]["total"],1500)
        self.assertIn("Lisans kapasitesi",render_html(model))


if __name__=="__main__":
    unittest.main()
