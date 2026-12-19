#!/usr/bin/env bash
# moodle-grading MCP を Streamable HTTP で起動するラッパ（launchd／手動の両用）。
# 既定は OAuth 2.1 認可サーバー（claude.ai のカスタムコネクタ用）。MCP_OAUTH=0 で静的 Bearer に戻せる。
# 公開する URL（MCP_ISSUER_URL など）は .env に書く。コードと既定値に団体固有の値は入れない。
# 秘密の値は同じフォルダの .bearer_token・.oauth_password（どちらも gitignore）から読む。
# 公開 HTTPS は別途トンネル（cloudflared など）で MCP_ISSUER_URL → 127.0.0.1:$MCP_PORT に転送する。
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
export MCP_TRANSPORT=streamable-http
export MCP_OAUTH="${MCP_OAUTH:-1}"
export MOODLE_OAUTH_STORE="${MOODLE_OAUTH_STORE:-$HERE/.oauth_store.json}"
if [ -f "$HERE/.oauth_password" ]; then export MCP_OAUTH_PASSWORD="$(cat "$HERE/.oauth_password")"; fi
if [ -f "$HERE/.bearer_token" ]; then export MCP_BEARER_TOKENS="$(cat "$HERE/.bearer_token")"; fi
export MCP_HOST="${MCP_HOST:-127.0.0.1}"
export MCP_PORT="${MCP_PORT:-8766}"
export MCP_ALLOWED_HOSTS="${MCP_ALLOWED_HOSTS:-*}"
exec "$HERE/.venv/bin/python" "$HERE/server.py"
