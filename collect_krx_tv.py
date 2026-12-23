#!/usr/bin/env python3
"""
KRX 50·150·200 정배열 + 50→150일선 돌파 임박 + 주가 상대강도(RS 1~99) 고속 수집기
- 트레이딩뷰 한국 스캐너 API 1회 호출로 KRX 전 종목(~2,600개)을 받아와 시장 전체 백분위 RS(1~99)를 산출합니다.
- 1) 정배열 그룹: MA50 > MA150 > MA200 (50일선 이격 내림차순)
- 2) 돌파 임박 그룹: MA50 <= MA150 이면서 (MA150 - MA50) / MA150 <= 10% (차이 오름차순)
- --with-consensus 옵션으로 네이버 금융 3개년 영업이익률 컨센서스를 병합하고, --build-html로 대시보드를 자동 갱신합니다.
"""

import argparse
import csv
import json
import os
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional, Tuple

import requests

KST = timezone(timedelta(hours=9))
TV_SCANNER_URL = "https://scanner.tradingview.com/korea/scan"
DEFAULT_UA = (
    "Mozilla/5.0 (compatible; Google-Agent; "
    "+https://developers.google.com/crawling/docs/crawlers-fetchers/google-agent)"
)

TV_COLUMNS = [
    "name",                  # 0: 종목코드 (6자리)
    "description",           # 1: 종목명
    "exchange",              # 2: 거래소
    "sector.tr",             # 3: 섹터 (한국어)
    "close",                 # 4: 당일 종가/현재가
    "SMA50",                 # 5: 50일 단순이동평균
    "SMA150",                # 6: 150일 단순이동평균
    "SMA200",                # 7: 200일 단순이동평균
    "market_cap_basic",      # 8: 시가총액 (원)
    "Perf.YTD",              # 9: 연초 대비 수익률 (%)
    "operating_margin_ttm",  # 10: TTM 영업이익률 (%)
    "operating_margin_fy",   # 11: FY 영업이익률 (%)
    "indexes",               # 12: 소속 지수 목록
    "close[1]",              # 13: 전일 확정 종가
    "SMA50[1]",              # 14: 전일 50일선
    "SMA150[1]",             # 15: 전일 150일선
    "SMA200[1]",             # 16: 전일 200일선
    "Perf.3M",               # 17: 3개월 수익률 (%)
    "Perf.6M",               # 18: 6개월 수익률 (%)
    "Perf.Y",                # 19: 1년(12개월) 수익률 (%)
]


def clean_stock_name(raw_name: str) -> str:
    if not raw_name:
        return ""
    name = re.sub(r"보통주$", "", raw_name.strip())
    return name.strip() or raw_name.strip()


def infer_market(indexes_val) -> str:
    if isinstance(indexes_val, list):
        joined = " ".join(
            str(x.get("name", "") if isinstance(x, dict) else x)
            + " "
            + str(x.get("proname", "") if isinstance(x, dict) else "")
            for x in indexes_val
        ).upper()
        if "KOSDAQ" in joined:
            return "KOSDAQ"
        if "KOSPI" in joined:
            return "KOSPI"
    return "KRX"


def compute_rs_ratings(all_items: List[Dict]) -> None:
    """
    IBD / 마크 미너비니 스타일 주가 상대강도(RS Rating, 1~99) 계산.
    가중 수익률 = 0.4 * Perf.3M + 0.3 * Perf.6M + 0.3 * Perf.1Y (결측 시 가용 기간으로 보정)
    전체 KRX 보통주 유니버스 대비 백분위(1~99)로 산출합니다.
    """
    scored = []
    for idx, item in enumerate(all_items):
        p3 = item.get("perf3m")
        p6 = item.get("perf6m")
        p12 = item.get("perf1y")
        weights = []
        if p3 is not None:
            weights.append((0.4, p3))
        if p6 is not None:
            weights.append((0.3, p6))
        if p12 is not None:
            weights.append((0.3, p12))
        if weights:
            wsum = sum(w for w, _ in weights)
            score = sum(w * v for w, v in weights) / wsum
            item["rsRaw"] = round(score, 2)
            scored.append((score, idx))
        else:
            item["rsRaw"] = None
            item["rsRating"] = None

    scored.sort(key=lambda x: x[0])
    n = len(scored)
    if n <= 1:
        return
    for rank, (_, idx) in enumerate(scored):
        pct = int(round(1 + (rank / (n - 1)) * 98))
        all_items[idx]["rsRating"] = max(1, min(99, pct))


