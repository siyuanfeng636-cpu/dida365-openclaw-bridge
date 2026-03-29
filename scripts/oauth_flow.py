#!/usr/bin/env python3
"""
滴答清单 MCP OAuth 辅助脚本。

用途：
1. 发现 OAuth 元数据
2. 生成授权链接（含 PKCE）
3. 用授权码或回调 URL 换取 token
4. 刷新 token
5. 输出当前本地缓存状态
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

MCP_ENDPOINT = "https://mcp.dida365.com"
STATE_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-auth.json"
DEFAULT_SCOPE = "tasks:read tasks:write"


def load_state() -> dict[str, Any]:
    if not STATE_FILE.exists():
        return {}
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_state(data: dict[str, Any]) -> None:
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(
        json.dumps(data, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def json_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    form_body: dict[str, Any] | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, str], Any]:
    payload = None
    req_headers = dict(headers or {})
    if json_body is not None:
        payload = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")
    elif form_body is not None:
        payload = urllib.parse.urlencode(form_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")

    req = urllib.request.Request(url, data=payload, headers=req_headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
            parsed = parse_json_or_text(body)
            return resp.status, dict(resp.headers.items()), parsed
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8")
        parsed = parse_json_or_text(body)
        return exc.code, dict(exc.headers.items()), parsed


def parse_json_or_text(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def pkce_pair() -> tuple[str, str]:
    verifier = b64url(secrets.token_bytes(32))
    challenge = b64url(hashlib.sha256(verifier.encode("utf-8")).digest())
    return verifier, challenge


def discover() -> dict[str, Any]:
    prm_url = f"{MCP_ENDPOINT}/.well-known/oauth-protected-resource"
    prm_status, _, prm_body = json_request(prm_url)

    result: dict[str, Any] = {
        "mcp_endpoint": MCP_ENDPOINT,
        "protected_resource_url": prm_url,
        "protected_resource_status": prm_status,
        "protected_resource": prm_body,
    }

    auth_servers = []
    if isinstance(prm_body, dict):
        auth_servers = prm_body.get("authorization_servers") or []

    auth_base = auth_servers[0] if auth_servers else "https://dida365.com"
    auth_url = f"{auth_base.rstrip('/')}/.well-known/oauth-authorization-server"
    auth_status, _, auth_body = json_request(auth_url)
    result["authorization_server_url"] = auth_url
    result["authorization_server_status"] = auth_status
    result["authorization_server"] = auth_body

    state = load_state()
    state["discovery"] = result
    state["updated_at"] = int(time.time())
    save_state(state)
    return result


def env_or_state(name: str, state: dict[str, Any], default: str = "") -> str:
    value = os.environ.get(name)
    if value:
        return value
    return str(state.get("config", {}).get(name, default) or default)


def require_discovery(state: dict[str, Any]) -> dict[str, Any]:
    discovery_data = state.get("discovery")
    if isinstance(discovery_data, dict):
        return discovery_data
    return discover()


def build_auth_url() -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    if not isinstance(auth_server, dict):
        raise SystemExit("无法读取授权服务器元数据，请先运行 discover。")

    client_id = env_or_state("DIDA365_CLIENT_ID", state)
    redirect_uri = env_or_state("DIDA365_REDIRECT_URI", state)
    scope = env_or_state("DIDA365_SCOPES", state, DEFAULT_SCOPE)

    if not client_id:
        raise SystemExit("缺少 DIDA365_CLIENT_ID。")
    if not redirect_uri:
        raise SystemExit("缺少 DIDA365_REDIRECT_URI。")

    verifier, challenge = pkce_pair()
    oauth_state = secrets.token_urlsafe(24)
    authorization_endpoint = auth_server.get("authorization_endpoint")
    if not authorization_endpoint:
        raise SystemExit("授权服务器元数据缺少 authorization_endpoint。")

    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": scope,
        "state": oauth_state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    }
    auth_url = f"{authorization_endpoint}?{urllib.parse.urlencode(params)}"

    state["config"] = {
        "DIDA365_CLIENT_ID": client_id,
        "DIDA365_CLIENT_SECRET": env_or_state("DIDA365_CLIENT_SECRET", state),
        "DIDA365_REDIRECT_URI": redirect_uri,
        "DIDA365_SCOPES": scope,
    }
    state["oauth"] = {
        "state": oauth_state,
        "code_verifier": verifier,
        "created_at": int(time.time()),
        "expires_at": int(time.time()) + 900,
        "authorization_endpoint": authorization_endpoint,
    }
    save_state(state)

    return {
        "ok": True,
        "authorization_url": auth_url,
        "expires_in": 900,
        "redirect_uri": redirect_uri,
        "scope": scope,
    }


def parse_callback_url(url: str) -> dict[str, str]:
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    result = {key: values[0] for key, values in params.items() if values}
    if parsed.fragment:
        result["_fragment"] = parsed.fragment
    return result


def exchange_code(*, code: str | None, callback_url: str | None) -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    if not isinstance(auth_server, dict):
        raise SystemExit("授权服务器元数据不可用。")

    if callback_url:
        callback_params = parse_callback_url(callback_url)
        if callback_params.get("error"):
            return {"ok": False, "stage": "callback", "error": callback_params}
        code = code or callback_params.get("code")
        returned_state = callback_params.get("state")
        expected_state = state.get("oauth", {}).get("state")
        if expected_state and returned_state and expected_state != returned_state:
            return {
                "ok": False,
                "stage": "callback",
                "error": "state_mismatch",
                "expected_state": expected_state,
                "returned_state": returned_state,
            }

    if not code:
        raise SystemExit("缺少授权码。请提供 --code 或 --callback-url。")

    token_endpoint = auth_server.get("token_endpoint")
    if not token_endpoint:
        raise SystemExit("授权服务器元数据缺少 token_endpoint。")

    client_id = env_or_state("DIDA365_CLIENT_ID", state)
    client_secret = env_or_state("DIDA365_CLIENT_SECRET", state)
    redirect_uri = env_or_state("DIDA365_REDIRECT_URI", state)
    code_verifier = state.get("oauth", {}).get("code_verifier", "")

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
    }
    if client_secret:
        form["client_secret"] = client_secret
    if code_verifier:
        form["code_verifier"] = code_verifier

    status, _, body = json_request(
        token_endpoint,
        method="POST",
        form_body=form,
        timeout=30,
    )

    if status != 200 or not isinstance(body, dict):
        return {
            "ok": False,
            "stage": "token",
            "status": status,
            "body": body,
        }

    now = int(time.time())
    state["tokens"] = body
    state["token_updated_at"] = now
    expires_in = int(body.get("expires_in") or 0)
    state["token_expires_at"] = now + expires_in if expires_in else None
    save_state(state)

    return {
        "ok": True,
        "stage": "token",
        "token_type": body.get("token_type"),
        "scope": body.get("scope"),
        "expires_in": body.get("expires_in"),
        "has_refresh_token": bool(body.get("refresh_token")),
    }


def refresh_token() -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    tokens = state.get("tokens") or {}
    refresh_value = tokens.get("refresh_token")
    if not refresh_value:
        return {"ok": False, "error": "missing_refresh_token"}

    token_endpoint = auth_server.get("token_endpoint")
    if not token_endpoint:
        raise SystemExit("授权服务器元数据缺少 token_endpoint。")

    client_id = env_or_state("DIDA365_CLIENT_ID", state)
    client_secret = env_or_state("DIDA365_CLIENT_SECRET", state)
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_value,
        "client_id": client_id,
    }
    if client_secret:
        form["client_secret"] = client_secret

    status, _, body = json_request(
        token_endpoint,
        method="POST",
        form_body=form,
        timeout=30,
    )
    if status != 200 or not isinstance(body, dict):
        return {
            "ok": False,
            "stage": "refresh",
            "status": status,
            "body": body,
        }

    merged = dict(tokens)
    merged.update(body)
    state["tokens"] = merged
    now = int(time.time())
    state["token_updated_at"] = now
    expires_in = int(merged.get("expires_in") or 0)
    state["token_expires_at"] = now + expires_in if expires_in else None
    save_state(state)
    return {
        "ok": True,
        "stage": "refresh",
        "expires_in": merged.get("expires_in"),
        "has_refresh_token": bool(merged.get("refresh_token")),
    }


def status_report() -> dict[str, Any]:
    state = load_state()
    tokens = state.get("tokens") or {}
    expires_at = state.get("token_expires_at")
    now = int(time.time())

    return {
        "ok": True,
        "has_discovery": bool(state.get("discovery")),
        "has_client_id": bool(env_or_state("DIDA365_CLIENT_ID", state)),
        "has_redirect_uri": bool(env_or_state("DIDA365_REDIRECT_URI", state)),
        "has_access_token": bool(tokens.get("access_token")),
        "has_refresh_token": bool(tokens.get("refresh_token")),
        "token_expires_at": expires_at,
        "token_expired": bool(expires_at and expires_at <= now),
        "cache_file": str(STATE_FILE),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("discover")
    sub.add_parser("auth-url")

    exchange_parser = sub.add_parser("exchange")
    exchange_parser.add_argument("--code")
    exchange_parser.add_argument("--callback-url")

    sub.add_parser("refresh")
    sub.add_parser("status")

    args = parser.parse_args()

    if args.command == "discover":
        result = discover()
    elif args.command == "auth-url":
        result = build_auth_url()
    elif args.command == "exchange":
        result = exchange_code(code=args.code, callback_url=args.callback_url)
    elif args.command == "refresh":
        result = refresh_token()
    elif args.command == "status":
        result = status_report()
    else:
        raise SystemExit(f"未知命令: {args.command}")

    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
