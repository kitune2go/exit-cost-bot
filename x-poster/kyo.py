"""京言葉コメ欄bot — 1日1回、今日のニュースに京都の各時代の人が京言葉で一言ずつ付けて X に投稿する。

・ニュースは Google ニュースの RSS（主要ニュース）から、未投稿の1件を選ぶ
  （事件・事故・災害・政治の話題は避ける）
・コメントは AI が書く。既定は GitHub Models（Actions の GITHUB_TOKEN で動き、キー不要）
  GEMINI_API_KEY を登録すれば Gemini API に切り替わる
・人物はすべて架空。投稿の見出しに「AI」と明記する
・X のキーが無いとき、または DRY_RUN=1 のときは投稿せず内容を表示するだけ（試運転）

片道会計bot（bot.py）とは独立していて、記録も state/kyo.json に分けてある。
"""
import json
import os
import random
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

from bot import MAX_WEIGHT, post_weight, send_to_x, weight

BASE = Path(__file__).resolve().parent
STATE = BASE / "state" / "kyo.json"

# 政治・事件・災害を避けるため、主要ニュースではなく軽めの分野だけから拾う
TOPICS = ["新製品 発表", "テクノロジー 新サービス", "アニメ 映画 公開", "スポーツ 優勝",
          "科学 研究 発見", "グルメ 新商品", "宇宙 探査", "ゲーム 発売"]
RSS = "https://news.google.com/rss/search?q={}&hl=ja&gl=JP&ceid=JP:ja"

# 被害者が出る話題・政治の話題は、架空の人物に茶化させない
NG_WORDS = [
    "死", "殺", "遺体", "事故", "事件", "逮捕", "容疑", "被害", "負傷", "重体", "けが",
    "火災", "地震", "津波", "震災", "豪雨", "災害", "戦争", "攻撃", "空爆", "虐待",
    "自殺", "いじめ", "性的", "わいせつ", "誘拐", "行方不明", "テロ", "裁判", "判決",
    "首相", "大臣", "議員", "選挙", "政党", "自民", "立憲", "維新", "公明", "共産", "国民民主",
    "れいわ", "参政", "大統領", "政権", "政府", "政治", "国会", "議会", "与党", "野党", "候補",
    "知事", "市長", "首長", "選挙", "市長選", "知事選", "総裁選", "代表選", "首脳", "外交", "制裁",
    # 暮らしに直結する制度・身体の話題も、架空の人物には茶化させない
    "給付", "増税", "減税", "税", "年金", "医療", "介護", "保険料", "生活保護", "少子化", "出産",
    "妊娠", "子育て", "不妊", "障害", "病気", "がん", "感染", "移民", "外国人", "難民",
    # 危険を知らせる気象・防災の話題
    "警報", "注意報", "警戒", "避難", "竜巻", "落雷", "雷", "大雨", "大雪", "台風", "暴風", "噴火",
    "土砂", "氾濫", "洪水", "熱中症", "猛暑", "停電", "断水", "注意",
    "内閣", "長官", "官房", "拉致", "北朝鮮", "ロシア", "ウクライナ", "イスラエル", "ガザ", "中国軍",
    "自衛隊", "米軍", "核", "ミサイル", "訴訟", "提訴", "不祥事", "謝罪", "引退", "訃報", "逝去",
]

# 人物は personas.txt から読む（1行1人「id|時代|名前|口調」、# で始まる行は休み）。
# ファイルが無い・読めないときは、下の DEFAULT_PERSONAS で動く。
PERSONAS_FILE = BASE / "personas.txt"

