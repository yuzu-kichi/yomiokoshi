#!/bin/bash
# よみおこしを、このパソコンだけで使えるように準備して起動する。
#
#   bash install.sh           準備（初回と、新しい版にしたとき）
#   bash install.sh --start   起動（準備がまだなら、準備から始める）
#   bash install.sh --stop    止める
#   bash install.sh --key     API キー（Anthropic、GPT を使うなら OpenAI、Gemini を使うなら Google）を入れ直す
#   bash install.sh --uninstall  取り除く（変換した結果と API キーを消すかは、そのとき聞く）
#
#   --port 番号 を付けると、画面を開くポートを変えられる（例：bash install.sh --port 8080）。
#   番号は保存し、次からも使う。決めなければ 5180（使われていれば次の空いている番号）。
#
# 企業や学校など、プロキシや独自の証明書を使うネットワークのとき（Docker のみ。README の「企業や学校のネットワーク」）：
#   HTTP_PROXY・HTTPS_PROXY・NO_PROXY   この環境変数があれば、組み立てと、動かすコンテナに渡す
#   YOMIOKOSHI_CA_CERT=証明書のファイル  組織の証明書（PEM）。一度渡せば保存し、次からも使う
#
# 保存場所は YOMIOKOSHI_HOME=フォルダ で変えられる（絶対パス。保存しないので、起動や停止のときにも付ける）。
#
# Mac では Apple の container、なければ Docker を使う。
# 変換した結果・API キー・設定は、このフォルダではなく ~/yomiokoshi-data に置く
# （新しい版のフォルダに入れ替えても引き継ぐため）。
set -uo pipefail
cd "$(dirname "$0")" || exit 1

NAME=yomiokoshi-app
HOME_DIR=${YOMIOKOSHI_HOME:-$HOME/yomiokoshi-data}
ENV_FILE=$HOME_DIR/.env
LOG=$HOME_DIR/install.log
CA_FILE=$HOME_DIR/ca.crt            # 組織の証明書（渡されたときだけある）
CA_BUNDLE=$HOME_DIR/ca-bundle.crt   # 一般の証明書に、組織の証明書を足したもの
LAUNCHER=よみあげの開始.command
STOPPER=よみあげの停止.command
UNINSTALLER=よみあげのアンインストール.command
CONTAINER_PAGE=https://github.com/apple/container/releases

say() { printf '%s\n' "$*"; }
die() { printf '\nエラー：%s\n' "$*" >&2; exit 1; }
# Mac でダブルクリックすると、ターミナルのウインドウが開いたまま残る。閉じてよいときが分かるように知らせる
keep_open() { [ "$(uname -s)" != Darwin ] || say "終わるまで、このウインドウを閉じないでください。"; }
may_close() { [ "$(uname -s)" != Darwin ] || { say ""; say "終わりました。このウインドウは閉じてかまいません。"; }; }
open_url() { if command -v open >/dev/null; then open "$1"; elif command -v xdg-open >/dev/null; then xdg-open "$1" >/dev/null 2>&1; fi; }

# --- .env の読み書き（キーは画面にもコマンドの引数にも出さない） ---
get_env() { [ -f "$ENV_FILE" ] && sed -n "s/^$1=//p" "$ENV_FILE" | tail -1; }
set_env() {
  local tmp
  tmp=$(umask 077; mktemp "$ENV_FILE.XXXXXX") || die "設定を保存できませんでした。"
  { [ -f "$ENV_FILE" ] && grep -v "^$1=" "$ENV_FILE"; printf '%s=%s\n' "$1" "$2"; } > "$tmp"
  mv -f "$tmp" "$ENV_FILE" || die "設定を保存できませんでした。"
}

# キーが通るかを、その会社のモデルの一覧を取って確かめる（料金はかからない）。Google は無効なキーに 400 を返す。
# キーはコマンドの引数に出さないように、curl の設定として標準入力から渡す。答えは HTTP の状態コード
key_works() {
  case "$1" in
    anthropic)
      printf 'header = "x-api-key: %s"\n' "$2" \
        | curl -s -m 15 -o /dev/null -w '%{http_code}' -K - -H 'anthropic-version: 2023-06-01' \
          'https://api.anthropic.com/v1/models?limit=1' ;;
    openai)
      printf 'header = "Authorization: Bearer %s"\n' "$2" \
        | curl -s -m 15 -o /dev/null -w '%{http_code}' -K - 'https://api.openai.com/v1/models' ;;
    gemini)
      printf 'header = "x-goog-api-key: %s"\n' "$2" \
        | curl -s -m 15 -o /dev/null -w '%{http_code}' -K - 'https://generativelanguage.googleapis.com/v1beta/models?pageSize=1' ;;
  esac
}

