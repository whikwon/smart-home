#!/bin/zsh
set -eu
cd "$HOME/Library/Application Support/AirLab"
./venv/bin/python - <<'PY'
import getpass, os, plistlib, tempfile
from pathlib import Path
from cloud import locations, SyncError

expected = plistlib.loads((Path.home()/"Library/LaunchAgents/local.airlab.monitor.plist").read_bytes())["EnvironmentVariables"]["AIRLOG_SERIALS"].lower().split(",")
print("AirGradient → General Settings → Connectivity → Enable API access")
print("입력한 토큰은 화면에 표시되지 않습니다. 붙여넣고 Return을 누르세요.")
while True:
    token = getpass.getpass("API token: ").strip()
    if not token:
        raise SystemExit("취소했습니다.")
    try:
        found = locations(token)
    except SyncError as exc:
        print(str(exc))
        continue
    except Exception:
        print("클라우드 연결 실패. 인터넷 연결을 확인하세요.")
        continue
    missing = [s[-4:].upper() for s in expected if s not in found]
    if missing:
        print("이 계정에서 찾지 못한 기기:", ", ".join(missing))
        continue
    with tempfile.NamedTemporaryFile(mode="w", dir=".", delete=False) as f:
        f.write(token)
    os.replace(f.name, "cloud.token")
    print("두 센서 확인 완료. 1분 안에 클라우드 동기화를 시작합니다.")
    break
PY