DEFAULT_PERSONAS = [
    {"id": "heian", "name": "宰相の君", "era": "平安",
     "style": "平安の宮廷女房の雅な言葉。〜はべり、〜けり、をかし、あはれ、いと"},
    {"id": "kama", "name": "鴨川端の琵琶法師", "era": "鎌倉",
     "style": "鎌倉の京の琵琶法師の語り口。〜なり、〜けり、あはれなる。何の話でも最後は諸行無常・盛者必衰に持っていく"},
    {"id": "muro", "name": "柳酒屋の亭主", "era": "室町",
     "style": "室町の京の町衆の口語。〜ぢゃ、〜でおりやる、なう"},
    {"id": "momo", "name": "南蛮好きの扇屋", "era": "安土桃山",
     "style": "安土桃山の京の町衆。〜ぢゃ、〜でおりやる、珍しや。新しい物に目がなく、何でも南蛮渡りの品（カステイラ、時計、眼鏡）にたとえてはしゃぐ"},
    {"id": "edo", "name": "呉服屋の隠居", "era": "江戸",
     "style": "江戸期の京の商家言葉。〜どす、〜おす、〜しはる、さかい。勘定高く遠回しに皮肉る"},
    {"id": "baku", "name": "祇園の小菊", "era": "幕末",
     "style": "幕末の祇園の花街言葉。〜どすえ、おおきに、かなんわ、〜しとくれやす"},
    {"id": "meiji", "name": "西陣の織り職人", "era": "明治",
     "style": "明治の西陣の職人言葉。〜や、〜しよる、ほな、あかん、えらいこっちゃ"},
    {"id": "taisho", "name": "吉田のハイカラ書生", "era": "大正",
     "style": "大正の京都の学生。京都弁にカタカナ語まじり、〜どすな、実にモダンや、ハイカラやわ。西洋かぶれで何にでも感心し、哲学めかす"},
    {"id": "showa", "name": "錦のおばあちゃん", "era": "昭和",
     "style": "昭和の京都の年配女性。〜え、〜はる、はんなり、よろしおすな。やわらかく刺す"},
    {"id": "heisei", "name": "百万遍の下宿生", "era": "平成",
     "style": "平成の京都の学生。京都弁まじりの若者言葉、〜やん、知らんけど。理屈っぽく脱線する"},
    {"id": "reiwa", "name": "四条烏丸の会社員", "era": "令和",
     "style": "令和の京都の会社員。今の京都弁、〜してはる、〜やし、しんどいわ。ニュースを職場や暮らしの現実に引き戻してツッコむ"},
    {"id": "kitsune", "name": "伏見のお狐さん", "era": "時代不詳",
     "style": "千年あまり京を見てきた稲荷の狐。はんなりした古い京言葉、〜どすえ、〜やおへんか、コン。人の世の騒ぎを上から面白がり、前の書き込みをまとめて軽く茶化す"},
]