# API キーを尋ねて .env に保存する。引数は anthropic、openai、gemini。
# 何も入れずに Enter なら、いまのキーのまま（なければ、キーなし）。
# OpenAI のキーは GPT、Google のキーは Gemini を使うときだけ要る。尋ねたことは空の値で残し、準備のたびには聞かない
ask_key() {
  local provider=$1 var label console prefix old_prefix hint key head
  case "$provider" in
    anthropic) var=ANTHROPIC_API_KEY label=Anthropic console=https://console.anthropic.com/ prefix=sk-ant- hint="Claude Console" ;;
    openai) var=OPENAI_API_KEY label=OpenAI console=https://platform.openai.com/api-keys prefix=sk- hint="OpenAI の管理画面" ;;
    gemini) var=GEMINI_API_KEY label=Google console=https://aistudio.google.com/apikey prefix=AQ. old_prefix=AIza hint="Google AI Studio" ;;
  esac
  old_prefix=${old_prefix:-$prefix}  # 以前の形（Google の AIza）には注意を出さない
  say ""
  if [ "$provider" = openai ]; then
    say "GPT（OpenAI のモデル）も使うときは、OpenAI の API キーを貼り付けて、Enter を押してください。"
    say "使わないときは、何も入れずに Enter を押してください。"
  elif [ "$provider" = gemini ]; then
    say "Gemini（Google のモデル）も使うときは、Google の API キーを貼り付けて、Enter を押してください。"
    say "使わないときは、何も入れずに Enter を押してください。"
  else
    say "Anthropic の API キーを貼り付けて、Enter を押してください。"
  fi
  say "キーは ${console} で作れます。通常は ${prefix} で始まる文字です。"
  if [ -n "$(get_env "$var")" ]; then
    say "いまのキーのままにするときは、何も入れずに Enter を押してください。"
  elif [ "$provider" = anthropic ]; then
    say "あとで入れるときは、何も入れずに Enter を押してください。"
  fi
  [ -t 0 ] || die "入力を受け取れません。ターミナルで実行してください。"
  # 貼り付けた文字が一瞬でも見えないように、先に表示を止めてから尋ねる
  trap 'stty echo; say ""; exit 1' INT TERM
  while :; do
    stty -echo
    printf '%s の API キー：' "$label"
    IFS= read -r key || { stty echo; say ""; die "入力を受け取れませんでした。"; }
    stty echo
    say ""
    key=$(printf '%s' "$key" | tr -d '[:space:]')
    if [ -z "$key" ]; then
      if [ -n "$(get_env "$var")" ]; then
        say "いまのキーのままにします。"
      elif [ "$provider" != anthropic ]; then
        set_env "$var" ""
        say "${label} のキーなしで続けます。あとで使うときは bash install.sh --key で入れてください。"
      else
        say "キーなしで続けます。変換するには、あとで bash install.sh --key で入れてください。"
      fi
      trap - INT TERM; return
    fi
    case "$provider:$key" in
      openai:sk-ant-*) say "これは Anthropic のキーです。OpenAI のキーを貼り付けてください。" ;;
      *:*[!A-Za-z0-9_.+/=:~-]*) say "キーに使えない文字が入っています。もう一度貼り付けてください。" ;;
      *)
        # 頭の文字は提供元が変えることがあるので、違っていても注意だけにして、使えるかどうかは問い合わせて決める
        case "$key" in
          "$prefix"*|"$old_prefix"*) head=${key:0:${#prefix}+6} ;;
          *) head=""; say "注意：通常は ${prefix} で始まりますが、このまま確かめます。" ;;
        esac
        # 貼れたか・別のキーでないかを確かめられるように、頭と終わりの 4 文字と長さだけ見せる
        say "受け取りました：${head}…${key: -4}（${#key} 文字）"
        case "$(key_works "$provider" "$key")" in
          200) say "このキーは使えます。" ;;
          400|401|403) say "このキーは通りませんでした（正しくないか、${hint}で消されています）。もう一度貼り付けてください。"; continue ;;
          *) say "いまはキーを確かめられませんでした（インターネットにつながっていないかもしれません）。このまま保存します。" ;;
        esac
        set_env "$var" "$key"; say "キーを保存しました（${ENV_FILE}）。"; trap - INT TERM; return ;;
    esac
  done
}

