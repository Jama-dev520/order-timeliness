#!/usr/bin/env python
"""发货地（ShipFrom）→ RDC 映射导出（全量）

数据来源
--------
  · 发货地 ShipFrom：OC 后台「订单综合查询 → 订单详情 → 发货/退货地址」接口
      GET /aquarius-order/order/tracking-number/v1/address-info/{trackingNumber}
      → waybillSenderDTO {sendCity, sendProvince, sendZipcode, sendDistrict,
                           sendAddr1, sendContactFullName, sendContactPhone, sendAddrId}
    由 fetch_shipfrom.py 批量抓取并缓存到 data/_shipfrom.json。
  · Dropoff（交件）节点：轨迹事件
      - PUDO INC：vendorCode=PU 且 vendorEventCode=ARR（"Customer drop-off at PUDOpoint"）
      - LMS：vendorCode=LM 且 vendorEventCode=shipment.ready_for_pickup（"At store, awaiting LMS pickup"）
      城市=oprCity，地址=oprDistrict，邮编=zipCode，网点名=specialOprDesc.locationName
      同一单有多条时取最后一条（oprTimestamp 最大）。
  · RDC 节点：轨迹事件
      - PUDO INC：vendorCode=PU 且 vendorEventCode=PUP（"Picked up from warehouse"）
          节点城市=oprCity（Elizabeth US / Santa Clarita US / Miami US…）
          节点地址=oprDistrict，节点邮编=zipCode
      - LMS：vendorCode=LM 且 vendorEventCode=shipment.sorted（"At LMS facility and sorted…"）
          城市=oprCity，地址=oprDistrict，邮编=zipCode，网点名=specialOprDesc.locationName
      同一单有多条时取最后一条（oprTimestamp 最大）。
  · 客户主账号：列表接口 masterSellerId（fetch_master.py → data/_master.json）。
  · 订单与事件快照来自线上最新 data.bin / events.bin（解密），见 --cached。

用法：
  python shipfrom_rdc.py                 # 下载线上最新包 → data/发货地到RDC_全量.xlsx
  python shipfrom_rdc.py --cached        # 复用 data/_online_*.json（不重新下载）
  python shipfrom_rdc.py --cached --csv  # 同时导出全量明细 CSV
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
SHIPFROM = DATA / "_shipfrom.json"
MASTER = DATA / "_master.json"
SITE = "https://jama-dev520.github.io/order-timeliness/"
TZ_CN = datetime.timezone(datetime.timedelta(hours=8))

# 订单侧字段（原有）
SHIP_COLS = [
    "ocOrderNo", "dropLocationCity", "dropLocationZip", "dropLocationAddr", "dropLocationState",
    "dropLocationName", "dropVendor", "dropTime", "status", "orderCreateTime", "product",
]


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


def load_shipfrom() -> dict[str, list]:
    """{tn: [city, province, zip, district, addr1, contact, phone, addrId]}"""
    if not SHIPFROM.exists():
        return {}
    return json.loads(SHIPFROM.read_text(encoding="utf-8"))


def load_master() -> dict[str, list]:
    """{tn: [masterSellerId, sellerIsId]}"""
    if not MASTER.exists():
        return {}
    return json.loads(MASTER.read_text(encoding="utf-8"))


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
def pick_dropoff(evs: list) -> dict | None:
    """取该单的 Dropoff（交件）节点：PUDO INC=ARR，LMS=shipment.ready_for_pickup；多条取最后。"""
    cands = []
    for e in evs or []:
        vc = str(e.get("vendorCode") or "").upper()
        ve = str(e.get("vendorEventCode") or "")
        if vc == "PU" and ve == "ARR":
            cands.append((ev_ts(e), "PUDO INC", "ARR", e))
        elif vc in ("LM", "LMS") and ve == "shipment.ready_for_pickup":
            cands.append((ev_ts(e), "LMS", "shipment.ready_for_pickup", e))
    if not cands:
        return None
    ts, vendor, kind, e = max(cands, key=lambda x: x[0])
    return {
        "dofVendor": vendor,
        "dofNode": kind,
        "dofCity": str(e.get("oprCity") or "").strip() or sd_field(e, "city"),
        "dofState": str(e.get("oprState") or "").strip() or sd_field(e, "state"),
        "dofZip": str(e.get("zipCode") or "").strip() or sd_field(e, "zipCode"),
        "dofAddr": str(e.get("oprDistrict") or "").strip() or sd_field(e, "address"),
        "dofName": sd_field(e, "locationName") or sd_field(e, "locationAlias"),
        "dofTime": fmt_ms(ts),
        "dofTs": ts,
        "nDof": len(cands),
    }


def build_rows(payload: dict, ev_payload: dict, shipfrom: dict | None = None,
               master: dict | None = None):
    cols = decode_orders(payload)
    shipfrom = shipfrom or {}
    master = master or {}
    raw = ev_payload.get("raw") or {}
    n = len(cols["ocOrderNo"])
    rows = []
    for i in range(n):
        tn = cols["ocOrderNo"][i]
        evs = raw.get(tn) or []
        rdc = pick_rdc(evs) if evs else None
        dof = pick_dropoff(evs) if evs else None
        r = {k: (cols.get(k) or [None] * n)[i] for k in SHIP_COLS}
        r["ocOrderNo"] = tn
        ms = master.get(tn) or []
        r["masterId"] = ms[0] if len(ms) > 0 else ""
        r["subId"] = ms[1] if len(ms) > 1 else ""
        sf = shipfrom.get(tn) or []
        sf = list(sf) + [""] * (8 - len(sf))
        (r["sfCity"], r["sfProvince"], r["sfZip"], r["sfDistrict"],
         r["sfAddr"], r["sfContact"], r["sfPhone"], r["sfAddrId"]) = sf[:8]
        r["hasSf"] = bool(r["sfCity"] or r["sfZip"])
        if rdc:
            r.update(rdc)
        else:
            r.update({"rdcVendor": "", "rdcNode": "", "rdcAddr": "", "rdcZip": "",
                      "rdcCity": "", "rdcState": "", "rdcName": "", "rdcTime": "",
                      "rdcTs": 0, "nOut": 0})
        if dof:
            r.update(dof)
        else:
            r.update({"dofVendor": "", "dofNode": "", "dofCity": "", "dofState": "",
                      "dofZip": "", "dofAddr": "", "dofName": "", "dofTime": "",
                      "dofTs": 0, "nDof": 0})
        r["hasEv"] = bool(evs)
        rows.append(r)
    return rows, payload.get("meta") or {}


DETAIL_HEADERS = [
    "客户主账号", "单号", "状态",
    "发货城市(ShipFrom)", "发货州", "发货邮编", "发货地址", "发货联系人", "发货电话", "发货地址ID",
    "Dropoff供应商", "Dropoff节点", "Dropoff城市", "Dropoff州", "Dropoff邮编", "Dropoff地址",
    "Dropoff网点名", "Dropoff时间",
    "RDC供应商", "RDC节点", "RDC节点城市", "RDC州", "RDC节点地址", "RDC节点邮编", "RDC网点名",
    "RDC出库时间", "建单时间",
]

DETAIL_WIDTHS = [22, 22, 14, 20, 8, 12, 32, 20, 14, 22,
                 11, 24, 16, 8, 10, 34, 24, 19,
                 11, 16, 16, 8, 34, 10, 26, 19, 19]


def detail_row(r: dict) -> list:
    def nz(v):
        return "" if v is None else v

    return [
        nz(r.get("masterId")), nz(r["ocOrderNo"]), nz(r["status"]),
        nz(r["sfCity"]), nz(r["sfProvince"]), nz(r["sfZip"]), nz(r["sfAddr"]),
        nz(r["sfContact"]), nz(r["sfPhone"]), nz(r["sfAddrId"]),
        nz(r["dofVendor"]), nz(r["dofNode"]), nz(r["dofCity"]), nz(r["dofState"]),
        nz(r["dofZip"]), nz(r["dofAddr"]), nz(r["dofName"]), nz(r["dofTime"]),
        nz(r["rdcVendor"]), nz(r["rdcNode"]), nz(r["rdcCity"]), nz(r["rdcState"]),
        nz(r["rdcAddr"]), nz(r["rdcZip"]), nz(r["rdcName"]), nz(r["rdcTime"]),
        nz(r["orderCreateTime"]),
    ]


def summarize(rows: list):
    """返回 (shipfrom 汇总行, 统计)。"""
    # 某发货地总单量
    sf_total = collections.Counter()
    for r in rows:
        if not r["hasSf"]:
            continue
        sf_total[(r["sfCity"], r["sfProvince"], r["sfZip"])] += 1
    # 发货地 × Dropoff × RDC
    combo = collections.Counter()
    for r in rows:
        if not r["hasSf"] or not r["rdcNode"]:
            continue
        combo[(r["sfCity"], r["sfProvince"], r["sfZip"],
               r["dofVendor"], r["dofNode"], r["dofCity"], r["dofZip"], r["dofAddr"],
               r["rdcVendor"], r["rdcNode"], r["rdcCity"], r["rdcState"],
               r["rdcAddr"], r["rdcZip"], r["rdcName"])] += 1
    out = []
    for k, cnt in sorted(combo.items(), key=lambda x: (-x[1], x[0])):
        (city, prov, zipc, dv, dnode, dcity, dzip, daddr,
         rv, node, rcity, rstate, raddr, rzip, rname) = k
        tot = sf_total[(city, prov, zipc)]
        out.append([city, prov, zipc, dv, dnode, dcity, dzip, daddr,
                    rv, node, rcity, rstate, raddr, rzip, rname,
                    cnt, tot, round(cnt / tot * 100, 1) if tot else ""])
    return out, sf_total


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

    valid = [r for r in rows if r["rdcNode"]]

    # --- Sheet1 发货地(ShipFrom) → Dropoff → RDC 汇总
    summ, sf_total = summarize(rows)
    ws1 = wb.active
    ws1.title = "发货地→RDC汇总"
    h1 = ["发货城市(ShipFrom)", "发货州", "发货邮编",
          "Dropoff供应商", "Dropoff节点", "Dropoff城市", "Dropoff邮编", "Dropoff地址",
          "RDC供应商", "RDC节点", "RDC节点城市", "RDC州", "RDC节点地址", "RDC节点邮编", "RDC网点名",
          "单量", "该发货地总单量", "占比%"]
    write_sheet(ws1, h1, summ,
                [20, 8, 12, 11, 24, 16, 10, 32, 11, 16, 16, 8, 34, 10, 26, 8, 14, 8])

    # --- Sheet2 发货地→RDC 明细（全部有 RDC 节点的单）
    ws2 = wb.create_sheet("发货地→RDC明细")
    write_sheet(ws2, DETAIL_HEADERS, [detail_row(r) for r in valid], DETAIL_WIDTHS)

    # --- Sheet3 样例
    ws3 = wb.create_sheet("样例")
    write_sheet(ws3, DETAIL_HEADERS, [detail_row(r) for r in valid[:sample_n]], DETAIL_WIDTHS)

    # --- Sheet4 统计与口径
    ws4 = wb.create_sheet("统计与口径")
    total = len(rows)
    has_sf = sum(1 for r in rows if r["hasSf"])
    has_master = sum(1 for r in rows if r.get("masterId"))
    has_ev = sum(1 for r in rows if r["hasEv"])
    n_rdc = len(valid)
    pup = sum(1 for r in valid if r["rdcNode"] == "PUP")
    srt = sum(1 for r in valid if r["rdcNode"] == "shipment.sorted")
    pair = sum(1 for r in valid if r["hasSf"])
    # Dropoff
    n_dof = sum(1 for r in rows if r["dofNode"])
    dof_pu = sum(1 for r in rows if r["dofNode"] == "ARR")
    dof_lm = sum(1 for r in rows if r["dofNode"] == "shipment.ready_for_pickup")
    dof_in_valid = sum(1 for r in valid if r["dofNode"])
    # Dropoff 邮编 == RDC 节点邮编
    same_dof_rdc = sum(1 for r in valid
                       if r["dofZip"] and r["dofZip"] == r["rdcZip"])
    # ShipFrom 邮编 == RDC 节点邮编
    same_sf = sum(1 for r in valid
                  if r["sfZip"] and r["sfZip"].split("-")[0] == r["rdcZip"].split("-")[0])
    # PUP 仓城市分布
    pup_city = collections.Counter(r["rdcCity"] for r in valid if r["rdcNode"] == "PUP")
    lms_city = collections.Counter(r["rdcCity"] for r in valid if r["rdcNode"] == "shipment.sorted")
    lines = [
        ("数据快照", f"{meta.get('generatedAt', '')}（窗口 {meta.get('dateFrom', '')} ~ {meta.get('dateTo', '')}）"),
        ("订单总数", total),
        ("有客户主账号（masterSellerId）", has_master),
        ("有 ShipFrom（发货地址接口命中）", has_sf),
        ("无 ShipFrom", total - has_sf),
        ("有事件流订单", has_ev),
        ("有 Dropoff 节点（ARR 或 shipment.ready_for_pickup）", n_dof),
        ("  · ARR（PUDO INC）", dof_pu),
        ("  · shipment.ready_for_pickup（LMS）", dof_lm),
        ("有 RDC 节点（PUP 或 shipment.sorted）", n_rdc),
        ("  · PUP（PUDO INC）", pup),
        ("  · shipment.sorted（LMS）", srt),
        ("既有 ShipFrom 又有 RDC 节点", pair),
        ("有效明细中带 Dropoff 节点", dof_in_valid),
        ("Dropoff 邮编 == RDC 节点邮编", f"{same_dof_rdc} / {n_rdc}"),
        ("RDC 节点邮编 == ShipFrom 邮编", f"{same_sf} / {n_rdc}"),
        ("", ""),
        ("客户主账号口径", "列表接口 tracking-number-list 的 masterSellerId（= 详情弹窗「客户主账号」）"),
        ("ShipFrom 口径", "订单综合查询 → 订单详情 → 发货/退货地址 → 发货地址（接口 address-info 的 waybillSenderDTO）"),
        ("  · 城市/州/邮编/详细地址", "sendCity / sendProvince / sendZipcode / sendAddr1"),
        ("  · 联系人/电话/地址ID", "sendContactFullName / sendContactPhone / sendAddrId"),
        ("Dropoff 口径", "轨迹节点：PUDO INC 的 ARR（Customer drop-off at PUDOpoint）/ LMS 的 shipment.ready_for_pickup（At store, awaiting LMS pickup）；一单多条取最后一条"),
        ("  · ARR 字段", "城市 = oprCity；地址 = oprDistrict；邮编 = zipCode；州 = oprState"),
        ("  · ready_for_pickup 字段", "城市 = oprCity；地址 = oprDistrict；邮编 = zipCode；网点名 = specialOprDesc.locationName"),
        ("RDC 口径", "轨迹节点：PUDO INC 的 PUP（Picked up from warehouse）/ LMS 的 shipment.sorted（At LMS facility…）；一单多条取最后一条（oprTimestamp 最大）"),
        ("  · PUP 字段", "节点城市 = oprCity（如 Elizabeth US / Santa Clarita US / Miami US）；节点地址 = oprDistrict；节点邮编 = zipCode"),
        ("  · sorted 字段", "城市 = oprCity；地址 = oprDistrict；邮编 = zipCode；网点名 = specialOprDesc.locationName"),
        ("注意", "Dropoff 节点与 RDC 节点的 oprDistrict/zipCode 基本一致（同 zip 15,209/15,255），"
               "即轨迹里的地址/邮编就是交件网点本身；PUP 的 oprCity 是 PUDO 仓城市，与地址/邮编不是同一地点。"),
        ("", ""),
        ("PUP 仓城市分布（Top 15）", ""),
    ]
    for c, n in pup_city.most_common(15):
        lines.append((f"  PUP {c or '(空)'}", n))
    lines.append(("LMS 站点城市分布（Top 15）", ""))
    for c, n in lms_city.most_common(15):
        lines.append((f"  LMS {c or '(空)'}", n))

    ws4.append(["指标", "值"])
    for c in (1, 2):
        ws4.cell(row=1, column=c).fill = hdr_fill
        ws4.cell(row=1, column=c).font = hdr_font
    for k, v in lines:
        ws4.append([k, v])
    ws4.column_dimensions["A"].width = 44
    ws4.column_dimensions["B"].width = 110

    out.parent.mkdir(parents=True, exist_ok=True)
    wb.save(out)
    print(f"[out] {out}  汇总 {len(summ)} 组 / 有效明细 {n_rdc} 单 / 有ShipFrom {has_sf} 单")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cached", action="store_true", help="复用 data/_online_*.json，不下载")
    ap.add_argument("--out", default=str(DATA / "发货地到RDC_全量.xlsx"))
    ap.add_argument("--sample", type=int, default=40)
    ap.add_argument("--csv", action="store_true", help="同时导出全量明细 CSV（data/发货地到RDC_全量明细.csv）")
    args = ap.parse_args()

    d, e = load_local() if args.cached else fetch_online()
    shipfrom = load_shipfrom()
    master = load_master()
    rows, meta = build_rows(d, e, shipfrom, master)
    export_xlsx(rows, meta, Path(args.out), args.sample)
    if args.csv:
        import csv
        valid = [r for r in rows if r["rdcNode"]]
        p = DATA / "发货地到RDC_全量明细.csv"
        with p.open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(DETAIL_HEADERS)
            for r in valid:
                w.writerow(detail_row(r))
        print(f"[out] {p}  {len(valid)} 行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