def load_personas() -> list[dict]:
    """personas.txt を読む。書き間違いの行は飛ばし、3人そろわなければ既定の一覧に戻す。"""
    if not PERSONAS_FILE.exists():
        return DEFAULT_PERSONAS
    out, seen = [], set()
    try:
        lines = PERSONAS_FILE.read_text(encoding="utf-8").splitlines()
    except Exception as e:
        print(f"::warning title=Personas::personas.txt が読めません（{e}）。既定の人物で動きます")
        return DEFAULT_PERSONAS
    for n, line in enumerate(lines, 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = [s.strip() for s in line.split("|")]
        if len(parts) != 4 or not all(parts) or parts[0] in seen:
            print(f"::warning title=Personas::personas.txt {n}行目を飛ばしました: {line[:40]}")
            continue
        pid, era, name, style = parts
        seen.add(pid)
        out.append({"id": pid, "era": era, "name": name, "style": style})
    if len(out) < 3:
        print("::warning title=Personas::使える人物が3人未満なので、既定の人物で動きます")
        return DEFAULT_PERSONAS
    return out


PERSONAS = load_personas()


def load_state() -> dict:
    if STATE.exists():
        return json.loads(STATE.read_text(encoding="utf-8"))
    return {"posted_links": [], "history": []}


def save_state(state: dict) -> None:
    state["posted_links"] = state["posted_links"][-300:]
    state["history"] = state["history"][-100:]
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def fetch_news(seen: set[str], limit: int = 6) -> list[dict]:
    """軽めの分野のRSSから、未投稿で除外語を含まない候補を最大 limit 件返す。"""
    topics = TOPICS[:]
    random.shuffle(topics)
    out = []
    for t in topics:
        try:
            url = RSS.format(urllib.parse.quote(t + " when:1d"))
            req = urllib.request.Request(url, headers={"User-Agent": "kyo-bot/1.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                root = ET.fromstring(r.read())
        except Exception as e:
            print(f"[news] {t}: 取得失敗 {e}")
            continue
        for item in list(root.iter("item"))[:8]:
            title = (item.findtext("title") or "").strip()
            link = (item.findtext("link") or "").strip()
            if not title or not link or link in seen or any(w in title for w in NG_WORDS):
                continue
            head, _, source = title.rpartition(" - ")
            head = head or title
            source = source if head != title else ""
            if source:
                head = re.sub(r"\s*[：:｜|]\s*" + re.escape(source) + r"\s*$", "", head)
            head = re.sub(r"^\s*[＜<【\[（(]\s*(画像|写真|動画)\s*\d+\s*/\s*\d+\s*[＞>】\]）)]\s*", "", head)
            head = re.sub(r"\s*[（(]\s*(画像|写真|動画)\s*\d+\s*/\s*\d+\s*[)）]\s*$", "", head)
            head = re.sub(r"\s*[:：]\s*(地域ニュース|ニュース)\s*$", "", head)
            out.append({"title": head, "source": source, "link": link})
            break  # 1分野から1件ずつ
        if len(out) >= limit:
            break
    return out


def _call(url: str, key: str, model: str, prompt: str) -> tuple[int, str]:
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.9,
    }).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
    })
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")
    except Exception as e:  # 通信の一時的な失敗
        return 0, str(e)


def ask_model(prompt: str) -> str:
    """OpenAI 互換のチャットAPIを呼ぶ。GEMINI_API_KEY があれば Gemini、無ければ GitHub Models。
    混雑（429/5xx）のときは待って再試行し、それでもダメなら軽いモデルに切り替える。"""
    if os.environ.get("GEMINI_API_KEY", "").strip():
        url = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
        key = os.environ["GEMINI_API_KEY"].strip()
        models = [os.environ.get("GEMINI_MODEL", "gemini-flash-latest"), "gemini-flash-lite-latest"]
    else:
        url = "https://models.github.ai/inference/chat/completions"
        key = os.environ.get("GITHUB_TOKEN", "").strip()
        models = [os.environ.get("KYO_MODEL", "openai/gpt-4.1-mini")]
        if not key:
            sys.exit("::error title=AI::GITHUB_TOKEN がありません（ワークフローに models: read の権限が要ります）")
    last = ""
    for model in models:
        for attempt in range(3):
            code, text = _call(url, key, model, prompt)
            if code == 200:
                try:
                    return json.loads(text)["choices"][0]["message"]["content"]
                except (ValueError, KeyError, IndexError, TypeError):
                    last = f"{model}: 応答の形が読めません {text[:200]!r}"
                    break
            last = f"{model}: {code} {text.replace(chr(10), ' ')[:200]}"
            print(f"[ai] {last}")
            if code in (0, 429) or code >= 500:
                time.sleep(20 * (attempt + 1))
                continue
            break  # 認証エラーなどは待っても直らない
    sys.exit(f"::error title=AI::AIの呼び出しに失敗しました（{last}）")


def clean(s: str) -> str:
    """改行・URL・メンション・ハッシュタグを取り除く（勝手に人を呼んだりリンクを貼ったりしない）"""
    s = re.sub(r"https?://\S+", "", str(s))
    s = s.replace("@", "＠").replace("#", "＃")
    s = re.sub(r"\s+", " ", s).strip().strip("「」『』\"")
    return s


