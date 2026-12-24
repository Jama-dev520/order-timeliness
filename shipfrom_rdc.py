#!/usr/bin/env python
"""发货地（ShipFrom）→ RDC 映射导出

口径（2026-12-24 与用户对齐中，先出样例）：
  · 发货地 city + 邮编 = 订单投递点（看板「投递点位」）：FIRST_SCAN 的
    dropLocationCity / dropLocationZip（客户把包裹交到 PUDO/LMS 网点的位置）
  · RDC = 轨迹中的出库节点：
      - PUDO INC：vendorCode=PU 且 vendorEventCode=PUP
        （地址=oprDistrict，邮编=zipCode，它自带的 oprCity 是 PUDO 仓城市
          Santa Clarita US / Elizabeth US / Miami US）
      - LMS：vendorCode=LM 且 vendorEventCode=shipment.sorted
        （地址=oprDistrict/specialOprDesc.address，邮编=zipCode，locationName=网点名）
    同一单有多条时取**最后一条**（oprTimestamp 最大）。
  · 订单/事件数据来自线上最新 data.bin + events.bin（解密）。

用法：
  python shipfrom_rdc.py                 # 下载线上最新包 → 生成 data/发货地到RDC_样例.xlsx
  python shipfrom_rdc.py --cached        # 复用 data/_online_*.json（不重新下载）
"""
from __future__ import annotations

import argparse
import collections
import datetime
import json
import re
import sys
import time
import urllib.request
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))

DATA = BASE / "data"
ONLINE_DATA = DATA / "_online_data.json"
ONLINE_EVENTS = DATA / "_online_events.json"
SITE = "https://jama-dev520.github.io/order-timeliness/"
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

# 发货地/RDC 输出字段
SHIP_COLS = {
    "ocOrderNo": "单号",
    "dropLocationCity": "发货城市",
    "dropLocationZip": "发货邮编",
    "dropLocationAddr": "发货地址",
    "dropLocationName": "发货网点",
    "dropVendor": "投递方",
    "dropTime": "投递时间",
    "status": "状态",
    "orderCreateTime": "建单时间",
}


# ------------------------------------------------------------------ 数据加载
def _decrypt(blob: bytes, password: str) -> dict:
    import gzip
    import struct
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    import build_site as B

    M = B.MAGIC
    assert blob.startswith(M), "不是有效的 OC 数据包"
    it = struct.unpack(">I", blob[len(M):len(M) + 4])[0]
    salt = blob[len(M) + 4:len(M) + 20]
    iv = blob[len(M) + 20:len(M) + 32]
    ct = blob[len(M) + 32:]
    key = PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt,
                     iterations=it).derive(password.encode())
    return json.loads(gzip.decompress(AESGCM(key).decrypt(iv, ct, M)))


def fetch_online() -> tuple[dict, dict]:
    import build_site as B

    pwd = B._env("OC_SITE_PASSWORD")
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    ts = int(time.time())
    out = {}
    for name in ("data.bin", "events.bin"):
        last = None
        for i in range(3):
            try:
                blob = op.open(f"{SITE}{name}?t={ts}", timeout=180).read()
                if blob:
                    out[name] = blob
                    break
            except Exception as exc:  # noqa: BLE001
                last = exc
                time.sleep(3)
        else:
            raise SystemExit(f"下载 {name} 失败：{last}")
    d = _decrypt(out["data.bin"], pwd)
    e = _decrypt(out["events.bin"], pwd)
    ONLINE_DATA.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
    ONLINE_EVENTS.write_text(json.dumps(e, ensure_ascii=False), encoding="utf-8")
    print(f"[online] 已更新 data/_online_data.json / _online_events.json "
          f"（data.bin {len(out['data.bin'])/1048576:.2f}MB, "
          f"events.bin {len(out['events.bin'])/1048576:.2f}MB）")
    return d, e


