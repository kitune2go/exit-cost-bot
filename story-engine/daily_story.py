"""毎日1本、短編を書いて残す（物語生成機関・日刊版）。

流れ：題材 → 聖典(bible、出発点も同時に決める) → ビートシート(感情の弧)
      → 1頁ずつ執筆（要約の更新と、3頁ごとの文体見本の抜き出しも同じ呼び出しで行う）
      → 最後に整合性点検。
AIの呼び出しは 6頁で9回（聖典1・ビート1・頁6・点検1）。Gemini 無料枠の1日上限を意識した設計。

無料枠が途中で尽きたら：正常終了し、書きかけを
非公開リポジトリへ保存し、次の実行（夕方の再開便、または翌朝）で続きから書く。

出力：
  docs/stories/data/YYYY-MM-DD.json   閲覧ページ用の掲載済みデータ
  docs/stories/index.json             一覧
  story-engine/archive/YYYY/YYYY-MM-DD.md   原稿（Markdown、保存用の原本）
  story-engine/state.json             題材リストの進み具合

試運転：STORY_FAKE=1 で AI を呼ばずに形だけ作る。
"""
from __future__ import annotations

import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from private_story import LocalStore, PrivateStore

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


class TemporaryAIError(Exception):
    """通信・混雑・不正なAI応答が、既定の再試行でも解消しなかった。"""


class InvalidAIResponse(ValueError):
    """応答の構造が不足している（メッセージは固定の項目名などに限定）。"""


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


def _response_metadata(payload: dict, choice: dict, content) -> str:
    """本文・プロンプト・応答の生データ・認証情報はログに出さない。"""
    reason = choice.get("finish_reason")
    if reason not in ("stop", "length", "content_filter", "tool_calls", "function_call", None):
        reason = "other"
    usage = payload.get("usage")
    usage = usage if isinstance(usage, dict) else {}
    tokens = {k: usage[k] for k in ("prompt_tokens", "completion_tokens", "total_tokens")
              if type(usage.get(k)) is int and usage[k] >= 0}
    return (f"finish_reason={reason or 'unknown'} chars={len(content) if isinstance(content, str) else 0}"
            + "".join(f" {k}={v}" for k, v in tokens.items()))


def ask(prompt: str, temperature: float = 0.85, fake=None, *, stage="request", validate=None) -> dict:
    """JSONの解析と段階別検証が通るまで、既存の回数上限内で再試行する。"""
    CALLS["n"] += 1
    if FAKE:
        at = os.environ.get("STORY_FAKE_QUOTA_AT", "")
        if at and CALLS["n"] == int(at):
            raise QuotaExhausted("試運転の枠切れ")
        result = fake() if callable(fake) else (fake or {})
        if validate:
            validate(result)
        return result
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
    last, exhausted, temporary = "", 0, []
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
                meta = "finish_reason=unknown chars=0"
                detail = "invalid_envelope_or_json"
                try:
                    payload = json.loads(text)
                    choice = payload["choices"][0]
                    content = choice["message"]["content"]
                    meta = _response_metadata(payload, choice, content)
                    if choice.get("finish_reason") not in (None, "stop"):
                        raise InvalidAIResponse("unfinished_response")
                    if not isinstance(content, str):
                        raise InvalidAIResponse("content_not_text")
                    result = parse_json(content)
                    if not isinstance(result, dict):
                        raise InvalidAIResponse("not_object")
                    if validate:
                        validate(result)
                except InvalidAIResponse as exc:
                    detail = str(exc)  # 固定の検証項目名・件数のみ
                except (ValueError, KeyError, IndexError, TypeError):
                    pass  # 生の例外には応答本文が含まれ得るので出力しない
                else:
                    print(f"[ai] {model}: 200 stage={stage} attempt={attempt + 1}/3 valid {meta}")
                    return result
                last = f"{model}: invalid_response stage={stage} {detail}"
                print(f"[ai] {last} attempt={attempt + 1}/3 {meta}")
                if attempt == 2:
                    temporary.append(last)
                continue
            last = f"{model}: {code}"
            print(f"[ai] {last} stage={stage} attempt={attempt + 1}/3")
            if code == 429 and _is_daily_quota(text):
                exhausted += 1
                break  # 今日の枠切れ。待っても無駄なので次のモデルへ
            if code == 400 and json_mode:
                json_mode = False  # JSONモード非対応なら普通に頼む
                continue
            if code in (0, 429) or 500 <= code < 600:
                if attempt == 2:
                    temporary.append(last)
                else:
                    time.sleep(20 * (attempt + 1))
                continue
            break
    if temporary:
        raise TemporaryAIError(" / ".join(temporary))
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


