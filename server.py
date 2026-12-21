#!/usr/bin/env python3
"""Moodle Grading MCP server / Moodle 採点 MCP サーバ（汎用）。

Exposes Moodle Web Services REST as MCP tools. Holds no grading "brain" (the LLM client decides
grades); it only does I/O — fetching submissions and writing grades. Writes enforce safe rules
server-side:
  - workflowstate=readyforreview (graded but UNRELEASED). **Never set to released.**
  - No student notification (Moodle does not notify for draft state).
  - Appends an AI-assistance disclosure footer if missing (override via MOODLE_AI_FOOTER_FILE).
  - Writes only to allowlisted course IDs (MOODLE_WRITE_COURSE_ALLOWLIST). Empty = no write target.

リモート/公開向け:
  - transport: MCP_TRANSPORT=stdio(default) | streamable-http | sse （mcp.run）。
  - 認証: MCP_BEARER_TOKENS（カンマ区切り）で Bearer 検証を有効化（HTTP公開時は必須）。
  - 監査ログ: save_grade_draft を JSONL で MOODLE_AUDIT_LOG（既定 mcp/audit.log）へ追記。
  - ログ: stdout は JSON-RPC のため汚さない。サーバログは stderr、クライアントへは MCP logging 通知。

.env (place next to this file, or export):
  MOODLE_URL="https://moodle.example.com"
  MOODLE_TOKEN="<token of a user with grading permission>"
  MOODLE_ALLOW_WRITE=0                       # 1 to enable writes
  MOODLE_WRITE_COURSE_ALLOWLIST=            # comma-separated course IDs allowed to write (empty=none)
  MOODLE_AI_FOOTER_FILE=                    # optional: path to a custom disclosure footer (HTML)
  MOODLE_MAX_FILE_MB=150                    # 提出ファイル1件の取得上限(MB)
  MOODLE_MAX_TEXT_CHARS=800000              # 抽出テキストの上限(文字)
  MOODLE_MAX_IMAGES=20                      # 1回に返す画像の上限(枚)
  MOODLE_IMAGE_MAX_PX=1568                  # 画像の長辺上限(px)。超えたら縮小

依存: mcp, httpx, python-dotenv, python-docx, python-pptx, openpyxl, pypdf, pillow
起動（stdio）: python server.py / 起動（HTTP）: MCP_TRANSPORT=streamable-http ... python server.py
"""
from __future__ import annotations

import json
import logging
import os
import re
import sys
import time
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP, Context, Image

_HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, _HERE)  # oauth_provider / extract 等を同ディレクトリから import 可能に
import extract  # noqa: E402  (sys.path 調整後に読む必要がある)
# .env の読み込み順:
# 1. ~/.waca/.env … 人ごとの既定値（ほかの MCP と共有）。既存の環境変数は上書きしない。
# 2. ../.env      … 旧配置（server.py の一つ上）との互換。既存の環境変数は上書きしない。
# 3. ./.env       … このリポジトリの設定。launchd などの親環境に古い値が残っていても、これを優先する。
WACA_ENV_PATH = os.path.expanduser("~/.waca/.env")
LEGACY_ENV_PATH = os.path.abspath(os.path.join(_HERE, "..", ".env"))
LOCAL_ENV_PATH = os.path.join(_HERE, ".env")
load_dotenv(WACA_ENV_PATH, override=False)
load_dotenv(LEGACY_ENV_PATH, override=False)
load_dotenv(LOCAL_ENV_PATH, override=True)

MOODLE_URL = os.environ.get("MOODLE_URL", "").rstrip("/")
MOODLE_TOKEN = os.environ.get("MOODLE_TOKEN", "")
ALLOW_WRITE = os.environ.get("MOODLE_ALLOW_WRITE", "0") == "1"
WRITE_COURSES = {
    c.strip()
    for c in os.environ.get("MOODLE_WRITE_COURSE_ALLOWLIST", "").split(",")
    if c.strip()
}
ENDPOINT = f"{MOODLE_URL}/webservice/rest/server.php"
AUDIT_PATH = os.environ.get("MOODLE_AUDIT_LOG", os.path.join(_HERE, "audit.log"))
DOTENV_PATHS = [p for p in (WACA_ENV_PATH, LEGACY_ENV_PATH, LOCAL_ENV_PATH) if os.path.exists(p)]

# 提出ファイルの取得・抽出の上限。修了レポートの pptx は数十MBになるため既定は大きめ。
MAX_FILE_MB = int(os.environ.get("MOODLE_MAX_FILE_MB", "150"))
MAX_TEXT_CHARS = int(os.environ.get("MOODLE_MAX_TEXT_CHARS", "800000"))
MAX_IMAGES = int(os.environ.get("MOODLE_MAX_IMAGES", "20"))
IMAGE_MAX_PX = int(os.environ.get("MOODLE_IMAGE_MAX_PX", "1568"))
DOWNLOAD_TIMEOUT = float(os.environ.get("MOODLE_DOWNLOAD_TIMEOUT", "120"))

# AI開示フッター。MOODLE_AI_FOOTER_FILE（HTMLファイル）で全文を差し替え可能。
# 検出マークは MOODLE_AI_FOOTER_MARK で上書き可（フッター文面に必ず含める語にすること）。
_FOOTER_MARK = os.environ.get("MOODLE_AI_FOOTER_MARK", "AI-assisted grading")


