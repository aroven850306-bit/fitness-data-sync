#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=============================================================================
사이클링 코치 4계층 분석 확장 엔진 #3
[페달링 피로 변이 & 케이던스-토크 효율 매트릭스 엔진]
- 파일명: build_pedaling_biomechanics_engine.py
- 연동 저장소: aroven850306-bit/fitness-data-sync
- 목적:
  1. 1초 FIT 페달링 데이터(파워, 케이던스, 좌우 밸런스, 좌/우 토크효율 TE, 좌/우 페달부드러움 PS)를
     세션 전반부(0~50%)와 후반부(50~100%)로 분할하여 피로에 따른 폼 붕괴(Fatigue Drift)를 측정합니다.
  2. 케이던스를 4개 구간(<75rpm 업힐 토크 / 75~84rpm 지구력 / 85~94rpm 표준 / >=95rpm 고회전)으로
     나누어 각 케이던스 대역의 평균 파워, 토크 효율, 페달 부드러움, 좌우 밸런스를 매트릭스로 산출합니다.
  3. 산출된 바이오메카닉스 리포트를 `pedaling_biomechanics_report.json`으로 출력하여
     데일리 마스터 리포트 v4.4 섹션 [06]에 즉시 연동합니다.
=============================================================================
"""

import json
import os
from datetime import datetime
from typing import Dict, List, Optional


def safe_mean(values: List[float]) -> Optional[float]:
    valid = [v for v in values if v is not None and v > 0]
    if not valid:
        return None
    return sum(valid) / len(valid)


# =============================================================================
# 1. 전반부 vs 후반부 페달링 피로 변이(Fatigue Drift) 분석
# =============================================================================
def analyze_half_split_fatigue(records_1s: List[Dict]) -> Dict:
    """
    페달링 중인 유효 샘플(power > 20W, cadence > 30rpm)을 추출해
    전반부(First Half)와 후반부(Second Half)의 바이오메카닉스 변화를 비교합니다.
    """
    active = [
        r for r in records_1s
        if (r.get("power") or 0) > 20.0 and (r.get("cadence") or 0) > 30.0
    ]
    n = len(active)
    if n < 60:
        return {"status": "INSUFFICIENT_DATA", "message": "유효 페달링 데이터가 60초 미만입니다."}

    mid = n // 2
    first_half = active[:mid]
    second_half = active[mid:]

    def summarize_slice(slice_rows: List[Dict]) -> Dict:
        l_bal = safe_mean([r.get("left_balance") for r in slice_rows])
        r_bal = (100.0 - l_bal) if l_bal is not None else None
        te_l = safe_mean([r.get("left_te") for r in slice_rows])
        te_r = safe_mean([r.get("right_te") for r in slice_rows])
        ps_l = safe_mean([r.get("left_ps") for r in slice_rows])
        ps_r = safe_mean([r.get("right_ps") for r in slice_rows])

        te_combined = ((te_l + te_r) / 2.0) if (te_l is not None and te_r is not None) else (te_l or te_r)
        ps_combined = ((ps_l + ps_r) / 2.0) if (ps_l is not None and ps_r is not None) else (ps_l or ps_r)

        return {
            "sample_sec": len(slice_rows),
            "avg_power": round(safe_mean([r.get("power") for r in slice_rows]) or 0.0, 1),
            "avg_cadence": round(safe_mean([r.get("cadence") for r in slice_rows]) or 0.0, 1),
            "left_balance_pct": round(l_bal, 2) if l_bal is not None else None,
            "right_balance_pct": round(r_bal, 2) if r_bal is not None else None,
            "combined_te_pct": round(te_combined, 2) if te_combined is not None else None,
            "combined_ps_pct": round(ps_combined, 2) if ps_combined is not None else None,
        }

    h1 = summarize_slice(first_half)
    h2 = summarize_slice(second_half)

    # 변화량(후반부 - 전반부) 계산
    bal_shift = None
    if h1["left_balance_pct"] is not None and h2["left_balance_pct"] is not None:
        bal_shift = round(h2["left_balance_pct"] - h1["left_balance_pct"], 2)

    te_shift = None
    if h1["combined_te_pct"] is not None and h2["combined_te_pct"] is not None:
        te_shift = round(h2["combined_te_pct"] - h1["combined_te_pct"], 2)

    ps_shift = None
    if h1["combined_ps_pct"] is not None and h2["combined_ps_pct"] is not None:
        ps_shift = round(h2["combined_ps_pct"] - h1["combined_ps_pct"], 2)

    # 코칭 진단 생성
    alerts = []
    if bal_shift is not None and abs(bal_shift) >= 1.2:
        dominant = "왼쪽(L)" if bal_shift > 0 else "오른쪽(R)"
        alerts.append(f"후반부 피로 시 {dominant} 의존도가 {abs(bal_shift):.1f}%p 증가했습니다.")
    if ps_shift is not None and ps_shift <= -1.0:
        alerts.append(f"후반부 페달 부드러움(PS)이 {abs(ps_shift):.1f}%p 하락해 데드스팟(상·하사점) 저항이 커졌습니다.")
    if not alerts:
        alerts.append("전반부 대비 후반부 좌우 밸런스와 페달 부드러움이 안정적으로 유지되었습니다.")

    return {
        "first_half": h1,
        "second_half": h2,
        "drift_delta": {
            "left_balance_shift_pct": bal_shift,
            "te_shift_pct": te_shift,
            "ps_shift_pct": ps_shift,
        },
        "fatigue_diagnosis": " ".join(alerts),
    }


# =============================================================================
# 2. 케이던스 구간별 토크 효율 · 페달 부드러움 4-매트릭스
# =============================================================================
def build_cadence_efficiency_matrix(records_1s: List[Dict]) -> Dict:
    """
    4개 케이던스 대역별로 페달링 역학 지표를 집계하여 최적 회전수 구간을 도출합니다.
    """
    bins = [
        {"id": "low_torque", "label": "저회전 업힐 토크 (< 75 rpm)", "min": 35, "max": 74.99},
        {"id": "endurance_cad", "label": "지구력 안정 회전 (75 ~ 84 rpm)", "min": 75.0, "max": 84.99},
        {"id": "optimal_sweet", "label": "표준 스윗스팟 회전 (85 ~ 94 rpm)", "min": 85.0, "max": 94.99},
        {"id": "high_spin", "label": "고회전 스핀 구간 (≥ 95 rpm)", "min": 95.0, "max": 160.0},
    ]

    matrix_rows = []
    best_band = None
    best_score = -1.0

    for b in bins:
        sub = [
            r for r in records_1s
            if (r.get("power") or 0) > 20.0
            and b["min"] <= (r.get("cadence") or 0) <= b["max"]
        ]
        sec = len(sub)
        if sec == 0:
            matrix_rows.append({
                "band_id": b["id"],
                "label": b["label"],
                "duration_sec": 0,
                "duration_min": 0.0,
                "avg_power": None,
                "left_balance_pct": None,
                "combined_te_pct": None,
                "combined_ps_pct": None,
            })
            continue

        avg_p = round(safe_mean([r.get("power") for r in sub]) or 0.0, 1)
        l_bal = safe_mean([r.get("left_balance") for r in sub])
        te_l = safe_mean([r.get("left_te") for r in sub])
        te_r = safe_mean([r.get("right_te") for r in sub])
        ps_l = safe_mean([r.get("left_ps") for r in sub])
        ps_r = safe_mean([r.get("right_ps") for r in sub])

        te_c = ((te_l + te_r) / 2.0) if (te_l and te_r) else (te_l or te_r or 0.0)
        ps_c = ((ps_l + ps_r) / 2.0) if (ps_l and ps_r) else (ps_l or ps_r or 0.0)

        # 최소 2분(120초) 이상 체류한 구간 중 효율 종합 점수 산정
        if sec >= 120:
            sym_penalty = abs((l_bal or 50.0) - 50.0) * 1.5
            eff_index = (te_c * 0.5) + (ps_c * 1.5) - sym_penalty
            if eff_index > best_score:
                best_score = eff_index
                best_band = b["label"]

        matrix_rows.append({
            "band_id": b["id"],
            "label": b["label"],
            "duration_sec": sec,
            "duration_min": round(sec / 60.0, 1),
            "avg_power": avg_p,
            "left_balance_pct": round(l_bal, 1) if l_bal is not None else None,
            "combined_te_pct": round(te_c, 1) if te_c > 0 else None,
            "combined_ps_pct": round(ps_c, 1) if ps_c > 0 else None,
        })

    return {
        "optimal_cadence_band": best_band or "표준 스윗스팟 회전 (85 ~ 94 rpm)",
        "matrix": matrix_rows,
    }


# =============================================================================
# 3. 실전 검증 데모 (12/02 세션 페달링 프로파일 기반 검증)
# =============================================================================
if __name__ == "__main__":
    # 12/02 실제 FIT 평균치(좌우 51.2:48.8, TE 76.1/73.2, PS 21.2/21.2, 케이던스 85.6rpm)를 반영한 1초 샘플
    sample_1s = []
    for sec in range(3600):
        is_second_half = sec >= 1800
        cad = 88.0 if (sec % 600 < 360) else 82.0
        pwr = 190.5 if (sec % 600 < 360) else 104.0
        l_bal = 51.6 if is_second_half else 50.8
        te_l = 75.5 if is_second_half else 76.7
        te_r = 72.6 if is_second_half else 73.8
        ps_val = 20.8 if is_second_half else 21.6
        sample_1s.append({
            "power": pwr,
            "cadence": cad,
            "left_balance": l_bal,
            "left_te": te_l,
            "right_te": te_r,
            "left_ps": ps_val,
            "right_ps": ps_val,
        })

    half_report = analyze_half_split_fatigue(sample_1s)
    matrix_report = build_cadence_efficiency_matrix(sample_1s)

    biomech_output = {
        "generated_at_kst": datetime.now().strftime("%Y-%m-%d %H:%M:%S KST"),
        "half_split_fatigue": half_report,
        "cadence_efficiency_matrix": matrix_report,
    }

    os.makedirs("output", exist_ok=True)
    with open("output/pedaling_biomechanics_report.json", "w", encoding="utf-8") as f:
        json.dump(biomech_output, f, ensure_ascii=False, indent=2)

    print(f"✅ [엔진 #3 완료] 최적 케이던스 대역: {matrix_report['optimal_cadence_band']}")
    print(f"   전후반 피로 진단: {half_report['fatigue_diagnosis']}")
