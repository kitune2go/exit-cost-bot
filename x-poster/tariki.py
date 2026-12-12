"""他力選曲bot — 1日1回、まだほとんど誰にも聴かれていない新曲を、選ばずに一曲 X で紹介する。

・目利きはしない。基準は「公開から1日以上たっても、再生数が少ないこと」だけ
  （YouTube の音楽カテゴリから、公開後24〜72時間の動画を拾い、再生数の少ない順に選ぶ）
・曲そのものは上げない。作者名・曲名・YouTube のリンクを載せて、再生は作者のところへ行くようにする
・カバー／歌ってみた・AI生成曲・登録者の多いチャンネルは外す。同じチャンネルは二度紹介しない
・掲載を外してほしい作者は tariki-optout.txt にチャンネルIDか動画IDを書けば二度と拾わない
・YouTube のキーは YOUTUBE_API_KEY。無ければ GEMINI_API_KEY（同じ Google のキー）を試す
・X のキーが無いとき、または DRY_RUN=1 のときは投稿せず内容を表示するだけ（試運転）

片道会計bot（bot.py）・京言葉コメ欄（kyo.py）とは独立していて、記録は state/tariki.json。
"""
import json
import os
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from bot import MAX_WEIGHT, post_weight, send_to_x, skip_if_capped, run_with_cap

BASE = Path(__file__).resolve().parent
STATE = BASE / "state" / "tariki.json"
OPTOUT = BASE / "tariki-optout.txt"
API = "https://www.googleapis.com/youtube/v3/"

# 「自分で作った曲」が引っかかりやすい言葉。毎回このうち3つを無作為に使う
QUERIES = ["オリジナル曲", "自作曲", "作詞作曲", "弾き語り オリジナル", "DTM オリジナル",
           "ボカロ オリジナル曲", "初投稿 オリジナル曲", "宅録", "インディーズ 新曲", "MV 自主制作"]

# 他人の曲・切り抜きなど（作者が別にいるもの）は外す
NOT_ORIGINAL = ["歌ってみた", "うたってみた", "弾いてみた", "叩いてみた", "吹いてみた", "踊ってみた",
                "cover", "カバー", "covered", "耳コピ", "カラオケ", "karaoke", "remix", "リミックス",
                "mad", "切り抜き", "替え歌", "full ver", "フルver"]
# AIが作った曲は外す（「無名の作り手」を紹介する趣旨のため）
AI_WORDS = ["suno", "udio", "ai作曲", "ai生成", "aiで作", "ai曲", "aiソング", "ai song", "ai music",
            "ai generated", "ai-generated", "生成ai"]
# 自分のアカウントから流すには向かない題材
NG_WORDS = ["自殺", "死にたい", "殺", "r18", "18禁", "エロ", "えろ", "性的", "わいせつ",
            "選挙", "政党", "政権", "総理", "首相"]

MAX_SUBSCRIBERS = int(os.environ.get("TARIKI_MAX_SUBS", "1000"))
MIN_SECONDS, MAX_SECONDS = 60, 15 * 60  # ショート動画と長尺（配信のアーカイブ等）は外す


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"posted_videos": [], "posted_channels": [], "history": []}


def save_state(state: dict) -> None:
    state["posted_videos"] = state["posted_videos"][-1000:]
    state["posted_channels"] = state["posted_channels"][-3000:]
    state["history"] = state["history"][-100:]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def load_optout() -> set[str]:
    if not OPTOUT.exists():
        return set()
    out = set()
    for line in OPTOUT.read_text(encoding="utf-8").splitlines():
        line = line.split("#", 1)[0].strip()
        if line:
            out.add(line)
    return out


def api_key() -> str:
    for name in ("YOUTUBE_API_KEY", "GEMINI_API_KEY"):
        v = os.environ.get(name, "").strip()
        if v:
            print(f"[youtube] キー: {name}")
            return v
    sys.exit("::error title=YouTube::YOUTUBE_API_KEY も GEMINI_API_KEY もありません")