def _load_footer() -> str:
    p = os.environ.get("MOODLE_AI_FOOTER_FILE")
    if p and os.path.exists(p):
        return open(p, encoding="utf-8").read()
    return (
        "<hr><p>──────────<br>"
        "<strong>[AI-assisted grading disclosure / AI支援採点に関する開示]</strong><br>"
        "This grade and feedback were drafted with the help of generative AI. "
        "The final grade/feedback is confirmed and released by the grader after review. "
        "本評点・講評は生成AIの支援で作成された採点ドラフトで、採点者の確認・承認後に公開されます。<br>"
        "AI-assisted grading / pending review</p>"
    )


_FALLBACK_FOOTER = _load_footer()

# ---------- logging（stdout は JSON-RPC のため使わない。stderr へ） ----------
logging.basicConfig(
    level=os.environ.get("MOODLE_LOG_LEVEL", "INFO").upper(),
    stream=sys.stderr,
    format="%(asctime)s moodle-grading %(levelname)s %(message)s",
)
log = logging.getLogger("moodle-grading")
# httpx の INFO ログはリクエストURLを丸ごと出す。添付のダウンロードURLには
# token とファイル名（氏名を含むことがある）が載るため、WARNING まで抑制する。
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)


# ---------- 認証（Bearer / TokenVerifier / OAuth）----------
_OAUTH_PROVIDER = None  # OAuth モード時に SimpleOAuthProvider を保持（/login custom route が参照）


def _auth_kwargs() -> dict:
    """MCP_BEARER_TOKENS が設定されていれば FastMCP に渡す token_verifier/auth を構築する。
    静的トークン検証（OAuth 認可サーバ不要の Resource Server）。claude.ai の一般公開コネクタには
    別途 OAuth 2.1 認可サーバが要る（README 参照）。"""
    # OAuth 2.1 認可サーバー（claude.ai カスタムコネクタ用）: MCP_OAUTH=1 で有効化
    if os.environ.get("MCP_OAUTH", "").strip() == "1":
        from oauth_provider import SimpleOAuthProvider
        from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
        global _OAUTH_PROVIDER
        store = os.environ.get("MOODLE_OAUTH_STORE", os.path.join(_HERE, ".oauth_store.json"))
        issuer = os.environ.get("MCP_ISSUER_URL", "").strip()
        if not issuer:
            raise RuntimeError("MCP_OAUTH=1 のときは MCP_ISSUER_URL（公開する https の URL）を設定してください")
        # MCP 仕様: protected resource は /mcp を含む正規 URI であるべき（Desktop は厳密に検証）
        resource = os.environ.get("MCP_RESOURCE_SERVER_URL") or issuer.rstrip("/") + "/mcp"
        password = os.environ.get("MCP_OAUTH_PASSWORD") or None
        _OAUTH_PROVIDER = SimpleOAuthProvider(store, password=password, issuer=issuer)
        return {
            "auth_server_provider": _OAUTH_PROVIDER,
            "auth": AuthSettings(
                issuer_url=issuer, resource_server_url=resource,
                client_registration_options=ClientRegistrationOptions(
                    enabled=True, valid_scopes=["mcp"], default_scopes=["mcp"]),
                required_scopes=["mcp"],
            ),
        }
    # 静的 Bearer（Claude Code/Desktop 用）
    raw = os.environ.get("MCP_BEARER_TOKENS", "").strip()
    if not raw:
        return {}
    from mcp.server.auth.provider import TokenVerifier, AccessToken
    from mcp.server.auth.settings import AuthSettings

    tokens = {t.strip() for t in raw.split(",") if t.strip()}
    scopes = ["mcp"]

    class _StaticVerifier(TokenVerifier):
        async def verify_token(self, token: str):
            if token in tokens:
                return AccessToken(token=token, client_id="static", scopes=scopes, expires_at=None)
            return None

    issuer = os.environ.get("MCP_ISSUER_URL", "http://localhost:8000")
    resource = os.environ.get("MCP_RESOURCE_SERVER_URL", issuer)
    return {
        "token_verifier": _StaticVerifier(),
        "auth": AuthSettings(issuer_url=issuer, resource_server_url=resource, required_scopes=scopes),
    }


def _server_kwargs() -> dict:
    kw: dict = {}
    host = os.environ.get("MCP_HOST")
    port = os.environ.get("MCP_PORT")
    if host:
        kw["host"] = host
    if port:
        kw["port"] = int(port)
    # リバースプロキシ/トンネル経由(別Host)向け DNS-rebinding 保護設定。
    #   MCP_ALLOWED_HOSTS="*" → 無効化(Bearer/OAuth で守る), "h1,h2" → 許可ホスト限定(本番推奨)
    ah = os.environ.get("MCP_ALLOWED_HOSTS", "").strip()
    if ah:
        from mcp.server.transport_security import TransportSecuritySettings
        if ah == "*":
            kw["transport_security"] = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        else:
            hosts = [h.strip() for h in ah.split(",") if h.strip()]
            kw["transport_security"] = TransportSecuritySettings(
                allowed_hosts=hosts, allowed_origins=[f"https://{h}" for h in hosts])
    kw.update(_auth_kwargs())
    return kw


