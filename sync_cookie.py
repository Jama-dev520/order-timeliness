#!/usr/bin/env python3
"""从你自己已登录的 Chrome 里同步 hk-sit → .env → GitHub Secret → 触发部署。

为什么需要它：OC 的登录态是一个 UUID 会话（hk-sit），服务端约 3 天硬过期，
**没有 refresh token**，所以没法在后台静默续期。但只要你用带调试端口的 Chrome
登录过，脚本就能直接把那条 cookie 搬过来——不用再走登录流程，不用输验证码。

前提：Chrome 必须以 --remote-debugging-port=9222 启动。
日常直接双击「更新登录态.bat」（桌面的 OC-更新登录态.bat）——它会一条龙做完：
检测端口 → 必要时自动重启 Chrome → 等你登录 → 再调本脚本。

用法：
  python sync_cookie.py              # 取 cookie → 验证 → 写 .env → 推 Secret → 触发部署
  python sync_cookie.py --local      # 只写 .env，不碰线上
  python sync_cookie.py --no-run     # 写 .env + Secret，不触发部署
  python sync_cookie.py --port 9333  # Chrome 换了端口
  python sync_cookie.py --check      # 只看 Chrome 里有没有可用的 hk-sit
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE))
BAT = BASE / "更新登录态.bat"


def log(msg: str = "") -> None:
    try:
        print(msg, flush=True)
    except UnicodeEncodeError:            # Windows GBK 控制台兜底
        print(msg.encode("utf-8", "replace").decode("utf-8", "replace"), flush=True)


def cdp_alive(port: int) -> dict | None:
    """调试端口活着就返回 /json/version 的内容。"""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=3) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return None


def grab_hk_sit(port: int) -> list[dict]:
    """通过 CDP 取所有 context 里的 hk-sit（HttpOnly 也能拿到）。"""
    from playwright.sync_api import sync_playwright

    out: list[dict] = []
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}", timeout=15000)
        try:
            for ctx in browser.contexts:
                for c in ctx.cookies():
                    if str(c.get("name") or "") == "hk-sit":
                        out.append(c)
        finally:
            browser.close()
    return out


def pick(cands: list[dict]) -> dict | None:
    """优先 .orangeconnex.com 这个域，其次任意一个还活着的。"""
    if not cands:
        return None
    for c in cands:
        if str(c.get("domain") or "").lstrip(".") == "orangeconnex.com":
            return c
    return cands[0]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--local", action="store_true", help="只写 .env")
    ap.add_argument("--no-run", action="store_true", help="同步 Secret 但不触发部署")
    ap.add_argument("--check", action="store_true", help="只看 Chrome 里有没有")
    args = ap.parse_args()

    ver = cdp_alive(args.port)
    if not ver:
        log(f"✗ 端口 {args.port} 连不上——Chrome 不是用调试模式启动的。")
        log()
        log(f"  做法：双击「{BAT.name}」（或用桌面那个 OC-更新登录态.bat）。")
        log("  它会问要不要自动重启 Chrome，输 Y 就行；登录 OC 后回车，剩下的它自己做完。")
        return 2

    log(f"✓ 已连上浏览器：{ver.get('Browser')}（{ver.get('webSocketDebuggerUrl', '')[:40]}…）")

    cands = grab_hk_sit(args.port)
    if not cands:
        log("✗ 浏览器里没有 hk-sit —— 先在浏览器里登录一次 OC 后台，再回来跑。")
        log("  （登录页 https://sso-portal-hk.orangeconnex.com ，正常登录即可）")
        return 3

    log(f"  找到 {len(cands)} 条 hk-sit：")
    for c in cands:
        exp = c.get("expires")
        when = "-" if not exp or exp < 0 else datetime.fromtimestamp(exp).strftime("%Y-%m-%d %H:%M")
        log(f"    {c.get('domain'):26} {str(c.get('value'))[:8]}…  到期 {when}")

    c = pick(cands)
    cookie = f"hk-sit={c.get('value')}"
    log(f"  选用 {c.get('domain')} 那条（{len(cookie)} 字符）")

    import login_browser as lb
    ok, msg = lb.verify_cookie(cookie)
    if not ok:
        log(f"✗ 这条 cookie 已失效：{msg}")
        log("  在浏览器里刷新一下 OC 页面（必要时重新登录），再跑一次。")
        return 4
    log(f"✓ 接口验证通过：{msg}")

    if args.check:
        log("（--check 模式，未做任何改动）")
        return 0

    lb.write_cookie(cookie)
    log("✓ 已写入 .env 的 OC_COOKIE")

    if args.local:
        log("（--local 模式，未同步到 GitHub）")
        return 0

    import renew_token as rt
    rt.push_secret(cookie)

    if args.no_run:
        log("（--no-run 模式，未触发部署）")
        return 0

    rt.trigger("chrome 同步 cookie")   # trigger() 内部已打印「已触发部署工作流」
    ok, rid = rt.wait_run()
    if ok:
        log(f"✓ 线上部署成功（run {rid}）")
        return 0
    log(f"✗ 线上部署未成功（run {rid}），看日志：gh run view {rid} -R {rt.REPO} --log-failed")
    return 5


if __name__ == "__main__":
    raise SystemExit(main())
