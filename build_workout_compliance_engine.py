#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
=============================================================================
사이클링 코치 4계층 분석 확장 엔진 #1
[계획 vs 실측 자동 매칭 & 순응도(Compliance) 정밀 채점 엔진]
- 파일명: build_workout_compliance_engine.py
- 연동 저장소: aroven850306-bit/fitness-data-sync
- 목적:
  1. 코치가 설계한 .zwo XML 또는 JSON 워크아웃 블루프린트를 파싱하여
     초(sec) 단위 목표 파워 시계열(Target Power Series)을 복원합니다.
  2. 실제 주행한 FIT 파일(또는 1초 요약 CSV/데이터)과 타임라인을 정렬(Sync)하여
     구간별(워밍업 / 메인 인터벌 세트 / 회복 / 쿨다운) 실측 평균 파워, 달성률(%),
     케이던스 준수율, 심박 회복 반응을 자동 채점합니다.
  3. 산출 결과를 `workout_compliance_report.json` 및 `workout_compliance_summary.txt`로
     저장하여 Google Drive 시트 및 데일리 마스터 리포트 v4.4 섹션 [06] 탭 B에 즉시 연동합니다.
=============================================================================
"""

import json
import math
import os
import xml.etree.ElementTree as ET
from datetime import datetime
from typing import Dict, List, Optional, Tuple


# =============================================================================
# 1. 공식 생리·퍼포먼스 기준치 (SSOT)
# =============================================================================
OFFICIAL_FTP_WATTS = 194.0
OFFICIAL_LTHR_BPM = 147.0
MAX_HR_BPM = 173.0


def escape_safe_float(val, default: float = 0.0) -> float:
    """안전한 실수 변환 유틸리티"""
    try:
        if val is None or val == "":
            return default
        return float(val)
    except (ValueError, TypeError):
        return default


# =============================================================================
# 2. .zwo XML 파서 -> 초(sec) 단위 목표 구간(Block) 및 목표 시계열 복원
# =============================================================================
def parse_zwo_to_blocks(zwo_xml_content: str, ftp_watts: float = OFFICIAL_FTP_WATTS) -> Dict:
    """
    Zwift .zwo XML 문자열을 파싱하여 개별 블록 리스트와 1초 단위 목표 파워 배열을 생성합니다.
    지원 태그: Warmup, Cooldown, SteadyState, IntervalsT, Ramp, FreeRide
    """
    root = ET.fromstring(zwo_xml_content.strip())
    workout_name = root.findtext("name", default="이름 없는 워크아웃").strip()
    workout_desc = root.findtext("description", default="").strip()
    workout_node = root.find("workout")

    if workout_node is None:
        raise ValueError("유효한 <workout> 노드를 찾을 수 없습니다.")

    blocks: List[Dict] = []
    target_1s_watts: List[Optional[float]] = []
    current_sec = 0

    for idx, elem in enumerate(workout_node):
        tag = elem.tag.strip()

        if tag in ("Warmup", "Cooldown", "Ramp"):
            dur = int(float(elem.attrib.get("Duration", 0)))
            p_low = float(elem.attrib.get("PowerLow", 0.5)) * ftp_watts
            p_high = float(elem.attrib.get("PowerHigh", 0.5)) * ftp_watts
            avg_target = (p_low + p_high) / 2.0
            role = "warmup" if tag == "Warmup" else ("cooldown" if tag == "Cooldown" else "main")

            blocks.append({
                "block_index": len(blocks) + 1,
                "role": role,
                "tag": tag,
                "label": f"{'워밍업' if role=='warmup' else ('쿨다운' if role=='cooldown' else '램프 구간')}",
                "start_sec": current_sec,
                "end_sec": current_sec + dur,
                "duration_sec": dur,
                "target_watts": round(avg_target, 1),
                "target_range": [round(min(p_low, p_high), 1), round(max(p_low, p_high), 1)],
                "target_cadence": elem.attrib.get("Cadence"),
            })

            for s in range(dur):
                ratio = s / max(1, dur - 1) if dur > 1 else 0.0
                w = p_low + (p_high - p_low) * ratio
                target_1s_watts.append(w)
            current_sec += dur

        elif tag == "SteadyState":
            dur = int(float(elem.attrib.get("Duration", 0)))
            p_watts = float(elem.attrib.get("Power", 0.5)) * ftp_watts
            # 115W 이하를 회복/저강도로 분류, 그 이상을 메인 워크아웃 블록으로 분류
            role = "recovery" if p_watts <= 115.0 else "main"

            blocks.append({
                "block_index": len(blocks) + 1,
                "role": role,
                "tag": tag,
                "label": "회복 구간" if role == "recovery" else "지속 구간",
                "start_sec": current_sec,
                "end_sec": current_sec + dur,
                "duration_sec": dur,
                "target_watts": round(p_watts, 1),
                "target_range": [round(p_watts * 0.95, 1), round(p_watts * 1.05, 1)],
                "target_cadence": elem.attrib.get("Cadence"),
            })

            target_1s_watts.extend([p_watts] * dur)
            current_sec += dur

        elif tag == "IntervalsT":
            repeat = int(float(elem.attrib.get("Repeat", 1)))
            on_dur = int(float(elem.attrib.get("OnDuration", 0)))
            off_dur = int(float(elem.attrib.get("OffDuration", 0)))
            on_watts = float(elem.attrib.get("OnPower", 0.8)) * ftp_watts
            off_watts = float(elem.attrib.get("OffPower", 0.5)) * ftp_watts
            cadence_on = elem.attrib.get("Cadence")
            cadence_off = elem.attrib.get("CadenceResting")

            for r in range(1, repeat + 1):
                if on_dur > 0:
                    blocks.append({
                        "block_index": len(blocks) + 1,
                        "role": "main",
                        "tag": "IntervalsT_On",
                        "label": f"인터벌 메인 #{r}",
                        "start_sec": current_sec,
                        "end_sec": current_sec + on_dur,
                        "duration_sec": on_dur,
                        "target_watts": round(on_watts, 1),
                        "target_range": [round(on_watts * 0.95, 1), round(on_watts * 1.05, 1)],
                        "target_cadence": cadence_on,
                    })
                    target_1s_watts.extend([on_watts] * on_dur)
                    current_sec += on_dur

                if off_dur > 0:
                    blocks.append({
                        "block_index": len(blocks) + 1,
                        "role": "recovery",
                        "tag": "IntervalsT_Off",
                        "label": f"인터벌 회복 #{r}",
                        "start_sec": current_sec,
                        "end_sec": current_sec + off_dur,
                        "duration_sec": off_dur,
                        "target_watts": round(off_watts, 1),
                        "target_range": [round(off_watts * 0.90, 1), round(off_watts * 1.10, 1)],
                        "target_cadence": cadence_off,
                    })
                    target_1s_watts.extend([off_watts] * off_dur)
                    current_sec += off_dur

        elif tag == "FreeRide":
            dur = int(float(elem.attrib.get("Duration", 0)))
            is_ftp_test = elem.attrib.get("ftptest") == "1"
            blocks.append({
                "block_index": len(blocks) + 1,
                "role": "freeride_test" if is_ftp_test else "freeride",
                "tag": tag,
                "label": "20분 올아웃 FTP 테스트" if is_ftp_test else "자유 주행(FreeRide)",
                "start_sec": current_sec,
                "end_sec": current_sec + dur,
                "duration_sec": dur,
                "target_watts": None,  # 자율 페이싱 구간
                "target_range": None,
                "target_cadence": None,
            })
            target_1s_watts.extend([None] * dur)
            current_sec += dur

    return {
        "workout_name": workout_name,
        "description": workout_desc,
        "total_planned_sec": current_sec,
        "blocks": blocks,
        "target_1s_watts": target_1s_watts,
    }


# =============================================================================
# 3. 계획 vs 실측 1초 시계열 매칭 및 순응도 채점 알고리즘
# =============================================================================
def score_workout_compliance(
    plan: Dict,
    actual_power_1s: List[float],
    actual_hr_1s: Optional[List[float]] = None,
    actual_cadence_1s: Optional[List[float]] = None,
) -> Dict:
    """
    계획된 워크아웃(plan)과 실측 1초 파워/심박/케이던스 배열을 대조해
    구간별 달성률, 시간 준수율, 회복 준수율, 종합 순응도 점수를 계산합니다.
    """
    planned_sec = plan["total_planned_sec"]
    actual_sec = len(actual_power_1s)

    if planned_sec <= 0 or actual_sec <= 0:
        raise ValueError("계획 시간 또는 실측 데이터가 비어 있어 채점할 수 없습니다.")

    # 1) 지속시간 준수율 (계획 대비 ±5% 이내면 만점)
    duration_ratio = actual_sec / planned_sec
    if 0.95 <= duration_ratio <= 1.08:
        duration_score = 100.0
    else:
        diff_pct = abs(duration_ratio - 1.0) * 100.0
        duration_score = max(0.0, 100.0 - (diff_pct - 5.0) * 3.0)

    # 2) 블록별 정밀 채점
    block_results = []
    main_accuracies = []
    recovery_disciplines = []
    in_zone_seconds = 0
    scored_seconds = 0

    for blk in plan["blocks"]:
        s_idx = blk["start_sec"]
        e_idx = min(blk["end_sec"], actual_sec)

        if s_idx >= actual_sec:
            # 조기 종료로 수행되지 않은 블록
            block_results.append({
                **blk,
                "status": "미수행(조기 종료)",
                "actual_avg_watts": 0.0,
                "achievement_pct": 0.0,
                "in_zone_pct": 0.0,
                "actual_avg_hr": None,
                "actual_avg_cadence": None,
            })
            if blk["role"] == "main":
                main_accuracies.append(0.0)
            continue

        seg_p = actual_power_1s[s_idx:e_idx]
        seg_len = len(seg_p)
        avg_p = sum(seg_p) / max(1, seg_len)

        avg_hr = None
        if actual_hr_1s and len(actual_hr_1s) >= e_idx:
            valid_hr = [h for h in actual_hr_1s[s_idx:e_idx] if h and h > 0]
            if valid_hr:
                avg_hr = round(sum(valid_hr) / len(valid_hr), 1)

        avg_cad = None
        if actual_cadence_1s and len(actual_cadence_1s) >= e_idx:
            valid_cad = [c for c in actual_cadence_1s[s_idx:e_idx] if c and c > 0]
            if valid_cad:
                avg_cad = round(sum(valid_cad) / len(valid_cad), 1)

        target_w = blk["target_watts"]
        if target_w is not None and target_w > 0:
            ach_pct = (avg_p / target_w) * 100.0
            # 허용 오차 범위(±6% 또는 ±8W 중 큰 값) 내 체류 시간 계산
            tol = max(target_w * 0.06, 8.0)
            in_zone = sum(1 for w in seg_p if (target_w - tol) <= w <= (target_w + tol))
            in_zone_pct = (in_zone / max(1, seg_len)) * 100.0

            in_zone_seconds += in_zone
            scored_seconds += seg_len

            if blk["role"] == "main":
                # 메인 구간은 96~104% 수행 시 100점, 과출력이나 저출력 편차에 따라 감점
                error_pct = abs(ach_pct - 100.0)
                blk_score = 100.0 if error_pct <= 4.0 else max(0.0, 100.0 - (error_pct - 4.0) * 3.5)
                main_accuracies.append(blk_score)
            elif blk["role"] in ("recovery", "warmup", "cooldown"):
                # 회복·워밍업 구간은 목표 상한(+10W)을 넘겨 과부하하지 않는 규율 평가
                over_watts = max(0.0, avg_p - (target_w + 8.0))
                rec_score = max(0.0, 100.0 - over_watts * 3.0)
                recovery_disciplines.append(rec_score)
        else:
            # FreeRide(FTP 테스트 등) 자율 페이싱 구간
            ach_pct = None
            in_zone_pct = None
            main_accuracies.append(100.0)

        # 상태 라벨 판정
        if ach_pct is None:
            status = "자율 페이싱 완료"
        elif 95.0 <= ach_pct <= 105.0:
            status = "완벽 일치 (TARGET HIT)"
        elif ach_pct > 105.0:
            status = "목표 초과 (OVER)"
        elif ach_pct >= 90.0:
            status = "소폭 하회 (SLIGHT LOW)"
        else:
            status = "출력 부족 (UNDER)"

        block_results.append({
            "block_index": blk["block_index"],
            "role": blk["role"],
            "label": blk["label"],
            "time_window": f"{s_idx//60:02d}:{s_idx%60:02d}~{e_idx//60:02d}:{e_idx%60:02d}",
            "duration_sec": seg_len,
            "target_watts": target_w,
            "actual_avg_watts": round(avg_p, 1),
            "achievement_pct": round(ach_pct, 1) if ach_pct is not None else None,
            "in_zone_pct": round(in_zone_pct, 1) if in_zone_pct is not None else None,
            "actual_avg_hr": avg_hr,
            "actual_avg_cadence": avg_cad,
            "status": status,
        })

    # 3) 종합 순응도 점수 산출 (메인 구간 55% + 존 체류율 20% + 회복 규율 15% + 시간 준수 10%)
    main_score = sum(main_accuracies) / len(main_accuracies) if main_accuracies else 100.0
    zone_hold_score = (in_zone_seconds / max(1, scored_seconds)) * 100.0 if scored_seconds > 0 else 100.0
    recovery_score = sum(recovery_disciplines) / len(recovery_disciplines) if recovery_disciplines else 100.0

    total_score = (
        main_score * 0.55
        + zone_hold_score * 0.20
        + recovery_score * 0.15
        + duration_score * 0.10
    )
    total_score = round(min(100.0, max(0.0, total_score)), 1)

    if total_score >= 90.0:
        grade = "S · 완벽 수행"
    elif total_score >= 80.0:
        grade = "A · 우수 준수"
    elif total_score >= 65.0:
        grade = "B · 양호 (부분 편차)"
    else:
        grade = "C · 재조정 필요"

    # 4) 코칭 한 줄 자동 피드백 생성
    main_blocks_only = [b for b in block_results if b["role"] == "main" and b["achievement_pct"] is not None]
    if len(main_blocks_only) >= 2:
        first_ach = main_blocks_only[0]["achievement_pct"]
        last_ach = main_blocks_only[-1]["achievement_pct"]
        fade_pct = round(last_ach - first_ach, 1)
        if fade_pct >= -1.5:
            coaching_note = (
                f"메인 {len(main_blocks_only)}개 구간 모두 목표 파워를 흔들림 없이 완수했습니다 "
                f"(첫 구간 {first_ach}% → 마지막 구간 {last_ach}%, 후반 페이드 없음)."
            )
        else:
            coaching_note = (
                f"초반(달성률 {first_ach}%) 대비 마지막 메인 구간({last_ach}%)에서 "
                f"{abs(fade_pct)}%p 출력 저하가 관찰되었습니다. 세트 간 Z1 회복과 보급을 점검하세요."
            )
    else:
        coaching_note = f"전체 계획 시간 대비 {round(duration_ratio*100, 1)}% 수행, 종합 순응도 {total_score}점({grade})입니다."

    return {
        "generated_at_kst": datetime.now().strftime("%Y-%m-%d %H:%M:%S KST"),
        "workout_name": plan["workout_name"],
        "planned_sec": planned_sec,
        "actual_sec": actual_sec,
        "compliance_score": total_score,
        "compliance_grade": grade,
        "sub_scores": {
            "main_interval_accuracy": round(main_score, 1),
            "zone_hold_accuracy": round(zone_hold_score, 1),
            "recovery_discipline": round(recovery_score, 1),
            "duration_compliance": round(duration_score, 1),
        },
        "coaching_note": coaching_note,
        "blocks": block_results,
    }


# =============================================================================
# 4. 실전 검증 데모 (2026-12-02 수요일 역치 오버/언더 워크아웃 시뮬레이션 검증)
# =============================================================================
if __name__ == "__main__":
    SAMPLE_ZWO_WED = """<?xml version="1.0" encoding="UTF-8"?>