mcp = FastMCP("moodle-grading", **_server_kwargs())


# ---------- OAuth ログイン画面（MCP_OAUTH_PASSWORD 設定時のみ有効） ----------
@mcp.custom_route("/login", methods=["GET", "POST"])
async def _login_route(request):
    """authorize から誘導されるパスワード確認画面（即承認を解消）。"""
    from starlette.responses import HTMLResponse, RedirectResponse
    p = _OAUTH_PROVIDER
    if p is None or not p.login_required():
        return HTMLResponse("login not required", status_code=404)
    if request.method == "GET":
        req = request.query_params.get("req", "")
        if not p.login_request_valid(req):
            return HTMLResponse("無効または期限切れのリクエストです。", status_code=400)
        return HTMLResponse(p.login_form_html(req))
    form = await request.form()
    req = (form.get("req") or "").strip()
    pw = form.get("password") or ""
    redirect = p.complete_login(req, pw)
    if redirect:
        return RedirectResponse(redirect, status_code=302)
    if p.login_request_valid(req):
        return HTMLResponse(p.login_form_html(req, error="パスワードが違います。"), status_code=401)
    return HTMLResponse("無効または期限切れのリクエストです。", status_code=400)


# ---------- 監査ログ / クライアントログ ----------
def _token_tail() -> str:
    return ("…" + MOODLE_TOKEN[-4:]) if len(MOODLE_TOKEN) >= 4 else "(unset)"


def _caller() -> str:
    """認証主体（HTTP/Bearer/OAuth クライアントの識別）。stdio/無認証時は 'local'。
    コネクタ化(フェーズ2)で『誰が採点したか』を監査に残すための識別子。OAuth subject がそのまま入る。"""
    try:
        from mcp.server.auth.middleware.auth_context import get_access_token
        tok = get_access_token()
        if tok:
            return tok.subject or tok.client_id or "authed"
    except Exception:
        pass
    return "local"


def _audit(event: str, **fields) -> None:
    """成績書き込み等の監査記録を JSONL で追記（トークンは末尾4桁のみ・認証主体つき）。"""
    rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "event": event,
           "caller": _caller(), "token": _token_tail(), **fields}
    line = json.dumps(rec, ensure_ascii=False)
    log.info("AUDIT %s", line)
    try:
        with open(AUDIT_PATH, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception as e:
        log.error("audit write failed: %s", e)


async def _safe_log(ctx, level, msg):
    """stderr ロガー＋（可能なら）クライアントへ MCP logging 通知。失敗してもツールを止めない。"""
    log.log(getattr(logging, level.upper(), logging.INFO), msg)
    if ctx is None:
        return
    try:
        await getattr(ctx, level)(msg)
    except Exception:
        pass


def _strip_html(s: str, limit: int = 600) -> str:
    """HTML タグを除去し空白を畳んで返す（コース概要・ラベル本文の要約表示用・読み取り）。"""
    if not s:
        return ""
    text = re.sub(r"<[^>]+>", " ", s)
    text = text.replace("&nbsp;", " ").replace("&amp;", "&")
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit] + "…"


def _call(fn: str, params: dict[str, Any]) -> Any:
    """REST 呼び出し。Moodle はエラーも HTTP 200 で返すため例外フィールドを検査する。"""
    if not MOODLE_URL or not MOODLE_TOKEN:
        raise RuntimeError(".env の MOODLE_URL / MOODLE_TOKEN が未設定です（TOKEN-setup.md 参照）")
    data = {
        "wstoken": MOODLE_TOKEN,
        "wsfunction": fn,
        "moodlewsrestformat": "json",
        **{k: str(v) for k, v in params.items()},
    }
    r = httpx.post(ENDPOINT, data=data, timeout=60.0)
    r.raise_for_status()
    j = r.json()
    if isinstance(j, dict) and j.get("exception"):
        raise RuntimeError(f"Moodle error [{j.get('errorcode')}]: {j.get('message')}")
    return j


@mcp.tool()
async def verify(ctx: Context = None) -> dict:
    """接続確認。サイト名・利用者の番号(userid)・利用可能関数数・書込設定を返す。

    氏名・ログイン名・メールは返さない（AI に利用者の個人情報を渡さないため）。
    どの利用者のトークンかは userid で確かめる。"""
    if os.environ.get("MOODLE_VERIFY_DEBUG", "0") == "1":
        env_allow_write = os.environ.get("MOODLE_ALLOW_WRITE")
        env_write_courses = os.environ.get("MOODLE_WRITE_COURSE_ALLOWLIST")
        debug = (
            "verify debug: "
            f"pid={os.getpid()} file={__file__} cwd={os.getcwd()} dotenvs={DOTENV_PATHS} "
            f"env_allow_write={env_allow_write!r} env_write_courses={env_write_courses!r} "
            f"ALLOW_WRITE={ALLOW_WRITE!r} WRITE_COURSES={sorted(WRITE_COURSES)!r}"
        )
        await _safe_log(ctx, "warning", debug)
    si = _call("core_webservice_get_site_info", {})
    await _safe_log(ctx, "info", f"verify ok: site={si.get('sitename')} write={ALLOW_WRITE}")
    return {
        "site": si.get("sitename"),
        "userid": si.get("userid"),
        "functions": len(si.get("functions", [])),
        "allow_write": ALLOW_WRITE,
        "write_courses": sorted(WRITE_COURSES),
        "env_files_loaded": DOTENV_PATHS,
    }


