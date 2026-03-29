#!/usr/bin/env python3
"""
滴答清单 MCP Streamable HTTP 桥接客户端。

用途：
1. 初始化 MCP 会话
2. 列出 tools
3. 调用任意 tool
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

MCP_ENDPOINT = "https://mcp.dida365.com"
AUTH_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-auth.json"
SESSION_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-session.json"
ACCEPT = "application/json, text/event-stream"
PROTOCOL_VERSION = "2025-03-26"


def load_json(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def bearer_token() -> str:
    direct = os.environ.get("DIDA365_ACCESS_TOKEN", "").strip()
    if direct:
        return direct
    auth_state = load_json(AUTH_FILE)
    return str(auth_state.get("tokens", {}).get("access_token", "")).strip()


class MCPClient:
    def __init__(self, endpoint: str) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.session = load_json(SESSION_FILE)
        self.session_id = str(self.session.get("session_id", "") or "")
        self.request_id = int(self.session.get("request_id", 0) or 0)
        self.token = bearer_token()

    def next_id(self) -> int:
        self.request_id += 1
        return self.request_id

    def save_session(self) -> None:
        save_json(
            SESSION_FILE,
            {
                "session_id": self.session_id or None,
                "request_id": self.request_id,
                "updated_at": int(time.time()),
            },
        )

    def headers(self) -> dict[str, str]:
        headers = {
            "Accept": ACCEPT,
            "Content-Type": "application/json",
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        return headers

    def post_json(self, payload: dict[str, Any]) -> tuple[int, dict[str, str], Any]:
        data = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            self.endpoint,
            data=data,
            headers=self.headers(),
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                return self.handle_response(resp.status, dict(resp.headers.items()), resp.read())
        except urllib.error.HTTPError as exc:
            return self.handle_response(exc.code, dict(exc.headers.items()), exc.read())

    def handle_response(
        self, status: int, headers: dict[str, str], body: bytes
    ) -> tuple[int, dict[str, str], Any]:
        new_session_id = headers.get("Mcp-Session-Id") or headers.get("mcp-session-id")
        if new_session_id:
            self.session_id = new_session_id
            self.save_session()

        raw_text = body.decode("utf-8") if body else ""
        content_type = headers.get("Content-Type", headers.get("content-type", ""))
        if "text/event-stream" in content_type:
            parsed = self.parse_sse(raw_text)
        else:
            parsed = self.parse_json_or_text(raw_text)
        return status, headers, parsed

    @staticmethod
    def parse_json_or_text(text: str) -> Any:
        if not text:
            return None
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return text

    @staticmethod
    def parse_sse(text: str) -> Any:
        events: list[Any] = []
        for line in text.splitlines():
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if not payload:
                continue
            try:
                events.append(json.loads(payload))
            except json.JSONDecodeError:
                events.append(payload)
        if not events:
            return {"error": "empty_sse", "raw": text}
        return events[-1]

    def initialize(self) -> dict[str, Any]:
        status, headers, body = self.post_json(
            {
                "jsonrpc": "2.0",
                "id": self.next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {},
                    "clientInfo": {
                        "name": "dida365-openclaw-bridge",
                        "version": "0.1.0",
                    },
                },
            }
        )
        return {"status": status, "headers": headers, "body": body}

    def notify_initialized(self) -> dict[str, Any]:
        status, headers, body = self.post_json(
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
                "params": {},
            }
        )
        return {"status": status, "headers": headers, "body": body}

    def ensure_initialized(self) -> dict[str, Any]:
        init_result = self.initialize()
        if init_result["status"] != 200:
            return init_result
        self.notify_initialized()
        return init_result

    def list_tools(self) -> dict[str, Any]:
        init_result = self.ensure_initialized()
        if init_result["status"] != 200:
            return {"ok": False, "stage": "initialize", "result": init_result}
        status, headers, body = self.post_json(
            {
                "jsonrpc": "2.0",
                "id": self.next_id(),
                "method": "tools/list",
                "params": {},
            }
        )
        return {"ok": status == 200, "stage": "tools/list", "status": status, "headers": headers, "body": body}

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        init_result = self.ensure_initialized()
        if init_result["status"] != 200:
            return {"ok": False, "stage": "initialize", "result": init_result}
        status, headers, body = self.post_json(
            {
                "jsonrpc": "2.0",
                "id": self.next_id(),
                "method": "tools/call",
                "params": {
                    "name": name,
                    "arguments": arguments,
                },
            }
        )
        return {"ok": status == 200, "stage": "tools/call", "status": status, "headers": headers, "body": body}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    sub.add_parser("tools")

    call = sub.add_parser("call")
    call.add_argument("tool_name")
    call.add_argument("arguments", nargs="?", default="{}")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    client = MCPClient(MCP_ENDPOINT)

    if not client.token:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error": "missing_access_token",
                    "message": "未找到 DIDA365_ACCESS_TOKEN，请先运行 oauth_flow.py 完成授权。",
                    "auth_file": str(AUTH_FILE),
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        sys.exit(1)

    if args.command == "init":
        result = client.ensure_initialized()
    elif args.command == "tools":
        result = client.list_tools()
    elif args.command == "call":
        try:
            parsed_arguments = json.loads(args.arguments)
        except json.JSONDecodeError as exc:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "invalid_json_arguments",
                        "message": str(exc),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            sys.exit(1)
        result = client.call_tool(args.tool_name, parsed_arguments)
    else:
        raise SystemExit(f"未知命令: {args.command}")

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
