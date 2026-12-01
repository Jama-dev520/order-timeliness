#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""PUDO 首程两张表汇总导出（中文 / 英文双版本）。

包含两条业务线，字段与列顺序保持一致，另加三列判定说明：

  表一 PUP→SPX：PUDO 点位备货完成（PU/PUP）后被 SPX 提走
  表二 ARR→LMS：PUDO 点位收货（PU/ARR）后被 LMS 上门揽收（LM/shipment.picked_up）

表一判定（2026-11-27 与业务确认的四层口径）：
    前置 1  PU/ARR 且 vendorName=PUDO   货确实在 PUDO 点位落过
    前置 2  PU/PUP                       PUDO 已备货、等车来提
    排除    PU/001（丢件）、PU/002（寄件人取回）
    证据    首个有效 SPX 节点 ∈ {57102, 57113, 52002}
            57102 / 57113 = 提货（硬证据）；52002 = 到站扫描（推断）
    标注    有 LM/shipment.picked_up 的记为「经 LMS 转交」

    说明：不再使用「PUP 紧邻下一条」的判定。PUP 的 oprTimestamp 由批次任务
    批量回写（387 条只落在 30 个时间点、单点最多 80 单），无法用于判断先后。

表二判定：
    首次 PU/ARR 之后出现第一条 LM/shipment.picked_up（不要求紧邻）

时间口径：oprTimestamp → oprTimeWithZone → oprTime（兜底），统一渲染北京时间 UTC+8。

用法：
    python export_pudo_summary.py            # 中文 + 英文，各出 xlsx / csv
    python export_pudo_summary.py --csv      # 只出 CSV
    python export_pudo_summary.py --cache 其他快照.json
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import export_pup_next as ep

sc = ep.sc
DATA_DIR = Path(__file__).resolve().parent / "data"

PUDO, SPX, LMS = "PU", "SX", "LM"
N_ARR, N_PUP = "ARR", "PUP"
N_PICKUP_LMS = "shipment.picked_up"
PICK_NODES = ("57102", "57113")          # 提货类（硬证据）
STATION_NODE = "52002"                   # 到站扫描（推断兜底）
EVID_NODES = PICK_NODES + (STATION_NODE,)
ABNORMAL = {"001": "丢件", "002": "寄件人取回"}

# 美国 50 州 + DC + PR。PUDO 点位的州不在其中 = 非美国点位。
# 已知案例：温哥华测试点 2838 E Hastings St, Unit 113, Vancouver BC —— 这类单的 SPX 事件
# 既无 oprState 也无 zip，时区只能靠 oprTimeZone 兜底，会被推成 America/Los_Angeles，
# 但 offset 又取到 +08:00，TimeZoneOffset 与 timezoneID 自相矛盾（USPDPPS6000061413N /
# UDPDPPS0000003223N）。口径上 PUDO 首程本来就只看美国点位，直接剔除。
US_STATES = set(
    "AL AK AZ AR CA CO CT DE DC FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO "
    "MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY PR".split())


def _pudo_in_us(ordered: list[dict]) -> bool:
    """PUDO ARR 的点位是否在美国。state 缺失时放行（交给时区兜底逻辑判）。"""
    arr = next((e for e in ordered
                if str(e.get("vendorCode") or "").upper() == PUDO
                and str(e.get("vendorEventCode") or "").strip() == N_ARR), None)
    if not arr:
        return False
    st = str(arr.get("oprState") or "").strip().upper()
    return (not st) or st in US_STATES

T_SPX = "PUP→SPX"
T_LMS = "PUDO→LMS经手"

COLS_ZH = ["物流单号", "数据表", "PUDO 点位", "PUDO 邮编", "下个节点供应商", "供应商节点",
           "供应商事件描述", "供应商节点操作时间", "证据类型", "首程模式", "异常事件"]