@mcp.tool()
async def check_write_policy(course_id: int, ctx: Context = None) -> dict:
    """書き込みガードの状態を事前確認する。Moodle には書き込まない。"""
    allowed = ALLOW_WRITE and str(course_id) in WRITE_COURSES
    reason = "ok"
    if not ALLOW_WRITE:
        reason = "write_disabled"
    elif str(course_id) not in WRITE_COURSES:
        reason = "course_not_allowed"
    await _safe_log(ctx, "info", f"check_write_policy course={course_id} allowed={allowed} reason={reason}")
    return {
        "course_id": course_id,
        "allow_write": ALLOW_WRITE,
        "write_courses": sorted(WRITE_COURSES),
        "allowed": allowed,
        "reason": reason,
    }


@mcp.tool()
async def list_assignments(courseid: int, ctx: Context = None) -> list[dict]:
    """コース内の課題(assign)一覧。返り値: [{id(=assignmentid), cmid, name, duedate, grademax}]。

    注意: 採点/取得で使うのは id（assignment instance id）。cmid（コースモジュールID）とは別物。
    """
    j = _call("mod_assign_get_assignments", {"courseids[0]": courseid})
    out: list[dict] = []
    for c in j.get("courses", []):
        for a in c.get("assignments", []):
            out.append(
                {
                    "id": a["id"],
                    "cmid": a.get("cmid"),
                    "name": a["name"],
                    "duedate": a.get("duedate"),
                    "grademax": a.get("grade"),
                }
            )
    await _safe_log(ctx, "info", f"list_assignments course={courseid} n={len(out)}")
    return out


@mcp.tool()
async def find_courses(field: str = "", value: str = "", name_like: str = "", ctx: Context = None) -> list[dict]:
    """閲覧可能なコースを返す（授業内容収集の起点＝courseid を引く読み取りツール）。

    field/value 省略時は権限内の全コース。field は core_course_get_courses_by_field 準拠
    （id / ids / shortname / idnumber / category）。
    name_like 指定時は fullname/shortname を**空白区切りの全語AND部分一致**で絞り込む
    （全コースが数百件あるときに有用。例: name_like="2024 spring"）。
    返り値: [{id(=courseid), shortname, fullname, categoryname, visible}]
    """
    params: dict[str, Any] = {}
    if field:
        params["field"] = field
        params["value"] = value
    j = _call("core_course_get_courses_by_field", params)
    out = [
        {
            "id": c.get("id"),
            "shortname": c.get("shortname"),
            "fullname": c.get("fullname"),
            "categoryname": c.get("categoryname"),
            "visible": c.get("visible"),
        }
        for c in j.get("courses", [])
    ]
    if name_like:
        terms = name_like.lower().split()
        out = [
            c for c in out
            if all(t in f"{c.get('fullname', '') or ''} {c.get('shortname', '') or ''}".lower() for t in terms)
        ]
    await _safe_log(ctx, "info", f"find_courses field={field or '*'} name_like={name_like or '-'} n={len(out)}")
    return out


@mcp.tool()
async def course_contents(
    courseid: int, include_summaries: bool = True, ctx: Context = None
) -> list[dict]:
    """コースの週次トピック（セクション）と各回の教材モジュールを返す（論文Ⅳ「各回で何をしたか」の一次証拠）。

    core_course_get_contents を要約整形。録画本体やファイルバイナリは取得せず、名称とリンクのみ返す。
    返り値: [{section, name, summary, modules:[{modname, name, url, contents:[{filename, fileurl}]}]}]
      - modname 例: resource(ファイル) / url(リンク) / label(掲示) / page / assign(課題) / quiz(小テスト) / forum 等
    """
    sections = _call("core_course_get_contents", {"courseid": courseid})
    out: list[dict] = []
    for sec in sections:
        mods = []
        for m in sec.get("modules", []):
            files = []
            for c in m.get("contents", []) or []:
                if c.get("type") == "file":
                    files.append({"filename": c.get("filename"), "fileurl": c.get("fileurl")})
            mods.append(
                {
                    "modname": m.get("modname"),
                    "name": m.get("name"),
                    "url": m.get("url"),
                    "contents": files,
                }
            )
        out.append(
            {
                "section": sec.get("section"),
                "name": sec.get("name"),
                "summary": _strip_html(sec.get("summary", "")) if include_summaries else "",
                "modules": mods,
            }
        )
    nmods = sum(len(s["modules"]) for s in out)
    await _safe_log(ctx, "info", f"course_contents course={courseid} sections={len(out)} modules={nmods}")
    return out


