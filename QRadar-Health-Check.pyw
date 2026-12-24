"""Double-clickable Windows launcher: no command window and no network on startup."""
import os
from pathlib import Path
from qradar_health.gui import launch

if __name__ == "__main__":
    project = Path(__file__).resolve().parent
    os.chdir(project)
    launch(project=project)
