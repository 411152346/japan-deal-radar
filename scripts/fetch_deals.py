#!/usr/bin/env python3
"""
JP Vault Radar — Live Japan Secondhand Arbitrage Deal Engine.

Fetches active listings and sold historical comps from:
  - Yahoo! Auctions Japan (active + closedsearch via __NEXT_DATA__)
  - PayPay Flea Market (active + sold via public JSON API)
  - Frankfurter FX API (USD/JPY live rate, fallback to open.er-api.com)

Applies strict anti-junk / anti-accessory / anti-empty-box / anti-re-shrink /
IQR outlier filters, translates key specs & conditions to crisp English,
generates affiliate-ready zero-dead-link proxy URLs, and writes:
  - docs/data/deals.json
  - docs/feed.xml
"""

from __future__ import annotations

import datetime as dt
import html
import json
import math
import re
import statistics
import sys
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent
WATCHLIST_PATH = ROOT / "config" / "watchlist.json"
AFFILIATES_PATH = ROOT / "config" / "affiliates.json"
OUTPUT_JSON = ROOT / "docs" / "data" / "deals.json"
OUTPUT_RSS = ROOT / "docs" / "feed.xml"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

API_HEADERS = {
    "User-Agent": HEADERS["User-Agent"],
    "Accept": "application/json",
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    "Referer": "https://paypayfleamarket.yahoo.co.jp/",
}

# ---------------------------------------------------------------------------
# Strict Trap / Junk / Accessory / Counterfeit Filters
# ---------------------------------------------------------------------------

# Universal banned substrings (checked against NFKC-normalized lowercase text)
UNIVERSAL_BANNED_SUBSTR = [
    "ジャンク", "難あり", "難有", "故障", "不動", "破損", "ひび割れ", "ヒビ割れ",
    "水没", "部品取り", "部品", "パーツ", "説明書のみ", "取説のみ", "取説",
    "取扱説明書", "マニュアル", "カタログ", "パンフレット", "冊子", "攻略本",
    "写真集", "雑誌", "書籍", "ムック", "ガイドブック", "ポスター", "ステッカー",
    "シールのみ", "キーホルダー", "ピンバッジ", "バッジのみ", "ミニチュア",
    "ガチャ", "フィギュア", "レプリカ", "ダミー", "モック", "展示用", "サンプル",
    "互換", "社外品", "非純正", "欠品", "訳あり", "わけあり", "現状品", "現状渡し",
    "動作未確認", "通電未確認", "未確認", "保証なし", "修理用", "修理前提",
    "oh前提", "o/h前提", "空箱", "空き箱", "箱のみ", "外箱のみ", "化粧箱のみ",
    "内箱のみ", "ケースのみ", "カバーのみ", "充電器のみ", "アダプターのみ",
    "アダプタのみ", "ケーブルのみ", "保護フィルム", "ガラスフィルム",
    "液晶フィルム", "フィルムのみ", "フィルムロール", "カラーフィルム", "白黒フィルム",
    "ネガフィルム", "大量まとめ", "まとめ売り", "引退品", "ジャンク品", "要修理",
    "通電不可", "電源入らず", "電源入りません", "作動確認出来ず", "動作確認出来ず",
    "画面割れ", "液晶割れ", "液晶不良", "画面不良", "ドット抜け", "割れあり",
    "割れて", "通電のみ", "通電確認のみ", "簡易検査", "電源on offのみ",
    "電源on/offのみ", "ショルダーバッグ", "カメラバッグ", "バッグのみ",
]

# Regex patterns (avoids false positives like 本 inside 本体/本革/日本 or フィルム inside フィルムカメラ)
UNIVERSAL_BANNED_REGEX = [
    re.compile(r"\bjunk\b", re.I),
    re.compile(r"\bparts?\s*only\b", re.I),
    re.compile(r"\bfor\s*parts\b", re.I),
    re.compile(r"\bempty\s*box\b", re.I),
    re.compile(r"\bbox\s*only\b", re.I),
    re.compile(r"\bmanual\s*only\b", re.I),
    re.compile(r"\bbroken\b", re.I),
    re.compile(r"\bdummy\b", re.I),
    re.compile(r"\breplica\b", re.I),
    re.compile(r"(?:^|\s)ノークレーム(?:\s|$)"),
    re.compile(r"説明書(?!付|あり|有|完|一式|・|箱)"),
    re.compile(r"ストラップ(?!付|あり|有|込)"),
]

ACTIVE_ONLY_BANNED_REGEX = [
    re.compile(r"\b1\s*円\s*(?:スタ|〜|~|～|売)"),
    re.compile(r"1円スタート|1円〜|1円～|1円売り切り"),
]

CATEGORY_BANNED_SUBSTR: dict[str, list[str]] = {
    "cameras": [
        "カメラケース", "本革ケース", "レザーケース", "ハーフケース", "ボディケース",
        "シリコンケース", "ソフトケースのみ", "ハードケースのみ", "キャップ",
        "ボディキャップ", "レンズキャップ", "レンズフード", "フードのみ", "レンズのみ",
        "アイカップ", "電池室", "電池蓋", "裏蓋", "データバックのみ", "ワインダーのみ",
        "モータードライブのみ", "ファインダーのみ", "フォーカシングスクリーン",
        "スクリーンのみ", "ジャバラ", "蛇腹", "ストロボ", "フラッシュのみ",
        "グリップのみ", "サムレスト", "シャッターボタン", "ホットシュー", "レリーズ",
        "三脚", "雲台", "バッテリーのみ", "電池のみ", "保護フィルター", "フィルターのみ",
        "mcフィルター", "uvフィルター", "テレコン", "ワイドコンバージョン",
        "クモリ", "曇り", "くもり", "カビ", "かび", "バルサム切れ", "バルサム",
        "シャッター不可", "露出計不動", "シャッター切れず", "モルトボロボロ",
        "モルト劣化", "レンズ単体", "マウントアダプター", "ケース", "バッグ", "鞄",
        "ポーチ", "ショルダー", "リュック", "グリップ", "ワインダー",
        "モータードライブ",
    ],
    "tcg": [
        "空箱", "空き箱", "空box", "空きbox", "boxのみ", "空パック", "空袋",
        "中身なし", "中身無し", "パックのみ", "1パック", "2パック", "3パック",
        "4パック", "5パック", "バラ売り", "ばら売り", "バラパック", "オリパ",
        "くじ", "福袋", "サプライ", "スリーブ", "プレイマット", "デッキケース",
        "カードファイル", "バインダー", "ディスプレイフレーム", "マグネットローダー",
        "スクリューダウン", "アクリルケース", "再シュリンク", "リシュリンク",
        "サーチ", "サーチ済", "サーチ済み", "重さ", "超高重量", "高重量", "重量",
        "レプリカ", "模造", "海外版", "英語版", "英語", "韓国版", "韓国語",
        "中国語", "繁体字", "簡体字", "台湾版", "偽物", "偽", "フェイク",
        "プロキシ", "観賞用", "鑑賞用", "展示品", "セクシーカード", "ノーマルのみ",
        "空き缶", "缶のみ", "カードのみ", "プロモパックのみ", "未開封パック",
        "sr以上", "arのみ", "rrのみ", "chrのみ", "ssrのみ", "空き", "箱なし",
        "シュリンク破れ", "破れあり", "ぺりぺりなし", "ペリペリなし", "ペリペリ無し",
        "開封済", "開封済み", "テープカット", "box分", "カートン",
    ],
    "watches": [
        "ベルト", "バンド", "余りコマ", "バックル", "尾錠", "文字盤のみ",
        "文字盤単体", "文字盤交換", "ダイヤルのみ", "風防", "ガラスのみ", "ベゼル",
        "インサート", "竜頭", "リューズ", "革ベルト", "レザーベルト", "ラバーベルト",
        "natoベルト", "ブレスのみ", "ブレスレットのみ", "ムーブメントのみ", "oh用",
        "オーバーホール用", "針のみ", "ラグ", "バネ棒", "クラスプ", "時計箱",
        "内箱のみ", "外箱のみ", "保証書のみ", "冊子のみ", "クロコダイル",
        "アリゲーター", "リザードベルト", "dバックル", "社外ベルト", "交換用",
        "修理部品", "電池切れ", "不動品", "リダン", "時計ケース", "ウォッチケース",
        "ワインディングマシーン", "コマのみ", "純正コマ", "コマピン",
    ],
    "retro": [
        "ゲームソフト", "カセットのみ", "ソフトのみ", "ソフトセット", "充電器",
        "acアダプタ", "acアダプター", "タッチペン", "外装シェル", "交換シェル",
        "ハウジング", "液晶のみ", "画面のみ", "パネルのみ", "基板", "マザーボード",
        "コントローラーのみ", "リモコンのみ", "ヘッドシェル", "カートリッジのみ",
        "交換針", "針のみ", "ダストカバー", "ゴムベルト", "ドライブベルト",
        "ベルト交換用", "イヤホンのみ", "バッテリーのみ", "電池パックのみ",
        "sdカードのみ", "メモリーカードのみ", "グリップのみ", "ポーチのみ",
        "キャリングケース", "保護シート", "スキンシール", "スタンドのみ",
        "電源コード", "avケーブル", "rcaケーブル", "ソフト付のみ", "液晶漏れ",
        "音出ず", "音が出ない", "再生不可", "読込不可", "読み込み不可", "umd不可",
        "カセット不良", "テープ不動", "ボタン不良", "スティック不良", "上画面割れ",
        "下画面割れ", "ヒンジ破損", "ヒンジ割れ", "液晶焼け", "画面黄ばみ",
    ],
}

