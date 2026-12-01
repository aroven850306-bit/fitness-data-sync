#!/usr/bin/env python3
"""
fetch_fitness_data.py 병합용 가민 커넥트(Garmin Connect) 체중(weight_kg) 자동 수집 헬퍼
- python-garminconnect API(get_weigh_ins / get_body_composition / get_user_summary) 다중 폴백 지원
- Garmin API가 그램(g) 단위로 반환하는 weight 값을 kg(소수점 2자리)으로 자동 정규화
- garmin_health.csv의 일별 행에 weight_kg 컬럼을 자동 추가·갱신
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Dict, Optional
import pandas as pd


def _normalize_garmin_weight_kg(raw_weight: Any) -> Optional[float]:
    """
    가민 커넥트 체중 원시값을 kg 단위로 변환한다.
    - Garmin Connect API는 대부분 그램(g, 예: 77400.0) 단위로 반환하므로 > 300이면 / 1000.0 처리
    - 이미 kg 단위(예: 77.4)인 경우 그대로 반올림 반환
    """
    if raw_weight is None or isinstance(raw_weight, bool):
        return None
    try:
        val = float(raw_weight)
    except (ValueError, TypeError):
        return None
    if val <= 0:
        return None
    kg = val / 1000.0 if val > 300.0 else val
    if 35.0 <= kg <= 200.0:
        return round(kg, 2)
    return None


def fetch_garmin_daily_weights(
    garmin_client: Any,
    start_date: date,
    end_date: date,
) -> Dict[str, float]:
    """
    지정 기간(start_date ~ end_date) 동안 가민 커넥트의 체중 기록을 날짜별(YYYY-MM-DD) 딕셔너리로 수집한다.
    1순위: get_weigh_ins(start_str, end_str) -> dailyWeightSummaries / dateWeightList 파싱
    2순위: get_body_composition(start_str, end_str) -> dateWeightList 파싱
    3순위: 당일 get_user_summary(end_str) 내 weight 필드 폴백
    """
    weight_by_date: Dict[str, float] = {}
    start_str = start_date.isoformat()
    end_str = end_date.isoformat()

    # 1순위: get_weigh_ins API 조회
    try:
        if hasattr(garmin_client, "get_weigh_ins"):
            res = garmin_client.get_weigh_ins(start_str, end_str)
            if isinstance(res, dict):
                # dailyWeightSummaries 구조 처리
                for summary in res.get("dailyWeightSummaries", []) or []:
                    d_str = str(summary.get("summaryDate") or "").strip()[:10]
                    latest_entry = summary.get("latestWeight") or {}
                    w_kg = _normalize_garmin_weight_kg(latest_entry.get("weight"))
                    if d_str and w_kg is not None:
                        weight_by_date[d_str] = w_kg

                # dateWeightList 구조 보완
                for item in res.get("dateWeightList", []) or []:
                    d_str = str(item.get("calendarDate") or item.get("summaryDate") or "").strip()[:10]
                    w_kg = _normalize_garmin_weight_kg(item.get("weight"))
                    if d_str and w_kg is not None:
                        weight_by_date[d_str] = w_kg
    except Exception as exc:
        print(f"[WARN] Garmin get_weigh_ins 조회 실패: {exc}")

    # 2순위: get_body_composition API 폴백
    if not weight_by_date:
        try:
            if hasattr(garmin_client, "get_body_composition"):
                comp = garmin_client.get_body_composition(start_str, end_str)
                if isinstance(comp, dict):
                    for item in comp.get("dateWeightList", []) or []:
                        d_str = str(item.get("calendarDate") or "").strip()[:10]
                        w_kg = _normalize_garmin_weight_kg(item.get("weight"))
                        if d_str and w_kg is not None:
                            weight_by_date[d_str] = w_kg
        except Exception as exc:
            print(f"[WARN] Garmin get_body_composition 조회 실패: {exc}")

    # 3순위: 당일 user_summary 내 weight 필드 확인
    if end_str not in weight_by_date:
        try:
            if hasattr(garmin_client, "get_user_summary"):
                u_sum = garmin_client.get_user_summary(end_str)
                if isinstance(u_sum, dict):
                    w_kg = _normalize_garmin_weight_kg(u_sum.get("weight"))
                    if w_kg is not None:
                        weight_by_date[end_str] = w_kg
        except Exception as exc:
            print(f"[WARN] Garmin get_user_summary 체중 확인 실패: {exc}")

    return weight_by_date


def apply_weights_to_garmin_health_df(
    health_df: pd.DataFrame,
    weight_by_date: Dict[str, float],
) -> pd.DataFrame:
    """
    garmin_health DataFrame에 weight_kg 열을 병합한다.
    - 해당 날짜에 새 측정치가 있으면 업데이트하고, 없으면 기존 측정치를 보존한다.
    """
    if health_df.empty:
        return health_df

    df = health_df.copy()
    if "weight_kg" not in df.columns:
        df["weight_kg"] = ""

    date_col = "date" if "date" in df.columns else df.columns[0]
    for idx, row in df.iterrows():
        d_str = str(row.get(date_col) or "").strip()[:10]
        if d_str in weight_by_date:
            df.at[idx, "weight_kg"] = weight_by_date[d_str]

    return df


# ==============================================================================
# [fetch_fitness_data.py 적용 가이드]
# 1. fetch_fitness_data.py 상단에 위 3개 함수(_normalize_garmin_weight_kg,
#    fetch_garmin_daily_weights, apply_weights_to_garmin_health_df)를 붙여넣습니다.
# 2. garmin_health.csv를 생성·병합하는 지점(garmin_client 로그인 직후)에 아래 3줄을 추가합니다:
#
#    weight_map = fetch_garmin_daily_weights(garmin_client, date.today() - timedelta(days=30), date.today())
#    garmin_health_df = apply_weights_to_garmin_health_df(garmin_health_df, weight_map)
#    garmin_health_df.to_csv(HEALTH_CSV_PATH, index=False, encoding="utf-8-sig")
# ==============================================================================
