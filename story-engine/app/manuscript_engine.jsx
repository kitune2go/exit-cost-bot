// ============================================================
// 物語生成機関 / Story Engine
// version: 0.3
// 主な機能: bible/beats/pages 三層生成、ローリング文体、伏線管理、
// ページ微調整・再生成、整合性チェック、APIリトライ、保存・延長
// ============================================================
import { useState, useRef, useEffect } from 'react';
import {
  ChevronLeft, ChevronRight, RotateCcw, Eye, EyeOff,
  Loader2, Sparkles, ChevronDown, ChevronUp, Pencil, BookOpen,
  RefreshCw, Save, Download, FolderOpen, Upload, Plus, Trash2,
  Edit3, Check, X, ShieldAlert, AlertTriangle
} from 'lucide-react';
import {
  LineChart, Line, XAxis, YAxis, ReferenceDot, ReferenceLine,
  ResponsiveContainer, CartesianGrid
} from 'recharts';

// ============================================================
// API 設定 (将来の自前ホスト時に差し替えるポイント)
// ============================================================
// 現状: Claude.ai Artifact 環境のプロキシ経由で api.anthropic.com を直接叩く。
// 認証ヘッダー (x-api-key, anthropic-version) は Artifact 環境が自動付与。
//
// ▼ 自前ホストする場合の最小手順:
// 1. API_ENDPOINT を自前のサーバ関数 URL に変更 (例: '/api/claude')
// 2. サーバ側 (Cloudflare Workers / Vercel Edge / Next.js API Route 等) で:
//    - 環境変数から ANTHROPIC_API_KEY を読み込む
//    - 'x-api-key', 'anthropic-version': '2023-06-01', 'content-type' を付与
//    - リクエストボディをそのまま Anthropic に転送、レスポンスを返す
// 3. URL が漏れた時の保険として、共有秘密トークンによる簡易認証と
//    1日/IP あたりのリクエスト上限 (コスト暴走対策) を入れる
// 4. MODEL は Anthropic Models API で最新版を確認 (固定値は古くなる)
// ============================================================

const API_ENDPOINT = 'https://api.anthropic.com/v1/messages';
const MODEL = 'claude-sonnet-4-20250514';

// ============================================================
// 永続化ストレージ (localStorage 経由・利用不可ならインメモリ)
// ============================================================
// Artifact プレビュー環境では localStorage が制限されるため try/catch で
// グレースフルに退避。自前ホスト時はそのまま動作する。
const STORAGE_PREFIX = 'storyEngine.v1.';
const STORAGE_INDEX_KEY = 'storyEngine.v1.__index__';

function safeLS() {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return null;
    const k = '__se_test__';
    window.localStorage.setItem(k, '1');
    window.localStorage.removeItem(k);
    return window.localStorage;
  } catch { return null; }
}

function listSavedStories() {
  const ls = safeLS();
  if (!ls) return [];
  try {
    const raw = ls.getItem(STORAGE_INDEX_KEY);
    const idx = raw ? JSON.parse(raw) : [];
    return Array.isArray(idx) ? idx.sort((a, b) => (b.savedAt || 0) - (a.savedAt || 0)) : [];
  } catch { return []; }
}

function saveStoryToLS(name, state) {
  const ls = safeLS();
  if (!ls) return { ok: false, reason: 'localStorage 利用不可 (artifact プレビュー環境)' };
  try {
    const payload = { ...state, savedAt: Date.now(), version: 1 };
    ls.setItem(STORAGE_PREFIX + name, JSON.stringify(payload));
    const idx = listSavedStories().filter(x => x.name !== name);
    idx.push({ name, savedAt: payload.savedAt, pageCount: state.seed?.pageCount, genre: state.seed?.genre });
    ls.setItem(STORAGE_INDEX_KEY, JSON.stringify(idx));
    return { ok: true };
  } catch (e) {
    return { ok: false, reason: e.message };
  }
}

function loadStoryFromLS(name) {
  const ls = safeLS();
  if (!ls) return null;
  try {
    const raw = ls.getItem(STORAGE_PREFIX + name);
    return raw ? JSON.parse(raw) : null;
  } catch { return null; }
}

function deleteStoryFromLS(name) {
  const ls = safeLS();
  if (!ls) return;
  try {
    ls.removeItem(STORAGE_PREFIX + name);
    const idx = listSavedStories().filter(x => x.name !== name);
    ls.setItem(STORAGE_INDEX_KEY, JSON.stringify(idx));
  } catch {}
}

// すべての保存データを消去 (キャッシュ完全クリア)
function clearAllStorageData() {
  const ls = safeLS();
  if (!ls) return { ok: false, count: 0 };
  try {
    let count = 0;
    const keysToRemove = [];
    for (let i = 0; i < ls.length; i++) {
      const k = ls.key(i);
      if (k && k.startsWith('storyEngine.')) {
        keysToRemove.push(k);
      }
    }
    keysToRemove.forEach(k => { ls.removeItem(k); count++; });
    return { ok: true, count };
  } catch (e) {
    return { ok: false, count: 0, reason: e.message };
  }
}

// ============================================================
// ダウンロード/インポート
// ============================================================
function downloadFile(content, filename, mime) {
  if (typeof window === 'undefined') return;
  const blob = new Blob([content], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  setTimeout(() => URL.revokeObjectURL(url), 100);
}

function exportAsMarkdown(state) {
  const { bp, pages, seed } = state;
  const lines = [];
  const title = bp?.dramaticQuestion ? bp.dramaticQuestion.replace(/[「」]/g, '') : '無題';
  lines.push(`# ${title}`);
  lines.push('');
  lines.push(`> ${seed?.genre || ''} / ${seed?.tone || ''}`);
  if (seed?.themes) lines.push(`> 主題: ${seed.themes}`);
  lines.push('');
  lines.push('---');
  lines.push('');
  pages.forEach((p, i) => {
    if (!p) return;
    lines.push(`## 第${i + 1}頁 — ${p.beat?.beat || ''}`);
    if (p.beat?.targetEmotion) lines.push(`*${p.beat.targetEmotion} / ${p.beat.eventType || ''}*`);
    lines.push('');
    p.text.split('\n').filter(s => s.trim()).forEach(para => {
      lines.push(para);
      lines.push('');
    });
  });
  return lines.join('\n');
}

function exportAsJSON(state) {
  return JSON.stringify({ ...state, version: 1, exportedAt: Date.now() }, null, 2);
}

async function readJSONFile(file) {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onload = () => {
      try { resolve(JSON.parse(r.result)); }
      catch (e) { reject(new Error('JSONとして読めません: ' + e.message)); }
    };
    r.onerror = () => reject(new Error('読み込み失敗'));
    r.readAsText(file);
  });
}

// ============================================================
// 美術設定 - 校正刷り風 (galley proof aesthetic)
// ============================================================
const PAPER = '#f4ebd9';
const PAPER_LIGHT = '#fbf6e8';
const INK = '#1c1814';
const RED = '#b8302c';
const RED_FAINT = '#d4827e';
const BLUE = '#2c3a7a';

const fJP = "font-['Noto_Serif_JP']";
const fDisp = "font-['Cormorant_Garamond']";
const fMono = "font-['JetBrains_Mono']";

const STYLES = `
@import url('https://fonts.googleapis.com/css2?family=Noto+Serif+JP:wght@400;500;700&family=Cormorant+Garamond:ital,wght@0,400;0,600;1,400;1,600&family=JetBrains+Mono:wght@400;500&display=swap');

@keyframes pageturn {
  from { opacity: 0; transform: translateY(12px); }
  to { opacity: 1; transform: translateY(0); }
}
.page-fade { animation: pageturn 0.6s ease-out; }

@keyframes ink-pulse {
  0%, 100% { opacity: 0.95; }
  50% { opacity: 0.5; }
}
.ink-pulse { animation: ink-pulse 1.8s ease-in-out infinite; }

body { font-feature-settings: "palt"; }

.prose-jp p {
  text-indent: 1em;
  margin-bottom: 1.2em;
  line-height: 2.0;
  letter-spacing: 0.04em;
}
`;

// ============================================================
// プロンプト
// ============================================================
const autoSeedP = () => `物語の出発点となるシード(ジャンル/主題/トーン/主人公像)を自動生成します。

要件:
- ありきたりな組み合わせを避ける(普通の異世界転生・普通の高校生など×)
- 緊張感を孕む、独自の組み合わせ
- 主人公は職業/環境/特異な状況の三点で具体化
- 主題は3つ、互いに緊張関係を持つもの
- トーンは複数の形容詞をカンマ区切りで(必ずニュアンスの矛盾を含む例: 「乾いた、しかし時に過剰に詩的」)

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "genre": "ジャンルと副題(例: 私小説風SF, 終末日常譚)",
  "themes": "主題1, 主題2, 主題3",
  "tone": "トーン(複数の形容詞)",
  "protagonistHint": "主人公の像(職業・環境・特異な状況の組合せ)"
}`;

const bibleP = (s) => `物語の聖典(character bible)を設計します。

ジャンル: ${s.genre}
主題: ${s.themes}
トーン: ${s.tone}
主人公のヒント: ${s.protagonistHint}

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "world": { "setting": "舞台(場所)", "era": "時代", "rules": "世界に固有のルールや前提" },
  "characters": [
    { "name": "名前", "role": "protagonist|antagonist|catalyst|mirror", "want": "外的目標(表層の欲求)", "need": "内的成長(本質的に必要なもの)", "flaw": "欠点・弱点", "voice": "話し方・口調の特徴" }
  ],
  "dramaticQuestion": "物語全体が答える中心的な問い(一文)",
  "themes": ["主題1", "主題2", "主題3"],
  "styleSample": "実際の物語の文体を完璧に体現する2文の見本(指定トーンを精密に反映)",
  "foreshadowSeeds": ["序盤に植えるべき伏線候補3個"]
}

要件:
- キャラクターは2-3人
- styleSampleはトーンと一切ずれないこと(これが全ページの文体規範になる)
- dramaticQuestionは抽象的すぎず具体的すぎず`;

const beatsP = (bible, n) => `以下の聖典から、${n}ページの物語のビートシートを設計します。

${JSON.stringify(bible)}

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "macroArc": [
    { "page": 1, "beat": "ビート名(例: 序景, 触媒, 中点, 暗夜, 結景)", "function": "このビートの物語上の機能", "targetEmotion": "目標感情(例: 倦怠, 危惧, 諦念, 焦燥)", "intensity": 0.3, "eventType": "出来事の型(出会い|発見|喪失|裏切り|告白|邂逅|拒絶|決断 のいずれか)" }
  ]
}

要件:
- 厳密に${n}個のエントリ
- intensityは0.0〜1.0の物語的緊張度。中点(${Math.ceil(n/2)}p前後)で偽の山(0.6-0.7)、終盤(${Math.max(2, n - 1)}p)で最高潮(0.9-1.0)、最終ページ(${n}p)で解放(0.4-0.6)の弧を描くこと
- 同じeventTypeを連続させないこと(同じ感情でも別の出来事の型で表現)
- targetEmotionも単調にせず、緊張のなかに陰影を持たせること
- 三幕構成または起承転結を意識`;

const extendBeatsP = ({ bp, lastPageText, addCount, startPage }) => `既存の物語を${addCount}ページ延長するためのビートシートを設計します。

== 既存の聖典 ==
世界: ${JSON.stringify(bp.world)}
人物: ${JSON.stringify(bp.characters)}
中心的問い: ${bp.dramaticQuestion}

== 既存のビート列 (これまで書かれたもの) ==
${bp.macroArc.map(b => `${b.page}p: ${b.beat} / ${b.targetEmotion} / ${b.eventType} / 強度${b.intensity}`).join('\n')}

== 物語の現状 (最終ページ全文) ==
${lastPageText || '(まだなし)'}

要件:
- 既存物語の終結を「実は終わっていなかった」「新たな波の到来」「より深い真実の発覚」などで再起動させる
- 単なる続編ではなく、第二の弧を作る
- 最初の延長ページは強度0.4-0.6から立ち上がる(終結直後の沈黙、または小さな違和感)
- 中盤で新たな山(0.7-0.85)、終盤で新たな解放
- 同じeventTypeを連続させない、既存と異なる出来事の型を選ぶ

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "macroArc": [
    { "page": ${startPage}, "beat": "ビート名", "function": "物語上の機能", "targetEmotion": "目標感情", "intensity": 0.5, "eventType": "出来事の型" }
  ]
}

要件: 厳密に${addCount}個のエントリ、page は ${startPage} から ${startPage + addCount - 1} まで`;

