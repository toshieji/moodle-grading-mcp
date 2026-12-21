#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小 OAuth 2.1 認可サーバ provider（claude.ai カスタムコネクタ用）。

mcp SDK の OAuthAuthorizationServerProvider を実装。DCR + PKCE + authorize + token。
ストレージは JSON ファイル（既定 .oauth_store.json, gitignore）で launchd 再起動後も
クライアント/トークンを保持する。

認証（authorize）:
  - password=None（環境変数未設定）→ **即承認**（ログイン画面なし・後方互換/開発用）。
  - password 設定時 → /login のパスワード確認を必須化（claude.ai 接続時にブラウザで入力）。
    これにより「URL と DCR/PKCE を完遂できる者なら誰でも接続」を解消し、パスワードを
    知る者（＝所有者）だけが接続できる。サーバ所有者の Google Drive / Moodle を守るため、
    公開運用では必ずパスワードを設定すること。
"""
import html
import json
import os
import secrets
import time

from mcp.server.auth.provider import (
    OAuthAuthorizationServerProvider,
    AuthorizationParams,
    AuthorizationCode,
    AccessToken,
    RefreshToken,
)
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

try:
    from mcp.server.auth.provider import construct_redirect_uri
except Exception:  # フォールバック（SDK にヘルパが無い場合）
    from urllib.parse import urlencode

    def construct_redirect_uri(redirect_uri: str, **params) -> str:
        q = urlencode({k: v for k, v in params.items() if v is not None})
        sep = "&" if "?" in redirect_uri else "?"
        return f"{redirect_uri}{sep}{q}"


class SimpleOAuthProvider(OAuthAuthorizationServerProvider):
    """単一テナント向けの最小 OAuth 認可サーバ（ファイル永続 + 任意パスワード認証）。"""

    def __init__(self, store_path: str, password: str | None = None, issuer: str | None = None):
        self.store_path = store_path
        self.password = (password or "").strip() or None
        self.issuer = (issuer or "").rstrip("/")
        self.clients: dict = {}
        self.access: dict = {}
        self.refresh: dict = {}
        self.codes: dict = {}     # 短命・メモリのみ
        self.pending: dict = {}   # login 待ち authorize（req_id -> (client_id, params)）
        self._load()

    # ---------- storage ----------
    def _load(self):
        if os.path.exists(self.store_path):
            try:
                d = json.load(open(self.store_path, encoding="utf-8"))
                self.clients = d.get("clients", {})
                self.access = d.get("access", {})
                self.refresh = d.get("refresh", {})
            except Exception:
                pass

    def _save(self):
        tmp = self.store_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"clients": self.clients, "access": self.access, "refresh": self.refresh}, f)
        os.replace(tmp, self.store_path)
        try:
            os.chmod(self.store_path, 0o600)
        except Exception:
            pass

    # ---------- Dynamic Client Registration ----------
    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        self.clients[client_info.client_id] = client_info.model_dump(mode="json")
        self._save()

    async def get_client(self, client_id: str):
        c = self.clients.get(client_id)
        return OAuthClientInformationFull(**c) if c else None

    # ---------- authorize ----------
    def _make_code_redirect(self, client_id: str, params: AuthorizationParams) -> str:
        """認可コードを発行し、redirect_uri へ戻す URL を組み立てる。"""
        code = "ac_" + secrets.token_urlsafe(32)
        self.codes[code] = AuthorizationCode(
            code=code,
            scopes=params.scopes or ["mcp"],
            expires_at=time.time() + 600,
            client_id=client_id,
            code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri,
            redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
            resource=params.resource,
        )
        return construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state)

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        # パスワード未設定なら即承認（後方互換/開発用）
        if not self.password:
            return self._make_code_redirect(client.client_id, params)
        # パスワード設定時は /login へ誘導（認証後に complete_login がコードを発行）
        req = secrets.token_urlsafe(24)
        self.pending[req] = (client.client_id, params)
        return f"{self.issuer}/login?req={req}"

    # ---------- /login（custom route から呼ぶ） ----------
    def login_required(self) -> bool:
        return self.password is not None

    def login_request_valid(self, req: str) -> bool:
        return req in self.pending

    def complete_login(self, req: str, password: str) -> str | None:
        """パスワードを検証し、OK なら認可コード付き redirect URL を返す。NG/不正 req は None。"""
        if req not in self.pending:
            return None
        if not password or not secrets.compare_digest(password, self.password or ""):
            return None
        client_id, params = self.pending.pop(req)
        return self._make_code_redirect(client_id, params)

    def login_form_html(self, req: str, error: str = "") -> str:
        req_safe = html.escape(req, quote=True)
        err = f'<p class="err">{html.escape(error)}</p>' if error else ""
        return f"""<!doctype html><html lang="ja"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>接続の認証</title>