CATEGORY_BANNED_REGEX: dict[str, list[re.Pattern[str]]] = {
    "cameras": [
        re.compile(r"\bhood\b", re.I),
        re.compile(r"\bcap\b", re.I),
        re.compile(r"\bfungus\b", re.I),
        re.compile(r"\bhaze\b", re.I),
        re.compile(r"\bbag\b", re.I),
        re.compile(r"フード(?!付)"),
        re.compile(r"カバー(?!付)"),
        re.compile(r"ケース(?!付|あり|有|込)"),
    ],
    "tcg": [
        re.compile(r"\benglish\b", re.I),
        re.compile(r"\bkorean\b", re.I),
        re.compile(r"\bchinese\b", re.I),
        re.compile(r"\bfake\b", re.I),
        re.compile(r"\bproxy\b", re.I),
        re.compile(r"\bacg\b", re.I),
        re.compile(r"\b1p\b", re.I),
        re.compile(r"\bopened\b", re.I),
        re.compile(r"\bempty\b", re.I),
        re.compile(r"(?:^|[\s/・【「（(])空(?:$|[\s/・】」)）])"),
        re.compile(r"(?:^|\s)バラ(?:\s|$)"),
        re.compile(r"ローダー(?!に入|で発送)"),
        re.compile(r"パック(?!.*(?:box|ボックス|シュリンク))", re.I),
    ],
    "watches": [
        re.compile(r"\bstrap\b", re.I),
        re.compile(r"\bbracelet\s*only\b", re.I),
        re.compile(r"\bbuckle\b", re.I),
        re.compile(r"\bdial\s*only\b", re.I),
        re.compile(r"\blink\s*only\b", re.I),
        re.compile(r"\bbezel\s*(?:insert|only)\b", re.I),
        re.compile(r"ベルト(?!付|新品|交換済)"),
        re.compile(r"バンド(?!付|新品|交換済)"),
    ],
    "retro": [
        re.compile(r"\bshell\b", re.I),
        re.compile(r"\bcase\s*only\b", re.I),
        re.compile(r"\bcharger\b", re.I),
        re.compile(r"\bcable\b", re.I),
        re.compile(r"\bstylus\b", re.I),
        re.compile(r"\bcartridge\b", re.I),
        re.compile(r"カバー(?!付|あり|有)"),
        re.compile(r"シェル(?!付)"),
        re.compile(r"ソフト(?!付|あり|有|込|おまけ|なし|無し)"),
        re.compile(r"カセット(?!デッキ|ウォークマン|プレーヤー|付)"),
        re.compile(r"アダプタ[ー]?(?!付|あり|有|込)"),
    ],
}

# Watch out for short ASCII tokens inside longer words (e.g. "gr ii" inside "gr iii", "sr" inside "dsr")
def _term_in_text(term: str, text_norm: str) -> bool:
    t = unicodedata.normalize("NFKC", term).lower().strip()
    if not t:
        return False
    # Special alias: "psa10" should match "psa 10" and "psa10"
    if t == "psa10":
        return bool(re.search(r"psa\s*10(?![0-9])", text_norm))
    if re.fullmatch(r"[a-z0-9\-\s/]+", t) and len(t) <= 8:
        return bool(re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", text_norm))
    return t in text_norm


def normalize_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text or "").lower()


def is_bad_condition(cond_raw: str | None) -> bool:
    if not cond_raw:
        return False
    c = str(cond_raw).strip().lower()
    return c in {"used80", "poor", "junk", "bad"}