def load_local() -> tuple[dict, dict]:
    d = json.loads(ONLINE_DATA.read_text(encoding="utf-8"))
    e = json.loads(ONLINE_EVENTS.read_text(encoding="utf-8"))
    return d, e


# ------------------------------------------------------------------ 解码/工具
def decode_orders(payload: dict) -> dict[str, list]:
    c = payload["orders"]["__col"]
    out = {}
    for k, x in c.items():
        if isinstance(x, dict) and "d" in x and "i" in x:
            out[k] = [None if i < 0 else x["d"][i] for i in x["i"]]
        elif isinstance(x, dict) and "v" in x:
            if x.get("b"):
                out[k] = [None if v is None else bool(v) for v in x["v"]]
            else:
                out[k] = x["v"]
        else:
            out[k] = x
    return out


def ev_ts(e: dict) -> int:
    """事件时间毫秒。优先 oprTimestamp（与 oprTimeWithZone 一致），退回 oprTime/createTime。"""
    for k in ("oprTimestamp", "oprTime", "createTime"):
        v = e.get(k)
        if v in (None, ""):
            continue
        try:
            return int(str(v).split(".")[0])
        except ValueError:
            pass
    return 0


def fmt_ms(ms: int) -> str:
    if not ms:
        return ""
    return datetime.datetime.fromtimestamp(ms / 1000, TZ_CN).strftime("%Y-%m-%d %H:%M:%S")


def sd_field(e: dict, key: str) -> str:
    """从 specialOprDesc（可能被截断到 500 字符）里正则取字段，不整体 json.loads。"""
    so = e.get("specialOprDesc") or ""
    m = re.search(r'"%s"\s*:\s*"([^"]*)"' % re.escape(key), so)
    return m.group(1) if m else ""


def pick_rdc(evs: list) -> dict | None:
    """取该单的出库（RDC）节点：PUDO INC=PUP，LMS=shipment.sorted；多条取最后。"""
    cands = []
    for e in evs or []:
        vc = str(e.get("vendorCode") or "").upper()
        ve = str(e.get("vendorEventCode") or "")
        if vc == "PU" and ve == "PUP":
            cands.append((ev_ts(e), "PUDO INC", "PUP", e))
        elif vc in ("LM", "LMS") and ve == "shipment.sorted":
            cands.append((ev_ts(e), "LMS", "shipment.sorted", e))
    if not cands:
        return None
    ts, vendor, kind, e = max(cands, key=lambda x: x[0])
    if kind == "PUP":
        addr = str(e.get("oprDistrict") or "").strip()
        zipc = str(e.get("zipCode") or "").strip()
        city = str(e.get("oprCity") or "").strip()  # PUDO 仓城市：Santa Clarita US 等
        state = str(e.get("oprState") or "").strip()
        locname = ""
    else:
        addr = str(e.get("oprDistrict") or "").strip() or sd_field(e, "address")
        zipc = str(e.get("zipCode") or "").strip() or sd_field(e, "zipCode")
        city = str(e.get("oprCity") or "").strip() or sd_field(e, "city")
        state = str(e.get("oprState") or "").strip() or sd_field(e, "state")
        locname = sd_field(e, "locationName") or sd_field(e, "locationAlias")
    return {
        "rdcVendor": vendor,
        "rdcNode": kind,
        "rdcAddr": addr,
        "rdcZip": zipc,
        "rdcCity": city,
        "rdcState": state,
        "rdcName": locname,
        "rdcTime": fmt_ms(ts),
        "rdcTs": ts,
        "nOut": len(cands),
    }


