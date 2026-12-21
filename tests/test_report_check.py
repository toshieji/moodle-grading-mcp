#!/usr/bin/env python3
"""report_check.py の検証。依存は openpyxl のみ（python tests/test_report_check.py）。

ここで使う数値・文章はすべてテスト用に作った架空のもの。実在のサイトや受講生の
データではなく、採点結果として使ってはならない。
ひな形そのものはリポジトリに入れず、同じ並びのブックをテスト内で作る。
失敗すると終了コード 1。
"""
from __future__ import annotations

import datetime as dt
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import report_check as rc  # noqa: E402

FAILED: list[str] = []


def check(cond: bool, label: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + label)
    if not cond:
        FAILED.append(label)


# ---------------- テスト用の架空データ ----------------
def fake_key() -> dict:
    """架空の正解データ（テスト専用）。"""
    def row6(names, vals):
        return dict(zip(names, vals))

    m = rc.BLOCK_METRICS
    key = {
        "property": "TEST-ONLY",
        "periods": {"main": ["2026-11-01", "2026-11-30"],
                    "compare1": ["2026-10-01", "2026-10-31"],
                    "compare2": ["2025-11-01", "2025-11-30"]},
        "summary": {
            "main": row6(m["summary"], [1200, 900, 300, 83, 15000, 40]),
            "compare1": row6(m["summary"], [1100, 800, 300, 75, 14000, 35]),
            "compare2": row6(m["summary"], [1000, 700, 300, 70, 13000, 30]),
        },
        "table1": {"total": row6(m["table1"], [1200, 900, 300, 83, 15000, 40]),
                   "rows": [dict(name="Organic Search", **row6(m["table1"], [700, 500, 200, 90, 9000, 25])),
                            dict(name="Direct", **row6(m["table1"], [500, 400, 100, 73, 6000, 15]))]},
        "table2": {"total": row6(m["table2"], [1500, 0.456, 61, 15000, 40, 0.021]),
                   "rows": [dict(name="Organic Search", **row6(m["table2"], [900, 0.5, 70, 9000, 25, 0.025]))]},
        "table3": {"total": row6(m["table3"], [4000, 1150, 3.48, 83, 15000, 40]),
                   "rows": [dict(name="/", **row6(m["table3"], [1500, 800, 1.88, 40, 5000, 0]))]},
        "table4": {"total": row6(m["table4"], [1500, 1150, 900, 61, 40, 0.021]),
                   "rows": [dict(name="/", **row6(m["table4"], [800, 700, 600, 55, 20, 0.02]))]},
        "table5": {"total": row6(m["table5"], [1150, 1500, 0.456, 61, 40, 0.021]),
                   "rows": [dict(name="mobile", **row6(m["table5"], [700, 900, 0.4, 50, 15, 0.012])),
                            dict(name="desktop", **row6(m["table5"], [450, 600, 0.54, 78, 25, 0.035]))]},
    }
    return key


HEADERS = {
    "summary": ["総ユーザー数", "新規ユーザー数", "リピーター数",
                "アクティブユーザーあたりの平均エンゲージメント時間\n（分秒）", "イベント数", "キーイベント"],
    "table1": ["総ユーザー数", "新規ユーザー数", "リピーター数",
               "アクティブユーザーあたりの平均エンゲージメント時間\n（分秒）", "イベント数", "キーイベント"],
    "table2": ["セッション", "エンゲージメント率", "セッションあたりの平均エンゲージメント時間\n（分秒）",
               "イベント数", "キーイベント", "セッションキーイベント率"],
    "table3": ["表示回数", "アクティブユーザー", "アクティブユーザーあたりのビュー",
               "アクティブユーザーあたりの平均エンゲージメント時間\n（分秒）", "イベント数", "キーイベント"],
    "table4": ["セッション", "アクティブユーザー", "新規ユーザー数",
               "セッションあたりの平均エンゲージメント時間\n（分秒）", "キーイベント", "セッションキーイベント率"],
    "table5": ["アクティブユーザー", "セッション", "エンゲージメント率",
               "セッションあたりの平均エンゲージメント時間\n（分秒）", "キーイベント", "セッションキーイベント率"],
}
TITLES = {"summary": "【全体サマリー】 Google アナリティクス使用画面", "table1": "【表1】ユーザー獲得状況",
          "table2": "【表2】トラフィック獲得状況", "table3": "【表3】ページとスクリーン別",
          "table4": "【表4】ランディングページ別", "table5": "【表5】ユーザー情報（デバイスカテゴリ別）"}