# ────────────────────────────── 応答の構造検証 ──────────────────────────────
# 項目名はコード側で固定し、AIが書いた文字列を例外やログに含めない。
def _require_text(obj, fields):
    for field in fields:
        if not isinstance(obj.get(field), str) or not obj[field].strip():
            raise InvalidAIResponse(f"{field}: required_text")


def _require_object(obj, field):
    value = obj.get(field)
    if not isinstance(value, dict):
        raise InvalidAIResponse(f"{field}: required_object")
    return value


def _require_list(obj, field, *, strings=False):
    value = obj.get(field)
    if not isinstance(value, list):
        raise InvalidAIResponse(f"{field}: required_array")
    if strings and not all(isinstance(v, str) and v.strip() for v in value):
        raise InvalidAIResponse(f"{field}: expected_text_items")
    return value


def _require_number(obj, field):
    try:
        valid = not isinstance(obj.get(field), bool) and math.isfinite(float(obj[field]))
    except (OverflowError, KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise InvalidAIResponse(f"{field}: required_number")


def validate_bible(result, serial=False):
    _require_text(result, ("genre", "themes", "tone", "protagonistHint", "title",
                           "dramaticQuestion", "styleSample"))
    _require_text(_require_object(result, "world"), ("setting", "era", "rules"))
    characters = _require_list(result, "characters")
    if not characters or not all(isinstance(c, dict) for c in characters):
        raise InvalidAIResponse("characters: expected_nonempty_objects")
    for c in characters:
        _require_text(c, ("name", "role", "want", "need", "flaw", "voice"))
    if serial:
        plan = _require_list(result, "serialPlan", strings=True)
        if not 3 <= len(plan) <= 7:
            raise InvalidAIResponse("serialPlan: expected_3_to_7_items")


def validate_beats(result, n):
    arc = _require_list(result, "macroArc")
    if len(arc) != n:
        raise InvalidAIResponse(f"macroArc: expected={n} actual={len(arc)}")
    for beat in arc:
        if not isinstance(beat, dict):
            raise InvalidAIResponse("macroArc: expected_objects")
        _require_text(beat, ("beat", "function", "targetEmotion", "eventType"))
        _require_number(beat, "intensity")  # 頁番号は既存処理で振り直し、強度はclampする


def validate_page(result):
    _require_text(result, ("pageText", "summary"))
    _require_list(result, "newDiscoveries", strings=True)
    _require_list(result, "foreshadowPaidOff", strings=True)
    for flag in _require_list(result, "foreshadowPlanted"):
        if not isinstance(flag, dict):
            raise InvalidAIResponse("foreshadowPlanted: expected_objects")
        _require_text(flag, ("text", "category", "payoffHint"))
        _require_number(flag, "importance")
    # styleExcerpt と episodeRecap は既存の任意・要約代替を維持する。
    for field in ("styleExcerpt", "episodeRecap"):
        if field in result and not isinstance(result[field], str):
            raise InvalidAIResponse(f"{field}: expected_text")


def validate_review(result):
    _require_text(result, ("overallAssessment",))
    for issue in _require_list(result, "issues"):
        if not isinstance(issue, dict):
            raise InvalidAIResponse("issues: expected_objects")
        _require_text(issue, ("severity", "category", "description"))
        if not all(type(p) is int and p > 0 for p in _require_list(issue, "relatedPages")):
            raise InvalidAIResponse("relatedPages: expected_page_numbers")


# ────────────────────────────── プロンプト ──────────────────────────────
def bible_prompt(topic: str | None) -> str:
    start = (f"題材「{topic}」から短編小説を設計する。題材を安易になぞらず、一段ずらした切り口にすること。"
             if topic else
             "短編小説の題材から自分で着想して設計する。ありきたりな組み合わせ（普通の異世界転生など）は避ける。")
    return f"""{start}
まず出発点（ジャンル・主題3つ・トーン・主人公像）を決め、続けて物語の聖典を作る。
- 題材にジャンル・舞台・読後感の指定があれば尊重する。娯楽・喜劇・冒険・恋愛などを無理に社会批評、労働問題、喪失、実存的苦悩へ転換しない。幸福な結末や純粋な発見、笑いも正当な着地点とする。
- 主人公は職業（職業のない人物や動物等では役割）・環境・特異な状況の三点で具体化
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


# Rotate complete editorial briefs, not just individual nouns. No extra model calls.
EDITORIAL_ROTATION = (
    "海洋・陸上冒険／歴史上の異文化または架空世界／快活・高揚",
    "恋愛・人間喜劇／華やかな都市／軽やか・幸福",
    "本格ミステリー／閉じた舞台／公平な謎と知的満足",
    "SF・科学冒険／未来または自然科学／発見・驚異",
    "歴史活劇・時代喜劇／現代以外の地域と時代／痛快",
    "幻想・童話／架空世界／遊び心・温かさ",
    "スポーツ・芸能・音楽／競技や公演／爽快・達成感",
    "旅・料理・美食・豪華娯楽／未知の土地／五感・歓喜",
    "怪奇・サスペンス／日常とは異なる舞台／緊張・余韻",
    "動物・自然文学／人間以外の視点も可／清々しさ",
    "社会派・心理文学／多様な生活環境／思索・複雑さ",
    "コメディ・風刺／意外な組み合わせ／笑い・解放",
)


def editorial_brief(state: dict) -> str:
    """One rotation step per distinct automatically chosen work, not per episode."""
    works = {}
    for h in state.get("history", []):
        key = h.get("seriesId") or h.get("title") or h.get("topic") or h.get("date")
        if key:
            works[key] = h
    auto_count = sum(h.get("source") == "auto" for h in works.values())
    lane = EDITORIAL_ROTATION[auto_count % len(EDITORIAL_ROTATION)]
    recent = [{k: h.get(k) for k in ("title", "topic", "genre")}
              for h in list(works.values())[-8:]]
    return ("今回の編集枠: " + lane
            + "。この枠から新しい具体的題材を考える。直近作品と主題・舞台・主人公・時代・読後感をずらす。"
            + "\n直近の刊行作品（重複回避用）: " + json.dumps(recent, ensure_ascii=False))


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


def serial_context(d: dict) -> str:
    series = d.get("series")
    if not series:
        return ""
    ep, total = series["episode"], series["total"]
    return ("\n== 連載全体の構成と過去の記録 ==\n"
            + json.dumps({"episode": ep, "total": total, "plan": series["plan"],
                          "previousRecaps": series.get("recaps", []),
                          "currentGoal": series["plan"][ep - 1]}, ensure_ascii=False)
            + "\n既出設定・人物の状態を継承する。予定は確定事実ではない。"
            + "\n" + ("今回が最終回。全体の中心的問いを閉じ、重要な伏線を回収する。"
                       if ep == total else "今回は途中の一章。小さな区切りは作るが、全体の問いは閉じず次回に接続する。"))


def start_serial(date, topic, source, n_pages):
    d = new_draft(date, topic, source, n_pages)
    d["serialRequested"] = True
    return d


def continue_serial(date, previous):
    import copy
    old = previous["series"]
    if old["episode"] >= old["total"]:
        raise ValueError("完結済みの作品は続行できません")
    d = new_draft(date, previous["topic"], previous["topicSource"], old["pagesPerEpisode"])
    d["series"] = {**copy.deepcopy(old), "episode": old["episode"] + 1,
                   "offset": old["offset"] + len(previous["pages"]),
                   "previousDate": previous["date"]}
    d["bible"] = copy.deepcopy(previous["bible"])
    d["styles"] = d["bible"].pop("styleSamples", [])
    d["discoveries"] = copy.deepcopy(previous["discoveries"])
    d["flags"] = copy.deepcopy(previous["flags"])
    d["summary"] = previous.get("summary", "")
    d["previousTail"] = "\n\n".join(p["text"] for p in previous["pages"][-2:])
    return d


def writer_get(path):
    if FAKE:
        return load_json(DRAFT.parent / ".private" / path, None)
    return PRIVATE.get(path)


def writer_put(path, data):
    if FAKE:
        save_json(DRAFT.parent / ".private" / path, data)
    else:
        PRIVATE.put(path, data)


def record_path(date):
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise RuntimeError("日付が不正です")
    return f"records/{date}.json"


def latest_serial():
    entries = [e for e in load_json(INDEX, []) if not e.get("edition")]
    if not entries:
        return None
    latest = max(entries, key=lambda e: e["date"])
    if not latest.get("series"):
        return None
    meta = latest["series"]
    if meta["episode"] >= meta["total"]:
        return None
    previous = writer_get(record_path(latest["date"]))
    if (not previous or previous.get("date") != latest["date"]
            or not previous.get("series", {}).get("plan")
            or any(previous["series"].get(k) != meta[k] for k in ("id", "episode", "total"))):
        raise RuntimeError("連載の前回原稿が見つかりません。新規作成せず停止します")
    return previous


def advance(d: dict, save=lambda d: None) -> dict:
    """draft を1手ずつ進める。各手の後で save を呼ぶので、途中で止まっても続きから書ける。"""
    n = d["nPages"]
    if not d["bible"]:
        print(f"[story] 題材: {d['topic'] or '(自動)'} / {n}頁")
        prompt = bible_prompt(d["topic"])
        if d.get("editorialBrief"):
            prompt += "\n" + d["editorialBrief"]
        fake = FAKE_BIBLE
        if d.get("serialRequested"):
            prompt = prompt.replace("短編小説", "3〜7回の日刊連載小説")
            prompt += ("\n連載の長さを題材に応じて3〜7回から決定し、全体の結末まで計画する。"
                       "上記JSONに serialPlan (各回の役割・事件・人物変化・回収予定を示す文字列の配列、3〜7要素) を追加。"
                       "1回目で全体を完結させない。")
            fake = {**FAKE_BIBLE, "serialPlan": ["導入", "展開", "結末"]}
        # 検証に成功した応答だけを下書きへ移す。
        d["bible"] = ask(prompt, 0.9, fake=fake, stage="bible",
                         validate=lambda r: validate_bible(r, serial=bool(d.get("serialRequested"))))
        if d.get("serialRequested"):
            plan = d["bible"]["serialPlan"]
            d["series"] = {"id": d["date"], "episode": 1, "total": len(plan), "plan": plan,
                           "offset": 0, "pagesPerEpisode": n, "recaps": [], "previousDate": None}
        d["styles"] = [d["bible"]["styleSample"]] if d["bible"].get("styleSample") else []
        save(d)
    if not d["arc"]:
        prompt = beats_prompt(d["bible"], n)
        if d.get("series"):
            prompt = prompt.replace("短編のビートシート", "今回の章のビートシート")
            prompt += serial_context(d) + "\nこれまでの要約: " + d["summary"]
            prompt += "\n直前原文: " + d.get("previousTail", "")
            prompt += "\n確定事実: " + json.dumps(d["discoveries"], ensure_ascii=False)
            prompt += "\n伏線: " + json.dumps(d["flags"], ensure_ascii=False)
        arc = ask(prompt, 0.7, fake=_fake_beats(n), stage="beats",
                  validate=lambda r: validate_beats(r, n))["macroArc"]
        d["arc"] = [{**b, "page": i + 1, "intensity": clamp(b.get("intensity"))} for i, b in enumerate(arc[:n])]
        save(d)
    while len(d["pages"]) < n:
        i = len(d["pages"])
        beat = d["arc"][i]
        print(f"[story] {i + 1}頁: {beat.get('beat')} / {beat.get('targetEmotion')}")
        series = d.get("series")
        offset = series["offset"] if series else 0
        global_page = offset + i + 1
        previous_text = d["pages"][-1]["text"] if d["pages"] else d.get("previousTail", "")
        prompt = page_prompt(d["bible"], d["styles"], beat, i + 1, n, previous_text,
                             d["summary"], d["discoveries"], d["flags"])
        if series:
            prompt = prompt.replace("短編（", "連載の今回分（")
            if series["episode"] < series["total"]:
                prompt = prompt.replace("最終頁なので、中心的問いに答えて物語を閉じる。", "今回の最終頁。次回へ接続し、全体は完結させない。")
            prompt += serial_context(d)
            prompt += f"\n全体通算頁: {global_page}。既存の伏線ID・通算頁を維持する。"
            if i + 1 == n:
                prompt += "\nJSONに episodeRecap を追加。今回の出来事・人物の状態/知識・時刻と場所・未解決事項を400〜700字で記録する。"
        r = ask(prompt, 0.9, fake=_fake_page(i + 1), stage=f"page_{i + 1}",
                validate=validate_page)
        text = r["pageText"].strip()
        d["pages"].append({"text": text, "beat": beat})
        d["discoveries"] += [x for x in r.get("newDiscoveries") or [] if isinstance(x, str) and x.strip()]
        for j, f in enumerate(r.get("foreshadowPlanted") or []):
            f = f if isinstance(f, dict) else {"text": str(f)}
            if f.get("text"):
                d["flags"].append({"id": f"fs_{global_page}_{j}", "text": f["text"], "category": f.get("category", "world"),
                                   "importance": clamp(f.get("importance")), "payoffHint": f.get("payoffHint", ""),
                                   "plantedPage": global_page, "paidPage": None})
        paid = set(x for x in r.get("foreshadowPaidOff") or [] if isinstance(x, str))
        for f in d["flags"]:
            if not f["paidPage"] and (f["id"] in paid or f["text"] in paid):
                f["paidPage"] = global_page
        if isinstance(r.get("summary"), str) and r["summary"].strip():
            d["summary"] = r["summary"].strip()
        if series and i + 1 == n:
            d["episodeRecap"] = r.get("episodeRecap") or d["summary"]
        ex = r.get("styleExcerpt") if (i + 1) % 3 == 0 and i + 1 < n else None  # 頼んだ頁だけ採用
        if isinstance(ex, str) and ex.strip() and d["styles"]:
            d["styles"] = d["styles"][:1] + d["styles"][1:][-1:] + [ex.strip()]  # 原＋直近2件
        save(d)
    if d["consistency"] is None:
        if os.environ.get("STORY_CHECK", "1") == "1":
            prompt = check_prompt(d["bible"], d["pages"], d["discoveries"], d["flags"])
            if d.get("series"):
                prompt = prompt.replace("完成した短編", "連載の今回分")
                prompt += serial_context(d) + "\n前回末尾: " + d.get("previousTail", "")
                if d["series"]["episode"] < d["series"]["total"]:
                    prompt += "\n後の回で回収予定の伏線を単に未回収だからという理由で欠陥扱いしない。"
            d["consistency"] = ask(prompt, 0.2,
                                   fake={"issues": [], "overallAssessment": "試運転"},
                                   stage="review", validate=validate_review)
        else:
            d["consistency"] = {"issues": [], "overallAssessment": "（点検は省略）"}
        save(d)
    return d


def to_record(d: dict) -> dict:
    b = d["bible"]
    seed = {k: b.get(k, "") for k in ("genre", "themes", "tone", "protagonistHint")}
    series = d.get("series")
    extra = {}
    if series:
        extra = {"series": {**series, "recaps": series.get("recaps", []) + [
            {"episode": series["episode"], "date": d["date"], "text": d.get("episodeRecap") or d["summary"]}]},
                 "summary": d["summary"]}
    return {**extra, "date": d["date"], "title": b.get("title") or "無題", "topic": d["topic"], "topicSource": d["topicSource"],
            "seed": seed, "bible": {**b, "styleSamples": d["styles"]}, "macroArc": d["arc"], "pages": d["pages"],
            "discoveries": d["discoveries"], "flags": d["flags"], "consistency": d["consistency"],
            "generatedAt": datetime.now(JST).isoformat(timespec="seconds"),
            "model": "fake" if FAKE else (os.environ.get("GEMINI_MODEL", "gemini-flash-latest")
                                          if os.environ.get("GEMINI_API_KEY") else "github-models")}


def to_markdown(rec: dict) -> str:
    b, s = rec["bible"], rec["seed"]
    out = [f"# {rec['title']}", "", f"> {rec['date']}　題材: {rec.get('topic') or '(自動)'}",
           f"> {s.get('genre', '')} / {s.get('tone', '')}", f"> 問い: {b.get('dramaticQuestion', '')}", "", "---", ""]
    if rec.get("series"):
        s_meta = rec["series"]
        out[2:2] = [f"> 連載 第{s_meta['episode']}回 / 全{s_meta['total']}回", ""]
    for i, p in enumerate(rec["pages"]):
        out += [f"## {i + 1}　{p['beat'].get('beat', '')}", ""]
        out += [para.strip() + "\n" for para in p["text"].split("\n") if para.strip()]
    return "\n".join(out) + "\n"


def reader_record(rec):
    # Positive field selection: do not export plans, raw prompts, flags, or reviews.
    out = {k: rec[k] for k in ("date", "title", "topic", "topicSource", "generatedAt", "model") if k in rec}
    out["readerEdition"] = True
    out["seed"] = {k: rec["seed"][k] for k in ("genre", "tone", "themes") if k in rec["seed"]}
    out["bible"] = {k: rec["bible"][k] for k in ("genre", "tone", "dramaticQuestion") if k in rec["bible"]}
    def beat(b):
        return {k: b[k] for k in ("beat", "targetEmotion", "intensity") if k in b}
    out["macroArc"] = [beat(b) for b in rec["macroArc"]]
    out["pages"] = [{"text": p["text"], "beat": beat(p["beat"])} for p in rec["pages"]]
    if rec.get("series"):
        out["series"] = {k: rec["series"][k] for k in ("id", "episode", "total", "offset", "pagesPerEpisode")}
    return out


def save_writer_record(rec, index):
    writer_put(record_path(rec["date"]), rec)
    series = rec.get("series")
    if not series:
        return
    sid, ep, total = series["id"], series["episode"], series["total"]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sid):
        raise RuntimeError("連載IDが不正です")
    earlier = sorted((e for e in index if not e.get("edition")
                      and e.get("series", {}).get("id") == sid
                      and e["series"]["episode"] < ep),
                     key=lambda e: e["series"]["episode"])
    records = [writer_get(record_path(e["date"])) for e in earlier] + [rec]
    if len(records) != ep or any(not r or r.get("series", {}).get("id") != sid
                                or r["series"]["episode"] != i
                                or r["series"]["total"] != total
                                for i, r in enumerate(records, 1)):
        raise RuntimeError("非公開の連載原本に欠落があります")
    writer_put(f"series/{sid}.json", {
        "schemaVersion": 1, "format": "daily-story-series", "seriesId": sid,
        "title": records[0]["title"], "total": total,
        "published": list(range(1, ep+1)), "complete": ep == total, "episodes": records,
    })


def publish(d: dict) -> dict:
    rec = to_record(d)
    date = rec["date"]
    old_index = load_json(INDEX, [])
    save_writer_record(rec, old_index)
    public = reader_record(rec)
    save_json(DATA / f"{date}.json", public)
    md = ARCHIVE / date[:4] / f"{date}.md"
    md.parent.mkdir(parents=True, exist_ok=True)
    md.write_text(to_markdown(public), encoding="utf-8")
    index = [e for e in old_index if e.get("date") != date or e.get("edition")]
    index.append({"date": date, "title": rec["title"], "topic": rec["topic"], "genre": rec["seed"].get("genre", ""),
                  "pages": len(rec["pages"]), "question": rec["bible"].get("dramaticQuestion", "")})
    if rec.get("series"):
        index[-1]["series"] = {k: rec["series"][k] for k in ("id", "episode", "total")}
    index.sort(key=lambda e: e["date"], reverse=True)
    save_json(INDEX, index)
    state = load_json(STATE, {"usedTopics": [], "history": []})
    if rec["topic"] and rec["topicSource"] == "list" and rec["topic"] not in state["usedTopics"]:
        state["usedTopics"].append(rec["topic"])
    state["history"] = ([h for h in state.get("history", []) if h.get("date") != date]
                        + [{"date": date, "topic": rec["topic"], "source": rec["topicSource"], "title": rec["title"],
                            "genre": rec["seed"].get("genre", ""),
                            "seriesId": rec.get("series", {}).get("id") or date}])[-400:]
    save_json(STATE, state)
    return rec


def note(msg: str) -> None:
    print(msg)
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(msg + "\n\n")


WRITER_DIR = HERE / "writer"


def open_writer_store():
    """非公開リポジトリの鍵があればそちら、なければこのリポジトリの story-engine/writer/ に執筆データを置く。"""
    token = os.environ.get("STORY_PRIVATE_STATE_TOKEN", "").strip()
    if token:
        return PrivateStore(token)
    print("[writer] STORY_PRIVATE_STATE_TOKEN なし：執筆データは story-engine/writer/ に保存します")
    return LocalStore(WRITER_DIR)


def main() -> None:
    global PRIVATE
    if not FAKE:
        PRIVATE = open_writer_store()
    today = datetime.now(JST).strftime("%Y-%m-%d")
    force = os.environ.get("STORY_FORCE", "") == "1"
    draft = writer_get("draft.json")
    if draft and (DATA / Path(record_path(draft["date"])).name).exists():
        # A retry after a successful public push must not publish this draft twice.
        draft = None

    if force and draft and (draft.get("series") or draft.get("serialRequested")):
        raise RuntimeError("連載の書きかけをforceで破棄できません。通常実行で再開してください")
    if draft and not force:
        print(f"[story] {draft['date']} の書きかけ（{len(draft['pages'])}/{draft['nPages']}頁）の続きを書きます")
    else:
        date = os.environ.get("STORY_DATE", "").strip() or today
        if (DATA / f"{date}.json").exists() and not force:
            print(f"[story] {date} は書き終わっています（書き直すときは force）")
            return
        existing = load_json(DATA / f"{date}.json", None)
        if force and existing and existing.get("series"):
            raise RuntimeError("公開済みの連載回はforceで変更できません（後続との整合性保護）")
        previous = latest_serial()
        n_pages = max(3, min(12, int(os.environ.get("STORY_PAGES", "") or 6)))
        state = load_json(STATE, {"usedTopics": [], "history": []})
        topic, source = pick_topic(state, os.environ.get("STORY_TOPIC", "").strip() or None)
        if previous:
            if force or date <= previous["date"] or os.environ.get("STORY_TOPIC", "").strip():
                raise RuntimeError("連載中は題材変更・過去回の書き直しができません。通常実行で続きを生成してください")
            draft = continue_serial(date, previous)
        elif force and existing:
            # 既存の独立短編の再生成は旧方式を維持。
            draft = new_draft(date, topic, source, n_pages)
        else:
            draft = start_serial(date, topic, source, n_pages)
        if not previous and source == "auto":
            draft["editorialBrief"] = editorial_brief(state)

    writer_put("draft.json", draft)
    try:
        advance(draft, save=lambda d: writer_put("draft.json", d))
    except (QuotaExhausted, TemporaryAIError) as exc:
        # Return so Actions persists the checkpoint before reporting a deferred publication.
        # Never publish a partial or unchecked manuscript.
        writer_put("draft.json", draft)
        transient = isinstance(exc, TemporaryAIError)
        reason = f"AIの一時障害（{exc}）" if transient else "今日の無料枠切れ"
        note(f"### 未刊行：{reason}で一時停止\n"
             f"{draft['date']}：{len(draft['pages'])}/{draft['nPages']}頁までの執筆データを保存しました。"
             f"次回は同じ原稿から再開します。（AI呼び出し {CALLS['n']} 回）")
        if transient:
            # In Actions, the following Save step must run before marking the job failed.
            output = os.environ.get("GITHUB_OUTPUT")
            if output:
                with open(output, "a", encoding="utf-8") as f:
                    f.write("temporary_failure=true\n")
            else:
                # Local CLI callers should still receive a nonzero exit status.
                raise
        return
    rec = publish(draft)
    note(f"### {rec['date']}『{rec['title']}』\n題材: {rec['topic'] or '(自動)'}／AI呼び出し {CALLS['n']} 回\n\n"
         "制作メモは非公開の執筆データに保存しました。")


if __name__ == "__main__":
    main()