# ------------------------------------------------------------------ 主流程
def build_rows(payload: dict, ev_payload: dict):
    cols = decode_orders(payload)
    raw = ev_payload.get("raw") or {}
    n = len(cols["ocOrderNo"])
    rows = []
    for i in range(n):
        tn = cols["ocOrderNo"][i]
        evs = raw.get(tn) or []
        rdc = pick_rdc(evs) if evs else None
        r = {k: (cols.get(k) or [None] * n)[i] for k in SHIP_COLS}
        r["ocOrderNo"] = tn
        if rdc:
            r.update(rdc)
        else:
            r.update({"rdcVendor": "", "rdcNode": "", "rdcAddr": "", "rdcZip": "",
                      "rdcCity": "", "rdcState": "", "rdcName": "", "rdcTime": "", "rdcTs": 0, "nOut": 0})
        r["hasEv"] = bool(evs)
        rows.append(r)
    return rows, payload.get("meta") or {}


def export_xlsx(rows: list, meta: dict, out: Path, sample_n: int = 40) -> None:
    import openpyxl
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    hdr_fill = PatternFill("solid", fgColor="E8EEF7")
    hdr_font = Font(bold=True)

    def write_sheet(ws, headers, data, widths=None):
        ws.append(headers)
        for c in range(1, len(headers) + 1):
            ws.cell(row=1, column=c).fill = hdr_fill
            ws.cell(row=1, column=c).font = hdr_font
            ws.cell(row=1, column=c).alignment = Alignment(vertical="center")
        for row in data:
            ws.append(row)
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, ws.max_row)}"
        for i, w in enumerate(widths or [], 1):
            ws.column_dimensions[get_column_letter(i)].width = w

    # --- Sheet1 样例（明细，含候选 RDC 列）
    with_rdc = [r for r in rows if r["rdcNode"]]
    sample = with_rdc[:sample_n]
    headers1 = ["单号", "发货城市", "发货邮编", "发货地址", "发货网点", "投递方",
                "RDC供应商", "RDC节点", "RDC节点城市(oprCity)", "RDC节点地址", "RDC节点邮编",
                "RDC网点名", "RDC出库时间", "状态"]
    def nz(v):
        return "" if v is None else v

    data1 = [[nz(r["ocOrderNo"]), nz(r["dropLocationCity"]), nz(r["dropLocationZip"]),
              nz(r["dropLocationAddr"]), nz(r["dropLocationName"]), nz(r["dropVendor"]),
              nz(r["rdcVendor"]), nz(r["rdcNode"]), nz(r["rdcCity"]), nz(r["rdcAddr"]),
              nz(r["rdcZip"]), nz(r["rdcName"]), nz(r["rdcTime"]), nz(r["status"])] for r in sample]
    ws1 = wb.active
    ws1.title = "样例(明细)"
    write_sheet(ws1, headers1, data1,
                [22, 16, 10, 36, 22, 10, 10, 16, 18, 36, 10, 22, 19, 10])

    # --- Sheet2 按 发货城市+邮编 → RDC 汇总
    g = collections.Counter()
    g_any = collections.Counter()
    for r in rows:
        key = (r["dropLocationCity"] or "", r["dropLocationZip"] or "")
        g_any[key] += 1
        if r["rdcNode"]:
            g[(key[0], key[1], r["rdcVendor"], r["rdcNode"], r["rdcCity"], r["rdcAddr"], r["rdcZip"],
               r["rdcName"])] += 1
    sum_rows = []
    for k, cnt in g.most_common():
        city, zipc, rv, node, rcity, raddr, rzip, rname = k
        same = "是" if (zipc and zipc == rzip) else "否"
        sum_rows.append([city, zipc, g_any[(city, zipc)], rv, node, rcity, raddr, rzip, rname, cnt, same])
    headers2 = ["发货城市", "发货邮编", "该发货地订单总数", "RDC供应商", "RDC节点", "RDC节点城市(oprCity)",
                "RDC节点地址", "RDC节点邮编", "RDC网点名", "单量", "RDC邮编=发货邮编"]
    ws2 = wb.create_sheet("按发货地→RDC汇总")
    write_sheet(ws2, headers2, sum_rows, [16, 10, 12, 11, 15, 18, 36, 10, 24, 8, 12])

    # --- Sheet3 统计/口径
    ws3 = wb.create_sheet("统计与口径")
    total = len(rows)
    has_ev = sum(1 for r in rows if r["hasEv"])
    n_rdc = len(with_rdc)
    pup = sum(1 for r in with_rdc if r["rdcNode"] == "PUP")
    srt = sum(1 for r in with_rdc if r["rdcNode"] == "shipment.sorted")
    same = sum(1 for r in with_rdc if r["dropLocationZip"] and r["dropLocationZip"] == r["rdcZip"])
    lines = [
        ("数据快照", f"{meta.get('generatedAt', '')}（窗口 {meta.get('dateFrom', '')} ~ {meta.get('dateTo', '')}）"),
        ("订单总数", total),
        ("有事件流订单", has_ev),
        ("有 RDC 出库节点（PUP 或 shipment.sorted）", n_rdc),
        ("  · PUP（PUDO INC）", pup),
        ("  · shipment.sorted（LMS）", srt),
        ("RDC 节点邮编 == 发货地邮编", f"{same} / {n_rdc}"),
        ("", ""),
        ("发货地口径", "投递点 city+邮编：FIRST_SCAN 的 dropLocationCity / dropLocationZip（客户交件网点）"),
        ("RDC 口径", "轨迹 PUDO INC 的 PUP 事件 / LMS 的 shipment.sorted 事件；一单多条取最后一条（oprTimestamp 最大）"),
        ("PUP 字段", "地址=oprDistrict，邮编=zipCode；另有 oprCity（PUDO 仓城市：Santa Clarita US / Elizabeth US / Miami US）"),
        ("sorted 字段", "地址=oprDistrict，邮编=zipCode，网点名=specialOprDesc.locationName"),
        ("注意", "实测 PUP/sorted 的地址+邮编与发货地（投递点）几乎完全一致（同 zip 占比极高），"
               "即这些节点的位置就是交件网点本身；只有 PUP 的 oprCity 是区域仓城市。"),
    ]
    ws3.append(["指标", "值"])
    for c in (1, 2):
        ws3.cell(row=1, column=c).fill = hdr_fill
        ws3.cell(row=1, column=c).font = hdr_font
    for k, v in lines:
        ws3.append([k, v])
    ws3.column_dimensions["A"].width = 42
    ws3.column_dimensions["B"].width = 100

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"[out] {out}  （明细 {len(data1)} 行样例 / 汇总 {len(sum_rows)} 组 / 订单 {total} 单，"
          f"命中 RDC {n_rdc} 单：PUP {pup} + sorted {srt}）")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cached", action="store_true", help="复用 data/_online_*.json，不下载")
    ap.add_argument("--out", default=str(DATA / "发货地到RDC_样例.xlsx"))
    ap.add_argument("--sample", type=int, default=40)
    ap.add_argument("--csv", action="store_true", help="同时导出全量明细 CSV（data/发货地到RDC_明细.csv）")
    args = ap.parse_args()

    d, e = load_local() if args.cached else fetch_online()
    rows, meta = build_rows(d, e)
    export_xlsx(rows, meta, Path(args.out), args.sample)
    if args.csv:
        import csv
        p = DATA / "发货地到RDC_明细.csv"
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(["单号", "发货城市", "发货邮编", "发货地址", "发货网点", "投递方",
                        "RDC供应商", "RDC节点", "RDC节点城市", "RDC节点地址", "RDC节点邮编",
                        "RDC网点名", "RDC出库时间", "状态"])
            for r in rows:
                if not r["rdcNode"]:
                    continue
                w.writerow([r["ocOrderNo"], r["dropLocationCity"], r["dropLocationZip"],
                            r["dropLocationAddr"], r["dropLocationName"], r["dropVendor"],
                            r["rdcVendor"], r["rdcNode"], r["rdcCity"], r["rdcAddr"],
                            r["rdcZip"], r["rdcName"], r["rdcTime"], r["status"]])
        print(f"[out] {p}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