@mcp.tool()
async def list_pending(assignid: int, ctx: Context = None) -> list[dict]:
    """採点待ち（提出済み かつ 未採点）の提出を返す。ポーリングの起点。

    「未採点」= まだ評点が付いていない（自分が入れたドラフトも評点ありとして除外＝二重採点防止）。
    返り値: [{userid, timemodified, submissionid}]
    """
    subs = _call(
        "mod_assign_get_submissions",
        {"assignmentids[0]": assignid, "status": "submitted"},
    ).get("assignments", [])
    submitted: list[dict] = []
    for a in subs:
        for s in a.get("submissions", []):
            if s.get("status") == "submitted":
                submitted.append(
                    {
                        "userid": s["userid"],
                        "timemodified": s.get("timemodified"),
                        "submissionid": s.get("id"),
                    }
                )
    grades = _call("mod_assign_get_grades", {"assignmentids[0]": assignid}).get(
        "assignments", []
    )
    graded_users = {
        g["userid"] for a in grades for g in a.get("grades", []) if g.get("grade") not in (None, "", "-1.00000")
    }
    pending = [s for s in submitted if s["userid"] not in graded_users]
    await _safe_log(ctx, "info", f"list_pending assign={assignid} pending={len(pending)}")
    return pending


@mcp.tool()
async def get_submission(assignid: int, userid: int, ctx: Context = None) -> dict:
    """指定ユーザの提出内容を返す。返り値: {onlinetext, files:[name], status, gradingstatus}。

    files は添付ファイル名の一覧のみ（**中身は含まない**）。添付の本文は read_submission_file、
    図・画像は read_submission_images で取得する。ほとんどの課題は成果物が添付側にあるため、
    onlinetext だけで採点しないこと（配点・ルーブリックは運用側の採点プロンプトで定義する）。
    """
    st = _call(
        "mod_assign_get_submission_status", {"assignid": assignid, "userid": userid}
    )
    last = st.get("lastattempt", {}) or {}
    submission = last.get("submission", {}) or last.get("teamsubmission", {}) or {}
    onlinetext = ""
    files: list[str] = []
    for p in submission.get("plugins", []):
        if p.get("type") == "onlinetext":
            for ef in p.get("editorfields", []):
                onlinetext += ef.get("text", "") or ""
        if p.get("type") == "file":
            for fa in p.get("fileareas", []):
                for f in fa.get("files", []):
                    files.append(f.get("filename", ""))
    await _safe_log(ctx, "info", f"get_submission assign={assignid} user={userid} files={len(files)}")
    return {
        "status": submission.get("status"),
        "gradingstatus": last.get("gradingstatus"),
        "onlinetext": onlinetext,
        "files": files,
    }


def _submission_parts(assignid: int, userid: int) -> dict:
    """提出の生データを整形して返す（onlinetext と添付ファイルのメタデータ）。

    添付は filename だけでなく fileurl / mimetype / filesize も保持する。fileurl が無いと
    本文を取りに行けない。読み取り専用のヘルパで、Moodle への書き込みは一切しない。
    """
    st = _call(
        "mod_assign_get_submission_status", {"assignid": assignid, "userid": userid}
    )
    last = st.get("lastattempt", {}) or {}
    submission = last.get("submission", {}) or last.get("teamsubmission", {}) or {}
    onlinetext = ""
    files: list[dict] = []
    for p in submission.get("plugins", []):
        if p.get("type") == "onlinetext":
            for ef in p.get("editorfields", []):
                onlinetext += ef.get("text", "") or ""
        if p.get("type") == "file":
            for fa in p.get("fileareas", []):
                for f in fa.get("files", []):
                    files.append(
                        {
                            "filename": f.get("filename", ""),
                            "fileurl": f.get("fileurl", ""),
                            "mimetype": f.get("mimetype", ""),
                            "filesize": f.get("filesize", 0) or 0,
                        }
                    )
    return {
        "status": submission.get("status"),
        "gradingstatus": last.get("gradingstatus"),
        "onlinetext": onlinetext,
        "files": files,
    }


def _pick_files(files: list[dict], filename: str) -> list[dict]:
    if not filename:
        return files
    hit = [f for f in files if f["filename"] == filename]
    if not hit:
        names = ", ".join(f["filename"] for f in files) or "(添付なし)"
        raise RuntimeError(f"'{filename}' は提出物にありません。添付: {names}")
    return hit


def _download(f: dict) -> bytes:
    """添付ファイルの実体を取得する。URL にトークンを付けるため、URL は絶対にログへ出さない。"""
    url = f.get("fileurl") or ""
    if not url:
        raise RuntimeError(f"{f.get('filename')}: fileurl がありません")
    size = int(f.get("filesize") or 0)
    if size and size > MAX_FILE_MB * 1024 * 1024:
        raise RuntimeError(
            f"{f['filename']}: {size / 1048576:.1f}MB は上限 {MAX_FILE_MB}MB を超えます"
            "（MOODLE_MAX_FILE_MB で変更可）"
        )
    sep = "&" if "?" in url else "?"
    r = httpx.get(
        f"{url}{sep}token={MOODLE_TOKEN}", timeout=DOWNLOAD_TIMEOUT, follow_redirects=True
    )
    r.raise_for_status()
    body = r.content
    # Moodle は認証失敗も HTTP 200 + JSON で返すことがある
    if body[:1] == b"{" and b"exception" in body[:400]:
        raise RuntimeError(
            f"{f['filename']}: ダウンロードに失敗しました（トークン権限を確認してください）"
        )
    if len(body) > MAX_FILE_MB * 1024 * 1024:
        raise RuntimeError(f"{f['filename']}: 取得サイズが上限 {MAX_FILE_MB}MB を超えました")
    return body


