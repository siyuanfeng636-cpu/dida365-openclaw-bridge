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
import subprocess
import sys
import tempfile
import time
import warnings
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL 1.1.1+")

try:
    import requests
except Exception:
    requests = None

MCP_ENDPOINT = "https://mcp.dida365.com"
AUTH_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-auth.json"
SESSION_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-session.json"
OPENCLAW_CONFIG_FILE = Path.home() / ".openclaw" / "openclaw.json"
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
    cached = str(auth_state.get("tokens", {}).get("access_token", "")).strip()
    if cached:
        return cached
    config = load_json(OPENCLAW_CONFIG_FILE)
    entries = config.get("skills", {}).get("entries", {})
    for key in ("dida365-openclaw-bridge", "dida365"):
        token = str(entries.get(key, {}).get("env", {}).get("DIDA365_ACCESS_TOKEN", "")).strip()
        if token:
            return token
    return ""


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
        try:
            if requests is None:
                raise RuntimeError("requests unavailable")
            response = requests.post(
                self.endpoint,
                json=payload,
                headers=self.headers(),
                timeout=60,
                stream=True,
            )
            return self.handle_response(
                response.status_code,
                dict(response.headers),
                response.content,
            )
        except Exception as exc:
            status, headers, body = self.post_json_with_curl(payload)
            if status != 0:
                return status, headers, body
            return 0, {}, {"error": "request_failed", "message": str(exc)}

    def post_json_with_curl(self, payload: dict[str, Any]) -> tuple[int, dict[str, str], Any]:
        with tempfile.NamedTemporaryFile() as body_file:
            cmd = [
                "curl",
                "-sS",
                "-D",
                "-",
                "-o",
                body_file.name,
                "-X",
                "POST",
                "--max-time",
                "60",
            ]
            for key, value in self.headers().items():
                cmd.extend(["-H", f"{key}: {value}"])
            cmd.extend(["--data", json.dumps(payload), self.endpoint])
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            except Exception as exc:
                return 0, {}, {"error": "curl_failed", "message": str(exc)}

            header_text = proc.stdout
            body_text = Path(body_file.name).read_text(encoding="utf-8")
            status, headers = self.parse_curl_headers(header_text)
            if proc.returncode != 0 and status == 0:
                return 0, {}, {"error": "curl_failed", "message": proc.stderr.strip()}
            content = body_text.encode("utf-8")
            return self.handle_response(status, headers, content)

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

    @staticmethod
    def parse_curl_headers(header_text: str) -> tuple[int, dict[str, str]]:
        blocks = [block for block in header_text.split("\r\n\r\n") if block.strip()]
        status = 0
        headers_map: dict[str, str] = {}
        for block in blocks:
            lines = [line for line in block.splitlines() if line.strip()]
            if not lines or not lines[0].startswith("HTTP/"):
                continue
            try:
                status = int(lines[0].split()[1])
            except Exception:
                status = 0
            headers_map = {}
            for line in lines[1:]:
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                headers_map[key.strip()] = value.strip()
        return status, headers_map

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