def yt(endpoint: str, key: str, **params) -> dict:
    params["key"] = key
    url = API + endpoint + "?" + urllib.parse.urlencode(params)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        reason = ""
        try:
            err = json.loads(body)["error"]
            reason = " / ".join(d.get("reason", "") for d in err.get("errors", [])) or err.get("status", "")
            msg = err.get("message", "")
        except Exception:
            msg = body[:300]
        hint = ""
        if e.code == 403 and re.search(r"accessNotConfigured|SERVICE_DISABLED|has not been used", body):
            hint = ("（このキーの Google Cloud プロジェクトで YouTube Data API v3 が有効になっていません。"
                    "Cloud Console で有効にしてください）")
        elif e.code == 403 and re.search(r"API_KEY_SERVICE_BLOCKED|blocked|forbidden", body, re.I):
            hint = ("（このキーは YouTube Data API v3 に使えないよう制限されています。"
                    "キーの「APIの制限」に YouTube Data API v3 を足すか、YouTube 用のキーを YOUTUBE_API_KEY に登録してください）")
        elif e.code == 403 and "quota" in body.lower():
            hint = "（今日の YouTube API の無料枠を使い切りました。明日また動きます）"
        msg = f"{endpoint}: {e.code} {reason} {msg} {hint}".replace("\n", " ")
        sys.exit(f"::error title=YouTube::{msg}")


def seconds(iso: str) -> int:
    m = re.fullmatch(r"P(?:(\d+)D)?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?", iso or "")
    if not m:
        return 0
    d, h, mi, s = (int(x or 0) for x in m.groups())
    return ((d * 24 + h) * 60 + mi) * 60 + s


def has_any(text: str, words: list[str]) -> bool:
    t = text.lower()
    return any(w in t for w in words)


