# Claude/Codex MCP セットアップ

対象: 上級ウェブ解析士委員会で Moodle 採点ドラフト補助を行う委員。

## 1. 前提

- Moodle 管理者から自分用の Web Service token を受け取る
- 自分の Moodle アカウントに対象コースの必要権限がある
- Python 3.10 以上が使える。macOS標準の `/usr/bin/python3` は 3.9 のことがあるため、その場合は Homebrew、uv、pyenv、または配布されたPythonを使う
- GitHub private repository の閲覧権限がある

## 2. インストール

```bash
git clone <PRIVATE_REPOSITORY_URL> moodle-grading-mcp
cd moodle-grading-mcp
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cp .env.example .env
```

`pip install` で `mcp` が見つからない場合は、Pythonのバージョンが古い可能性があります。

```bash
python3 --version
```

`Python 3.10` 未満なら、Python 3.10以上でvenvを作り直してください。

`.env` に自分の Moodle URL と token を入れます。`.env` は絶対に共有・添付・コミットしません。

最初は必ず読み取り専用にします。

```shell
MOODLE_ALLOW_WRITE=0
MOODLE_WRITE_COURSE_ALLOWLIST=
```

## 3. Claude Desktop / Claude Code 登録

`.mcp.json.example` を参考に、自分の MCP 設定へ絶対パスで登録します。

```json
{
  "mcpServers": {
    "moodle-grading": {
      "command": "/Users/yourname/path/to/moodle-grading-mcp/.venv/bin/python",
      "args": [
        "/Users/yourname/path/to/moodle-grading-mcp/server.py"
      ]
    }
  }
}
```

登録後、Claude を再起動して `verify` を実行します。

## 4. 初回確認

読み取り専用のまま、次を確認します。

1. `verify`
2. `find_courses`
3. `course_contents`
4. `list_assignments`
5. `list_pending`
6. `get_submission`
7. `check_write_policy`

`check_write_policy` が `allowed: false` で返る状態が初期設定として正しいです。

## 5. 書き込みを許可する場合

委員会または責任者の承認後に、対象コースだけ許可します。

```shell
MOODLE_ALLOW_WRITE=1
MOODLE_WRITE_COURSE_ALLOWLIST=123
```

本番コースを書き込み対象に入れる場合は、台帳上の承認 ID または change_id を先に作ります。

採点保存時は `save_grade_draft` に `change_id` と `rubric_id` を渡します。Moodle には `readyforreview` の未公開ドラフトとして保存されます。公開は人間が Moodle 画面で確認してから行います。

## 6. 作業完了条件

- Moodle で保存結果を確認する
- Drive 運用変更台帳 `01_変更ログ` に追記する
- 監査ログに `change_id` が残っていることを確認する
- Learning Loop に要約ログを残す

## 7. 禁止

- Moodle token をチャット、Docs、Sheets、GitHub に貼らない
- 受講者名簿や成績全件を AI に渡さない
- AI に合否・認定の最終判断をさせない
- `released` への公開操作を MCP に実装しない
