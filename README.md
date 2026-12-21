# Indoor Air Lab

집에서 환기·난방 방법을 고르기 위해 **행동 전후의 변화를 측정하고, 다음에 같은 행동을 했을 때의 예측을 실제 결과와 비교한다.** 첫 실험에서는 거실 창문을 5분 열었을 때와 10분 열었을 때 두 지점의 CO₂, 온도, 미세먼지 농도가 얼마나 달라지는지 비교한다.

## 지금 집중하는 일

1. [공기 일지](airlog/README.md)에서 센서 위치를 확인하고 창문을 열고 닫을 때마다 시각과 조건을 남긴다.
2. [우리 집 환기 실험 계획](docs/home-action-protocol.md)에 따라 비슷한 날끼리 비교한다. 현재는 한 행동의 전후 평균과 주변 외부 환경을 볼 수 있다. 반복 비교와 다음 행동 예측은 앞으로 검증할 일이다.
3. 예측이 틀린 날에는 다른 행동과 외부 조건을 먼저 확인한다. 어떤 차이가 실제 선택을 바꿀지 확인한 뒤 추가 센서나 커튼·차양 같은 환경 개선을 검토한다.

## 목적별 시작점

| 질문 | 화면과 문서 | 결과가 의미하는 범위 |
| --- | --- | --- |
| 우리 집에서 실제로 무엇이 바뀌었나? | [공기 일지](airlog/README.md) · `airlog/` · 8787 | 측정 지점별 관측 변화 |
| 집의 조건과 생활 습관을 바꾸면 어떻게 될까? | [겨울 가이드](docs/webapp-design.md) · `webapp/` · 8000 | 가정에 따른 시나리오와 [단지별 검증 범위](docs/seoul-dh-results.md) |
| 계산이 공개 실험을 얼마나 재현하나? | 아래 실행 방법 · `airlab.server` · 8765 | 각 실험에서 정한 조건과 오차 |

## 공개 데이터 실험실

공개 실측 데이터로 공기 흐름 계산을 비교하는 로컬 실험실이다. **2D Annex 20의 CO₂·가상 센서 실험**, **단일 시험실 3D MINIBAT의 실측 유속 비교**, **여러 방 주택 Twin House O5의 구역 평균 및 3D 비교**를 제공한다. Twin House의 두 모델은 별도 화면이다. 주택 3D는 실제 도면의 지상층·상층을 격자로 만들고 부력 기류와 CO₂ 수송을 계산한다. 형상·경계조건에 가정이 있으며, 수렴 상태와 정확도 검증 여부를 화면에 표시한다. 2D 센서 배치의 최소 개수는 후보 위치·탐색 시나리오·오차 기준 안에서 찾는다.

## 실행