COLS_EN = ["Tracking Number", "Dataset", "PUDO Location", "PUDO ZIP", "Next Node Vendor",
           "Vendor Node", "Vendor Event Description", "Node Operation Time (UTC+8)",
           "Evidence Type", "First-Mile Mode", "Exception Flag"]

EN = {
    "dataset": {T_SPX: "PUDO PUP → SPX", T_LMS: "PUDO Location → LMS Pickup"},
    "head_node": {"57102": "57102 Pickup", "57113": "57113 Pickup",
                  "52002": "52002 Station Scan (inferred)",
                  N_PICKUP_LMS: "LMS Pickup"},
    "mode": {"PUDO 自送": "PUDO Self-Drop",
             "经 LMS 转交": "Handover via LMS",
             "PUDO 到点后被 LMS 收走": "Picked up by LMS at PUDO"},
    "abn": {"丢件": "Missing Package (PU/001)",
            "寄件人取回": "Sender Took Back (PU/002)",
            "LMS揽收任务取消": "LMS Pickup Task Cancelled (switched to SPX)",
            "无": "-"},
}


def _desc_en(e: dict) -> str:
    return (e.get("jvEventEnRemark") or e.get("oprEnDes") or "").strip()


def _fmt(e: dict) -> str:
    dt = sc.parse_time(ep._ts(e))
    return dt.strftime("%Y-%m-%d %H:%M:%S") if dt else ""


def _pudo_loc(evs: list[dict]) -> tuple[str, str]:
    """PUDO 点位地址与邮编，取该单第一条 PU/ARR 的 oprDistrict / zipCode。

    727 单有 ARR 的单 100% 带地址，共 51 个点位；缺失时退回任意 PU 事件的地址。
    """
    arr = [e for e in evs
           if str(e.get("vendorCode") or "").upper() == PUDO
           and str(e.get("vendorEventCode") or "").strip() == N_ARR]
    for e in arr + [e for e in evs if str(e.get("vendorCode") or "").upper() == PUDO]:
        addr = str(e.get("oprDistrict") or "").strip()
        if addr:
            return addr, str(e.get("zipCode") or "").strip()
    return "", ""


def _codes(evs: list[dict], vendor: str) -> list[str]:
    return [str(e.get("vendorEventCode") or "") for e in evs
            if str(e.get("vendorCode") or "").upper() == vendor]


def _abnormal(evs: list[dict]) -> str:
    """事件级异常标注：丢件 / 取回 / LMS 任务取消。"""
    tags = []
    for c in _codes(evs, PUDO):
        if c in ABNORMAL:
            tags.append(ABNORMAL[c])
    if any(c == "shipment.cancelled" for c in _codes(evs, LMS)):
        # 取消都发生在 PUP 之前且最终妥投 = LMS 揽收任务取消（改由 SPX 上门取），非包裹取消
        tags.append("LMS揽收任务取消")
    return "、".join(dict.fromkeys(tags)) or "无"


def _test_mask(pairs: list[dict]) -> list[bool]:
    """测试单判定：scraper 正式口径 ∪ 收件人名含 test 子串。

    `sc.test_flags` 按整词匹配（TEST/TESTER/DUMMY…）并支持同地址推定，但切词只按
    空白和少量标点，会漏掉三类真实存在的写法：
        `RICH BLANCK (PUDO TEST)`   括号把 token 粘成 `TEST)`
        `LAURA POMEROY (PUDO TEST2)` 同上
        `OC TestTo`                  TestTo 不是 TEST+数字
    所以补一条「姓名含 test 子串」（忽略大小写）。全库 268 个含 test 的收件人里
    253 个已被正式口径命中，剩 15 个全是上面这类测试账号，无真实姓名（如 Testa）误杀。
    """
    rows = [(str((it.get("rec") or {}).get("_region") or "us"),
             (it.get("rec") or {}).get("consigneeFullName") or "",
             (it.get("rec") or {}).get("consigneeAddr1")
             or (it.get("rec") or {}).get("consigneeAddr") or "")
            for it in pairs]
    flags = sc.test_flags(rows)
    return [bool(f) or "test" in str((it.get("rec") or {}).get("consigneeFullName") or "").lower()
            for it, f in zip(pairs, flags)]


