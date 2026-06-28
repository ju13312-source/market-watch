# -*- coding: utf-8 -*-
"""
マイトレーディングビュー・ウォッチャー
TradingView でウォッチしている多資産の前日比をまとめ、
カテゴリ別閾値を超えた銘柄だけ Gemini(Google検索グラウンディング) で
要因・関連ニュースを出典付きで調べ、HTMLレポートを生成してメール送信する。

gmail_reader の Gmail送信・HTML雛形・config分離パターンを流用。
"""
import os
import sys
import io
import time
import base64
import warnings
import webbrowser
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from datetime import datetime

warnings.filterwarnings("ignore")
# Windows での日本語標準出力
try:
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
except Exception:
    pass

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from config import (GEMINI_API_KEY, GEMINI_MODEL, CREDENTIALS_FILE, TOKEN_FILE,
                    REPORT_FILE, REPORT_TO_EMAIL, WATCHLIST, THRESHOLDS, APPROX_NOTES,
                    HERO_CATEGORIES)

# メール送信のみのスコープ（gmail_reader とは別トークン）
SCOPES = ["https://www.googleapis.com/auth/gmail.send"]


# ============================================================
# 価格取得
# ============================================================
def _fetch_yf(ticker):
    """yfinance で最新終値・前日終値・日次変化を返す。失敗時 None。"""
    import yfinance as yf
    # 1mo: ^TYX/^TNX 等の金利指数は period="5d" だと空を返す癖があるため余裕を持たせる
    h = yf.Ticker(ticker).history(period="1mo")
    if h is None or h.empty or len(h) < 2:
        return None
    closes = h["Close"].dropna()
    if len(closes) < 2:
        return None
    last = float(closes.iloc[-1])
    prev = float(closes.iloc[-2])
    return last, prev


_TV = None  # tvdatafeed インスタンスのキャッシュ


def _fetch_tv(ticker):
    """tvdatafeed で取得（欠損銘柄の補完）。'EXCHANGE:SYMBOL' 形式。失敗時 None。"""
    global _TV
    try:
        from tvDatafeed import TvDatafeed, Interval
    except Exception:
        return None
    if ":" not in ticker:
        return None
    exchange, symbol = ticker.split(":", 1)
    try:
        if _TV is None:
            _TV = TvDatafeed()  # 匿名アクセス
    except Exception:
        return None
    # tvdatafeed は稀に空応答を返すため数回リトライ
    for _ in range(3):
        try:
            df = _TV.get_hist(symbol=symbol, exchange=exchange,
                              interval=Interval.in_daily, n_bars=5)
            if df is not None and not df.empty and len(df) >= 2:
                last = float(df["close"].iloc[-1])
                prev = float(df["close"].iloc[-2])
                return last, prev
        except Exception:
            pass
    return None


def fetch_prices():
    """WATCHLIST を走査し、各銘柄の価格・変化を取得。取れない銘柄は status='未対応'。"""
    rows = []
    for category, items in WATCHLIST.items():
        for name, source, ticker in items:
            res = None
            if source == "yf":
                res = _fetch_yf(ticker)
            elif source == "tv":
                res = _fetch_tv(ticker)
            # yf で取れず tv 指定でない場合のフォールバックはしない（明示マッピング尊重）

            if res is None:
                rows.append({
                    "category": category, "name": name, "ticker": ticker,
                    "status": "未対応", "last": None, "prev": None,
                    "chg_abs": None, "chg_pct": None, "flagged": False,
                    "note": APPROX_NOTES.get(name, ""),
                })
                continue

            last, prev = res
            chg_abs = last - prev
            chg_pct = (chg_abs / prev * 100) if prev else 0.0
            rows.append({
                "category": category, "name": name, "ticker": ticker,
                "status": "ok", "last": last, "prev": prev,
                "chg_abs": chg_abs, "chg_pct": chg_pct, "flagged": False,
                "note": APPROX_NOTES.get(name, ""),
            })
        print(f"  {category}: {len([r for r in rows if r['category']==category])}件")
    return rows


