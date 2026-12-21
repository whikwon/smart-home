"""Install or update the personal macOS collector. Run from the repo with Python 3.12."""

import os
import plistlib
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import unquote

src = Path(__file__).parent
dest = Path.home() / "Library/Application Support/AirLab"
label = "local.airlab.monitor"
plist = Path.home() / f"Library/LaunchAgents/{label}.plist"
domain = f"gui/{os.getuid()}"
os.umask(0o077)
dest.mkdir(exist_ok=True, parents=True)
old = plistlib.loads(plist.read_bytes())["EnvironmentVariables"] if plist.exists() else {}
serials = sys.argv[1:3] or old.get("AIRLOG_SERIALS", "").split(",")
if len(serials) != 2 or any(len(s) != 12 or not s.isalnum() for s in serials):
    raise SystemExit("python airlog/install.py SERIAL1 SERIAL2")
ip = subprocess.check_output(["ipconfig", "getifaddr", "en0"], text=True).strip()
key = old.get("AIRLOG_KEY", secrets.token_urlsafe(20))
python = dest / "venv/bin/python"
if not python.exists():
    subprocess.run(["uv", "venv", dest / "venv", "--python", "3.12"], check=True)
subprocess.run(["uv", "pip", "install", "--python", python, "fastapi==0.165.0", "uvicorn==0.55.0"], check=True)
if not (dest / "AirLabInbox").exists():
    subprocess.run(["swiftc", src / "Inbox.swift", "-o", dest / "AirLabInbox"], check=True)
env = src.parent / ".env"
if env.exists():
    for line in env.read_text().splitlines():
        if line.startswith("DATA_GO_KR_KEY="):
            value = unquote(line.split("=", 1)[1].strip().strip("\"'"))
            if value:
                (dest / "airkorea.key").write_text(value)
for name in ["outdoor.py", "server.py", "index.html", "cloud.py", "공기 기록.shortcut"]:
    shutil.copyfile(src / name, dest / name)
subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], stderr=subprocess.DEVNULL)
time.sleep(1)
plist.parent.mkdir(exist_ok=True)
plist.write_bytes(
    plistlib.dumps(
        dict(
            Label=label,
            ProgramArguments=[str(python), str(dest / "server.py")],
            EnvironmentVariables=dict(
                AIRLOG_KEY=key,
                AIRLOG_SERIALS=",".join(serials),
                AIRLOG_HOST=ip,
                AIRLOG_IPS=os.getenv("AIRLOG_IPS", old.get("AIRLOG_IPS", "")),
            ),
            StandardErrorPath=str(dest / "service.log"),
            RunAtLoad=True,
            KeepAlive=True,
            ThrottleInterval=60,
        )
    )
)
subprocess.run(["launchctl", "bootstrap", domain, plist], check=True)
print(f"http://{ip}:8787/{key}/")