def make_comments(news: dict, people: list[dict]) -> list[str]:
    cast = "\n".join(f"- id:{p['id']} / {p['name']}（{p['era']}）: {p['style']}" for p in people)
    prompt = f"""現代日本のニュースに、京都の各時代の人がコメント欄で一言ずつ書き込みます。

ニュースの見出し: {news['title']}

書き込む人（全員架空の人物）:
{cast}

ルール:
- 一人一言、京言葉で20〜32字。その時代の知識の範囲で受け止め、知らない物は誤解したり自分の時代の物に置き換えたりしてよい
- 二人目は一人目に返す形にして、軽く言い合う
- 見出しに無いことを事実として付け足さない
- 実在の個人・企業・団体をけなさない。差別や性的な話はしない。皮肉と茶化しは可
- 実在の歴史上の人物を名乗らない

出力はJSONのみ: {{"comments":[{{"p":"人物id","kyo":"京言葉の一言"}}]}}"""
    text = ask_model(prompt)
    m = re.search(r"\{[\s\S]*\}", text)
    if not m:
        sys.exit(f"::error title=AI::形式が読めませんでした: {text[:200]}")
    data = json.loads(m.group(0))
    by_id = {p["id"]: p for p in people}
    lines = []
    for c in data.get("comments", [])[:len(people)]:
        p = by_id.get(c.get("p")) or people[len(lines) % len(people)]
        kyo = clean(c.get("kyo", ""))
        if kyo:
            lines.append(f"{p['name']}（{p['era']}）「{kyo}」")
    if len(lines) < 2:
        sys.exit("::error title=AI::コメントが2件そろいませんでした")
    return lines


def with_link() -> bool:
    # リンク付きの投稿は X API の料金が高いので、既定はリンクなし（媒体名だけ添える）
    return os.environ.get("KYO_WITH_LINK") == "1"


def build_post(news: dict, lines: list[str]) -> str:
    title = news["title"]
    head = "【京言葉コメ欄・AI】"
    tail = news["link"] if with_link() else (f"（出典：{news['source']}）" if news["source"] else "")

    def compose(t, ls):
        return "\n".join([head + t, *ls] + ([tail] if tail else []))

    def w(text):  # URL は 23 として数える
        return post_weight(text.replace("\n" + news["link"], ""), news["link"] if with_link() else None)

    text = compose(title, lines)
    while w(text) > MAX_WEIGHT and len(title) > 12:
        title = title[:-2]
        text = compose(title + "…", lines)
    # それでも長ければ、長いほうのコメントを詰める
    while w(text) > MAX_WEIGHT:
        i = max(range(len(lines)), key=lambda k: weight(lines[k]))
        if weight(lines[i]) < 30:
            break
        lines[i] = lines[i][:-3] + "…」"
        text = compose(title + ("…" if title != news["title"] else ""), lines)
    return text


THREAD_SIZE = 3  # スレッドで返信する人数


