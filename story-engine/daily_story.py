"""毎日1本、短編を書いて残す（物語生成機関・日刊版）。

流れ：題材 → 聖典(bible、出発点も同時に決める) → ビートシート(感情の弧)
      → 1頁ずつ執筆（要約の更新と、3頁ごとの文体見本の抜き出しも同じ呼び出しで行う）
      → 最後に整合性点検。
AIの呼び出しは 6頁で9回（聖典1・ビート1・頁6・点検1）。Gemini 無料枠の1日上限を意識した設計。

無料枠が途中で尽きたら：書きかけを story-engine/draft.json に保存して正常終了し、
次の実行（夕方の再開便、または翌朝）で続きから書く。

出力：
  docs/stories/data/YYYY-MM-DD.json   閲覧ページが読む全データ
  docs/stories/index.json             一覧
  story-engine/archive/YYYY/YYYY-MM-DD.md   原稿（Markdown、保存用の原本）
  story-engine/state.json             題材リストの進み具合

試運転：STORY_FAKE=1 で AI を呼ばずに形だけ作る。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HERE = ROOT / "story-engine"
THEMES = HERE / "themes.txt"
STATE = HERE / "state.json"
DRAFT = HERE / "draft.json"
ARCHIVE = HERE / "archive"
DOCS = ROOT / "docs" / "stories"
DATA = DOCS / "data"
INDEX = DOCS / "index.json"
JST = timezone(timedelta(hours=9))

FAKE = os.environ.get("STORY_FAKE", "") == "1"
PAUSE = float(os.environ.get("STORY_PAUSE", "0" if FAKE else "7"))  # 毎分上限よけ
EVENT_TYPES = ["出会い", "発見", "喪失", "裏切り", "告白", "邂逅", "拒絶", "決断"]
JSON_RULE = "JSONのみで返答。コードフェンス・前置き・後置きは書かず、{ で始まり } で終わること。"
CALLS = {"n": 0}


class QuotaExhausted(Exception):
    """その日の無料枠を使い切った。待っても今日は直らない。"""


def _is_daily_quota(text: str) -> bool:
    t = text.lower()
    return "perday" in t or "per day" in t or "requests_per_day" in t or "free_tier_requests" in t


# ────────────────────────────── AI 呼び出し ──────────────────────────────
def _post(url: str, key: str, body: dict) -> tuple[int, str]:
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # 通信の一時的な失敗
        return 0, str(e)


def ask(prompt: str, temperature: float = 0.85, fake=None) -> dict:
    """JSON を返させて dict にする。混雑は待って再試行、1日の枠切れは軽いモデルへ、全滅なら QuotaExhausted。"""
    CALLS["n"] += 1
    if FAKE:
        at = os.environ.get("STORY_FAKE_QUOTA_AT", "")
        if at and CALLS["n"] == int(at):
            raise QuotaExhausted("試運転の枠切れ")
        return fake() if callable(fake) else (fake or {})
    if os.environ.get("GEMINI_API_KEY", "").strip():
        url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        key = os.environ["GEMINI_API_KEY"].strip()
        models = [os.environ.get("GEMINI_MODEL", "gemini-flash-latest"), "gemini-flash-lite-latest"]
    else:
        url = "https://models.github.ai/inference/chat/completions"
        key = os.environ.get("GITHUB_TOKEN", "").strip()
        models = [os.environ.get("STORY_MODEL", "openai/gpt-4.1-mini")]
        if not key:
            sys.exit("::error title=AI::GEMINI_API_KEY も GITHUB_TOKEN もありません")
    last, exhausted = "", 0
    for model in models:
        json_mode = True
        for attempt in range(3):
            body = {"model": model, "temperature": temperature,
                    "messages": [{"role": "user", "content": prompt}]}
            if json_mode:
                body["response_format"] = {"type": "json_object"}
            time.sleep(PAUSE)
            code, text = _post(url, key, body)
            if code == 200:
                try:
                    content = json.loads(text)["choices"][0]["message"]["content"] or ""
                    return parse_json(content)
                except (ValueError, KeyError, IndexError, TypeError) as e:
                    last = f"{model}: 読めない応答 ({e}) {text[:160]!r}"
                    print(f"[ai] {last}")
                    continue
            last = f"{model}: {code} {text.replace(chr(10), ' ')[:200]}"
            print(f"[ai] {last}")
            if code == 429 and _is_daily_quota(text):
                exhausted += 1
                break  # 今日の枠切れ。待っても無駄なので次のモデルへ
            if code == 400 and json_mode:
                json_mode = False  # JSONモード非対応なら普通に頼む
                continue
            if code in (0, 429) or code >= 500:
                time.sleep(20 * (attempt + 1))
                continue
            break
    if exhausted:
        raise QuotaExhausted(last)
    raise RuntimeError(f"AIの呼び出しに失敗しました（{last}）")


# ────────────────────────────── JSON の修復 ──────────────────────────────
def _close_brackets(s: str) -> str:
    stack, in_str, esc = [], False, False
    for c in s:
        if esc:
            esc = False
        elif c == "\\" and in_str:
            esc = True
        elif c == '"':
            in_str = not in_str
        elif not in_str and c in "{[":
            stack.append(c)
        elif not in_str and c in "}]" and stack:
            stack.pop()
    if in_str:
        s += '"'
    s = re.sub(r',\s*$', '', s)
    s = re.sub(r',?\s*"[^"]*"\s*:\s*$', '', s)
    for c in reversed(stack):
        s += "}" if c == "{" else "]"
    return s


def parse_json(text: str) -> dict:
    """前置き・コードフェンス・文字列内の生改行・途中切れに耐える。"""
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*", "", s, flags=re.I)
    s = re.sub(r"\s*```\s*$", "", s)
    start = s.find("{")
    if start < 0:
        raise ValueError("JSONがありません: " + text[:120])
    s = s[start:]
    end = s.rfind("}")
    for cand in ([s[:end + 1]] if end >= 0 else []) + [s]:
        try:
            return json.loads(cand, strict=False)  # strict=False で生改行を許す
        except ValueError:
            pass
    for cut in [len(s)] + list(range(len(s) - 40, 20, -40)):  # 閉じ括弧を補い、ダメなら末尾を削って救出
        try:
            return json.loads(_close_brackets(s[:cut]), strict=False)
        except ValueError:
            continue
    raise ValueError("JSONを修復できません: " + text[:200])


# ────────────────────────────── プロンプト ──────────────────────────────
def bible_prompt(topic: str | None) -> str:
    start = (f"題材「{topic}」から短編小説を設計する。題材を安易になぞらず、一段ずらした切り口にすること。"
             if topic else
             "短編小説の題材から自分で着想して設計する。ありきたりな組み合わせ（普通の異世界転生など）は避ける。")
    return f"""{start}
