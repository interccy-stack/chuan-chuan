#!/usr/bin/env python3
"""测试各 AI 网站是否支持 iframe 嵌入"""

import requests

SITES = {
    "豆包": "https://www.doubao.com/chat/",
    "通义千问": "https://tongyi.aliyun.com/",
    "Kimi": "https://kimi.moonshot.cn/",
    "文心一言": "https://yiyan.baidu.com/",
    "ChatGPT": "https://chat.openai.com/",
}

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
}

print("iframe 嵌入测试结果")
print("=" * 60)

for name, url in SITES.items():
    try:
        resp = requests.get(url, headers=headers, timeout=10, allow_redirects=True)
        x_frame = resp.headers.get("X-Frame-Options", "")
        csp = resp.headers.get("Content-Security-Policy", "")
        
        # 检查是否允许 iframe
        blocked = False
        reason = ""
        
        if x_frame.upper() in ["DENY", "SAMEORIGIN"]:
            blocked = True
            reason = f"X-Frame-Options: {x_frame}"
        elif "frame-ancestors" in csp.lower():
            # 检查 CSP 是否限制
            if "'none'" in csp.lower() or "'self'" in csp.lower():
                blocked = True
                reason = f"CSP frame-ancestors 限制"
        
        status = "[X] 被拒绝" if blocked else "[OK] 可嵌入"
        print(f"\n{name}: {status}")
        print(f"  URL: {url}")
        print(f"  状态码：{resp.status_code}")
        if x_frame:
            print(f"  X-Frame-Options: {x_frame}")
        if "frame-ancestors" in csp.lower():
            print(f"  CSP frame-ancestors: 有限制")
        if reason:
            print(f"  原因：{reason}")
            
    except Exception as e:
        print(f"\n{name}: [X] 请求失败")
        print(f"  错误：{e}")

print("\n" + "=" * 60)
print("结论：")
print("- [OK] 可嵌入 = 可以用 iframe 方案")
print("- [X] 被拒绝 = 需要用 headed 窗口或 CDP 方案")