def make_thread(news: dict, people: list[dict]) -> list[tuple[dict, str]]:
    """戻り値の書き込みに加えて、news["head"] に瓦版売りの口上を入れる。"""
    """一度のAI呼び出しで、スレッドに並べる全員分の書き込みを作る。"""
    cast = "\n".join(f"- id:{p['id']} / {p['name']}（{p['era']}）: {p['style']}" for p in people)
    order = " → ".join(p["id"] for p in people)
    prompt = f"""現代日本のニュースに、京都の各時代の人がスレッドで順に書き込みます。

ニュースの見出し: {news['title']}

書き込む人（全員架空の人物。この順で一人一回）: {order}
{cast}

ルール:
- 一人一書き込み、京言葉で30〜70字。その時代の知識の範囲で受け止め、知らない物は誤解したり自分の時代の物に置き換えたりしてよい
- 二人目以降は直前の書き込みに返す形にして、言い合い・相づち・脱線を混ぜる。最後の人は軽くオチをつける
- 見出しに無いことを事実として付け足さない。見出しに出てこない人名・作品名・商品名を持ち込まない
- 実在の個人・企業・団体をけなさない。差別や性的な話はしない。皮肉と茶化しは可（向ける先は出来事や時代の変化）
- 性別・出産・身体・容姿・年齢・国籍・病気には触れない
- 実在の歴史上の人物を名乗らない

先に判定: このニュースが次のどれかに当たるなら、書き込みは作らず {{"skip":true,"why":"理由"}} だけを返す。
政治・行政・外交・軍事／事件・事故・裁判／災害・気象の注意喚起／死亡・病気・けが／被害者や遺族のいる話／特定の個人の不祥事や私生活／差別や宗教の対立／実在の人物（芸能人・選手・解説者など）の発言や振る舞いそのものが主題の話

あわせて、江戸期の京の瓦版売り（読売）が通りで呼ばわる口上として、見出しを京言葉で言い換えた一文を作る（25〜45字、見出しの事実を変えない・足さない）。
口上は必ず京言葉（〜どす、〜おす、〜どすえ、〜しはる、さあさ…おくれやす、など）。「ござる」「御座る」「でやんす」「べらんめえ」など江戸や武士の言葉は使わない。

出力はJSONのみ: {{"head":"瓦版売りの口上","comments":[{{"p":"人物id","kyo":"京言葉の書き込み"}}]}}"""
    m = re.search(r"\{[\s\S]*\}", ask_model(prompt))
    if not m:
        sys.exit("::error title=AI::形式が読めませんでした")
    if json.loads(m.group(0)).get("skip"):
        print(f"[skip] {news['title']}: {json.loads(m.group(0)).get('why', '')}")
        return []
    by_id = {p["id"]: p for p in people}
    data = json.loads(m.group(0))
    news["head"] = clean(data.get("head", ""))
    if re.search(r"ござ|御座|でやんす|べらんめ", news["head"]):  # 京言葉でない口上は出さない
        news["head"] = ""
    out = []
    for c in data.get("comments", [])[:len(people)]:
        p = by_id.get(c.get("p")) or people[len(out) % len(people)]
        kyo = clean(c.get("kyo", ""))
        if kyo:
            out.append((p, kyo))
    if len(out) < 2:
        sys.exit("::error title=AI::書き込みが2件そろいませんでした")
    return out


def build_parent(news: dict) -> str:
    """先頭に瓦版売りの京言葉の口上、下に元の見出しと出典を残す。"""
    head = news.get("head") or ""

    def compose(title):
        lines = ["【京言葉コメ欄】"]
        if head:
            lines.append(f"瓦版売り「{head}」")
        src = f"（{news['source']}）" if news["source"] else ""
        lines.append(f"元の見出し：{title}{src}")
        if with_link():
            lines.append(news["link"])
        lines.append("▼返信欄は各時代の京都人（AIが書く架空の人物）。フィクションです")
        return "\n".join(lines)

    def w(text):
        return post_weight(text.replace("\n" + news["link"], ""), news["link"] if with_link() else None)

    title = news["title"]
    text = compose(title)
    while w(text) > MAX_WEIGHT and len(title) > 12:
        title = title[:-2]
        text = compose(title + "…")
    return text


def build_reply(p: dict, kyo: str) -> str:
    text = f"{p['era']}・{p['name']}（AIの架空人物）\n{kyo}"
    while weight(text) > MAX_WEIGHT:
        kyo = kyo[:-2]
        text = f"{p['era']}・{p['name']}（AIの架空人物）\n{kyo}…"
    return text