def collect_spx(pairs: list[dict]) -> tuple[list[dict], dict]:
    """表一：PUDO 备货完成（ARR + PUP）后进入 SPX 网络。"""
    rows, drop = [], {"无ARR": 0, "无PUP": 0, "异常001/002": 0, "无SPX证据": 0, "非美国点位": 0}
    for item in pairs:
        rec = item.get("rec") or {}
        tn = str(rec.get("trackingNumber") or rec.get("lastMileWaybill") or "").strip()
        evs = item.get("evs") or []
        if not tn or not evs:
            continue
        ordered = sorted(evs, key=ep._sort_key)
        pu = _codes(ordered, PUDO)

        if N_ARR not in pu:
            if N_PUP in pu:
                drop["无ARR"] += 1
            continue
        if N_PUP not in pu:
            drop["无PUP"] += 1
            continue
        if any(c in ABNORMAL for c in pu):
            drop["异常001/002"] += 1
            continue
        if not _pudo_in_us(ordered):
            drop["非美国点位"] += 1
            continue

        cand = [e for e in ordered
                if str(e.get("vendorCode") or "").upper() == SPX
                and str(e.get("vendorEventCode") or "").strip() in EVID_NODES]
        if not cand:
            drop["无SPX证据"] += 1
            continue
        first = min(cand, key=ep._ts)
        node = str(first.get("vendorEventCode") or "").strip()

        lms_pick = [e for e in ordered
                    if str(e.get("vendorCode") or "").upper() == LMS
                    and str(e.get("vendorEventCode") or "").strip() == N_PICKUP_LMS]
        mode = "经 LMS 转交" if lms_pick else "PUDO 自送"
        if node in PICK_NODES:
            evid = f"{node} 提货"
        else:
            evid = "52002 到站兜底"
        addr, zipc = _pudo_loc(ordered)

        rows.append({
            "物流单号": tn,
            "数据表": T_SPX,
            "PUDO 点位": addr,
            "PUDO 邮编": zipc,
            "下个节点供应商": (first.get("vendorName") or "").strip(),
            "供应商节点": node,
            "供应商事件描述": ep._desc(first),
            "供应商节点操作时间": _fmt(first),
            "证据类型": evid,
            "首程模式": mode,
            "异常事件": _abnormal(ordered),
            "_en_desc": _desc_en(first),
            "_ev": first,          # 命中事件本体，供 scan 表取时区/时刻
            "_pudo_zip": zipc,
        })
    rows.sort(key=lambda r: (r["供应商节点操作时间"], r["物流单号"]), reverse=True)
    return rows, drop


def collect_lms(pairs: list[dict]) -> list[dict]:
    """表二：PUDO 点位收货后被 LMS 上门揽收。"""
    rows = []
    for item in pairs:
        rec = item.get("rec") or {}
        tn = str(rec.get("trackingNumber") or rec.get("lastMileWaybill") or "").strip()
        evs = item.get("evs") or []
        if not tn or not evs:
            continue
        ordered = sorted(evs, key=ep._sort_key)
        arr_i = next((i for i, e in enumerate(ordered)
                      if str(e.get("vendorCode") or "").upper() == PUDO
                      and str(e.get("vendorEventCode") or "").strip() == N_ARR), None)
        if arr_i is None:
            continue
        pick = next((e for e in ordered[arr_i + 1:]
                     if str(e.get("vendorCode") or "").upper() == LMS
                     and str(e.get("vendorEventCode") or "").strip() == N_PICKUP_LMS), None)
        if pick is None:
            continue
        if not _pudo_in_us(ordered):
            continue
        addr, zipc = _pudo_loc(ordered)
        rows.append({
            "物流单号": tn,
            "数据表": T_LMS,
            "PUDO 点位": addr,
            "PUDO 邮编": zipc,
            "下个节点供应商": (pick.get("vendorName") or "").strip(),
            "供应商节点": N_PICKUP_LMS,
            "供应商事件描述": ep._desc(pick),
            "供应商节点操作时间": _fmt(pick),
            "证据类型": "LMS 揽收",
            "首程模式": "PUDO 到点后被 LMS 收走",
            "异常事件": _abnormal(ordered),
            "_en_desc": _desc_en(pick),
            "_ev": pick,           # 命中事件本体，供 scan 表取时区/时刻
            "_pudo_zip": zipc,
        })
    rows.sort(key=lambda r: (r["供应商节点操作时间"], r["物流单号"]), reverse=True)
    return rows


