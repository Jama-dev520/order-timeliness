"""把 DBeaver 导出的 SQL 结果（HTML）与本项目的 PUDO 扫描事件表逐字段比对。

DBeaver「导出结果集 → HTML」的文件直接喂进来即可，不需要先转 CSV。

用法：
    python diff_sql_export.py data/PUDO扫描事件.xlsx  <dbeaver导出.html>
    python diff_sql_export.py                          # 自动取最新的 dbeaver 导出 + 默认 xlsx

键是 (Tracking Number, Event Type)，因为同一单可能同时命中表一和表二
（USPDPPS6000058789N：既有 HUB 扫描又有 LMS 揽收）。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DATA = BASE / "data"
DEFAULT_XLSX = DATA / "PUDO扫描事件.xlsx"
DBEAVER_DIR = Path.home() / "AppData/Local/Temp/.dbeaver-temp"

FIELDS = ["Event Description", "ScanDate", "TimeZoneOffset", "timezoneID"]


def parse_dbeaver_html(path: Path) -> dict[tuple[str, str], list[str]]:
    """DBeaver 的结果集 HTML：每个 <tr> 里 6 个 <td>，无表头。"""
    html = path.read_text(encoding="utf-8", errors="replace")
    rows = re.findall(r"<tr[^>]*>((?:\s*<td>.*?</td>){6})</tr>", html, re.S)
    out = {}
    for r in rows:
        c = [re.sub(r"<[^>]+>", "", x).strip()
             for x in re.findall(r"<td>(.*?)</td>", r, re.S)]
        if len(c) == 6 and c[0]:
            out[(c[0], c[1])] = c[2:]
    return out


def parse_xlsx(path: Path) -> dict[tuple[str, str], list[str]]:
    from openpyxl import load_workbook

    wb = load_workbook(path)
    ws = wb.active
    head = [str(c.value or "").strip() for c in ws[1]]
    idx = {h: i for i, h in enumerate(head)}
    need = ["Tracking Number", "Event Type", *FIELDS]
    miss = [n for n in need if n not in idx]
    if miss:
        raise SystemExit(f"表头缺列 {miss}，实际表头：{head}")

    out = {}
    for row in ws.iter_rows(min_row=2, values_only=True):
        if not row or not row[idx["Tracking Number"]]:
            continue
        vals = ["" if row[idx[n]] is None else str(row[idx[n]]).strip() for n in need]
        out[(vals[0], vals[1])] = vals[2:]
    return out


def newest_dbeaver_export() -> Path | None:
    cands = sorted(DBEAVER_DIR.glob("*/data-files/*.html"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    return cands[0] if cands else None


def main() -> int:
    args = sys.argv[1:]
    xlsx = Path(args[0]) if len(args) > 0 else DEFAULT_XLSX
    if len(args) > 1:
        html = Path(args[1])
    else:
        html = newest_dbeaver_export()
        if not html:
            raise SystemExit("没找到 DBeaver 导出，请显式传入 HTML 路径")

    if not html.exists():
        raise SystemExit(f"文件不存在：{html}")
    if not xlsx.exists():
        raise SystemExit(f"表不存在：{xlsx}（先跑 export_scan_events.py）")

    sql = parse_dbeaver_html(html)
    loc = parse_xlsx(xlsx)
    print(f"SQL  : {html.name}  {len(sql)} 行 / {len({k[0] for k in sql})} 单")
    print(f"本地 : {xlsx.name}   {len(loc)} 行 / {len({k[0] for k in loc})} 单")
    print()

    only_sql = sorted(set(sql) - set(loc))
    only_loc = sorted(set(loc) - set(sql))
    common = set(sql) & set(loc)

    diffs = []
    for k in sorted(common):
        for i, (a, b) in enumerate(zip(sql[k], loc[k])):
            if a != b:
                diffs.append((k, FIELDS[i], a, b))

    print(f"交集 {len(common)} 行")
    print(f"字段差异 {len(diffs)} 条")
    for k, f, a, b in diffs[:60]:
        print(f"  ✗ {k[0]} {k[1]:8} {f:15} SQL={a!r} 本地={b!r}")
    if len(diffs) > 60:
        print(f"  ... 还有 {len(diffs) - 60} 条")

    if only_sql:
        print(f"\n只在 SQL 有 {len(only_sql)} 行（本地抓取窗口/时刻没覆盖到）：")
        for k in only_sql[:30]:
            print(f"  + {k[0]} {k[1]:8} {sql[k][1]:20} {sql[k][3]}")
        if len(only_sql) > 30:
            print(f"  ... 还有 {len(only_sql) - 30} 行")

    if only_loc:
        print(f"\n⚠ 只在本地有 {len(only_loc)} 行（SQL 漏了，需要查口径）：")
        for k in only_loc[:30]:
            print(f"  - {k[0]} {k[1]:8} {loc[k][1]:20} {loc[k][3]}")
        if len(only_loc) > 30:
            print(f"  ... 还有 {len(only_loc) - 30} 行")

    ok = not diffs and not only_sql and not only_loc
    print("\n" + ("✓ 完全一致" if ok else "✗ 存在差异"))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