def post_to_x(text: str, reply_to: str | None = None) -> str:
    from bot import _oauth_session, is_cap_response, XCapReached

    payload = {"text": text}
    if reply_to:
        payload["reply"] = {"in_reply_to_tweet_id": reply_to}
    r = _oauth_session().post("https://api.x.com/2/tweets", json=payload, timeout=30)
    if is_cap_response(r.status_code, r.text):
        raise XCapReached(f"{r.status_code} {r.text}".replace("\n", " ")[:300])
    if r.status_code >= 300:
        msg = f"X への投稿に失敗: {r.status_code} {r.text}".replace("\n", " ")
        print(f"::error title=X API::{msg}")
        raise RuntimeError(msg)
    return r.json()["data"]["id"]


def main_thread(state: dict, news: dict) -> None:
    people = random.sample(PERSONAS, THREAD_SIZE)
    people.sort(key=lambda p: [q["id"] for q in PERSONAS].index(p["id"]))  # 古い時代から順に
    replies = []
    for cand in news:
        items = make_thread(cand, people)
        if items:
            news = cand
            replies = [build_reply(p, kyo) for p, kyo in items]
            break
    if not replies:
        print("今日は扱える話題がありませんでした。休みます。")
        return
    parent = build_parent(news)
    print(f"--- 今日の京言葉コメ欄（スレッド・{1 + len(replies)}件）---")
    print(parent)
    for r in replies:
        print("  └ " + r.replace("\n", "\n    "))

    if os.environ.get("DRY_RUN") == "1" or not os.environ.get("X_API_KEY"):
        print("--- 試運転のため投稿していません ---")
        return

    ids = [post_to_x(parent)]
    print(f"親投稿: https://x.com/i/web/status/{ids[0]}")
    state["posted_links"].append(news["link"])  # 親が出た時点で、同じニュースは二度と使わない
    from bot import XCapReached
    capped = None
    try:
        for r in replies:
            ids.append(post_to_x(r, reply_to=ids[-1]))
            time.sleep(3)
    except XCapReached as e:  # 親は出たので記録は残し、そのあとで「お休み」にする
        capped = e
        print(f"::warning title=Thread::返信の途中で X の月間上限に当たりました（{len(ids) - 1}/{len(replies)}件）")
    except RuntimeError:
        print(f"::warning title=Thread::返信が途中で止まりました（{len(ids) - 1}/{len(replies)}件）")
    state["history"].append({"at": datetime.now(timezone.utc).isoformat(), "ids": ids,
                             "people": [p["id"] for p in people]})
    save_state(state)
    print(f"スレッドを投稿しました: {len(ids)}件")
    if capped:
        raise capped


def main() -> None:
    from bot import skip_if_capped
    skip_if_capped("京言葉コメ欄")
    state = load_state()
    news = fetch_news(set(state["posted_links"]))
    if news and os.environ.get("KYO_THREAD", "1") != "1":
        news = news[0]
    if not news:
        print("投稿できるニュースがありません。今日は休みます。")
        return
    if os.environ.get("KYO_THREAD", "1") == "1":
        main_thread(state, news)
        return
    people = random.sample(PERSONAS, 2)
    lines = make_comments(news, people)
    text = build_post(news, lines)
    w = post_weight(text.replace("\n" + news["link"], ""), news["link"] if with_link() else None)
    print(f"--- 今日の京言葉コメ欄（重み {w}/{MAX_WEIGHT}）---")
    print(text)
    if w > MAX_WEIGHT:
        sys.exit("::error title=Length::長すぎて投稿できません")

    if os.environ.get("DRY_RUN") == "1" or not os.environ.get("X_API_KEY"):
        print("--- 試運転のため投稿していません ---")
        return

    tweet_id = send_to_x(text)
    print(f"投稿しました: https://x.com/i/web/status/{tweet_id}")
    state["posted_links"].append(news["link"])
    state["history"].append({"at": datetime.now(timezone.utc).isoformat(),
                             "id": tweet_id, "people": [p["id"] for p in people]})
    save_state(state)


if __name__ == "__main__":
    from bot import run_with_cap
    run_with_cap("京言葉コメ欄", main)