まず出発点（ジャンル・主題3つ・トーン・主人公像）を決め、続けて物語の聖典を作る。
- 主人公は職業・環境・特異な状況の三点で具体化
- 主題3つは互いに緊張関係を持つもの
- トーンは複数の形容詞で、ニュアンスの矛盾を含める（例:「乾いた、しかし時に過剰に詩的」）
- 人物は2〜3人。styleSample はトーンと一切ずれないこと（全頁の文体規範になる）
{JSON_RULE}
{{"genre": "ジャンル", "themes": "主題1, 主題2, 主題3", "tone": "トーン", "protagonistHint": "主人公像",
 "title": "題名", "world": {{"setting": "舞台", "era": "時代", "rules": "世界固有の前提"}},
 "characters": [{{"name": "名前", "role": "protagonist|antagonist|catalyst|mirror", "want": "外的目標", "need": "内的成長", "flaw": "欠点", "voice": "口調"}}],
 "dramaticQuestion": "物語全体が答える中心的な問い(一文)",
 "styleSample": "この物語の文体を体現する2文の見本"}}"""


def beats_prompt(bible: dict, n: int) -> str:
    return f"""次の聖典から{n}頁の短編のビートシートを作る。
{json.dumps(bible, ensure_ascii=False)}
{JSON_RULE}
{{"macroArc": [{{"page": 1, "beat": "ビート名(序景・触媒・中点・暗夜・結景など)", "function": "物語上の機能", "targetEmotion": "目標感情", "intensity": 0.3, "eventType": "{'|'.join(EVENT_TYPES)} のいずれか"}}]}}
要件:
- 厳密に{n}個
- intensity は0〜1の緊張度。中点({(n + 1) // 2}頁前後)で偽の山0.6〜0.7、{max(2, n - 1)}頁で最高潮0.9〜1.0、最終頁で解放0.4〜0.6
- 同じ eventType を連続させない。感情も単調にしない"""


def page_prompt(bible, styles, beat, n, total, last, summary, discoveries, flags) -> str:
    open_flags = "\n".join(
        f"- [{f['id']}] {f['text']}（重要度{f['importance']:.1f}／{f['plantedPage']}頁）回収案: {f.get('payoffHint', '')}"
        for f in flags if not f.get("paidPage")) or "(なし)"
    want_style = n % 3 == 0 and n < total
    style_field = ',\n "styleExcerpt": "この頁までの本文から、文体見本として最も良い連続した2文を改変せず抜き出す"' if want_style else ""
    ending = "最終頁なので、中心的問いに答えて物語を閉じる。" if n == total else ""
    return f"""短編（全{total}頁）の{n}頁目を書く。
== 不変の核 ==
世界: {json.dumps(bible.get('world'), ensure_ascii=False)}
人物: {json.dumps(bible.get('characters'), ensure_ascii=False)}
中心的問い: {bible.get('dramaticQuestion')}
文体見本（同じ文体・リズムで書く）:
{chr(10).join('「' + s + '」' for s in styles)}
== 既出の発見（矛盾させない） ==
{chr(10).join('- ' + d for d in discoveries) or '(まだなし)'}
== 未回収の伏線 ==
{open_flags}
== これまでの要約 ==
{summary or '(物語の始まり)'}
== 直前の頁（全文） ==
{last or '(最初の頁)'}
== 今回のビート ==
{beat.get('beat')} — {beat.get('function')}
目標感情: {beat.get('targetEmotion')}（強度 {beat.get('intensity')}）／出来事の型: {beat.get('eventType')}
{JSON_RULE}
{{"pageText": "本文（400字前後、段落は\\nで区切る）",
 "newDiscoveries": ["この頁で確定した事実"],
 "foreshadowPlanted": [{{"text": "新しい伏線", "category": "object|relation|world|debt", "importance": 0.5, "payoffHint": "回収の構想"}}],
 "foreshadowPaidOff": ["回収した伏線のid"],
 "summary": "これまでの要約にこの頁を足した更新版（500字以内。時系列ではなく、誰が何を抱え何が未解決かの構造で。未回収伏線への参照は残す）"{style_field}}}
注意: 直前の頁から時間・場面を飛ばさない。伏線は1頁0〜2個。重要度0.7以上の伏線は自然な流れで回収を検討。{ending}"""


def check_prompt(bible: dict, pages: list, discoveries: list, flags: list) -> str:
    body = "\n\n".join(f"[{i + 1}頁 {p['beat'].get('beat')}]\n{p['text']}" for i, p in enumerate(pages))
    return f"""完成した短編の整合性を点検する。
人物: {json.dumps(bible.get('characters'), ensure_ascii=False)}
確定事実: {json.dumps(discoveries, ensure_ascii=False)}
伏線: {json.dumps([{'text': f['text'], 'planted': f['plantedPage'], 'paid': f.get('paidPage')} for f in flags], ensure_ascii=False)}
本文:
{body}
観点: 人物設定の矛盾／世界観の矛盾／時系列／重要な伏線の未回収／文体の逸脱。
{JSON_RULE}
{{"issues": [{{"severity": "high|medium|low", "category": "character|world|timeline|foreshadow|tone", "description": "内容", "relatedPages": [1]}}],
 "overallAssessment": "総評(60字以内)"}}"""


# ────────────────────────────── 試運転用の偽AI ──────────────────────────────
FAKE_BIBLE = {"genre": "試運転", "themes": "a, b, c", "tone": "静か", "protagonistHint": "夜勤の旋盤工",
              "title": "試運転の物語", "world": {"setting": "工場", "era": "現代", "rules": "なし"},
              "characters": [{"name": "主人公", "role": "protagonist", "want": "a", "need": "b", "flaw": "c", "voice": "d"}],
              "dramaticQuestion": "試運転は終わるのか", "styleSample": "機械が鳴る。夜が長い。"}


def _fake_beats(n):
    return {"macroArc": [{"page": i + 1, "beat": f"ビート{i + 1}", "function": "試運転", "targetEmotion": "静謐",
                          "intensity": [0.3, 0.45, 0.65, 0.5, 0.95, 0.5][i % 6], "eventType": EVENT_TYPES[i % 8]}
                         for i in range(n)]}


def _fake_page(n):
    return lambda: {"pageText": f"（試運転）第{n}頁の本文。\n二段落目。",
                    "newDiscoveries": [f"試運転の事実{n}"],
                    "foreshadowPlanted": [{"text": f"試運転の伏線{n}", "category": "object",
                                           "importance": 0.6, "payoffHint": "終盤で回収"}] if n == 1 else [],
                    "foreshadowPaidOff": ["fs_1_0"] if n == 5 else [],
                    "summary": f"{n}頁までの要約", "styleExcerpt": "抜粋の試運転。二文目。"}


# ────────────────────────────── 題材と記録 ──────────────────────────────
def load_json(path: Path, default):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def save_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def read_topics() -> list[str]:
    if not THEMES.exists():
        return []
    return [ln.strip() for ln in THEMES.read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")]


def pick_topic(state: dict, override: str | None) -> tuple[str | None, str]:
    """手動指定 > 題材リストを上から順に > 尽きたら自動。"""
    if override:
        return override, "manual"
    used = set(state.get("usedTopics", []))
    for t in read_topics():
        if t not in used:
            return t, "list"
    return None, "auto"


def clamp(x, lo=0.0, hi=1.0, default=0.5):
    try:
        return max(lo, min(hi, float(x)))
    except (TypeError, ValueError):
        return default


# ────────────────────────────── 本体 ──────────────────────────────
def new_draft(date: str, topic: str | None, source: str, n_pages: int) -> dict:
    return {"date": date, "topic": topic, "topicSource": source, "nPages": n_pages,
            "bible": None, "arc": None, "pages": [], "discoveries": [], "flags": [],
            "summary": "", "styles": [], "consistency": None, "startedAt": datetime.now(JST).isoformat(timespec="seconds")}


def advance(d: dict, save=lambda d: None) -> dict:
    """draft を1手ずつ進める。各手の後で save を呼ぶので、途中で止まっても続きから書ける。"""
    n = d["nPages"]
    if not d["bible"]:
        print(f"[story] 題材: {d['topic'] or '(自動)'} / {n}頁")
        d["bible"] = ask(bible_prompt(d["topic"]), 0.9, fake=FAKE_BIBLE)
        d["styles"] = [d["bible"]["styleSample"]] if d["bible"].get("styleSample") else []
        save(d)
    if not d["arc"]:
        arc = (ask(beats_prompt(d["bible"], n), 0.7, fake=_fake_beats(n)).get("macroArc") or [])
        if len(arc) < n:
            raise RuntimeError(f"ビートが{len(arc)}個しかありません")
        d["arc"] = [{**b, "page": i + 1, "intensity": clamp(b.get("intensity"))} for i, b in enumerate(arc[:n])]
        save(d)
    while len(d["pages"]) < n:
        i = len(d["pages"])
        beat = d["arc"][i]
        print(f"[story] {i + 1}頁: {beat.get('beat')} / {beat.get('targetEmotion')}")
        r = ask(page_prompt(d["bible"], d["styles"], beat, i + 1, n, d["pages"][-1]["text"] if d["pages"] else "",
                            d["summary"], d["discoveries"], d["flags"]), 0.9, fake=_fake_page(i + 1))
        text = (r.get("pageText") or "").strip()
        if not text:
            raise RuntimeError(f"{i + 1}頁の本文が空でした")
        d["pages"].append({"text": text, "beat": beat})
        d["discoveries"] += [x for x in r.get("newDiscoveries") or [] if isinstance(x, str) and x.strip()]
        for j, f in enumerate(r.get("foreshadowPlanted") or []):
            f = f if isinstance(f, dict) else {"text": str(f)}
            if f.get("text"):
                d["flags"].append({"id": f"fs_{i + 1}_{j}", "text": f["text"], "category": f.get("category", "world"),
                                   "importance": clamp(f.get("importance")), "payoffHint": f.get("payoffHint", ""),
                                   "plantedPage": i + 1, "paidPage": None})
        paid = set(x for x in r.get("foreshadowPaidOff") or [] if isinstance(x, str))
        for f in d["flags"]:
            if not f["paidPage"] and (f["id"] in paid or f["text"] in paid):
                f["paidPage"] = i + 1
        if isinstance(r.get("summary"), str) and r["summary"].strip():
            d["summary"] = r["summary"].strip()
        ex = r.get("styleExcerpt") if (i + 1) % 3 == 0 and i + 1 < n else None  # 頼んだ頁だけ採用
        if isinstance(ex, str) and ex.strip() and d["styles"]:
            d["styles"] = d["styles"][:1] + d["styles"][1:][-1:] + [ex.strip()]  # 原＋直近2件
        save(d)
    if d["consistency"] is None:
        if os.environ.get("STORY_CHECK", "1") == "1":
            d["consistency"] = ask(check_prompt(d["bible"], d["pages"], d["discoveries"], d["flags"]), 0.2,
                                   fake={"issues": [], "overallAssessment": "試運転"})
        else:
            d["consistency"] = {"issues": [], "overallAssessment": "（点検は省略）"}
        save(d)
    return d


def to_record(d: dict) -> dict:
    b = d["bible"]
    seed = {k: b.get(k, "") for k in ("genre", "themes", "tone", "protagonistHint")}
    return {"date": d["date"], "title": b.get("title") or "無題", "topic": d["topic"], "topicSource": d["topicSource"],
            "seed": seed, "bible": {**b, "styleSamples": d["styles"]}, "macroArc": d["arc"], "pages": d["pages"],
            "discoveries": d["discoveries"], "flags": d["flags"], "consistency": d["consistency"],
            "generatedAt": datetime.now(JST).isoformat(timespec="seconds"),
            "model": "fake" if FAKE else (os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
                                          if os.environ.get("GEMINI_API_KEY") else "github-models")}


def to_markdown(rec: dict) -> str:
    b, s = rec["bible"], rec["seed"]
    out = [f"# {rec['title']}", "", f"> {rec['date']}　題材: {rec.get('topic') or '(自動)'}",
           f"> {s.get('genre', '')} / {s.get('tone', '')}", f"> 問い: {b.get('dramaticQuestion', '')}", "", "---", ""]
    for i, p in enumerate(rec["pages"]):
        out += [f"## {i + 1}　{p['beat'].get('beat', '')}", ""]
        out += [para.strip() + "\n" for para in p["text"].split("\n") if para.strip()]
    out += ["---", "", "### 制作メモ", ""]
    for c in b.get("characters", []):
        out.append(f"- {c.get('name')}（{c.get('role')}）want: {c.get('want')} / need: {c.get('need')} / flaw: {c.get('flaw')}")
    out.append("- 感情の弧: " + " → ".join(f"{a['beat']}({a['intensity']:.2f})" for a in rec["macroArc"]))
    paid = [f for f in rec["flags"] if f["paidPage"]]
    out.append(f"- 伏線: {len(rec['flags'])}本（回収 {len(paid)}）")
    out.append(f"- 点検: {(rec['consistency'] or {}).get('overallAssessment', '')}")
    return "\n".join(out) + "\n"


def publish(d: dict) -> dict:
    rec = to_record(d)
    date = rec["date"]
    save_json(DATA / f"{date}.json", rec)
    md = ARCHIVE / date[:4] / f"{date}.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(to_markdown(rec), encoding="utf-8")
    index = [e for e in load_json(INDEX, []) if e.get("date") != date]
    index.append({"date": date, "title": rec["title"], "topic": rec["topic"], "genre": rec["seed"].get("genre", ""),
                  "pages": len(rec["pages"]), "question": rec["bible"].get("dramaticQuestion", "")})
    index.sort(key=lambda e: e["date"], reverse=True)
    save_json(INDEX, index)
    state = load_json(STATE, {"usedTopics": [], "history": []})
    if rec["topic"] and rec["topicSource"] == "list" and rec["topic"] not in state["usedTopics"]:
        state["usedTopics"].append(rec["topic"])
    state["history"] = ([h for h in state.get("history", []) if h.get("date") != date]
                        + [{"date": date, "topic": rec["topic"], "source": rec["topicSource"], "title": rec["title"]}])[-400:]
    save_json(STATE, state)
    if DRAFT.exists():
        DRAFT.unlink()
    return rec


def note(msg: str) -> None:
    print(msg)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(msg + "\n\n")


def main() -> None:
    today = datetime.now(JST).strftime("%Y-%m-%d")
    force = os.environ.get("STORY_FORCE", "") == "1"
    draft = load_json(DRAFT, None)

    if draft and not force:
        print(f"[story] {draft['date']} の書きかけ（{len(draft['pages'])}/{draft['nPages']}頁）の続きを書きます")
    else:
        date = os.environ.get("STORY_DATE", "").strip() or today
        if (DATA / f"{date}.json").exists() and not force:
            print(f"[story] {date} は書き終わっています（書き直すときは force）")
            return
        n_pages = max(3, min(12, int(os.environ.get("STORY_PAGES", "") or 6)))
        state = load_json(STATE, {"usedTopics": [], "history": []})
        topic, source = pick_topic(state, os.environ.get("STORY_TOPIC", "").strip() or None)
        draft = new_draft(date, topic, source, n_pages)

    try:
        advance(draft, save=lambda d: save_json(DRAFT, d))
    except QuotaExhausted as e:
        save_json(DRAFT, draft)
        note(f"### 今日の無料枠が尽きたので一時停止\n{len(draft['pages'])}/{draft['nPages']}頁まで書いて "
             f"`story-engine/draft.json` に保存しました。次の実行で続きから書きます。（AI呼び出し {CALLS['n']} 回）\n\n詳細: {e}")
        return
    rec = publish(draft)
    note(f"### {rec['date']}『{rec['title']}』\n題材: {rec['topic'] or '(自動)'}／AI呼び出し {CALLS['n']} 回\n\n"
         f"点検: {(rec['consistency'] or {}).get('overallAssessment', '')}")


if __name__ == "__main__":
    main()
