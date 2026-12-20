# よみおこし（yomiokoshi）

文書ファイルを、スクリーンリーダーで聞きやすいテキスト（.txt）に変換するアプリ。視覚障害のある人の情報保障が目的。

入力は PDF・PowerPoint・Word・Excel・HTML・画像（PNG・JPEG）。文字の読み取りに NDLOCR-Lite（国立国会図書館）、文書構造の解析と図表の説明生成に LLM（Claude・GPT・Gemini から選択）を使用。出力はテキスト形式。

<img src="docs/screenshot.png" alt="よみおこしの最初の画面。見出しと表示・設定のボタン、3 つの手順（ファイル選択・変換・確認と修正）、ファイルを選ぶ欄" width="560">

変換結果の例（縦書きの PDF）。左が読み上げ用のテキスト、右が元のページ。

<img src="docs/screenshot-result.png" alt="変換結果の例。左に読み上げ用のテキスト、右に縦書きの元のページを並べて表示" width="560">

## 主な機能

- **多様な形式**：PDF（スキャンを含む）・Office 文書・HTML・画像を、同じ手順でテキストに変換
- **構造を保った読み上げ**：見出し・段組み・表・図を解析し、文書構造に沿ったテキストを生成。元の文書とほぼ同等の情報を、読み上げで得られる
- **ゆっくり変換**：Batch API で料金が半額（Claude・GPT のみ）。最長 24 時間。ページを閉じても続行し、終了後は「変換履歴」へ
- **見比べ**：ページごとの本文と元のページの画像を並べて表示。本文は 1 ページずつ手で修正可能
- **チャットで修正**：「4 枚目の表を短く」のような指示で修正し、新しい版として保存。使う版は選択可能
- **読み方の形式**：図の説明とページの区切りを、ことばで示すか記号で囲むかを選択
- **変換履歴**：結果を保存。開き直し、元のファイルのダウンロード、削除が可能

画面は、キーボードとスクリーンリーダーだけで操作できる作り。詳細な手法の説明は [docs/method.html](docs/method.html)。

## しくみ

- PC の中のコンテナ 1 つで動作（画面・API・文字の読み取りを含む）。準備のときに、ソースからイメージを組み立てて起動。コンテナの実行には Apple の container もしくは Docker を使用
- 待ち受けは `127.0.0.1` のみ（既定のポートは 5180）。ブラウザで http://localhost:5180/ にアクセスして使う
- 変換結果と API キーは、PC の `~/yomiokoshi-data` に保存

## 注意

- この PC からのみアクセス可能。外部には公開されない。パスワードはなく、PC を共用している場合は、ほかのユーザーもアクセス可能
- 読み上げテキストの生成とチャットでは、文書の中身（文字とページの画像）を、選んだモデルの会社（Anthropic・OpenAI・Google）に送信。見積もりと文字の読み取りは PC の中だけで実行
- 画面の料金は、各社の 2026 年 12 月 19 日時点の単価（`backend/models.yaml`）と、1 ドル 150 円で計算した目安。実際の請求は各社の管理画面で確認

## 動作環境

| | 目安 |
|---|---|
| PC | Apple シリコンの Mac、macOS 26 以降（Apple の container）。Docker Desktop でも可 |
| CPU・メモリ | 4 コア以上、8 GB 以上。GPU は不要 |
| ディスク | 空き 10 GB 以上（本体は約 1.6 GB） |
| API キー | 使うモデルの会社のもの（Anthropic・OpenAI・Google のいずれか） |

## インストール

