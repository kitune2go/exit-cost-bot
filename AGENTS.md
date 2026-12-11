# AI向けメモ

<!-- drive-index:start -->
## Google Drive のファイル（モデルの重み・データ・実験結果）

大きいファイルは GitHub ではなく Google Drive に置いてある。どこに何があるかは目録で調べること。

- 目録の要約: AIDO（`kitune2go/ai-development-orchestrator`、非公開）の `data/drive-index/SUMMARY.md`。全件は同じ場所の `drive_index.json`
- Colab では `/content/drive/MyDrive/_drive_index/` に同じ目録と `drive_lookup.py` がある。パスは直書きせず、`exec(open("/content/drive/MyDrive/_drive_index/drive_lookup.py").read())` のあと `find_weight("名前")` で引く
- 新しいものを Drive に置いたり消したりしたら、目録の作り直しを提案する（マイドライブの `AIDO_Drive目録更新.ipynb` を実行）
- 目録の中身（Drive のファイル名・id の一覧）をこのリポジトリにコピーしない
<!-- drive-index:end -->
