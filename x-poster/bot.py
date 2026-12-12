"""片道会計bot — 1日1回、X（旧Twitter）に投稿する。

・情報漏洩／お詫びのニュースが直近24時間に出ていれば「ニュース連動型」
  （報道の見出し＋構造の一言＋記事リンク。企業を名指しで批判する文は付けない）
・なければ posts.txt の警句を順番に投稿する「警句型」

AIは使わない。環境変数に X のキーが無ければ投稿せず、内容を表示するだけ（試運転）。
"""
import json
import os
import random
import sys
import unicodedata
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
STATE = BASE / "state" / "state.json"
POSTS = BASE / "posts.txt"
CAP = BASE / "state" / "x_cap.json"   # X の月間上限に当たった月の記録（3つの bot で共有）
JST = timezone(timedelta(hours=9))

NEWS_QUERIES = [
    "情報漏洩 お詫び",
    "個人情報 流出 お詫び",
    "不正アクセス 個人情報 漏えい",
]
NEWS_COMMENTS = [
    "謝罪がクーポンで終わるなら、それは賠償ではなく再来店の案内だ。",
    "漏らされた側の手間は、どの帳簿に載るのだろう。",
    "集めた情報の後始末まで含めて、商売の原価のはずだ。",
    "「現時点で悪用の報告はない」。証明の手間は、いつも漏らされた側に回る。",
    "集めるときは一瞬、漏れたときの後始末は受け手持ち。",
]
MAX_WEIGHT = 280  # X の上限（日本語1字=2、半角1字=1、URL=23）


# ---- X の月間上限（spend cap）に当たったときは「失敗」ではなく「今月はお休み」にする ----
class XCapReached(Exception):
    """X の月間の利用上限に当たった。月が替われば戻る。"""


def this_month() -> str:
    return datetime.now(JST).strftime("%Y-%m")


def is_cap_response(status: int, body: str) -> bool:
    # 上限の返事だけを見分ける（ほかの 403/429 は今まで通り失敗にして気づけるようにする）
    return status in (402, 403, 429) and any(
        k in body for k in ("spend-cap-reached", "usage-capped", "UsageCapExceeded", "monthly spend cap"))


def _summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text + "\n")


def mark_capped(detail: str) -> None:
    CAP.parent.mkdir(parents=True, exist_ok=True)
    CAP.write_text(json.dumps({"month": this_month(), "since": datetime.now(JST).isoformat(timespec="seconds"),
                               "detail": detail[:300]}, ensure_ascii=False, indent=2), encoding="utf-8")


def capped_this_month() -> bool:
    if os.environ.get("X_FORCE") == "1":  # 手動の実行は記録を無視して試す（上限を上げたあとの確認用）
        return False
    try:
        return json.loads(CAP.read_text(encoding="utf-8")).get("month") == this_month()
    except (OSError, ValueError):
        return False


def rest(msg: str) -> None:
    print(f"::notice title=X 月間上限::{msg}")
    _summary(f"### 今月はお休み\n\n{msg}")
    sys.exit(0)


def skip_if_capped(name: str) -> None:
    """上限に当たった月は、AI や YouTube を呼ぶ前に休む（無駄に使わない）。"""
    if capped_this_month():
        rest(f"{name}：X の月間上限に {this_month()} 中に当たっているので、今月は投稿しません。月が替われば自動で再開します。")


def run_with_cap(name: str, main) -> None:
    try:
        main()
    except XCapReached as e:
        mark_capped(str(e))
        rest(f"{name}：X の月間上限に当たりました。今月は投稿をお休みし、月が替われば自動で再開します。（{e}）")


def weight(text: str) -> int:
    w = 0
    for ch in text:
        w += 1 if ord(ch) < 0x1100 or unicodedata.east_asian_width(ch) in ("Na", "H") else 2
    return w


def post_weight(body: str, url: str | None) -> int:
    return weight(body) + (1 + 23 if url else 0)


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"next_index": 0, "posted_links": [], "history": []}


def save_state(state: dict) -> None:
    state["posted_links"] = state["posted_links"][-300:]
    state["history"] = state["history"][-100:]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_posts() -> list[str]:
    lines = [l.strip() for l in POSTS.read_text(encoding="utf-8").splitlines()]
    posts = [l for l in lines if l and not l.startswith("#")]
    for p in posts:
        if weight(p) > MAX_WEIGHT:
            sys.exit(f"長すぎる警句があります（{weight(p)}/280）: {p}")
    return posts


def fetch_news(seen: set[str]) -> dict | None:
    """Google ニュースの RSS から、直近24時間の未投稿記事を1件返す。"""
    since = datetime.now(timezone.utc) - timedelta(hours=24)
    for q in NEWS_QUERIES:
        url = ("https://news.google.com/rss/search?q="
               + urllib.parse.quote(q + " when:1d") + "&hl=ja&gl=JP&ceid=JP:ja")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "ledger-bot/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                root = ET.fromstring(r.read())
        except Exception as e:  # ニュースが取れなくても警句で投稿を続ける
            print(f"[news] {q}: 取得失敗 {e}")
            continue
        for item in root.iter("item"):
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            pub = item.findtext("pubDate")
            if not title or not link or link in seen:
                continue
            try:
                if pub and parsedate_to_datetime(pub) < since:
                    continue
            except Exception:
                pass
            return {"title": title, "link": link}
    return None


def build_news_post(news: dict) -> tuple[str, str]:
    comment = random.choice(NEWS_COMMENTS)
    title = news["title"]
    body = f"【報道】{title}\n{comment}"
    while post_weight(body, news["link"]) > MAX_WEIGHT and len(title) > 10:
        title = title[:-2]
        body = f"【報道】{title}…\n{comment}"
    return body, news["link"]


