import copy
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import subprocess
import tempfile
import types
import unittest
from unittest.mock import patch

from qradar_health.__main__ import main
from qradar_health.collectors import demo_model
from qradar_health.gui_runner import execute_job, job_command
from qradar_health.history import (
    change, comparable_records, host_names, load_record, metric_value, read_history, series,
)


TIME = datetime(2026, 12, 24, 10, tzinfo=timezone(timedelta(hours=3)))


def record_model(*, mode="live", instance="Lab", hours=0, eps=10, state="complete"):
    model = demo_model()
    model["generated_at"] = (TIME + timedelta(hours=hours)).isoformat()
    model["mode"] = mode
    model["scope"]["instance"] = instance
    model["metrics"]["eps_1h"] = eps
    model["coverage"]["sections"]["events_1h"]["state"] = state
    return model


def write_model(folder, model):
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "report.json").write_text(json.dumps(model), encoding="utf-8")
    return load_record(folder)


class HistoryTests(unittest.TestCase):
    def test_history_order_and_mode_separation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            first = write_model(root / "first", record_model(hours=0))
            last = write_model(root / "last", record_model(hours=2))
            write_model(root / "demo", record_model(mode="demo", hours=3))
            write_model(root / ".stage-active", record_model(hours=4))
            broken = root / "broken"
            broken.mkdir()
            (broken / "report.json").write_text("{", encoding="utf-8")
            history = read_history(root, "live")
            self.assertEqual(history.records, (last, first))
            self.assertEqual(history.skipped, 2)

    def test_comparable_requires_same_mode_instance_and_cutoff(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            records = [write_model(root / str(i), m) for i, m in enumerate([
                record_model(hours=0), record_model(hours=1), record_model(hours=2),
                record_model(hours=1, instance="Another"),
                record_model(hours=1, mode="demo"),
            ])]
            self.assertEqual(comparable_records(records, records[1]), tuple(records[:2]))
            self.assertEqual(comparable_records(records, records[1], 1), (records[1],))

    def test_missing_is_gap_and_real_zero_is_observation(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            models = [record_model(hours=0, eps=5), record_model(hours=1, eps=6, state="partial"),
                      record_model(hours=2, eps=0), record_model(hours=3, eps=4)]
            records = [write_model(root / str(i), m) for i, m in enumerate(models)]
            points = series(records, "eps_1h")
            self.assertEqual([p[1] for p in points], [5, None, 0, 4])
            self.assertIsNone(change(points[:3]))
            self.assertEqual(change(points), 4)
            self.assertEqual(metric_value(records[1], "eps_1h", complete_only=False), 6)

    def test_skipped_and_invalid_measurements_not_numbers(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            for i, value in enumerate([-1, True, "5", None, float("nan")]):
                record = write_model(root / str(i), record_model(eps=value))
                self.assertIsNone(metric_value(record, "eps_1h"))
            skipped = write_model(root / "skipped", record_model(state="skipped"))
            self.assertIsNone(metric_value(skipped, "eps_1h", complete_only=False))

    def test_host_specific_metrics_and_partial_disk(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            model = record_model()
            host = model["metrics"]["host_health"][0]["name"]
            record = write_model(root / "one", model)
            self.assertIn(host, host_names([record]))
            self.assertEqual(metric_value(record, "cpu_avg", host=host), 35)
            self.assertEqual(metric_value(record, "store_max", host=host), 88)
            self.assertIsNone(metric_value(record, "cpu_avg", host="other"))
            model = copy.deepcopy(model)
            model["coverage"]["sections"]["disk_health"]["state"] = "partial"
            partial = write_model(root / "second", model)
            self.assertIsNone(metric_value(partial, "store_max", host=host))
            self.assertEqual(metric_value(partial, "cpu_avg", host=host), 35)

    def test_no_naive_date_and_stale_demo_pdf(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            naive = record_model()
            naive["generated_at"] = "2026-12-24T10:00:00"
            self.assertIsNone(write_model(root / "bad", naive))
            record = write_model(root / "demo", record_model(mode="demo"))
            self.assertFalse(record.has_pdf)
            record.pdf.write_bytes(b"%PDF-demo")
            json_time = (record.folder / "report.json").stat().st_mtime_ns
            os.utime(record.pdf, ns=(json_time-2_000_000_000, json_time-2_000_000_000))
            self.assertFalse(record.has_pdf)
            os.utime(record.pdf, ns=(json_time+2_000_000_000, json_time+2_000_000_000))
            self.assertTrue(record.has_pdf)


class GUIRunnerTests(unittest.TestCase):
    def test_live_command_is_token_free(self):
        project = Path.cwd()
        cmd = job_command(project, project / "config" / "lab.toml", pdf=True, inventory=True)
        self.assertEqual(cmd[1:4], ["-m", "qradar_health", "run"])
        self.assertIn("--live", cmd)
        self.assertIn("--inventory-only", cmd)
        self.assertIn("--pdf", cmd)
        self.assertNotIn("--token", cmd)

    def test_token_is_only_child_env_and_output_is_redacted(self):
        fake = subprocess.CompletedProcess([], 2, "Rapor: example\n", "Eksik kontrol: test-secret\nprivate traceback")
        with patch("qradar_health.gui_runner.subprocess.run", return_value=fake) as runner:
            # Copy in the callback, since the runner scrubs its env dict afterwards.
            captured = {}
            def run(*args, **kwargs):
                captured.update(kwargs["env"])
                return fake
            runner.side_effect = run
            result = execute_job(Path.cwd(), Path("config/lab.toml"), token="test-secret", token_env="TEST_QRADAR")
            self.assertEqual(captured["TEST_QRADAR"], "test-secret")
            self.assertNotIn("test-secret", runner.call_args.args[0])
            self.assertFalse(runner.call_args.kwargs["shell"])
            self.assertNotIn("test-secret", result.message)
            self.assertNotIn("private traceback", result.message)
            self.assertEqual(result.code, 2)

    def test_demo_clears_tokens(self):
        with patch.dict(os.environ, {"QRADAR_SEC_TOKEN":"sample", "LAB_TOKEN":"another"}):
            with patch("qradar_health.gui_runner.subprocess.run") as runner:
                def run(*args, **kwargs):
                    self.assertNotIn("QRADAR_SEC_TOKEN", kwargs["env"])
                    self.assertNotIn("LAB_TOKEN", kwargs["env"])
                    return subprocess.CompletedProcess([], 0, "DEMO successful", "")
                runner.side_effect = run
                self.assertEqual(execute_job(Path.cwd(), demo=True, token_env="LAB_TOKEN").code, 0)

    def test_subprocess_failure_is_safe(self):
        with patch("qradar_health.gui_runner.subprocess.run", side_effect=OSError("secret")):
            result = execute_job(Path.cwd(), Path("config/lab.toml"), token="secret")
        self.assertEqual(result.code, 1)
        self.assertNotIn("secret", result.message)

    def test_real_demo_child_publishes_without_api(self):
        project = Path(__file__).resolve().parents[1]
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(os.environ, {"PYTHONPATH": str(project)}):
                result = execute_job(directory, demo=True)
            self.assertEqual(result.code, 0, result.message)
            history = read_history(Path(directory) / "reports" / "demo", "demo")
            self.assertEqual(len(history.records), 1)
            self.assertTrue(history.records[0].html.is_file())
            self.assertEqual(metric_value(history.records[0], "eps_24h"), 800)

    def test_gui_cli_dispatch_is_lazy(self):
        fake = types.ModuleType("qradar_health.gui")
        fake.launch = lambda path: 12
        with patch.dict("sys.modules", {"qradar_health.gui": fake}):
            self.assertEqual(main(["gui"]), 12)

    def test_gui_pages_render_without_network(self):
        try:
            import tkinter as tk
            from qradar_health.gui import HealthApp, TrendChart
        except ImportError:
            self.skipTest("Tk is unavailable")
        try:
            root = tk.Tk()
        except tk.TclError as exc:
            # Tk may be missing or there may be no display in headless CI.
            self.skipTest(f"Tk display unavailable: {type(exc).__name__}")
        try:
            root.withdraw()
            with tempfile.TemporaryDirectory() as directory:
                project = Path(directory)
                write_model(project / "reports" / "live" / "first", record_model())
                with patch("qradar_health.gui.execute_job") as run:
                    app = HealthApp(root, project=project)
                    self.assertEqual(len(app.live_history.records), 1)
                    def widgets(parent):
                        for child in parent.winfo_children():
                            yield child
                            yield from widgets(child)
                    chart=next(w for w in widgets(app.body) if isinstance(w,TrendChart))
                    with patch.object(chart,"winfo_width",return_value=560),patch.object(chart,"winfo_height",return_value=200):
                        chart.draw()
                        self.assertTrue(chart._positions)
                        x,_=chart._positions[-1]
                        chart.inspect(types.SimpleNamespace(x=x,y=70))
                        texts=[chart.itemcget(item,"text") for item in chart.find_withtag("inspect") if chart.type(item)=="text"]
                        self.assertEqual(len(texts),1)
                        self.assertIn("1 saat ort. EPS: 10",texts[0])
                        chart.delete("inspect")
                        self.assertFalse(chart.find_withtag("inspect"))
                    for page in ("dashboard", "run", "history", "trends"):
                        app.show(page)
                        root.update()
                    for metric in ("CPU ve RAM", "Disk doluluğu"):
                        app.trend_metric.set(metric)
                        app.show("trends")
                        root.update()
                        self.assertTrue(app.trend_host.get())
                    run.assert_not_called()
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
