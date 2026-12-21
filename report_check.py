#!/usr/bin/env python3
"""2027 ウェブ解析士 事前課題レポートの機械チェック（設計B：採点前に人が実行する独立コマンド）.

位置づけ
  - MCP サーバ（server.py）は変更しない。このファイルは Moodle にも AI にも接続しない。
    GA4 に接続するのは fetch-key だけ（読み取り専用）。check1 / check2 はどこにも接続しない。
  - 「数えれば決まること」だけをコードで決める。文章の中身の評価は AI と講師が行う。
  - 出力は JSON と Markdown。採点プロンプトはこの結果を「事実」として受け取る。

サブコマンド
  fetch-key     GA4 Data API から値を取り、正解データ(JSON)を作る（このコマンドだけ GA4 に接続する）。
  key-template  正解データ(JSON)の空のひな形を出力する（手で値を入れる場合）。
  check1        事前課題①「10分アクション」の形式チェック（記入項目数・文字数）。
  check2        事前課題②「アクセス解析＆生成AI活用レポート」の数値照合と形式チェック。

使い方（例）
  export GOOGLE_APPLICATION_CREDENTIALS=/path/to/service-account.json
  python report_check.py fetch-key --property 334567257 --main 2026-11-01 2026-11-30 \
      --compare1 2026-10-01 2026-10-31 --compare2 2025-11-01 2025-11-30 --out key.json
  python report_check.py check1 提出ファイル①.xlsx --md
  python report_check.py check2 提出ファイル②.xlsx --key key.json --md
  python report_check.py check2 提出/*.xlsx --key key.json --out checks/   # まとめて実行

注意
  - 正解データが無いときに仮の数値で照合することはしない（--key は必須）。
  - 正解データで null になっている値は「照合対象外」として講師確認に回す。
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import unicodedata

# =====================================================================
# 1. 採点基準表から来る定数（基準表を変えたらここだけ直す）
# =====================================================================
MIN_CHARS_CHAPTER = 200      # ① 1章あたりの合計文字数
MIN_ITEMS_CHAPTER = 1        # ① 9項目中、記入が必要な項目数
MIN_CHARS_ANALYSIS = 200     # ② 仮説検証・原因分析・対策立案の各文字数
MIN_CHARS_AI_LOG = 50        # ② プロンプト・AI回答の要約の文字数
POINTS_PER_BLOCK = 5         # ② データの正しさ：1ブロック5点（6ブロックで30点）
POINTS_PER_ANALYSIS = 10     # ② 解釈：1件10点（3件で30点）
POINTS_PER_ROW = 4           # ② AI修正・追記：1件4点（各5件で20点）
TIME_TOLERANCE_SEC = 1       # 時間は ±1秒まで一致とみなす
RATE_DECIMALS = 1            # 率は％の小数第1位で比べる
# 値の不一致を減点せず講師確認に回す表。表5は探索レポートが出所で、API の値とずれる
# 可能性があるため。実データで確かめてから空にする（未記入・読み取れない値は減点する）。
REVIEW_ONLY_BLOCKS = {"table5"}

# ひな形に最初から入っている案内文。これと同じなら「未記入」とみなす。
PLACEHOLDERS_1 = ("ここに回答を記入してください", "以下より選択してください")
PLACEHOLDERS_2 = (
    "データや実際のウェブを確認し",   # 仮説検証
    "仮説検証で書いたことの原因を",   # 原因分析
    "原因で考えたことについて",       # 対策立案
    "使用したAIツール・モデルを明記",
    "AIに渡した指示。",
    "AIが出した主な見立て",
)

# =====================================================================
# 2. 事前課題②の表の定義
#    見出しの文言（ひな形の列名）→ 正解データでの名前 と 値の種類
#    種類: count=件数（完全一致） / rate=率 / time=時間（秒） / ratio=小数の比
# =====================================================================
COL = {
    "総ユーザー数": ("totalUsers", "count"),
    "新規ユーザー数": ("newUsers", "count"),
    "リピーター数": ("returningUsers", "count"),
    "アクティブユーザーあたりの平均エンゲージメント時間": ("avgEngagementTimePerActiveUser", "time"),
    "セッションあたりの平均エンゲージメント時間": ("avgEngagementTimePerSession", "time"),
    "イベント数": ("eventCount", "count"),
    "キーイベント": ("keyEvents", "count"),
    "セッション": ("sessions", "count"),
    "エンゲージメント率": ("engagementRate", "rate"),
    "セッションキーイベント率": ("sessionKeyEventRate", "rate"),
    "表示回数": ("screenPageViews", "count"),
    "アクティブユーザー": ("activeUsers", "count"),
    "アクティブユーザーあたりのビュー": ("screenPageViewsPerUser", "ratio"),
}

# ブロック名 → シート内の見出しの先頭文字列、GA4 Data API でのディメンション名（参考）
BLOCKS = [
    {"id": "summary", "marker": "【全体サマリー】", "label": "全体サマリー", "dimension": None},
    {"id": "table1", "marker": "【表1】", "label": "表1 ユーザー獲得", "dimension": "firstUserDefaultChannelGroup"},
    {"id": "table2", "marker": "【表2】", "label": "表2 トラフィック獲得", "dimension": "sessionDefaultChannelGroup"},
    {"id": "table3", "marker": "【表3】", "label": "表3 ページとスクリーン", "dimension": "unifiedPagePathScreen"},
    {"id": "table4", "marker": "【表4】", "label": "表4 ランディングページ", "dimension": "landingPagePlusQueryString"},
    {"id": "table5", "marker": "【表5】", "label": "表5 デバイスカテゴリ", "dimension": "deviceCategory"},
]
# 全体サマリーの行ラベル → 正解データでの期間名
SUMMARY_ROWS = {"当該期間": "main", "比較期間①": "compare1", "比較期間②": "compare2"}
PERIOD_CELLS = {"計測期間": "main", "比較期間①": "compare1", "比較期間②": "compare2"}

# 各ブロックの列（key-template で使う。ひな形の列順と同じ）
BLOCK_METRICS = {
    "summary": ["totalUsers", "newUsers", "returningUsers", "avgEngagementTimePerActiveUser", "eventCount", "keyEvents"],
    "table1": ["totalUsers", "newUsers", "returningUsers", "avgEngagementTimePerActiveUser", "eventCount", "keyEvents"],
    "table2": ["sessions", "engagementRate", "avgEngagementTimePerSession", "eventCount", "keyEvents", "sessionKeyEventRate"],
    "table3": ["screenPageViews", "activeUsers", "screenPageViewsPerUser", "avgEngagementTimePerActiveUser", "eventCount", "keyEvents"],
    "table4": ["sessions", "activeUsers", "newUsers", "avgEngagementTimePerSession", "keyEvents", "sessionKeyEventRate"],
    "table5": ["activeUsers", "sessions", "engagementRate", "avgEngagementTimePerSession", "keyEvents", "sessionKeyEventRate"],
}
KIND_OF = {name: kind for name, kind in COL.values()}


# =====================================================================
# 3. 文字・数値の読み取り（小さな道具）
# =====================================================================
def norm(text) -> str:
    """比較用に整える：全角半角をそろえ、空白と改行を取り除く。"""
    if text is None:
        return ""
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", str(text)))


def count_chars(text) -> int:
    """文字数。空白・改行は数えない（全角半角はそのまま1文字）。"""
    if text is None:
        return 0
    return len(re.sub(r"\s+", "", str(text)))


def is_blank(value, placeholders=()) -> bool:
    """空欄、またはひな形の案内文のままなら True。"""
    n = norm(value)
    if not n:
        return True
    return any(n.startswith(norm(p)) for p in placeholders)


def header_key(text) -> str:
    """列見出しをそろえる：改行と『（分秒）』『（デフォルト…）』などの括弧書きを落とす。"""
    return re.sub(r"\(.*?\)", "", norm(text))


def parse_count(value):
    """件数を整数にする。'1,234' '1234件' も読む。読めなければ None。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(round(value)) if float(value) == round(float(value)) else float(value)
    s = norm(value).replace(",", "")
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(?:件|人|回)?", s)
    if not m:
        return None
    f = float(m.group(1))
    return int(f) if f == int(f) else f