def search(key: str, seen_videos: set[str]) -> list[str]:
    """公開後24〜72時間の音楽動画のIDを集める。"""
    now = datetime.now(timezone.utc)
    after = (now - timedelta(hours=72)).strftime("%Y-%m-%dT%H:%M:%SZ")
    before = (now - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    ids: list[str] = []
    for q in random.sample(QUERIES, 3):
        data = yt("search", key, part="snippet", type="video", videoCategoryId="10",
                  q=q, order="date", maxResults=50, regionCode="JP", relevanceLanguage="ja",
                  publishedAfter=after, publishedBefore=before)
        n = 0
        for it in data.get("items", []):
            vid = it.get("id", {}).get("videoId")
            if vid and vid not in seen_videos and vid not in ids:
                ids.append(vid)
                n += 1
        print(f"[search] 「{q}」: {n}件")
    return ids


def details(key: str, ids: list[str]) -> list[dict]:
    out = []
    for i in range(0, len(ids), 50):
        data = yt("videos", key, part="snippet,statistics,contentDetails,status", id=",".join(ids[i:i + 50]))
        out.extend(data.get("items", []))
    return out


def subscribers(key: str, channel_ids: list[str]) -> dict[str, int | None]:
    out: dict[str, int | None] = {}
    for i in range(0, len(channel_ids), 50):
        data = yt("channels", key, part="statistics", id=",".join(channel_ids[i:i + 50]))
        for it in data.get("items", []):
            st = it.get("statistics", {})
            out[it["id"]] = None if st.get("hiddenSubscriberCount") else int(st.get("subscriberCount", 0))
    return out


def pick(videos: list[dict], subs: dict, state: dict, optout: set[str]) -> dict | None:
    """条件に合うものから、再生数がいちばん少ないものを選ぶ（同数なら無作為）。"""
    seen_ch = set(state["posted_channels"])
    ok = []
    for v in videos:
        sn, st, cd, ss = v.get("snippet", {}), v.get("statistics", {}), v.get("contentDetails", {}), v.get("status", {})
        vid, ch = v.get("id"), sn.get("channelId", "")
        text = f"{sn.get('title', '')} {sn.get('channelTitle', '')} {' '.join(sn.get('tags', []) or [])}"
        why = None
        if vid in optout or ch in optout:
            why = "掲載お断り"
        elif ch in seen_ch:
            why = "紹介済みのチャンネル"
        elif sn.get("liveBroadcastContent", "none") != "none":
            why = "配信"
        elif ss.get("privacyStatus") != "public" or not ss.get("embeddable", True) or ss.get("madeForKids"):
            why = "公開設定"
        elif not MIN_SECONDS <= seconds(cd.get("duration", "")) <= MAX_SECONDS:
            why = "長さ"
        elif has_any(text, NOT_ORIGINAL):
            why = "カバー等"
        elif has_any(text + " " + sn.get("description", "")[:500], AI_WORDS):
            why = "AI生成"
        elif has_any(text, NG_WORDS):
            why = "題材"
        elif "viewCount" not in st:
            why = "再生数非公開"
        else:
            n = subs.get(ch)
            if n is None or n > MAX_SUBSCRIBERS:
                why = "登録者が多い／非公開"
        if why:
            continue
        ok.append(v)
    print(f"[pick] 候補 {len(videos)}件 → 条件に合うもの {len(ok)}件")
    if not ok:
        return None
    low = min(int(v["statistics"]["viewCount"]) for v in ok)
    return random.choice([v for v in ok if int(v["statistics"]["viewCount"]) == low])


def clean(s: str) -> str:
    """URL・メンション・ハッシュタグを無効にし、改行をつぶす（勝手に人を呼んだりリンクを増やしたりしない）"""
    s = re.sub(r"https?://\S+", "", str(s))
    s = s.replace("@", "＠").replace("#", "＃")
    return re.sub(r"\s+", " ", s).strip()


def build_post(v: dict) -> tuple[str, str]:
    sn = v["snippet"]
    url = f"https://youtu.be/{v['id']}"
    views = int(v["statistics"]["viewCount"])
    title, ch = clean(sn["title"]), clean(sn["channelTitle"])

    def compose(t, c):
        return "\n".join([
            "【自動選曲bot】再生の少ない新曲を、選ばずに一曲",
            f"「{t}」／作者：{c}",
            f"再生{views}回（公開1日以上・投稿時点）",
            url,
            "※当アカウントの曲ではありません。botが自動で拾った、他の方の曲です",
        ])

    def w(text):
        return post_weight(text.replace("\n" + url, ""), url)

    text = compose(title, ch)
    while w(text) > MAX_WEIGHT and (len(title) > 10 or len(ch) > 10):
        if len(title) >= len(ch):
            title = title[:-2]
        else:
            ch = ch[:-2]
        text = compose(title + ("…" if title != clean(sn["title"]) else ""),
                       ch + ("…" if ch != clean(sn["channelTitle"]) else ""))
    return text, url


def main() -> None:
    skip_if_capped("他力選曲")
    state = load_state()
    optout = load_optout()
    key = api_key()
    ids = search(key, set(state["posted_videos"]))
    if not ids:
        print("今日は候補が見つかりませんでした。休みます。")
        return
    videos = details(key, ids)
    subs = subscribers(key, sorted({v["snippet"]["channelId"] for v in videos}))
    v = pick(videos, subs, state, optout)
    if not v:
        print("条件に合う曲がありませんでした。休みます。")
        return

    text, url = build_post(v)
    w = post_weight(text.replace("\n" + url, ""), url)
    print(f"--- 今日の他力選曲（重み {w}/{MAX_WEIGHT}）---")
    print(text)
    print(f"[info] チャンネル: https://www.youtube.com/channel/{v['snippet']['channelId']}"
          f" / 登録者 {subs.get(v['snippet']['channelId'])}")
    if w > MAX_WEIGHT:
        sys.exit("::error title=Length::長すぎて投稿できません")

    if os.environ.get("DRY_RUN") == "1" or not os.environ.get("X_API_KEY"):
        print("--- 試運転のため投稿していません ---")
        return

    tweet_id = send_to_x(text)
    print(f"投稿しました: https://x.com/i/web/status/{tweet_id}")
    state["posted_videos"].append(v["id"])
    state["posted_channels"].append(v["snippet"]["channelId"])
    state["history"].append({"at": datetime.now(timezone.utc).isoformat(), "id": tweet_id,
                             "video": v["id"], "views": int(v["statistics"]["viewCount"])})
    save_state(state)


if __name__ == "__main__":
    run_with_cap("他力選曲", main)
