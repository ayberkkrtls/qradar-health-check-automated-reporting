"""Run the existing CLI as a hidden, isolated child process from the desktop UI."""
from dataclasses import dataclass
from pathlib import Path
import os
import subprocess
import sys


@dataclass(frozen=True)
class JobResult:
    code: int
    message: str


def python_console(executable=None):
    path = Path(executable or sys.executable)
    if path.name.lower() == "pythonw.exe":
        candidate = path.with_name("python.exe")
        if candidate.is_file():
            path = candidate
    return str(path)


def job_command(project, config_path=None, *, demo=False, pdf=False, inventory=False):
    command = [python_console(), "-m", "qradar_health"]
    if demo:
        command += ["demo", "--out", str(Path(project) / "reports" / "demo")]
    else:
        command += ["run", "--config", str(Path(config_path).resolve()), "--live"]
        if inventory:
            command.append("--inventory-only")
    if pdf:
        command.append("--pdf")
    return command


def execute_job(project, config_path=None, *, token_env="QRADAR_SEC_TOKEN", token="", demo=False, pdf=False, inventory=False):
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    if demo:
        env.pop(token_env, None)
        env.pop("QRADAR_SEC_TOKEN", None)
    elif token:
        env[token_env] = token
    secret = env.get(token_env, "") if not demo else ""
    try:
        process = subprocess.run(job_command(project, config_path, demo=demo, pdf=pdf, inventory=inventory),
                                 cwd=str(project), env=env, shell=False, capture_output=True,
                                 encoding="utf-8", errors="replace",
                                 creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0)
    except (OSError, ValueError):
        return JobResult(1, "Yerel rapor süreci başlatılamadı. Python kurulumunu kontrol edin.")
    finally:
        env.pop(token_env, None)
    # Only the controlled CLI messages are surfaced, never an arbitrary traceback.
    messages = []
    for line in (process.stdout + "\n" + process.stderr).splitlines():
        if secret:
            line = line.replace(secret, "[GİZLİ]")
        if line.startswith(("Rapor:", "PDF:", "DEMO", "Eksik kontrol:", "Ayar hatası:", "PDF hatası:", "Yerel dosya", "Çalışma kilidi")):
            messages.append(line[:1200])
    fallback = {0: "Rapor tamamlandı.", 2: "Rapor üretildi; bazı kontroller kısmi.", 1: "Rapor işlemi başarısız veya kullanılabilir veri yok."}
    return JobResult(process.returncode, "\n".join(messages[:20]) or fallback.get(process.returncode, "Rapor süreci beklenmedik biçimde sonlandı."))
