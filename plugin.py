#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
串串 (Chuan Chuan) — 智能体操控网页AI 插件后端  v3.0

CDP 方案：
- 插件启动时自动启动 Chrome（带 --remote-debugging-port=9222）
- 后端通过 CDP WebSocket 操控 Chrome
- 前端 iframe 嵌入目标网站
- 智能体通过 API 操控浏览器

架构：
┌─────────────────────────────────────────┐
│  云服务器                                │
│  ┌───────────────────────────────────┐  │
│  │  Chrome (CDP:9222)                │  │
│  │  - 打开豆包网页                    │  │
│  │  - 智能体通过 CDP 操控            │  │
│  └───────────────────────────────────┘  │
│  远程桌面 ← 用户看到浏览器窗口          │
└─────────────────────────────────────────┘
"""

import asyncio
import base64
import json
import logging
import os
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx
import websockets
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

logger = logging.getLogger("qwenpaw").getChild("plugin.chuan-chuan")

# ═══════════════════════════════════════════════════════
# 路径
# ═══════════════════════════════════════════════════════

PLUGIN_DIR = Path(__file__).parent
FRONTEND_DIST = PLUGIN_DIR / "frontend" / "dist"

# CDP 配置
CDP_PORT = 9222
CDP_HOST = "127.0.0.1"
CHROME_USER_DATA_DIR = Path(os.environ.get("TEMP", "/tmp")) / "chrome-cdp-profile"

# 目标网站配置
TARGET_SITES: Dict[str, Dict[str, str]] = {
    "doubao": {
        "name": "豆包",
        "url": "https://www.doubao.com/chat/",
        "icon": "🫘",
        "description": "字节跳动旗下AI助手，支持多模态对话",
    },
    "tongyi": {
        "name": "通义千问",
        "url": "https://tongyi.aliyun.com/",
        "icon": "☁️",
        "description": "阿里云通义系列AI助手",
    },
    "kimi": {
        "name": "Kimi",
        "url": "https://kimi.moonshot.cn/",
        "icon": "🌙",
        "description": "月之暗面长文本AI助手",
    },
    "wenxin": {
        "name": "文心一言",
        "url": "https://yiyan.baidu.com/",
        "icon": "💬",
        "description": "百度文心大模型AI助手",
    },
    "chatgpt": {
        "name": "ChatGPT",
        "url": "https://chatgpt.com/",
        "icon": "🤖",
        "description": "OpenAI ChatGPT — GPT-4o 多模态对话",
    },
}


# ═══════════════════════════════════════════════════════
# Chrome 启动器
# ═══════════════════════════════════════════════════════

def find_chrome_path() -> Optional[str]:
    """查找 Chrome/Edge 可执行文件路径"""
    paths = [
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        "/usr/bin/google-chrome",
        "/usr/bin/chromium-browser",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    ]
    for path in paths:
        if os.path.exists(path):
            return path
    return None


def is_chrome_running() -> bool:
    """检查 Chrome CDP 是否已运行"""
    try:
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(1)
        result = sock.connect_ex((CDP_HOST, CDP_PORT))
        sock.close()
        return result == 0
    except:
        return False


async def start_chrome(url: str = "") -> Dict[str, Any]:
    """启动 Chrome 并开启 CDP"""
    if is_chrome_running():
        return {"status": "already_running", "cdp_port": CDP_PORT}
    
    chrome_path = find_chrome_path()
    if not chrome_path:
        return {"status": "error", "message": "未找到 Chrome/Edge"}
    
    # 创建用户数据目录
    CHROME_USER_DATA_DIR.mkdir(parents=True, exist_ok=True)
    
    # 构建启动命令
    cmd = [
        chrome_path,
        f"--remote-debugging-port={CDP_PORT}",
        f"--user-data-dir={CHROME_USER_DATA_DIR}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-timer-throttling",
        "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding",
    ]
    
    if url:
        cmd.append(url)
    
    try:
        subprocess.Popen(cmd, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0)
        # 等待 Chrome 启动
        for _ in range(30):
            if is_chrome_running():
                return {"status": "started", "cdp_port": CDP_PORT}
            await asyncio.sleep(0.2)
        return {"status": "error", "message": "Chrome 启动超时"}
    except Exception as e:
        return {"status": "error", "message": str(e)}


# ═══════════════════════════════════════════════════════
# CDP 客户端
# ═══════════════════════════════════════════════════════

class CDPClient:
    """Chrome DevTools Protocol 客户端"""
    
    def __init__(self):
        self.ws = None
        self.message_id = 0
        self.target_id = None
    
    async def connect(self) -> bool:
        """连接到 Chrome CDP"""
        try:
            # 获取 WebSocket URL
            async with httpx.AsyncClient() as client:
                resp = await client.get(f"http://{CDP_HOST}:{CDP_PORT}/json/version")
                if resp.status_code != 200:
                    return False
                data = resp.json()
                ws_url = data.get("webSocketDebuggerUrl")
                if not ws_url:
                    return False
            
            # 连接 WebSocket
            self.ws = await websockets.connect(ws_url)
            return True
        except Exception as e:
            logger.error(f"CDP 连接失败: {e}")
            return False
    
    async def disconnect(self):
        """断开连接"""
        if self.ws:
            await self.ws.close()
            self.ws = None
    
    async def send_command(self, method: str, params: Dict = None) -> Dict:
        """发送 CDP 命令"""
        if not self.ws:
            if not await self.connect():
                return {"error": "未连接到 Chrome"}
        
        self.message_id += 1
        msg = {
            "id": self.message_id,
            "method": method,
            "params": params or {},
        }
        
        await self.ws.send(json.dumps(msg))
        
        # 等待响应
        while True:
            response = await self.ws.recv()
            data = json.loads(response)
            if data.get("id") == self.message_id:
                return data
    
    async def get_targets(self) -> list:
        """获取所有标签页"""
        async with httpx.AsyncClient() as client:
            resp = await client.get(f"http://{CDP_HOST}:{CDP_PORT}/json/list")
            if resp.status_code == 200:
                return resp.json()
        return []
    
    async def get_active_target(self) -> Optional[str]:
        """获取当前活跃的标签页 ID"""
        targets = await self.get_targets()
        for t in targets:
            if t.get("type") == "page" and t.get("url", "").startswith("http"):
                return t.get("id")
        return None
    
    async def navigate(self, url: str) -> Dict:
        """导航到 URL"""
        return await self.send_command("Page.navigate", {"url": url})
    
    async def screenshot(self) -> Optional[str]:
        """截图并返回 base64"""
        result = await self.send_command("Page.captureScreenshot", {"format": "png"})
        if "result" in result and "data" in result["result"]:
            return result["result"]["data"]
        return None
    
    async def get_content(self) -> str:
        """获取页面文本内容"""
        result = await self.send_command("Runtime.evaluate", {
            "expression": "document.body.innerText",
            "returnByValue": True,
        })
        if "result" in result and "result" in result["result"]:
            return result["result"]["result"].get("value", "")
        return ""
    
    async def click(self, selector: str) -> Dict:
        """点击元素"""
        # 使用 JavaScript 点击
        js = f"""
        (function() {{
            const el = document.querySelector('{selector}');
            if (el) {{
                el.click();
                return 'clicked';
            }}
            return 'not found';
        }})()
        """
        result = await self.send_command("Runtime.evaluate", {
            "expression": js,
            "returnByValue": True,
        })
        return result
    
    async def type_text(self, selector: str, text: str) -> Dict:
        """输入文字"""
        # 使用 JavaScript 输入
        js = f"""
        (function() {{
            const el = document.querySelector('{selector}');
            if (el) {{
                el.value = '{text}';
                el.dispatchEvent(new Event('input', {{ bubbles: true }}));
                el.dispatchEvent(new Event('change', {{ bubbles: true }}));
                return 'typed';
            }}
            return 'not found';
        }})()
        """
        result = await self.send_command("Runtime.evaluate", {
            "expression": js,
            "returnByValue": True,
        })
        return result
    
    async def press_key(self, key: str) -> Dict:
        """按键"""
        # 映射按键
        key_map = {
            "Enter": "Enter",
            "Tab": "Tab",
            "Escape": "Escape",
            "Backspace": "Backspace",
        }
        key_name = key_map.get(key, key)
        
        result = await self.send_command("Input.dispatchKeyEvent", {
            "type": "keyDown",
            "key": key_name,
            "code": key_name,
            "windowsVirtualKeyCode": ord(key_name[0]) if len(key_name) == 1 else 0,
        })
        return result


# 全局 CDP 客户端
cdp_client = CDPClient()


# ═══════════════════════════════════════════════════════
# 请求模型
# ═══════════════════════════════════════════════════════

class AgentChatRequest(BaseModel):
    agent_id: str
    message: str
    session_id: Optional[str] = None


class CDPNavigateRequest(BaseModel):
    url: str


class CDPCclickRequest(BaseModel):
    selector: str


class CDPTypeRequest(BaseModel):
    selector: str
    text: str


class CDPPressKeyRequest(BaseModel):
    key: str


# ═══════════════════════════════════════════════════════
# HTTP 路由器
# ═══════════════════════════════════════════════════════

def create_router() -> APIRouter:
    router = APIRouter()

    # ── 目标网站列表 ──
    @router.get("/sites")
    async def list_sites():
        return {"sites": TARGET_SITES}

    # ── 获取 QwenPaw 智能体列表 ──
    @router.get("/agents")
    async def list_agents(request: Request):
        """从 QwenPaw API 获取可用智能体列表。"""
        try:
            auth_header = request.headers.get("Authorization", "")
            base_url = str(request.base_url).rstrip("/")

            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(
                    f"{base_url}/api/agents",
                    headers={"Authorization": auth_header},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    agents = []
                    for a in data.get("agents", []):
                        if a.get("enabled", True):
                            agents.append({
                                "id": a.get("id", ""),
                                "name": a.get("name", a.get("id", "")),
                                "description": a.get("description", ""),
                            })
                    return {"agents": agents}

                return {"agents": []}
        except Exception as e:
            logger.warning(f"获取智能体列表失败: {e}")
            return {"agents": [], "error": str(e)}

    # ── Chrome 状态 ──
    @router.get("/chrome/status")
    async def chrome_status():
        """检查 Chrome CDP 状态"""
        running = is_chrome_running()
        return {
            "running": running,
            "cdp_port": CDP_PORT,
            "cdp_host": CDP_HOST,
        }

    # ── 启动 Chrome ──
    @router.post("/chrome/start")
    async def chrome_start(request: Request):
        """启动 Chrome 并开启 CDP"""
        try:
            data = await request.json()
            url = data.get("url", "")
        except:
            url = ""
        
        result = await start_chrome(url)
        return result

    # ── CDP: 导航 ──
    @router.post("/cdp/navigate")
    async def cdp_navigate(req: CDPNavigateRequest):
        """导航到 URL"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        result = await cdp_client.navigate(req.url)
        return result

    # ── CDP: 点击 ──
    @router.post("/cdp/click")
    async def cdp_click(req: CDPCclickRequest):
        """点击元素"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        result = await cdp_client.click(req.selector)
        return result

    # ── CDP: 输入 ──
    @router.post("/cdp/type")
    async def cdp_type(req: CDPTypeRequest):
        """输入文字"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        result = await cdp_client.type_text(req.selector, req.text)
        return result

    # ── CDP: 按键 ──
    @router.post("/cdp/press")
    async def cdp_press(req: CDPPressKeyRequest):
        """按键"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        result = await cdp_client.press_key(req.key)
        return result

    # ── CDP: 截图 ──
    @router.get("/cdp/screenshot")
    async def cdp_screenshot():
        """截图"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        screenshot = await cdp_client.screenshot()
        if screenshot:
            return {"image": screenshot, "format": "png"}
        return {"error": "截图失败"}

    # ── CDP: 获取内容 ──
    @router.get("/cdp/content")
    async def cdp_content():
        """获取页面内容"""
        if not cdp_client.ws:
            if not await cdp_client.connect():
                raise HTTPException(500, "未连接到 Chrome CDP")
        content = await cdp_client.get_content()
        return {"content": content}

    # ── CDP: 获取标签页列表 ──
    @router.get("/cdp/tabs")
    async def cdp_tabs():
        """获取所有标签页"""
        targets = await cdp_client.get_targets()
        return {"tabs": targets}

    # ── 代理智能体对话（SSE流式） ──
    @router.post("/agent-chat")
    async def agent_chat(req: AgentChatRequest, request: Request):
        """将对话代理到 QwenPaw 智能体"""
        auth_header = request.headers.get("Authorization", "")
        base_url = str(request.base_url).rstrip("/")

        if not req.agent_id:
            raise HTTPException(400, "未选择智能体")

        payload = {
            "input": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": req.message}
                    ],
                }
            ],
            "request_context": {
                "root_agent_id": "chuan-chuan-plugin"
            },
        }
        if req.session_id:
            payload["session_id"] = req.session_id

        headers = {
            "X-Agent-Id": req.agent_id,
            "Content-Type": "application/json",
        }
        if auth_header:
            headers["Authorization"] = auth_header

        async def sse_generator():
            try:
                async with httpx.AsyncClient(timeout=120.0) as client:
                    async with client.stream(
                        "POST",
                        f"{base_url}/api/agent/process",
                        json=payload,
                        headers=headers,
                    ) as resp:
                        if resp.status_code != 200:
                            error_text = await resp.aread()
                            yield f"data: {json.dumps({'error': f'智能体返回错误: {resp.status_code} {error_text.decode()[:200]}'})}\n\n"
                            return

                        buffer = ""
                        async for chunk in resp.aiter_bytes():
                            if not chunk:
                                continue
                            text = chunk.decode("utf-8", errors="replace")
                            buffer += text

                            while "\n" in buffer:
                                line, buffer = buffer.split("\n", 1)
                                if line.startswith("data: "):
                                    yield f"{line}\n\n"

                            if "\n\n" in buffer:
                                parts = buffer.split("\n\n", 1)
                                if parts[0].strip():
                                    yield f"{parts[0]}\n\n"
                                buffer = parts[1] if len(parts) > 1 else ""

                        if buffer.strip():
                            yield f"{buffer}\n\n"

            except Exception as e:
                logger.error(f"智能体对话代理失败: {e}")
                yield f"data: {json.dumps({'error': f'代理失败: {str(e)}'})}\n\n"

        return StreamingResponse(
            sse_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    return router


# ═══════════════════════════════════════════════════════
# 插件入口
# ═══════════════════════════════════════════════════════

class ChuanChuanPlugin:
    """串串插件 v3.0 — CDP 方案"""

    def register(self, api: Any) -> None:
        """注册到 QwenPaw 宿主。"""
        # HTTP 路由
        router = create_router()
        api.register_http_router(router, prefix="/chuan-chuan", tags=["chuan-chuan"])

        # 前端静态文件
        if FRONTEND_DIST.exists():
            try:
                api.register_http_router(
                    _create_static_router(),
                    prefix="/chuan-chuan",
                    tags=["chuan-chuan-static"],
                )
            except Exception as e:
                logger.warning(f"前端静态文件注册失败: {e}")

        # 启动时自动启动 Chrome
        asyncio.create_task(self._auto_start_chrome())

        logger.info("串串插件 v3.0 已注册 ✓ (CDP 方案)")

    async def _auto_start_chrome(self):
        """自动启动 Chrome"""
        await asyncio.sleep(2)  # 等待插件完全加载
        if not is_chrome_running():
            logger.info("自动启动 Chrome CDP...")
            result = await start_chrome()
            logger.info(f"Chrome 启动结果: {result}")


def _create_static_router() -> APIRouter:
    """创建前端静态文件路由。"""
    router = APIRouter()
    router.mount(
        "/assets",
        StaticFiles(directory=str(FRONTEND_DIST / "assets"), check_dir=False),
        name="chuan-chuan-assets",
    )
    return router


# ── 模块级 plugin 实例 ──
plugin = ChuanChuanPlugin()