const CATEGORY_LABEL = {
  object: '物体・小道具',
  relation: '人間関係',
  world: '世界設定の謎',
  debt: '約束・感情的負債',
};

const pageP = ({ bp, n, beat, last, sum, dis, of, iv }) => `物語の${n}ページ目を執筆します。

== 不変の核 ==
世界: ${JSON.stringify(bp.world)}
人物: ${JSON.stringify(bp.characters)}
中心的問い: ${bp.dramaticQuestion}
文体見本(完全に同じ文体・リズムで書くこと):
${getStyleSamples(bp).map(s => `「${s}」`).join('\n')}

== 既出の発見(これまでに確定した世界/人物の事実) ==
${dis.length ? dis.map(d => `- ${d}`).join('\n') : '(まだなし)'}

== 未回収の伏線(IDで参照、必要に応じて回収可) ==
${of.length ? of.map(f => `- [${f.id}] (${CATEGORY_LABEL[f.category] || f.category} / 重要度${f.importance.toFixed(1)} / ${f.plantedPage}p設置)
  内容: ${f.text}
  回収案: ${f.payoffHint || '(未指定)'}`).join('\n') : '(なし)'}

== これまでの圧縮サマリ ==
${sum || '(物語の始まり)'}

== 直前のページ全文(連続性のため) ==
${last || '(最初のページ)'}

== 今回のビート ==
ビート: ${beat.beat} — ${beat.function}
目標感情: ${beat.targetEmotion}(強度 ${beat.intensity})
出来事の型: ${beat.eventType}
${iv ? `\n== 読者からの介入指示 ==\n${iv}\n(この指示を満たしつつビートも達成すること)` : ''}

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "pageText": "本文(350字前後の日本語、文体見本と完全一致、段落の改行は\\nで区切る)",
  "newDiscoveries": ["この回で初めて確定した世界/人物の事実(なければ空配列)"],
  "foreshadowPlanted": [
    {
      "text": "新たに植えた伏線(後に回収可能なフック)",
      "category": "object か relation か world か debt のいずれか",
      "importance": 0.0から1.0(本筋への重さ),
      "payoffHint": "この伏線をどう回収すべきかの簡潔な構想"
    }
  ],
  "foreshadowPaidOff": ["回収した既存伏線のid文字列(例: fs_001)、なければ空配列"]
}

注意:
- pageTextは目標感情を達成し、出来事の型に沿うこと
- 文体見本のリズム・語彙・密度を厳守
- 直前ページから自然に接続(時間的・場面的な飛躍をしない)
- 既出の発見と矛盾しないこと
- 重要度0.7以上の未回収伏線は、機械的にではなく自然な流れで回収を検討
- 一気に多数の伏線を植えない(1ページあたり0〜2個が目安)`;

// 過去ページを既存サマリに折り畳み、圧縮履歴として更新するプロンプト
const foldP = ({ prevSummary, pageText, beat, openFlags }) => `物語の圧縮サマリを更新します。

== 既存サマリ ==
${prevSummary || '(まだなし - これが最初の折り畳み)'}

== 折り畳むべき新ページ(ビート: ${beat.beat} / 目標感情: ${beat.targetEmotion}) ==
${pageText}

== 未回収の伏線(必ず参照を残すこと) ==
${openFlags.length ? openFlags.map(f => `- [${f.id}] ${f.text}`).join('\n') : '(なし)'}

== 圧縮の優先順位 ==
1. 未回収伏線への参照とその状況
2. キャラクター関係・内面の変化
3. 場面転換と象徴的事物
4. 個別の描写は捨ててよい
5. 感情的なニュアンスは構造的に保持

出力は600字以内。簡潔だが情景・感情の質感は保つこと。
時系列で書かず、物語的構造として書く(誰が何を抱え、何が未解決か、どこに向かいつつあるか)。

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "summary": "更新された圧縮サマリ"
}`;

// 文体見本のリストを取得 (rolling 更新で複数になる、後方互換)
function getStyleSamples(bp) {
  if (Array.isArray(bp.styleSamples) && bp.styleSamples.length > 0) {
    return bp.styleSamples;
  }
  return bp.styleSample ? [bp.styleSample] : [];
}

// 部分修正(微調整) — 元本文の構造を最大限保持しつつ指示箇所のみ書き換え
const microEditP = ({ bp, page, beat, instruction }) => `物語の特定ページを部分修正します。元の本文の構造・トーン・展開は最大限保持し、指示された箇所のみを最小限改訂してください。

== 不変の核 ==
世界: ${JSON.stringify(bp.world)}
人物: ${JSON.stringify(bp.characters)}
中心的問い: ${bp.dramaticQuestion}
文体見本(完全に同じ文体・リズムで書くこと):
${getStyleSamples(bp).map(s => `「${s}」`).join('\n')}

== このページのビート ==
${beat.beat} / 目標感情: ${beat.targetEmotion} / 出来事の型: ${beat.eventType}

== 現在のページ全文 ==
${page.text}

== 修正指示 ==
${instruction}

要件:
- 修正指示に明示的に関係する箇所だけを書き換える
- それ以外の文章は一字一句そのまま維持すること(これは厳守)
- 修正の波及で生じる小さな整合性調整(時制・接続詞など)は許容
- ビートと感情線への準拠は保持
- 文体見本のリズム・語彙密度を維持

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "pageText": "修正後の本文(段落の改行は\\nで区切る)",
  "revisionSummary": "何をどう変えたか(30字以内)"
}`;

// 文体見本の動的更新 — 実際に生成された段落から代表的な抜粋を選定
const styleExtractP = ({ recentPages, originalSample }) => `以下の最近のページから、文体規範として最も適切な「2文程度の代表的な抜粋」を1つ選んでください。これは今後のページ生成の文体アンカーとして使われます。

== オリジナルの文体見本(理想) ==
${originalSample}

== 最近のページ本文 ==
${recentPages.map((p, i) => `[Page ${i + 1}]\n${p.text}`).join('\n\n')}

選定基準(優先度順):
1. オリジナル文体見本のリズム・語彙密度・温度感に最も近い箇所
2. 物語固有の世界観・キャラクター性が滲み出ている箇所
3. 抜粋単独で読んでも意味が完結する箇所
4. 文体的にやや崩れている箇所は避ける(規範として機能しない)

要件:
- 抜粋は2文程度、長すぎないこと
- 抜粋元のページから連続した文を改変・要約せずそのまま引く

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "excerpt": "選んだ2文",
  "rationale": "なぜこれを選んだか(30字以内)"
}`;

// 整合性チェック — 全ページから矛盾を検出
const consistencyP = ({ bp, pages, discoveries, flags }) => `物語の整合性を点検します。複数の観点から矛盾・破綻・違和感を検出してください。

== 聖典 ==
世界: ${JSON.stringify(bp.world)}
人物: ${JSON.stringify(bp.characters)}
中心的問い: ${bp.dramaticQuestion}

== 確定した発見 ==
${discoveries.length ? discoveries.map((d, i) => `${i + 1}. ${d}`).join('\n') : '(なし)'}

== 伏線(全) ==
${flags.length ? flags.map(f => `[${f.id}] ${f.text} (${f.plantedPage}p設置${f.paidPage ? ` / ${f.paidPage}pで回収` : ' / 未回収'}, 重要度${(f.importance ?? 0.5).toFixed(1)})`).join('\n') : '(なし)'}

== 全ページ本文 ==
${pages.filter(p => p).map((p, i) => `[Page ${i + 1}: ${p.beat?.beat || ''} / ${p.beat?.targetEmotion || ''}]\n${p.text}`).join('\n\n')}

検出する矛盾の観点:
1. キャラの設定矛盾(性格・能力・所持物・関係性が前後で食い違う)
2. 世界観の矛盾(規則・時代・地理が首尾一貫しない)
3. 時系列の矛盾(出来事の順序、季節・時間帯の整合性)
4. 重要度0.7以上の伏線が終盤に近づいても未回収
5. 文体・トーンの著しい逸脱

JSONのみで返答してください。マークダウンのコードフェンス、前置き、後置き、説明文を一切含めず、{ から始まり } で終わる純粋なJSONオブジェクトを直接出力すること。

{
  "issues": [
    {
      "severity": "high",
      "category": "character",
      "description": "矛盾内容の簡潔な説明",
      "relatedPages": [3, 5],
      "suggestion": "解消のための具体提案"
    }
  ],
  "overallAssessment": "全体的な整合性評価(60字以内)"
}

severity は high|medium|low、category は character|world|timeline|foreshadow|tone のいずれか。
矛盾が見当たらない場合は issues を空配列にする。`;

// ============================================================
// API
// ============================================================
// API リトライの観測者 (UI から購読してインジケータ表示)
let __retryObserver = null;
function setRetryObserver(fn) { __retryObserver = fn; }

async function withRetry(fn, opts = {}) {
  const { maxAttempts = 3, baseDelayMs = 1500 } = opts;
  let lastErr;
  for (let attempt = 1; attempt <= maxAttempts; attempt++) {
    try {
      return await fn();
    } catch (err) {
      lastErr = err;
      // 4xx 系 (auth, bad request) はリトライしても意味がない、ただし 429 (rate limit) は除外
      if (err.status && err.status >= 400 && err.status < 500 && err.status !== 429) {
        throw err;
      }
      if (attempt >= maxAttempts) break;
      const delay = baseDelayMs * Math.pow(2, attempt - 1) + Math.floor(Math.random() * 500);
      if (__retryObserver) __retryObserver({ attempt, maxAttempts, delay, error: err });
      await new Promise(r => setTimeout(r, delay));
    }
  }
  throw lastErr;
}

async function callClaude(prompt, maxTokens = 4096) {
  return withRetry(async () => {
    const r = await fetch(API_ENDPOINT, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        model: MODEL,
        max_tokens: maxTokens,
        messages: [{ role: 'user', content: prompt }],
      }),
    });
    if (!r.ok) {
      const txt = await r.text().catch(() => '');
      const err = new Error(`API error ${r.status}: ${txt.slice(0, 200)}`);
      err.status = r.status;
      throw err;
    }
    const data = await r.json();
    return data.content.filter(c => c.type === 'text').map(c => c.text).join('\n');
  });
}

// JSON 構造化出力ヘルパー
async function callClaudeJSON(prompt, maxTokens = 4096) {
  const raw = await callClaude(prompt, maxTokens);
  try {
    return extractJSON(raw);
  } catch (e) {
    // JSON 抽出失敗時は応答の一部を含めた診断メッセージを投げる
    const head = raw.trim().slice(0, 400);
    const tail = raw.trim().slice(-200);
    throw new Error(
      `${e.message}\n--- 応答先頭 ---\n${head}\n--- 応答末尾 ---\n${tail}`
    );
  }
}

// 切断・不正な JSON を自動修復してパース (最後の砦)
function extractJSON(text) {
  let s = text.trim();
  s = s.replace(/^```(?:json)?\s*/i, '').replace(/\s*```\s*$/i, '');
  const start = s.indexOf('{');
  if (start === -1) throw new Error('応答にJSONが含まれません: ' + text.slice(0, 200));
  s = s.substring(start);

  // ① そのままパース
  try { return JSON.parse(s); } catch (e1) {
    // ② 文字列内の未エスケープ制御文字をエスケープしてから再試行
    //    (日本語生成で最も多い破綻パターン: pageText 内に生の改行)
    try {
      const sanitized = sanitizeStringContents(s);
      return JSON.parse(sanitized);
    } catch (e2) {
      // ③ 切断・括弧不一致を修復
      try {
        const sanitized = sanitizeStringContents(s);
        return repairAndParse(sanitized, e2);
      } catch (e3) {
        // ④ サニタイズ前の生文字列でも修復試行
        return repairAndParse(s, e1);
      }
    }
  }
}

