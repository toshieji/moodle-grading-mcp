# Moodle 管理者設定

目的: 委員ごとのローカル MCP が Moodle Web Service API を安全に使えるようにする。

## 1. Web Service

Moodle 管理者が次を有効化します。

- Web services
- REST protocol
- `moodle-grading-mcp` 用 External service

External service には必要最小限の関数だけを登録します。

```text
core_webservice_get_site_info
core_course_get_courses_by_field
core_course_get_contents
mod_assign_get_assignments
mod_assign_get_submissions
mod_assign_get_grades
mod_assign_get_submission_status
mod_assign_save_grade
```

可能であれば、読み取り専用 service と採点ドラフト保存 service を分けます。

## 2. Token

token は委員ごとに発行します。共通 token は使いません。

運用上の推奨:

- token 発行日、対象者、対象コース、権限範囲を Drive 台帳へ記録する
- 退任・担当終了時に token を無効化する
- token は本人にだけ安全な経路で渡す
- token を Docs、Sheets、チャット、GitHub に残さない

## 3. Role

委員全員に管理者権限を渡さないでください。

推奨ロール:

- 読み取り委員: コース閲覧、課題閲覧
- 採点担当委員: 対象課題の採点、未公開ドラフト保存
- 公開担当者: 採点結果の公開
- Moodle 管理者: Web Service、ロール、token 管理

## 4. 課題設定

採点ドラフト運用する課題では、マーキングワークフローを有効にします。

- マーキングワークフローを使用する: はい
- AI/MCP 保存時は `readyforreview`
- 受講者への公開は人間が確認してから行う

## 5. 本番反映前チェック

- 対象 course ID が正しい
- 対象 assignment ID と cmid を取り違えていない
- `MOODLE_WRITE_COURSE_ALLOWLIST` に不要なコースが入っていない
- サンドボックスで `save_grade_draft` の未公開保存を確認済み
- Drive 台帳の change_id が作成済み