LONG = "これはテスト用の架空の文章である。" * 15  # 200字を超える


def write_value(ws, row, col, metric, value):
    """正解の値を、受講生が書きそうな形でセルに入れる。"""
    kind = rc.KIND_OF[metric]
    cell = ws.cell(row=row, column=col)
    if kind == "rate":
        cell.value = f"{value * 100:.1f}%"
    elif kind == "time":
        cell.value = f"{int(value) // 60}分{int(value) % 60}秒"
    else:
        cell.value = value


def build_report2(key: dict, path: str, extra_blank_rows: int = 2) -> None:
    """ひな形②と同じ並びのブックを作り、正解どおりの値を入れる。"""
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "①データ記入"
    ws["B8"], ws["C8"] = "計測期間", "2026年11月1日～2026年11月30日"
    ws["B9"], ws["C9"] = "比較期間①", "2026年10月1日～2026年10月31日"
    ws["B10"], ws["C10"] = "比較期間②", "2025年11月1日～2025年11月30日"
    r = 12
    for block in rc.BLOCKS:
        bid = block["id"]
        ws.cell(row=r, column=1).value = TITLES[bid]
        r += 1
        for i, h in enumerate(HEADERS[bid]):
            ws.cell(row=r, column=3 + i).value = h
        r += 1
        if bid == "summary":
            rows = [("当該期間（計測期間）", key[bid]["main"]), ("比較期間①", key[bid]["compare1"]),
                    ("比較期間②", key[bid]["compare2"])]
        else:
            rows = [("総合計（下記を含む全て）" if bid != "table5" else "合計", key[bid]["total"])]
            rows += [(x["name"], x) for x in key[bid]["rows"]]
        for name, vals in rows:
            ws.cell(row=r, column=2).value = name
            for i, metric in enumerate(rc.BLOCK_METRICS[bid]):
                write_value(ws, r, 3 + i, metric, vals[metric])
            r += 1
        if bid == "summary":
            ws.cell(row=r, column=2).value = "対前月比（自動）"
            ws.cell(row=r, column=3).value = 1.09
            r += 1
        for n in range(extra_blank_rows):     # 番号だけ入った空行（ひな形の未使用行）
            ws.cell(row=r, column=1).value = n + 9
            r += 1
        r += 1

    an = wb.create_sheet("②分析・AI使用ログ")
    an["A6"], an["C6"] = "■ 仮説検証", LONG
    an["A8"], an["C8"] = "■ 原因分析", LONG
    an["A10"], an["C10"] = "■ 対策立案", "原因で考えたことについて、どんな対策があるか記載してください。"  # 案内文のまま
    an["A13"] = "【AI使用ログ】 ＊AIを必ず使用し分析すること。"
    an["A14"], an["C14"] = "使用したAIモデル/バージョン", "テスト用モデル 1.0"
    an["A16"], an["C16"] = "AIに入力したプロンプト", "テスト用の架空のプロンプトである。" * 4
    an["A18"], an["C18"] = "AI回答の要約", "短い"
    an["A21"] = "【AI回答への補足・修正】 ＊1件4点・最大20点。"
    an["A22"], an["B22"] = "No", "修正分類"
    an["A23"], an["B23"], an["C23"], an["D23"] = "1)", "事実誤り", "AIの記述", "修正と理由"
    an["A24"], an["B24"] = "2)", "分類だけ"            # 欄が欠けている行
    an["A25"] = "3)"
    an["A29"] = "【AI回答以外の自分自身の気付きを追記】  ＊1件4点・最大20点。"
    an["A30"], an["B30"] = "No", "追記内容"
    an["A31"], an["B31"], an["C31"] = "1)", "気付き1", "理由1"
    an["A32"], an["B32"], an["C32"] = "2)", "気付き2", "理由2"
    wb.save(path)


