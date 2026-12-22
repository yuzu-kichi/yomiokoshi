# 画面と API を 1 つのコンテナにまとめたもの（自分のパソコンで使う人向け）。
# 開発のときは compose.yaml（画面と API が別々で、書きかえがすぐ反映される）を使う。

# 通信を検査するネットワーク（企業・学校など）では、install.sh が組織の証明書を「ca」という名前で渡す。
# 渡されたときだけ使い、イメージには残さない。プロキシ（HTTP_PROXY など）は、引数で渡せばそのまま効く。

# 1. 画面を組み立てる
FROM node:22-slim AS frontend
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=secret,id=ca \
    if [ -s /run/secrets/ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/ca; fi; \
    npm ci
COPY frontend/ ./
COPY docs/ /src/docs/
RUN npm run build

# 2. API。組み立てた画面も一緒に配る
FROM python:3.12-slim

# Word / PowerPoint を PDF にするための LibreOffice と、日本語を正しく描画するためのフォント
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer libreoffice-impress fonts-noto-cjk \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH" \
    YOMIOKOSHI_DATA_DIR=/data \
    YOMIOKOSHI_STATIC_DIR=/static

COPY backend/pyproject.toml backend/uv.lock ./
RUN --mount=type=secret,id=ca \
    if [ -s /run/secrets/ca ]; then cat /etc/ssl/certs/ca-certificates.crt /run/secrets/ca > /tmp/ca.crt; export SSL_CERT_FILE=/tmp/ca.crt; fi; \
    uv sync --frozen --no-install-project && rm -f /tmp/ca.crt

# 文字の読み取り（NDLOCR-Lite）のモデル（約 150 MB）を、組み立てのときに入れておく。
# 入れておかないと、起動のたびに初めての OCR でダウンロードし直す（コンテナを作り直すと消えるため）。
# ダウンロードと照合（SHA-256）は NDLOCR-Lite 自身の処理を使い、置き場所はパッケージの model/。
RUN --mount=type=secret,id=ca \
    if [ -s /run/secrets/ca ]; then cat /etc/ssl/certs/ca-certificates.crt /run/secrets/ca > /tmp/ca.crt; export SSL_CERT_FILE=/tmp/ca.crt; fi; \
    XDG_CACHE_HOME=/tmp/ndlocr python -c "import ocr, shutil, model_download as m; from pathlib import Path; d = Path(ocr.__file__).parent / 'model'; d.mkdir(exist_ok=True); [shutil.move(m.get_model_path(f, h, d), d / f) for f, h in m.MODELS.values()]" \
    && chmod a+r /opt/venv/lib/python*/site-packages/model/* \
    && rm -rf /tmp/ndlocr /tmp/ca.crt

COPY backend/ ./
COPY --from=frontend /src/frontend/dist /static
# install.sh は、Linux では使う人のユーザー番号で動かす。元のファイルの権限によらず、root 以外でも読めるようにする
RUN chmod -R a+rX /app /static

EXPOSE 8000
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
