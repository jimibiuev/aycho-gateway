#!/usr/bin/env python3
"""
检查代理节点能否真正打开 Gemini（区分「能连通」和「能过地区限制」）。

两种用法：

1) 测当前选中的节点（手动切换节点后运行）：
   python3 check_gemini.py --proxy socks5h://127.0.0.1:7890

2) 自动切换并批量测（Clash / Mihomo / Clash Verge Rev / Mihomo Party）：
   python3 check_gemini.py --clash-api 127.0.0.1:9090 --mixed 127.0.0.1:7890 --group GLOBAL

判定结果：
   PASS          正常返回 Gemini 页面
   PASS_LOGIN    跳转 Google 登录页（地区本身可用，仅需账号）
   REGION        Gemini 明确提示该地区不可用
   CAPTCHA       被判定为机器流量 / 需要人机验证
   DEAD          Google 都连不上（节点本身不通）
   HTTP_xxx      其它异常状态码

需要系统里有 curl。批量模式只对 Clash 系内核有效（有 external-controller）。
"""
import argparse
import json
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")

REGION_RE = re.compile(
    r"(isn'?t available in your country|is not available in your country"
    r"|not available in your (country|region)|not currently available in this country"
    r"|isn'?t supported in your (country|region)|Gemini is not available"
    r"|该地区|暂不支持所在)", re.I)
CAPTCHA_RE = re.compile(
    r"(unusual traffic|recaptcha|/sorry/|not a robot|automated queries|异常流量)", re.I)

RANK = {"PASS": 0, "PASS_LOGIN": 1, "CAPTCHA": 2, "REGION": 3, "DEAD": 4}


def curl(url, proxy=None, timeout=20):
    cmd = ["curl", "-sS", "-L", "--compressed", "--max-time", str(timeout),
           "-w", "\n@@META@@%{http_code}|%{url_effective}", "-o", "-"]
    if proxy:
        cmd += ["--proxy", proxy]
    cmd += ["-A", UA, url]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 8)
        out = p.stdout
    except Exception:
        return 0, "", ""
    if "@@META@@" in out:
        body, meta = out.rsplit("\n@@META@@", 1)
        code, _, eff = meta.partition("|")
        try:
            code = int(code)
        except ValueError:
            code = 0
        return code, eff, body
    return 0, "", out


def geo(proxy):
    code, _, body = curl("https://ipinfo.io/json", proxy, 10)
    if code == 200:
        try:
            d = json.loads(body)
            return d.get("country", "??"), (d.get("org") or "")[:28]
        except Exception:
            pass
    return "??", ""


def test_node(proxy):
    code, _, _ = curl("https://www.google.com/generate_204", proxy, 12)
    if code not in (200, 204):
        cc, org = "??", ""
        return {"verdict": "DEAD", "http": code, "cc": cc, "note": "Google 不可达"}

    cc, org = geo(proxy)
    code, eff, body = curl("https://gemini.google.com/app", proxy, 25)
    if code == 0:
        return {"verdict": "DEAD", "http": 0, "cc": cc, "note": "Gemini 请求超时"}
    if REGION_RE.search(body):
        return {"verdict": "REGION", "http": code, "cc": cc, "note": "提示地区不可用"}
    if CAPTCHA_RE.search(body) or code in (429, 403):
        return {"verdict": "CAPTCHA", "http": code, "cc": cc, "note": "人机验证/风控"}
    if "accounts.google.com" in eff:
        return {"verdict": "PASS_LOGIN", "http": code, "cc": cc, "note": "跳登录页，地区可用"}
    if code == 200 and "gemini" in body.lower():
        return {"verdict": "PASS", "http": code, "cc": cc, "note": "正常"}
    if code == 200:
        return {"verdict": "PASS", "http": code, "cc": cc, "note": "200 但无关键字，存疑"}
    return {"verdict": f"HTTP_{code}", "http": code, "cc": cc, "note": ""}


def _opener():
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


def clash(api, path, secret=None, method="GET", payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(f"http://{api}{path}", data=data, method=method)
    if payload is not None:
        req.add_header("Content-Type", "application/json")
    if secret:
        req.add_header("Authorization", f"Bearer {secret}")
    with _opener().open(req, timeout=8) as r:
        raw = r.read()
    return json.loads(raw) if raw else {}


def switch(api, group, name, secret):
    clash(api, "/proxies/" + urllib.parse.quote(group), secret, "PUT", {"name": name})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--proxy", help="本地代理地址，如 socks5h://127.0.0.1:7890")
    ap.add_argument("--clash-api", help="Clash external-controller，如 127.0.0.1:9090")
    ap.add_argument("--mixed", help="Clash 混合端口，如 127.0.0.1:7890")
    ap.add_argument("--group", default="GLOBAL", help="要遍历的代理组，默认 GLOBAL")
    ap.add_argument("--secret", default=None, help="Clash API secret")
    ap.add_argument("--out", help="把 PASS / PASS_LOGIN 的节点名写入文件")
    a = ap.parse_args()

    if not a.proxy and not (a.clash_api and a.mixed):
        ap.error("需要 --proxy，或 --clash-api 配 --mixed")

    results = []
    if a.proxy:
        r = test_node(a.proxy)
        results.append(("current", r))
    else:
        data = clash(a.clash_api, "/proxies", a.secret)
        proxies = data.get("proxies", {})
        if a.group not in proxies:
            sys.exit(f"找不到代理组 {a.group}，可用组：{', '.join(proxies)[:300]}")
        names = [n for n in proxies[a.group].get("all", [])
                 if proxies.get(n, {}).get("type") not in
                 ("Selector", "URLTest", "Fallback", "LoadBalance",
                  "Direct", "Reject", "Compatible", "Pass", "RejectDrop")]
        print(f"共 {len(names)} 个节点，开始测试……\n")
        for i, name in enumerate(names, 1):
            try:
                switch(a.clash_api, a.group, name, a.secret)
                time.sleep(0.6)
                r = test_node(f"socks5h://{a.mixed}")
            except Exception as e:
                r = {"verdict": "DEAD", "http": 0, "cc": "??", "note": f"切换失败 {e}"}
            print(f"[{i:>3}/{len(names)}] {r['verdict']:<11} {r['cc']:<3} {name[:60]}")
            results.append((name, r))

    print("\n" + "=" * 78)
    print(f"{'判定':<12}{'地区':<5}{'HTTP':<6}{'节点'}")
    print("-" * 78)
    for name, r in sorted(results, key=lambda x: (RANK.get(x[1]["verdict"], 9), x[1]["verdict"])):
        print(f"{r['verdict']:<12}{r['cc']:<5}{r['http']:<6}{name[:48]}  {r['note']}")

    ok = [n for n, r in results if r["verdict"] in ("PASS", "PASS_LOGIN")]
    print("-" * 78)
    print(f"可用（PASS / PASS_LOGIN）：{len(ok)} / {len(results)}")
    if a.out and ok:
        with open(a.out, "w", encoding="utf-8") as f:
            f.write("\n".join(ok) + "\n")
        print(f"已写入 {a.out}")


if __name__ == "__main__":
    main()