// 文字列値の中にある生の制御文字 (改行/タブ/CR) をエスケープ済みに変換。
// JSON 文字列の外側にある改行・空白はそのまま (フォーマット用)。
function sanitizeStringContents(s) {
  let out = '';
  let inStr = false;
  let escape = false;
  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (!inStr) {
      if (c === '"') { inStr = true; out += c; continue; }
      out += c;
      continue;
    }
    // 文字列内
    if (escape) { out += c; escape = false; continue; }
    if (c === '\\') { out += c; escape = true; continue; }
    if (c === '"') { inStr = false; out += c; continue; }
    // 制御文字をエスケープ
    if (c === '\n') { out += '\\n'; continue; }
    if (c === '\r') { out += '\\r'; continue; }
    if (c === '\t') { out += '\\t'; continue; }
    const code = c.charCodeAt(0);
    if (code < 0x20) { out += '\\u' + code.toString(16).padStart(4, '0'); continue; }
    out += c;
  }
  return out;
}

function repairAndParse(s, originalError) {
  // 文字列内/外の状態を追跡しながら開いた括弧と文字列をスキャン
  const stack = [];
  let inString = false;
  let escape = false;

  for (let i = 0; i < s.length; i++) {
    const c = s[i];
    if (escape) { escape = false; continue; }
    if (c === '\\' && inString) { escape = true; continue; }
    if (c === '"') { inString = !inString; continue; }
    if (inString) continue;
    if (c === '{' || c === '[') stack.push(c);
    else if (c === '}' || c === ']') stack.pop();
  }

  let attempt = s;
  // 開いたままの文字列を閉じる
  if (inString) attempt += '"';
  // 末尾の不完全な要素を削る (カンマで終わる, "key": で終わる, など)
  attempt = attempt.replace(/,\s*$/, '');
  attempt = attempt.replace(/"\s*:\s*$/, '');
  attempt = attempt.replace(/,\s*"[^"]*"\s*:\s*$/, '');
  // 開いたままの括弧を閉じる
  while (stack.length > 0) {
    attempt += stack.pop() === '{' ? '}' : ']';
  }

  try {
    return JSON.parse(attempt);
  } catch (e) {
    // 段階的に末尾を切り詰めて再試行
    for (let cut = attempt.length - 1; cut > 200; cut -= 20) {
      try {
        let candidate = attempt.substring(0, cut);
        // 開きカッコの再カウント
        const stk = [];
        let inStr = false;
        let esc = false;
        for (let j = 0; j < candidate.length; j++) {
          const c = candidate[j];
          if (esc) { esc = false; continue; }
          if (c === '\\' && inStr) { esc = true; continue; }
          if (c === '"') { inStr = !inStr; continue; }
          if (inStr) continue;
          if (c === '{' || c === '[') stk.push(c);
          else if (c === '}' || c === ']') stk.pop();
        }
        if (inStr) candidate += '"';
        candidate = candidate.replace(/,\s*$/, '');
        candidate = candidate.replace(/"[^"]*"\s*:\s*$/, '');
        candidate = candidate.replace(/,\s*"[^"]*"\s*:\s*$/, '');
        while (stk.length > 0) candidate += stk.pop() === '{' ? '}' : ']';
        return JSON.parse(candidate);
      } catch (e2) {
        continue;
      }
    }
    throw new Error(
      `JSON修復失敗 (元エラー: ${originalError.message}). 応答先頭: ${s.slice(0, 300)}…`
    );
  }
}

// ============================================================
// メインコンポーネント
// ============================================================
export default function StoryEngine() {
  const [phase, setPhase] = useState('setup');
  const [seed, setSeed] = useState({
    mode: 'manual', // 'manual' | 'auto'
    genre: '幻想小説',
    themes: '記憶、機械、孤独',
    tone: '静謐、内省的、わずかに不穏',
    pageCount: 6,
    protagonistHint: '古い印刷工場で夜勤を続ける女',
  });
  const [bp, setBp] = useState(null);
  const [pages, setPages] = useState([]);
  const [cur, setCur] = useState(0);
  const [discoveries, setDiscoveries] = useState([]);
  const [flags, setFlags] = useState([]);
  const [summary, setSummary] = useState('');
  // summaryCursor: 何ページ目までが summary に折り畳み済みか (= summary がカバーする最終ページ)
  const [summaryCursor, setSummaryCursor] = useState(0);
  const [showEng, setShowEng] = useState(true);
  const [iv, setIv] = useState('');
  const [ivOpen, setIvOpen] = useState(false);
  const [error, setError] = useState(null);
  const [loading, setLoading] = useState(false);
  const [loadingMsg, setLoadingMsg] = useState('');
  // 保存・ライブラリ機能
  const [storyName, setStoryName] = useState('');
  const [savedList, setSavedList] = useState(() => listSavedStories());
  const [savedToast, setSavedToast] = useState(null);
  // 整合性チェック結果
  const [consistencyReport, setConsistencyReport] = useState(null);
  const [consistencyOpen, setConsistencyOpen] = useState(false);
  // APIリトライのインジケータ
  const [retryInfo, setRetryInfo] = useState(null);

  // リトライ観測者の登録
  useEffect(() => {
    setRetryObserver((info) => {
      setRetryInfo(info);
      // 3秒後に自動クリア
      setTimeout(() => setRetryInfo(null), Math.min(info.delay + 1000, 5000));
    });
    return () => setRetryObserver(null);
  }, []);

  // 現在のスナップショット (保存・エクスポート用)
  const snapshot = () => ({
    seed, bp, pages, cur,
    discoveries, flags, summary, summaryCursor,
    storyName,
  });

  // スナップショットから状態を復元
  const restoreSnapshot = (s) => {
    if (!s || !s.bp || !Array.isArray(s.pages)) {
      throw new Error('スナップショットの形式が不正です');
    }
    // 古い形式のシードに対する後方互換 (mode フィールドがない場合)
    const restoredSeed = s.seed
      ? { mode: 'manual', ...s.seed }
      : seed;
    setSeed(restoredSeed);
    setBp(s.bp);
    setPages(s.pages);
    setCur(typeof s.cur === 'number' ? s.cur : Math.max(0, s.pages.length - 1));
    setDiscoveries(s.discoveries || []);
    setFlags(s.flags || []);
    setSummary(s.summary || '');
    setSummaryCursor(s.summaryCursor || 0);
    setStoryName(s.storyName || '');
    setError(null);
    setIv(''); setIvOpen(false);
    setPhase('reading');
  };

  const handleGenesis = async () => {
    setError(null);
    setLoading(true);
    try {
      let workingSeed = seed;

      // 自動モード: シードを Claude に生成させる
      if (seed.mode === 'auto') {
        setLoadingMsg('物語の出発点を着想中…');
        const auto = await callClaudeJSON(autoSeedP(), 1500);
        workingSeed = {
          ...seed,
          genre: auto.genre || seed.genre,
          themes: auto.themes || seed.themes,
          tone: auto.tone || seed.tone,
          protagonistHint: auto.protagonistHint || seed.protagonistHint,
        };
        setSeed(workingSeed);
      }

      setLoadingMsg('聖典を編纂中…');
      const bible = await callClaudeJSON(bibleP(workingSeed));

      setLoadingMsg('ビートシートを設計中…');
      const beats = await callClaudeJSON(beatsP(bible, workingSeed.pageCount));

      if (!Array.isArray(beats.macroArc) || beats.macroArc.length === 0) {
        throw new Error('macroArc が生成されませんでした');
      }
      setBp({ ...bible, macroArc: beats.macroArc });
      setPhase('blueprint');
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  // 保存・エクスポート系
  const showToast = (msg) => {
    setSavedToast(msg);
    setTimeout(() => setSavedToast(null), 2400);
  };

  const handleSave = () => {
    const name = storyName.trim() || (typeof window !== 'undefined'
      ? window.prompt('物語に名前を付けてください', `物語_${new Date().toLocaleString('ja-JP')}`)
      : '');
    if (!name) return;
    const cleanName = name.trim();
    if (!cleanName) return;
    setStoryName(cleanName);
    const result = saveStoryToLS(cleanName, snapshot());
    if (result.ok) {
      setSavedList(listSavedStories());
      showToast(`「${cleanName}」を保存`);
    } else {
      showToast(`保存失敗: ${result.reason}`);
    }
  };

  const handleLoad = (name) => {
    const data = loadStoryFromLS(name);
    if (!data) {
      showToast('読込失敗');
      return;
    }
    try {
      restoreSnapshot(data);
      showToast(`「${name}」を読込`);
    } catch (e) {
      setError(e.message);
    }
  };

  const handleDelete = (name) => {
    if (typeof window !== 'undefined' && !window.confirm(`「${name}」を削除しますか?`)) return;
    deleteStoryFromLS(name);
    setSavedList(listSavedStories());
    showToast(`「${name}」を削除`);
  };

  const handleClearAll = () => {
    if (typeof window !== 'undefined' && !window.confirm('保存された全ての物語データを削除します。この操作は取り消せません。本当に実行しますか?')) return;
    const result = clearAllStorageData();
    setSavedList([]);
    if (result.ok) {
      showToast(`${result.count}件の保存データを消去`);
    } else {
      showToast(`消去失敗: ${result.reason || '不明'}`);
    }
  };

  const handleExportMD = () => {
    const md = exportAsMarkdown(snapshot());
    const fname = (storyName || `story_${Date.now()}`).replace(/[\/\\:*?"<>|]/g, '_') + '.md';
    downloadFile(md, fname, 'text/markdown;charset=utf-8');
  };

  const handleExportJSON = () => {
    const json = exportAsJSON(snapshot());
    const fname = (storyName || `story_${Date.now()}`).replace(/[\/\\:*?"<>|]/g, '_') + '.json';
    downloadFile(json, fname, 'application/json;charset=utf-8');
  };

  const handleImportJSON = async (file) => {
    try {
      const data = await readJSONFile(file);
      restoreSnapshot(data);
      showToast(`「${data.storyName || file.name}」をインポート`);
    } catch (e) {
      setError(e.message);
    }
  };

  // 物語延長
  const handleExtend = async (addCount) => {
    if (!bp || loading) return;
    setError(null);
    setLoading(true);
    setLoadingMsg(`物語を${addCount}ページ延長中…`);
    try {
      const lastPage = pages[pages.length - 1];
      const newBeats = await callClaudeJSON(extendBeatsP({
        bp,
        lastPageText: lastPage?.text || '',
        addCount,
        startPage: bp.macroArc.length + 1,
      }));
      if (!Array.isArray(newBeats.macroArc) || newBeats.macroArc.length === 0) {
        throw new Error('延長ビートが生成されませんでした');
      }
      // page 番号を強制的に揃える (モデルが間違えても直す)
      const offset = bp.macroArc.length;
      const fixed = newBeats.macroArc.map((b, i) => ({ ...b, page: offset + i + 1 }));
      setBp(prev => ({ ...prev, macroArc: [...prev.macroArc, ...fixed] }));
      setSeed(prev => ({ ...prev, pageCount: prev.pageCount + fixed.length }));
      showToast(`${fixed.length}ページ分のビートを追加`);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  // ビートシート編集の適用
  const handleBeatsEdit = (newMacroArc) => {
    setBp(prev => ({ ...prev, macroArc: newMacroArc }));
  };

  const startReading = async () => {
    setPhase('reading');
    await generatePage(0, '');
  };

  const generatePage = async (idx, userIv) => {
    setError(null);
    setLoading(true);
    const beat = bp.macroArc[idx];
    try {
      // ─── Phase 1: 必要なら summary を折り畳み更新 ───
      // page idx を生成するとき、summary は page [0..idx-2] をカバーする状態にする
      // page idx-1 は verbatim で渡すので折り畳まない
      let workingSummary = summary;
      let workingCursor = summaryCursor;

      if (idx >= 2) {
        while (workingCursor < idx - 1) {
          const targetPage = pages[workingCursor];
          if (targetPage) {
            setLoadingMsg(`第${workingCursor + 1}頁を要約に折り畳み中…`);
            const openF = flags.filter(f => !f.paidPage);
            try {
              const folded = await callClaudeJSON(
                foldP({
                  prevSummary: workingSummary,
                  pageText: targetPage.text,
                  beat: targetPage.beat,
                  openFlags: openF,
                }),
                2000
              );
              if (folded.summary) workingSummary = folded.summary;
            } catch (foldErr) {
              // 折り畳み失敗は致命傷ではないので、簡易フォールバックして続行
              console.warn('summary fold failed, fallback to truncation', foldErr);
              const fallback = `[${workingCursor + 1}p:${targetPage.beat?.beat || '?'}] ${targetPage.text.slice(0, 100)}…`;
              workingSummary = workingSummary
                ? workingSummary + '\n' + fallback
                : fallback;
            }
          }
          workingCursor++;
        }
        if (workingCursor !== summaryCursor) {
          setSummary(workingSummary);
          setSummaryCursor(workingCursor);
        }
      }

      // ─── Phase 2: ページ生成 ───
      setLoadingMsg(`ビート「${beat?.beat || ''}」を執筆中…`);
      const last = pages[idx - 1]?.text || '';
      const openFlags = flags.filter(f => !f.paidPage);
      const r = await callClaudeJSON(pageP({
        bp, n: idx + 1, beat, last,
        sum: workingSummary, dis: discoveries, of: openFlags, iv: userIv,
      }));

      // ─── Phase 3: 状態更新 ───
      setPages(p => {
        const np = [...p];
        np[idx] = { text: r.pageText, beat, meta: r };
        return np;
      });

      if (Array.isArray(r.newDiscoveries) && r.newDiscoveries.length) {
        setDiscoveries(d => [...d, ...r.newDiscoveries.filter(x => typeof x === 'string' && x.trim())]);
      }

      // 新規伏線: 構造化オブジェクトとして受け取る (旧式の文字列も後方互換でサポート)
      if (Array.isArray(r.foreshadowPlanted) && r.foreshadowPlanted.length) {
        const ts = Date.now();
        setFlags(f => [
          ...f,
          ...r.foreshadowPlanted.map((flag, i) => {
            const isObj = flag && typeof flag === 'object';
            return {
              id: `fs_${ts}_${i}`,
              text: isObj ? (flag.text || '') : String(flag),
              category: isObj ? (flag.category || 'world') : 'world',
              importance: isObj && typeof flag.importance === 'number'
                ? Math.max(0, Math.min(1, flag.importance))
                : 0.5,
              payoffHint: isObj ? (flag.payoffHint || '') : '',
              plantedPage: idx + 1,
              paidPage: null,
            };
          }).filter(x => x.text),
        ]);
      }

      // 回収: id 一致で判定 (旧式の text 一致も後方互換)
      if (Array.isArray(r.foreshadowPaidOff) && r.foreshadowPaidOff.length) {
        setFlags(f => f.map(flag =>
          (r.foreshadowPaidOff.includes(flag.id) || r.foreshadowPaidOff.includes(flag.text))
            && !flag.paidPage
            ? { ...flag, paidPage: idx + 1 }
            : flag
        ));
      }

      setCur(idx);
      setIv('');
      setIvOpen(false);

      // ─── Phase 4: バックグラウンドの周期処理 ───
      // 3ページごとに文体見本を更新 (await しない、エラーは silent)
      // 5ページごとに整合性チェックの推奨をトーストで通知
      const pageNumber = idx + 1;
      if (pageNumber > 1 && pageNumber % 3 === 0) {
        // refreshStyleSample は async だが await しない
        setTimeout(() => refreshStyleSample(true), 300);
      }
      if (pageNumber > 0 && pageNumber % 5 === 0) {
        setTimeout(() => showToast(`${pageNumber}頁: 整合性チェック推奨`), 800);
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  const goNext = async () => {
    const nx = cur + 1;
    if (nx >= seed.pageCount) return;
    if (pages[nx]) {
      setCur(nx);
    } else {
      await generatePage(nx, iv);
    }
  };

  const goPrev = () => {
    if (cur > 0) setCur(cur - 1);
  };

  const regenerateCurrent = async () => {
    if (loading || cur < 0) return;
    if (typeof window !== 'undefined' && !window.confirm(`第${cur + 1}頁を再生成しますか？(現在のページは破棄されます)`)) return;
    // 該当ページで植えた伏線・発見を巻き戻す
    setFlags(f => {
      const filtered = f.filter(flag => flag.plantedPage !== cur + 1);
      return filtered.map(flag => flag.paidPage === cur + 1 ? { ...flag, paidPage: null } : flag);
    });
    // 該当ページで追加された discoveries を巻き戻すのは現状の構造では困難なので諦める
    // (発見はページにメタ情報として残っているが、加算済みの状態が分からない)
    // 暫定: meta を辿って差し引く
    const targetMeta = pages[cur]?.meta;
    if (targetMeta?.newDiscoveries?.length) {
      setDiscoveries(d => d.filter(x => !targetMeta.newDiscoveries.includes(x)));
    }
    setPages(p => {
      const np = [...p];
      np[cur] = undefined;
      return np;
    });
    await generatePage(cur, iv);
  };

  // ────────────────────────────────────────────────────
  // ページ微調整 (ページ全体の構造を保ったまま指示部分のみ書き換え)
  // ────────────────────────────────────────────────────
  const handleMicroEdit = async (idx, instruction) => {
    if (!instruction || !instruction.trim() || loading) return;
    const targetPage = pages[idx];
    if (!targetPage) return;
    setError(null);
    setLoading(true);
    setLoadingMsg(`第${idx + 1}頁を微調整中…`);
    try {
      const r = await callClaudeJSON(microEditP({
        bp,
        page: targetPage,
        beat: targetPage.beat,
        instruction,
      }));
      if (!r.pageText) throw new Error('修正結果が得られませんでした');
      setPages(p => {
        const np = [...p];
        np[idx] = { ...np[idx], text: r.pageText, lastRevision: r.revisionSummary || '' };
        return np;
      });
      showToast(`微調整: ${r.revisionSummary || '修正完了'}`);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  // ────────────────────────────────────────────────────
  // 文体見本のローリング更新 (生成済みページから代表的な抜粋を採取)
  // ────────────────────────────────────────────────────
  const refreshStyleSample = async (silent = true) => {
    const generated = pages.filter(p => p);
    if (generated.length < 2) return;
    const recent = generated.slice(-3);
    try {
      const r = await callClaudeJSON(styleExtractP({
        recentPages: recent,
        originalSample: bp.styleSample,
      }), 1500);
      if (r.excerpt && typeof r.excerpt === 'string' && r.excerpt.trim()) {
        setBp(prev => {
          const original = prev.styleSample;
          const existing = Array.isArray(prev.styleSamples) && prev.styleSamples.length > 0
            ? prev.styleSamples
            : [original];
          // 最大3件保持: [original, ...直近2件]
          const withoutOriginal = existing.filter(s => s !== original).slice(-1); // 直前1件
          const newSamples = [original, ...withoutOriginal, r.excerpt];
          return { ...prev, styleSamples: newSamples };
        });
        if (!silent) showToast(`文体見本を更新: ${r.rationale || ''}`);
      }
    } catch (e) {
      // 文体更新失敗は致命的ではないので silent fail
      console.warn('style refresh failed:', e);
      if (!silent) showToast('文体見本の更新に失敗');
    }
  };

  // ────────────────────────────────────────────────────
  // 整合性チェック
  // ────────────────────────────────────────────────────
  const handleConsistencyCheck = async () => {
    if (loading) return;
    const generated = pages.filter(p => p);
    if (generated.length === 0) {
      showToast('まだ点検対象がありません');
      return;
    }
    setError(null);
    setLoading(true);
    setLoadingMsg('整合性を点検中…');
    try {
      const result = await callClaudeJSON(consistencyP({
        bp, pages, discoveries, flags,
      }), 3500);
      const issues = Array.isArray(result.issues) ? result.issues : [];
      const report = {
        ranAt: Date.now(),
        atPageCount: generated.length,
        issues,
        assessment: result.overallAssessment || '',
      };
      setConsistencyReport(report);
      setConsistencyOpen(issues.length > 0);
      if (issues.length === 0) {
        showToast('整合性に問題なし');
      } else {
        showToast(`${issues.length}件の指摘あり`);
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  };

  const restart = () => {
    if (typeof window !== 'undefined' && !window.confirm('物語を破棄して最初からやり直しますか？')) return;
    setPhase('setup');
    setBp(null); setPages([]); setCur(0);
    setDiscoveries([]); setFlags([]); setSummary(''); setSummaryCursor(0);
    setError(null); setIv(''); setIvOpen(false);
    setStoryName('');
    setConsistencyReport(null); setConsistencyOpen(false);
    setSavedList(listSavedStories());
  };

  const goToLibrary = () => {
    setSavedList(listSavedStories());
    setPhase('library');
  };

  return (
    <div
      className={`min-h-screen ${fJP}`}
      style={{
        backgroundColor: PAPER,
        backgroundImage:
          'radial-gradient(circle at 1px 1px, rgba(28,24,20,0.05) 1px, transparent 0)',
        backgroundSize: '24px 24px',
        color: INK,
      }}
    >
      <style>{STYLES}</style>

      {savedToast && (
        <div
          className={`fixed top-4 left-1/2 -translate-x-1/2 z-50 px-4 py-2 ${fMono} text-xs page-fade`}
          style={{ background: INK, color: PAPER_LIGHT, boxShadow: '4px 4px 0 rgba(28,24,20,0.2)' }}
        >
          {savedToast}
        </div>
      )}

      {phase === 'setup' && (
        <SetupView
          seed={seed} setSeed={setSeed}
          onSubmit={handleGenesis}
          onOpenLibrary={goToLibrary}
          onImport={handleImportJSON}
          hasSavedStories={savedList.length > 0}
          loading={loading} loadingMsg={loadingMsg}
          error={error}
        />
      )}

      {phase === 'library' && (
        <LibraryView
          savedList={savedList}
          onLoad={handleLoad}
          onDelete={handleDelete}
          onClearAll={handleClearAll}
          onBack={() => setPhase('setup')}
          onImport={handleImportJSON}
        />
      )}

      {phase === 'blueprint' && bp && (
        <BlueprintView
          bp={bp} pageCount={seed.pageCount}
          onApprove={startReading} onRestart={restart}
          onBeatsEdit={handleBeatsEdit}
          loading={loading} loadingMsg={loadingMsg}
          error={error}
        />
      )}

      {phase === 'reading' && bp && (
        <ReadingView
          bp={bp} pages={pages} cur={cur}
          total={seed.pageCount}
          discoveries={discoveries} flags={flags}
          summary={summary} summaryCursor={summaryCursor}
          showEng={showEng} setShowEng={setShowEng}
          iv={iv} setIv={setIv}
          ivOpen={ivOpen} setIvOpen={setIvOpen}
          storyName={storyName} setStoryName={setStoryName}
          onNext={goNext} onPrev={goPrev}
          onRegen={regenerateCurrent}
          onMicroEdit={handleMicroEdit}
          onRestart={restart}
          onSave={handleSave}
          onExportMD={handleExportMD}
          onExportJSON={handleExportJSON}
          onExtend={handleExtend}
          onConsistencyCheck={handleConsistencyCheck}
          consistencyReport={consistencyReport}
          consistencyOpen={consistencyOpen}
          setConsistencyOpen={setConsistencyOpen}
          retryInfo={retryInfo}
          loading={loading} loadingMsg={loadingMsg}
          error={error}
        />
      )}
    </div>
  );
}

// ============================================================
// セットアップ画面
// ============================================================
function SetupView({ seed, setSeed, onSubmit, onOpenLibrary, onImport, hasSavedStories, loading, loadingMsg, error }) {
  const fileRef = useRef(null);
  const isAuto = seed.mode === 'auto';

  const handleFile = async (e) => {
    const f = e.target.files?.[0];
    if (f) await onImport(f);
    if (fileRef.current) fileRef.current.value = '';
  };

  return (
    <div className="min-h-screen flex items-center justify-center p-4 md:p-8">
      <div className="w-full max-w-2xl">
        <div
          className="border-2 bg-[#fbf6e8] relative"
          style={{ borderColor: INK, boxShadow: '6px 6px 0 rgba(28,24,20,0.15)' }}
        >
          <div className="border m-2 p-6 md:p-12" style={{ borderColor: 'rgba(28,24,20,0.25)' }}>
            <div className="mb-8 flex items-start justify-between gap-4 flex-wrap">
              <div>
                <p className={`${fMono} text-[10px] tracking-[0.3em] mb-2`} style={{ color: RED }}>
                  MANUSCRIPT ENGINE · v0.3
                </p>
                <h1 className={`${fDisp} text-4xl md:text-5xl leading-none mb-3`} style={{ color: INK }}>
                  物語生成機関
                </h1>
                <p className={`${fMono} text-[11px] opacity-60 leading-relaxed`}>
                  bible ▸ beats ▸ pages · with retry / micro-edit / rolling-style / consistency
                </p>
              </div>
              <div className="flex flex-col gap-1.5 items-end">
                {hasSavedStories && (
                  <button
                    onClick={onOpenLibrary}
                    className={`${fMono} text-[10px] tracking-widest border px-3 py-1.5 hover:bg-[#1c1814] hover:text-[#fbf6e8] transition flex items-center gap-1`}
                    style={{ borderColor: INK }}
                  >
                    <FolderOpen className="w-3 h-3" /> 保存済み一覧
                  </button>
                )}
                <button
                  onClick={() => fileRef.current?.click()}
                  className={`${fMono} text-[10px] tracking-widest opacity-70 hover:opacity-100 transition flex items-center gap-1`}
                >
                  <Upload className="w-3 h-3" /> JSONインポート
                </button>
                <input ref={fileRef} type="file" accept="application/json,.json" onChange={handleFile} className="hidden" />
              </div>
            </div>

            {/* MODE TOGGLE */}
            <div className="mb-6">
              <label className={`block ${fMono} text-[10px] tracking-widest opacity-70 mb-2`}>
                THEME MODE
              </label>
              <div className="flex gap-2">
                <button
                  onClick={() => setSeed({ ...seed, mode: 'manual' })}
                  className={`flex-1 py-2 ${fMono} text-xs border-2 transition`}
                  style={
                    !isAuto
                      ? { background: INK, color: PAPER_LIGHT, borderColor: INK }
                      : { borderColor: 'rgba(28,24,20,0.3)', color: INK }
                  }
                >
                  ✎ 手動 — 自分で指定
                </button>
                <button
                  onClick={() => setSeed({ ...seed, mode: 'auto' })}
                  className={`flex-1 py-2 ${fMono} text-xs border-2 transition`}
                  style={
                    isAuto
                      ? { background: INK, color: PAPER_LIGHT, borderColor: INK }
                      : { borderColor: 'rgba(28,24,20,0.3)', color: INK }
                  }
                >
                  ✦ 自動 — AIに委ねる
                </button>
              </div>
            </div>

            {!isAuto ? (
              <div className="space-y-5">
                <Field label="ジャンル" value={seed.genre} onChange={v => setSeed({ ...seed, genre: v })} />
                <Field label="主題(カンマ区切り)" value={seed.themes} onChange={v => setSeed({ ...seed, themes: v })} />
                <Field label="トーン" value={seed.tone} onChange={v => setSeed({ ...seed, tone: v })} />
                <Field label="主人公のヒント" value={seed.protagonistHint} onChange={v => setSeed({ ...seed, protagonistHint: v })} />
              </div>
            ) : (
              <div
                className={`p-4 border-l-4 ${fJP} text-sm leading-relaxed`}
                style={{ borderColor: RED, background: 'rgba(184,48,44,0.04)' }}
              >
                <p className="opacity-80 mb-2">ジャンル・主題・トーン・主人公像をAIが自動着想します。</p>
                <p className={`${fMono} text-[10px] opacity-60`}>
                  予想外の組み合わせから物語が立ち上がります。気に入らなければ何度でも引き直せます。
                </p>
              </div>
            )}

            <div className="mt-5">
              <label className={`block ${fMono} text-[10px] tracking-widest opacity-70 mb-2`}>
                PAGE COUNT
              </label>
              <div className="flex gap-2">
                {[4, 6, 8, 10, 12].map(n => (
                  <button
                    key={n}
                    onClick={() => setSeed({ ...seed, pageCount: n })}
                    className={`flex-1 py-2 ${fMono} text-sm border-2 transition`}
                    style={
                      seed.pageCount === n
                        ? { background: INK, color: PAPER_LIGHT, borderColor: INK }
                        : { borderColor: 'rgba(28,24,20,0.3)', color: INK }
                    }
                  >
                    {n}p
                  </button>
                ))}
              </div>
              <p className={`${fMono} text-[9px] opacity-50 mt-1`}>
                ※ 後から延長可能(Reading画面で延長ボタン)
              </p>
            </div>

            {error && (
              <div
                className={`mt-6 p-3 border-l-4 ${fMono} text-xs whitespace-pre-wrap break-words`}
                style={{ borderColor: RED, background: 'rgba(184,48,44,0.06)', color: RED }}
              >
                ⚠ {error}
              </div>
            )}

            <button
              onClick={onSubmit}
              disabled={loading}
              className={`mt-8 w-full py-4 ${fDisp} text-xl tracking-wider transition disabled:opacity-50 flex items-center justify-center gap-3`}
              style={{ background: INK, color: PAPER_LIGHT }}
              onMouseEnter={e => !loading && (e.currentTarget.style.background = RED)}
              onMouseLeave={e => !loading && (e.currentTarget.style.background = INK)}
            >
              {loading ? (
                <>
                  <Loader2 className="w-5 h-5 animate-spin" />
                  <span className={`${fMono} text-sm tracking-normal ink-pulse`}>{loadingMsg || '処理中…'}</span>
                </>
              ) : (
                <>
                  <Sparkles className="w-5 h-5" />
                  <span>起筆 — 設計図を起こす</span>
                </>
              )}
            </button>
          </div>
        </div>

        <p className={`${fMono} text-[10px] opacity-40 mt-4 text-center tracking-wider`}>
          実際のClaude API呼び出しが発生します。設計図生成に約30秒。
        </p>
      </div>
    </div>
  );
}

function Field({ label, value, onChange }) {
  return (
    <div>
      <label className={`block ${fMono} text-[10px] tracking-widest opacity-70 mb-2`}>{label}</label>
      <input
        type="text"
        value={value}
        onChange={e => onChange(e.target.value)}
        className={`w-full bg-transparent border-b py-2 ${fJP} focus:outline-none transition`}
        style={{ borderColor: 'rgba(28,24,20,0.4)', color: INK }}
        onFocus={e => (e.target.style.borderColor = RED)}
        onBlur={e => (e.target.style.borderColor = 'rgba(28,24,20,0.4)')}
      />
    </div>
  );
}

// ============================================================
// ライブラリ画面 (保存済み一覧)
// ============================================================
function LibraryView({ savedList, onLoad, onDelete, onBack, onImport, onClearAll }) {
  const fileRef = useRef(null);
  const handleFile = async (e) => {
    const f = e.target.files?.[0];
    if (f) await onImport(f);
    if (fileRef.current) fileRef.current.value = '';
  };

  return (
    <div className="max-w-3xl mx-auto p-4 md:p-8">
      <header className="mb-8 flex items-baseline justify-between flex-wrap gap-4">
        <div>
          <p className={`${fMono} text-[10px] tracking-[0.3em] mb-1`} style={{ color: RED }}>
            LIBRARY · 保管庫
          </p>
          <h2 className={`${fDisp} text-3xl md:text-4xl`}>保存済み物語</h2>
        </div>
        <div className="flex gap-3 flex-wrap">
          <button
            onClick={() => fileRef.current?.click()}
            className={`${fMono} text-xs flex items-center gap-1 border px-3 py-1.5 hover:bg-[#1c1814] hover:text-[#fbf6e8] transition`}
            style={{ borderColor: INK }}
          >
            <Upload className="w-3 h-3" /> JSONインポート
          </button>
          <input ref={fileRef} type="file" accept="application/json,.json" onChange={handleFile} className="hidden" />
          {savedList.length > 0 && (
            <button
              onClick={onClearAll}
              className={`${fMono} text-xs flex items-center gap-1 border px-3 py-1.5 hover:bg-[#b8302c] hover:text-[#fbf6e8] transition`}
              style={{ borderColor: RED, color: RED }}
              title="localStorage 上の保存データを全て削除"
            >
              <Trash2 className="w-3 h-3" /> 全データ消去
            </button>
          )}
          <button onClick={onBack} className={`${fMono} text-xs flex items-center gap-1 opacity-60 hover:opacity-100 transition`}>
            <ChevronLeft className="w-3 h-3" /> 戻る
          </button>
        </div>
      </header>

      {savedList.length === 0 ? (
        <div
          className={`p-8 text-center ${fMono} text-sm opacity-50 border-2 border-dashed`}
          style={{ borderColor: 'rgba(28,24,20,0.2)' }}
        >
          まだ保存された物語はありません
        </div>
      ) : (
        <div className="space-y-3">
          {savedList.map(item => (
            <div
              key={item.name}
              className="border bg-[#fbf6e8] p-4 flex items-center justify-between gap-4 hover:shadow-md transition"
              style={{ borderColor: 'rgba(28,24,20,0.25)' }}
            >
              <div className="flex-1 min-w-0">
                <div className={`${fDisp} text-xl truncate`} style={{ color: INK }}>{item.name}</div>
                <div className={`${fMono} text-[10px] opacity-60 mt-1 flex gap-3 flex-wrap`}>
                  {item.genre && <span>{item.genre}</span>}
                  {item.pageCount && <span>{item.pageCount}p</span>}
                  {item.savedAt && <span>{new Date(item.savedAt).toLocaleString('ja-JP')}</span>}
                </div>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  onClick={() => onLoad(item.name)}
                  className={`${fMono} text-xs px-3 py-1.5 transition`}
                  style={{ background: INK, color: PAPER_LIGHT }}
                >
                  開く
                </button>
                <button
                  onClick={() => onDelete(item.name)}
                  className={`${fMono} text-xs p-1.5 opacity-50 hover:opacity-100 hover:text-[#b8302c] transition`}
                  title="削除"
                >
                  <Trash2 className="w-4 h-4" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ============================================================
// 設計図レビュー画面
// ============================================================
function BlueprintView({ bp, pageCount, onApprove, onRestart, onBeatsEdit, loading, loadingMsg, error }) {
  const [editing, setEditing] = useState(false);
  const [draftArc, setDraftArc] = useState(bp.macroArc);

  // bp.macroArc が外から更新されたら(延長など)draft も追従させる
  // useEffect で行うことで render 中の setState を回避
  useEffect(() => {
    if (!editing) setDraftArc(bp.macroArc);
  }, [bp.macroArc, editing]);

  const arcData = (editing ? draftArc : bp.macroArc).map(b => ({
    page: b.page, intensity: b.intensity, beat: b.beat, emo: b.targetEmotion,
  }));

  const updateBeat = (idx, key, value) => {
    setDraftArc(arc => arc.map((b, i) => i === idx ? { ...b, [key]: value } : b));
  };

  const handleSaveEdit = () => {
    onBeatsEdit(draftArc);
    setEditing(false);
  };
  const handleCancelEdit = () => {
    setDraftArc(bp.macroArc);
    setEditing(false);
  };

  return (
    <div className="max-w-5xl mx-auto p-4 md:p-8 pb-24">
      <header className="mb-8 flex items-baseline justify-between flex-wrap gap-4">
        <div>
          <p className={`${fMono} text-[10px] tracking-[0.3em] mb-1`} style={{ color: RED }}>
            BLUEPRINT · 設計図レビュー
          </p>
          <h2 className={`${fDisp} text-3xl md:text-4xl`}>聖典 / ビートシート</h2>
        </div>
        <div className="flex items-center gap-3">
          {editing ? (
            <>
              <button
                onClick={handleSaveEdit}
                className={`${fMono} text-xs flex items-center gap-1 px-3 py-1.5 transition`}
                style={{ background: INK, color: PAPER_LIGHT }}
              >
                <Check className="w-3 h-3" /> 編集確定
              </button>
              <button
                onClick={handleCancelEdit}
                className={`${fMono} text-xs flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
              >
                <X className="w-3 h-3" /> キャンセル
              </button>
            </>
          ) : (
            <button
              onClick={() => setEditing(true)}
              className={`${fMono} text-xs flex items-center gap-1 opacity-70 hover:opacity-100 transition`}
            >
              <Edit3 className="w-3 h-3" /> ビート編集
            </button>
          )}
          <button
            onClick={onRestart}
            className={`${fMono} text-xs flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
          >
            <RotateCcw className="w-3 h-3" /> やり直す
          </button>
        </div>
      </header>

      <div className="grid md:grid-cols-2 gap-6 mb-8">
        <Panel title="WORLD / 世界" accent>
          <div className="space-y-2 text-sm leading-relaxed">
            <Row k="舞台" v={bp.world.setting} />
            <Row k="時代" v={bp.world.era} />
            {bp.world.rules && <Row k="規則" v={bp.world.rules} />}
          </div>
        </Panel>

        <Panel title="DRAMATIC QUESTION / 中心的問い" accent>
          <p className={`${fJP} text-base leading-loose italic`} style={{ color: RED }}>
            「{bp.dramaticQuestion}」
          </p>
          {bp.themes && (
            <div className="mt-3 flex flex-wrap gap-2">
              {bp.themes.map((t, i) => (
                <span key={i} className={`${fMono} text-[10px] px-2 py-0.5 border`} style={{ borderColor: 'rgba(28,24,20,0.3)' }}>
                  {t}
                </span>
              ))}
            </div>
          )}
        </Panel>
      </div>

      <Panel title="CHARACTERS / 登場人物" accent>
        <div className="space-y-4">
          {bp.characters.map((c, i) => (
            <div key={i} className="border-l-2 pl-4 py-1" style={{ borderColor: RED }}>
              <div className="flex items-baseline gap-3 mb-1 flex-wrap">
                <span className={`${fDisp} text-xl`}>{c.name}</span>
                <span className={`${fMono} text-[10px] uppercase tracking-widest opacity-60`}>{c.role}</span>
              </div>
              <div className={`${fMono} text-xs space-y-1 opacity-80`}>
                <div><span style={{ color: RED }}>want</span> {c.want}</div>
                <div><span style={{ color: RED }}>need</span> {c.need}</div>
                <div><span style={{ color: RED }}>flaw</span> {c.flaw}</div>
                {c.voice && <div><span style={{ color: RED }}>voice</span> {c.voice}</div>}
              </div>
            </div>
          ))}
        </div>
      </Panel>

      <div className="mt-6">
        <Panel title="STYLE SAMPLE / 文体見本" accent>
          <p className={`${fJP} text-base leading-loose italic`}>「{bp.styleSample}」</p>
          <p className={`${fMono} text-[10px] mt-2 opacity-50`}>
            ↑ 全ページがこの文体で生成される(逸脱を抑止する規範)
          </p>
        </Panel>
      </div>

      <div className="mt-6">
        <Panel title="EMOTION ARC / 感情強度の弧" accent>
          <div style={{ height: 160 }}>
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={arcData} margin={{ top: 10, right: 10, left: 0, bottom: 0 }}>
                <CartesianGrid strokeDasharray="2 4" stroke="rgba(28,24,20,0.15)" vertical={false} />
                <XAxis dataKey="page" tick={{ fontSize: 10, fill: INK, fontFamily: 'JetBrains Mono' }} stroke={INK} />
                <YAxis domain={[0, 1]} tick={{ fontSize: 10, fill: INK, fontFamily: 'JetBrains Mono' }} stroke={INK} />
                <Line type="monotone" dataKey="intensity" stroke={BLUE} strokeWidth={2} dot={{ r: 4, fill: BLUE }} />
              </LineChart>
            </ResponsiveContainer>
          </div>
        </Panel>
      </div>

      <div className="mt-6">
        <Panel title={editing ? "BEAT SHEET / 編集モード" : "BEAT SHEET / ビート表"} accent>
          {editing && (
            <p className={`${fMono} text-[10px] opacity-60 mb-3 leading-relaxed`}>
              強度のスライダー、感情・ビート名などの値を編集できます。確定すると物語生成に反映されます。
            </p>
          )}
          <div className="space-y-2">
            {(editing ? draftArc : bp.macroArc).map((b, i) => (
              editing ? (
                <div
                  key={i}
                  className={`p-3 border ${fMono} text-xs space-y-2`}
                  style={{ borderColor: 'rgba(28,24,20,0.2)', background: 'rgba(255,255,255,0.4)' }}
                >
                  <div className="flex items-center gap-2">
                    <span className="opacity-50 w-6">{String(b.page).padStart(2, '0')}p</span>
                    <input
                      value={b.beat || ''}
                      onChange={e => updateBeat(i, 'beat', e.target.value)}
                      className={`flex-1 px-2 py-1 border bg-transparent ${fJP}`}
                      style={{ borderColor: 'rgba(28,24,20,0.3)', color: RED, fontSize: 13 }}
                      placeholder="ビート名"
                    />
                  </div>
                  <input
                    value={b.function || ''}
                    onChange={e => updateBeat(i, 'function', e.target.value)}
                    className="w-full px-2 py-1 border bg-transparent text-xs"
                    style={{ borderColor: 'rgba(28,24,20,0.3)' }}
                    placeholder="このビートの物語上の機能"
                  />
                  <div className="grid grid-cols-2 gap-2">
                    <input
                      value={b.targetEmotion || ''}
                      onChange={e => updateBeat(i, 'targetEmotion', e.target.value)}
                      className="px-2 py-1 border bg-transparent italic"
                      style={{ borderColor: 'rgba(28,24,20,0.3)' }}
                      placeholder="目標感情"
                    />
                    <select
                      value={b.eventType || ''}
                      onChange={e => updateBeat(i, 'eventType', e.target.value)}
                      className="px-2 py-1 border bg-transparent"
                      style={{ borderColor: 'rgba(28,24,20,0.3)' }}
                    >
                      {['出会い','発見','喪失','裏切り','告白','邂逅','拒絶','決断'].map(o => (
                        <option key={o} value={o}>{o}</option>
                      ))}
                    </select>
                  </div>
                  <div className="flex items-center gap-3">
                    <label className="opacity-60 shrink-0">強度</label>
                    <input
                      type="range"
                      min={0} max={1} step={0.05}
                      value={b.intensity ?? 0.5}
                      onChange={e => updateBeat(i, 'intensity', parseFloat(e.target.value))}
                      className="flex-1"
                      style={{ accentColor: RED }}
                    />
                    <span className="w-10 text-right" style={{ color: RED }}>{(b.intensity ?? 0).toFixed(2)}</span>
                  </div>
                </div>
              ) : (
                <div
                  key={i}
                  className={`grid grid-cols-12 gap-2 py-2 border-b ${fMono} text-xs items-center`}
                  style={{ borderColor: 'rgba(28,24,20,0.1)' }}
                >
                  <div className="col-span-1 opacity-50">{String(b.page).padStart(2, '0')}</div>
                  <div className={`col-span-3 ${fJP}`} style={{ color: RED, fontSize: 13 }}>{b.beat}</div>
                  <div className="col-span-4 opacity-80">{b.function}</div>
                  <div className="col-span-2 opacity-60 italic">{b.targetEmotion}</div>
                  <div className="col-span-1 opacity-60">{b.eventType}</div>
                  <div className="col-span-1 text-right opacity-60">{b.intensity?.toFixed(2)}</div>
                </div>
              )
            ))}
          </div>
        </Panel>
      </div>

      {error && (
        <div className={`mt-6 p-3 border-l-4 ${fMono} text-xs whitespace-pre-wrap break-words`} style={{ borderColor: RED, background: 'rgba(184,48,44,0.06)', color: RED }}>
          ⚠ {error}
        </div>
      )}

      <div className="mt-10 sticky bottom-4 flex justify-center">
        <button
          onClick={onApprove}
          disabled={loading}
          className={`px-8 py-4 ${fDisp} text-xl tracking-wider transition disabled:opacity-50 flex items-center gap-3 shadow-2xl`}
          style={{ background: INK, color: PAPER_LIGHT }}
          onMouseEnter={e => !loading && (e.currentTarget.style.background = RED)}
          onMouseLeave={e => !loading && (e.currentTarget.style.background = INK)}
        >
          {loading ? (
            <>
              <Loader2 className="w-5 h-5 animate-spin" />
              <span className={`${fMono} text-sm tracking-normal ink-pulse`}>{loadingMsg}</span>
            </>
          ) : (
            <>
              <BookOpen className="w-5 h-5" />
              <span>承認 — 第一頁を書き起こす</span>
            </>
          )}
        </button>
      </div>
    </div>
  );
}

function Panel({ title, accent, children }) {
  return (
    <div className="bg-[#fbf6e8] border p-5" style={{ borderColor: 'rgba(28,24,20,0.25)' }}>
      <h3 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b`}
          style={{ borderColor: 'rgba(28,24,20,0.15)', color: accent ? RED : INK }}>
        {title}
      </h3>
      {children}
    </div>
  );
}

function Row({ k, v }) {
  return (
    <div className="flex gap-3">
      <span className={`${fMono} text-[10px] tracking-widest opacity-60 pt-0.5 shrink-0 w-10`}>{k}</span>
      <span className="flex-1">{v}</span>
    </div>
  );
}

// ============================================================
// 読書画面
// ============================================================
function ReadingView({
  bp, pages, cur, total, discoveries, flags, summary, summaryCursor,
  showEng, setShowEng, iv, setIv, ivOpen, setIvOpen,
  storyName, setStoryName,
  onNext, onPrev, onRegen, onMicroEdit, onRestart,
  onSave, onExportMD, onExportJSON, onExtend,
  onConsistencyCheck, consistencyReport, consistencyOpen, setConsistencyOpen,
  retryInfo,
  loading, loadingMsg, error,
}) {
  const [menuOpen, setMenuOpen] = useState(false);
  const [microEditOpen, setMicroEditOpen] = useState(false);
  const [microEditText, setMicroEditText] = useState('');
  const page = pages[cur];
  const beat = bp.macroArc[cur];
  const isLast = cur + 1 >= total;
  const nextNotGenerated = !pages[cur + 1] && !isLast;
  const openFlags = flags.filter(f => !f.paidPage);
  const closedFlags = flags.filter(f => f.paidPage);
  // 最新生成済みページのインデックス (再生成・微調整はこのページのみ許可)
  let lastGenIdx = -1;
  for (let i = 0; i < pages.length; i++) if (pages[i]) lastGenIdx = i;
  const canRegen = !!page && cur === lastGenIdx;
  const canMicroEdit = canRegen;
  // 延長可能な条件: 最終ページが生成済み、かつそれが現在ページ
  const canExtend = isLast && !!page && cur === lastGenIdx;

  const submitMicroEdit = async () => {
    if (!microEditText.trim()) return;
    await onMicroEdit(cur, microEditText);
    setMicroEditText('');
    setMicroEditOpen(false);
  };

  const issueCount = consistencyReport?.issues?.length ?? 0;

  return (
    <div>
      {/* リトライインジケータ */}
      {retryInfo && (
        <div
          className={`fixed top-16 right-4 z-40 px-3 py-2 ${fMono} text-[11px] page-fade flex items-center gap-2`}
          style={{ background: '#fbf6e8', border: `1px solid ${RED}`, color: RED, boxShadow: '3px 3px 0 rgba(28,24,20,0.15)' }}
        >
          <Loader2 className="w-3 h-3 animate-spin" />
          API リトライ中… ({retryInfo.attempt}/{retryInfo.maxAttempts})
        </div>
      )}

      {/* 整合性レポートモーダル */}
      {consistencyOpen && consistencyReport && (
        <ConsistencyReportModal
          report={consistencyReport}
          onClose={() => setConsistencyOpen(false)}
        />
      )}

      {/* ヘッダー */}
      <header className="border-b sticky top-0 bg-[#fbf6e8] z-10" style={{ borderColor: 'rgba(28,24,20,0.2)' }}>
        <div className="max-w-7xl mx-auto px-4 py-3 flex items-center justify-between gap-3">
          <div className="flex items-baseline gap-3 flex-1 min-w-0">
            <span className={`${fMono} text-[10px] tracking-[0.3em] shrink-0`} style={{ color: RED }}>
              MANUSCRIPT
            </span>
            <span className={`${fMono} text-xs opacity-70 shrink-0`}>
              {String(cur + 1).padStart(2, '0')} / {String(total).padStart(2, '0')}
            </span>
            {storyName && (
              <span className={`${fJP} text-xs opacity-60 truncate`} title={storyName}>
                ▸ {storyName}
              </span>
            )}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {canMicroEdit && !loading && (
              <button
                onClick={() => setMicroEditOpen(o => !o)}
                className={`${fMono} text-[10px] flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
                title="このページの一部を指示で書き換え"
              >
                <Edit3 className="w-3 h-3" /> 微調整
              </button>
            )}
            {canRegen && !loading && (
              <button
                onClick={onRegen}
                className={`${fMono} text-[10px] flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
                title="このページを破棄して再生成"
              >
                <RefreshCw className="w-3 h-3" /> 再生成
              </button>
            )}
            <button
              onClick={onConsistencyCheck}
              disabled={loading}
              className={`${fMono} text-[10px] flex items-center gap-1 opacity-70 hover:opacity-100 transition disabled:opacity-30 relative`}
              title="物語全体の矛盾点をチェック"
            >
              <ShieldAlert className="w-3 h-3" /> 整合性
              {issueCount > 0 && (
                <span
                  className="absolute -top-1 -right-2 w-4 h-4 rounded-full text-[8px] flex items-center justify-center"
                  style={{ background: RED, color: PAPER_LIGHT }}
                >
                  {issueCount}
                </span>
              )}
            </button>
            <button
              onClick={onSave}
              disabled={loading}
              className={`${fMono} text-[10px] flex items-center gap-1 opacity-70 hover:opacity-100 transition disabled:opacity-30`}
              title="ローカルに保存"
            >
              <Save className="w-3 h-3" /> 保存
            </button>
            <div className="relative">
              <button
                onClick={() => setMenuOpen(o => !o)}
                className={`${fMono} text-[10px] flex items-center gap-1 opacity-70 hover:opacity-100 transition`}
              >
                <Download className="w-3 h-3" /> 書き出し {menuOpen ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
              </button>
              {menuOpen && (
                <div
                  className="absolute right-0 top-6 bg-[#fbf6e8] border z-20 min-w-[160px] page-fade"
                  style={{ borderColor: INK, boxShadow: '4px 4px 0 rgba(28,24,20,0.15)' }}
                >
                  <button
                    onClick={() => { setMenuOpen(false); onExportMD(); }}
                    className={`block w-full text-left px-3 py-2 ${fMono} text-[11px] hover:bg-[#1c1814] hover:text-[#fbf6e8] transition`}
                  >
                    📄 Markdown (.md)
                  </button>
                  <button
                    onClick={() => { setMenuOpen(false); onExportJSON(); }}
                    className={`block w-full text-left px-3 py-2 ${fMono} text-[11px] hover:bg-[#1c1814] hover:text-[#fbf6e8] transition border-t`}
                    style={{ borderColor: 'rgba(28,24,20,0.15)' }}
                  >
                    💾 JSON (再開可能)
                  </button>
                </div>
              )}
            </div>
            <button
              onClick={() => setShowEng(!showEng)}
              className={`${fMono} text-[10px] flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
            >
              {showEng ? <EyeOff className="w-3 h-3" /> : <Eye className="w-3 h-3" />}
              <span className="hidden md:inline">{showEng ? 'engine 隠す' : 'engine 表示'}</span>
            </button>
            <button
              onClick={onRestart}
              className={`${fMono} text-[10px] flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
            >
              <RotateCcw className="w-3 h-3" /> <span className="hidden md:inline">最初から</span>
            </button>
          </div>
        </div>
      </header>

      <div className="max-w-7xl mx-auto flex flex-col md:flex-row">
        {/* 本文 */}
        <main className="flex-1 px-4 md:px-12 py-8 md:py-16 min-h-[60vh]">
          <div className="max-w-2xl mx-auto">
            {loading && !page ? (
              <LoadingPanel msg={loadingMsg} beat={beat} />
            ) : page ? (
              <article key={cur} className="page-fade prose-jp">
                <div className={`${fMono} text-[10px] tracking-[0.25em] mb-6 pb-3 border-b flex items-baseline justify-between flex-wrap gap-2`}
                     style={{ borderColor: 'rgba(28,24,20,0.2)', color: RED }}>
                  <span>PAGE {String(cur + 1).padStart(2, '0')} · {beat.beat}</span>
                  <span className="opacity-70">{beat.targetEmotion} / {beat.eventType}</span>
                </div>
                <div className={`${fJP} text-base md:text-lg`} style={{ color: INK }}>
                  {page.text.split('\n').filter(p => p.trim()).map((para, i) => (
                    <p key={i}>{para}</p>
                  ))}
                </div>
                {page.lastRevision && (
                  <div className={`${fMono} text-[10px] mt-4 opacity-50 italic`}>
                    ✎ 直近の微調整: {page.lastRevision}
                  </div>
                )}
              </article>
            ) : (
              <div className={`${fMono} text-sm opacity-50 text-center py-20`}>このページはまだ書かれていません</div>
            )}

            {error && (
              <div className={`mt-6 p-3 border-l-4 ${fMono} text-xs whitespace-pre-wrap break-words`} style={{ borderColor: RED, background: 'rgba(184,48,44,0.06)', color: RED }}>
                ⚠ {error}
              </div>
            )}

            {/* 微調整入力 (現在ページが最新生成済みなら使用可) */}
            {canMicroEdit && microEditOpen && !loading && (
              <div className="mt-8 border-l-4 pl-4 py-3" style={{ borderColor: RED, background: 'rgba(184,48,44,0.04)' }}>
                <div className={`${fMono} text-[10px] tracking-widest mb-2 flex items-center gap-2`} style={{ color: RED }}>
                  <Edit3 className="w-3 h-3" /> このページを微調整 (構造を保持して指示箇所のみ書き換え)
                </div>
                <textarea
                  value={microEditText}
                  onChange={e => setMicroEditText(e.target.value)}
                  placeholder="例: 「彼女は窓の外を見た」の段落をもっと長く / 最後の文を疑問形に / 雨の描写を追加"
                  className={`w-full bg-[#fbf6e8] border p-3 ${fJP} text-sm focus:outline-none transition resize-none`}
                  style={{ borderColor: 'rgba(28,24,20,0.3)', color: INK, minHeight: 70 }}
                  onFocus={e => (e.target.style.borderColor = RED)}
                  onBlur={e => (e.target.style.borderColor = 'rgba(28,24,20,0.3)')}
                />
                <div className="mt-2 flex items-center gap-2">
                  <button
                    onClick={submitMicroEdit}
                    disabled={!microEditText.trim()}
                    className={`${fMono} text-xs px-3 py-1.5 transition disabled:opacity-30`}
                    style={{ background: INK, color: PAPER_LIGHT }}
                  >
                    適用
                  </button>
                  <button
                    onClick={() => { setMicroEditOpen(false); setMicroEditText(''); }}
                    className={`${fMono} text-xs opacity-60 hover:opacity-100`}
                  >
                    キャンセル
                  </button>
                  <span className={`${fMono} text-[10px] opacity-50 ml-auto`}>
                    再生成と異なり、本文の大半は維持されます
                  </span>
                </div>
              </div>
            )}

            {/* 介入入力 */}
            {nextNotGenerated && !loading && (
              <div className="mt-12 border-t pt-6" style={{ borderColor: 'rgba(28,24,20,0.15)' }}>
                <button
                  onClick={() => setIvOpen(!ivOpen)}
                  className={`${fMono} text-[11px] tracking-widest flex items-center gap-2 opacity-70 hover:opacity-100 transition`}
                >
                  <Pencil className="w-3 h-3" />
                  {ivOpen ? '介入を閉じる' : '次ページに介入する(任意)'}
                  {ivOpen ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                </button>
                {ivOpen && (
                  <div className="mt-3">
                    <textarea
                      value={iv}
                      onChange={e => setIv(e.target.value)}
                      placeholder="例: 雪が降り出す描写を入れて / 〇〇との会話を入れる / もっと内省的に"
                      className={`w-full bg-[#fbf6e8] border p-3 ${fJP} text-sm focus:outline-none transition resize-none`}
                      style={{ borderColor: 'rgba(28,24,20,0.3)', color: INK, minHeight: 80 }}
                      onFocus={e => (e.target.style.borderColor = RED)}
                      onBlur={e => (e.target.style.borderColor = 'rgba(28,24,20,0.3)')}
                    />
                    <p className={`${fMono} text-[10px] opacity-50 mt-1`}>
                      指示はビートを置き換えず、ビート達成と両立する形で組み込まれます
                    </p>
                  </div>
                )}
              </div>
            )}

            {/* ナビゲーション */}
            <nav className="mt-12 flex items-center justify-between gap-4">
              <button
                onClick={onPrev}
                disabled={cur === 0 || loading}
                className={`${fMono} text-xs flex items-center gap-1 px-3 py-2 border transition disabled:opacity-30`}
                style={{ borderColor: 'rgba(28,24,20,0.3)', color: INK }}
              >
                <ChevronLeft className="w-4 h-4" /> 前頁
              </button>
              <span className={`${fMono} text-xs opacity-50`}>
                {String(cur + 1).padStart(2, '0')} / {String(total).padStart(2, '0')}
              </span>
              <button
                onClick={onNext}
                disabled={isLast || loading}
                className={`${fMono} text-xs flex items-center gap-1 px-3 py-2 transition disabled:opacity-30`}
                style={{ background: INK, color: PAPER_LIGHT }}
              >
                {loading ? (
                  <><Loader2 className="w-3 h-3 animate-spin" /> 執筆中</>
                ) : nextNotGenerated ? (
                  <>次頁を生成 <ChevronRight className="w-4 h-4" /></>
                ) : (
                  <>次頁 <ChevronRight className="w-4 h-4" /></>
                )}
              </button>
            </nav>

            {/* 物語延長 (最終ページにのみ表示) */}
            {canExtend && !loading && (
              <div className="mt-10 border-t pt-6" style={{ borderColor: 'rgba(28,24,20,0.15)' }}>
                <p className={`${fMono} text-[10px] tracking-widest opacity-70 mb-3 flex items-center gap-2`}>
                  <Plus className="w-3 h-3" />
                  EXTEND · 物語をさらに延長する
                </p>
                <p className={`${fMono} text-[10px] opacity-50 mb-3 leading-relaxed`}>
                  終結に「再起動」を加え、新たな弧を作ります。延長後は新しいビートシートが追加され、続きが生成可能になります。
                </p>
                <div className="flex gap-2 flex-wrap">
                  {[2, 4, 6].map(n => (
                    <button
                      key={n}
                      onClick={() => onExtend(n)}
                      className={`${fMono} text-xs px-4 py-2 border-2 hover:bg-[#1c1814] hover:text-[#fbf6e8] transition`}
                      style={{ borderColor: INK }}
                    >
                      +{n}ページ
                    </button>
                  ))}
                </div>
              </div>
            )}
          </div>
        </main>

        {/* エンジン側パネル */}
        {showEng && beat && (
          <aside
            className="md:w-96 border-t md:border-t-0 md:border-l p-5 md:p-6 md:sticky md:top-12 md:self-start md:max-h-screen md:overflow-y-auto"
            style={{ borderColor: 'rgba(28,24,20,0.2)' }}
          >
            <EnginePanel
              bp={bp} cur={cur} total={total}
              page={page} beat={beat}
              discoveries={discoveries}
              openFlags={openFlags} closedFlags={closedFlags}
              summary={summary} summaryCursor={summaryCursor}
            />
          </aside>
        )}
      </div>
    </div>
  );
}

function LoadingPanel({ msg, beat }) {
  return (
    <div className={`${fMono} text-sm opacity-80 py-12`}>
      <div className="flex items-center gap-3 mb-4">
        <Loader2 className="w-4 h-4 animate-spin" style={{ color: RED }} />
        <span className="ink-pulse">{msg}</span>
      </div>
      {beat && (
        <div className="border-l-2 pl-4 ml-1 space-y-1 text-xs" style={{ borderColor: RED }}>
          <div><span style={{ color: RED }}>beat</span> {beat.beat} / {beat.function}</div>
          <div><span style={{ color: RED }}>emo</span> {beat.targetEmotion} (強度 {beat.intensity})</div>
          <div><span style={{ color: RED }}>event</span> {beat.eventType}</div>
        </div>
      )}
    </div>
  );
}

// ============================================================
// エンジン側パネル
// ============================================================
function EnginePanel({ bp, cur, total, page, beat, discoveries, openFlags, closedFlags, summary, summaryCursor }) {
  const arcData = bp.macroArc.map(b => ({
    page: b.page, intensity: b.intensity, beat: b.beat,
  }));

  return (
    <div className="space-y-6">
      <div>
        <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b`}
            style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
          CURRENT BEAT
        </h4>
        <div className="space-y-2 text-sm">
          <div className={`${fJP} text-lg`} style={{ color: RED }}>{beat.beat}</div>
          <div className={`${fMono} text-xs opacity-80 leading-relaxed`}>{beat.function}</div>
          <div className={`${fMono} text-xs grid grid-cols-3 gap-2 pt-2`}>
            <Stat label="emo" value={beat.targetEmotion} />
            <Stat label="event" value={beat.eventType} />
            <Stat label="intensity" value={beat.intensity?.toFixed(2)} />
          </div>
        </div>
      </div>

      <div>
        <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b`}
            style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
          EMOTION LINE
        </h4>
        <div style={{ height: 120 }}>
          <ResponsiveContainer width="100%" height="100%">
            <LineChart data={arcData} margin={{ top: 5, right: 5, left: 0, bottom: 0 }}>
              <CartesianGrid strokeDasharray="2 4" stroke="rgba(28,24,20,0.1)" vertical={false} />
              <XAxis dataKey="page" tick={{ fontSize: 9, fill: INK, fontFamily: 'JetBrains Mono' }} stroke="rgba(28,24,20,0.3)" />
              <YAxis domain={[0, 1]} hide />
              <Line type="monotone" dataKey="intensity" stroke={BLUE} strokeWidth={1.5} dot={{ r: 3, fill: BLUE }} />
              <ReferenceDot x={cur + 1} y={arcData[cur]?.intensity} r={6} fill={RED} stroke={INK} strokeWidth={1.5} />
            </LineChart>
          </ResponsiveContainer>
        </div>
        <p className={`${fMono} text-[9px] opacity-50 text-center mt-1`}>
          ● 現在地 / line = 設計済み弧
        </p>
      </div>

      {(openFlags.length > 0 || closedFlags.length > 0) && (
        <div>
          <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b`}
              style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
            FORESHADOW &nbsp;<span className="opacity-50">{openFlags.length}↑ / {closedFlags.length}✓</span>
          </h4>
          <div className="space-y-3">
            {openFlags
              .slice()
              .sort((a, b) => (b.importance ?? 0.5) - (a.importance ?? 0.5))
              .map((f, i) => (
                <div key={`o${f.id || i}`} className="border-l-2 pl-2 py-0.5" style={{ borderColor: RED }}>
                  <div className={`${fMono} text-[10px] flex items-baseline gap-2 opacity-70 mb-0.5`}>
                    <span style={{ color: RED }}>↑{f.plantedPage}p</span>
                    {f.category && <span>{CATEGORY_LABEL[f.category] || f.category}</span>}
                    {typeof f.importance === 'number' && (
                      <span className="ml-auto" title="重要度">
                        {'●'.repeat(Math.round(f.importance * 5)) + '○'.repeat(5 - Math.round(f.importance * 5))}
                      </span>
                    )}
                  </div>
                  <div className={`${fMono} text-[11px] leading-relaxed`}>{f.text}</div>
                  {f.payoffHint && (
                    <div className={`${fMono} text-[10px] opacity-50 italic mt-0.5`}>
                      → {f.payoffHint}
                    </div>
                  )}
                </div>
              ))}
            {closedFlags.map((f, i) => (
              <div key={`c${f.id || i}`} className={`${fMono} text-[11px] flex gap-2 opacity-40 line-through`}>
                <span>{f.plantedPage}→{f.paidPage}p</span>
                <span>{f.text}</span>
              </div>
            ))}
            {openFlags.length === 0 && closedFlags.length === 0 && (
              <p className={`${fMono} text-[11px] opacity-40`}>(まだ伏線なし)</p>
            )}
          </div>
        </div>
      )}

      {discoveries.length > 0 && (
        <div>
          <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b`}
              style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
            DISCOVERIES &nbsp;<span className="opacity-50">{discoveries.length}</span>
          </h4>
          <div className="space-y-1">
            {discoveries.slice(-6).map((d, i) => (
              <div key={i} className={`${fMono} text-[11px] opacity-80 leading-relaxed`}>
                <span style={{ color: RED }}>+</span> {d}
              </div>
            ))}
            {discoveries.length > 6 && (
              <p className={`${fMono} text-[10px] opacity-40`}>(他 {discoveries.length - 6} 件)</p>
            )}
          </div>
        </div>
      )}

      {summary && (
        <div>
          <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b flex items-baseline justify-between`}
              style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
            <span>COMPRESSED MEMORY</span>
            <span className="opacity-50 text-[9px]">折畳済 {summaryCursor || 0}p</span>
          </h4>
          <div className={`${fMono} text-[11px] opacity-75 leading-relaxed whitespace-pre-wrap max-h-48 overflow-y-auto pr-1`}>
            {summary}
          </div>
        </div>
      )}

      <div>
        <h4 className={`${fMono} text-[10px] tracking-[0.25em] mb-3 pb-2 border-b flex items-baseline justify-between`}
            style={{ borderColor: 'rgba(28,24,20,0.15)', color: RED }}>
          <span>STYLE GUARD</span>
          {Array.isArray(bp.styleSamples) && bp.styleSamples.length > 1 && (
            <span className="opacity-50 text-[9px]">{bp.styleSamples.length}個の見本</span>
          )}
        </h4>
        <div className="space-y-2">
          {(Array.isArray(bp.styleSamples) && bp.styleSamples.length > 0
              ? bp.styleSamples
              : [bp.styleSample]
          ).map((sample, i, arr) => (
            <p
              key={i}
              className={`${fJP} text-xs italic leading-loose ${i === 0 ? 'opacity-80' : 'opacity-60'}`}
            >
              <span className={`${fMono} text-[9px] not-italic mr-1`} style={{ color: RED }}>
                {i === 0 ? '原' : `+${i}`}
              </span>
              「{sample}」
            </p>
          ))}
        </div>
        <p className={`${fMono} text-[9px] opacity-40 mt-2`}>
          ↑ 毎ページの文体規範として参照(3頁ごとに代表抜粋を自動追加)
        </p>
      </div>
    </div>
  );
}

function Stat({ label, value }) {
  return (
    <div>
      <div className="opacity-50">{label}</div>
      <div style={{ color: INK }}>{value}</div>
    </div>
  );
}

// ============================================================
// 整合性レポートモーダル
// ============================================================
const SEVERITY_STYLE = {
  high:   { color: '#b8302c', label: '重大' },
  medium: { color: '#c4853e', label: '中程度' },
  low:    { color: '#5a7a4a', label: '軽微' },
};
const CATEGORY_LABEL_FULL = {
  character: 'キャラクター',
  world: '世界観',
  timeline: '時系列',
  foreshadow: '伏線',
  tone: '文体・トーン',
};

function ConsistencyReportModal({ report, onClose }) {
  const { issues = [], assessment, atPageCount, ranAt } = report;
  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'rgba(28,24,20,0.6)' }}
      onClick={onClose}
    >
      <div
        className="bg-[#fbf6e8] border-2 max-w-2xl w-full max-h-[85vh] overflow-y-auto page-fade"
        style={{ borderColor: INK, boxShadow: '8px 8px 0 rgba(28,24,20,0.3)' }}
        onClick={e => e.stopPropagation()}
      >
        <div className="border m-2 p-5 md:p-7" style={{ borderColor: 'rgba(28,24,20,0.25)' }}>
          <div className="flex items-baseline justify-between mb-4 flex-wrap gap-2">
            <div>
              <p className={`${fMono} text-[10px] tracking-[0.3em]`} style={{ color: RED }}>
                CONSISTENCY REPORT · 整合性点検
              </p>
              <h3 className={`${fDisp} text-2xl mt-1`}>
                {issues.length === 0 ? '矛盾なし' : `${issues.length}件の指摘`}
              </h3>
            </div>
            <button
              onClick={onClose}
              className={`${fMono} text-xs flex items-center gap-1 opacity-60 hover:opacity-100 transition`}
            >
              <X className="w-4 h-4" />
            </button>
          </div>

          <div className={`${fMono} text-[10px] opacity-50 mb-4 flex gap-3`}>
            <span>点検対象: {atPageCount}頁</span>
            {ranAt && <span>{new Date(ranAt).toLocaleString('ja-JP')}</span>}
          </div>

          {assessment && (
            <div
              className={`${fJP} text-sm leading-relaxed mb-5 p-3 italic`}
              style={{ background: 'rgba(28,24,20,0.04)', color: INK }}
            >
              総評: {assessment}
            </div>
          )}

          {issues.length === 0 ? (
            <div className={`${fMono} text-sm opacity-70 py-8 text-center`}>
              ✓ 検出された矛盾はありません
            </div>
          ) : (
            <div className="space-y-3">
              {issues.map((issue, i) => {
                const sevStyle = SEVERITY_STYLE[issue.severity] || SEVERITY_STYLE.medium;
                return (
                  <div
                    key={i}
                    className="border-l-4 pl-4 py-2"
                    style={{ borderColor: sevStyle.color }}
                  >
                    <div className={`${fMono} text-[10px] tracking-widest mb-1 flex items-center gap-2 flex-wrap`}>
                      <span style={{ color: sevStyle.color }}>● {sevStyle.label}</span>
                      <span className="opacity-60">{CATEGORY_LABEL_FULL[issue.category] || issue.category}</span>
                      {Array.isArray(issue.relatedPages) && issue.relatedPages.length > 0 && (
                        <span className="opacity-60">
                          → {issue.relatedPages.map(p => `${p}p`).join(', ')}
                        </span>
                      )}
                    </div>
                    <p className={`${fJP} text-sm leading-relaxed mb-1`}>{issue.description}</p>
                    {issue.suggestion && (
                      <p className={`${fMono} text-[11px] opacity-70 italic mt-1`}>
                        ◯ {issue.suggestion}
                      </p>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          <div className="mt-6 pt-4 border-t flex justify-end" style={{ borderColor: 'rgba(28,24,20,0.15)' }}>
            <button
              onClick={onClose}
              className={`${fMono} text-xs px-4 py-2`}
              style={{ background: INK, color: PAPER_LIGHT }}
            >
              閉じる
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
