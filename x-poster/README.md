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

## 認証診断（投稿しない）
Actions → `x-daily-post` → Run workflow で **mode を `diagnose`** にして実行すると、投稿せずに次の2つを検査し、結果を実行画面の Summary に表で出します。
- `GET /2/users/me`：ユーザー認証そのものが通るか
- `POST /2/tweets`（空本文）：投稿エンドポイントで認証が通るか（通れば 400 で弾かれ、投稿はされない）

表には X の `x-transaction-id` も載るので、X への問い合わせにそのまま添付できます。