# ============================================================
# 大きな値動きの検出
# ============================================================
def detect_big_moves(rows):
    flagged = 0
    for r in rows:
        if r["status"] != "ok":
            continue
        th = THRESHOLDS.get(r["category"])
        if not th:
            continue
        if th["mode"] == "pct":
            if abs(r["chg_pct"]) >= th["value"]:
                r["flagged"] = True
        else:  # abs（債券利回りの%ポイント変化）
            if abs(r["chg_abs"]) >= th["value"]:
                r["flagged"] = True
        if r["flagged"]:
            flagged += 1
    return flagged


# ============================================================
# ニュース・要因の調査（Gemini + Google検索グラウンディング）
# ============================================================
def lookup_news(rows):
    targets = [r for r in rows if r.get("flagged")]
    if not targets:
        return
    try:
        from google import genai
        from google.genai import types
    except Exception as e:
        print(f"  google-genai 未導入のためニュース調査をスキップ: {e}")
        for r in targets:
            r["news"] = ""
            r["sources"] = []
        return

    client = genai.Client(api_key=GEMINI_API_KEY)
    tools = [types.Tool(google_search=types.GoogleSearch())]
    cfg = types.GenerateContentConfig(tools=tools)

    today = datetime.now().strftime("%Y年%m月%d日")
    # 初期化
    for r in targets:
        r["news"], r["sources"] = "", []

    # 該当銘柄を1リスト化（レート制限回避のため1回の呼び出しにまとめる）
    lines = []
    for r in targets:
        direction = "上昇" if r["chg_abs"] > 0 else "下落"
        if r["category"] == "債券":
            move = f"利回りが{abs(r['chg_abs']):.3f}%pt{direction}"
        else:
            move = f"{abs(r['chg_pct']):.2f}%{direction}（{r['last']:.2f}）"
        lines.append(f"- {r['name']}（{r['category']}）: {move}")
    symbol_list = "\n".join(lines)

    prompt = (
        f"本日（{today}）、以下の金融銘柄が大きく動きました。"
        f"各銘柄について、必ず最新情報をWeb検索したうえで、考えられる値動きの要因と"
        f"関連する最新ニュースを日本語で簡潔に（各2〜3行）説明してください。"
        f"確証がなく推測の場合は『推測』と明記してください。\n\n"
        f"【銘柄リスト】\n{symbol_list}\n\n"
        f"【出力形式】前置き・後書きは不要。銘柄ごとに必ず次の形式で区切って出力:\n"
        f"@@@銘柄名@@@\n（要因・ニュースを2〜3行）\n"
    )

    text, sources = "", []
    for attempt in range(3):
        try:
            resp = client.models.generate_content(
                model=GEMINI_MODEL, contents=prompt, config=cfg)
            text = (resp.text or "").strip()
            sources = _extract_sources(resp)
            print(f"    ニュース調査: {len(targets)}銘柄を一括取得 ✓（出典{len(sources)}件）")
            break
        except Exception as e:
            msg = str(e)
            if ("429" in msg or "RESOURCE_EXHAUSTED" in msg) and attempt < 2:
                wait = 30 * (attempt + 1)
                print(f"    レート制限、{wait}秒待機して再試行...")
                time.sleep(wait)
                continue
            print(f"    ニュース調査 失敗 ({msg[:60]})")
            break

    # @@@銘柄名@@@ で分割して各銘柄に割り当て
    parsed = _parse_batched(text)
    for r in targets:
        r["news"] = parsed.get(r["name"], "").strip()
        r["sources"] = sources  # 一括検索の出典（レポート側で重複除去して1ブロック表示）