@mcp.tool()
async def read_submission_file(
    assignid: int, userid: int, filename: str = "", max_chars: int = 0,
    ctx: Context = None,
) -> dict:
    """[読み取り専用] 添付ファイルの本文をテキストで返す（docx / pptx / xlsx / pdf / テキスト）。

    filename 省略時は添付すべてを処理する。max_chars 省略時は MOODLE_MAX_TEXT_CHARS。
    返り値: {files:[{filename, kind, chars, truncated, note, text}]}

    1ファイルの失敗で全体を止めない（note にエラーを入れて続行する）。
    text が空で note が「画像として貼り付けられている可能性」を示す場合は
    read_submission_images を使うこと。
    """
    parts = _submission_parts(assignid, userid)
    targets = _pick_files(parts["files"], filename)
    limit = max_chars if max_chars > 0 else MAX_TEXT_CHARS
    out: list[dict] = []
    for f in targets:
        try:
            data = _download(f)
        except Exception as e:
            out.append({"filename": f["filename"], "kind": "unknown", "text": "",
                        "chars": 0, "truncated": False, "note": str(e)})
            continue
        res = extract.extract_text(data, f["filename"], f.get("mimetype", ""), limit)
        res["filename"] = f["filename"]
        out.append(res)
    await _safe_log(
        ctx, "info",
        f"read_submission_file assign={assignid} user={userid} files={len(out)} "
        f"chars={sum(r['chars'] for r in out)}",
    )
    return {"files": out}


@mcp.tool()
async def read_submission_images(
    assignid: int, userid: int, filename: str = "", limit: int = 0,
    ctx: Context = None,
) -> list:
    """[読み取り専用] 添付に含まれる画像を画像として返す（モデルが見て書き起こすため）。

    pptx はスライド番号つき（slide3_img1 など）、pdf はページ番号つきで返すので、
    「どのページの図か」を採点コメントに書ける。docx / xlsx / 画像ファイルにも対応。

    テキスト抽出では取れない情報（スクリーンショット、ワイヤーフレーム、グラフ、
    手書き図、画像化された表）を読むために使う。**呼び出し側は、返ってきた画像を見て
    文字を書き起こし、図の内容を説明すること。** サーバ側では OCR しない。

    filename 省略時は添付すべてが対象。limit 省略時は MOODLE_MAX_IMAGES。
    長辺 MOODLE_IMAGE_MAX_PX を超える画像は縮小する（既定 1568px）。
    """
    parts = _submission_parts(assignid, userid)
    targets = _pick_files(parts["files"], filename)
    cap = limit if limit > 0 else MAX_IMAGES
    blocks: list = []
    notes: list[str] = []
    remaining = cap
    for f in targets:
        if remaining <= 0:
            notes.append(f"{f['filename']}: 上限{cap}枚に達したため未処理")
            continue
        try:
            data = _download(f)
        except Exception as e:
            notes.append(f"{f['filename']}: {e}")
            continue
        images, note = extract.extract_images(
            data, f["filename"], f.get("mimetype", ""), remaining, IMAGE_MAX_PX
        )
        if note:
            notes.append(f"{f['filename']}: {note}")
        for img in images:
            blocks.append(f"[{f['filename']} / {img['name']}]")
            blocks.append(Image(data=img["data"], format=img["format"]))
            remaining -= 1
    header = f"画像 {len(blocks) // 2} 枚。文字を書き起こし、図の内容を説明してください。"
    if notes:
        header += " 注記: " + " / ".join(notes)
    await _safe_log(
        ctx, "info",
        f"read_submission_images assign={assignid} user={userid} images={len(blocks) // 2}",
    )
    return [header, *blocks]


def _existing_grade(assignid: int, userid: int) -> tuple[float | None, bool]:
    """既存の評点と公開状態を返す。 (評点 or None, released か) 。

    評点が未設定のとき Moodle は -1 を返すため None に正規化する。
    採点状態は mod_assign_get_submission_status の gradingstatus で判定する。
    """
    existing = None
    try:
        got = _call("mod_assign_get_grades", {"assignmentids[0]": assignid})
        for a in got.get("assignments", []):
            for g in a.get("grades", []):
                if int(g.get("userid", -1)) == userid:
                    raw = g.get("grade")
                    if raw not in (None, "", "-1.00000", -1, "-1"):
                        existing = float(raw)
    except Exception as e:  # 確認できないときは「ある」とみなさず、呼び出し側で判断する
        log.warning("existing grade lookup failed assign=%s user=%s: %s", assignid, userid, e)
    released = False
    try:
        st = _call("mod_assign_get_submission_status", {"assignid": assignid, "userid": userid})
        released = (st.get("lastattempt", {}) or {}).get("gradingstatus") == "released"
    except Exception as e:
        log.warning("grading status lookup failed assign=%s user=%s: %s", assignid, userid, e)
    return existing, released


