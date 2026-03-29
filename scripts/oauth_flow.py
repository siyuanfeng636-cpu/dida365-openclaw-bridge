#!/usr/bin/env python3
"""
滴答清单 MCP OAuth 辅助脚本。

默认流程：
1. 发现受保护资源和授权服务器元数据
2. 动态客户端注册，获取 client_id
3. 生成带 PKCE 的授权链接
4. 用授权码或回调 URL 换取 token
5. 刷新 token
6. 同步本地缓存，并尽量回写 OpenClaw 配置
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import subprocess
import tempfile
import time
import urllib.parse
import warnings
from pathlib import Path
from typing import Any

warnings.filterwarnings("ignore", message="urllib3 v2 only supports OpenSSL 1.1.1+")

try:
    import requests
except Exception:
    requests = None

MCP_ENDPOINT = "https://mcp.dida365.com"
STATE_FILE = Path.home() / ".openclaw" / "dida365-openclaw-bridge-auth.json"
OPENCLAW_CONFIG_FILE = Path.home() / ".openclaw" / "openclaw.json"
DEFAULT_SCOPE = "tasks:read tasks:write"
DEFAULT_REDIRECT_URI = "http://127.0.0.1:8789/callback"
SKILL_ENTRY_NAME = "dida365-openclaw-bridge"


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


def parse_json_or_text(text: str) -> Any:
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return text


def json_request(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    json_body: dict[str, Any] | None = None,
    form_body: dict[str, Any] | None = None,
    timeout: int = 30,
) -> tuple[int, dict[str, str], Any]:
    req_headers = dict(headers or {})
    try:
        if requests is None:
            raise RuntimeError("requests unavailable")
        response = requests.request(
            method=method,
            url=url,
            headers=req_headers,
            json=json_body,
            data=form_body,
            timeout=timeout,
        )
        return response.status_code, dict(response.headers), parse_json_or_text(response.text)
    except Exception as exc:
        status, headers_map, body = curl_json_request(
            url,
            method=method,
            headers=req_headers,
            json_body=json_body,
            form_body=form_body,
            timeout=timeout,
        )
        if status != 0:
            return status, headers_map, body
        return 0, {}, {"error": "request_failed", "message": str(exc), "url": url}


def curl_json_request(
    url: str,
    *,
    method: str,
    headers: dict[str, str],
    json_body: dict[str, Any] | None,
    form_body: dict[str, Any] | None,
    timeout: int,
) -> tuple[int, dict[str, str], Any]:
    with tempfile.NamedTemporaryFile() as body_file:
        cmd = [
            "curl",
            "-sS",
            "-D",
            "-",
            "-o",
            body_file.name,
            "-X",
            method,
            "--max-time",
            str(timeout),
        ]
        for key, value in headers.items():
            cmd.extend(["-H", f"{key}: {value}"])
        if json_body is not None:
            cmd.extend(["-H", "Content-Type: application/json", "--data", json.dumps(json_body)])
        elif form_body is not None:
            cmd.extend(
                [
                    "-H",
                    "Content-Type: application/x-www-form-urlencoded",
                    "--data",
                    urllib.parse.urlencode(form_body),
                ]
            )
        cmd.append(url)

        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        except Exception as exc:
            return 0, {}, {"error": "curl_failed", "message": str(exc), "url": url}

        header_text = proc.stdout
        body_text = Path(body_file.name).read_text(encoding="utf-8")
        status, header_map = parse_curl_headers(header_text)
        if proc.returncode != 0 and status == 0:
            return 0, {}, {"error": "curl_failed", "message": proc.stderr.strip(), "url": url}
        return status, header_map, parse_json_or_text(body_text)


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


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def pkce_pair() -> tuple[str, str]:
    verifier = b64url(secrets.token_bytes(32))
    challenge = b64url(hashlib.sha256(verifier.encode("utf-8")).digest())
    return verifier, challenge


def env_or_state(name: str, state: dict[str, Any], default: str = "") -> str:
    value = os.environ.get(name)
    if value:
        return value
    config = state.get("config", {})
    if isinstance(config, dict):
        cached = config.get(name)
        if cached:
            return str(cached)
    return default


def current_redirect_uri(state: dict[str, Any]) -> str:
    return env_or_state("DIDA365_REDIRECT_URI", state, DEFAULT_REDIRECT_URI)


def current_scope(state: dict[str, Any]) -> str:
    return env_or_state("DIDA365_SCOPES", state, DEFAULT_SCOPE)


def current_client_id(state: dict[str, Any]) -> str:
    manual = env_or_state("DIDA365_CLIENT_ID", state)
    if manual:
        return manual
    client_info = state.get("client_info", {})
    if isinstance(client_info, dict):
        client_id = client_info.get("client_id")
        if client_id:
            return str(client_id)
    return ""


def require_discovery(state: dict[str, Any]) -> dict[str, Any]:
    discovery_data = state.get("discovery")
    if isinstance(discovery_data, dict):
        return discovery_data
    return discover()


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
    state.setdefault("config", {})
    state["config"]["DIDA365_REDIRECT_URI"] = current_redirect_uri(state)
    state["config"]["DIDA365_SCOPES"] = current_scope(state)
    state["updated_at"] = int(time.time())
    save_state(state)
    return result


def register_client() -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    if not isinstance(auth_server, dict):
        return {"ok": False, "error": "invalid_authorization_server_metadata"}

    manual_client_id = env_or_state("DIDA365_CLIENT_ID", state)
    if manual_client_id:
        result = {
            "ok": True,
            "client_id": manual_client_id,
            "source": "manual",
            "redirect_uri": current_redirect_uri(state),
        }
        state.setdefault("config", {})
        state["config"]["DIDA365_CLIENT_ID"] = manual_client_id
        state["config"]["DIDA365_REDIRECT_URI"] = current_redirect_uri(state)
        save_state(state)
        return result

    cached_client = state.get("client_info")
    redirect_uri = current_redirect_uri(state)
    if isinstance(cached_client, dict) and cached_client.get("client_id"):
        redirect_uris = cached_client.get("redirect_uris") or []
        if not redirect_uris or redirect_uri in redirect_uris:
            return {
                "ok": True,
                "client_id": cached_client.get("client_id"),
                "source": "cached",
                "client_info": cached_client,
            }

    registration_endpoint = auth_server.get("registration_endpoint")
    if not registration_endpoint:
        return {
            "ok": False,
            "error": "missing_registration_endpoint",
            "message": "授权服务器元数据未声明 registration_endpoint。",
        }

    body = {
        "client_name": "OpenClaw Dida365 Bridge",
        "redirect_uris": [redirect_uri],
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
    }
    status, _, response_body = json_request(
        registration_endpoint,
        method="POST",
        json_body=body,
        timeout=30,
    )
    if status not in (200, 201) or not isinstance(response_body, dict):
        return {
            "ok": False,
            "error": "registration_failed",
            "status": status,
            "body": response_body,
        }

    state["client_info"] = response_body
    state.setdefault("config", {})
    state["config"]["DIDA365_REDIRECT_URI"] = redirect_uri
    state["config"]["DIDA365_SCOPES"] = current_scope(state)
    save_state(state)
    return {
        "ok": True,
        "client_id": response_body.get("client_id"),
        "source": "dynamic_registration",
        "client_info": response_body,
    }


def build_auth_url() -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    if not isinstance(auth_server, dict):
        return {"ok": False, "error": "invalid_authorization_server_metadata"}

    registration_result = register_client()
    if not registration_result.get("ok"):
        return registration_result

    state = load_state()
    client_id = current_client_id(state)
    redirect_uri = current_redirect_uri(state)
    scope = current_scope(state)
    authorization_endpoint = auth_server.get("authorization_endpoint")
    if not client_id or not authorization_endpoint:
        return {
            "ok": False,
            "error": "missing_client_or_authorize_endpoint",
        }

    verifier, challenge = pkce_pair()
    oauth_state = secrets.token_urlsafe(24)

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

    state.setdefault("config", {})
    state["config"]["DIDA365_CLIENT_ID"] = client_id
    state["config"]["DIDA365_REDIRECT_URI"] = redirect_uri
    state["config"]["DIDA365_SCOPES"] = scope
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
        "client_id_source": registration_result.get("source"),
    }


def parse_callback_url(url: str) -> dict[str, str]:
    parsed = urllib.parse.urlparse(url)
    params = urllib.parse.parse_qs(parsed.query)
    return {key: values[0] for key, values in params.items() if values}


def sync_openclaw_config(state: dict[str, Any]) -> None:
    config: dict[str, Any] = {}
    if OPENCLAW_CONFIG_FILE.exists():
        try:
            config = json.loads(OPENCLAW_CONFIG_FILE.read_text(encoding="utf-8"))
        except Exception:
            config = {}

    config.setdefault("skills", {})
    config["skills"].setdefault("entries", {})

    tokens = state.get("tokens", {}) if isinstance(state.get("tokens"), dict) else {}
    client_id = current_client_id(state)
    expires_at = state.get("token_expires_at")

    config["skills"]["entries"][SKILL_ENTRY_NAME] = {
        "env": {
            "DIDA365_ACCESS_TOKEN": tokens.get("access_token", ""),
            "DIDA365_REFRESH_TOKEN": tokens.get("refresh_token", ""),
            "DIDA365_CLIENT_ID": client_id,
            "DIDA365_REDIRECT_URI": current_redirect_uri(state),
            "DIDA365_TOKEN_EXPIRES_AT": str(expires_at or ""),
        }
    }

    OPENCLAW_CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    OPENCLAW_CONFIG_FILE.write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )


def exchange_code(*, code: str | None, callback_url: str | None) -> dict[str, Any]:
    state = load_state()
    discovery_data = require_discovery(state)
    auth_server = discovery_data.get("authorization_server") or {}
    if not isinstance(auth_server, dict):
        return {"ok": False, "error": "invalid_authorization_server_metadata"}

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
        return {
            "ok": False,
            "error": "missing_code",
            "message": "请提供 --code 或 --callback-url。",
        }

    token_endpoint = auth_server.get("token_endpoint")
    if not token_endpoint:
        return {"ok": False, "error": "missing_token_endpoint"}

    client_id = current_client_id(state)
    redirect_uri = current_redirect_uri(state)
    code_verifier = state.get("oauth", {}).get("code_verifier", "")
    if not client_id:
        return {
            "ok": False,
            "error": "missing_client_id",
            "message": "没有找到已注册的 client_id，请先运行 auth-url。",
        }

    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
    }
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
    sync_openclaw_config(state)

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
        return {"ok": False, "error": "missing_token_endpoint"}

    client_id = current_client_id(state)
    form = {
        "grant_type": "refresh_token",
        "refresh_token": refresh_value,
        "client_id": client_id,
    }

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
    sync_openclaw_config(state)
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
        "has_registered_client": bool(current_client_id(state)),
        "client_id_source": (
            "manual"
            if env_or_state("DIDA365_CLIENT_ID", state)
            else ("dynamic_registration" if state.get("client_info") else "missing")
        ),
        "redirect_uri": current_redirect_uri(state),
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
    sub.add_parser("register-client")
    sub.add_parser("auth-url")
    sub.add_parser("auth")

    exchange_parser = sub.add_parser("exchange")
    exchange_parser.add_argument("--code")
    exchange_parser.add_argument("--callback-url")

    sub.add_parser("refresh")
    sub.add_parser("status")

    args = parser.parse_args()

    if args.command == "discover":
        result = discover()
    elif args.command == "register-client":
        result = register_client()
    elif args.command in {"auth-url", "auth"}:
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
