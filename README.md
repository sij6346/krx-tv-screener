# KRX 50·150·200 정배열 고속 스크리너 (장마감 자동 업데이트 지원)

코스피·코스닥 전 종목 중 일봉 종가 기준 **MA50 > MA150 > MA200** 정배열 종목을 트레이딩뷰 스캐너 API로 고속 수집하고, **종가 ≥ MA50** 필터·**50일선 이격도(%) 내림차순 정렬**·**영업이익률(FY/TTM 및 3개년 컨센서스)**을 한눈에 보는 대시보드 프로젝트입니다.

## 폴더 구조

```text
krx-tv-screener/
├── .github/workflows/update-daily.yml  # 평일 16:10 KST 자동 수집 & 배포 워크플로
├── collect_krx_tv.py                   # 트레이딩뷰 수집 + 컨센서스 병합 + HTML 자동 빌드
├── dashboard_template.html             # 자동 빌드용 대시보드 템플릿
├── index.html / dashboard.html         # 최신 데이터가 내장된 대시보드 (GitHub Pages 진입점)
├── run_after_close.sh                  # macOS / Linux cron 실행 스크립트
├── run_after_close.bat                 # Windows 작업 스케줄러 실행 스크립트
├── data/
│   ├── krx_ma_aligned.csv
│   └── krx_ma_aligned.json
└── requirements.txt
```

## 방법 1: GitHub Pages로 완전 무료 자동 업데이트 구축 (가장 추천)
PC를 꺼두어도 **매 평일 오후 4시 10분(KST)** 장 마감 후 자동으로 데이터를 수집해 대시보드 웹페이지가 갱신됩니다.

1. GitHub에 새 저장소(Public 권장)를 만들고 이 폴더의 파일 전체(`.github/` 포함)를 올립니다.
2. 저장소 **Settings → Pages**에서 **Source: Deploy from a branch**, **Branch: `main` / `/ (root)`**를 선택해 저장합니다.
3. 저장소 **Actions** 탭에서 `Daily KRX MA Alignment Update` 워크플로를 **Run workflow**로 한 번 수동 실행해 동작을 확인합니다.
4. 이후 발급된 `https://<아이디>.github.io/<저장소명>/` 주소만 즐겨찾기해 두면 매일 장 마감 후 자동 갱신된 대시보드를 볼 수 있습니다.

## 방법 2: 내 PC에서 장 마감 후 자동 업데이트 (스케줄러)

### 사전 설치
```bash
pip install -r requirements.txt
```

### 수동 테스트
```bash
# 장 마감 후 당일 종가 기준 + 3개년 컨센서스 병합 + HTML 자동 갱신
python3 collect_krx_tv.py --basis close --with-consensus --build-html --out-dir data

# 장중에 어제(전일) 확정 종가 기준으로 수집할 때
python3 collect_krx_tv.py --basis prev --with-consensus --build-html --out-dir data
```

### macOS / Linux (cron 등록)
`crontab -e` 입력 후 아래 한 줄을 추가하면 평일 오후 4시 10분마다 자동 갱신됩니다.
```cron
10 16 * * 1-5 /bin/bash /절대경로/krx-tv-screener/run_after_close.sh
```

### Windows (작업 스케줄러)
1. **작업 스케줄러 → 기본 작업 만들기** 클릭
2. 트리거: **매주 (월~금) 오후 4:10**
3. 동작: **프로그램 시작 → `run_after_close.bat` 선택**