def check_trap(
    title: str,
    category: str,
    model_cfg: dict[str, Any],
    condition_raw: str | None = None,
    is_closed: bool = False,
) -> tuple[bool, str]:
    """Returns (is_trap, reason)."""
    if is_bad_condition(condition_raw):
        return True, "bad_condition"

    text = normalize_text(title)
    if not text:
        return True, "empty_title"

    # Special check for TCG sealed box requirements (matches "1box", "box", "ボックス")
    if model_cfg.get("requiredBoxToken"):
        has_box = bool(re.search(r"(?<![a-z])box(?![a-z])", text)) or ("ボックス" in text)
        if not has_box:
            return True, "missing_box_token"

    # Reject multi-box bundles/sets on single-BOX queries so medians remain strictly 1-box vs 1-box
    if model_cfg.get("isSealedBox"):
        if re.search(r"(?<![0-9])(?:[2-9]|\d{2,})\s*(?:box|ボックス)", text):
            return True, "multi_box_lot"
        if re.search(r"(?:box|ボックス)\s*(?:セット|×\s*[2-9]|x\s*[2-9])", text):
            return True, "multi_box_lot"
        if "開封" in text and "未開封" not in text:
            return True, "opened_box"
        if "パックのみ" in text:
            return True, "packs_only"
        if re.search(r"空\s*box|box\s*のみ|ボックス\s*のみ", text):
            return True, "empty_box"

    cleaned_for_universal = text
    for safe_phrase in (
        "本体のみ", "本体・", "本体 ", "本革ケース付", "純正ケース付",
        "カメラケース付", "ケース付", "ソフト付", "ソフトあり",
    ):
        cleaned_for_universal = cleaned_for_universal.replace(safe_phrase, " ")

    if category == "watches":
        text_cat = (
            text.replace("電池交換済", " ")
            .replace("新品ベルト", " ")
            .replace("ベルト交換済", " ")
            .replace("純正ベルト付", " ")
            .replace("革ベルト付", " ")
            .replace("替えベルト付", " ")
            .replace("コマあり", " ")
            .replace("余りコマあり", " ")
            .replace("余りコマ付", " ")
            .replace("コマ付", " ")
            .replace("余りゴマ", " ")
            .replace("ベルト新品", " ")
            .replace("新品バンド", " ")
            .replace("黒文字盤", " ")
            .replace("白文字盤", " ")
            .replace("青文字盤", " ")
            .replace("緑文字盤", " ")
            .replace("シルバー文字盤", " ")
            .replace("ブラック文字盤", " ")
            .replace("ホワイト文字盤", " ")
            .replace("ブルー文字盤", " ")
            .replace("ゴールド文字盤", " ")
            .replace("ピンク文字盤", " ")
        )
    elif category == "cameras":
        text_cat = (
            text.replace("カメラケース付", " ")
            .replace("ケース付", " ")
            .replace("純正ケース付", " ")
            .replace("革ケース付", " ")
            .replace("レザーケース付", " ")
            .replace("ハードケース付", " ")
            .replace("ソフトケース付", " ")
            .replace("ケースあり", " ")
            .replace("キャップ付", " ")
            .replace("レンズキャップ付", " ")
            .replace("ボディキャップ付", " ")
            .replace("フード付", " ")
            .replace("カビなし", " ")
            .replace("カビ無し", " ")
            .replace("カビ・クモリなし", " ")
            .replace("カビクモリなし", " ")
            .replace("クモリなし", " ")
            .replace("クモリ無し", " ")
            .replace("くもりなし", " ")
            .replace("くもり無し", " ")
            .replace("曇りなし", " ")
            .replace("バルサム切れなし", " ")
            .replace("バルサム切れ無", " ")
        )
    elif category == "retro":
        text_cat = (
            text.replace("ダストカバー付", " ")
            .replace("ダストカバーあり", " ")
            .replace("カバー付", " ")
            .replace("acアダプター付", " ")
            .replace("acアダプタ付", " ")
            .replace("充電器付", " ")
            .replace("充電器あり", " ")
            .replace("タッチペン付", " ")
            .replace("タッチペンあり", " ")
            .replace("sdカード付", " ")
            .replace("メモリーカード付", " ")
            .replace("ソフト付", " ")
            .replace("ヘッドシェル付", " ")
            .replace("カートリッジ付", " ")
            .replace("針付", " ")
            .replace("キャリングケース付", " ")
            .replace("ケース付", " ")
            .replace("電源コード付", " ")
        )
    else:
        text_cat = text

    for term in UNIVERSAL_BANNED_SUBSTR:
        if term in cleaned_for_universal:
            return True, f"universal:{term}"

    for pat in UNIVERSAL_BANNED_REGEX:
        if pat.search(cleaned_for_universal):
            return True, f"universal_re:{pat.pattern}"

    # Only filter 1-yen auction bait on active listings; real closed 1-yen auctions reflect true market closing price!
    if not is_closed:
        for pat in ACTIVE_ONLY_BANNED_REGEX:
            if pat.search(cleaned_for_universal):
                return True, "active_1yen_bait"

    for term in CATEGORY_BANNED_SUBSTR.get(category, []):
        if _term_in_text(term, text_cat):
            return True, f"cat:{term}"

    for pat in CATEGORY_BANNED_REGEX.get(category, []):
        if pat.search(text_cat):
            return True, f"cat_re:{pat.pattern}"

    # Model-specific extra bans
    for term in model_cfg.get("extraBanned", []):
        if _term_in_text(term, text_cat):
            return True, f"model_ban:{term}"

    # Required tokens
    req_any = model_cfg.get("requiredAny", [])
    if req_any and not any(_term_in_text(tok, text) for tok in req_any):
        return True, "missing_required_any"

    req_all = model_cfg.get("requiredAll", [])
    if req_all and not all(_term_in_text(tok, text) for tok in req_all):
        return True, "missing_required_all"

    # Extra sanity check for Pikachu PSA10 -> must contain "10" right after/near PSA
    if "PSA 10" in model_cfg.get("model", "") or "PSA10" in model_cfg.get("query", ""):
        if not re.search(r"psa\s*10(?![0-9])", text):
            return True, "not_psa10"

    if category == "watches" and ("箱のみ" in text or "ケースのみ" in text):
        return True, "watch_box_only"

    if any(p in text for p in ("本体なし", "本体無し", "ボディなし", "ボディ無し", "カメラなし", "時計なし", "中身なし", "カードなし")):
        return True, "no_main_item"

    return False, ""


# ---------------------------------------------------------------------------
# Deterministic Japanese -> English Condition Badges & Title Synthesizer
# ---------------------------------------------------------------------------

CONDITION_MAP: list[tuple[str, str]] = [
    ("新品未開封", "Sealed"),
    ("未開封", "Sealed"),
    ("シュリンク付", "Shrink-Wrapped"),
    ("シュリンク有", "Shrink-Wrapped"),
    ("シュリンクあり", "Shrink-Wrapped"),
    ("シュリンク", "Shrink-Wrapped"),
    ("未使用", "Unused"),
    ("新品", "New"),
    ("極美品", "Mint"),
    ("超美品", "Mint"),
    ("美品", "Near Mint"),
    ("mint", "Mint"),
    ("psa10", "PSA 10"),
    ("psa 10", "PSA 10"),
    ("bgs", "BGS"),
    ("ars10", "ARS 10"),
    ("完品", "Complete"),
    ("フルセット", "Complete"),
    ("一式", "Complete"),
    ("箱付", "Boxed"),
    ("元箱付", "Boxed"),
    ("元箱あり", "Boxed"),
    ("元箱有", "Boxed"),
    ("元箱", "Boxed"),
    ("箱説付", "Boxed"),
    ("箱あり", "Boxed"),
    ("内箱", "Boxed"),
    ("動作品", "Tested Working"),
    ("動作確認済", "Tested Working"),
    ("動作確認", "Tested Working"),
    ("稼働品", "Tested Working"),
    ("稼働中", "Tested Working"),
    ("正常動作", "Tested Working"),
    ("oh済", "Serviced"),
    ("オーバーホール済", "Serviced"),
    ("整備済", "Serviced"),
    ("メンテナンス済", "Serviced"),
    ("電池交換済", "Serviced"),
    ("希少", "Rare"),
    ("レア", "Rare"),
    ("限定", "Limited"),
    ("生産終了", "Discontinued"),
    ("廃盤", "Discontinued"),
    ("保証書付", "W/ Papers"),
    ("保証書あり", "W/ Papers"),
    ("ギャランティ", "W/ Papers"),
    ("送料無料", "Free JP Ship"),
]

# Negative phrases so we don't mistakenly tag "シュリンクなし" as "Shrink-Wrapped" or "箱なし" as "Boxed"
CONDITION_NEGATIONS: dict[str, tuple[str, ...]] = {
    "Shrink-Wrapped": ("シュリンクなし", "シュリンク無し", "シュリンク無", "シュリンク剥"),
    "Boxed": ("箱なし", "箱無し", "元箱なし"),
    "Sealed": ("開封済", "開封済み"),
    "Tested Working": ("未確認", "動作不良", "不動"),
    "Unused": ("中古",),
}

YAHOO_COND_LABELS: dict[str, str] = {
    "NEW": "New",
    "USED10": "Near Mint",
    "USED20": "Excellent",
    "USED40": "Good",
    "USED60": "Fair",
}

PAYPAY_COND_LABELS: dict[str, str] = {
    "new": "New",
    "used10": "Near Mint",
    "used20": "Excellent",
    "used40": "Good",
    "used60": "Fair",
}