def build_report1(path: str) -> None:
    import openpyxl

    wb = openpyxl.Workbook()
    wb.active.title = "表紙"
    for n in range(1, 11):
        ws = wb.create_sheet(f"第{n}章")
        ws["B5"], ws["D5"] = "選択カテゴリ", "以下より選択してください"
        ws["C12"], ws["D12"] = "思考プロセス", "回答記入欄"
        for i in range(9):
            ws.cell(row=13 + i, column=2).value = float(i + 1)
            ws.cell(row=13 + i, column=3).value = f"項目{i + 1}"
            ws.cell(row=13 + i, column=4).value = "ここに回答を記入してください"
    wb["第1章"]["D13"] = LONG                        # 1項目・200字以上 → OK
    wb["第1章"]["D5"] = "企業（組織）の方"
    wb["第2章"]["D13"] = "短い回答"                  # 1項目・200字未満 → 不足
    wb["第3章"]["D13"] = "あ" * 120                  # 2項目の合計で 200字以上 → OK
    wb["第3章"]["D14"] = "い" * 90
    wb.save(path)


# ---------------- 小さな道具 ----------------
def test_parsers() -> None:
    print("parsers")
    check(rc.parse_count("1,234") == 1234, "count: カンマ区切り")
    check(rc.parse_count("１２３４件") == 1234, "count: 全角と単位")
    check(rc.parse_count("約千") is None, "count: 読めない文字列は None")
    check(rc.parse_rate("45.6%") == 45.6, "rate: 文字列の％")
    check(round(rc.parse_rate(0.456, "0.0%"), 1) == 45.6, "rate: ％表示の数値セル")
    check(round(rc.parse_rate(0.456), 1) == 45.6, "rate: 1以下の数値は比とみなす")
    check(rc.parse_rate(45.6) == 45.6, "rate: 1を超える数値は％とみなす")
    check(rc.parse_time("1分23秒") == 83, "time: 分秒")
    check(rc.parse_time("1:23") == 83, "time: m:ss")
    check(rc.parse_time("0:01:23") == 83, "time: h:mm:ss")
    check(rc.parse_time(dt.time(0, 1, 23)) == 83, "time: Excel の時刻セル")
    check(rc.parse_time("83秒") == 83 and rc.parse_time(83) == 83, "time: 秒")
    check(rc.parse_period("2026年11月1日～2026年11月30日") == ["2026-11-01", "2026-11-30"], "period: 和式")
    check(rc.parse_period("2026/11/1 - 2026/11/30") == ["2026-11-01", "2026-11-30"], "period: スラッシュ")
    check(rc.count_chars("あ い\nう") == 3, "count_chars: 空白と改行は数えない")


def test_compare_value() -> None:
    print("compare_value")
    check(rc.compare_value("count", "1,200", 1200)[0] == "ok", "count: 一致")
    check(rc.compare_value("count", 1201, 1200)[0] == "ng", "count: 1件ずれは不一致")
    check(rc.compare_value("rate", "45.6%", 0.4561)[0] == "ok", "rate: 小数第1位で一致")
    check(rc.compare_value("rate", "45.7%", 0.4561)[0] == "ng", "rate: 小数第1位が違えば不一致")
    check(rc.compare_value("time", "1分24秒", 83)[0] == "ok", "time: ±1秒は一致")
    check(rc.compare_value("time", "1分25秒", 83)[0] == "ng", "time: 2秒ずれは不一致")
    check(rc.compare_value("time", dt.time(1, 23, 0), 83)[0] == "ok", "time: 1:23 を時:分で保存した場合を救う")
    check(rc.compare_value("count", None, 5)[0] == "blank", "未記入")
    check(rc.compare_value("count", "不明", 5)[0] == "unreadable", "読み取れない")
    check(rc.compare_value("count", 5, None)[0] == "skip", "正解が null なら照合しない")