# 準備のとき：まだ尋ねていないキーだけを尋ねる（OpenAI・Google は、空の値があれば尋ね済み）
ask_missing_keys() {
  [ -n "$(get_env ANTHROPIC_API_KEY)" ] || ask_key anthropic
  { [ -f "$ENV_FILE" ] && grep -q '^OPENAI_API_KEY=' "$ENV_FILE"; } || ask_key openai
  { [ -f "$ENV_FILE" ] && grep -q '^GEMINI_API_KEY=' "$ENV_FILE"; } || ask_key gemini
}

# 組み立てに使うファイルの中身から決まる番号。版が変わると番号も変わり、組み立て直しになる
version() {
  local sum="shasum -a 256"
  command -v shasum >/dev/null || sum=sha256sum   # Linux には shasum がないことがある（結果は同じ）
  find Dockerfile .dockerignore backend frontend docs \
    \( -name node_modules -o -name .venv -o -name dist -o -name __pycache__ -o -name design-brief \) -prune \
    -o -type f ! -name .DS_Store ! -name '.env*' ! -name '*.pyc' ! -name '*.tsbuildinfo' -print0 \
    | LC_ALL=C sort -z | xargs -0 $sum | $sum | cut -c1-12
}

# --- どちらのしくみを使うか ---
apple_ok() {
  [ "$(uname -s)" = Darwin ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] \
    && [ "$(sw_vers -productVersion | cut -d. -f1)" -ge 26 ]
}
choose_engine() {
  ENGINE=${YOMIOKOSHI_ENGINE:-}
  [ -n "$ENGINE" ] && return
  if apple_ok && command -v container >/dev/null; then ENGINE=container; return; fi
  if command -v docker >/dev/null && docker info >/dev/null 2>&1; then ENGINE=docker; return; fi
  if apple_ok; then
    say "先に、Apple の container を入れてください。"
    say "1. いまから開くページで、いちばん新しい版の「Assets」を開きます。"
    say "2. 名前が installer-signed.pkg で終わるファイルをダウンロードして開きます。"
    say "3. 入れ終わったら、もう一度 bash install.sh を実行します。"
    open_url "$CONTAINER_PAGE"
    die "container が見つかりません。"
  fi
  die "Docker が見つからないか、起動していません。Docker Desktop を入れて起動してから、もう一度実行してください。"
}
# container のサービスが動いているか。container system status は tmux の中などで
# 「動いていない」と誤って答えることがあるので、実際に一覧を取れるかで確かめる
engine_up() { container list >/dev/null 2>&1; }
start_engine() {
  [ "$ENGINE" = container ] || return 0
  engine_up && return 0
  say "Apple の container を起動します。初めてのときは、Linux のカーネル（仮想マシンのもと）を"
  say "GitHub からダウンロードするので、数分かかることがあります。"
  container system start --enable-kernel-install >> "$LOG" 2>&1 \
    || die "container を起動できませんでした。くわしい記録：$LOG"
}

