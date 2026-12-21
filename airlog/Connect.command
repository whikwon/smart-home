#!/bin/zsh
set -eu
cd "$HOME/Library/Application Support/AirLab"
./venv/bin/python -u - <<'PY'
import os, plistlib, time
from pathlib import Path

config = Path.home() / "Library/LaunchAgents/local.airlab.monitor.plist"
os.environ.update(plistlib.loads(config.read_bytes())["EnvironmentVariables"])
import server

server.init()
print("AirGradient ONE 연결 확인 중입니다. 로컬 네트워크 접근 요청이 뜨면 허용해 주세요.")
print("백그라운드 수집이 안 될 때 이 창을 열어 두면 누락된 측정을 매분 다시 시도합니다. 종료는 Ctrl+C입니다.")
while True:
    started = time.monotonic()
    for device, serial in server.DEVICES.items():
        with server.closing(server.connect()) as db:
            last = db.execute("select max(t) from readings where device=?", (device,)).fetchone()[0]
        if last and time.time() - last < 55:
            print(device, "최근 측정 있음")
            continue
        try:
            server.sample(device, serial)
            print(device, time.strftime("%H:%M"), "측정 완료")
        except Exception as error:
            print(device, "연결 실패", str(error))
    time.sleep(max(1, 60 - (time.monotonic() - started)))
PY
