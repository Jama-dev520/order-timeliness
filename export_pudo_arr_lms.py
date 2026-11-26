#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""导出「PUDO 点位的货被 LMS 上门揽收（sweeper）」的物流单。

口径（2026-11-26 与业务确认）：
    节点 = 事件的 vendorEventCode
    PUDO = vendorCode 'PU'，到点节点 = 'ARR'（Package dropped off）
    LMS  = vendorCode 'LM'，揽收节点 = 'shipment.picked_up'（Package departed drop off）
    要求：同一单里 ARR 之后出现 shipment.picked_up（不要求紧邻，中间可能还有 DRT/DEL 等）

字段与 PUP→SPX 那份保持一致：
    物流单号 / 下个节点供应商 / 供应商节点 / 供应商事件描述 / 供应商节点操作时间

用法：
    python export_pudo_arr_lms.py                # 用最新一轮快照 data/_ev_run.json
    python export_pudo_arr_lms.py --cache x.json
    python export_pudo_arr_lms.py --csv
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import export_pup_next as ep

DATA_DIR = Path(__file__).resolve().parent / "data"
PUDO_VENDOR, PUDO_NODE = "PU", "ARR"
LMS_VENDOR, LMS_NODE = "LM", "shipment.picked_up"
COLS = ep.COLS


def collect(pairs: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for item in pairs:
        rec = item.get("rec") or {}
        tn = str(rec.get("trackingNumber") or rec.get("lastMileWaybill") or "").strip()
        evs = item.get("evs") or []
        if not tn or not evs:
            continue
        ordered = sorted(evs, key=ep._sort_key)

        # 首次到点（ARR），再往后找第一条 LMS 揽收
        arr_i = next((i for i, e in enumerate(ordered)
                      if str(e.get("vendorCode") or "").upper() == PUDO_VENDOR
                      and str(e.get("vendorEventCode") or "").upper() == PUDO_NODE), None)
        if arr_i is None:
            continue
        pick = next((e for e in ordered[arr_i + 1:]
                     if str(e.get("vendorCode") or "").upper() == LMS_VENDOR
                     and str(e.get("vendorEventCode") or "").strip() == LMS_NODE), None)
        if pick is None:
            continue

        dt = ep.sc.parse_time(ep._ts(pick))
        rows.append({
            "物流单号": tn,
            "下个节点供应商": (pick.get("vendorName") or "").strip(),
            "供应商节点": LMS_NODE,
            "供应商事件描述": ep._desc(pick),
            "供应商节点操作时间": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
        })

    seen, out = set(), []
    for r in rows:
        k = tuple(r.values())
        if k in seen:
            continue
        seen.add(k)
        out.append(r)
    out.sort(key=lambda r: (r["供应商节点操作时间"], r["物流单号"]), reverse=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=str(ep.sc.EV_RUN), help="事件快照（默认 data/_ev_run.json）")
    ap.add_argument("--out", default="", help="输出路径（.xlsx 或 .csv）")
    ap.add_argument("--csv", action="store_true", help="只输出 CSV")
    a = ap.parse_args()

    p = Path(a.cache)
    if not p.exists():
        print(f"找不到事件快照 {p}\n先跑一轮 python refresh_all.py，或指定 --cache")
        return 2
    pairs = json.loads(p.read_text(encoding="utf-8"))
    rows = collect(pairs)
    print(f"快照 {p.name}：{len(pairs)} 单")
    print(f"命中 {len(rows)} 单（PUDO ARR → LMS shipment.picked_up）")

    stem = DATA_DIR / "PUDO-ARR到LMS揽收"
    if a.out:
        out = Path(a.out)
        xlsx_mode = out.suffix.lower() == ".xlsx" and not a.csv
    else:
        out = stem.with_suffix(".csv" if a.csv else ".xlsx")
        xlsx_mode = not a.csv

    if xlsx_mode:
        if ep.write_xlsx(rows, out):
            print(f"已写出 {out}")
        else:
            out = out.with_suffix(".csv")
            ep.write_csv(rows, out)
            print(f"（没装 openpyxl，改出 CSV）{out}")
    else:
        ep.write_csv(rows, out)
        print(f"已写出 {out}")

    for r in rows[:5]:
        print("  ", " | ".join(r[c] for c in COLS))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