@mcp.tool()
async def grading_definitions(cmid: int, ctx: Context = None) -> dict:
    """[読み取り専用] 評定ガイド／ルーブリックの採点項目を返す。

    save_grade_draft に criteria を渡すには、ここで得た criterionid が必要。
    返り値: {method, name, criteria:[{criterionid, shortname, description, maxscore}]}

    ※ ウェブサービスに core_grading_get_definitions が許可されていないと
       アクセスコントロール例外になる。その場合は外部サービスに同関数を追加すること。
    """
    got = _call(
        "core_grading_get_definitions",
        {"cmids[0]": cmid, "areaname": "submissions", "activeonly": 1},
    )
    out = {"cmid": cmid, "method": None, "name": None, "criteria": []}
    for area in got.get("areas", []):
        for d in area.get("definitions", []):
            out["method"] = d.get("method")
            out["name"] = d.get("name")
            guide = d.get("guide") or {}
            for c in guide.get("guide_criteria", []):
                out["criteria"].append({
                    "criterionid": c.get("id"),
                    "shortname": c.get("shortname"),
                    "description": _strip_html(c.get("description") or "", 300),
                    "maxscore": c.get("maxscore"),
                })
            rubric = d.get("rubric") or {}
            for c in rubric.get("rubric_criteria", []):
                out["criteria"].append({
                    "criterionid": c.get("id"),
                    "shortname": _strip_html(c.get("description") or "", 120),
                    "description": "",
                    "levels": [{"levelid": lv.get("id"), "score": lv.get("score"),
                                "definition": _strip_html(lv.get("definition") or "", 200)}
                               for lv in c.get("levels", [])],
                })
    await _safe_log(ctx, "info", f"grading_definitions cmid={cmid} method={out['method']} criteria={len(out['criteria'])}")
    return out


def _guide_params(criteria: list[dict]) -> dict:
    """評定ガイドの採点を mod_assign_save_grade の平坦なパラメータへ変換する。"""
    params: dict[str, object] = {}
    for i, c in enumerate(criteria):
        cid = c.get("criterionid")
        if cid is None:
            raise RuntimeError(f"criteria[{i}] に criterionid がありません（grading_definitions で取得してください）")
        if "score" not in c:
            raise RuntimeError(f"criteria[{i}] に score がありません")
        base = f"advancedgradingdata[guide][criteria][{i}]"
        params[f"{base}[criterionid]"] = cid
        params[f"{base}[fillings][0][criterionid]"] = cid
        params[f"{base}[fillings][0][levelid]"] = 0
        params[f"{base}[fillings][0][score]"] = c["score"]
        params[f"{base}[fillings][0][remark]"] = c.get("remark", "") or ""
        params[f"{base}[fillings][0][remarkformat]"] = 1
    return params


@mcp.tool()
async def save_grade_draft(
    assignid: int, userid: int, course_id: int, grade: float, feedback_html: str,
    criteria: list[dict] | None = None,
    overwrite: bool = False,
    change_id: str = "", rubric_id: str = "",
    ctx: Context = None,
) -> dict:
    """採点を【ドラフト】で保存する（唯一の書き込みツール）。

    安全規則（強制・上書き不可）:
      - workflowstate=readyforreview（採点完了＝未公開）。released には決してしない。
      - 学生通知なし（ドラフト状態のため Moodle は通知しない）。
      - AI開示フッターが無ければ付与。
      - course_id が許可コース(allowlist)に無ければ拒否。MOODLE_ALLOW_WRITE=1 必須。
      - **公開済み（released）の評点には書き込まない**。overwrite でも解除できない。
      - **既に評点が入っている場合は拒否する**。意図的に上書きするときだけ
        overwrite=True を明示する（監査ログに overwrite=True として残る）。

    criteria（評定ガイドの項目別採点・任意）:
      [{"criterionid": 12, "score": 8, "remark": "この項目の講評"}, ...]
      criterionid は grading_definitions(cmid) で取得する。渡すと Moodle 側が
      項目の合計から評点を算出するため、引数 grade は参考値として扱われる。
      渡さない場合はこれまでどおり評点＋講評コメントのみを保存する。
    change_id / rubric_id（任意）は監査ログに残す。
    すべての試行・成否は監査ログ(JSONL)に記録される。
    """
    ids = {"change_id": change_id, "rubric_id": rubric_id}
    if not ALLOW_WRITE:
        _audit("grade_denied", reason="write_disabled", course=course_id, assign=assignid, userid=userid, **ids)
        await _safe_log(ctx, "warning", f"save_grade_draft denied (write disabled) user={userid}")
        raise RuntimeError("write disabled: .env で MOODLE_ALLOW_WRITE=1 にしてください")
    if str(course_id) not in WRITE_COURSES:
        _audit("grade_denied", reason="course_not_allowed", course=course_id, assign=assignid, userid=userid, **ids)
        await _safe_log(ctx, "warning", f"save_grade_draft denied (course {course_id} not allowed) user={userid}")
        raise RuntimeError(
            f"course {course_id} は書込許可リスト {sorted(WRITE_COURSES)} に含まれません（本番保護）"
        )
    # ---- 上書き防止ガード ----------------------------------------------
    # 既存の評点・公開状態を確認してから書く。Moodle の mod_assign_save_grade は
    # 既存の評点と講評を黙って置き換えるため、ここで止めないと採点済みが消える。
    existing, released = _existing_grade(assignid, userid)
    if released:
        _audit("grade_overwrite_blocked", reason="already_released", course=course_id,
               assign=assignid, userid=userid, grade=grade, existing=existing, **ids)
        await _safe_log(ctx, "warning", f"save_grade_draft denied (released) user={userid}")
        raise RuntimeError(
            f"user {userid} の評点は公開済み（released）です。"
            f"現在の評点={existing}。公開済みの評点は変更しません（overwrite でも解除できません）。"
            "変更が必要な場合は Moodle の画面で行ってください。"
        )
    if existing is not None and not overwrite:
        _audit("grade_overwrite_blocked", reason="already_graded", course=course_id,
               assign=assignid, userid=userid, grade=grade, existing=existing, **ids)
        await _safe_log(ctx, "warning", f"save_grade_draft denied (already graded) user={userid}")
        raise RuntimeError(
            f"user {userid} には既に評点 {existing} が入っています（二重採点・上書きの防止）。"
            "意図して上書きする場合だけ overwrite=True を指定してください。"
        )

    fb = feedback_html or ""
    footer_added = False
    if _FOOTER_MARK not in fb:
        fb += _FALLBACK_FOOTER
        footer_added = True
    _audit("grade_attempt", course=course_id, assign=assignid, userid=userid, grade=grade,
           overwrite=overwrite, existing=existing, criteria=len(criteria or []), **ids)
    payload = {
        "assignmentid": assignid,
        "userid": userid,
        "grade": grade,
        "attemptnumber": -1,
        "addattempt": 0,
        "workflowstate": "readyforreview",  # ★未公開ドラフト。releasedにしない
        "applytoall": 1,
        "plugindata[assignfeedbackcomments_editor][text]": fb,
        "plugindata[assignfeedbackcomments_editor][format]": 1,
    }
    if criteria:
        payload.update(_guide_params(criteria))
    _call("mod_assign_save_grade", payload)
    _audit("grade_saved", course=course_id, assign=assignid, userid=userid, grade=grade,
           workflowstate="readyforreview", released=False, footer_added=footer_added,
           overwrite=overwrite, previous=existing, criteria=len(criteria or []), **ids)
    await _safe_log(ctx, "info", f"save_grade_draft OK user={userid} grade={grade} (readyforreview, unreleased)")
    return {
        "ok": True,
        "userid": userid,
        "grade": grade,
        "workflowstate": "readyforreview",
        "released": False,
        "footer_added": footer_added,
        "overwrote": existing is not None,
        "previous_grade": existing,
        "criteria_saved": len(criteria or []),
    }