# ---------------- 事前課題② ----------------
def test_report2_all_correct(tmp: str) -> None:
    print("report2: 正解どおり")
    key = fake_key()
    path = os.path.join(tmp, "r2_ok.xlsx")
    build_report2(key, path)
    res = rc.check_report2(path, key)
    d = res["data"]
    check(d["score"] == 30, f"データの正しさ 30点（実際 {d['score']}）")
    check(all(b["errors"] == 0 for b in d["blocks"]), "不一致なし")
    check(d["period_mismatch"] == [], "期間が一致")
    t = res["text"]
    check([a["format_ok"] for a in t["analysis"]] == [True, True, False], "案内文のままの欄は未記入扱い")
    check(t["analysis_max_by_format"] == 20, "解釈の形式上の上限 20点")
    check(t["ai_log"]["model_ok"] and t["ai_log"]["prompt_ok"] and not t["ai_log"]["summary_ok"], "AI使用ログの条件")
    check(t["fixes"]["complete_rows"] == 1 and t["fixes"]["partial_rows"] == ["2)"], "補足・修正：全欄そろった行だけ数える")
    check(t["additions"]["complete_rows"] == 2 and t["additions"]["max_by_format"] == 8, "追記 2件 → 上限 8点")
    check(res["needs_instructor_review"] == [], "講師確認の指摘なし")
    md = rc.to_markdown(res)
    check("データの正しさ：30 / 30" in md, "Markdown 出力")


def test_report2_errors(tmp: str) -> None:
    print("report2: 誤りを含む")
    import openpyxl

    key = fake_key()
    path = os.path.join(tmp, "r2_ng.xlsx")
    build_report2(key, path)
    wb = openpyxl.load_workbook(path)
    ws = wb["①データ記入"]
    ws["C8"] = "2026年11月1日～2026年11月29日"         # 期間ちがい
    cells = {c.value: c for row in ws.iter_rows() for c in row if isinstance(c.value, str)}
    r_main = cells["当該期間（計測期間）"].row
    ws.cell(row=r_main, column=3).value = 1199          # 全体サマリー：1件不一致
    ws.cell(row=r_main, column=4).value = None          # 全体サマリー：1件未記入
    r_direct = cells["Direct"].row
    ws.delete_rows(r_direct)                            # 表1：1行抜け
    mobile = [c for row in ws.iter_rows(min_col=2, max_col=2) for c in row if c.value == "mobile"][0]
    mobile.value = "tablet"                             # 表5：正解にない行（mobile も抜ける）
    wb.save(path)

    res = rc.check_report2(path, key)
    by = {b["id"]: b for b in res["data"]["blocks"]}
    check(by["summary"]["score"] == 3, f"全体サマリー 5-2=3点（実際 {by['summary']['score']}）")
    check(by["table1"]["score"] == 4, f"表1 行抜け1件で4点（実際 {by['table1']['score']}）")
    check(by["table5"]["score"] == 5 and by["table5"]["not_deducted"] == 2, "表5 の不一致は減点せず講師確認に回す")
    check(any("表5" in m for m in res["needs_instructor_review"]), "表5 の不一致が講師確認に出る")
    check(by["table2"]["score"] == 5, "他の表は満点のまま")
    check(res["data"]["period_mismatch"][0]["period"] == "main", "期間ちがいを検出")
    check(res["data"]["score"] is None and res["data"]["score_reference"] == 27, "期間ちがいなら点数は未確定（参考値だけ残す）")
    check(any("期間" in m for m in res["needs_instructor_review"]), "期間ちがいは講師確認に回る")
    check("未確定" in rc.to_markdown(res), "Markdown に未確定と出る")


def test_report2_rank(tmp: str) -> None:
    print("report2: 順位")
    import openpyxl

    def swap_table1(key, name):
        path = os.path.join(tmp, name)
        build_report2(key, path)
        wb = openpyxl.load_workbook(path)
        ws = wb["①データ記入"]
        a = [c for row in ws.iter_rows(min_col=2, max_col=2) for c in row if c.value == "Organic Search"][0].row
        for col in range(2, 9):                         # 表1 の1位と2位を行ごと入れ替える
            x, y = ws.cell(row=a, column=col), ws.cell(row=a + 1, column=col)
            x.value, y.value = y.value, x.value
        wb.save(path)
        return {b["id"]: b for b in rc.check_report2(path, key)["data"]["blocks"]}["table1"]

    b = swap_table1(fake_key(), "r2_rank.xlsx")
    check(b["score"] == 4 and b["mismatches"][0]["what"] == "順位が違う", "順位の入れ替わりは1件")
    tie = fake_key()
    tie["table1"]["rows"][1]["totalUsers"] = 700        # 主指標が同数
    check(swap_table1(tie, "r2_tie.xlsx")["score"] == 5, "同数なら順位が入れ替わっていても一致")