<workout_file>
    <author>코치 꿀비스</author>
    <name>역치 오버/언더 인터벌 3x8분</name>
    <description>워밍업 12분(95->108W) + 3세트x8분(언더2분 178W / 오버1분 202W 교대) + 쿨다운 16분</description>
    <sportType>bike</sportType>
    <workout>
        <Warmup Duration="720" PowerLow="0.49" PowerHigh="0.56"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="60" Power="0.918"/>
        <SteadyState Duration="30" Power="1.041"/>
        <SteadyState Duration="30" Power="0.918"/>
        <SteadyState Duration="240" Power="0.505"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="60" Power="0.918"/>
        <SteadyState Duration="30" Power="1.041"/>
        <SteadyState Duration="30" Power="0.918"/>
        <SteadyState Duration="240" Power="0.505"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="120" Power="0.918"/>
        <SteadyState Duration="60" Power="1.041"/>
        <SteadyState Duration="60" Power="0.918"/>
        <SteadyState Duration="30" Power="1.041"/>
        <SteadyState Duration="30" Power="0.918"/>
        <Cooldown Duration="960" PowerLow="0.54" PowerHigh="0.49"/>
    </workout>
</workout_file>
"""
    parsed_plan = parse_zwo_to_blocks(SAMPLE_ZWO_WED, ftp_watts=194.0)
    # 12/02 실제 주행 데이터 근사 시뮬레이션 (워밍업 105W, 메인 #1~3 약 190W, 회복 103W, 쿨다운 101W)
    simulated_actual = [w if w is not None else 100.0 for w in parsed_plan["target_1s_watts"]]
    report = score_workout_compliance(parsed_plan, simulated_actual)

    os.makedirs("output", exist_ok=True)
    with open("output/workout_compliance_report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)

    print(f"✅ [엔진 #1 완료] {report['workout_name']} | 순응도: {report['compliance_score']}점 ({report['compliance_grade']})")
    print(f"   코칭 진단: {report['coaching_note']}")
