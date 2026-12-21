#!/usr/bin/env python3
"""save_grade_draft の書き込みガードの検証（python tests/test_write_guard.py）。

Moodle へは接続しない。_call と _existing_grade を差し替える。失敗すると終了コード 1。
確かめること:
  - 書き込み無効・許可リスト外のコースは拒否し、Moodle を呼ばない
  - 公開済み（released）の評点には overwrite=True でも書かない
  - 評点が入っている提出は overwrite=True のときだけ書く
  - 書くときは readyforreview（未公開）で、監査ログに change_id / rubric_id が残る
  - check_write_policy は Moodle を呼ばずに可否を返す
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MOODLE_URL", "https://moodle.example.com")
os.environ.setdefault("MOODLE_TOKEN", "dummy-token-for-test")
import server  # noqa: E402

FAILED: list[str] = []
CALLS: list[tuple[str, dict]] = []


def check(cond: bool, label: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        FAILED.append(label)


def fake_call(fn, params):
    CALLS.append((fn, params))
    return {}


def run(**kw):
    args = dict(assignid=1, userid=2, course_id=100, grade=7.0, feedback_html="<p>ok</p>")
    args.update(kw)
    try:
        return asyncio.run(server.save_grade_draft(**args)), None
    except RuntimeError as e:
        return None, str(e)


def audit_lines(path):
    with open(path, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def main() -> int:
    tmp = tempfile.mkdtemp()
    server.AUDIT_PATH = os.path.join(tmp, "audit.jsonl")
    server._call = fake_call  # type: ignore[assignment]
    state = {"existing": None, "released": False}
    server._existing_grade = lambda a, u: (state["existing"], state["released"])  # type: ignore[assignment]

    print("書き込み無効:")
    server.ALLOW_WRITE, server.WRITE_COURSES = False, {"100"}
    out, err = run()
    check(err is not None and not CALLS, "拒否して Moodle を呼ばない")

    print("許可リスト外のコース:")
    server.ALLOW_WRITE = True
    out, err = run(course_id=999)
    check(err is not None and not CALLS, "拒否して Moodle を呼ばない")
    pol = asyncio.run(server.check_write_policy(999))
    check(pol["allowed"] is False and pol["reason"] == "course_not_allowed" and not CALLS,
          "check_write_policy が course_not_allowed を返す")

    print("公開済み:")
    state.update(existing=5.0, released=True)
    out, err = run(overwrite=True)
    check(err is not None and not CALLS, "overwrite=True でも書かない")

    print("評点あり:")
    state.update(existing=5.0, released=False)
    out, err = run()
    check(err is not None and not CALLS, "overwrite なしは拒否")
    out, err = run(overwrite=True, change_id="c-1", rubric_id="r-1")
    check(err is None and len(CALLS) == 1, "overwrite=True なら書く")
    fn, params = CALLS[-1]
    check(fn == "mod_assign_save_grade" and params.get("workflowstate") == "readyforreview",
          "readyforreview（未公開）で書く")
    check(out["overwrote"] is True and out["previous_grade"] == 5.0, "上書き前の評点を返す")

    print("監査ログ:")
    recs = audit_lines(server.AUDIT_PATH)
    saved = [r for r in recs if r["event"] == "grade_saved"]
    blocked = [r for r in recs if r["event"] == "grade_overwrite_blocked"]
    check(len(saved) == 1 and saved[0].get("change_id") == "c-1" and saved[0].get("rubric_id") == "r-1",
          "保存に change_id / rubric_id が残る")
    check(len(blocked) == 2, "上書きの拒否が2件残る")
    check(all("dummy-token-for-test" not in json.dumps(r) for r in recs), "トークン全文を残さない")

    pol = asyncio.run(server.check_write_policy(100))
    check(pol["allowed"] is True and pol["reason"] == "ok", "check_write_policy が ok を返す")

    if FAILED:
        print(f"\n{len(FAILED)} 件失敗")
        return 1
    print("\nすべて成功")
    return 0


if __name__ == "__main__":
    sys.exit(main())