def _parse_batched(text):
    """'@@@銘柄名@@@' 区切りのテキストを {銘柄名: 本文} に分解。"""
    import re
    result = {}
    parts = re.split(r"@@@\s*(.+?)\s*@@@", text)
    # parts = [前置き, name1, body1, name2, body2, ...]
    for i in range(1, len(parts) - 1, 2):
        name = parts[i].strip()
        body = parts[i + 1].strip()
        # Geminiが「銘柄名（カテゴリ）」等を付けることがあるので銘柄名部分だけに正規化
        for sep in ("（", "(", "　", " ", ":", "："):
            if sep in name:
                name = name.split(sep, 1)[0].strip()
        if name:
            result[name] = body
    return result


def _extract_sources(resp):
    """グラウンディングメタデータから出典(タイトル・URL)を抽出。"""
    out = []
    try:
        cand = resp.candidates[0]
        gm = getattr(cand, "grounding_metadata", None)
        chunks = getattr(gm, "grounding_chunks", None) or []
        for ch in chunks:
            web = getattr(ch, "web", None)
            if web and getattr(web, "uri", None):
                out.append({"title": getattr(web, "title", "") or web.uri, "uri": web.uri})
    except Exception:
        pass
    # 重複URL除去
    seen, uniq = set(), []
    for s in out:
        if s["uri"] not in seen:
            seen.add(s["uri"])
            uniq.append(s)
    return uniq


# ============================================================
# HTMLレポート生成（ハイブリッド・ダークテーマ）
#   見出し（主役）→ 全体ヒートマップ → 大きな値動きの要因 の3層
# ============================================================
def _fmt_num(v):
    if v is None:
        return "—"
    if abs(v) >= 1000:
        return f"{v:,.0f}"
    if abs(v) >= 1:
        return f"{v:,.2f}"
    return f"{v:.4f}"


def _color_class(r):
    if r["status"] != "ok":
        return "na"
    return "up" if r["chg_abs"] > 0 else ("down" if r["chg_abs"] < 0 else "flat")


def _chg_label(r):
    """変化の簡潔表示（債券はbp、他は%）。"""
    if r["status"] != "ok":
        return "—"
    sign = "+" if r["chg_abs"] >= 0 else ""
    if r["category"] == "債券":
        return f"{sign}{r['chg_abs']:.3f}bp"
    return f"{sign}{r['chg_pct']:.2f}%"


def _significance(r):
    """ランキング用の重要度。債券のbpも%級に正規化。"""
    if r["status"] != "ok":
        return -1
    if r["category"] == "債券":
        return abs(r["chg_abs"]) * 40.0   # 0.05bp ≒ 2.0
    return abs(r["chg_pct"])


def _intensity(r):
    """ヒートマップの色の濃さ 0..1。"""
    if r["status"] != "ok":
        return 0.0
    if r["category"] == "債券":
        return min(abs(r["chg_abs"]) / 0.10, 1.0)
    return min(abs(r["chg_pct"]) / 6.0, 1.0)


def _tile_style(r):
    if r["status"] != "ok":
        return "background:#23272f;color:#6b6f7a;"
    t = _intensity(r)
    a = 0.16 + 0.74 * t
    if r["chg_abs"] > 0:
        return f"background:rgba(38,166,154,{a:.2f});"
    if r["chg_abs"] < 0:
        return f"background:rgba(239,83,80,{a:.2f});"
    return "background:rgba(120,123,134,0.15);"


