#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PUDO 两条业务线 → 扫描事件字段表（6 列）。

沿用 export_pudo_summary 的行集合（表一 PUP→SPX 293 单 + 表二 PUDO→LMS 5 单），
只把输出字段换成扫描事件口径（6 列，值全英文，表头默认也英文）：

    Tracking Number / Event Type / Event Description / ScanDate / TimeZoneOffset / timezoneID
    （--lang zh 出中文表头版：物流单号 / 事件类型 / 事件描述 / …）

事件类型与描述按操作方固定映射：
    LMS  → Sweeper / Picked up by driver at origin
    SPX  → HUB     / Arrived at sorting hub

ScanDate = 该事件真实时刻（oprTimestamp）换算到**扫描地当地时区**的墙上时间。
    TimeZoneOffset 由该时区在该时刻的 UTC 偏移给出（自动含夏令时），
    timezoneID 取 IANA 名。
    注意：原始 oprTimeWithZone 里的 `+04:00` 是接口渲染时区，不是当地时间，不能用。

timezoneID 推导顺序：
    事件 oprState → 事件 zipCode → PUDO 点位 zipCode → oprTimeZone 偏移兜底
（SPX 事件 90% 的 oprState 为空，只能靠 zip 前缀判州）

用法：
    python export_scan_events.py            # 出 xlsx + csv
    python export_scan_events.py --csv      # 只出 csv
    python export_scan_events.py --keep-test