<style>
 body{{font-family:system-ui,-apple-system,sans-serif;max-width:380px;margin:72px auto;padding:0 16px;color:#202124}}
 .card{{border:1px solid #dadce0;border-radius:12px;padding:24px}}
 h1{{font-size:18px;margin:0 0 8px}}
 p{{font-size:14px;color:#5f6368;margin:6px 0 14px}}
 input{{width:100%;padding:11px;margin:6px 0 14px;box-sizing:border-box;border:1px solid #dadce0;border-radius:8px;font-size:15px}}
 button{{width:100%;padding:11px;background:#1a73e8;color:#fff;border:0;border-radius:8px;font-size:15px;cursor:pointer}}
 .err{{color:#d93025;font-size:13px;margin:0 0 10px}}
</style></head>
<body><div class="card">
 <h1>接続の認証</h1>
 <p>このコネクタに接続するにはパスワードが必要です。</p>
 {err}
 <form method="post" action="/login">
  <input type="hidden" name="req" value="{req_safe}">
  <input type="password" name="password" placeholder="パスワード" autofocus required>
  <button type="submit">接続を許可</button>
 </form>
</div></body></html>"""

    async def load_authorization_code(self, client, authorization_code: str):
        ac = self.codes.get(authorization_code)
        if not ac:
            return None
        if ac.expires_at < time.time():
            self.codes.pop(authorization_code, None)
            return None
        return ac

    async def exchange_authorization_code(self, client, authorization_code) -> OAuthToken:
        self.codes.pop(authorization_code.code, None)
        access = "at_" + secrets.token_urlsafe(32)
        refresh = "rt_" + secrets.token_urlsafe(32)
        scopes = list(authorization_code.scopes)
        self.access[access] = AccessToken(
            token=access, client_id=client.client_id, scopes=scopes,
            expires_at=int(time.time() + 3600), resource=authorization_code.resource,
        ).model_dump(mode="json")
        self.refresh[refresh] = RefreshToken(
            token=refresh, client_id=client.client_id, scopes=scopes, expires_at=None,
        ).model_dump(mode="json")
        self._save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=3600,
                          refresh_token=refresh, scope=" ".join(scopes))

    async def load_access_token(self, token: str):
        t = self.access.get(token)
        if not t:
            return None
        at = AccessToken(**t)
        if at.expires_at and at.expires_at < time.time():
            self.access.pop(token, None)
            self._save()
            return None
        return at

    async def load_refresh_token(self, client, refresh_token: str):
        t = self.refresh.get(refresh_token)
        return RefreshToken(**t) if t else None

    async def exchange_refresh_token(self, client, refresh_token, scopes) -> OAuthToken:
        access = "at_" + secrets.token_urlsafe(32)
        sc = list(scopes) if scopes else list(refresh_token.scopes)
        self.access[access] = AccessToken(
            token=access, client_id=client.client_id, scopes=sc,
            expires_at=int(time.time() + 3600),
        ).model_dump(mode="json")
        self._save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=3600, scope=" ".join(sc))

    async def revoke_token(self, token) -> None:
        tok = getattr(token, "token", None) or token
        self.access.pop(tok, None)
        self.refresh.pop(tok, None)
        self._save()