def to_en(rows: list[dict]) -> list[dict]:
    out = []
    for r in rows:
        ev = r["证据类型"]
        head = "LMS Pickup" if ev == "LMS 揽收" else EN["head_node"].get(r["供应商节点"], ev)
        abn = [EN["abn"].get(x, x) for x in r["异常事件"].split("、")]
        out.append({
            "Tracking Number": r["物流单号"],
            "Dataset": EN["dataset"].get(r["数据表"], r["数据表"]),
            "PUDO Location": r["PUDO 点位"],
            "PUDO ZIP": r["PUDO 邮编"],
            "Next Node Vendor": r["下个节点供应商"],
            "Vendor Node": r["供应商节点"],
            "Vendor Event Description": r["_en_desc"] or r["供应商事件描述"],
            "Node Operation Time (UTC+8)": r["供应商节点操作时间"],
            "Evidence Type": head,
            "First-Mile Mode": EN["mode"].get(r["首程模式"], r["首程模式"]),
            "Exception Flag": ", ".join(abn),
        })
    return out


def _style(ws, cols: list[str], n: int, widths: list[int]) -> None:
    from openpyxl.styles import Alignment, Font, PatternFill
    head = PatternFill("solid", fgColor="FFF3E0")
    for c in ws[1]:
        c.font = Font(bold=True)
        c.fill = head
        c.alignment = Alignment(horizontal="center", vertical="center")
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w
    ws.freeze_panes = "A2"
    if n:
        ws.auto_filter.ref = f"A1:{ws.cell(row=1, column=len(cols)).column_letter}{n + 1}"


def write_xlsx(sheets: list[tuple[str, list[str], list[dict], list[int]]], path: Path) -> bool:
    try:
        from openpyxl import Workbook
    except ImportError:
        return False
    wb = Workbook()
    wb.remove(wb.active)
    for title, cols, rows, widths in sheets:
        ws = wb.create_sheet(title)
        ws.append(cols)
        for r in rows:
            ws.append([r.get(c, "") for c in cols])
        _style(ws, cols, len(rows), widths)
    wb.save(path)
    return True


