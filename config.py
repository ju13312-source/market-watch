# -*- coding: utf-8 -*-
"""
マイトレーディングビュー・ウォッチャー 設定の正本。
ここを編集すれば銘柄・閾値・送信先を調整できる（コードは触らない）。
gmail_reader/config.py の CI 分岐パターンを踏襲。
"""
import os

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# Gemini APIキー（GitHub Secrets / ローカルの .env から）
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

# CI環境ではスクリプトと同じフォルダに認証ファイルを置く。ローカルは .claude 直下の共有 credentials.json
_is_ci = bool(os.environ.get("CI"))
CREDENTIALS_FILE = os.path.join(BASE_DIR, "credentials.json") if _is_ci else r"C:\Users\ju133\.claude\credentials.json"
TOKEN_FILE = os.path.join(BASE_DIR, "token.json")
REPORT_FILE = os.path.join(BASE_DIR, "report.html")

# レポート送信先（自分のGmail）
REPORT_TO_EMAIL = "ju13312@gmail.com"

# Geminiモデル（Google検索グラウンディング対応）
GEMINI_MODEL = "gemini-2.5-flash"

# ============================================================
# ウォッチリスト
#   各要素 = (表示名, source, ticker)
#   source: "yf" = yfinance / "tv" = tvdatafeed（欠損銘柄の補完用）
#   tv の ticker は "EXCHANGE:SYMBOL" 形式（実装時に取得可否を検証）
# ============================================================
WATCHLIST = {
    "指数": [
        ("SPX",    "yf", "^GSPC"),
        ("DJI",    "yf", "^DJI"),
        ("NI225",  "yf", "^N225"),
        ("NK2251", "yf", "NIY=F"),    # 日経225先物（近似）
        ("FTSE",   "yf", "^FTSE"),
        ("GER30",  "yf", "^GDAXI"),
        ("CES280", "tv", "SSE:CES280"),  # 中国CES280指数（tvdatafeedで取得確認済み）
        ("BDI",    "yf", "BDRY"),     # バルチック海運ETF（方向近似）
        ("VIX",    "yf", "^VIX"),
        ("REIT",   "yf", "1343.T"),   # 東証REIT指数ETF（近似）
    ],
    "株式": [
        ("NVDA", "yf", "NVDA"),
        ("CRDO", "yf", "CRDO"),
        ("COHR", "yf", "COHR"),
        ("LITE", "yf", "LITE"),
        ("9202", "yf", "9202.T"),
    ],
    "為替": [
        ("USDJPY", "yf", "JPY=X"),
        ("EURJPY", "yf", "EURJPY=X"),
        ("GBPJPY", "yf", "GBPJPY=X"),
        ("CHFJPY", "yf", "CHFJPY=X"),
        ("SGDJPY", "yf", "SGDJPY=X"),
        ("EURUSD", "yf", "EURUSD=X"),
        ("DXY",    "yf", "DX-Y.NYB"),
    ],
    "仮想通貨": [
        ("BTCUSD", "yf", "BTC-USD"),
        ("BTCJPY", "yf", "BTC-JPY"),
    ],
    "コモディティ": [
        ("GOLD",     "yf", "GC=F"),
        ("SILVER",   "yf", "SI=F"),
        ("PLATINUM", "yf", "PL=F"),
        ("COPPER",   "yf", "HG=F"),
        ("WHEATF",   "yf", "ZW=F"),
        ("USOIL",    "yf", "CL=F"),
        ("SOYF",     "yf", "ZS=F"),
        ("CORNF",    "yf", "ZC=F"),
        ("1540",     "yf", "1540.T"),
        ("1542",     "yf", "1542.T"),
        ("1541",     "yf", "1541.T"),
    ],
    "債券": [
        ("US30Y", "yf", "^TYX"),
        ("US20Y", "tv", "TVC:US20Y"),  # tvdatafeedで取得確認済み
        ("US10Y", "yf", "^TNX"),
        ("US05Y", "yf", "^FVX"),
        ("US02Y", "tv", "TVC:US02Y"),  # tvdatafeedで取得確認済み
        ("JP30Y", "tv", "TVC:JP30Y"),  # tvdatafeedで取得確認済み
        ("JP10Y", "tv", "TVC:JP10Y"),  # tvdatafeedで取得確認済み
        ("JP02Y", "tv", "TVC:JP02Y"),  # tvdatafeedで取得確認済み
    ],
    "SECTION1": [
        ("TIP",  "yf", "TIP"),
        ("SLV",  "yf", "SLV"),
        ("ALLW", "yf", "ALLW"),
        ("7011", "yf", "7011.T"),
        ("VT",   "yf", "VT"),
        ("2559", "yf", "2559.T"),
        ("4661", "yf", "4661.T"),
        ("7974", "yf", "7974.T"),
        ("2269", "yf", "2269.T"),
        ("9900", "yf", "9900.T"),
        ("7201", "yf", "7201.T"),
    ],
}

# 近似・注記が必要な銘柄（レポートに脚注を出す）
APPROX_NOTES = {
    "REIT": "東証REIT指数ETF(1343)で近似",
    "BDI":  "海運ETF(BDRY)で方向を近似",
    "NK2251": "日経225先物(NIY=F)で近似",
}

# ============================================================
# 「大きな値動き」判定の閾値（カテゴリ別・調整可）
#   債券は利回りの「絶対変化」(%ポイント)で判定。例 0.05 = 5bp
#   それ以外は前日比「%」で判定。
# ============================================================
THRESHOLDS = {
    "指数":       {"mode": "pct", "value": 1.5},
    "株式":       {"mode": "pct", "value": 3.0},
    "為替":       {"mode": "pct", "value": 0.8},
    "仮想通貨":   {"mode": "pct", "value": 3.0},
    "コモディティ": {"mode": "pct", "value": 2.0},
    "債券":       {"mode": "abs", "value": 0.05},  # 5bp
    "SECTION1":   {"mode": "pct", "value": 3.0},
}

# 「本日の主役」（見出し）の候補とするカテゴリ。
# 個別株（株式・SECTION1）は重視しないため主役にはしない（ヒートマップ・要因には表示）。
HERO_CATEGORIES = ["指数", "為替", "債券", "コモディティ", "仮想通貨"]
