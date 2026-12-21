#!/usr/bin/env python3
"""verify が利用者の氏名・メールを返さないことの検証（python tests/test_verify.py）。

Moodle へは接続しない。_call を差し替え、core_webservice_get_site_info の応答を偽装する。
失敗すると終了コード 1。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("MOODLE_URL", "https://moodle.example.com")
os.environ.setdefault("MOODLE_TOKEN", "dummy-token-for-test")
import server  # noqa: E402

FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        FAILED.append(label)


FAKE_SITE_INFO = {
    "sitename": "Example Moodle",
    "username": "teacher_login",
    "firstname": "Taro",
    "lastname": "Yamada",
    "fullname": "Taro Yamada",
    "userid": 1234,
    "userpictureurl": "https://moodle.example.com/pluginfile.php/1/user/icon/f1",
    "functions": [{"name": "core_webservice_get_site_info"}, {"name": "mod_assign_save_grade"}],
}


def main() -> int:
    server._call = lambda fn, params: FAKE_SITE_INFO  # type: ignore[assignment]
    out = asyncio.run(server.verify())
    dumped = json.dumps(out, ensure_ascii=False)

    print("verify:")
    check(out.get("userid") == 1234, "利用者の番号(userid)を返す")
    check(out.get("site") == "Example Moodle", "サイト名を返す")
    check(out.get("functions") == 2, "利用可能な関数の数を返す")
    for key in ("user", "fullname", "firstname", "lastname", "username", "email", "userpictureurl"):
        check(key not in out, f"'{key}' を返さない")
    for value in ("Taro", "Yamada", "teacher_login", "/user/icon/"):
        check(value not in dumped, f"応答に '{value}' が含まれない")

    if FAILED:
        print(f"\n{len(FAILED)} 件失敗")
        return 1
    print("\nすべて成功")
    return 0


if __name__ == "__main__":
    sys.exit(main())