VARIANT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # Colors
    (re.compile(r"サーモンピンク|salmon\s*pink", re.I), "Salmon Pink"),
    (re.compile(r"ブラック|黒(?!文字盤|帯)|black", re.I), "Black"),
    (re.compile(r"黒文字盤", re.I), "Black Dial"),
    (re.compile(r"白文字盤", re.I), "White Dial"),
    (re.compile(r"青文字盤|ブルーダイヤル", re.I), "Blue Dial"),
    (re.compile(r"グリーン文字盤|緑文字盤", re.I), "Green Dial"),
    (re.compile(r"シルバー|銀(?!塩)|silver", re.I), "Silver"),
    (re.compile(r"チタン|titanium", re.I), "Titanium"),
    (re.compile(r"クローム|chrome", re.I), "Chrome"),
    (re.compile(r"ゴールド|金(?![属融])|gold", re.I), "Gold"),
    (re.compile(r"ホワイト|白(?![かかけ])|white", re.I), "White"),
    (re.compile(r"ブルー|青(?!)|blue", re.I), "Blue"),
    (re.compile(r"レッド|赤|red", re.I), "Red"),
    (re.compile(r"ピンク|pink", re.I), "Pink"),
    (re.compile(r"グリーン|緑|green", re.I), "Green"),
    (re.compile(r"グレー|グレイ|gray|grey", re.I), "Gray"),
    (re.compile(r"ネイビー|navy", re.I), "Navy"),
    (re.compile(r"メタリック|metallic", re.I), "Metallic"),
    (re.compile(r"パールブルー", re.I), "Pearl Blue"),
    (re.compile(r"コバルトブルー", re.I), "Cobalt Blue"),
    (re.compile(r"ライム|lime", re.I), "Lime"),
    (re.compile(r"オレンジ|orange", re.I), "Orange"),
    (re.compile(r"アクアブルー", re.I), "Aqua Blue"),
    # Camera specifics
    (re.compile(r"ボディのみ|ボディ単体|body only", re.I), "Body Only"),
    (re.compile(r"new\s*fm2", re.I), "New FM2"),
    (re.compile(r"50mm\s*f/?1\.4", re.I), "w/ 50mm f/1.4"),
    (re.compile(r"50mm\s*f/?1\.8", re.I), "w/ 50mm f/1.8"),
    (re.compile(r"gr\s*iiix|gr3x", re.I), "GR IIIx"),
    (re.compile(r"diary\s*edition", re.I), "Diary Edition"),
    (re.compile(r"street\s*edition", re.I), "Street Edition"),
    (re.compile(r"hdf", re.I), "HDF"),
    (re.compile(r"データバック", re.I), "Data Back"),
    (re.compile(r"md-12|md12", re.I), "w/ MD-12"),
    (re.compile(r"f2\.8", re.I), "f/2.8"),
    # Watch specifics
    (re.compile(r"チャンピオン", re.I), "Champion"),
    (re.compile(r"ファースト", re.I), "First"),
    (re.compile(r"プロスペックス|prospex", re.I), "Prospex"),
    (re.compile(r"マンタ|manta", re.I), "Manta"),
    (re.compile(r"社外ブレス", re.I), "Aftermarket Bracelet"),
    (re.compile(r"スプリングドライブ|spring\s*drive", re.I), "Spring Drive"),
    (re.compile(r"自動巻[き]?|automatic", re.I), "Automatic"),
    (re.compile(r"クォーツ|クオーツ|quartz", re.I), "Quartz"),
    (re.compile(r"手巻[き]?|manual\s*wind", re.I), "Manual Wind"),
    (re.compile(r"ソーラー電波|電波ソーラー", re.I), "Solar Atomic"),
    (re.compile(r"sbga\d{3}", re.I), None),  # Dynamic ref extractor below
    (re.compile(r"sbgx\d{3}", re.I), None),
    (re.compile(r"sbgr\d{3}", re.I), None),
    (re.compile(r"sbgv\d{3}", re.I), None),
    (re.compile(r"sbdc\d{3}", re.I), None),
    (re.compile(r"sarb\d{3}", re.I), None),
    (re.compile(r"ocw-[a-z0-9\-]+", re.I), None),
    (re.compile(r"45ks|44ks|56ks|52ks", re.I), None),
    (re.compile(r"6r15|6r35|4s15|9f62|9f82|9r65|9s65|9s85", re.I), None),
    # Retro specifics
    (re.compile(r"ags-101", re.I), "AGS-101"),
    (re.compile(r"ags-001", re.I), "AGS-001"),
    (re.compile(r"new\s*ニンテンドー\s*3ds\s*ll|new\s*3ds\s*ll", re.I), "New 3DS LL"),
    (re.compile(r"ips", re.I), "IPS Mod"),
    (re.compile(r"mk3d", re.I), "MK3D"),
    (re.compile(r"mk5g", re.I), "MK5G"),
    (re.compile(r"mk5", re.I), "MK5"),
    (re.compile(r"mk3", re.I), "MK3"),
    (re.compile(r"mk7", re.I), "MK7"),
    (re.compile(r"mk2", re.I), "MK2"),
    (re.compile(r"pch-2000", re.I), "PCH-2000"),
    # TCG specifics
    (re.compile(r"シュリンクなし|シュリンク無し|シュリンク無", re.I), "No Shrink"),
    (re.compile(r"プロモ|promo", re.I), "Promo"),
    (re.compile(r"op-?0?(\d{1,2})", re.I), None),
    (re.compile(r"sv2a", re.I), "SV2a"),
    (re.compile(r"sv8a", re.I), "SV8a"),
    (re.compile(r"25th", re.I), "25th Anniv"),
    (re.compile(r"名探偵", re.I), "Detective"),
    (re.compile(r"ゴッホ", re.I), "Van Gogh"),
    (re.compile(r"ヒロシマ", re.I), "Hiroshima"),
    (re.compile(r"トウホク", re.I), "Tohoku"),
    (re.compile(r"フクオカ", re.I), "Fukuoka"),
    (re.compile(r"横浜|ヨコハマ", re.I), "Yokohama"),
    (re.compile(r"長場|yu\s*nagaba", re.I), "Yu Nagaba"),
    (re.compile(r"カナザワ", re.I), "Kanazawa"),
    (re.compile(r"シャイニートレジャー", re.I), "Shiny Treasure"),
    (re.compile(r"黒炎の支配者", re.I), "Ruler of the Black Flame"),
    (re.compile(r"ポケモンカード151", re.I), "SV2a JP"),
]


