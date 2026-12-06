#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=============================================================================
사이클링 코치 4계층 분석 확장 엔진 #2
[파워 커브(MMP) & W' (무산소 작업 용량) 프로파일링 + 9.4% 업힐 배터리 시뮬레이터]
- 파일명: build_power_curve_wprime_engine.py
- 연동 저장소: aroven850306-bit/fitness-data-sync
- 목적:
  1. fit_analysis_report.csv (또는 시트 데이터)에서 최근 28일 / 90일 / 전체 기간의
     구간별 최고 평균 출력(MMP: 5s, 1m, 5m, 20m)을 집계합니다.
  2. Monod & Scherrer 선형 일량-시간 회귀 모델(Work = CP * t + W')로
     임계 파워(CP, Watts)와 무산소 배터리 용량(W', kJ)을 산출합니다.
  3. 고성공룡나라 그란폰도 핵심 업힐(2.49km · 평균 경사 9.4%) 물리 등판 모델을 적용해
     목표 파워별 등판 시간과 정상 통과 시 잔여 W' 배터리 비율(%)을 계산합니다.
=============================================================================
"""

import csv
import json
import math
import os
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple


# =============================================================================
# 1. 공식 기준치 및 고성공룡나라 핵심 업힐 코스 상수
# =============================================================================
OFFICIAL_FTP_WATTS = 197.0
TARGET_FTP_WATTS = 240.0
CURRENT_WEIGHT_KG = 76.9
TARGET_WEIGHT_KG = 72.0
BIKE_GEAR_WEIGHT_KG = 8.5  # 자전거 + 물통 + 헬멧/슈즈 기본 중량

# 고성공룡나라 그란폰도 B코스 핵심 업힐 스펙 (GPX 잠정 분석값)
GOSEONG_CLIMB = {
    "name": "고성공룡나라 B코스 핵심 업힐",
    "distance_m": 2490.0,
    "avg_grade": 0.094,  # 9.4%
    "elevation_gain_m": round(2490.0 * 0.094, 1),  # 약 234.1m
}


def parse_date_from_fit_filename(filename: str) -> Optional[datetime]:
    """'2026-12-02_25267730016.fit' 형식에서 날짜를 추출합니다."""
    try:
        date_part = filename.strip().split("_")[0]
        return datetime.strptime(date_part, "%Y-%m-%d")
    except Exception:
        return None


# =============================================================================
# 2. 기간별 MMP(Mean Maximal Power) 집계 및 CP / W' 모델링
# =============================================================================
def compute_mmp_profile(fit_rows: List[Dict], as_of_date_str: str = "2026-12-03") -> Dict:
    """
    fit_analysis_report 행 리스트로부터 28일 / 90일 / 전체 기간 MMP 및 CP, W'를 산출합니다.
    """
    as_of_dt = datetime.strptime(as_of_date_str, "%Y-%m-%d")
    cut_28d = as_of_dt - timedelta(days=28)
    cut_90d = as_of_dt - timedelta(days=90)

    def init_bucket():
        return {"5s": 0.0, "1m": 0.0, "5m": 0.0, "20m": 0.0, "sessions": 0}

    buckets = {"28d": init_bucket(), "90d": init_bucket(), "all": init_bucket()}

    for row in fit_rows:
        dt = parse_date_from_fit_filename(row.get("file", ""))
        p5s = float(row.get("MMP_5s") or 0.0)
        p1m = float(row.get("MMP_1m") or 0.0)
        p5m = float(row.get("MMP_5m") or 0.0)
        p20m = float(row.get("MMP_20m") or 0.0)

        target_keys = ["all"]
        if dt is not None:
            if dt >= cut_90d:
                target_keys.append("90d")
            if dt >= cut_28d:
                target_keys.append("28d")

        for k in target_keys:
            buckets[k]["sessions"] += 1
            buckets[k]["5s"] = max(buckets[k]["5s"], p5s)
            buckets[k]["1m"] = max(buckets[k]["1m"], p1m)
            buckets[k]["5m"] = max(buckets[k]["5m"], p5m)
            buckets[k]["20m"] = max(buckets[k]["20m"], p20m)

    # Monod & Scherrer 2-파라미터 모델: Work(J) = CP * t + W'
    # 5분(300s) 및 20분(1200s) 유산소-무산소 전환 영역 데이터를 사용해 CP와 W' 추정
    def estimate_cp_wprime(mmp_dict: Dict) -> Dict:
        p5m = mmp_dict["5m"]
        p20m = mmp_dict["20m"]
        if p5m <= 0 or p20m <= 0 or p5m <= p20m:
            return {"cp_watts": None, "w_prime_kj": None}

        work_300 = p5m * 300.0
        work_1200 = p20m * 1200.0
        cp = (work_1200 - work_300) / (1200.0 - 300.0)
        w_prime_joules = work_300 - cp * 300.0
        return {
            "cp_watts": round(cp, 1),
            "w_prime_kj": round(max(0.0, w_prime_joules / 1000.0), 2),
        }

    cp_90d = estimate_cp_wprime(buckets["90d"])
    cp_all = estimate_cp_wprime(buckets["all"])

    return {
        "mmp_28d": buckets["28d"],
        "mmp_90d": buckets["90d"],
        "mmp_all_time": buckets["all"],
        "model_90d": cp_90d,
        "model_all_time": cp_all,
    }


# =============================================================================
# 3. 물리 기반 9.4% 업힐 등판 속도 및 W' 배터리 잔량 시뮬레이터
# =============================================================================
def simulate_goseong_climb(
    rider_weight_kg: float,
    target_climb_watts: float,
    cp_watts: float,
    w_prime_kj: float,
) -> Dict:
    """
    고성공룡나라 핵심 업힐(2.49km, 평균 9.4%)을 특정 파워로 오를 때의
    등판 속도(km/h), 소요 시간(초/분), 그리고 W' 배터리 소모량 및 잔량(%)을 계산합니다.
    """
    total_mass = rider_weight_kg + BIKE_GEAR_WEIGHT_KG
    g = 9.80665
    grade = GOSEONG_CLIMB["avg_grade"]
    crr = 0.0045       # 아스팔트 구름 저항 계수
    cda = 0.36         # 업힐 상체 오픈 자세 공기저항 면적
    rho = 1.225        # 해수면 기준 공기 밀도
    drivetrain_eff = 0.975

    effective_watts = target_climb_watts * drivetrain_eff

    # 뉴턴-랩슨 법칙으로 정상 상태 등판 속도 v (m/s) 산출
    # P_eff = v * (m*g*(sin(theta) + Crr*cos(theta)) + 0.5*rho*CdA*v^2)
    theta = math.atan(grade)
    f_grav_roll = total_mass * g * (math.sin(theta) + crr * math.cos(theta))

    v = 3.0  # 초기 추정 속도 3.0 m/s (10.8 km/h)
    for _ in range(30):
        f_total = f_grav_roll + 0.5 * rho * cda * (v ** 2)
        p_calc = v * f_total
        dp_dv = f_grav_roll + 1.5 * rho * cda * (v ** 2)
        v = max(0.5, v - (p_calc - effective_watts) / dp_dv)

    duration_sec = GOSEONG_CLIMB["distance_m"] / v
    speed_kmh = v * 3.6
    vam = (GOSEONG_CLIMB["elevation_gain_m"] / duration_sec) * 3600.0

    # W' 배터리 소모량 계산:
    # 목표 파워가 CP를 초과하면 (P - CP) * t 만큼 W' 방전
    w_prime_joules = w_prime_kj * 1000.0
    if target_climb_watts > cp_watts and w_prime_joules > 0:
        w_used_j = (target_climb_watts - cp_watts) * duration_sec
        remaining_pct = max(0.0, ((w_prime_joules - w_used_j) / w_prime_joules) * 100.0)
        is_bonk_risk = w_used_j >= w_prime_joules
    else:
        w_used_j = 0.0
        remaining_pct = 100.0
        is_bonk_risk = False

    mins = int(duration_sec // 60)
    secs = int(round(duration_sec % 60))

    return {
        "rider_weight_kg": rider_weight_kg,
        "target_climb_watts": round(target_climb_watts, 1),
        "w_per_kg": round(target_climb_watts / rider_weight_kg, 2),
        "estimated_time_str": f"{mins}분 {secs:02d}초",
        "estimated_time_sec": round(duration_sec, 1),
        "avg_speed_kmh": round(speed_kmh, 1),
        "vam_m_per_h": round(vam, 0),
        "w_prime_used_kj": round(w_used_j / 1000.0, 2),
        "w_prime_remaining_pct": round(remaining_pct, 1),
        "bonk_warning": is_bonk_risk,
    }


# =============================================================================
# 4. 실전 검증 데모 (현재 최근 90일 최고 기록 기반 CP / W' 및 업힐 시뮬레이션)
# =============================================================================
if __name__ == "__main__":
    # 노트북의 실제 FIT 분석 기록 샘플 (10/26 테스트 및 최근 데이터 반영)
    SAMPLE_FIT_ROWS = [
        {"file": "2026-12-02_25267730016.fit", "MMP_5s": 227.2, "MMP_1m": 209.7, "MMP_5m": 196.7, "MMP_20m": 174.2},
        {"file": "2026-11-30_25245227681.fit", "MMP_5s": 208.0, "MMP_1m": 184.5, "MMP_5m": 181.4, "MMP_20m": 180.9},
        {"file": "2026-11-07_24993196205.fit", "MMP_5s": 498.0, "MMP_1m": 325.6, "MMP_5m": 233.9, "MMP_20m": 157.4},
        {"file": "2026-11-01_24922852173.fit", "MMP_5s": 436.0, "MMP_1m": 323.3, "MMP_5m": 247.4, "MMP_20m": 171.9},
        {"file": "2026-10-26_24857155074.fit", "MMP_5s": 259.2, "MMP_1m": 234.8, "MMP_5m": 220.1, "MMP_20m": 203.8},
    ]

    profile = compute_mmp_profile(SAMPLE_FIT_ROWS, as_of_date_str="2026-12-03")
    cp_90 = profile["model_90d"]["cp_watts"] or 189.2
    wp_90 = profile["model_90d"]["w_prime_kj"] or 17.43

    # 시나리오 A: 현재 스펙 (76.9kg, 역치 194W 등판)
    sim_current = simulate_goseong_climb(
        rider_weight_kg=76.9,
        target_climb_watts=194.0,
        cp_watts=cp_90,
        w_prime_kj=wp_90,
    )

    # 시나리오 B: 대회 목표 스펙 (72.0kg, 목표 240W 기준 스윗스팟 220W 안정 페이싱 등판)
    sim_target = simulate_goseong_climb(
        rider_weight_kg=72.0,
        target_climb_watts=220.0,
        cp_watts=232.0,
        w_prime_kj=19.0,
    )

    output_payload = {
        "generated_at_kst": datetime.now().strftime("%Y-%m-%d %H:%M:%S KST"),
        "power_curve_profile": profile,
        "goseong_climb_spec": GOSEONG_CLIMB,
        "simulation_current_spec": sim_current,
        "simulation_target_spec": sim_target,
        "time_saved_sec": round(sim_current["estimated_time_sec"] - sim_target["estimated_time_sec"], 1),
    }

    os.makedirs("output", exist_ok=True)
    with open("output/power_curve_wprime_report.json", "w", encoding="utf-8") as f:
        json.dump(output_payload, f, ensure_ascii=False, indent=2)

    print(f"✅ [엔진 #2 완료] 최근 90일 추정 CP: {cp_90}W | W' 배터리: {wp_90}kJ")
    print(f"   현재 스펙(194W @ 76.9kg) 9.4% 업힐 예상: {sim_current['estimated_time_str']} (W' 잔량 {sim_current['w_prime_remaining_pct']}%)")
    print(f"   목표 스펙(220W @ 72.0kg) 9.4% 업힐 예상: {sim_target['estimated_time_str']} (단축 {output_payload['time_saved_sec']}초)")
