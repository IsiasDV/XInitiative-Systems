"""Silent Windows launcher for StationX (no terminal window; errors logged to logs/system.log)."""
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
SCRIPT = BASE / "stationx_menu.py"
LOGS = BASE / "logs"
LOGS.mkdir(parents=True, exist_ok=True)
py_exe = Path(sys.executable)
if os.name == "nt":
    cand = py_exe.with_name("pythonw.exe")
    if cand.exists():
        py_exe = cand
kw = {"cwd": str(BASE)}
if os.name == "nt":
    kw["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
with (LOGS / "system.log").open("a", encoding="utf-8") as fh:
    kw["stdout"] = fh
    kw["stderr"] = fh
    subprocess.Popen([str(py_exe), str(SCRIPT), *sys.argv[1:]], **kw)