def generate_html_report(rows):
    import html as html_module
    esc = html_module.escape
    now = datetime.now().strftime("%Y年%m月%d日 %H:%M")
    ok_rows = [r for r in rows if r["status"] == "ok"]
    flagged_rows = [r for r in rows if r.get("flagged")]
    n_na = len(rows) - len(ok_rows)

    # 主役はマクロ系カテゴリ（指数・為替・債券など）から選ぶ。個別株は主役にしない。
    hero_pool = sorted([r for r in ok_rows if r["category"] in HERO_CATEGORIES],
                       key=_significance, reverse=True)
    if not hero_pool:  # 万一マクロ系が全滅なら全体から
        hero_pool = sorted(ok_rows, key=_significance, reverse=True)
    hero = hero_pool[0] if hero_pool else None
    movers = hero_pool[1:5]

    def first_line(r):
        n = (r.get("news") or "").strip()
        return n.split("\n", 1)[0][:70] if n else ""

    # ── ヒーロー（本日の主役） ──
    if hero:
        hr = first_line(hero) or "要因は下の詳細／本番の自動取得で表示されます"
        chips = "".join(
            f'<span class="chip {_color_class(m)}">{esc(m["name"])} '
            f'<b>{_chg_label(m)}</b></span>' for m in movers)
        hero_html = f"""
        <div class="hero {_color_class(hero)}">
          <div class="hero-l">
            <div class="hero-cat">本日の主役 ・ {esc(hero['category'])}</div>
            <div class="hero-sym">{esc(hero['name'])}</div>
            <div class="hero-reason">{esc(hr)}</div>
          </div>
          <div class="hero-r {_color_class(hero)}">
            <div class="hero-chg">{_chg_label(hero)}</div>
            <div class="hero-px">{_fmt_num(hero['last'])}</div>
          </div>
        </div>
        <div class="chips">{chips}</div>"""
    else:
        hero_html = '<p class="empty">価格データを取得できませんでした。</p>'

    # ── ヒートマップ（全体俯瞰） ──
    hm_rows = ""
    for category, items in WATCHLIST.items():
        crows = [r for r in rows if r["category"] == category]
        tiles = ""
        for r in crows:
            flag = '<span class="t-flag">⚡</span>' if r["flagged"] else ""
            note = '<span class="t-note">※</span>' if r["note"] else ""
            px = _fmt_num(r["last"]) if r["status"] == "ok" else "—"
            tiles += (
                f'<div class="tile" style="{_tile_style(r)}">'
                f'<div class="t-sym">{esc(r["name"])}{flag}{note}</div>'
                f'<div class="t-chg">{_chg_label(r)}</div>'
                f'<div class="t-px">{px}</div></div>'
            )
        hm_rows += (
            f'<div class="hm-row"><div class="hm-cat">{esc(category)}</div>'
            f'<div class="hm-tiles">{tiles}</div></div>'
        )

    # ── 大きな値動きの要因（重要度順） ──
    detail_html = ""
    for r in sorted(flagged_rows, key=_significance, reverse=True):
        news = esc(r.get("news", "") or "").replace("\n", "<br>")
        if not news:
            news = '<span class="muted">本日は無料枠超過のため未取得（本番の自動実行で表示）</span>'
        detail_html += f"""
        <div class="detail {_color_class(r)}">
          <div class="detail-h">
            <span class="dsym">{esc(r['name'])}</span>
            <span class="dchg {_color_class(r)}">{_chg_label(r)}</span>
            <span class="dcat">{esc(r['category'])}</span>
          </div>
          <div class="news">{news}</div>
        </div>"""
    if not flagged_rows:
        detail_html = '<p class="empty">本日、閾値を超える大きな値動きはありませんでした。</p>'

    # 参照ニュース出典（重複除去して1ブロック）
    all_sources, seen = [], set()
    for r in flagged_rows:
        for s in (r.get("sources") or []):
            if s["uri"] not in seen:
                seen.add(s["uri"])
                all_sources.append(s)
    sources_html = ""
    if all_sources:
        links = "".join(
            f'<a href="{esc(s["uri"])}" target="_blank">{esc((s["title"] or s["uri"])[:30])}</a>'
            for s in all_sources[:15])
        sources_html = f'<div class="srcbox"><span class="srch">📰 参照ニュース：</span>{links}</div>'

    html = f"""<!DOCTYPE html>
<html lang="ja"><head><meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<meta http-equiv="refresh" content="1800">
<title>マーケット・ウォッチ {now}</title>
<style>
  @page {{ size:A4; margin:7mm; }}
  * {{ box-sizing:border-box; margin:0; padding:0; }}
  body {{ font-family:'Meiryo','Yu Gothic',sans-serif; background:#0e1117; color:#d1d4dc; font-size:11px; padding:10px; }}
  .container {{ max-width:200mm; margin:0 auto; }}
  a {{ text-decoration:none; }}
  .header {{ display:flex; align-items:baseline; justify-content:space-between; padding-bottom:7px; margin-bottom:10px; border-bottom:1px solid #2a2e39; flex-wrap:wrap; gap:6px; }}
  .header h1 {{ font-size:16px; color:#fff; }}
  .header .stats {{ font-size:11px; color:#787b86; }}
  .badge {{ display:inline-block; padding:2px 9px; border-radius:10px; font-size:10px; font-weight:bold; margin-left:5px; }}
  .badge.flag {{ background:#3a2a14; color:#f0a050; }}
  .badge.na {{ background:#23272f; color:#787b86; }}
  h2.block {{ font-size:12px; color:#fff; margin:14px 0 7px; padding-left:8px; border-left:3px solid #2962ff; }}
  /* 主役ヒーロー */
  .hero {{ display:flex; justify-content:space-between; align-items:center; background:#161b24; border:1px solid #2a2e39; border-radius:8px; padding:14px 18px; }}
  .hero.up {{ border-left:4px solid #26a69a; }}
  .hero.down {{ border-left:4px solid #ef5350; }}
  .hero-cat {{ font-size:10px; color:#787b86; margin-bottom:3px; }}
  .hero-sym {{ font-size:26px; font-weight:bold; color:#fff; line-height:1.1; }}
  .hero-reason {{ font-size:11px; color:#aeb4c0; margin-top:5px; max-width:62ch; line-height:1.5; }}
  .hero-r {{ text-align:right; }}
  .hero-chg {{ font-size:28px; font-weight:bold; }}
  .hero-px {{ font-size:12px; color:#787b86; font-variant-numeric:tabular-nums; }}
  .hero-r.up .hero-chg, .up {{ color:#26a69a; }}
  .hero-r.down .hero-chg, .down {{ color:#ef5350; }}
  .flat {{ color:#787b86; }}
  .na {{ color:#6b6f7a; }}
  .chips {{ display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }}
  .chip {{ font-size:11px; background:#1b2029; border:1px solid #2a2e39; border-radius:14px; padding:3px 10px; color:#d1d4dc; }}
  .chip b {{ margin-left:3px; }}
  .chip.up b {{ color:#26a69a; }} .chip.down b {{ color:#ef5350; }}
  /* ヒートマップ */
  .hm {{ display:flex; flex-direction:column; gap:5px; }}
  .hm-row {{ display:flex; align-items:stretch; gap:6px; }}
  .hm-cat {{ flex:0 0 56px; font-size:10px; font-weight:bold; color:#9aa1ad; display:flex; align-items:center; }}
  .hm-tiles {{ display:flex; flex-wrap:wrap; gap:4px; flex:1; }}
  .tile {{ width:70px; border-radius:5px; padding:4px 6px; color:#fff; break-inside:avoid; }}
  .t-sym {{ font-size:10.5px; font-weight:bold; line-height:1.2; }}
  .t-chg {{ font-size:11px; font-weight:bold; font-variant-numeric:tabular-nums; }}
  .t-px {{ font-size:9px; opacity:.7; font-variant-numeric:tabular-nums; }}
  .t-flag {{ font-size:8px; }}
  .t-note {{ font-size:8px; opacity:.6; }}
  /* 要因カード */
  .details {{ display:grid; grid-template-columns:1fr 1fr; gap:7px; }}
  .detail {{ background:#161b24; border:1px solid #2a2e39; border-radius:6px; padding:8px 11px; break-inside:avoid; }}
  .detail.up {{ border-left:3px solid #26a69a; }}
  .detail.down {{ border-left:3px solid #ef5350; }}
  .detail-h {{ display:flex; align-items:center; gap:7px; margin-bottom:5px; }}
  .dsym {{ font-size:14px; font-weight:bold; color:#fff; }}
  .dchg {{ font-size:13px; font-weight:bold; }}
  .dcat {{ font-size:9px; color:#787b86; background:#23272f; padding:1px 7px; border-radius:7px; margin-left:auto; }}
  .news {{ font-size:10.5px; line-height:1.6; color:#c5c8ce; }}
  .muted {{ color:#787b86; font-style:italic; }}
  .srcbox {{ margin-top:8px; padding:7px 10px; background:#161b24; border:1px solid #2a2e39; border-radius:6px; font-size:9px; line-height:1.8; }}
  .srcbox .srch {{ color:#787b86; font-weight:bold; }}
  .srcbox a {{ color:#4a90e2; margin-right:9px; white-space:nowrap; }}
  .empty {{ color:#787b86; padding:12px; background:#161b24; border:1px solid #2a2e39; border-radius:6px; }}
  .footer {{ color:#6b6f7a; font-size:9px; text-align:center; margin-top:12px; line-height:1.5; border-top:1px solid #2a2e39; padding-top:7px; }}
</style></head>
<body><div class="container">
  <div class="header">
    <h1>📊 マーケット・ウォッチ</h1>
    <div class="stats">{now}　｜　取得 {len(ok_rows)}件
      <span class="badge flag">⚡大きな値動き {len(flagged_rows)}件</span>
      <span class="badge na">未対応 {n_na}件</span>
    </div>
  </div>

  {hero_html}

  <h2 class="block">🗺 全体ヒートマップ（色＝騰落・濃さ＝変動幅）</h2>
  <div class="hm">{hm_rows}</div>

  <h2 class="block">⚡ 大きな値動きの要因（{len(flagged_rows)}件）</h2>
  <div class="details">{detail_html}</div>
  {sources_html}

  <div class="footer">
    価格は yfinance / tvdatafeed による前日終値比。※＝近似(REIT/BDI/NK225先物)。債券はbp(利回り%pt)変化。<br>
    ニュース・要因は Gemini＋Google検索による自動生成。最終判断はご自身で出典をご確認ください。
  </div>
</div></body></html>"""

    with open(REPORT_FILE, "w", encoding="utf-8") as f:
        f.write(html)
    return REPORT_FILE, html


