# x-poster（X 自動投稿）

EXIT COST 本体（Webアプリ）とは独立した、X への1日1回の自動投稿です。AI は使いません。GitHub Actions だけで動くので、サーバーは不要です。

- **ニュース連動型**：直近24時間に情報漏洩・お詫びのニュースがあれば「【報道】見出し＋一言＋記事リンク」を投稿。企業を名指しで批判する文は付けません。
- **警句型**：該当ニュースがない日は `posts.txt` の警句を上から順に投稿（最後まで行ったら先頭へ）。

費用の目安：警句1件 約0.015ドル、リンク付きニュース1件 約0.20ドル。月に数ドル以内。

## 設定（最初の1回だけ）

1. bot に投稿させたい X アカウントで https://developer.x.com にログインし、アプリを作成。クレジットを5〜10ドル購入。
2. アプリの **User authentication settings** で権限を **Read and write** に。
3. **Keys and tokens** で API Key / API Key Secret / Access Token / Access Token Secret を発行（Access Token は権限変更の**後**に発行）。
4. このリポジトリの **Settings → Secrets and variables → Actions** に4つ登録：
   `X_API_KEY` / `X_API_SECRET` / `X_ACCESS_TOKEN` / `X_ACCESS_SECRET`
5. **Actions** タブ → `x-daily-post` → **Run workflow** で試しに1回投稿。以降は毎日 20:43 に自動。
6. X のアカウント設定で「自動化されたアカウント」ラベルを付ける。

キー未登録のうちは、Actions が動いても投稿せずに内容を表示するだけです。

## 調整
- 警句：`posts.txt`（1行1投稿、全角140字まで）
- 時刻：`.github/workflows/x-post.yml` の `cron`（日本時間−9時間）
- 警句だけ／ニュースだけ：同ファイルの `BOT_MODE` を `aphorism` / `news` に

## 京言葉コメ欄（もう一つの投稿）
`kyo.py` と `.github/workflows/kyo-post.yml` は、上の投稿とは別に動く2本目の bot です。毎日 12:17（日本時間）に、Google ニュースのテクノロジー・エンタメ・スポーツ・科学の分野から1件選び、京都の各時代の架空の人物2人（平安の女房、幕末の祇園の芸妓など7人から無作為）が京言葉で一言ずつ付けて投稿します。

- **AI**：Gemini API の無料枠（Secrets の `GEMINI_API_KEY`）。混雑で断られたときは待って再試行し、それでもダメなら軽いモデル（flash-lite）に切り替えます。キーが無いと GitHub Models を試しますが、2026-11時点では応答が返らず使えませんでした。
- **形**：親投稿（見出し＋出典）に、京都の各時代の架空の人物3人が順に返信していくスレッド（親＋返信3件）。3人分の書き込みはAIを1回呼ぶだけで作ります。1件だけの投稿に戻すときは env に `KYO_THREAD: "0"`。
- **避ける話題**：二重に止めます。まず見出しの除外語（`kyo.py` の `NG_WORDS`）で外し、次に書く前にAIが「政治・事件・災害・被害者のいる話・病気・個人の不祥事」などに当たるか判定し、当たれば次の候補へ進みます。
- **表示**：見出しに「AI」と入れ、人物はすべて架空です。
- **試運転**：Actions → `kyo-daily-post` → Run workflow。mode の既定は `dry`（投稿せず内容だけ表示）。よければ `post` で本番。
- **記録**：投稿済みのニュースは `state/kyo.json`（片道会計bot の記録とは別）。
- **リンク**：既定はリンクなしで媒体名だけ添えます（X API の料金がリンク付きだと約13倍になるため）。記事リンクも付けたいときはワークフローの env に `KYO_WITH_LINK: "1"` を足してください。
- 費用の目安：スレッド1回（4件）で約0.06ドル。リンクなし1件 約0.015ドル、リンク付き 約0.20ドル（X API）。AI は無料枠内。

## 他力選曲（3本目の投稿）
`tariki.py` と `.github/workflows/tariki-post.yml` は、まだほとんど誰にも聴かれていない新曲を毎日 16:29（日本時間）に1曲紹介する bot です。

- **選び方**：目利きはしません。YouTube の音楽カテゴリから「オリジナル曲」「自作曲」などで、公開後24〜72時間の動画を集め、**再生数がいちばん少ないもの**を選びます（同数なら無作為）。
- **外すもの**：歌ってみた・カバー・切り抜きなど他人の曲、AI生成曲、登録者1000人超のチャンネル、ショート（60秒未満）と15分超、一度紹介したチャンネル。
- **曲は上げない**：曲名・チャンネル名・YouTube のリンクを載せるだけで、再生は作者のところへ行きます。
- **掲載お断り**：`tariki-optout.txt` にチャンネルIDか動画IDを書けば、二度と拾いません。
- **キー**：Secrets の `YOUTUBE_API_KEY`。無ければ `GEMINI_API_KEY`（同じ Google のキー）を試します。`YouTube Data API v3 が有効になっていません` と出たら、そのキーの Google Cloud プロジェクトで YouTube Data API v3 を有効にしてください。YouTube API は無料枠内（1回あたり約300ユニット／1日1万）。
- **試運転**：Actions → `tariki-daily-post` → Run workflow（mode の既定は `dry`）。
- **記録**：`state/tariki.json`。
- 費用の目安：リンク付き1件 約0.20ドル（X API）。毎日で月6ドル前後。

## 認証診断（投稿しない）
Actions → `x-daily-post` → Run workflow で **mode を `diagnose`** にして実行すると、投稿せずに次の2つを検査し、結果を実行画面の Summary に表で出します。
- `GET /2/users/me`：ユーザー認証そのものが通るか
- `POST /2/tweets`（空本文）：投稿エンドポイントで認証が通るか（通れば 400 で弾かれ、投稿はされない）

表には X の `x-transaction-id` も載るので、X への問い合わせにそのまま添付できます。