def fetch_krx_universe_and_screen(
    basis: str = "close",
    min_cap_uk: float = 0.0,
    max_breakout_gap: float = 10.0,
    user_agent: str = DEFAULT_UA,
) -> Tuple[int, List[Dict], List[Dict]]:
    """
    KRX 전 종목을 1회 조회해 RS(1~99)를 계산한 뒤:
    - aligned_rows : MA50 > MA150 > MA200 (50일선 이격 내림차순)
    - breakout_rows: MA50 <= MA150 이고 (MA150 - MA50)/MA150 <= max_breakout_gap% (차이 오름차순)
    """
    use_prev = basis == "prev"
    payload = {
        "filter": [
            {"left": "type", "operation": "in_range", "right": ["stock"]},
            {"left": "subtype", "operation": "in_range", "right": ["common", "foreign-issuer"]},
        ],
        "options": {"lang": "ko"},
        "markets": ["korea"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": TV_COLUMNS,
        "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
        "range": [0, 3500],
    }

    resp = requests.post(
        TV_SCANNER_URL,
        json=payload,
        headers={"User-Agent": user_agent, "Content-Type": "application/json"},
        timeout=25,
    )
    resp.raise_for_status()
    body = resp.json()
    total_universe = int(body.get("totalCount", 0))

    universe: List[Dict] = []
    for item in body.get("data", []):
        d = item.get("d", [])
        if len(d) < 20:
            continue
        code = str(d[0] or "").zfill(6)
        name = clean_stock_name(str(d[1] or ""))
        sector = str(d[3] or "기타").strip() or "기타"
        cur_close = float(d[4]) if d[4] is not None else 0.0
        cur_ma50 = float(d[5]) if d[5] is not None else 0.0
        cur_ma150 = float(d[6]) if d[6] is not None else 0.0
        cur_ma200 = float(d[7]) if d[7] is not None else 0.0
        marcap_uk = round(float(d[8]) / 1e8, 1) if d[8] is not None else 0.0
        ytd = round(float(d[9]), 2) if d[9] is not None else 0.0
        opm_ttm = round(float(d[10]), 2) if d[10] is not None else None
        opm_fy = round(float(d[11]), 2) if d[11] is not None else None
        market = infer_market(d[12])

        ref_close = float(d[13]) if (use_prev and d[13] is not None) else cur_close
        ref_ma50 = float(d[14]) if (use_prev and d[14] is not None) else cur_ma50
        ref_ma150 = float(d[15]) if (use_prev and d[15] is not None) else cur_ma150
        ref_ma200 = float(d[16]) if (use_prev and d[16] is not None) else cur_ma200

        perf3m = round(float(d[17]), 2) if d[17] is not None else None
        perf6m = round(float(d[18]), 2) if d[18] is not None else None
        perf1y = round(float(d[19]), 2) if d[19] is not None else None

        ma50_diff = round(((ref_close - ref_ma50) / ref_ma50) * 100, 2) if ref_ma50 > 0 else 0.0
        # 50일선이 150일선 돌파까지 남은 거리(%) = (MA150 - MA50) / MA150 * 100
        ma50_150_gap = round(((ref_ma150 - ref_ma50) / ref_ma150) * 100, 2) if ref_ma150 > 0 else None

        universe.append({
            "market": market,
            "code": code,
            "name": name,
            "sector": sector,
            "close": round(cur_close),
            "prevClose": round(ref_close),
            "ma50": round(ref_ma50),
            "ma150": round(ref_ma150),
            "ma200": round(ref_ma200),
            "prevMa50Diff": ma50_diff,
            "ma50To150Gap": ma50_150_gap,
            "marketCap": marcap_uk,
            "ytdReturn": ytd,
            "perf3m": perf3m,
            "perf6m": perf6m,
            "perf1y": perf1y,
            "rsRating": None,
            "opmTtm": opm_ttm,
            "opmFy": opm_fy,
            "opm2026": None,
            "opm2027": None,
            "opm2028": None,
        })

    # 전체 유니버스 기준 RS(1~99) 산출
    compute_rs_ratings(universe)

    aligned_rows: List[Dict] = []
    breakout_rows: List[Dict] = []

    for r in universe:
        if min_cap_uk > 0 and r["marketCap"] < min_cap_uk:
            continue
        if r["ma50"] <= 0 or r["ma150"] <= 0 or r["ma200"] <= 0:
            continue
        # 1) 50·150·200 정배열
        if r["ma50"] > r["ma150"] > r["ma200"]:
            aligned_rows.append(dict(r, group="aligned"))
        # 2) 50일선이 150일선 아래이지만 차이 10% 이내(돌파 임박 후보)
        elif r["ma50"] <= r["ma150"] and r["ma50To150Gap"] is not None and 0 <= r["ma50To150Gap"] <= max_breakout_gap:
            breakout_rows.append(dict(r, group="breakout"))

    aligned_rows.sort(key=lambda x: x["prevMa50Diff"], reverse=True)
    breakout_rows.sort(key=lambda x: x["ma50To150Gap"])
    return total_universe, aligned_rows, breakout_rows


def fetch_naver_consensus_one(
    code: str, base_year: int
) -> Tuple[str, Optional[str], Optional[float], Optional[float], Optional[float]]:
    from bs4 import BeautifulSoup

    url = f"https://finance.naver.com/item/main.naver?code={code}"
    headers = {"User-Agent": "Mozilla/5.0"}
    try:
        res = requests.get(url, headers=headers, timeout=6)
        res.raise_for_status()
        soup = BeautifulSoup(res.text, "lxml")

        market = None
        img = soup.select_one("div.description img")
        if img and img.has_attr("alt"):
            alt = img["alt"].upper()
            if "KOSPI" in alt or "코스피" in alt:
                market = "KOSPI"
            elif "KOSDAQ" in alt or "코스닥" in alt:
                market = "KOSDAQ"

        opms: Dict[int, float] = {}
        table = soup.select_one("table.tb_type1_ifrs")
        if table:
            head_rows = table.select("thead tr")
            if len(head_rows) >= 2:
                years = [th.get_text(strip=True)[:4] for th in head_rows[1].select("th")]
                for tr in table.select("tbody tr"):
                    th = tr.find("th")
                    if th and "영업이익률" in th.get_text():
                        tds = [td.get_text(strip=True).replace(",", "") for td in tr.select("td")]
                        for yr, val in zip(years, tds):
                            if yr.isdigit():
                                try:
                                    opms[int(yr)] = float(val)
                                except ValueError:
                                    pass
                        break
        return (
            code,
            market,
            opms.get(base_year),
            opms.get(base_year + 1),
            opms.get(base_year + 2),
        )
    except Exception:
        return code, None, None, None, None


def enrich_with_naver_consensus(rows: List[Dict], base_year: int, max_workers: int = 8) -> None:
    unique_codes = list({r["code"] for r in rows})
    results: Dict[str, Tuple] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        futures = [pool.submit(fetch_naver_consensus_one, c, base_year) for c in unique_codes]
        for fut in as_completed(futures):
            code, mkt, o0, o1, o2 = fut.result()
            results[code] = (mkt, o0, o1, o2)
    for r in rows:
        if r["code"] in results:
            mkt, o0, o1, o2 = results[r["code"]]
            if mkt:
                r["market"] = mkt
            r["opm2026"] = o0
            r["opm2027"] = o1
            r["opm2028"] = o2


def save_outputs(
    aligned_rows: List[Dict],
    breakout_rows: List[Dict],
    out_dir: str,
    collected_at: str,
    basis: str,
    total_universe: int,
) -> Tuple[str, str, str]:
    os.makedirs(out_dir, exist_ok=True)
    aligned_csv = os.path.join(out_dir, "krx_ma_aligned.csv")
    breakout_csv = os.path.join(out_dir, "krx_ma50_breakout.csv")
    json_path = os.path.join(out_dir, "krx_ma_aligned.json")

    fieldnames = [
        "group", "market", "code", "name", "sector", "rsRating",
        "prevClose", "close", "ma50", "ma150", "ma200",
        "prevMa50Diff", "ma50To150Gap", "marketCap", "ytdReturn",
        "opmTtm", "opmFy", "opm2026", "opm2027", "opm2028",
    ]
    for path, data_rows in [(aligned_csv, aligned_rows), (breakout_csv, breakout_rows)]:
        with open(path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            for r in data_rows:
                writer.writerow({k: ("" if r.get(k) is None else r.get(k)) for k in fieldnames})

    payload = {
        "source": f"TradingView Korea Scanner API ({basis})",
        "collectedAt": collected_at,
        "universeCount": total_universe,
        "alignedCount": len(aligned_rows),
        "breakoutCount": len(breakout_rows),
        "data": aligned_rows,
        "breakout": breakout_rows,
    }
    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    return aligned_csv, breakout_csv, json_path


def build_dashboard_html(
    aligned_rows: List[Dict],
    breakout_rows: List[Dict],
    template_path: str,
    out_paths: List[str],
    collected_at: str,
) -> None:
    if not os.path.exists(template_path):
        print(f"템플릿 파일이 없어 HTML 빌드를 건너뜁니다: {template_path}")
        return
    with open(template_path, encoding="utf-8") as f:
        tpl = f.read()

    aligned_json = json.dumps(aligned_rows, ensure_ascii=False, separators=(",", ":"))
    breakout_json = json.dumps(breakout_rows, ensure_ascii=False, separators=(",", ":"))
    html = (
        tpl.replace("__INITIAL_ALIGNED_JSON__", aligned_json)
        .replace("__INITIAL_BREAKOUT_JSON__", breakout_json)
        .replace("__COLLECTED_AT__", collected_at)
    )
    for out_path in out_paths:
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(html)
        print(f" - HTML: {out_path}")


def main():
    parser = argparse.ArgumentParser(description="트레이딩뷰 KRX 정배열·돌파임박·RS 고속 수집기")
    parser.add_argument("--basis", choices=["close", "prev"], default="close", help="기준 종가: close(장마감 종가) / prev(전일 종가)")
    parser.add_argument("--min-cap", type=float, default=0.0, help="최소 시가총액 (억 원 단위)")
    parser.add_argument("--max-gap", type=float, default=10.0, help="50→150 돌파 임박 최대 이격 (%, 기본 10)")
    parser.add_argument("--out-dir", type=str, default="data", help="결과 저장 디렉토리")
    parser.add_argument("--with-consensus", action="store_true", help="네이버 금융 3개년 영업이익률 컨센서스 병합")
    parser.add_argument("--base-year", type=int, default=datetime.now(KST).year, help="컨센서스 기준 연도")
    parser.add_argument("--workers", type=int, default=8, help="컨센서스 병렬 워커 수")
    parser.add_argument("--build-html", action="store_true", help="index.html과 dashboard.html 자동 갱신")
    parser.add_argument("--template", type=str, default="dashboard_template.html", help="HTML 템플릿 경로")
    args = parser.parse_args()

    t0 = time.time()
    print(f"[1/2] 트레이딩뷰 KRX 전 종목 스캔 및 RS(1~99) 산출 중 (basis={args.basis})...")
    total_uni, aligned, breakout = fetch_krx_universe_and_screen(
        basis=args.basis, min_cap_uk=args.min_cap, max_breakout_gap=args.max_gap
    )
    above = [r for r in aligned if r["prevClose"] >= r["ma50"]]
    print(
        f"      수집 완료 ({time.time() - t0:.2f}초): 전체 유니버스 {total_uni}종목 | "
        f"정배열 {len(aligned)}종목(50일선 위 {len(above)}) | 50→150 돌파임박(≤{args.max_gap:g}%) {len(breakout)}종목"
    )

    if args.with_consensus:
        t1 = time.time()
        print(f"[2/2] 네이버 금융 {args.base_year}~{args.base_year+2}E 영업이익률 컨센서스 병합 중...")
        enrich_with_naver_consensus(aligned + breakout, base_year=args.base_year, max_workers=args.workers)
        print(f"      컨센서스 병합 완료 ({time.time() - t1:.2f}초)")

    collected_at = datetime.now(KST).strftime("%Y-%m-%d %H:%M KST")
    a_csv, b_csv, j_path = save_outputs(aligned, breakout, args.out_dir, collected_at, args.basis, total_uni)
    print(f"저장 완료:\n - 정배열 CSV : {a_csv}\n - 돌파임박 CSV: {b_csv}\n - 통합 JSON  : {j_path}")

    if args.build_html:
        build_dashboard_html(aligned, breakout, args.template, ["index.html", "dashboard.html"], collected_at)


if __name__ == "__main__":
    main()