"""
from __future__ import annotations

import argparse
import csv
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import export_pup_next as ep
import export_pudo_summary as es

sc = ep.sc
DATA_DIR = Path(__file__).resolve().parent / "data"

COLS_ZH = ["物流单号", "事件类型", "事件描述", "ScanDate", "TimeZoneOffset", "timezoneID"]
COLS_EN = ["Tracking Number", "Event Type", "Event Description",
           "ScanDate", "TimeZoneOffset", "timezoneID"]
# 行内统一用中文键，写表时按语言取表头 + 映射
KEYMAP = {
    "Tracking Number": "物流单号",
    "Event Type": "事件类型",
    "Event Description": "事件描述",
    "ScanDate": "ScanDate",
    "TimeZoneOffset": "TimeZoneOffset",
    "timezoneID": "timezoneID",
}

# 操作方 → (事件类型, 事件描述)
KIND = {
    "LM": ("Sweeper", "Picked up by driver at origin"),
    "SX": ("HUB", "Arrived at sorting hub"),
}

# 州 → IANA 时区。FL/TX/ID/IN/KS/NE/ND/SD/TN/KY/MI 等跨区州按主体归，边界少数州精度略降。
STATE_TZ = {
    "CT": "America/New_York", "DE": "America/New_York", "DC": "America/New_York",
    "FL": "America/New_York", "GA": "America/New_York", "IN": "America/Indiana/Indianapolis",
    "KY": "America/New_York", "ME": "America/New_York", "MD": "America/New_York",
    "MA": "America/New_York", "MI": "America/Detroit", "NH": "America/New_York",
    "NJ": "America/New_York", "NY": "America/New_York", "NC": "America/New_York",
    "OH": "America/New_York", "PA": "America/New_York", "RI": "America/New_York",
    "SC": "America/New_York", "VT": "America/New_York", "VA": "America/New_York",
    "WV": "America/New_York",
    "AL": "America/Chicago", "AR": "America/Chicago", "IL": "America/Chicago",
    "IA": "America/Chicago", "KS": "America/Chicago", "LA": "America/Chicago",
    "MN": "America/Chicago", "MS": "America/Chicago", "MO": "America/Chicago",
    "NE": "America/Chicago", "ND": "America/Chicago", "OK": "America/Chicago",
    "SD": "America/Chicago", "TN": "America/Chicago", "TX": "America/Chicago",
    "WI": "America/Chicago",
    "AZ": "America/Phoenix",       # 亚利桑那不实行夏令时
    "CO": "America/Denver", "MT": "America/Denver", "NM": "America/Denver",
    "UT": "America/Denver", "WY": "America/Denver", "ID": "America/Denver",
    "CA": "America/Los_Angeles", "NV": "America/Los_Angeles",
    "OR": "America/Los_Angeles", "WA": "America/Los_Angeles",
    "AK": "America/Anchorage", "HI": "Pacific/Honolulu",
    "PR": "America/Puerto_Rico", "VI": "America/St_Thomas", "GU": "Pacific/Guam",
}

# 美国 zip 前 3 位 → 州（USPS 分配区间，够定位时区）
ZIP_RANGES = [
    (5, 5, "NY"), (6, 9, "PR"), (10, 27, "MA"), (28, 29, "RI"), (30, 38, "NH"),
    (39, 49, "ME"), (50, 59, "VT"), (60, 69, "CT"), (70, 89, "NJ"),
    (100, 149, "NY"), (150, 196, "PA"), (197, 199, "DE"), (200, 205, "DC"),
    (206, 219, "MD"), (220, 246, "VA"), (247, 268, "WV"), (270, 289, "NC"),
    (290, 299, "SC"), (300, 319, "GA"), (320, 349, "FL"), (350, 369, "AL"),
    (370, 385, "TN"), (386, 397, "MS"), (398, 399, "GA"), (400, 427, "KY"),
    (430, 459, "OH"), (460, 479, "IN"), (480, 499, "MI"), (500, 528, "IA"),
    (530, 549, "WI"), (550, 567, "MN"), (570, 577, "SD"), (580, 588, "ND"),
    (590, 599, "MT"), (600, 629, "IL"), (630, 658, "MO"), (660, 679, "KS"),
    (680, 693, "NE"), (700, 714, "LA"), (716, 729, "AR"), (730, 749, "OK"),
    (750, 799, "TX"), (800, 816, "CO"), (820, 831, "WY"), (832, 838, "ID"),
    (840, 847, "UT"), (850, 865, "AZ"), (870, 884, "NM"), (885, 885, "TX"),
    (889, 898, "NV"), (900, 961, "CA"), (967, 968, "HI"), (969, 969, "GU"),
    (970, 979, "OR"), (980, 994, "WA"), (995, 999, "AK"),
]

# 偏移兜底（仅在拿不到州时用）。-4 在 US 单里基本是夏令时的东部时区
OFFSET_TZ = {4: "America/New_York", 5: "America/New_York", 6: "America/Chicago",
             7: "America/Denver", 8: "America/Los_Angeles",
             9: "America/Anchorage", 10: "Pacific/Honolulu"}


def _norm_zip(z) -> str:
    """zip 归一成 5 位：`7036` → `07036`，`11223-1234` → `11223`。"""
    s = re.sub(r"\D", "", str(z or ""))
    if len(s) == 4:
        s = "0" + s
    return s if len(s) == 5 else ""


def _state_of(zip_code: str) -> str:
    z = _norm_zip(zip_code)
    if not z:
        return ""
    p = int(z[:3])
    for lo, hi, st in ZIP_RANGES:
        if lo <= p <= hi:
            return st
    return ""


def _tz_id(ev: dict, pudo_zip: str = "") -> str:
    """事件所在扫描点的 IANA 时区。"""
    st = str(ev.get("oprState") or "").strip().upper()
    if st in STATE_TZ:
        return STATE_TZ[st]

    for z in (ev.get("zipCode"), pudo_zip):
        st = _state_of(z)
        if st in STATE_TZ:
            return STATE_TZ[st]

    raw = str(ev.get("oprTimeZone") or "").strip()
    try:
        h = abs(int(float(raw)))
    except (TypeError, ValueError):
        return ""
    return OFFSET_TZ.get(h, "")


def _scan(ev: dict, pudo_zip: str = "") -> tuple[str, str, str, int]:
    """→ (ScanDate 当地墙上时间, TimeZoneOffset, timezoneID, 毫秒时间戳)。"""
    ms = ep._ts(ev)
    if not ms:
        return "", "", "", 0
    utc = datetime.fromtimestamp(ms / 1000, tz=timezone.utc)
    tzid = _tz_id(ev, pudo_zip)
    if tzid:
        local = utc.astimezone(ZoneInfo(tzid))
        off = local.utcoffset()
    else:
        # 无时区信息时退回事件自带的偏移（-5 / -8）
        raw = str(ev.get("oprTimeZone") or "").strip()
        try:
            hours = int(float(raw))
        except (TypeError, ValueError):
            return utc.strftime("%Y-%m-%d %H:%M:%S"), "+00:00", "", ms
        local = utc + timedelta(hours=hours)
        off = timedelta(hours=hours)
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    tz_off = f"{sign}{total // 3600:02d}:{total % 3600 // 60:02d}"
    return local.strftime("%Y-%m-%d %H:%M:%S"), tz_off, tzid, ms


def build(pairs: list[dict]) -> list[dict]:
    spx, _ = es.collect_spx(pairs)
    lms = es.collect_lms(pairs)
    out = []
    for r in spx + lms:
        ev = r.get("_ev") or {}
        vendor = str(ev.get("vendorCode") or "").upper()
        kind, desc = KIND.get(vendor, ("", ""))
        scan, tz_off, tzid, ms = _scan(ev, r.get("_pudo_zip") or r.get("PUDO 邮编") or "")
        out.append({
            "物流单号": r["物流单号"],
            "事件类型": kind,
            "事件描述": desc,
            "ScanDate": scan,
            "TimeZoneOffset": tz_off,
            "timezoneID": tzid,
            "_ms": ms,
            "_node": r["供应商节点"],
            "_tz_raw": str(ev.get("oprTimeZone") or ""),
        })
    out.sort(key=lambda x: (x["_ms"], x["物流单号"]), reverse=True)
    return out


def write_xlsx(rows: list[dict], path: Path, cols: list[str], sheet: str) -> bool:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
    except ImportError:
        return False
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    ws.append(cols)
    for r in rows:
        ws.append([r.get(KEYMAP.get(c, c), "") for c in cols])
    head = PatternFill("solid", fgColor="FFF3E0")
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = head
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, w in enumerate([24, 12, 34, 21, 16, 24], start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"
    if rows:
        ws.auto_filter.ref = f"A1:F{len(rows) + 1}"
    wb.save(path)
    return True


def write_csv(rows: list[dict], path: Path, cols: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        for r in rows:
            w.writerow([r.get(KEYMAP.get(c, c), "") for c in cols])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=str(sc.EV_RUN))
    ap.add_argument("--csv", action="store_true", help="只出 CSV")
    ap.add_argument("--keep-test", action="store_true", help="保留测试单")
    ap.add_argument("--lang", choices=["en", "zh"], default="en",
                    help="表头语言：en=英文（默认，值本来就是英文）、zh=中文")
    a = ap.parse_args()

    p = Path(a.cache)
    if not p.exists():
        print(f"找不到事件快照 {p}\n先跑一轮 python refresh_all.py，或指定 --cache")
        return 2
    pairs = json.loads(p.read_text(encoding="utf-8"))
    mask = es._test_mask(pairs)
    if not a.keep_test:
        pairs = [it for it, t in zip(pairs, mask) if not t]
    print(f"快照 {p.name}：{len(pairs)} 单（测试单{'保留' if a.keep_test else '已剔除'}）")

    rows = build(pairs)
    from collections import Counter
    print(f"输出 {len(rows)} 行 / {len({r['物流单号'] for r in rows})} 单")
    print("  事件类型:", dict(Counter(r["事件类型"] for r in rows)))
    print("  命中节点:", dict(Counter(r["_node"] for r in rows)))
    print("  timezoneID:", dict(Counter(r["timezoneID"] or "(空)" for r in rows)))
    print("  TimeZoneOffset:", dict(Counter(r["TimeZoneOffset"] for r in rows)))
    bad = [r for r in rows if not r["timezoneID"] or not r["ScanDate"]]
    if bad:
        print(f"  ⚠ 缺时区 {len(bad)} 行：", [(r["物流单号"], r["_node"], r["_tz_raw"]) for r in bad[:5]])

    cols = COLS_EN if a.lang == "en" else COLS_ZH
    sheet = "Scan Events" if a.lang == "en" else "扫描事件"
    # 中文表头另存一份，避免覆盖英文正式版
    base = DATA_DIR / ("PUDO扫描事件" if a.lang == "en" else "PUDO扫描事件_中文表头")
    if not a.csv:
        if write_xlsx(rows, base.with_suffix(".xlsx"), cols, sheet):
            print(f"已写出 {base.with_suffix('.xlsx')}（表头 {'EN' if a.lang == 'en' else '中文'}）")
        else:
            write_csv(rows, base.with_suffix(".csv"), cols)
            print("（没装 openpyxl，改出 CSV）")
    if a.csv:
        write_csv(rows, base.with_suffix(".csv"), cols)
        print(f"已写出 {base.with_suffix('.csv')}（表头 {'EN' if a.lang == 'en' else '中文'}）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