아래 명령은 공개 데이터 실험실을 실행한다. 공기 일지의 설치와 동기화는 [별도 절차](airlog/README.md#설치와-관리)를 따른다.

Python 3.12 이상, [uv](https://docs.astral.sh/uv/), 실행 중인 Docker가 필요하다. 이 작업 공간에는 계산 결과가 `artifacts/`에 생성되어 있다.

```sh
uv sync
uv run python -m airlab.server
```

브라우저에서 <http://127.0.0.1:8765>를 연다. 로컬 127.0.0.1에만 바인딩하며 외부 서비스·계정·실제 센서 없이 동작한다. 포트가 사용 중이면 `--port 8766`을 붙인다.

## Twin House POD + Kalman

새 비교 화면은 <http://127.0.0.1:8765/twinhouse-rom.html>이다. 여러 환기 조건의 3D CFD 수송을 체적 가중 POD로 줄이고, 거실 1.1m·상층 Child1의 CO₂를 Kalman 필터로 반영한다. 거실 0.1m·식당·주방은 초기값과 보정에서 모두 제외하며, 이 세 위치의 실측으로 전후 오차를 계산한다. 온도·속도는 CFD 배경장이고 이번 필터의 보정 대상은 CO₂다.

CFD 수치 검사를 통과해야 학습과 점수 생성이 가능하다. 화면에서 위치별·날짜별 비교, 관측 전 예측과 관측 후 재구성, 전체 파라미터와 모델 행렬을 확인한다. [구현·재실행 방법](docs/twinhouse-rom-implementation.md)과 [평가 사전 규칙](docs/twinhouse-rom-protocol.md)에 가정과 재현 절차를 기록했다. Guo의 구조를 참고한 자체 POD + Kalman 구현이며 논문의 신경망·4D-Var 재현은 아니다.

2026-11-17 실제 계산에서는 세 조건의 시간 평균 URANS 검사를 통과했고, 평가 전용 CO₂ 90점의 RMSE가 79.24 → 74.87ppm(5.52% 감소)이었다. 개선은 한 구간에 집중됐고 밀폐 주방에는 효과가 없었다. 정상해·국소 유속 수렴이나 집 전체 물리적 정확도를 확보한 결과는 아니다. [전체 결과와 한계](docs/twinhouse-rom-results.md), [현재 실행 중인 비교 화면](http://127.0.0.1:8766/twinhouse-rom.html).

## Twin House 방 단위 grey-box

방을 완전혼합 구역으로 보고 측정 환기량과 문 위치를 골격으로 둔 질량수지 모델이다. 방 사이 교환 계수 5개를 3월 개발 구간 4개의 실측으로 offline 학습한다. CFD는 쓰지 않는다. 보간된 원자료 구간과 주입이 섞인 구간은 [사전 규칙](docs/twinhouse-greybox-protocol.md)에 따라 제외했다.

2026-11-18 결과: 각 센서의 첫 값과 운전 조건을 알 때 4월 평가 구간 6개의 60분 예측 RMSE가 51.0ppm이다(기존 4구역 모델 76.9, 첫 값 유지 298.0ppm). CFD-ROM과 같은 2센서 규칙에서는 CFD-ROM보다 낫지만 "거실 1.1m 값 복사"보다 나쁘다. 닫힌 주방의 누기 경로 누락 등 구조 오류도 [결과 문서](docs/twinhouse-greybox-results.md)에 기록했다. 주방–외기 누기를 추가한 사후 탐색 변형(`--variant kitchen_leak`)은 평가 RMSE 48.3ppm, 주방 오차 39.6 → 18.5ppm이지만 평가 구간을 본 뒤 만든 구조라 독립 시험이 아니다. 앞의 CFD-ROM 5.52% 감소는 보간 구간(04-12)을 포함한 값이며, 이 구간을 빼면 82.4 → 82.2ppm이다.

```sh
uv run python -m airlab.twinhouse_greybox
```

**방 단위 온도 grey-box:** 10개 방마다 공기·열용량 두 상태를 둔 RC 모델이다. 무작위 열 펄스 단계(약 31일)로 계수 41개를 학습하고 무난방 단계(약 22일)에서 평가했다. 방 사이 공기 교환량은 CO₂ grey-box에서 가져온다. 매일 측정으로 상태를 맞춘 하루 앞 예측 RMSE는 0.46K(출발 값 유지 0.99K)이고, 22일 열린 고리 시뮬레이션은 1.53K로 지상층·상층이 반대 방향으로 어긋난다. [사전 규칙](docs/twinhouse-thermal-protocol.md), [결과](docs/twinhouse-thermal-results.md).

```sh
uv run python -m airlab.twinhouse_thermal
```

**창문 효과와 모델 비교:** User-3 단계에서 상층 방 1 창문 효과를 앞 절반으로 학습하고 뒤 절반에서 평가했다. 창문 항을 넣으면 창문 열기 직전 6시간 예측의 창문 방 오차가 0.76 → 0.26K로 줄고, 날씨 기반 창문 항은 일정한 계수와 비슷했다. 같은 자료의 NN(NARX)은 하루 앞 0.83K로 grey-box(0.37K)보다 나빴고, PRBS → 여름 과제에서는 3.29K였다. [사전 규칙](docs/twinhouse-window-protocol.md), [결과](docs/twinhouse-window-results.md).

```sh
uv run python -m airlab.twinhouse_window
```

방 단위 모델을 센서로 학습하는 최근 연구와 신뢰성 판단은 [방 단위 모델 관련 연구 조사](docs/room-level-model-research.md)에 정리했다.

## 서울 아파트 유형 모델 (센서 없는 기본 모델의 천장)

공개 단지 속성(K-apt: 난방방식·준공일·복도유형·규모)만으로 2021년 단지·면적 구간별 열 사용량을 얼마나 설명하는지 측정했다. 서울 502단지 1,088행에서 단지 단위 교차검증 R²는 0.39, 상대오차 중앙값은 13.7%다. 사전 기준상 단지 간 상대 비교와 범위까지만 제공할 수 있는 수준이다. 설명력의 대부분은 난방방식과 면적 구간에서 나왔다. [사전 규칙](docs/seoul-apt-archetype-protocol.md), [결과](docs/seoul-apt-archetype-results.md).

```sh
uv run python -m scripts.fetch_seoul_apt_energy
uv run python -m airlab.seoul_apt
```

후속으로 서울 개별난방 아파트 800곳을 무작위로 골라 2023년 월별 가스를 기온에 회귀했다(지번 단위, 분석 651곳, 사후 정제 571곳). 단지 평균의 난방 기울기는 0.031 kWh/㎡·HDD 근처에 좁게 모인다(평균 대비 편차 중앙값 8%). 유형 모델은 연간 가스를 상대오차 중앙값 5–6%로 맞추지만, 단지 간 차이가 작아 R²는 0.3 안팎이다. 1월 고지서 1장을 더해도 단지 수준 오차는 거의 줄지 않았다. 2021 자료와의 교차 확인(r ≥ 0.5)은 실패했으므로 절대값은 잠정치다. [사전 규칙](docs/seoul-apt-monthly-protocol.md), [결과](docs/seoul-apt-monthly-results.md).

```sh
uv run python -m scripts.fetch_seoul_apt_monthly   # .env의 DATA_GO_KR_KEY 필요
uv run python -m airlab.seoul_apt_monthly
```

이 결과로 **오늘의 난방·환기 가이드** 시제품을 만들었다. 센서 없이 공개 예보와 유형 파라미터(균형온도 17°C, 난방 기울기)로 네 가지를 안내한다. 난방 기간인지, 오늘·7일 난방 수요가 평년 대비 어떤지, 설정온도 1°C의 값, 미세먼지와 기온으로 고른 환기 시각과 열손실이다. 서버 실행 후 <http://127.0.0.1:8765/apt-guide.html>에서 볼 수 있다. [사전 규칙](docs/apt-guide-protocol.md), [방법과 한계](docs/apt-guide.md).

```sh
uv run python -m airlab.apt_guide calibrate
uv run python -m airlab.apt_guide --area 84 --year 2005
```

새 체크아웃에서 2D 결과를 다시 계산하려면:

```sh
uv run python scripts/build.py
uv run python -m unittest discover -s tests -v
uv run python -m airlab.server
```

첫 빌드는 OpenCFD의 ARM64/AMD64 이미지와 Python 의존성을 내려받는다. CFD는 케이스당 CPU 2개·메모리 2GB로 제한하며 순서대로 계산한다. 기존 CFD 결과를 명시적으로 재사용할 때만 `scripts/build.py --skip-cfd`를 사용한다. 생성물은 Git에서 제외된다.

## 3D 유속과 실측 비교

서버 실행 후 <http://127.0.0.1:8765/minibat.html>에서 3D 회전·확대, 측정면 선택, 실측/CFD/벡터 오차, 방 전체 계산 유동을 확인한다. 같은 측정 좌표의 3성분 속도를 비교한다. 전체 방 표시의 점들은 CFD 계산 셀 일부이며 실측이 아니다.

현재 첫 실행은 123,188셀로 6,000회까지 계산했으나 수렴 기준을 충족하지 못했다. 화면의 벡터 RMSE 0.382m/s는 **미수렴 저장점의 잠정 비교값**이다. 계산·비교 절차는 연결됐지만 3D 정확도 검증은 미완료다.

```sh
uv run python scripts/prepare_minibat_data.py
uv run python -m airlab.minibat
uv run python -m unittest discover -s tests -v
```

MINIBAT v3 원본 ZIP 30개 XLSX는 `data/minibat/raw/`에 보존했다. **CC BY 4.0**이며 출처·라이선스·변경 내용을 기록했다. 등온 유속의 원본 2,464행 중 좌표와 속도가 유효하고 논문상 측정 범위인 0.1m/s를 넘는 1,419점을 비교한다. 나머지 행도 원본 값과 제외 사유를 남긴다. 가열·냉각·온도 파일은 확보했지만 이번 솔버는 등온 유속만 계산한다.

`airlab.minibat`는 Gmsh로 원형 노즐을 포함한 3D 사면체 격자를 만들고 OpenFOAM `simpleFoam`으로 계산한다. 측정값을 입력에 맞춰 보정하지 않는다. 배기 위치·차폐판 일부 치수·유입 난류는 명시적인 구현 가정이다. 기본·추가 격자 검사를 모두 통과해야 계산하며 검사 결과도 기록한다. 기본 계산 경로는 수렴하지 않은 결과를 거부한다. 명시적 `--compare-only --checkpoint 6000`은 해당 저장점이 있을 때만 `-diagnostic.json/png`로 내보내며, 미수렴·잠정 결과로 표시한다. 화면은 수렴 결과가 없을 때 이 진단 결과를 표시한다.

`--mesh fine`은 별도의 세밀한 격자를 계산한다. `--compare-only`는 현재 로그의 수렴한 시각에서 측정점 추출과 그래프만 다시 생성한다. 기본 화면은 `artifacts/minibat-coarse.json`을 표시한다. 한 격자의 결과만으로 격자 독립성·정밀한 실험 재현을 주장하지 않는다.

자료와 가정: [3D 데이터 조사](docs/3d-dataset-research.md), [3D 실행 사양과 결과](docs/minibat-validation.md).

## 여러 방 주택의 실측 비교

[Fraunhofer Twin Houses Annex 71 v2](https://fordatis.fraunhofer.de/handle/fordatis/161.2)를 사용한다. 실제 O5 주택의 도면, 5개 실내 위치와 급기의 CO₂/SF₆, 기계 환기량, 문·창문 상태, 기상 자료를 확보했다. **CC BY-SA 4.0**이며 가공 측정 자료에도 동일 라이선스와 출처를 표시한다. 선택 원본과 SHA256은 `data/twinhouse/raw/`에 있다.

**주택 전체 3D 화면:** <http://127.0.0.1:8765/twinhouse3d.html>. 회전·확대, 지상층/상층, 수평 단면, 농도/유속/온도와 60분 농도 재생을 제공한다. 63,241개 3D 셀에서 계산하며, 5개 농도 채널과 문틀의 세 높이 풍속을 비교한다. 지하실은 실험 공기구역에 속하지 않아 제외한다. 주입·시각 조건, 지붕 치수 불일치, 벽면 온도 대용값, 문틈 생략과 센서 위치 가정은 [3D 실행 사양](docs/twinhouse-3d-experiment.md) 및 [원자료 감사](docs/twinhouse-3d-source-audit.md)에 기록했다. 미수렴 저장점은 화면과 API에 명시하며 검증 완료 결과로 취급하지 않는다.

```sh
uv run python -m scripts.prepare_twinhouse_data
uv run python -m scripts.audit_twinhouse_timing
uv run python -m airlab.twinhouse3d
```

기류 수렴 후에 비교 결과를 내보낸다. 미수렴 저장점의 명시적인 진단 비교는 `--compare-only --diagnostic --checkpoint <저장시각>`을 사용한다. 3D 농도는 최초 관측값과 측정 경계조건에서 시작하며, 이후 실내 관측값으로 맞추지 않는다.

**4개 공기구역의 평균 농도 비교:**

```sh
uv run python -m scripts.prepare_twinhouse_data
uv run python -m airlab.twinhouse
uv run python -m unittest discover -s tests -v
uv run python -m airlab.server
```

화면: <http://127.0.0.1:8765/twinhouse.html>. 지상층 공용 공간·주방·침실·상층의 4구역 질량수지 모델로 첫 비교를 만들었다. 2019년 4월 1일 이전 13개 구간으로 유효 교환량을 추정하고 이후 8개 구간의 60분 농도를 비교했다. 초기값을 제외한 5채널 240점의 RMSE는 98.8ppm이다.

**진단용 결과이며 정확도 검증은 미완료다.** 층간 계수가 추정 하한에 걸리고, 주입 신호가 0인데 일부 농도가 다시 상승한다. 이런 구간을 임의로 제거하지 않았다. 그림의 연결도는 공기구역 관계이며, 집 전체의 3D 기류를 계산한 결과가 아니다. 침실에는 농도 관측이 없고 이번 모델에서는 격리한 가정이다. SF₆는 확보·변환했지만 주입 기록 부족으로 이번 모델 점수에는 사용하지 않았다.

자료 선택과 한계: [여러 방 공개 데이터 조사](docs/multiroom-dataset-research.md), [비교 사양·재현·결과](docs/twinhouse-experiment.md).

## 2D 화면에서 할 수 있는 일

- 60분 동안 급기량이 바뀌는 시점과 전후 풍량을 지정한다.
- CO₂ 발생량·이동 시점·새 위치를 바꾼다. 처음 발생 위치는 `(2.0, 1.5)m`이다. y는 천장에서 아래 방향이다.
- 가상 센서 잡음과 추정기의 공기 교환량 오차를 조절한다.
- 후보 9곳의 센서를 직접 켜고 끄며 가상 정답과 모델 추정을 비교한다.
- 최대 4개까지 모든 조합을 비교해 탐색 시나리오의 최소 배치를 찾는다.
- 선택에 사용하지 않은 현재 시나리오에서 오차 기준 충족 여부를 확인한다.

## 2D 계산의 구분

| 단계 | 실제 구현 |
| --- | --- |
| 유동 | OpenFOAM 2412 `simpleFoam`, 정상 비압축성 k–ε RANS, 2D empty 경계 |
| 실측 비교 | IEA Annex 20의 부호 있는 수평 유속 106점과 비교, 4,500셀·18,000셀 격자 |
| 변화하는 환경 | 풍량 0.5·1·1.5배에서 각각 계산한 CFD 유동장을 전환 |
| CO₂ 가상 정답 | CFD 면 유량·난류 점성을 이용한 보존형 유한체적 이류·확산, 2초 implicit Euler |
| 센서 | 고정된 9개 후보 셀에서 30초마다 측정, 독립 가우시안 잡음 |
| 추정 | 별도 학습 시나리오 6개에서 만든 POD 10모드와 미지 발생원 6개의 Kalman 모델 |
| 배치 선택 | 별도 탐색 시나리오 3개, 0~4개 조합 전수 비교 |
| 검증 | 사용자가 설정한 현재 시나리오는 배치 선택에 전달하지 않음 |

CFD 형상은 9m 길이·3m 높이 단면이다. 계산 깊이는 0.1m이고, CO₂ 질량 환산에는 폭 3m로 균일하다고 가정한다. 외기 CO₂ 420ppm, 초기 실내 620ppm이다. CO₂ 발생량은 L/h 입력이며 초기 농도·발생량·실제 발생 위치는 추정기 정답 입력으로 제공하지 않는다. 추정기는 알려진 급기 전환과 선택된 센서만 사용해 발생원을 추정한다.

오차는 각 셀의 부피를 가중한 공간 RMSE의 시간상 95백분위이다. 초기 상태 추정 구간 2분을 제외한다. 기본 25ppm은 이 실험의 설계 기준이며 건강·환기 규정 기준이 아니다. 평균 오차가 작아도 국소 최대 농도 오차가 클 수 있다.

## 해석 범위

Annex 20과 MINIBAT에서는 유속을 실측과 비교한다. Annex 20은 축소 모형의 정규화 자료이고 MINIBAT는 실물 크기 시험실 자료다. Twin House에서는 CO₂와 제한적인 문틀 풍속을 비교하지만 물리적 정확도 검증은 미완료다. 2D 풍량 전환은 준정상 근사로, 농도는 연속적으로 변화하지만 유동장 자체는 즉시 전환된다. 주택 3D는 한 구간의 문·환기 상태와 부력 기류를 계산하며, 가구·문틈·외피 침기 및 모든 실제 열 경계조건을 재현하지는 않는다.

학습·탐색·검증 시나리오는 구분되지만 같은 가상 수송 모델 계열이다. 이는 모델 내부의 일반화 실험이며, 실제 집에서 필요한 센서 수를 입증하지 않는다. 기본 실험에서 탐색을 통과한 배치가 별도 조건에서 실패하는 결과도 그대로 표시한다.

## 파일

- `data/annex20/`: 원본 PDF/XLS, SHA256·출처, 추출한 측정값.
- `data/minibat/`: CC BY 4.0 원본 ZIP·메타데이터·출처, 행을 보존한 등온 유속 JSON.
- `airlab/minibat.py`: 3D 격자·계산·측정 좌표 추출·성분별 비교·그래프.
- `data/twinhouse/`, `scripts/prepare_twinhouse_data.py`: 주택 공개 측정 원본·출처와 시간 정렬용 데이터 변환.
- `airlab/twinhouse.py`: 4개 공기구역의 CO₂ 계산·시간 분리 평가·진단 결과.
- `airlab/twinhouse3d.py`: 주택 3D 형상·부력 RANS·보존형 농도 수송·실측 비교와 전체 필드 출력.
- `scripts/audit_twinhouse_timing.py`: 주입 신호 정렬과 10/60분 관측 평균의 재현 가능한 감사.
- `airlab/cfd.py`: OpenFOAM 케이스 생성·실행·물리량 추출·실측 비교.
- `airlab/experiment.py`: 동적 수송·부분 관측 추정·배치 탐색.
- `airlab/server.py`, `web/`: 로컬 API와 실험 화면.
- `artifacts/`: 계산 결과, 배치 평가 JSON, `benchmark.png`·`benchmark.pdf` 과학 그래프.
- [벤치마크 사양](docs/annex20-spec.md), [공개 데이터 조사](docs/public-cfd-datasets.md), [실행 검증 결과와 한계](docs/validation-results.md).

원본 출처: [Aalborg University, IEA Annex 20](https://www.en.build.aau.dk/web/cfd-benchmarks/two-dimensional-benchmark-test). 이 저장소의 측정 파일은 출처와 함께 연구 재현을 위해 보존했다. 원본 페이지에는 별도의 재사용 라이선스가 명시되지 않아 프로젝트가 원자료에 새로운 라이선스를 부여하지 않는다.