1. [Apple の container](https://github.com/apple/container/releases) をインストール（最新版の `installer-signed.pkg`）
2. よみおこしを取得。Releases の「Source code (zip)」を展開するか、`git clone https://github.com/yuzu-kichi/yomiokoshi.git`
3. 準備を実行（下の「ターミナルから」か「ターミナルを使わない場合」）

準備の途中で Anthropic・OpenAI・Google の API キーを質問される（いずれも省略可。入力したキーはその場で検証）。初回の準備は 2〜10 分。終わるとブラウザで http://localhost:5180/ が開く。

### ターミナルから

```sh
bash ~/Documents/yomiokoshi-1.0.0/install.sh
```

### ターミナルを使わない場合

1. `よみあげの開始.command` をダブルクリック
2. 「検証できませんでした」の警告が出たら「完了」
3. システム設定 →「プライバシーとセキュリティ」で「このまま開く」
4. 準備が始まる。準備の後は、この警告は出ない

## 使い方

| 操作 | 方法 |
|---|---|
| 開始・停止 | `よみあげの開始.command`・`よみあげの停止.command`（停止しても結果は残る） |
| 更新 | zip：新しい版のフォルダの `よみあげの開始.command` を開く。git：`git pull` の後に `bash install.sh`。結果と API キーは引き継ぐ |
| API キーの入れ直し | 設定（歯車）の「API キー」、または `bash install.sh --key` |
| ポートの指定 | `bash install.sh --port 8080`（既定は 5180。使用中なら次の空き番号。一度決めた番号は次回も使う） |
| 円のレート | `~/yomiokoshi-data/.env` に `USD_JPY=145`（既定 150） |

### アンインストール

1. `よみあげのアンインストール.command`（または `bash install.sh --uninstall`）を実行
2. 確認で `yes` と答えると、変換結果と API キー（`~/yomiokoshi-data`）も削除（元に戻せない）
3. よみおこしのフォルダをゴミ箱へ

- 削除するもの：組み立てたイメージ（約 1.6 GB）、container のビルドキャッシュ
- 残るもの：ベースイメージ（`python`、`node`、`ghcr.io/astral-sh/uv`）と container 本体。不要なら `container image rm` で削除（Docker では `docker image rm`）

## 開発用の起動

よみおこしのコードを変更する人向け。使うだけなら不要（「インストール」の手順で足りる）。

画面と API を別のコンテナで動かす。Docker Compose が必要。

```sh
echo 'ANTHROPIC_API_KEY=sk-ant-...' >> .env   # OPENAI_API_KEY・GEMINI_API_KEY も同様。.env は Git に入らない
docker compose up -d --build
```

画面は http://localhost:5180/。`.env` を変えたら `docker compose up -d`、バックエンドのコードを変えたら `docker compose restart backend`（画面は自動で再読み込み）。コンテナは `restart: unless-stopped`。

| 変数 | 既定 | 内容 |
|---|---|---|
| `YOMIOKOSHI_FRONTEND_PORT` | `5180` | 画面のポート |
| `YOMIOKOSHI_FRONTEND_BIND` | `127.0.0.1` | `0.0.0.0` で LAN のほかの端末からも接続可 |
| `YOMIOKOSHI_BACKEND_PORT` | `8020` | API のポート（この Mac からのみ） |
| `YOMIOKOSHI_ALLOWED_HOSTS` | なし | `.local` 以外でアクセスするときのホスト名（カンマ区切り） |
| `USD_JPY` | `150` | 円に換算するレート |

`0.0.0.0` にすると、LAN にいる人は誰でも読み上げテキストの生成（API キーで課金）・閲覧・削除が可能。閉じたネットワークでだけ使うこと。

使うモデルと料金は `backend/models.yaml` で設定。

## データの置き場所

`~/yomiokoshi-data`（開発用の起動ではリポジトリの `data/`）。よみおこしのフォルダを消しても残る。

- `.env`：API キーなどの設定
- `data/yomiokoshi.sqlite3`：変換結果・版・チャット・元のページの画像
- `data/originals/`：元のファイル
- `data/jobs/`：ゆっくり変換の途中のもの

## 構成

```
install.sh    準備・起動・停止・アンインストール（よみあげの〜.command から呼ぶ）
Dockerfile    画面と API を 1 つにまとめたコンテナ（install.sh が使う）
compose.yaml  開発用
backend/      FastAPI。変換 pipeline.py、見積もり estimate.py、チャット chat.py、保存 store.py、API api.py、LLM の呼び出し llm/
frontend/     React + Vite
docs/         method.html（読み上げテキストの生成手法）
samples/      試験用の資料
```

## ライセンスとクレジット

コードと文書は [MIT ライセンス](LICENSE)。`samples/` は Wikipedia の記事と Wikimedia Commons の写真をもとにしているため [CC BY-SA 4.0](samples/README.md)。

次のものは、準備のときにダウンロードして使用（それぞれのライセンスに従う）。

- **[NDLOCR-Lite](https://github.com/ndl-lab/ndlocr-lite)**（国立国会図書館、[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ja)）：文字の読み取り。改変せずに使用
- **LibreOffice**（MPL-2.0）：Word・PowerPoint の PDF 化
- **Noto Sans CJK / Noto Serif CJK**（SIL OFL 1.1）：日本語の描画
- **Python と画面の部品**（FastAPI、Anthropic SDK、pypdfium2、python-pptx、openpyxl、Beautiful Soup、React など。MIT・BSD・Apache-2.0 など）：一覧は `backend/uv.lock` と `frontend/package-lock.json`

LLM の料金は、使う人の API キーで支払い。個人の開発で、国立国会図書館・Anthropic・OpenAI・Google とは無関係。
