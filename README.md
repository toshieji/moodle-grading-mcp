# moodle-grading-mcp

An MCP server (stdio) that exposes **Moodle Web Services** as grading I/O tools. The LLM client decides the grades; this server only **fetches submissions and writes grades as unreleased drafts**, enforcing safety rules server-side. Read-only course/content tools are included for syllabus/assignment discovery.

## Safety (enforced server-side)
- Grades are written as `workflowstate=readyforreview` (graded but **UNRELEASED**). This server **never releases**.
- No student notification (draft state).
- An AI-assistance disclosure footer is appended if missing (override via `MOODLE_AI_FOOTER_FILE`).
- Writes go **only to allowlisted course IDs** (`MOODLE_WRITE_COURSE_ALLOWLIST`); empty = no write target. `MOODLE_ALLOW_WRITE=1` is also required.
- Every write attempt/denial/success is appended to an audit log (JSONL).

## Committee setup docs

- `docs/SETUP_CLAUDE.md`: per-member local setup for Claude/Codex
- `docs/MOODLE_ADMIN_SETUP.md`: Moodle Web Service, token, and role setup
- `docs/SECURITY.md`: secrets, audit, and human-review boundary
- `docs/OPERATIONS_LEDGER_RULES.md`: Drive ledger rules and required prompt text
- `CONNECTOR-ROADMAP.md`: future HTTP/OAuth connector plan

## Tools (12)
| Tool | Purpose |
|---|---|
| `verify` | Connection check (site, available functions, allow_write, allowlist) |
| `check_write_policy` | Check write guard state for a course without writing to Moodle |
| `find_courses` | List visible courses (`name_like` AND-substring filter) |
| `course_contents` | Sections & module list of a course |
| `list_assignments` | Assignments in a course (id = assignment instance id) |
| `list_pending` | Submitted-but-ungraded submissions (polling start point) |
| `get_submission` | A user's submission (onlinetext, attachment metadata) |
| `read_submission_file` | Extract text from attachments (docx/pptx/xlsx/pdf/text) |
| `read_submission_images` | Return embedded images so the model can read figures |
| `grading_definitions` | Marking-guide criteria of an assignment (for per-criterion grading) |
| `save_grade_draft` | Write a grade as an **unreleased draft** (the only writer). Refuses released grades; refuses existing grades unless `overwrite=True`; optional per-criterion `criteria` |
| `summarize_submission` | Summarize a submission via client sampling (falls back to returning the prompt) |

## Setup

### 1. Moodle token
In Moodle: enable Web Services, then issue a token for a user with grading permission (Site administration → Server → Web services → Manage tokens). The token needs the functions used here: `core_webservice_get_site_info`, `core_course_get_courses_by_field`, `core_course_get_contents`, `mod_assign_get_assignments`, `mod_assign_get_submissions`, `mod_assign_get_grades`, `mod_assign_get_submission_status`, `mod_assign_save_grade`, `core_grading_get_definitions` (for `grading_definitions` / per-criterion grading).

### 2. `.env`
Place `.env` **next to `server.py`**, or export the variables in your shell. Load order: `~/.waca/.env` (shared defaults) → `../.env` (legacy location) → `./.env` (wins).
```sh
MOODLE_URL="https://moodle.example.com"
MOODLE_TOKEN="<your token>"
MOODLE_ALLOW_WRITE=0                 # 1 to enable writing grades
MOODLE_WRITE_COURSE_ALLOWLIST=       # comma-separated course IDs allowed to write (empty = none)
MOODLE_AI_FOOTER_FILE=               # optional: HTML file to replace the disclosure footer
MOODLE_MAX_FILE_MB=150               # max size per attachment to download
MOODLE_MAX_TEXT_CHARS=800000         # max extracted characters
MOODLE_MAX_IMAGES=20                 # max images returned per call
MOODLE_IMAGE_MAX_PX=1568             # images longer than this are downscaled
```

