import importlib.util
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch

from qradar_health.__main__ import main, _redact
from qradar_health.collectors import demo_model, DEMO_TIME
from qradar_health.config import load_config, ConfigError
from qradar_health.pdf_export import PDFError, check_pdf_support, render_pdf
from qradar_health.report import publish


class PDFPublishingTests(unittest.TestCase):
    def test_pdf_is_opt_in_and_missing_dependency_is_safe(self):
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {"QRADAR_SEC_TOKEN":"not-used-by-demo"}):
            with patch("qradar_health.pdf_export.render_pdf", side_effect=PDFError("PDF bağımlılığı eksik.")) as renderer:
                with redirect_stdout(io.StringIO()):
                    self.assertEqual(main(["demo", "--out", directory]), 0)
                renderer.assert_not_called()
                root=Path(directory)
                self.assertFalse((root/"report.pdf").exists())
                original=(root/"report.json").read_bytes()
                err=io.StringIO()
                with redirect_stderr(err):
                    self.assertEqual(main(["demo", "--out", directory, "--pdf"]), 1)
                self.assertIn("Yeni rapor yayımlanmadı", err.getvalue())
                self.assertEqual((root/"report.json").read_bytes(), original)
                self.assertFalse(any(root.glob(".stage-*")))
                self.assertFalse((root/".qradar-health.lock").exists())

    def test_pdf_live_publication_includes_all_files(self):
        def fake_renderer(model, destination):
            destination.write_bytes(b"%PDF-test-only")
        with tempfile.TemporaryDirectory() as directory, patch("qradar_health.pdf_export.render_pdf", fake_renderer):
            model=demo_model()
            model["mode"]="live"
            target=publish(model, Path(directory), pdf=True)
            self.assertEqual({f.name for f in target.iterdir()}, {"report.html", "report.json", "report.pdf"})
            self.assertEqual(json.loads((target/"report.json").read_text(encoding="utf-8"))["mode"], "live")
            self.assertFalse(any(Path(directory).glob(".stage-*")))

    def test_partial_pdf_failure_preserves_previous_demo(self):
        def failed_renderer(model, destination):
            destination.write_bytes(b"partial-new-pdf")
            raise PDFError("PDF export failed")
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ("report.html", "report.json", "report.pdf"):
                (root/name).write_bytes(("previous-"+name).encode())
            with patch("qradar_health.pdf_export.render_pdf", failed_renderer):
                with self.assertRaises(PDFError):
                    publish(demo_model(), root, pdf=True)
            for name in ("report.html", "report.json", "report.pdf"):
                self.assertEqual((root/name).read_bytes(), ("previous-"+name).encode())
            self.assertFalse(any(root.glob(".stage-*")))

    def test_pdf_config_boolean(self):
        example=Path("config/lab.example.toml").read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as directory, patch("qradar_health.config.ZoneInfo", return_value=DEMO_TIME.tzinfo):
            path=Path(directory)/"config.toml"
            path.write_text(example, encoding="utf-8")
            self.assertFalse(load_config(path, check_local=False).pdf_enabled)
            path.write_text(example.replace("pdf_enabled = false", "pdf_enabled = true"), encoding="utf-8")
            self.assertTrue(load_config(path, check_local=False).pdf_enabled)
            path.write_text(example.replace("pdf_enabled = false", 'pdf_enabled = "yes"'), encoding="utf-8")
            with self.assertRaises(ConfigError):
                load_config(path, check_local=False)

    def test_live_pdf_preflight_stops_before_connection(self):
        with patch("qradar_health.__main__.load_config") as config, patch("qradar_health.__main__.check_pdf_support", side_effect=PDFError("Eksik PDF paketi")), patch("qradar_health.client.Client") as client:
            config.return_value.pdf_enabled=True
            with redirect_stderr(io.StringIO()):
                self.assertEqual(main(["run","--config","lab.toml","--live"]),1)
            client.assert_not_called()

    def test_library_import_is_optional(self):
        with patch.dict("sys.modules", {"reportlab":None, "reportlab.pdfbase":None}):
            with self.assertRaises(PDFError):
                check_pdf_support()


@unittest.skipUnless(importlib.util.find_spec("reportlab") and importlib.util.find_spec("pypdf"), "optional reportlab/pypdf absent")
class PDFRenderingTests(unittest.TestCase):
    def test_demo_text_values_and_turkish(self):
        from pypdf import PdfReader
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"report.pdf"
            render_pdf(demo_model(), target)
            reader=PdfReader(target)
            text="\n".join(page.extract_text() for page in reader.pages)
            for phrase in ("DEMO", "Sentetik veri", "1.000 EPS", "800 EPS", "3.600.000", "69.120.000", "DB-AUDIT", "180 dakika", "Öncelikli aksiyonlar", "Açık offense", "/store", "Lisans kapasitesi", "High Availability", "Teknik kaynak envanteri"):
                self.assertIn(phrase, text)
            self.assertGreaterEqual(len(reader.pages), 3)
            for page in reader.pages:
                self.assertAlmostEqual(float(page.mediabox.width), 841.89, places=1)
                self.assertAlmostEqual(float(page.mediabox.height), 595.28, places=1)

    def test_long_inventory_partial_coverage_and_markup(self):
        from pypdf import PdfReader
        model=demo_model()
        model["mode"]="live"
        model["coverage"]["status"]="partial"
        model["coverage"]["sections"]["disk_health"].update(state="partial", reason="/store ölçümü eksik")
        source=model["sources"][0]
        model["sources"]=[dict(source,id=i, name=f"Kaynak-{i}") for i in range(1000,1245)]
        model["sources"][-1]["name"]="<script>SECRT</script> UzunAd"*15
        with tempfile.TemporaryDirectory() as directory:
            target=Path(directory)/"long.pdf"
            render_pdf(_redact(model,"SECRT"), target)
            reader=PdfReader(target)
            text="\n".join(page.extract_text() for page in reader.pages)
            self.assertIn("Kısmi veri", text)
            self.assertIn("/store ölçümü eksik", text)
            self.assertIn("Kaynak-1000", text)
            self.assertIn("1244", text)
            self.assertIn("[GİZLİ]", text)
            self.assertNotIn("SECRT", text)
            self.assertGreater(len(reader.pages), 5)