# ============================================================
# Gmail 送信（gmail_reader の get_gmail_service / send_report_email を流用）
# ============================================================
def get_gmail_service():
    creds = None
    if os.path.exists(TOKEN_FILE):
        creds = Credentials.from_authorized_user_file(TOKEN_FILE, SCOPES)
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            if os.environ.get("CI"):
                raise RuntimeError("CI環境でOAuth認証が必要です。token.jsonをGitHub Secretsに再登録してください。")
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_FILE, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_FILE, "w") as token:
            token.write(creds.to_json())
    return build("gmail", "v1", credentials=creds)


def send_report_email(service, html_content, flagged_count):
    now = datetime.now().strftime("%Y年%m月%d日")
    subject = f"【マーケット】{now} 大きな値動き {flagged_count}件"
    msg = MIMEMultipart("alternative")
    msg["To"] = REPORT_TO_EMAIL
    msg["From"] = REPORT_TO_EMAIL
    msg["Subject"] = subject
    msg.attach(MIMEText(html_content, "html", "utf-8"))
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
    service.users().messages().send(userId="me", body={"raw": raw}).execute()
    print(f"レポートをメール送信しました → {REPORT_TO_EMAIL}")


# ============================================================
# メイン
# ============================================================
def main():
    print("価格データを取得中...")
    rows = fetch_prices()

    print("大きな値動きを検出中...")
    flagged = detect_big_moves(rows)
    print(f"  → {flagged}件が閾値超")

    print("ニュース・要因を調査中...")
    lookup_news(rows)

    print("レポートを生成中...")
    report_path, html = generate_html_report(rows)

    print("メール送信中...")
    try:
        service = get_gmail_service()
        send_report_email(service, html, flagged)
    except Exception as e:
        print(f"  メール送信をスキップ（{str(e)[:80]}）")

    print(f"完了！レポート: {report_path}")
    if not os.environ.get("CI"):
        webbrowser.open(f"file:///{report_path}")


if __name__ == "__main__":
    main()