# ---------- サンプリング（クライアントの LLM を server から呼ぶ） ----------
async def _maybe_sample(ctx, prompt: str, payload: str, how: str = ""):
    """サンプリング対応クライアントなら server 内で LLM 実行（ctx.session.create_message）。
    非対応/エラー時は prompt_return（呼び出し側の LLM で実行できる形）にフォールバックする。"""
    if ctx is not None:
        try:
            from mcp.types import SamplingMessage, TextContent
            text = f"{prompt}\n\n## 対象テキスト\n{payload}"
            res = await ctx.session.create_message(
                messages=[SamplingMessage(role="user", content=TextContent(type="text", text=text))],
                max_tokens=4096,
            )
            out = res.content.text if getattr(res.content, "type", "") == "text" else str(res.content)
            log.info("sampled via client model=%s", res.model)
            return {"mode": "sampled", "result": out, "model": res.model}
        except Exception as e:
            log.warning("sampling unavailable -> prompt_return: %s", e)
    return {"mode": "prompt_return", "prompt": prompt, "payload": payload, "how": how}


@mcp.tool()
async def summarize_submission(
    assignid: int, userid: int,
    instruction: str = "提出内容の要点と、評価の観点になりそうな点を日本語で箇条書きにしてください。",
    ctx: Context = None,
) -> dict:
    """[サンプリング] 指定提出の本文を取得し、クライアントの LLM に instruction を実行させて返す（読み取り専用）。

    ⚠ これは採点ツールではない（点数は付けない・Moodle へ書き込まない）。採点ドラフトの保存は
       save_grade_draft を使うこと。サンプリング非対応クライアントでは {mode:"prompt_return"} を返す。
    """
    sub = await get_submission(assignid, userid, ctx)
    text = f"status={sub.get('status')} files={sub.get('files')}\n\n{sub.get('onlinetext', '')}"
    prompt = f"以下は学生の課題提出です。{instruction}"
    res = await _maybe_sample(ctx, prompt, text, how="提出本文に指示を適用")
    res["source"] = {"assignid": assignid, "userid": userid, "files": sub.get("files")}
    return res


def main():
    """MCP_TRANSPORT=stdio(既定) | streamable-http | sse で待受方式を選ぶ。"""
    transport = os.environ.get("MCP_TRANSPORT", "stdio").lower()
    oauth = os.environ.get("MCP_OAUTH", "").strip() == "1"
    authed = oauth or bool(os.environ.get("MCP_BEARER_TOKENS", "").strip())
    log.info("moodle-grading MCP start: transport=%s auth=%s mode=%s allow_write=%s courses=%s",
             transport, authed, "OAuth" if oauth else "Bearer", ALLOW_WRITE, sorted(WRITE_COURSES))
    if transport in ("streamable-http", "http", "streamable_http"):
        if not authed:
            log.warning("HTTP transport without auth — 成績書込APIを無認証公開しないこと（MCP_OAUTH=1 か MCP_BEARER_TOKENS）")
        mcp.run(transport="streamable-http")
    elif transport == "sse":
        mcp.run(transport="sse")
    else:
        mcp.run()


if __name__ == "__main__":
    main()