def write_csv(rows: list[dict], cols: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=str(sc.EV_RUN))
    ap.add_argument("--csv", action="store_true", help="只出 CSV")
    ap.add_argument("--keep-test", action="store_true",
                    help="保留测试单（默认剔除收件人含 test 的单）")
    a = ap.parse_args()

    p = Path(a.cache)
    if not p.exists():
        print(f"找不到事件快照 {p}\n先跑一轮 python refresh_all.py，或指定 --cache")
        return 2
    pairs_all = json.loads(p.read_text(encoding="utf-8"))
    print(f"快照 {p.name}：{len(pairs_all)} 单")

    # 测试单：默认剔除。先在全量上标记，再过滤，保证同地址推定有完整上下文
    mask = _test_mask(pairs_all)
    test_tn = {str((it.get("rec") or {}).get("trackingNumber") or "")
               for it, t in zip(pairs_all, mask) if t}
    if a.keep_test:
        pairs = pairs_all
        print(f"保留测试单 {len(test_tn)} 单（--keep-test）")
    else:
        pairs = [it for it, t in zip(pairs_all, mask) if not t]
        gone_spx, _ = collect_spx(pairs_all)
        gone_lms = collect_lms(pairs_all)
        gone = [r for r in gone_spx + gone_lms if r["物流单号"] in test_tn]
        print(f"剔除测试单 {len(test_tn)} 单（收件人含 test / scraper 判定）"
              f"，其中命中本表 {len(gone)} 行：")
        for r in gone:
            print(f"  {r['物流单号']}  {r['数据表']}  {r['PUDO 点位']}")

    spx, drop = collect_spx(pairs)
    lms = collect_lms(pairs)
    zh = spx + lms
    en = to_en(zh)
    zh.sort(key=lambda r: (r["供应商节点操作时间"], r["物流单号"]), reverse=True)
    en.sort(key=lambda r: (r["Node Operation Time (UTC+8)"], r["Tracking Number"]), reverse=True)

    n_spx = len({r["物流单号"] for r in spx})
    by_head: dict[str, int] = {}
    by_mode: dict[str, int] = {}
    for r in spx:
        by_head[r["供应商节点"]] = by_head.get(r["供应商节点"], 0) + 1
        by_mode[r["首程模式"]] = by_mode.get(r["首程模式"], 0) + 1

    print(f"表一 {T_SPX}：{len(spx)} 单")
    for k, v in sorted(by_head.items()):
        print(f"  首节点 {k}: {v} 单")
    for k, v in by_mode.items():
        print(f"  {k}: {v} 单")
    print(f"  未入选：{drop}")
    print(f"表二 {T_LMS}：{len(lms)} 单，涉及 {len({r['PUDO 点位'] for r in lms})} 个 PUDO 点位")
    for r in sorted(lms, key=lambda x: x["供应商节点操作时间"], reverse=True):
        print(f"  {r['物流单号']}  {r['PUDO 点位']} {r['PUDO 邮编']}  {r['供应商节点操作时间']}")
    print(f"汇总 {len(zh)} 行 / {len({r['物流单号'] for r in zh})} 单"
          f"（两表交集 {len(set(r['物流单号'] for r in spx) & set(r['物流单号'] for r in lms))} 单）")

    W = [24, 12, 38, 10, 16, 20, 34, 22, 22, 24, 22]
    base = DATA_DIR / "PUDO汇总导出"

    if a.csv:
        write_csv(zh, COLS_ZH, base.with_suffix(".csv"))
        write_csv(en, COLS_EN, base.with_name(base.name + "_EN").with_suffix(".csv"))
        print(f"已写出 {base.with_suffix('.csv')}")
        print(f"已写出 {base.with_name(base.name + '_EN').with_suffix('.csv')}")
    else:
        # sheet 顺序：汇总 → PUDO 点位→LMS 经手 → PUP→SPX
        ok = write_xlsx([
            ("汇总", COLS_ZH, zh, W),
            ("PUDO→LMS经手", COLS_ZH, lms, W),
            ("PUP→SPX", COLS_ZH, spx, W),
        ], base.with_suffix(".xlsx"))
        ok_en = write_xlsx([
            ("Summary", COLS_EN, en, W),
            ("PUDO-LMS", COLS_EN, to_en(lms), W),
            ("PUP-SPX", COLS_EN, to_en(spx), W),
        ], base.with_name(base.name + "_EN").with_suffix(".xlsx"))
        if ok and ok_en:
            print(f"已写出 {base.with_suffix('.xlsx')}")
            print(f"已写出 {base.with_name(base.name + '_EN').with_suffix('.xlsx')}")
        else:
            write_csv(zh, COLS_ZH, base.with_suffix(".csv"))
            write_csv(en, COLS_EN, base.with_name(base.name + "_EN").with_suffix(".csv"))
            print("（没装 openpyxl，改出 CSV）")

    # 单独验证：经 LMS 转交的单
    for r in spx:
        if r["首程模式"] == "经 LMS 转交":
            print(f"  经 LMS 转交：{r['物流单号']} 首节点 {r['供应商节点']} {r['供应商节点操作时间']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
