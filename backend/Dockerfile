FROM python:3.12-slim

# Word / PowerPoint を PDF にするための LibreOffice と、日本語を正しく描画するためのフォント
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        libreoffice-writer libreoffice-impress fonts-noto-cjk curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# 手元で部品を足すときに使う（ふだんは空）
ARG EXTRA_SETUP=""
RUN [ -z "$EXTRA_SETUP" ] || sh -c "$EXTRA_SETUP"

COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

# 文字の読み取り（NDLOCR-Lite）のモデル（約 150 MB）を、組み立てのときに入れておく。
# 入れておかないと、起動のたびに初めての OCR でダウンロードし直す（コンテナを作り直すと消えるため）。
# ダウンロードと照合（SHA-256）は NDLOCR-Lite 自身の処理を使い、置き場所はパッケージの model/。
RUN XDG_CACHE_HOME=/tmp/ndlocr python -c "import ocr, shutil, model_download as m; from pathlib import Path; d = Path(ocr.__file__).parent / 'model'; d.mkdir(exist_ok=True); [shutil.move(m.get_model_path(f, h, d), d / f) for f, h in m.MODELS.values()]" \
    && rm -rf /tmp/ndlocr

COPY . .

EXPOSE 8000
CMD ["uvicorn", "api:app", "--host", "0.0.0.0", "--port", "8000"]