### 3. venv + deps & run
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py        # stdio
```

### 4. Register in your MCP client (e.g. `.mcp.json`)
```json
{
  "mcpServers": {
    "moodle-grading": {
      "command": "/ABSOLUTE/PATH/TO/.venv/bin/python",
      "args": ["/ABSOLUTE/PATH/TO/server.py"]
    }
  }
}
```

## How grading works
This server has **no grading logic**. You drive it from an LLM with your own grading prompt (see `prompts/example_grade_prompt.md`):
`list_pending` → `get_submission` → *(the LLM drafts a score per your rubric)* → `save_grade_draft` with `change_id` and `rubric_id`. A human then reviews and releases in Moodle.

## Remote / Auth
For HTTP exposure: `MCP_TRANSPORT=streamable-http` + `MCP_BEARER_TOKENS=...` (+ `MCP_HOST`/`MCP_PORT`). For a claude.ai custom connector (OAuth 2.1), run `./run_http.sh` with `MCP_OAUTH=1` (default there), `MCP_ISSUER_URL` (the public https URL, required) and optionally `MCP_RESOURCE_SERVER_URL` / `MCP_ALLOWED_HOSTS` in `.env`. Secrets live next to the script and are gitignored: `.oauth_password` (login password for the authorize page), `.bearer_token`, `.oauth_store.json`. Expose the local port through your own tunnel (e.g. cloudflared). See `CONNECTOR-ROADMAP.md` for the multi-user plan.

## Secrets (never commit)
`.env` and `*.log` (incl. `audit.log`) are git-ignored. Never commit your Moodle token.

## Operations manual
A step-by-step Japanese manual for non-engineer operators (setup, day-to-day use, what the server can and cannot do, safety rules, troubleshooting): [`docs/OPERATIONS-ja.md`](docs/OPERATIONS-ja.md).

## Pre-grading check for WACA 2027 reports (optional)

`report_check.py` is a standalone command a human runs before grading. It compares the numbers in a submitted
workbook against an answer-key JSON and counts characters / filled rows. It does not touch the MCP server,
Moodle or an LLM; only `fetch-key` reads GA4 (Data API, read-only) to build the answer key. See [docs/WAC2027-REPORT-CHECK-ja.md](docs/WAC2027-REPORT-CHECK-ja.md) (Japanese).

## License
MIT License (see `LICENSE`).

---

# moodle-grading-mcp（日本語）

**Moodle Web Services** を採点の入出力ツールとして公開する MCP サーバ（stdio）。採点の判断は LLM クライアントが行い、本サーバは**提出の取得と採点の「未公開ドラフト」書き込み**に徹し、安全規則をサーバ側で強制します。コース構成・課題の読み取りツールも同梱。

## 安全規則（サーバ側で強制）
- 採点は `workflowstate=readyforreview`（採点済みだが**未公開**）で書き込み。本サーバは**絶対に公開（released）にしない**。
- 学生通知なし（ドラフト状態）。
- AI開示フッターが無ければ付与（`MOODLE_AI_FOOTER_FILE` で差し替え可）。
- 書き込みは**許可コースID（`MOODLE_WRITE_COURSE_ALLOWLIST`）のみ**。空＝書込先なし。`MOODLE_ALLOW_WRITE=1` も必須。
- 書き込みの試行/拒否/成功は監査ログ（JSONL）に追記。

## 委員向けセットアップ文書

- `docs/SETUP_CLAUDE.md`: 委員ごとのClaude/Codexローカル設定
- `docs/MOODLE_ADMIN_SETUP.md`: Moodle Web Service、token、ロール設定
- `docs/SECURITY.md`: 秘密情報、監査ログ、人間確認の境界
- `docs/OPERATIONS_LEDGER_RULES.md`: Drive台帳ルールと必須プロンプト
- `CONNECTOR-ROADMAP.md`: 将来のHTTP/OAuthコネクタ化計画

## ツール（12）
| ツール | 用途 |
|---|---|
| `verify` | 接続確認（サイト・利用可能関数・書込設定） |
| `check_write_policy` | Moodleへ書き込まずにコースの書込ガード状態を確認 |
| `find_courses` | 閲覧可能コース一覧（`name_like` 全語AND部分一致フィルタ） |
| `course_contents` | コースのセクション・教材一覧 |
| `list_assignments` | コース内の課題（id=assignment instance id） |
| `list_pending` | 提出済み×未採点（ポーリングの起点） |
| `get_submission` | あるユーザの提出（onlinetext・添付のメタデータ） |
| `read_submission_file` | 添付の本文をテキスト抽出（docx/pptx/xlsx/pdf/テキスト） |
| `read_submission_images` | 添付に含まれる画像を画像として返す（図の読み取り用） |
| `grading_definitions` | 課題の評定ガイドの項目（項目別採点に使う） |
| `save_grade_draft` | 採点を**未公開ドラフト**で書き込み（唯一の書き込みツール）。公開済みには書かない。評点が入っていれば `overwrite=True` のときだけ上書き。`criteria` で項目別採点 |
| `summarize_submission` | 提出の要約（クライアントのサンプリングを使い、非対応ならプロンプトを返す） |

## セットアップ

### 1. Moodle トークン
Moodle で Web Services を有効化し、採点権限を持つユーザのトークンを発行（サイト管理 → サーバー → Web サービス → トークンの管理）。上記ツールが使う WS 関数を許可してください。

### 2. `.env`
`.env` は **`server.py` と同じフォルダ**に置きます。シェルで `export` しても構いません。読み込み順は `~/.waca/.env`（人ごとの既定値）→ `../.env`（旧配置）→ `./.env`（最優先）です。
```sh
MOODLE_URL="https://moodle.example.com"
MOODLE_TOKEN="<トークン>"
MOODLE_ALLOW_WRITE=0                 # 採点書込を有効化するなら 1
MOODLE_WRITE_COURSE_ALLOWLIST=       # 書込を許すコースID（カンマ区切り・空=なし）
MOODLE_AI_FOOTER_FILE=               # 任意: 開示フッターを差し替えるHTMLファイル
MOODLE_MAX_FILE_MB=150               # 添付1件の取得上限(MB)
MOODLE_MAX_TEXT_CHARS=800000         # 抽出テキストの上限(文字)
MOODLE_MAX_IMAGES=20                 # 1回に返す画像の上限(枚)
MOODLE_IMAGE_MAX_PX=1568             # 画像の長辺上限(px)
```

### 3. venv + 依存 & 起動
```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python server.py        # stdio
```

### 4. MCP クライアントに登録（例: `.mcp.json`）
`/ABSOLUTE/PATH/TO/` を自分のパスに置換して登録し、クライアントを再起動。

## 採点の流れ
本サーバは**採点ロジックを持ちません**。LLM に自分の採点プロンプト（`prompts/example_grade_prompt.md` 参照）を渡して駆動します：
`list_pending` → `get_submission` →（LLM がルーブリックで採点案を作成）→ `change_id` と `rubric_id` 付きで `save_grade_draft`。その後、人が Moodle で確認・公開します。

## リモート / 認証
HTTP 公開: `MCP_TRANSPORT=streamable-http` + `MCP_BEARER_TOKENS=...`。claude.ai のカスタムコネクタ（OAuth 2.1）として使うときは `./run_http.sh` で起動し、`.env` に `MCP_ISSUER_URL`（公開する https の URL・必須）と、必要なら `MCP_RESOURCE_SERVER_URL`・`MCP_ALLOWED_HOSTS` を書く。秘密の値はスクリプトと同じフォルダの `.oauth_password`（認可画面のログイン用）・`.bearer_token`・`.oauth_store.json` に置く（いずれも gitignore）。ローカルのポートは各自のトンネル（cloudflared など）で公開する。複数人での運用は `CONNECTOR-ROADMAP.md` 参照。

## 秘密情報（コミットしない）
`.env` と `*.log`（`audit.log` 含む）は `.gitignore` 済み。トークンは絶対にコミットしないこと。

## 運用マニュアル
エンジニア以外の運用担当者向けの手順書（導入・日常の使い方・できること/できないこと・安全規則・トラブルシューティング）: [`docs/OPERATIONS-ja.md`](docs/OPERATIONS-ja.md)

## 2027 ウェブ解析士 事前課題の機械チェック（任意）

`report_check.py` は採点の前に人が実行する独立コマンド。提出ブックの数値を正解データ(JSON)と照合し、
文字数と記入件数を数える。MCP サーバ・Moodle・AI には接続しない。
正解データを作る `fetch-key` だけが GA4（Data API・読み取り専用）に接続する。
手順は [docs/WAC2027-REPORT-CHECK-ja.md](docs/WAC2027-REPORT-CHECK-ja.md)。

## ライセンス
MIT License（`LICENSE` 参照）。