def parse_rate(value, number_format: str = ""):
    """率を ％の数値（例 45.6）にする。

    - 文字列 '45.6%' → 45.6
    - セルの表示形式が ％ の数値 0.456 → 45.6
    - 表示形式が ％ でない数値は、1 以下なら小数の比（0.456→45.6）、1 を超えれば ％ の値とみなす。
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        if "%" in (number_format or "") or abs(value) <= 1:
            return float(value) * 100
        return float(value)
    s = norm(value).replace(",", "")
    m = re.fullmatch(r"(-?\d+(?:\.\d+)?)(%?)", s)
    if not m:
        return None
    f = float(m.group(1))
    return f if m.group(2) or f > 1 else f * 100


def parse_time(value):
    """時間を秒にする。'1分23秒' '1:23' '0:01:23' '83秒' '83'、Excel の時刻セルを読む。"""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, dt.timedelta):
        return value.total_seconds()
    if isinstance(value, dt.datetime):
        value = value.time()
    if isinstance(value, dt.time):
        return value.hour * 3600 + value.minute * 60 + value.second + value.microsecond / 1e6
    if isinstance(value, (int, float)):
        return float(value)  # 数値だけなら秒とみなす
    s = norm(value)
    m = re.fullmatch(r"(?:(\d+)時間)?(?:(\d+)分)?(?:(\d+(?:\.\d+)?)秒)?", s)
    if m and any(m.groups()):
        h, mi, sec = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mi * 60 + sec
    m = re.fullmatch(r"(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", s)
    if m:
        h, mi, sec = (float(g) if g else 0.0 for g in m.groups())
        return h * 3600 + mi * 60 + sec
    m = re.fullmatch(r"(\d+(?:\.\d+)?)[sS]?", s)
    return float(m.group(1)) if m else None


def parse_period(text):
    """'2026年11月1日～2026年11月30日' などから [開始, 終了]（ISO形式）を取り出す。"""
    if text is None:
        return None
    days = re.findall(r"(\d{4})[年/\-.](\d{1,2})[月/\-.](\d{1,2})", unicodedata.normalize("NFKC", str(text)))
    if len(days) < 2:
        return None
    return [f"{int(y):04d}-{int(m):02d}-{int(d):02d}" for y, m, d in days[:2]]


def compare_value(kind: str, submitted, expected, number_format: str = ""):
    """提出値と正解を比べる。戻り値は (結果, 読み取った提出値)。

    結果: 'ok' / 'ng' / 'blank'（未記入）/ 'unreadable'（読めない）/ 'skip'（正解なし）
    """
    if expected is None:
        return "skip", submitted
    if submitted is None or norm(submitted) == "":
        return "blank", None
    if kind == "count":
        got = parse_count(submitted)
        if got is None:
            return "unreadable", submitted
        return ("ok" if got == expected else "ng"), got
    if kind == "rate":
        got = parse_rate(submitted, number_format)
        if got is None:
            return "unreadable", submitted
        want = expected * 100 if abs(expected) <= 1 else expected  # 正解は 0.456 でも 45.6 でもよい
        return ("ok" if round(got, RATE_DECIMALS) == round(want, RATE_DECIMALS) else "ng"), round(got, 2)
    if kind == "time":
        got = parse_time(submitted)
        if got is None:
            return "unreadable", submitted
        if abs(got - expected) <= TIME_TOLERANCE_SEC:
            return "ok", round(got, 1)
        # 表計算ソフトは「1:23」を 1時間23分 として保存する。分:秒 のつもりで
        # 入力した場合を救うため、時:分 を 分:秒 と読み替えた値でも比べる。
        if isinstance(submitted, (dt.time, dt.datetime)) and submitted.second == 0:
            alt = submitted.hour * 60 + submitted.minute
            if abs(alt - expected) <= TIME_TOLERANCE_SEC:
                return "ok", float(alt)
        return "ng", round(got, 1)
    # ratio：小数第2位で比べる（GA4 の画面表示に合わせる）
    got = parse_count(submitted)
    if got is None:
        return "unreadable", submitted
    return ("ok" if round(float(got), 2) == round(float(expected), 2) else "ng"), got


# =====================================================================
# 4. 事前課題①（10分アクション）
# =====================================================================
def check_report1(path: str) -> dict:
    """第1章〜第10章のシートごとに、記入項目数と合計文字数を数える。"""
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    chapters = []
    for n in range(1, 11):
        name = f"第{n}章"
        if name not in wb.sheetnames:
            chapters.append({"chapter": n, "sheet_found": False, "items_filled": 0, "chars": 0, "format_ok": False})
            continue
        ws = wb[name]
        category, items = None, []
        for row in ws.iter_rows():
            for cell in row:
                label = norm(cell.value)
                if label == "選択カテゴリ":
                    category = _first_value_right(ws, cell)
                # 回答欄は「番号（1〜9）・思考プロセス名・回答」の並び。番号の列を手がかりにする。
                if isinstance(cell.value, (int, float)) and 1 <= cell.value <= 9 and float(cell.value).is_integer():
                    process = ws.cell(row=cell.row, column=cell.column + 1).value
                    answer = ws.cell(row=cell.row, column=cell.column + 2).value
                    if norm(process):
                        items.append({"no": int(cell.value), "process": str(process).strip(), "answer": answer})
        filled = [i for i in items if not is_blank(i["answer"], PLACEHOLDERS_1)]
        chars = sum(count_chars(i["answer"]) for i in filled)
        chapters.append({
            "chapter": n,
            "sheet_found": True,
            "category": None if is_blank(category, PLACEHOLDERS_1) else str(category).strip(),
            "category_ok": not is_blank(category, PLACEHOLDERS_1),   # 立場の選択。未選択は講師確認
            "items_found": len(items),
            "items_filled": len(filled),
            "chars": chars,
            # 条件①②（項目数・文字数）。条件③の誤字脱字は AI と講師が見る。
            "format_ok": len(filled) >= MIN_ITEMS_CHAPTER and chars >= MIN_CHARS_CHAPTER,
            "answers": [{"no": i["no"], "process": i["process"], "text": str(i["answer"]).strip()} for i in filled],
        })
    ok = sum(1 for c in chapters if c["format_ok"])
    return {
        "report": 1,
        "chapters": chapters,
        "format_ok_chapters": ok,
        "max_score_by_format": ok,   # 形式条件だけで決まる点数の上限（1章1点）
        "category_missing_chapters": [c["chapter"] for c in chapters if c.get("sheet_found") and not c.get("category_ok")],
        "note": "誤字脱字（条件③）はこのコマンドでは判定しない。",
    }


def _first_value_right(ws, cell):
    """同じ行で、右側にある最初の空でないセルの値を返す。"""
    for col in range(cell.column + 1, cell.column + 12):
        v = ws.cell(row=cell.row, column=col).value
        if norm(v):
            return v
    return None


# =====================================================================
# 5. 事前課題②（アクセス解析＆生成AI活用レポート）
# =====================================================================
def _find_sheet(wb, keyword: str):
    for ws in wb.worksheets:
        if keyword in unicodedata.normalize("NFKC", ws.title):
            return ws
    return None


def read_data_sheet(ws) -> dict:
    """『①データ記入』シートを読む。表の位置は見出しの文言で探す（行番号に頼らない）。"""
    out = {"periods": {}, "blocks": {}}
    marker_rows = {}
    for row in range(1, ws.max_row + 1):
        a = unicodedata.normalize("NFKC", str(ws.cell(row=row, column=1).value or ""))
        b = norm(ws.cell(row=row, column=2).value)
        for block in BLOCKS:
            if a.strip().startswith(block["marker"]):
                marker_rows[block["id"]] = row
        for label, period in PERIOD_CELLS.items():
            # norm は「①」を「1」にそろえるので、ラベル側も同じ処理を通す。
            # 「比較期間①」は全体サマリーの行名にも出てくるため、最初に出た行（分析条件の欄）だけを読む。
            if b == norm(label) and period not in out["periods"] and not marker_rows:
                # 期間は C 列（ひな形では C〜E を結合）。F 列は記入例なので読まない。
                out["periods"][period] = parse_period(ws.cell(row=row, column=3).value)

    order = sorted(marker_rows.items(), key=lambda kv: kv[1])
    for i, (block_id, start) in enumerate(order):
        end = order[i + 1][1] - 1 if i + 1 < len(order) else ws.max_row
        header_row = start + 1
        columns = {}  # 列番号 → (正解データでの名前, 種類)
        for col in range(3, ws.max_column + 1):
            key = header_key(ws.cell(row=header_row, column=col).value)
            if key in COL:
                columns[col] = COL[key]
        rows = []
        for r in range(header_row + 1, end + 1):
            name = ws.cell(row=r, column=2).value
            cells = {}
            for col, (metric, _kind) in columns.items():
                c = ws.cell(row=r, column=col)
                cells[metric] = {"value": c.value, "format": c.number_format or "", "cell": c.coordinate}
            if not norm(name) and all(norm(v["value"]) == "" for v in cells.values()):
                continue  # 名前も数値も空の行は飛ばす
            rows.append({"name": name, "row": r, "cells": cells})
        out["blocks"][block_id] = {"header_row": header_row, "columns": [m for m, _ in columns.values()], "rows": rows}
    return out


def _row_role(block_id: str, name) -> str | None:
    """行の役割を決める。summary は期間名、表は 'total' か None（＝ディメンションの行）。"""
    n = norm(name)
    if block_id == "summary":
        for label, period in SUMMARY_ROWS.items():
            if n.startswith(norm(label)):
                return period
        return "ignore"  # 対前月比・対前年同期比は自動計算なので照合しない
    if n.startswith("総合計") or n == "合計":
        return "total"
    return None


def compare_data(data: dict, key: dict) -> dict:
    """提出された数値を正解データと照合し、ブロックごとの点数を出す。"""
    result = {"period_mismatch": [], "blocks": [], "score": 0, "max_score": POINTS_PER_BLOCK * len(BLOCKS)}
    for period, expected in (key.get("periods") or {}).items():
        got = data["periods"].get(period)
        if expected and got != list(expected):
            result["period_mismatch"].append({"period": period, "submitted": got, "expected": list(expected)})

    for block in BLOCKS:
        bid = block["id"]
        sub = data["blocks"].get(bid)
        exp = key.get(bid) or {}
        details, counts = [], {"ok": 0, "ng": 0, "blank": 0, "unreadable": 0, "skip": 0}
        if sub is None:
            result["blocks"].append({"id": bid, "label": block["label"], "found": False, "score": 0,
                                     "counts": counts, "mismatches": [{"what": "表が見つからない"}]})
            continue

        # 正解の行を「名前→値」にしておく。順位ではなく名前で突き合わせる。
        exp_rows = {norm(r.get("name")): r for r in exp.get("rows", []) if norm(r.get("name"))}
        exp_order = list(exp_rows)   # 正解での並び順（＝順位）
        seen = []                    # 提出に出てきた順
        for row in sub["rows"]:
            role = _row_role(bid, row["name"])
            if role == "ignore":
                continue
            if bid == "summary":
                expected_row, label = exp.get(role), row["name"]
            elif role == "total":
                expected_row, label = exp.get("total"), "総合計"
            else:
                if not norm(row["name"]):
                    # 名前が空で数値だけ入っている行
                    details.append({"what": "行の名前が未記入", "row": row["row"]})
                    counts["ng"] += 1
                    continue
                key_name = norm(row["name"])
                expected_row, label = exp_rows.get(key_name), str(row["name"]).strip()
                if expected_row is not None:
                    seen.append(key_name)
                if expected_row is None and exp.get("rows") is not None:
                    details.append({"what": "正解にない行", "name": label, "row": row["row"]})
                    counts["ng"] += 1
                    continue
            if expected_row is None:
                counts["skip"] += len(row["cells"])
                continue
            for metric, cell in row["cells"].items():
                status, got = compare_value(KIND_OF[metric], cell["value"], expected_row.get(metric), cell["format"])
                counts[status] += 1
                if status in ("ng", "blank", "unreadable"):
                    details.append({"what": {"ng": "不一致", "blank": "未記入", "unreadable": "読み取れない"}[status],
                                    "name": label, "metric": metric, "cell": cell["cell"],
                                    "submitted": _plain(got), "expected": expected_row.get(metric)})
        # 正解にあるのに提出に無い行（例：TOP10 の行が抜けている）
        for key_name, r in exp_rows.items():
            if key_name not in seen:
                details.append({"what": "行が抜けている", "name": r.get("name")})
                counts["ng"] += 1

        # 順位：提出で隣り合う2行の並びが正解と逆なら1件。主指標（先頭の列）が同数なら入れ替わっていてもよい。
        primary = BLOCK_METRICS[bid][0]
        for first, second in zip(seen, seen[1:]):
            tie = exp_rows[first].get(primary) == exp_rows[second].get(primary)
            if exp_order.index(first) > exp_order.index(second) and not tie:
                details.append({"what": "順位が違う", "name": f"{exp_rows[second].get('name')} と {exp_rows[first].get('name')}"})
                counts["ng"] += 1

        errors = counts["ng"] + counts["blank"] + counts["unreadable"]
        checked = counts["ok"] + errors
        review_only = bid in REVIEW_ONLY_BLOCKS
        deduct = counts["blank"] + counts["unreadable"] if review_only else errors
        # 照合できた値が1つも無いブロックは採点できないので 0 点にせず「未判定」にする。
        score = None if checked == 0 else max(0, POINTS_PER_BLOCK - deduct)
        result["blocks"].append({"id": bid, "label": block["label"], "found": True, "score": score,
                                 "errors": errors, "review_only": review_only,
                                 "not_deducted": counts["ng"] if review_only else 0,
                                 "counts": counts, "mismatches": details})
    scored = [b["score"] for b in result["blocks"] if b["score"] is not None]
    result["unjudged_blocks"] = [b["label"] for b in result["blocks"] if b["score"] is None]
    total = sum(scored)
    if result["period_mismatch"]:
        # 期間が違えば数値は合わなくて当然なので、点数は確定させない。照合結果は参考として残す。
        result["score"], result["score_reference"] = None, total
    else:
        result["score"] = total
    return result


def _plain(v):
    """JSON に書ける形にする。"""
    if isinstance(v, (int, float, str)) or v is None:
        return v
    return str(v)


def read_analysis_sheet(ws) -> dict:
    """『②分析・AI使用ログ』シートを読む。行は見出しの文言で探す。"""
    out = {"analysis": {}, "ai_log": {}, "fixes": [], "additions": []}
    labels = {"仮説検証": "hypothesis", "原因分析": "cause", "対策立案": "action"}
    log_labels = {"使用したAIモデル": "model", "AIに入力したプロンプト": "prompt", "AI回答の要約": "summary"}
    section = None
    for row in range(1, ws.max_row + 1):
        a = unicodedata.normalize("NFKC", str(ws.cell(row=row, column=1).value or "")).strip()
        an = norm(a)
        if an.startswith("【AI回答への補足・修正】"):
            section = "fixes"
            continue
        if an.startswith("【AI回答以外"):
            section = "additions"
            continue
        if an.startswith("■"):
            for label, name in labels.items():
                if label in an:
                    out["analysis"][name] = ws.cell(row=row, column=3).value
            continue
        for label, name in log_labels.items():
            if an.startswith(norm(label)):
                out["ai_log"][name] = ws.cell(row=row, column=3).value
        # 「1)」〜「5)」の行が記入欄
        if section and re.fullmatch(r"\d+\)", an):
            b = ws.cell(row=row, column=2).value
            c = ws.cell(row=row, column=3).value
            d = ws.cell(row=row, column=4).value
            if section == "fixes":
                out["fixes"].append({"no": a, "category": b, "quote": c, "fix": d})
            else:
                out["additions"].append({"no": a, "content": b, "reason": c})
    return out


def judge_analysis(an: dict) -> dict:
    """文章欄の形式条件（文字数・記入の有無）を数える。内容の良し悪しは判定しない。"""
    names = {"hypothesis": "仮説検証", "cause": "原因分析", "action": "対策立案"}
    analysis = []
    for key, label in names.items():
        text = an["analysis"].get(key)
        blank = is_blank(text, PLACEHOLDERS_2)
        chars = 0 if blank else count_chars(text)
        analysis.append({"item": label, "chars": chars, "format_ok": chars >= MIN_CHARS_ANALYSIS,
                         "text": "" if blank else str(text).strip()})

    log = an["ai_log"]
    model_blank = is_blank(log.get("model"), PLACEHOLDERS_2)
    prompt_chars = 0 if is_blank(log.get("prompt"), PLACEHOLDERS_2) else count_chars(log.get("prompt"))
    summary_chars = 0 if is_blank(log.get("summary"), PLACEHOLDERS_2) else count_chars(log.get("summary"))
    ai_log = {
        "model": "" if model_blank else str(log.get("model")).strip(),
        "model_ok": not model_blank,
        "prompt_chars": prompt_chars, "prompt_ok": prompt_chars >= MIN_CHARS_AI_LOG,
        "summary_chars": summary_chars, "summary_ok": summary_chars >= MIN_CHARS_AI_LOG,
        "prompt": "" if prompt_chars == 0 else str(log.get("prompt")).strip(),
        "summary": "" if summary_chars == 0 else str(log.get("summary")).strip(),
    }

    # 1件とみなす条件：その行の全ての欄が記入されている。
    fixes = [f for f in an["fixes"] if not any(is_blank(f[k]) for k in ("category", "quote", "fix"))]
    additions = [a for a in an["additions"] if not any(is_blank(a[k]) for k in ("content", "reason"))]
    partial_fix = [f["no"] for f in an["fixes"] if f not in fixes and any(not is_blank(f[k]) for k in ("category", "quote", "fix"))]
    partial_add = [a["no"] for a in an["additions"] if a not in additions and any(not is_blank(a[k]) for k in ("content", "reason"))]
    return {
        "analysis": analysis,
        "analysis_max_by_format": POINTS_PER_ANALYSIS * sum(1 for a in analysis if a["format_ok"]),
        "ai_log": ai_log,
        "fixes": {"complete_rows": len(fixes), "partial_rows": partial_fix,
                  "max_by_format": POINTS_PER_ROW * min(5, len(fixes)),
                  "rows": [{k: _plain(v) for k, v in f.items()} for f in fixes]},
        "additions": {"complete_rows": len(additions), "partial_rows": partial_add,
                      "max_by_format": POINTS_PER_ROW * min(5, len(additions)),
                      "rows": [{k: _plain(v) for k, v in a.items()} for a in additions]},
    }


def check_report2(path: str, key: dict) -> dict:
    import openpyxl

    wb = openpyxl.load_workbook(path, data_only=True)
    ws_data = _find_sheet(wb, "データ記入")
    ws_an = _find_sheet(wb, "分析")
    problems = []
    if ws_data is None:
        problems.append("『①データ記入』シートが見つからない")
    if ws_an is None:
        problems.append("『②分析・AI使用ログ』シートが見つからない")
    data = compare_data(read_data_sheet(ws_data), key) if ws_data is not None else None
    text = judge_analysis(read_analysis_sheet(ws_an)) if ws_an is not None else None

    needs_review = list(problems)
    if data:
        if data["period_mismatch"]:
            needs_review.append("記入された期間が正解データの期間と違う（データの点数は未確定。照合結果は参考）")
        for b in data["blocks"]:
            if b.get("not_deducted"):
                needs_review.append(f"{b['label']}に不一致が{b['not_deducted']}件ある（減点していない）")
        if data["unjudged_blocks"]:
            needs_review.append("照合できなかった表がある：" + "、".join(data["unjudged_blocks"]))
        if any(b["counts"]["skip"] for b in data["blocks"]):
            needs_review.append("正解データが空（null）の値があり、その分は照合していない")
        if any(b["counts"]["unreadable"] for b in data["blocks"]):
            needs_review.append("読み取れない書き方の値がある（不一致として数えている）")
    return {
        "report": 2,
        "key_property": key.get("property"),
        "data": data,       # データの正しさ：点数はここで確定（30点満点）
        "text": text,       # 文章欄：形式条件と、形式だけで決まる点数の上限
        "needs_instructor_review": needs_review,
    }


# =====================================================================
# 6. 正解データのひな形
# =====================================================================
def key_template(main, compare1, compare2, property_name="") -> dict:
    """正解データ(JSON)の空のひな形。null の所に GA4 の値を入れる。"""
    def empty(block_id):
        return {m: None for m in BLOCK_METRICS[block_id]}

    out = {
        "_readme": [
            "null の所に GA4 の値を入れる。null のままの値は照合せず、講師確認に回る。",
            "件数は整数、率は 0.456 か 45.6（％）のどちらでも可、時間は秒。",
            "表1〜5 の rows は、ひな形と同じ並び（TOP10。表5は全カテゴリ）で name と値を入れる。",
            "表1〜5 の値は『計測期間』のもの。比較期間の値は全体サマリーだけで使う。",
        ],
        "property": property_name,
        "periods": {"main": list(main), "compare1": list(compare1), "compare2": list(compare2)},
        "summary": {p: empty("summary") for p in ("main", "compare1", "compare2")},
    }
    for block in BLOCKS[1:]:
        out[block["id"]] = {"_dimension": block["dimension"], "total": empty(block["id"]),
                            "rows": [dict(name=None, **empty(block["id"]))]}
    return out


# =====================================================================
# 6b. GA4 Data API から正解データを作る（fetch-key）
#     流れ： ①何を取るかを決める（REPORTS） → ②API を呼ぶ（run_report）
#            → ③ひな形の列に合わせて計算する（to_key_values） → ④JSON にまとめる（fetch_key）
#     ②だけが GA4 に接続する。①③④は接続なしでテストできる。
# =====================================================================
# ブロックごとに API へ頼む指標と、並べ替えに使う指標、取る行数。
# 「平均エンゲージメント時間」は API に同じ指標が無いので、合計時間を人数・セッション数で割って作る。
REPORTS = {
    "summary": {"metrics": ["totalUsers", "newUsers", "activeUsers", "userEngagementDuration", "eventCount", "keyEvents"]},
    "table1": {"metrics": ["totalUsers", "newUsers", "activeUsers", "userEngagementDuration", "eventCount", "keyEvents"],
               "order": "totalUsers", "limit": 10},
    "table2": {"metrics": ["sessions", "engagementRate", "userEngagementDuration", "eventCount", "keyEvents", "sessionKeyEventRate"],
               "order": "sessions", "limit": 10},
    "table3": {"metrics": ["screenPageViews", "activeUsers", "screenPageViewsPerUser", "userEngagementDuration", "eventCount", "keyEvents"],
               "order": "screenPageViews", "limit": 10},
    "table4": {"metrics": ["sessions", "activeUsers", "newUsers", "userEngagementDuration", "keyEvents", "sessionKeyEventRate"],
               "order": "sessions", "limit": 10},
    "table5": {"metrics": ["activeUsers", "sessions", "engagementRate", "userEngagementDuration", "keyEvents", "sessionKeyEventRate"],
               "order": "activeUsers", "limit": 5},
}
DIMENSION_OF = {b["id"]: b["dimension"] for b in BLOCKS}


def to_key_values(block_id: str, api: dict, returning=None) -> dict:
    """API の1行（指標名→数値）を、ひな形の列（BLOCK_METRICS）に合わせた値にする。"""
    out = {}
    for metric in BLOCK_METRICS[block_id]:
        if metric == "avgEngagementTimePerActiveUser":
            users = api.get("activeUsers")
            out[metric] = round(api["userEngagementDuration"] / users, 1) if users else None
        elif metric == "avgEngagementTimePerSession":
            sessions = api.get("sessions")
            out[metric] = round(api["userEngagementDuration"] / sessions, 1) if sessions else None
        elif metric == "returningUsers":
            out[metric] = returning          # 取り方が未検証なので、指定が無ければ null（講師確認）
        elif KIND_OF[metric] == "count":
            out[metric] = int(round(api[metric]))
        else:
            out[metric] = api[metric]         # 率は 0.456 の形、ビュー数/人 は小数のまま
    return out


def fetch_key(run_report, periods: dict, property_name: str = "", with_returning: bool = False) -> dict:
    """正解データを組み立てる。

    run_report(dimensions, metrics, start, end, order=None, limit=None) は
    [{"names": [ディメンションの値...], 指標名: 数値, ...}, ...] を返す関数。
    本番は make_ga4_runner() が作る。テストでは架空の値を返す関数を渡す。
    """
    def returning_users(start, end, dimension=None):
        """リピーター数：「新規/リピーター」区分が returning の総ユーザー数（画面の値との一致は未検証）。"""
        if not with_returning:
            return {}
        dims = ([dimension] if dimension else []) + ["newVsReturning"]
        rows = run_report(dims, ["totalUsers"], start, end, limit=1000)
        return {(r["names"][0] if dimension else ""): int(round(r["totalUsers"]))
                for r in rows if r["names"][-1] == "returning"}

    def total_row(block_id, start, end):
        """合計行。ディメンション無しで取り直す（行の足し上げだと同じ人を重ねて数えるため）。"""
        rows = run_report([], REPORTS[block_id]["metrics"], start, end)
        if not rows:
            return {m: None for m in BLOCK_METRICS[block_id]}
        ret = returning_users(start, end).get("") if "returningUsers" in BLOCK_METRICS[block_id] else None
        return to_key_values(block_id, rows[0], ret)

    key = {
        "_readme": [
            "report_check.py fetch-key が GA4 Data API から作った正解データ。",
            "平均エンゲージメント時間は userEngagementDuration を人数・セッション数で割った値（秒）。",
            "null の値は照合せず、講師確認に回る。",
        ],
        "property": property_name,
        "periods": {k: list(v) for k, v in periods.items()},
        "summary": {name: total_row("summary", *periods[name]) for name in ("main", "compare1", "compare2")},
    }
    start, end = periods["main"]              # 表1〜5 は計測期間の値
    for block in BLOCKS[1:]:
        bid, dim, spec = block["id"], block["dimension"], REPORTS[block["id"]]
        rows = run_report([dim], spec["metrics"], start, end, order=spec["order"], limit=spec["limit"])
        ret = returning_users(start, end, dim) if "returningUsers" in BLOCK_METRICS[bid] else {}
        key[bid] = {
            "_dimension": dim,
            "total": total_row(bid, start, end),
            "rows": [dict(name=r["names"][0], **to_key_values(bid, r, ret.get(r["names"][0]) if with_returning else None))
                     for r in rows],
        }
    return key


def make_ga4_runner(property_id: str):
    """GA4 Data API を呼ぶ run_report 関数を作る。

    認証はサービスアカウント。環境変数 GOOGLE_APPLICATION_CREDENTIALS に鍵(JSON)の場所を入れておく。
    サービスアカウントには GA4 プロパティの「閲覧者」権限が要る。
    """
    try:
        from google.analytics.data_v1beta import BetaAnalyticsDataClient
    except ImportError:
        raise SystemExit("google-analytics-data が入っていない。pip install google-analytics-data を実行する。")
    client = BetaAnalyticsDataClient()

    def run_report(dimensions, metrics, start, end, order=None, limit=None):
        response = client.run_report(build_request(property_id, dimensions, metrics, start, end, order, limit))
        rows = []
        for row in response.rows:
            item = {"names": [d.value for d in row.dimension_values]}
            for name, value in zip(metrics, row.metric_values):
                item[name] = float(value.value)
            rows.append(item)
        return rows

    return run_report


def build_request(property_id, dimensions, metrics, start, end, order=None, limit=None):
    """API に送る依頼（RunReportRequest）を作る。送信はしない。"""
    from google.analytics.data_v1beta import types as t

    return t.RunReportRequest(
        property=f"properties/{property_id}",
        dimensions=[t.Dimension(name=d) for d in dimensions],
        metrics=[t.Metric(name=m) for m in metrics],
        date_ranges=[t.DateRange(start_date=start, end_date=end)],
        order_bys=[t.OrderBy(metric=t.OrderBy.MetricOrderBy(metric_name=order), desc=True)] if order else [],
        limit=limit or 0,   # 0 は「指定なし」（API の既定の行数）
    )


# =====================================================================
# 7. 人が読むための出力
# =====================================================================
def to_markdown(res: dict) -> str:
    lines = []
    if res["report"] == 1:
        lines.append("# 事前課題① 形式チェック")
        lines.append(f"形式条件（項目数・文字数）を満たす章：{res['format_ok_chapters']} / 10")
        lines.append("")
        lines.append("| 章 | 記入項目 | 文字数 | 形式 |")
        lines.append("|---|---|---|---|")
        for c in res["chapters"]:
            mark = "OK" if c["format_ok"] else "不足"
            lines.append(f"| 第{c['chapter']}章 | {c['items_filled']} | {c['chars']} | {mark} |")
        lines.append("")
        if res["category_missing_chapters"]:
            lines.append("【講師確認】選択カテゴリが未選択の章：" + "、".join(f"第{n}章" for n in res["category_missing_chapters"]))
        lines.append("誤字脱字は未判定。")
        return "\n".join(lines)

    lines.append("# 事前課題② 機械チェック")
    for msg in res["needs_instructor_review"]:
        lines.append(f"- 【講師確認】{msg}")
    d = res["data"]
    if d:
        lines.append("")
        shown = "未確定" if d["score"] is None else d["score"]
        lines.append(f"## データの正しさ：{shown} / {d['max_score']}")
        lines.append("| 表 | 点 | 一致 | 不一致 | 未記入 | 読めない | 照合なし |")
        lines.append("|---|---|---|---|---|---|---|")
        for b in d["blocks"]:
            c = b["counts"]
            score = "未判定" if b["score"] is None else b["score"]
            lines.append(f"| {b['label']} | {score} | {c['ok']} | {c['ng']} | {c['blank']} | {c['unreadable']} | {c['skip']} |")
        for b in d["blocks"]:
            for m in b["mismatches"][:20]:
                where = m.get("cell") or m.get("name") or ""
                extra = f"（提出 {m.get('submitted')} / 正解 {m.get('expected')}）" if "expected" in m else ""
                lines.append(f"- {b['label']}：{m['what']} {m.get('name', '')} {m.get('metric', '')} {where}{extra}")
    t = res["text"]
    if t:
        lines.append("")
        lines.append("## 文章欄の形式条件（内容の評価は別）")
        for a in t["analysis"]:
            lines.append(f"- {a['item']}：{a['chars']}字 {'OK' if a['format_ok'] else '200字未満'}")
        log = t["ai_log"]
        lines.append(f"- AIモデル：{'記入あり' if log['model_ok'] else '未記入'} / プロンプト {log['prompt_chars']}字 / 要約 {log['summary_chars']}字")
        lines.append(f"- AI回答への補足・修正：{t['fixes']['complete_rows']}件（形式上の上限 {t['fixes']['max_by_format']}点）")
        lines.append(f"- 自分の気付きの追記：{t['additions']['complete_rows']}件（形式上の上限 {t['additions']['max_by_format']}点）")
    return "\n".join(lines)


# =====================================================================
# 8. コマンド
# =====================================================================
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="2027ウェブ解析士 事前課題レポートの機械チェック")
    sub = p.add_subparsers(dest="cmd", required=True)

    k = sub.add_parser("key-template", help="正解データ(JSON)のひな形を出力する")
    k.add_argument("--main", nargs=2, required=True, metavar=("開始", "終了"))
    k.add_argument("--compare1", nargs=2, required=True, metavar=("開始", "終了"))
    k.add_argument("--compare2", nargs=2, required=True, metavar=("開始", "終了"))
    k.add_argument("--property", default="")

    f = sub.add_parser("fetch-key", help="GA4 Data API から正解データ(JSON)を作る")
    f.add_argument("--property", required=True, help="GA4 プロパティID（数字）")
    f.add_argument("--main", nargs=2, required=True, metavar=("開始", "終了"), help="計測期間 例: 2026-11-01 2026-11-30")
    f.add_argument("--compare1", nargs=2, required=True, metavar=("開始", "終了"), help="比較期間①")
    f.add_argument("--compare2", nargs=2, required=True, metavar=("開始", "終了"), help="比較期間②")
    f.add_argument("--out", required=True, help="書き出すファイル 例: key.json")
    f.add_argument("--with-returning", action="store_true",
                   help="リピーター数を『新規/リピーター』区分から入れる（画面の値との一致は未検証。付けなければ null）")

    c1 = sub.add_parser("check1", help="事前課題①の形式チェック")
    c2 = sub.add_parser("check2", help="事前課題②の数値照合と形式チェック")
    c2.add_argument("--key", required=True, help="正解データ(JSON)。無い場合は実行しない")
    for c in (c1, c2):
        c.add_argument("files", nargs="+", help="提出ファイル(.xlsx)。複数指定できる")
        c.add_argument("--md", action="store_true", help="Markdown で出力する（既定は JSON）")
        c.add_argument("--out", help="結果を書き出すフォルダ。<元の名前>.check.json と .check.md を作る")

    args = p.parse_args(argv)
    if args.cmd == "key-template":
        res = key_template(args.main, args.compare1, args.compare2, args.property)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    if args.cmd == "fetch-key":
        periods = {"main": args.main, "compare1": args.compare1, "compare2": args.compare2}
        res = fetch_key(make_ga4_runner(args.property), periods, args.property, args.with_returning)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(res, fh, ensure_ascii=False, indent=2)
        print(f"{args.out} を書き出した。GA4 の画面の値と1回見比べてから使うこと。")
        return 0

    key = None
    if args.cmd == "check2":
        with open(args.key, encoding="utf-8") as f:
            key = json.load(f)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
    failed = 0
    for path in args.files:
        try:
            res = check_report1(path) if args.cmd == "check1" else check_report2(path, key)
        except Exception as e:  # 壊れたファイルなど。止めずに次へ進み、最後に終了コード 1 を返す。
            print(f"[読めない] {path}: {e}", file=sys.stderr)
            failed += 1
            continue
        res["file"] = os.path.basename(path)
        as_json = json.dumps(res, ensure_ascii=False, indent=2, default=str)
        if args.out:
            base = os.path.join(args.out, os.path.splitext(os.path.basename(path))[0])
            with open(base + ".check.json", "w", encoding="utf-8") as f:
                f.write(as_json)
            with open(base + ".check.md", "w", encoding="utf-8") as f:
                f.write(to_markdown(res))
            print(f"{os.path.basename(path)} → {base}.check.json")
        else:
            print(to_markdown(res) if args.md else as_json)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