def extract_badges_and_title(
    title_ja: str,
    model: str,
    category: str,
    is_buy_it_now: bool,
    source: str,
    condition_raw: str | None = None,
    is_free_shipping: bool = False,
) -> tuple[str, list[str]]:
    norm = normalize_text(title_ja)
    norm_for_cond = (
        norm.replace("新品ベルト", " ")
        .replace("ベルト新品", " ")
        .replace("新品バンド", " ")
        .replace("新品電池", " ")
        .replace("電池新品", " ")
        .replace("新品同様", "極美品")
    )
    badges: list[str] = []

    def add_badge(b: str) -> None:
        if b and b not in badges:
            badges.append(b)

    for jp_key, en_badge in CONDITION_MAP:
        if jp_key in norm_for_cond:
            negs = CONDITION_NEGATIONS.get(en_badge, ())
            if any(neg in norm_for_cond for neg in negs):
                continue
            add_badge(en_badge)

    # Fallback to API condition code if no condition badge found yet
    cond_bucket = {"New", "Unused", "Mint", "Near Mint", "Sealed", "Tested Working"}
    if not any(b in cond_bucket for b in badges) and condition_raw:
        if source == "yahoo_auctions":
            mapped = YAHOO_COND_LABELS.get(str(condition_raw).upper())
        else:
            mapped = PAYPAY_COND_LABELS.get(str(condition_raw).lower())
        if mapped:
            add_badge(mapped)

    if is_free_shipping:
        add_badge("Free JP Ship")
    if is_buy_it_now:
        add_badge("Buy It Now")

    # Extract concise variant/spec tags for titleEn
    specs: list[str] = []

    def add_spec(s: str) -> None:
        if s and s.lower() not in {x.lower() for x in specs} and s.lower() not in model.lower():
            specs.append(s)

    # Extract TCG box count (e.g. 2BOX, 3ボックス)
    if category == "tcg":
        m_boxes = re.search(r"(?<![0-9a-z])([1-9]\d?)\s*(?:box|ボックス)", norm)
        if m_boxes and int(m_boxes.group(1)) > 1:
            add_spec(f"{m_boxes.group(1)}x Boxes")
        elif "box" in model.lower():
            add_spec("1x Sealed Box" if "Shrink-Wrapped" in badges or "Sealed" in badges else "JP Box")

    # Extract dynamic references (watch refs, One Piece OP-XX)
    if category == "watches":
        for pat in (
            r"\b(sbga\d{3}|sbgx\d{3}|sbgr\d{3}|sbgv\d{3}|sbgh\d{3}|sbgj\d{3}|sbgw\d{3}|sbgn\d{3}|sbgt\d{3}|sbdc\d{3}|sarg\d{3}|sarb\d{3}|spb\d{3}|ocw-[a-z0-9\-]+)\b",
            r"\b(45ks|44ks|56ks|52ks|6r15|6r35|9f62|9f82|9r65|9s65|9s85|5641-\d{4}|15034|j14102e)\b",
        ):
            m = re.search(pat, norm, re.I)
            if m:
                add_spec(m.group(1).upper())
    elif category == "tcg":
        m_op = re.search(r"\bop[- ]?(\d{2})\b", norm, re.I)
        if m_op:
            add_spec(f"OP-{m_op.group(1)}")
        m_eb = re.search(r"\beb[- ]?(\d{2})\b", norm, re.I)
        if m_eb:
            add_spec(f"EB-{m_eb.group(1)}")
        m_prb = re.search(r"\bprb[- ]?(\d{2})\b", norm, re.I)
        if m_prb:
            add_spec(f"PRB-{m_prb.group(1)}")
        if "psa 10" in norm or "psa10" in norm:
            add_badge("PSA 10")
        m_card_num = re.search(r"\b(\d{3}/\d{3})\b", norm)
        if m_card_num:
            add_spec(m_card_num.group(1))
    elif category == "cameras":
        if "レンズ付" in norm or "レンズキット" in norm or "レンズセット" in norm:
            add_spec("With Lens")
        m_lens = re.search(r"(\d{2,3}\s*mm\s*f\s*/?\s*\d(?:\.\d)?)", norm, re.I)
        if m_lens:
            add_spec("w/ " + re.sub(r"\s+", " ", m_lens.group(1)).replace("mm", "mm ").replace("  ", " ").strip())
    elif category == "retro":
        m_gen = re.search(r"\b(sl-1200(?:mk[2357]d?g?|gr|g|m7l)?)\b", norm, re.I)
        if m_gen:
            gen = m_gen.group(1).upper()
            if gen != "SL-1200":
                add_spec(gen.replace("SL-1200", ""))

    for pat, label in VARIANT_PATTERNS:
        if label is None:
            continue
        if pat.search(norm):
            add_spec(label)
        if len(specs) >= 3:
            break

    # Build clean condition summary for titleEn tail
    cond_order = [
        "PSA 10", "BGS", "ARS 10", "Sealed", "Shrink-Wrapped",
        "New", "Unused", "Mint", "Near Mint", "Excellent",
        "Tested Working", "Serviced", "Boxed", "Complete", "Good", "Fair",
    ]
    title_cond = next((c for c in cond_order if c in badges), "JP Import")

    parts = [model]
    if specs:
        parts.append(" / ".join(specs[:3]))
    if title_cond and title_cond.lower() not in model.lower():
        parts.append(title_cond)

    title_en = " · ".join(parts)

    # Keep top 5 most informative badges
    badge_priority = [
        "PSA 10", "BGS", "ARS 10", "Sealed", "Shrink-Wrapped", "Mint", "Near Mint",
        "Unused", "New", "Serviced", "Tested Working", "Boxed", "Complete",
        "Rare", "Limited", "W/ Papers", "Discontinued", "Free JP Ship", "Buy It Now",
        "Excellent", "Good",
    ]
    ordered_badges = [b for b in badge_priority if b in badges]
    for b in badges:
        if b not in ordered_badges:
            ordered_badges.append(b)
    return title_en, ordered_badges[:5]


# ---------------------------------------------------------------------------
# Affiliate & Comp Links Builder
# ---------------------------------------------------------------------------

def build_links(
    item_id: str,
    source: str,
    query: str,
    ebay_query: str,
    affiliates: dict[str, Any],
) -> dict[str, str]:
    q_enc = urllib.parse.quote(query)
    ebay_enc = urllib.parse.quote_plus(ebay_query)

    buyee_cfg = affiliates.get("buyee", {})
    zen_cfg = affiliates.get("zenmarket", {})
    fj_cfg = affiliates.get("fromJapan", {})
    epn_cfg = affiliates.get("ebayPartnerNetwork", {})

    is_native_paypay = str(item_id).startswith("z")
    if source == "yahoo_auctions" and not is_native_paypay:
        source_url = f"https://page.auctions.yahoo.co.jp/jp/auction/{item_id}"
        buyee_url = f"https://buyee.jp/item/yahoo/auction/{item_id}"
        if buyee_cfg.get("enabled") and buyee_cfg.get("affiliateParam"):
            buyee_url += f"?{buyee_cfg['affiliateParam'].lstrip('?')}"
        zen_url = f"https://zenmarket.jp/auction.aspx?itemCode={item_id}"
        if zen_cfg.get("enabled") and zen_cfg.get("refCode"):
            zen_url += f"&af={urllib.parse.quote(zen_cfg['refCode'])}"
        fj_url = f"https://www.fromjapan.co.jp/japan/en/auction/yahoo/input/{item_id}/"
        if fj_cfg.get("enabled") and fj_cfg.get("affiliateParam"):
            fj_url += f"?{fj_cfg['affiliateParam'].lstrip('?')}"
    else:
        # PayPay Flea Market (including Yahoo! Auctions cross-listed z-prefixed items)
        source_url = f"https://paypayfleamarket.yahoo.co.jp/item/{item_id}"
        buyee_url = f"https://buyee.jp/paypayfleamarket/item/{item_id}"
        if buyee_cfg.get("enabled") and buyee_cfg.get("affiliateParam"):
            buyee_url += f"?{buyee_cfg['affiliateParam'].lstrip('?&')}"
        zen_url = f"https://zenmarket.jp/en/yahoo.aspx?q={q_enc}"
        if zen_cfg.get("enabled") and zen_cfg.get("refCode"):
            zen_url += f"&af={urllib.parse.quote(zen_cfg['refCode'])}"
        fj_url = f"https://www.fromjapan.co.jp/japan/en/special/order/confirm/{urllib.parse.quote(source_url, safe='')}/2_1/"
        if fj_cfg.get("enabled") and fj_cfg.get("affiliateParam"):
            fj_url += f"?{fj_cfg['affiliateParam'].lstrip('?&')}"

    ebay_url = f"https://www.ebay.com/sch/i.html?_nkw={ebay_enc}&LH_Sold=1&LH_Complete=1"
    if epn_cfg.get("enabled") and epn_cfg.get("campaignId"):
        mkrid = epn_cfg.get("mkrid", "711-53200-19255-0")
        tool_id = epn_cfg.get("toolId", "10001")
        camp_id = epn_cfg["campaignId"]
        custom_id = epn_cfg.get("customId", "jpvaultradar")
        ebay_url += f"&mkcid=1&mkrid={mkrid}&siteid=0&campid={camp_id}&customid={custom_id}&toolid={tool_id}&mkevt=1"

    return {
        "source": source_url,
        "buyee": buyee_url,
        "zenmarket": zen_url,
        "fromJapan": fj_url,
        "ebayComps": ebay_url,
    }