def test_report2_blank_and_nullkey(tmp: str) -> None:
    print("report2: 空のひな形・null の正解")
    import openpyxl

    key = fake_key()
    path = os.path.join(tmp, "r2_blank.xlsx")
    build_report2(key, path)
    wb = openpyxl.load_workbook(path)
    ws = wb["①データ記入"]
    for row in ws.iter_rows(min_col=3):                 # C列より右の数値をすべて消す
        for c in row:
            if c.row > 12 and not (isinstance(c.value, str) and c.value in sum(HEADERS.values(), [])):
                c.value = None
    for row in ws.iter_rows(min_col=2, max_col=2):      # ディメンション名も消す（合計・期間の行は残す）
        for c in row:
            if c.value in ("Organic Search", "Direct", "/", "mobile", "desktop"):
                c.value = None
    wb.save(path)
    res = rc.check_report2(path, key)
    check(res["data"]["score"] == 0, f"未記入なら 0点（実際 {res['data']['score']}）")

    key2 = fake_key()
    for metric in key2["summary"]["main"]:
        key2["summary"]["main"][metric] = None          # 正解が取れていない値
    path2 = os.path.join(tmp, "r2_ok2.xlsx")
    build_report2(fake_key(), path2)
    res2 = rc.check_report2(path2, key2)
    by = {b["id"]: b for b in res2["data"]["blocks"]}
    check(by["summary"]["counts"]["skip"] == 6 and by["summary"]["score"] == 5, "null の正解は照合せず、減点もしない")
    check(any("null" in m for m in res2["needs_instructor_review"]), "照合していない値は講師確認に回る")


# ---------------- 事前課題① ----------------
def test_report1(tmp: str) -> None:
    print("report1")
    path = os.path.join(tmp, "r1.xlsx")
    build_report1(path)
    res = rc.check_report1(path)
    ch = {c["chapter"]: c for c in res["chapters"]}
    check(ch[1]["format_ok"] and ch[1]["items_filled"] == 1, "第1章：1項目・200字以上 → OK")
    check(ch[1]["category"] == "企業（組織）の方", "選択カテゴリを読む")
    check(not ch[2]["format_ok"] and ch[2]["items_filled"] == 1, "第2章：200字未満 → 不足")
    check(ch[3]["format_ok"] and ch[3]["chars"] == 210, "第3章：複数項目の合計で数える")
    check(ch[4]["items_filled"] == 0 and ch[4]["category"] is None, "第4章：案内文のままは未記入")
    check(ch[4]["items_found"] == 9, "回答欄を9つ見つける")
    check(res["format_ok_chapters"] == 2, "形式条件を満たす章は 2")
    check(res["category_missing_chapters"] == list(range(2, 11)), "立場が未選択の章を挙げる")


def test_key_template() -> None:
    print("key-template")
    k = rc.key_template(["2026-11-01", "2026-11-30"], ["2026-10-01", "2026-10-31"], ["2025-11-01", "2025-11-30"])
    check(set(k["summary"]) == {"main", "compare1", "compare2"}, "全体サマリーは3期間")
    check(all(v is None for v in k["table2"]["total"].values()), "値は null で出す（仮の数値を入れない）")
    check(k["table5"]["_dimension"] == "deviceCategory", "ディメンション名を添える")
    for bid, metrics in rc.BLOCK_METRICS.items():
        check([rc.COL[rc.header_key(h)][0] for h in HEADERS[bid]] == metrics, f"{bid}: 列見出しと指標名の対応")


# ---------------- fetch-key（GA4 には接続しない。架空の値を返す関数で確かめる） ----------------
def fake_runner(calls: list):
    """GA4 の代わりに架空の値を返す run_report。呼ばれ方を calls に記録する。"""
    def run_report(dimensions, metrics, start, end, order=None, limit=None):
        calls.append({"dimensions": dimensions, "metrics": metrics, "start": start, "end": end,
                      "order": order, "limit": limit})
        if "newVsReturning" in dimensions:
            if len(dimensions) == 1:
                return [{"names": ["new"], "totalUsers": 900.0}, {"names": ["returning"], "totalUsers": 300.0}]
            return [{"names": ["Organic Search", "returning"], "totalUsers": 200.0},
                    {"names": ["Organic Search", "new"], "totalUsers": 500.0},
                    {"names": ["Direct", "returning"], "totalUsers": 100.0}]
        base = {"totalUsers": 1200.0, "newUsers": 900.0, "activeUsers": 1150.0, "userEngagementDuration": 95450.0,
                "eventCount": 15000.0, "keyEvents": 40.0, "sessions": 1500.0, "engagementRate": 0.456,
                "sessionKeyEventRate": 0.021, "screenPageViews": 4000.0, "screenPageViewsPerUser": 3.478}
        row = {m: base[m] for m in metrics}
        if not dimensions:
            return [dict(names=[], **row)]
        return [dict(names=["A"], **row), dict(names=["B"], **row)]
    return run_report


