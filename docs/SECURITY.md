# Security

## Secrets

Never commit or paste:

- `.env`
- `.mcp.json`
- Moodle Web Service tokens
- Google OAuth tokens
- browser profile directories
- audit logs containing user IDs or grading events
- learner rosters
- raw submissions
- full grade exports
- exam questions, answer keys, or final certification judgment material

Use `.env.example` and `.mcp.json.example` for sharing.

## Default Mode

The default is read-only:

```shell
MOODLE_ALLOW_WRITE=0
MOODLE_WRITE_COURSE_ALLOWLIST=
```

Writes require both:

- `MOODLE_ALLOW_WRITE=1`
- target course ID included in `MOODLE_WRITE_COURSE_ALLOWLIST`

## Audit

`save_grade_draft` writes JSONL audit records for denied, attempted, and successful writes. Set `MOODLE_AUDIT_LOG` outside the repository, for example:

```shell
MOODLE_AUDIT_LOG="$HOME/.waca/logs/moodle-grading-audit.jsonl"
```

Pass `change_id` whenever possible so the audit log can be tied to the Drive operations ledger.

## Human Review Boundary

This MCP may save draft feedback, but it must not:

- release grades
- make final pass/fail decisions
- decide certification
- bypass Moodle role permissions
- expose credentials

Final review and release remain human responsibilities.