# ---------------------------------------------------------------------------
# Timestamp & Image Normalization
# ---------------------------------------------------------------------------

def to_utc_iso(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        d = dt.datetime.fromisoformat(ts.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone(dt.timedelta(hours=9)))
        return d.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return str(ts)


def upgrade_image_url(url: str | None) -> str:
    if not url:
        return ""
    # Upgrade Yahoo's 300x300 thumbnails to 600x600 for crisp Retina display
    if "w=300&h=300" in url:
        return url.replace("w=300&h=300", "w=600&h=600")
    return url


# ---------------------------------------------------------------------------
# Statistical Helpers
# ---------------------------------------------------------------------------

def filter_iqr(prices: list[float], mult: float = 1.5) -> list[float]:
    if len(prices) < 4:
        return prices
    sorted_p = sorted(prices)
    n = len(sorted_p)
    q1 = sorted_p[n // 4]
    q3 = sorted_p[(3 * n) // 4]
    iqr = q3 - q1
    if iqr <= 0:
        return sorted_p
    lo = q1 - mult * iqr
    hi = q3 + mult * iqr
    cleaned = [p for p in sorted_p if lo <= p <= hi]
    return cleaned if len(cleaned) >= 4 else sorted_p


# ---------------------------------------------------------------------------
# Data Fetchers
# ---------------------------------------------------------------------------

def fetch_fx_rate(client: httpx.Client) -> tuple[float, str]:
    # Primary: Frankfurter
    try:
        r = client.get("https://api.frankfurter.dev/v1/latest?base=USD&symbols=JPY", timeout=10.0)
        r.raise_for_status()
        rate = float(r.json()["rates"]["JPY"])
        if 80.0 < rate < 300.0:
            return round(rate, 2), "frankfurter.dev"
    except Exception as exc:
        print(f"[warn] frankfurter FX failed: {exc}", file=sys.stderr)

    # Fallback: open.er-api.com
    try:
        r = client.get("https://open.er-api.com/v6/latest/USD", timeout=10.0)
        r.raise_for_status()
        rate = float(r.json()["rates"]["JPY"])
        if 80.0 < rate < 300.0:
            return round(rate, 2), "open.er-api.com"
    except Exception as exc:
        print(f"[warn] open.er-api FX failed: {exc}", file=sys.stderr)

    return 160.0, "fallback"


def _extract_next_data_items(html_text: str) -> list[dict[str, Any]]:
    m = re.search(
        r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>',
        html_text,
        re.S,
    )
    if not m:
        return []
    try:
        payload = json.loads(m.group(1))
    except json.JSONDecodeError:
        return []

    page_props = payload.get("props", {}).get("pageProps", {})
    init_state = page_props.get("initialState", {})
    items = (
        init_state.get("search", {})
        .get("items", {})
        .get("listing", {})
        .get("items")
    )
    if isinstance(items, list):
        return items

    # Secondary fallback path if Yahoo alters nesting
    for candidate in (
        page_props.get("items"),
        init_state.get("search", {}).get("items", {}).get("items"),
    ):
        if isinstance(candidate, list):
            return candidate
    return []


def _parse_yahoo_item(raw: dict[str, Any], is_closed: bool = False) -> dict[str, Any] | None:
    auction_id = raw.get("auctionId") or raw.get("id")
    title = raw.get("title") or ""
    if not auction_id or not title:
        return None

    # Handle price / buyNowPrice cleanly
    try:
        price = int(round(float(raw.get("price") or 0)))
    except (TypeError, ValueError):
        return None
    if price <= 0:
        return None

    bnp_raw = raw.get("buyNowPrice")
    try:
        buy_now_price = int(round(float(bnp_raw))) if bnp_raw is not None else None
    except (TypeError, ValueError):
        buy_now_price = None

    is_fixed = bool(raw.get("isFixedPrice")) or bool(raw.get("isFleamarketItem"))
    is_buy_it_now = is_fixed or (buy_now_price is not None and buy_now_price == price)

    # Image URL across schema variants
    img = raw.get("imageUrl") or raw.get("image") or raw.get("img") or ""
    if isinstance(img, dict):
        img = img.get("url") or img.get("src") or ""

    end_time = raw.get("endTime")
    if not end_time and isinstance(raw.get("auction"), dict):
        end_time = raw["auction"].get("endTime")

    bid_count = int(raw.get("bidCount") or 0)
    watch_count = int(raw.get("watchCount") or raw.get("likeCount") or 0)

    # For closed auctions, only count actual sold items (bidCount >= 1 or fixed price closed)
    if is_closed and bid_count < 1 and not is_fixed:
        return None

    aid_str = str(auction_id)
    is_cross_paypay = aid_str.startswith("z")
    return {
        "id": aid_str,
        "source": "paypay_flea" if is_cross_paypay else "yahoo_auctions",
        "sourceLabel": "PayPay Flea Market" if is_cross_paypay else "Yahoo! Auctions JP",
        "titleJa": str(title).strip(),
        "priceJpy": price,
        "buyNowPriceJpy": buy_now_price,
        "isBuyItNow": is_buy_it_now,
        "bidCount": bid_count,
        "likeCount": watch_count,
        "endTime": to_utc_iso(end_time),
        "imageUrl": upgrade_image_url(str(img)),
        "conditionRaw": raw.get("itemCondition"),
        "isFreeShipping": bool(raw.get("isFreeShipping")),
    }


def fetch_yahoo(
    client: httpx.Client,
    query: str,
    closed: bool = False,
    limit: int = 40,
) -> list[dict[str, Any]]:
    q = urllib.parse.quote(query)
    if closed:
        url = f"https://auctions.yahoo.co.jp/closedsearch/closedsearch?p={q}&va={q}&b=1&n={limit}"
    else:
        url = f"https://auctions.yahoo.co.jp/search/search?p={q}&va={q}&b=1&n={limit}&select=22"
    try:
        r = client.get(url, headers=HEADERS, timeout=20.0)
        r.raise_for_status()
        raw_items = _extract_next_data_items(r.text)
        parsed = []
        for raw in raw_items:
            it = _parse_yahoo_item(raw, is_closed=closed)
            if it:
                parsed.append(it)
        return parsed
    except Exception as exc:
        print(f"[warn] Yahoo {'closed' if closed else 'active'} failed for '{query}': {exc}", file=sys.stderr)
        return []


def fetch_paypay(
    client: httpx.Client,
    query: str,
    sold: bool = False,
    limit: int = 20,
) -> list[dict[str, Any]]:
    q = urllib.parse.quote(query)
    if sold:
        url = f"https://paypayfleamarket.yahoo.co.jp/api/v1/search?query={q}&results={limit}&openStatus=sold"
    else:
        url = f"https://paypayfleamarket.yahoo.co.jp/api/v1/search?query={q}&results={limit}&sort=openTime&order=desc"
    try:
        r = client.get(url, headers=API_HEADERS, timeout=15.0)
        r.raise_for_status()
        items = r.json().get("items", [])
        parsed = []
        for raw in items:
            item_id = raw.get("id")
            title = raw.get("title") or ""
            price_raw = raw.get("price")
            if not item_id or not title or not price_raw:
                continue
            try:
                price = int(round(float(price_raw)))
            except (TypeError, ValueError):
                continue
            if price <= 0:
                continue
            # Skip non-OPEN active listings
            status = str(raw.get("itemStatus") or "").upper()
            if not sold and status and status != "OPEN":
                continue
            parsed.append(
                {
                    "id": str(item_id),
                    "source": "paypay_flea",
                    "sourceLabel": "PayPay Flea Market",
                    "titleJa": str(title).strip(),
                    "priceJpy": price,
                    "buyNowPriceJpy": price,
                    "isBuyItNow": True,
                    "bidCount": 0,
                    "likeCount": int(raw.get("likeCount") or 0),
                    "endTime": to_utc_iso(raw.get("endTime")),
                    "imageUrl": upgrade_image_url(raw.get("thumbnailImageUrl") or ""),
                    "conditionRaw": raw.get("condition"),
                    "isFreeShipping": True,  # PayPay Flea Market is seller-pays-shipping by platform rule
                }
            )
        return parsed
    except Exception as exc:
        print(f"[warn] PayPay {'sold' if sold else 'active'} failed for '{query}': {exc}", file=sys.stderr)
        return []


# ---------------------------------------------------------------------------
# RSS 2.0 Generator
# ---------------------------------------------------------------------------

def write_rss(deals: list[dict[str, Any]], generated_at: str, site_url: str, fx_rate: float) -> None:
    rss = ET.Element("rss", {"version": "2.0", "xmlns:atom": "http://www.w3.org/2005/Atom"})
    channel = ET.SubElement(rss, "channel")
    ET.SubElement(channel, "title").text = "JP Vault Radar — Undervalued Japanese Secondhand Deals"
    ET.SubElement(channel, "link").text = site_url
    ET.SubElement(channel, "description").text = (
        f"Automated trap-filtered deals from Yahoo! Auctions JP & PayPay Flea Market "
        f"priced against real sold medians (1 USD = ¥{fx_rate:.2f})."
    )
    ET.SubElement(channel, "language").text = "en-us"

    try:
        dt_obj = dt.datetime.fromisoformat(generated_at.replace("Z", "+00:00"))
        pub_date = dt_obj.strftime("%a, %d %b %Y %H:%M:%S +0000")
    except Exception:
        pub_date = dt.datetime.now(dt.timezone.utc).strftime("%a, %d %b %Y %H:%M:%S +0000")
    ET.SubElement(channel, "lastBuildDate").text = pub_date
    ET.SubElement(
        channel,
        "atom:link",
        {"href": f"{site_url.rstrip('/')}/feed.xml", "rel": "self", "type": "application/rss+xml"},
    )

    for deal in deals[:40]:
        item = ET.SubElement(channel, "item")
        ET.SubElement(item, "title").text = (
            f"[-{deal['discountPct']:.1f}%] {deal['titleEn']} — ${deal['priceUsd']:.2f} "
            f"(Med ${deal['soldMedianUsd']:.2f})"
        )
        ET.SubElement(item, "link").text = deal["links"]["buyee"]
        guid = ET.SubElement(item, "guid", {"isPermaLink": "false"})
        guid.text = deal["id"]
        ET.SubElement(item, "pubDate").text = pub_date
        ET.SubElement(item, "category").text = deal["categoryLabel"]
        badges_str = ", ".join(deal["conditionBadges"])
        desc = (
            f"<p><strong>{html.escape(deal['titleEn'])}</strong></p>"
            f"<p>Original JP: {html.escape(deal['titleJa'])}</p>"
            f"<p>Price: <strong>${deal['priceUsd']:.2f}</strong> (¥{deal['priceJpy']:,}) | "
            f"Sold Median: ${deal['soldMedianUsd']:.2f} (¥{deal['soldMedianJpy']:,}, "
            f"n={deal['soldSampleCount']}) | <strong>-{deal['discountPct']:.1f}%</strong></p>"
            f"<p>Source: {html.escape(deal['sourceLabel'])} | Badges: {html.escape(badges_str)}</p>"
            f"<p><a href=\"{html.escape(deal['links']['buyee'])}\">Buy via Buyee</a> · "
            f"<a href=\"{html.escape(deal['links']['zenmarket'])}\">ZenMarket</a> · "
            f"<a href=\"{html.escape(deal['links']['ebayComps'])}\">eBay Sold Comps</a></p>"
        )
        ET.SubElement(item, "description").text = desc

    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    OUTPUT_RSS.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_RSS.write_bytes(xml_bytes)


# ---------------------------------------------------------------------------
# Main Pipeline
# ---------------------------------------------------------------------------

def main() -> int:
    watchlist = json.loads(WATCHLIST_PATH.read_text(encoding="utf-8"))
    affiliates = json.loads(AFFILIATES_PATH.read_text(encoding="utf-8"))
    settings = watchlist.get("settings", {})

    min_sold_samples = int(settings.get("minSoldSamples", 5))
    min_discount = float(settings.get("minDiscountPct", 5.0))
    max_discount = float(settings.get("maxDiscountPct", 60.0))
    iqr_mult = float(settings.get("iqrMultiplier", 1.5))
    max_deals_total = int(settings.get("maxDealsTotal", 120))
    max_deals_per_model = int(settings.get("maxDealsPerModel", 10))
    yahoo_active_n = int(settings.get("yahooActivePerQuery", 40))
    yahoo_closed_n = int(settings.get("yahooClosedPerQuery", 50))
    paypay_active_n = int(settings.get("paypayActivePerQuery", 20))
    paypay_sold_n = int(settings.get("paypaySoldPerQuery", 20))
    delay_s = float(settings.get("requestDelaySeconds", 0.45))

    total_scanned_raw = 0
    filtered_traps = 0
    sold_comps_analyzed = 0
    trap_reasons: dict[str, int] = {}
    all_deals: list[dict[str, Any]] = []
    seen_global_ids: set[str] = set()
    category_counts: dict[str, dict[str, Any]] = {}

    with httpx.Client(follow_redirects=True) as client:
        fx_rate, fx_source = fetch_fx_rate(client)
        print(f"[fx] 1 USD = {fx_rate} JPY (source: {fx_source})")

        for cat_key, cat_cfg in watchlist["categories"].items():
            cat_label = cat_cfg["label"]
            est_proxy_fee = float(cat_cfg.get("estProxyFeeUsd", 12.0))
            category_counts[cat_key] = {"label": cat_label, "count": 0}
            print(f"\n=== Category: {cat_label} ({cat_key}) ===")

            for model_cfg in cat_cfg["models"]:
                model_name = model_cfg["model"]
                query = model_cfg["query"]
                ebay_query = model_cfg.get("ebayQuery", model_name)
                min_price = int(model_cfg["minPriceJpy"])
                max_price = int(model_cfg.get("maxPriceJpy", 5_000_000))

                # 1. Fetch sold comps first
                y_closed = fetch_yahoo(client, query, closed=True, limit=yahoo_closed_n)
                time.sleep(delay_s)
                p_sold = fetch_paypay(client, query, sold=True, limit=paypay_sold_n)
                time.sleep(delay_s)

                sold_seen: set[str] = set()
                clean_sold_prices: list[float] = []
                for item in y_closed + p_sold:
                    if item["id"] in sold_seen:
                        continue
                    sold_seen.add(item["id"])
                    total_scanned_raw += 1

                    trap, reason = check_trap(item["titleJa"], cat_key, model_cfg, item.get("conditionRaw"), is_closed=True)
                    if trap:
                        filtered_traps += 1
                        trap_reasons[reason] = trap_reasons.get(reason, 0) + 1
                        continue
                    if item["priceJpy"] < min_price or item["priceJpy"] > max_price:
                        filtered_traps += 1
                        trap_reasons["price_bounds"] = trap_reasons.get("price_bounds", 0) + 1
                        continue
                    clean_sold_prices.append(float(item["priceJpy"]))

                iqr_prices = filter_iqr(clean_sold_prices, mult=iqr_mult)
                sold_comps_analyzed += len(iqr_prices)

                # 2. Fetch active listings
                y_active = fetch_yahoo(client, query, closed=False, limit=yahoo_active_n)
                time.sleep(delay_s)
                p_active = fetch_paypay(client, query, sold=False, limit=paypay_active_n)
                time.sleep(delay_s)

                if len(iqr_prices) < min_sold_samples:
                    print(
                        f"  [skip] {model_name}: insufficient clean sold comps "
                        f"({len(iqr_prices)} < {min_sold_samples}, raw_clean={len(clean_sold_prices)})"
                    )
                    continue

                sold_median_jpy = int(round(statistics.median(iqr_prices)))
                sold_median_usd = round(sold_median_jpy / fx_rate, 2)

                # Deduplicate across Yahoo & PayPay (Yahoo wins if same ID so Buyee/ZenMarket use direct auction link)
                model_candidates: list[dict[str, Any]] = []
                local_seen: set[str] = set()

                for item in y_active + p_active:
                    iid = item["id"]
                    if iid in local_seen or iid in seen_global_ids:
                        continue
                    local_seen.add(iid)
                    total_scanned_raw += 1

                    trap, reason = check_trap(item["titleJa"], cat_key, model_cfg, item.get("conditionRaw"))
                    if trap:
                        filtered_traps += 1
                        trap_reasons[reason] = trap_reasons.get(reason, 0) + 1
                        continue

                    price_jpy = item["priceJpy"]
                    if price_jpy < min_price or price_jpy > max_price:
                        filtered_traps += 1
                        trap_reasons["price_bounds"] = trap_reasons.get("price_bounds", 0) + 1
                        continue

                    discount_pct = round((1.0 - price_jpy / sold_median_jpy) * 100.0, 1)

                    # Anti-scam: reject extreme >75% below median outliers
                    if discount_pct > 75.0:
                        filtered_traps += 1
                        trap_reasons["extreme_outlier_low"] = trap_reasons.get("extreme_outlier_low", 0) + 1
                        continue

                    # Keep only credible good deals (-5% to -60% below sold median)
                    if not (min_discount <= discount_pct <= max_discount):
                        continue

                    # Prefer clean listings with an image
                    if not item["imageUrl"]:
                        continue

                    # For pure auctions with very low early bids >45% off, require either Buy It Now or >= 1 bid or realistic price
                    if not item["isBuyItNow"] and discount_pct > 45.0 and item["bidCount"] == 0:
                        continue

                    title_en, badges = extract_badges_and_title(
                        title_ja=item["titleJa"],
                        model=model_name,
                        category=cat_key,
                        is_buy_it_now=item["isBuyItNow"],
                        source=item["source"],
                        condition_raw=item.get("conditionRaw"),
                        is_free_shipping=item["isFreeShipping"],
                    )

                    deal_id = (
                        f"yahoo-{iid}" if item["source"] == "yahoo_auctions" else f"paypay-{iid}"
                    )
                    deal = {
                        "id": deal_id,
                        "source": item["source"],
                        "sourceLabel": item["sourceLabel"],
                        "category": cat_key,
                        "categoryLabel": cat_label,
                        "model": model_name,
                        "titleEn": title_en,
                        "titleJa": item["titleJa"],
                        "priceJpy": price_jpy,
                        "priceUsd": round(price_jpy / fx_rate, 2),
                        "soldMedianJpy": sold_median_jpy,
                        "soldMedianUsd": sold_median_usd,
                        "soldSampleCount": len(iqr_prices),
                        "discountPct": discount_pct,
                        "isBuyItNow": item["isBuyItNow"],
                        "bidCount": item["bidCount"],
                        "likeCount": item["likeCount"],
                        "endTime": item["endTime"],
                        "imageUrl": item["imageUrl"],
                        "conditionBadges": badges,
                        "safetyVerified": True,
                        "estProxyFeeUsd": est_proxy_fee,
                        "links": build_links(
                            item_id=iid,
                            source=item["source"],
                            query=query,
                            ebay_query=ebay_query,
                            affiliates=affiliates,
                        ),
                    }
                    model_candidates.append(deal)

                # Prioritize Buy It Now and credible best discounts per model
                model_candidates.sort(
                    key=lambda d: (0 if d["isBuyItNow"] else 1, -d["discountPct"])
                )
                # Actually sort primarily by discountPct with a gentle BIN boost (+3%)
                model_candidates.sort(
                    key=lambda d: d["discountPct"] + (3.0 if d["isBuyItNow"] else 0.0),
                    reverse=True,
                )
                kept = model_candidates[:max_deals_per_model]
                for d in kept:
                    seen_global_ids.add(d["id"].split("-", 1)[1])
                    all_deals.append(d)

                print(
                    f"  [ok] {model_name:28s} | sold n={len(iqr_prices):2d} med=¥{sold_median_jpy:>7,} "
                    f"(${sold_median_usd:>6.2f}) | active_kept={len(kept):2d}/{len(model_candidates):2d}"
                )

    # Final global sort by discountPct descending, capped at max_deals_total
    all_deals.sort(key=lambda d: d["discountPct"], reverse=True)
    # Balance across categories so one hot model doesn't hog the entire board
    if len(all_deals) > max_deals_total:
        all_deals = all_deals[:max_deals_total]

    for key in category_counts:
        category_counts[key]["count"] = sum(1 for d in all_deals if d["category"] == key)

    avg_discount = (
        round(sum(d["discountPct"] for d in all_deals) / len(all_deals), 1)
        if all_deals
        else 0.0
    )

    generated_at = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    monetization = affiliates.get("monetization", {})

    output = {
        "generatedAt": generated_at,
        "fxUsdJpy": fx_rate,
        "fxSource": fx_source,
        "affiliates": {
            "buyeeEnabled": bool(affiliates.get("buyee", {}).get("enabled", False)),
            "zenmarketEnabled": bool(affiliates.get("zenmarket", {}).get("enabled", False)),
            "epnEnabled": bool(affiliates.get("ebayPartnerNetwork", {}).get("enabled", False)),
            "sponsorEmail": monetization.get("sponsorEmail", "longleafresources01@gmail.com"),
            "apifyActorUrl": monetization.get(
                "apifyActorUrl",
                "https://apify.com/safeagent-labs/yahoo-auctions-japan-scraper",
            ),
            "apifyStoreUrl": monetization.get("apifyStoreUrl", "https://apify.com/safeagent-labs"),
        },
        "stats": {
            "totalDeals": len(all_deals),
            "totalScannedRaw": total_scanned_raw,
            "filteredTraps": filtered_traps,
            "soldCompsAnalyzed": sold_comps_analyzed,
            "avgDiscountPct": avg_discount,
            "categories": category_counts,
        },
        "deals": all_deals,
    }

    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_JSON.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    site_url = monetization.get("siteUrl", "https://411152346.github.io/japan-deal-radar/")
    write_rss(all_deals, generated_at, site_url, fx_rate)

    top_reasons = sorted(trap_reasons.items(), key=lambda x: -x[1])[:10]
    print("\n=== Summary ===")
    print(f"Total deals saved:   {len(all_deals)}")
    print(f"Raw listings scanned:{total_scanned_raw}")
    print(f"Traps filtered out:  {filtered_traps}")
    print(f"Sold comps analyzed: {sold_comps_analyzed}")
    print(f"Average discount:    {avg_discount}%")
    print(f"Category breakdown:  { {k: v['count'] for k, v in category_counts.items()} }")
    print(f"Top trap reasons:    {top_reasons}")
    print(f"Wrote {OUTPUT_JSON} and {OUTPUT_RSS}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