def test_fetch_key() -> None:
    print("fetch-key")
    periods = {"main": ["2026-11-01", "2026-11-30"], "compare1": ["2026-10-01", "2026-10-31"],
               "compare2": ["2025-11-01", "2025-11-30"]}
    calls: list = []
    key = rc.fetch_key(fake_runner(calls), periods, "TEST-ONLY")
    check(key["summary"]["main"]["totalUsers"] == 1200 and isinstance(key["summary"]["main"]["totalUsers"], int), "件数は整数にする")
    check(key["summary"]["main"]["avgEngagementTimePerActiveUser"] == 83.0, "平均エンゲージメント時間＝合計時間÷アクティブユーザー")
    check(key["table2"]["total"]["avgEngagementTimePerSession"] == 63.6, "セッションあたり＝合計時間÷セッション")
    check(key["summary"]["main"]["returningUsers"] is None, "リピーター数は指定が無ければ null")
    check([r["name"] for r in key["table1"]["rows"]] == ["A", "B"], "表の行は API の並び順のまま")
    check(all(list(key[b]["total"]) == rc.BLOCK_METRICS[b] for b in rc.BLOCK_METRICS if b != "summary"), "列はひな形と同じ並び")
    t4 = [c for c in calls if c["dimensions"] == ["landingPagePlusQueryString"]][0]
    check(t4["order"] == "sessions" and t4["limit"] == 10, "表4 はセッションの多い順に10行")
    check({(c["start"], c["end"]) for c in calls if c["dimensions"]} == {("2026-11-01", "2026-11-30")}, "表は計測期間で取る")
    check(len(calls) == 3 + 5 * 2, f"API の呼び出しは13回（実際 {len(calls)}）")

    key2 = rc.fetch_key(fake_runner([]), periods, "TEST-ONLY", with_returning=True)
    check(key2["summary"]["main"]["returningUsers"] == 300, "--with-returning：全体のリピーター数")
    k3 = rc.fetch_key(lambda d, m, s, e, order=None, limit=None:
                      [{"names": ["Organic Search"], **{x: 1.0 for x in m}}] if d and "newVsReturning" not in d
                      else fake_runner([])(d, m, s, e, order, limit), periods, "TEST-ONLY", with_returning=True)
    check(k3["table1"]["rows"][0]["returningUsers"] == 200, "--with-returning：チャネル別のリピーター数")

    # 作った正解データで、そのまま照合できること（形が check2 と合っている）
    res = rc.compare_data({"periods": {k: list(v) for k, v in periods.items()}, "blocks": {}}, key)
    check(res["period_mismatch"] == [], "fetch-key の出力を check2 が読める")

    try:
        req = rc.build_request("123", ["deviceCategory"], ["activeUsers"], "2026-11-01", "2026-11-30", "activeUsers", 5)
        check(req.property == "properties/123" and req.limit == 5 and req.order_bys[0].desc
              and req.order_bys[0].metric.metric_name == "activeUsers", "API への依頼の形（送信はしない）")
    except ImportError:
        print("  skip google-analytics-data が無いので依頼の形の確認は飛ばす")


if __name__ == "__main__":
    test_parsers()
    test_compare_value()
    test_key_template()
    test_fetch_key()
    with tempfile.TemporaryDirectory() as tmp:
        test_report2_all_correct(tmp)
        test_report2_errors(tmp)
        test_report2_rank(tmp)
        test_report2_blank_and_nullkey(tmp)
        test_report1(tmp)
    print()
    if FAILED:
        print(f"FAILED: {len(FAILED)}")
        for f in FAILED:
            print("  - " + f)
        sys.exit(1)
    print("all ok")
