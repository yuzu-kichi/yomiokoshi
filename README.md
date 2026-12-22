# よみおこし（yomiokoshi）

文書ファイルを、スクリーンリーダーで聞きやすいテキスト（.txt）に変換するアプリです。そのテキストから、音声ファイル（MP3）も作成できます。視覚障害や読字の困難など、文字から情報を得にくい人の情報保障を目的としています。多言語への翻訳と「やさしい日本語」への書き換えにも対応し、日本語を母語としない人など、言語的マイノリティの人への情報保障にも活用できます。

入力は PDF・PowerPoint・Word・Excel・HTML・画像（PNG・JPEG）。文字の読み取りに NDLOCR-Lite（国立国会図書館）、文書構造の解析と図表の説明生成に LLM（Claude・GPT・Gemini から選択）を使います。出力はテキスト形式です。

<img src="docs/screenshot.png" alt="よみおこしの最初の画面。見出しと表示・設定のボタン、3 つの手順（ファイル選択・変換・確認と修正）、ファイルを選ぶ欄" width="560">

変換結果の例（縦書きの PDF）です。左が読み上げ用のテキスト、右が元のページです。

<img src="docs/screenshot-result.png" alt="変換結果の例。左に読み上げ用のテキスト、右に縦書きの元のページを並べて表示" width="560">

## 主な機能

- **多様な形式**：PDF（スキャンを含む）・Office 文書・HTML・画像を、同じ手順でテキストに変換
- **構造を保った読み上げ**：見出し・段組み・表・図を解析し、文書構造に沿ったテキストを生成。元の文書とほぼ同等の情報を、読み上げで得られる
- **ゆっくり変換**：Batch API で料金が半額（Claude・GPT のみ）。最長 24 時間。ページを閉じても続行し、終了後は「変換履歴」へ
- **見比べ**：ページごとの本文と元のページの画像を並べて表示
- **修正**：本文を 1 ページずつ手で修正するか、「4 枚目の表を短く」のような指示をチャットで出して修正。どちらも新しい版として保存し、使う版は選択可能
- **読み方の形式**：図の説明とページの区切りを、ことばで示すか記号で囲むかを選択
- **多言語対応**：読み上げテキストを日本語・英語・中国語（簡体字）・やさしい日本語に翻訳。ほかの言語も名前で指定可能（タイ語など。エスペラントのような人工言語も可）。原文の言語は LLM で判定し、英語などの原文はその言語のまま読み上げテキストを生成
- **音声ファイル**：読み上げテキストを LLM（Gemini の音声合成）で読ませ、1 本の MP3 にする。画面で再生、またはダウンロード。ページの区切りも読むので、聞きながら位置が分かる
- **変換履歴**：結果を保存。開き直し、元のファイルのダウンロード、削除が可能