# --- プロキシと、組織の証明書 ---
# プロキシは環境変数から取る。大文字と小文字の片方しか見ない部品があるので（apt は小文字だけ）、両方の名前で渡す。
# 値はパスワードを含むことがあるので、画面にもコマンドの引数にも出さず、名前だけを渡して環境変数から引き継がせる
PROXY_NAMES=()
use_proxy() {
  local upper lower value
  for upper in HTTP_PROXY HTTPS_PROXY; do
    lower=$(printf '%s' "$upper" | tr '[:upper:]' '[:lower:]')
    value=${!lower:-${!upper:-}}
    [ -n "$value" ] || continue
    # このパソコンの中だけのプロキシには、コンテナから届かない。渡すと、直接つながる場合まで失敗する
    if [[ $value =~ ^([a-zA-Z0-9]+://)?([^@/]*@)?(localhost|127\.[0-9.]+|\[::1\])(:|/|$) ]]; then
      say "${upper} はこのパソコンの中だけのアドレスなので、コンテナには渡しません。"
      continue
    fi
    export "$upper=$value" "$lower=$value"
    PROXY_NAMES+=("$upper" "$lower")
  done
  [ ${#PROXY_NAMES[@]} -gt 0 ] || return 0
  value=${no_proxy:-${NO_PROXY:-}}
  if [ -n "$value" ]; then export NO_PROXY="$value" no_proxy="$value"; PROXY_NAMES+=(NO_PROXY no_proxy); fi
  say "プロキシの設定を使います（環境変数 HTTP_PROXY・HTTPS_PROXY）。"
}
save_ca() {
  local from=${YOMIOKOSHI_CA_CERT:-}
  [ -n "$from" ] || return 0
  [ -r "$from" ] || die "証明書のファイルを読めません：${from}"
  grep -q 'PRIVATE KEY' "$from" && die "秘密鍵が入っています。証明書だけのファイルを指定してください：${from}"
  grep -q 'BEGIN CERTIFICATE' "$from" \
    || die "証明書の形式が違います（PEM 形式のファイルが必要です）。変換の例：openssl x509 -inform der -in 元のファイル -out ca.crt"
  # 改行で終わっていないと、つないだときに次の証明書とくっつくので、改行を足す
  if ! [ "$from" -ef "$CA_FILE" ]; then { tr -d '\r' < "$from"; echo; } > "$CA_FILE" || die "証明書を保存できませんでした。"; fi
  say "組織の証明書を使います（${CA_FILE} に保存しました）。"
}
# 動かすコンテナで使う証明書。一般の証明書はイメージの中のものを使う
make_ca_bundle() {
  docker run --rm --entrypoint cat "$IMAGE" /etc/ssl/certs/ca-certificates.crt > "$CA_BUNDLE.tmp" 2>> "$LOG" \
    && grep -q 'BEGIN CERTIFICATE' "$CA_BUNDLE.tmp" && cat "$CA_FILE" >> "$CA_BUNDLE.tmp" && mv -f "$CA_BUNDLE.tmp" "$CA_BUNDLE" \
    || die "証明書を準備できませんでした。くわしい記録：$LOG"
}
# 組み立てに失敗したとき、ネットワークが原因らしければ、対処を出す
explain_failure() {
  [ "$ENGINE" = docker ] || return 0
  if grep -qiE 'certificate.?verify.?failed|self.signed.certificate|unable to (get local issuer|verify the first)|UnknownIssuer|invalid peer certificate|x509:' "$LOG"; then
    say ""
    say "証明書を確かめられず、ダウンロードできませんでした。"
    say "企業や学校のネットワークでは、組織の証明書が必要なことがあります。"
    say "ネットワークの管理者から証明書のファイルを受け取り、次のように実行してください。"
    say "  YOMIOKOSHI_CA_CERT=証明書のファイル bash install.sh"
  elif grep -qiE 'unable to connect|could not connect|connection (timed out|refused)|temporary failure|could not resolve|ETIMEDOUT|ECONNREFUSED|ECONNRESET|ENOTFOUND|EAI_AGAIN|i/o timeout|proxy authentication|dns error|no such host' "$LOG"; then
    say ""
    say "インターネットに接続できず、ダウンロードできませんでした。"
    say "企業や学校のネットワークでは、プロキシの設定が必要なことがあります。"
    say "ネットワークの管理者にアドレスを確認し、次のように実行してください。"
    say "  export HTTP_PROXY=http://アドレス:ポート HTTPS_PROXY=http://アドレス:ポート"
    say "  bash install.sh"
  else
    return 0
  fi
  if grep -qiE 'failed to resolve source metadata|failed to do request|failed to pull|error pulling' "$LOG"; then
    say "もとになる部品（python・node・uv）の取得で失敗しています。Docker 自体にも、プロキシと証明書の設定が必要です。"
  fi
  say "くわしくは、README の「企業や学校のネットワーク」を見てください。"
}

# --- 保存場所 ---
# ホームが NFS で root_squash が有効だと、root で動く Docker が保存場所に入れず、起動に失敗する。
# 設定によっては動くので、組み立ての前に知らせるだけにする
advise_home() {
  say "次のように、このサーバーのディスクにあるフォルダを保存場所に指定してください。"
  say "  YOMIOKOSHI_HOME=/フォルダの場所/yomiokoshi-data bash install.sh"
  say "くわしくは、README の「保存場所の変更」を見てください。"
}
warn_nfs() {
  [ "$ENGINE" = docker ] || return 0
  # GNU の stat だけ（Mac の stat は書き方が違い、失敗するので何も出ない）
  case "$(stat -f -c %T "$HOME_DIR" 2>/dev/null)" in
    nfs*)
      say "注意：保存場所（${HOME_DIR}）は、ネットワーク上のディスク（NFS）です。"
      say "Docker がフォルダに入れず、組み立てのあとの起動に失敗することがあります。"
      say "失敗したときは、保存場所の変更が必要です。すぐに変えるときは、Ctrl-C で中止できます。"
      advise_home
      say "" ;;
  esac
}
explain_mount_failure() {
  [ "$ENGINE" = docker ] && grep -qi 'mount source path' "$LOG" && grep -qi 'permission denied' "$LOG" || return 0
  say ""
  say "Docker が保存場所（${HOME_DIR}）に入れず、起動できませんでした。"
  say "ホームのフォルダがネットワーク上のディスク（NFS）にあると、起こることがあります。"
  advise_home
}

# 組み立ての記録から、いまの工程を調べて STEP と STEP_NAME に入れる（Dockerfile の順番に合わせる）
# 大きさは 2026 年 12 月に組み立てたときのもの（版によって少し変わる）
STEPS=5
find_step() {
  STEP=1 STEP_NAME="もとになる部品：Python 3.12（約 45 MB）、Node.js 22（約 80 MB、画面を作るのに使うだけ）、uv（約 20 MB）"
  if grep -qE '^#[0-9]+ .*RUN apt-get' "$LOG"; then STEP=2 STEP_NAME="LibreOffice（Word・PowerPoint を PDF にする）と日本語のフォント Noto CJK（約 190 MB、Debian から）"; fi
  if grep -qE '^#[0-9]+ .*RUN .*uv sync' "$LOG"; then STEP=3 STEP_NAME="Python の部品 68 個（約 100 MB、PyPI から。Claude を呼ぶ部品、文字の読み取りの NDLOCR-Lite、OpenCV など）"; fi
  if grep -qE '^#[0-9]+ .*RUN .*XDG_CACHE_HOME' "$LOG"; then STEP=4 STEP_NAME="文字の読み取りのモデル（約 150 MB、国立国会図書館の lab.ndl.go.jp から。中身が正しいか照合します）"; fi
  if grep -qE '^#[0-9]+ .*(COPY --from=frontend|exporting)' "$LOG"; then STEP=5 STEP_NAME="仕上げ"; fi
}

build() {
  local pid started=$SECONDS next=60 shown=0 v
  say "よみおこしを組み立てます。"
  say "このパソコンの中に、よみおこし専用の小さな Linux の環境（コンテナ）を作り、"
  say "次のものをインターネットからダウンロードして入れます。合わせて約 600 MB です。"
  say "初回は 2〜10 分ほどかかります（ネットの速さで変わります）。組み立てたあとの大きさは約 700 MB です。"
  keep_open
  set -- build --progress plain -t "$IMAGE"
  if [ "$ENGINE" = container ]; then set -- "$@" -m 4G; fi
  for v in ${PROXY_NAMES[@]+"${PROXY_NAMES[@]}"}; do set -- "$@" --build-arg "$v"; done
  if [ "$ENGINE" = docker ] && [ -s "$CA_FILE" ]; then set -- "$@" --secret "id=ca,src=$CA_FILE"; fi
  "$ENGINE" "$@" . >> "$LOG" 2>&1 &
  pid=$!
  trap 'kill $pid 2>/dev/null; say ""; die "中止しました。"' INT TERM
  while kill -0 "$pid" 2>/dev/null; do
    sleep 1
    find_step
    if [ "$STEP" -gt "$shown" ]; then say "  ${STEP}/${STEPS} ${STEP_NAME}"; shown=$STEP; fi
    if [ $((SECONDS - started)) -ge $next ]; then say "  続いています（$((next / 60)) 分たちました）"; next=$((next + 60)); fi
  done
  wait "$pid" || { explain_failure; die "組み立てに失敗しました。くわしい記録：$LOG"; }
  trap - INT TERM
  # 組み立て用のコンテナは残り続けてメモリを使うので止める
  [ "$ENGINE" = container ] && container builder stop >> "$LOG" 2>&1
  say "組み立てが終わりました（$(((SECONDS - started) / 60)) 分 $(((SECONDS - started) % 60)) 秒）。"
}

# この版の準備（組み立て）がもう済んでいるか
is_built() { "$ENGINE" image inspect "$IMAGE" >/dev/null 2>&1; }

# 前の版の組み立て結果（1.7GB ほど）を消す。新しい版が動いてから呼ぶ
forget_old_image() {
  local record=$HOME_DIR/.image-$ENGINE old
  old=$(cat "$record" 2>/dev/null)
  [ "$old" = "$IMAGE" ] && return
  if [ -n "$old" ]; then "$ENGINE" image rm "$old" >> "$LOG" 2>&1; fi
  printf '%s\n' "$IMAGE" > "$record"
}

# Linux の Docker では、コンテナを使う人のユーザー番号で動かす。root で動かすと、保存場所のファイルの持ち主が
# root になり、本人が消せなくなるため。Mac と、root を使わない Docker（rootless）では、もともと本人のものになる。
# そこで番号を変えると、かえって読み書きできなくなるので、そのまま動かす
run_as_user() {
  [ "$ENGINE" = docker ] && [ "$(uname -s)" = Linux ] \
    && ! docker info --format '{{.SecurityOptions}}' 2>/dev/null | grep -qE 'rootless|userns'
}
# 前の版が root で作ったファイルがあれば、持ち主を本人に直す
fix_owner() {
  local image=$1
  [ -d "$HOME_DIR" ] && run_as_user && [ -n "$(find "$HOME_DIR" ! -user "$(id -u)" -print 2>/dev/null | head -1)" ] || return 0
  docker run --rm --user 0:0 -v "$HOME_DIR:/target" --entrypoint chown "$image" -R -h "$(id -u):$(id -g)" /target >> "$LOG" 2>&1
}

remove() {
  if [ "$ENGINE" = container ]; then container delete --force "$NAME" >/dev/null 2>&1
  else docker rm -f "$NAME" >/dev/null 2>&1; fi
  return 0
}

launch() {
  local port bind first v
  remove
  bind=$(get_env YOMIOKOSHI_FRONTEND_BIND); bind=${bind:-127.0.0.1}
  port=$(get_env YOMIOKOSHI_FRONTEND_PORT); port=${port:-5180}; first=$port
  while port_in_use "$port"; do
    port=$((port + 1))
    [ $port -le $((first + 20)) ] || die "空いているポートが見つかりません。"
  done
  if [ "$port" != "$first" ]; then say "ポート $first はほかのアプリが使っているので、$port を使います。"; set_env YOMIOKOSHI_FRONTEND_PORT "$port"; fi
  [ -f "$ENV_FILE" ] || (umask 077; : > "$ENV_FILE")
  mkdir -p "$HOME_DIR/data"
  # 画面の設定から API キーを入れ直せるように、.env のあるフォルダも渡す（書き換えるのは .env のキーの行だけ）
  set -- run -d --name "$NAME" -p "$bind:$port:8000" --env-file "$ENV_FILE" -v "$HOME_DIR/data:/data" \
    -v "$HOME_DIR:/yomiokoshi-data" -e YOMIOKOSHI_ENV_FILE=/yomiokoshi-data/.env
  if run_as_user; then
    fix_owner "$IMAGE" || { explain_mount_failure; die "保存場所のファイルの持ち主を直せませんでした。くわしい記録：$LOG"; }
    set -- "$@" --user "$(id -u):$(id -g)" -e HOME=/tmp
  fi
  for v in ${PROXY_NAMES[@]+"${PROXY_NAMES[@]}"}; do set -- "$@" -e "$v"; done
  if [ "$ENGINE" = docker ] && [ -s "$CA_FILE" ]; then make_ca_bundle; set -- "$@" -e SSL_CERT_FILE=/yomiokoshi-data/ca-bundle.crt; fi
  if [ "$ENGINE" = container ]; then set -- container "$@" -m 4G; else set -- docker "$@" --restart unless-stopped; fi
  "$@" "$IMAGE" >> "$LOG" 2>&1 || { explain_mount_failure; die "起動できませんでした。くわしい記録：$LOG"; }
  URL=http://localhost:$port/
  for _ in $(seq 60); do
    curl -sf --noproxy '*' -m 2 "${URL}api/health" >/dev/null 2>&1 && break   # 自分の中への確認なので、プロキシを通さない
    sleep 1
  done
  curl -sf --noproxy '*' -m 2 "${URL}api/health" >/dev/null 2>&1 || die "起動しましたが、応答がありません。記録は $ENGINE logs $NAME で見られます。"
  forget_old_image
  say ""
  say "よみおこしが使えるようになりました：$URL"
  open_url "$URL"
}

# ダブルクリックで使うファイルを作り直す（Mac では .command がターミナルで実行される）。
# 中身は配ったものと同じ。ダウンロードしたままだと、開くたびに macOS の警告が出るため。
make_launcher() {  # make_launcher ファイル名 説明 オプション
  rm -f "$1"
  printf '%s\n' '#!/bin/bash' "# $2" "exec /bin/bash \"\$(dirname \"\$0\")/install.sh\" $3" > "$1" && chmod 755 "$1"
}
make_launchers() {
  [ "$(uname -s)" = Darwin ] || return 0
  make_launcher "$LAUNCHER" "ダブルクリックで、よみおこしを起動する（初回は準備から始める）" --start \
    && make_launcher "$STOPPER" "ダブルクリックで、よみおこしを止める（変換した結果は残る）" --stop \
    && make_launcher "$UNINSTALLER" "ダブルクリックで、よみおこしを取り除く（変換した結果を消すかは聞く）" --uninstall \
    || die "起動用のファイルを作れませんでした。"
}

stop() {
  # container 自体が動いていなければ、よみおこしも動いていない
  if [ "$ENGINE" = container ] && ! engine_up; then say "よみおこしは動いていません。"; return; fi
  remove
  say "よみおこしを止めました。変換した結果は残っています。"
}

# よみおこしの組み立て結果（イメージ）の一覧。名前がちょうど yomiokoshi-app のものだけ
our_images() {
  if [ "$ENGINE" = container ]; then container image list 2>/dev/null | awk -v n="$NAME" '$1 == n { print $1 ":" $2 }'
  else docker image ls --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | awk -F: -v n="$NAME" '$1 == n'; fi
}

uninstall() {
  local engines="" e img started="" answer=""
  say "よみおこしを、このパソコンから取り除きます。"
  keep_open
  # 使ったことのあるしくみを、両方とも片づける（YOMIOKOSHI_ENGINE を決めていれば、そちらだけ）
  for e in ${YOMIOKOSHI_ENGINE:-container docker}; do
    case "$e" in
      container)
        command -v container >/dev/null 2>&1 || continue
        if ! engine_up; then
          container system start < /dev/null >/dev/null 2>&1 || { say "  container を起動できなかったので、container の分は飛ばします。"; continue; }
          started=1
        fi ;;
      docker) command -v docker >/dev/null 2>&1 && docker info >/dev/null 2>&1 || continue ;;
      *) die "YOMIOKOSHI_ENGINE は container か docker です。" ;;
    esac
    engines="$engines $e"
  done
  for e in $engines; do
    ENGINE=$e
    remove
    for img in $(our_images); do
      LOG=/dev/null fix_owner "$img"   # このあと保存場所を本人の権限で消せるように
      "$ENGINE" image rm "$img" >/dev/null 2>&1 && say "  消しました：${img}（${ENGINE}）"
    done
    # container が組み立てに使う仮想マシン（buildkit）と、その中のキャッシュ（数 GB）も消す。
    # 中身はキャッシュだけで、次に組み立てるときに自動で作り直される。
    # Docker のキャッシュは、ほかのプロジェクトの分と分けて消せないので残す（README に消し方）
    if [ "$ENGINE" = container ] && container list --all 2>/dev/null | awk '$1 == "buildkit" { f = 1 } END { exit !f }'; then
      container builder delete --force >/dev/null 2>&1 && say "  消しました：組み立て用のキャッシュ（container）"
    fi
  done
  # 片づけのために起動したときは、元どおり止めておく
  [ -z "$started" ] || container system stop >/dev/null 2>&1
  say "よみおこしの本体（組み立てたもの）を消しました。"

  if [ -d "$HOME_DIR" ]; then
    say ""
    say "変換した結果・API キー・設定は、${HOME_DIR} にあります。"
    if [ -t 0 ]; then
      say "これも消しますか？ 消したものは元に戻せません。"
      read -r -p "消すときは yes と入力して return、残すときはそのまま return：" answer
    fi
    if [ "$answer" = yes ]; then
      case "$HOME_DIR" in ""|/|"$HOME"|"$HOME/") die "保存場所の設定がおかしいので、消すのをやめました：${HOME_DIR}" ;; esac
      rm -rf -- "$HOME_DIR" && say "消しました。" || die "消せませんでした：${HOME_DIR}"
    else
      rm -f "$HOME_DIR"/.image-*
      say "残しました。あとで消すときは、${HOME_DIR} をゴミ箱に入れます。"
    fi
  fi
  say ""
  say "最後に、このフォルダ（$(pwd)）をゴミ箱に入れてください。"
  # 残したものは、片づけたしくみに合わせて書く（Docker だけの人に Apple の container の話をしない）
  local kept=""
  case "$engines" in
    *container*docker*|*docker*container*) kept="Apple の container と Docker" ;;
    *container*) kept="Apple の container" ;;
    *docker*) kept="Docker" ;;
  esac
  [ -z "$kept" ] || say "組み立てに使った部品（python・node・ghcr.io/astral-sh/uv のイメージ）と、${kept} 自体は残しています。"
}