def _oauth_session():
    from requests_oauthlib import OAuth1Session

    missing = [k for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET")
               if not os.environ.get(k, "").strip()]
    if missing:
        print(f"::error title=Secrets::未登録または空のシークレット: {', '.join(missing)}")
        sys.exit(1)
    return OAuth1Session(
        os.environ["X_API_KEY"].strip(),
        client_secret=os.environ["X_API_SECRET"].strip(),
        resource_owner_key=os.environ["X_ACCESS_TOKEN"].strip(),
        resource_owner_secret=os.environ["X_ACCESS_SECRET"].strip(),
    )


def diagnose() -> None:
    """投稿を伴わない認証診断。結果は Actions の注釈と Summary に出す（秘密の中身は出さない）。

    1) GET /2/users/me                 … ユーザー認証そのものが通るか
    2) POST /2/tweets（本文を空にする） … 投稿エンドポイントで認証が通るか
       認証が通れば本文の検証で 400 になり、投稿はされない。認証で弾かれれば 401/403。
    """
    session = _oauth_session()
    checks = [
        ("GET /2/users/me", lambda: session.get("https://api.x.com/2/users/me", timeout=30)),
        ("POST /2/tweets（空本文・投稿されない）",
         lambda: session.post("https://api.x.com/2/tweets", json={"text": ""}, timeout=30)),
    ]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")
    rows, results = [], {}
    for name, call in checks:
        try:
            r = call()
            code = r.status_code
            body = r.text.replace("\n", " ")[:300]
            tx = r.headers.get("x-transaction-id", "-")
        except Exception as e:
            code, body, tx = "通信失敗", str(e)[:300], "-"
        results[name] = code
        rows.append((name, code, tx, body))
        level = "notice" if isinstance(code, int) and code < 300 or code == 400 else "error"
        print(f"::{level} title={name}::status={code} x-transaction-id={tx} body={body}")

    me, post = results["GET /2/users/me"], results["POST /2/tweets（空本文・投稿されない）"]
    if me == 200 and post == 400:
        verdict = "認証は正常。投稿できない原因は認証以外（本文・課金・制限など）。"
    elif me == 200 and post in (401, 403):
        verdict = "ユーザー認証は通るが、投稿エンドポイントだけ拒否。X側の投稿権限／アプリ登録（enrollment）の問題が濃厚。"
    elif me in (401, 403) and post in (401, 403):
        verdict = "読み取りも投稿も認証で拒否。キーが正しい場合、X側のアプリ登録（enrollment）の問題が濃厚。"
    else:
        verdict = "想定外の組み合わせ。下の表をそのままX側に提示してください。"
    print(f"::notice title=判定::{verdict}")

    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    lines = [f"## X API 認証診断（{now}）", "", f"**判定：** {verdict}", "",
             "| 検査 | HTTP | x-transaction-id | 応答本文 |", "|---|---|---|---|"]
    lines += [f"| {n} | {c} | `{t}` | {b.replace('|', '/')} |" for n, c, t, b in rows]
    text = "\n".join(lines) + "\n"
    print(text)
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(text)


def send_to_x(text: str) -> str:
    session = _oauth_session()
    r = session.post("https://api.x.com/2/tweets", json={"text": text}, timeout=30)
    if is_cap_response(r.status_code, r.text):
        raise XCapReached(f"{r.status_code} {r.text}".replace("\n", " ")[:300])
    if r.status_code == 401:
        # 秘密の中身は出さず、長さと形だけを表示して貼り間違いを見分ける
        def shape(k):
            v = os.environ.get(k, "").strip()
            head = v.split("-", 1)[0]
            return (f"{k}: {len(v)}文字"
                    + (f"・先頭が数字{len(head)}桁＋ハイフン" if "-" in v and head.isdigit() else "・ハイフン区切りなし")
                    + ("・空白を含む" if any(c.isspace() for c in v) else ""))
        info = " / ".join(shape(k) for k in ("X_API_KEY", "X_API_SECRET", "X_ACCESS_TOKEN", "X_ACCESS_SECRET"))
        print(f"::error title=Key shapes::{info}")
    if r.status_code >= 300:
        msg = f"X への投稿に失敗: {r.status_code} {r.text}".replace("\n", " ")
        print(f"::error title=X API::{msg}")  # Actions の画面と注釈に表示
        sys.exit(1)
    return r.json()["data"]["id"]


def main() -> None:
    state = load_state()
    posts = load_posts()
    mode = os.environ.get("BOT_MODE", "mixed")  # mixed / aphorism / news / diagnose
    if mode == "diagnose":
        diagnose()
        return
    skip_if_capped("片道会計bot")

    news = None
    if mode in ("mixed", "news"):
        news = fetch_news(set(state["posted_links"]))

    if news:
        body, link = build_news_post(news)
        text = f"{body}\n{link}"
        kind = "news"
    elif mode == "news":
        print("該当ニュースなし。今日は投稿しません。")
        return
    else:
        i = state["next_index"] % len(posts)
        text, link, kind = posts[i], None, "aphorism"

    print(f"--- 今日の投稿（{kind}・重み {post_weight(text if not link else body, link)}/280）---")
    print(text)

    dry = os.environ.get("DRY_RUN") == "1" or not os.environ.get("X_API_KEY")
    if dry:
        print("--- 試運転のため投稿していません ---")
        return

    tweet_id = send_to_x(text)
    print(f"投稿しました: https://x.com/i/web/status/{tweet_id}")
    if kind == "news":
        state["posted_links"].append(link)
    else:
        state["next_index"] = state["next_index"] + 1
    state["history"].append({"at": datetime.now(timezone.utc).isoformat(), "kind": kind, "id": tweet_id})
    save_state(state)


if __name__ == "__main__":
    run_with_cap("片道会計bot", main)