画面は、キーボードとスクリーンリーダーだけで操作できます。詳細な手法の説明は「[読み上げテキストの生成手法](https://yuzu-kichi.github.io/yomiokoshi/method.html)」にあります。

## しくみ

- ブラウザで使うウェブアプリ。画面・API・文字の読み取りは、PC の中のコンテナ 1 つで動作。準備のときに、ソースからイメージを組み立てて起動。コンテナの実行には Apple の container もしくは Docker を使用
- 待ち受けは `127.0.0.1` のみ（既定のポートは 5180）。ブラウザで http://localhost:5180/ にアクセスして使う
- 変換結果と API キーは、PC の `~/yomiokoshi-data` に保存

## 注意

- この PC からのみアクセス可能。外部には公開されない。パスワードはなく、PC を共用している場合は、ほかのユーザーもアクセス可能
- 読み上げテキストの生成とチャットでは、文書の中身（文字とページの画像）を、選んだモデルの LLM プロバイダー（Anthropic・OpenAI・Google）に送信。音声ファイルの作成では、読み上げテキストを Google に送信。見積もりと文字の読み取りは PC の中だけで実行
- 音声ファイルの作成には Google（Gemini）の API キーが必要。料金の目安は日本語 1,000 字で約 12 円
- 画面の料金は、各社の 2026 年 12 月 19 日時点の単価（`backend/models.yaml`。Gemini は 2027 年 1 月 1 日からの単価）と、1 ドル 150 円で計算した目安。実際の請求は各社の管理画面で確認

## 動作環境

| | 目安 |
|---|---|
| PC | Apple シリコンの Mac、macOS 26 以降（Apple の container）。Docker Desktop でも可 |
| CPU・メモリ | 4 コア以上、8 GB 以上。GPU は不要 |
| ディスク | 空き 10 GB 以上（本体は約 1.6 GB） |
| API キー | 使う LLM プロバイダーのもの（Anthropic・OpenAI・Google のいずれか）。音声ファイルの作成には Google のキー |

## インストール

1. [Apple の container](https://github.com/apple/container/releases) をインストール（最新版の `installer-signed.pkg`）
2. 「よみおこし」を取得。Releases の「Source code (zip)」を展開するか、`git clone https://github.com/yuzu-kichi/yomiokoshi.git`
3. 準備を実行（下の「ターミナルから」か「ターミナルを使わない場合」）

準備の途中で Anthropic・OpenAI・Google の API キーを質問されます（いずれも省略可。入力したキーはその場で検証します）。初回の準備は 2〜10 分かかります。終わるとブラウザで http://localhost:5180/ が開きます。

### ターミナルから

```sh
cd ~/Documents/yomiokoshi-<版の番号>   # 展開したフォルダ。git clone なら yomiokoshi
bash install.sh
```

### ターミナルを使わない場合

1. `よみあげの開始.command` をダブルクリック
2. 「検証できませんでした」の警告が出たら「完了」
3. システム設定 →「プライバシーとセキュリティ」で「このまま開く」
4. 準備が始まる。準備の後は、この警告は出ない

### 企業や学校のネットワーク

プロキシや独自の証明書を使うネットワークでは、次の設定が必要です（Docker のみ対応）。アドレスと証明書は、ネットワークの管理者に確認してください。

```sh
export HTTP_PROXY=http://proxy.example.com:8080 HTTPS_PROXY=http://proxy.example.com:8080
YOMIOKOSHI_CA_CERT=~/ca.crt bash install.sh
```

- **プロキシ**：`HTTP_PROXY`・`HTTPS_PROXY`・`NO_PROXY` を、組み立てと起動後のコンテナの両方に使用。保存しないので、`--start` のときにも必要。`localhost` のプロキシにはコンテナから届かないため、対象外
- **証明書**：通信を検査するネットワークで必要。PEM 形式。`~/yomiokoshi-data/ca.crt` に保存し、次回からは指定不要。使用をやめるときはこのファイルを削除
- **Docker 自体の設定**：`python` などのイメージの取得は Docker が行うため、[Docker のプロキシ](https://docs.docker.com/engine/daemon/proxy/)と証明書の設定も別に必要
- **準備のときの接続先**：`docker.io`・`ghcr.io`・`deb.debian.org`・`registry.npmjs.org`・`pypi.org`・`files.pythonhosted.org`・`lab.ndl.go.jp`
- **使うときの接続先**：`api.anthropic.com`・`api.openai.com`・`generativelanguage.googleapis.com`（使うプロバイダーのものだけ）。接続が禁止されていると、変換は不可

文書の中身を LLM プロバイダーに送信するため、組織の規則で認められているかも確認してください。

### 保存場所の変更

変換結果と API キーは `~/yomiokoshi-data` に保存します。`YOMIOKOSHI_HOME` で別の場所に変更できます。

```sh
YOMIOKOSHI_HOME=/data/yomiokoshi-data bash install.sh
```

- **必要な場合**：ホームのフォルダがネットワーク上のディスク（NFS）にあるサーバー。Docker が保存場所に入れず、起動に失敗することがある。サーバー自身のディスクにあるフォルダを指定
- **指定のしかた**：`/` で始まる場所。設定は保存しないので、`--start`・`--stop`・`--key`・`--uninstall` のときにも同じ指定が必要
- **権限**：新しく作るフォルダには、本人だけが入れる。API キーを保存するため、既存のフォルダを使うときは、ほかの人が読めないことを確認

## 使い方

| 操作 | 方法 |
|---|---|
| 開始・停止 | `よみあげの開始.command`・`よみあげの停止.command`（停止しても結果は残る） |
| 更新 | zip：新しい版のフォルダの `よみあげの開始.command` を開く。git：`git pull` の後に `bash install.sh`。結果と API キーは引き継ぐ |
| API キーの入れ直し | 設定（歯車）の「API キー」、または `bash install.sh --key` |
| ポートの指定 | `bash install.sh --port 8080`（既定は 5180。その番号が使用中なら次の空き番号。一度決めた番号は次回も使う） |
| 円のレート | `~/yomiokoshi-data/.env` に `USD_JPY=145`（既定 150） |

### アンインストール

1. `よみあげのアンインストール.command`（または `bash install.sh --uninstall`）を実行
2. 確認で `yes` と答えると、変換結果と API キー（`~/yomiokoshi-data`）も削除（元に戻せない）
3. 「よみおこし」のフォルダをゴミ箱へ

- 削除するもの：組み立てたイメージ（約 1.6 GB）、container のビルドキャッシュ
- 残るもの：ベースイメージ（`python`、`node`、`ghcr.io/astral-sh/uv`）と container 本体。これらが不要なら `container image rm` で削除（Docker では `docker image rm`）

## 開発用の起動

「よみおこし」のコードを変更する人向けです。使うだけなら不要です（「インストール」の手順で足ります）。

画面と API を別のコンテナで動かします。Docker Compose が必要です。

```sh
echo 'ANTHROPIC_API_KEY=sk-ant-...' >> .env   # OPENAI_API_KEY・GEMINI_API_KEY も同様。.env は Git に入らない
docker compose up -d --build
```

画面は http://localhost:5180/ です。`.env` を変えたら `docker compose up -d`、バックエンドのコードを変えたら `docker compose restart backend` を実行します（画面は自動で再読み込みします）。コンテナは `restart: unless-stopped` です。

| 変数 | 既定 | 内容 |
|---|---|---|
| `YOMIOKOSHI_FRONTEND_PORT` | `5180` | 画面のポート |
| `YOMIOKOSHI_FRONTEND_BIND` | `127.0.0.1` | `0.0.0.0` で LAN のほかの端末からも接続可 |
| `YOMIOKOSHI_BACKEND_PORT` | `8020` | API のポート（この Mac からのみ） |
| `YOMIOKOSHI_ALLOWED_HOSTS` | なし | `.local` 以外でアクセスするときのホスト名（カンマ区切り） |
| `USD_JPY` | `150` | 円に換算するレート |

`0.0.0.0` にすると、LAN にいる人は誰でも読み上げテキストの生成（API キーで課金）・閲覧・削除ができます。閉じたネットワークでだけ使ってください。

### LLM（モデル）の追加

使うモデルと料金は `backend/models.yaml` に 1 つずつ書きます。対応する LLM プロバイダーは Anthropic・OpenAI・Google の 3 つです。

1. 各社の公式の料金表で、100 万トークンあたりの単価（米ドル）を確認
2. `backend/models.yaml` の `models:` に項目を追加。料金の出どころ（料金表の URL、どの条件の単価か、確認した日）をコメントで残す
3. `docker compose restart backend` で読み込み。書き方の誤りは、起動時にどの項目かを示すエラーになる
4. 設定（歯車）のモデルの選択肢に出ることを確認

```yaml
  # 料金は https://example.com/pricing の Standard、入力 200K トークン以下（2026-12-20 に確認）
  - id: example-model-2     # API に渡すモデル名
    provider: openai        # anthropic / openai / gemini
    label: Example Model 2  # 画面に出す名前
    usd_per_1m_tokens:
      input: 1.00
      output: 5.00
      cache_read: 0.10      # 省略すると input と同じ
      cache_write: 1.25     # 省略すると input と同じ
```

| 項目 | 既定 | 内容 |
|---|---|---|
| `enabled` | `true` | `false` で使わない（書いたまま止めておける） |
| `hidden` | `false` | `true` で画面の選択肢に出さない（料金の計算と、軽い用途にだけ使う） |
| `batch` | `true` | `false` でゆっくり変換（Batch API）を使わない |
| `light` | `false` | `true` で、そのプロバイダーの軽い用途（原文の言語の判定、言語の名前の確認）に使う安いモデル。`hidden: true` と一緒に書く |
| `speech` | `false` | `true` で、音声ファイルの作成に使うモデル。選択肢には出ない。いちばん上のものを使用（対応は `provider: gemini` のみ） |

- 既定のモデルは、使えるもの（`enabled` で `hidden` でないもの）のうち、いちばん上
- 軽い用途には、変換やチャットに選んだモデルと同じプロバイダーの `light` のモデルを使用。そのプロバイダーに `light` のモデルがなければ、選んだモデルをそのまま使用
- 料金の単価は、画面の料金の目安と記録に使用。各社が単価を変えたら書き直す
- 3 社以外のプロバイダーを足すには、`backend/llm/` に呼び出しのコードが必要

### 偽の LLM（料金のかからない動作確認）

画面のアドレスに `?fake=1` を付けて開くと、選べるモデルが偽の LLM だけになります（`?fake=0` で戻ります）。LLM を呼ばずに決まった文を返すので、料金はかかりません。長い変換、取り消し、一時停止などの確認に使います。

- 偽の LLM：1 回 1 秒で返す。変換の OCR は飛ばす
- 画面の料金は、見積もりと同じ考え方で出した量を `backend/models.yaml` の単価で計算したもの（請求はない）
- 動きは `backend/models.yaml` の `fake:` で変更

| 項目 | 内容 |
|---|---|
| `delay` | 1 回の呼び出しで待つ秒数 |
| `ocr` | `true` で変換に本物の OCR を通す（既定は飛ばす） |
| `costly_from` | この番号のページ・区切りから使用量を増やす（`0` で増やさない） |
| `costly_scale` | 増やす倍率 |

## データの置き場所

`~/yomiokoshi-data` です（開発用の起動ではリポジトリの `data/`）。「よみおこし」のフォルダを消しても残ります。
Linux の Docker では、コンテナを実行した人のユーザー権限で動かすため、ファイルの持ち主もその人になります。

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

コードと文書は [MIT ライセンス](LICENSE) です。`samples/` は Wikipedia の記事と Wikimedia Commons の写真をもとにしているため [CC BY-SA 4.0](samples/README.md) です。

次のものは、準備のときにダウンロードして使います（それぞれのライセンスに従います）。

- **[NDLOCR-Lite](https://github.com/ndl-lab/ndlocr-lite)**（国立国会図書館、[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/deed.ja)）：文字の読み取り。改変せずに使用
- **LibreOffice**（MPL-2.0）：Word・PowerPoint の PDF 化
- **Noto Sans CJK / Noto Serif CJK**（SIL OFL 1.1）：日本語の描画
- **[lameenc](https://github.com/chrisstaite/lameenc)**（LAME を使用、LGPL-3.0）：音声ファイル（MP3）の作成。改変せずに使用
- **Python と画面の部品**（FastAPI、Anthropic SDK、pypdfium2、python-pptx、openpyxl、Beautiful Soup、React など。MIT・BSD・Apache-2.0 など）：一覧は `backend/uv.lock` と `frontend/package-lock.json`

LLM の料金は、使う人の API キーで支払います。個人の開発で、国立国会図書館・Anthropic・OpenAI・Google とは関係ありません。