usage() { die "使い方：bash install.sh（準備）、--start（起動）、--stop（止める）、--key（API キーを入れ直す）、--uninstall（取り除く）。ポートを変えるときは --port 番号 を付けます。"; }

port_in_use() {
  if command -v nc >/dev/null; then nc -z 127.0.0.1 "$1" >/dev/null 2>&1
  else (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; fi
}

MODE= PORT=
while [ $# -gt 0 ]; do
  case "$1" in
    --start|--stop|--key|--uninstall) [ -z "$MODE" ] || usage; MODE=$1; shift ;;
    --port) [ $# -ge 2 ] || usage; PORT=$2; shift 2 ;;
    --port=*) PORT=${1#--port=}; [ -n "$PORT" ] || usage; shift ;;
    *) usage ;;
  esac
done
case "$HOME_DIR" in /*) ;; *) die "YOMIOKOSHI_HOME は / で始まる場所を指定してください：${HOME_DIR}" ;; esac
# 取り除くときは、保存場所を作り直さない
if [ "$MODE" = --uninstall ]; then [ -z "$PORT" ] || usage; uninstall; may_close; exit 0; fi
(umask 077; mkdir -p "$HOME_DIR") && : > "$LOG" || die "保存場所を作れませんでした：${HOME_DIR}"
IMAGE=$NAME:$(version) || die "よみおこしのファイルを読めませんでした。"
if [ -n "$PORT" ]; then
  [ "$MODE" != --stop ] || usage
  case "$PORT" in *[!0-9]*|0*|??????*) die "ポートは 1024 から 65535 までの数字で指定してください。" ;; esac
  [ "$PORT" -ge 1024 ] && [ "$PORT" -le 65535 ] || die "ポートは 1024 から 65535 までの数字で指定してください。"
  # いまの番号のままなら、使っているのはよみおこし自身かもしれないので調べない
  if [ "$PORT" != "$(get_env YOMIOKOSHI_FRONTEND_PORT)" ]; then
    ! port_in_use "$PORT" || die "ポート ${PORT} はほかのアプリが使っています。別の番号を指定してください。"
    set_env YOMIOKOSHI_FRONTEND_PORT "$PORT"
  fi
fi
choose_engine
# プロキシと組織の証明書に対応するのは Docker だけ
if [ "$ENGINE" = docker ] && [ "$MODE" != --stop ]; then use_proxy; save_ca; fi
[ "$ENGINE" = docker ] || [ -z "${YOMIOKOSHI_CA_CERT:-}" ] || die "YOMIOKOSHI_CA_CERT は Docker で使うときだけ指定できます。"
setup() {
  say "よみおこしの準備を始めます（使うしくみ：${ENGINE}）。"
  warn_nfs
  ask_missing_keys
  start_engine; build; make_launchers; launch
  # ダブルクリックで使うファイルは Mac だけ
  if [ "$(uname -s)" != Darwin ]; then
    say "次からは、このフォルダで次のコマンドを使えます。"
    local with=""
    [ -z "${YOMIOKOSHI_HOME:-}" ] || with="YOMIOKOSHI_HOME=\"$HOME_DIR\" "
    say "  起動する：${with}bash install.sh --start"
    say "  止める：${with}bash install.sh --stop"
    say "  取り除く：${with}bash install.sh --uninstall"
    return
  fi
  say "次からは、このフォルダのファイルをダブルクリックして使えます。"
  say "  起動する：${LAUNCHER}"
  say "  止める：${STOPPER}"
  say "  取り除く：${UNINSTALLER}"
}
case "$MODE" in
  "") setup ;;
  --start)
    start_engine
    if is_built; then say "よみおこしを起動しています。"; keep_open; launch; else setup; fi ;;
  --stop) stop ;;
  --key)
    ask_key anthropic; ask_key openai; ask_key gemini; start_engine
    if is_built; then launch; else setup; fi ;;
esac
may_close
