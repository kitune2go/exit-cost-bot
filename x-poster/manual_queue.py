"""Generate the existing three bots' drafts, without calling X or writing posting history."""
import argparse
import json
import random
import re
from datetime import datetime
from pathlib import Path

import bot
import kyo
import tariki

ROOT = Path(__file__).resolve().parent.parent / "docs" / "queue"


def read_queue(name):
    path = ROOT / (name + ".json")
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("version") != 1 or not isinstance(data.get("entries"), list):
            raise ValueError("Invalid queue: " + str(path))
        return data
    return {"version": 1, "entries": []}


def ledger(entries):
    state = bot.load_state()
    seen = set(state["posted_links"]) | {e["source"] for e in entries if e.get("kind") == "news"}
    news = bot.fetch_news(seen)
    if news:
        body, link = bot.build_news_post(news)
        return {"kind": "news", "source": link, "posts": [body + "\n" + link]}
    posts = bot.load_posts()
    i = state["next_index"] + sum(e.get("kind") == "aphorism" for e in entries)
    return {"kind": "aphorism", "posts": [posts[i % len(posts)]]}


def kyoto(entries):
    state = kyo.load_state()
    seen = set(state["posted_links"]) | {e["source"] for e in entries if e.get("source")}
    candidates = kyo.fetch_news(seen)
    if not candidates:
        return {"posts": [], "note": "投稿できるニュースがありません。"}
    people = random.sample(kyo.PERSONAS, kyo.THREAD_SIZE)
    people.sort(key=lambda p: [q["id"] for q in kyo.PERSONAS].index(p["id"]))
    for news in candidates:
        items = kyo.make_thread(news, people)
        if items:
            return {"source": news["link"], "posts": [kyo.build_parent(news)] +
                    [kyo.build_reply(p, comment) for p, comment in items]}
    return {"posts": [], "note": "今日は扱える話題がありませんでした。"}


def music(entries):
    state = tariki.load_state()
    state["posted_videos"] = list(set(state["posted_videos"]) | {e["video"] for e in entries if e.get("video")})
    state["posted_channels"] = list(set(state["posted_channels"]) | {e["channel"] for e in entries if e.get("channel")})
    key = tariki.api_key()
    ids = tariki.search(key, set(state["posted_videos"]))
    if not ids:
        return {"posts": [], "note": "候補が見つかりませんでした。"}
    videos = tariki.details(key, ids)
    subs = tariki.subscribers(key, sorted({v["snippet"]["channelId"] for v in videos}))
    v = tariki.pick(videos, subs, state, tariki.load_optout())
    if not v:
        return {"posts": [], "note": "条件に合う曲がありませんでした。"}
    text, _ = tariki.build_post(v)
    return {"video": v["id"], "channel": v["snippet"]["channelId"], "posts": [text]}


def validate(entry):
    for text in entry["posts"]:
        if not isinstance(text, str) or not text.strip():
            raise ValueError("Empty post")
        w = bot.weight(re.sub(r"https?://[^\s]+", "", text)) + 23 * len(re.findall(r"https?://[^\s]+", text))
        if w > bot.MAX_WEIGHT:
            raise ValueError(f"Post too long: {w}/{bot.MAX_WEIGHT}")


def generate(name, date, factory):
    data = read_queue(name)
    entries = data["entries"]
    if any(e["date"] == date and e["posts"] for e in entries):
        print("Already generated:", name, date)
        return
    draft = factory(entries)
    validate(draft)
    draft["date"] = date
    draft["generated_at"] = datetime.now(bot.JST).isoformat(timespec="seconds")
    data["entries"] = sorted([e for e in entries if e["date"] != date] + [draft], key=lambda e: e["date"])
    ROOT.mkdir(parents=True, exist_ok=True)
    path = ROOT / (name + ".json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    print(name, date, len(draft["posts"]), "drafts saved; no X API call")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("bot", choices=["ledger", "kyo", "tariki"])
    args = parser.parse_args()
    generate(args.bot, datetime.now(bot.JST).date().isoformat(),
             {"ledger": ledger, "kyo": kyoto, "tariki": music}[args.bot])
