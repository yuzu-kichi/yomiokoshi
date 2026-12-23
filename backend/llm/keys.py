"""API キーを画面から入れ直すためのしくみ。

キーは .env（install.sh がコンテナに渡す設定のファイル。場所は YOMIOKOSHI_ENV_FILE）の、
その会社の行だけを書き換えて保存する。ほかの行（ポートやレート）はそのまま残す。
動いているあいだは環境変数も入れ替えるので、再起動しなくてもすぐ使える。
画面には、キーの頭と下 4 桁（例：sk-ant-…AbCd）だけを返し、キーそのものは返さない。

画面から変えられるのは、.env の場所が分かっていて（install.sh で起動したとき）、
この PC の中からしか開けないとき（YOMIOKOSHI_FRONTEND_BIND が 127.0.0.1 などのとき）だけ。
LAN に公開しているときは、ほかの端末から書き換えられないように変えられない。
"""

import os
import re
import threading
from collections.abc import Callable
from pathlib import Path

KEY_VARS = {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY", "gemini": "GEMINI_API_KEY"}
# キーの頭の文字（表示用）。提供元が形を変えることがあるので、これに合わなくても弾かない。
# Google は新しいキーが AQ.、以前のキーが AIza
PREFIXES = {"anthropic": ("sk-ant-",), "openai": ("sk-",), "gemini": ("AQ.", "AIza")}
LOCAL_BINDS = {"", "127.0.0.1", "localhost", "::1", "[::1]"}
# 空白や日本語など、貼り間違いと分かるものと、.env の行を壊す文字だけを弾く
_FORM = re.compile(r"[A-Za-z0-9_.\-+/=:~]{8,1000}")
_lock = threading.Lock()


def env_file() -> Path | None:
    """書き換える .env の場所。分からなければ（開発用の起動など）None"""
    path = os.environ.get("YOMIOKOSHI_ENV_FILE", "").strip()
    return Path(path) if path else None


def editable() -> bool:
    """画面からキーを変えてよいか。.env の場所が分かっていて、この PC の中からしか開けないときだけ"""
    return env_file() is not None and os.environ.get("YOMIOKOSHI_FRONTEND_BIND", "").strip() in LOCAL_BINDS


def hint(provider: str) -> str | None:
    """キーの頭と下 4 桁。入っていなければ None"""
    key = os.environ.get(KEY_VARS[provider], "")
    if not key:
        return None
    prefix = next((p for p in PREFIXES[provider] if key.startswith(p)), "")
    return f"{prefix}…{key[-4:]}"


def check_form(provider: str, key: str) -> str:
    """前後の空白を除いたキーを返す。明らかな貼り間違いなら ValueError（文は画面にそのまま出す）。

    頭の文字は見ない。使えるかどうかは、提供元に問い合わせて決める（save の check）。
    """
    key = key.strip()
    if provider == "openai" and key.startswith("sk-ant-"):
        raise ValueError("これは Anthropic のキーです。OpenAI のキーを入れてください。")
    if not _FORM.fullmatch(key):
        raise ValueError("キーに使えない文字が入っているか、長さがおかしいです。キーをもう一度貼り付けてください。")
    return key


def _write_env(var: str, key: str) -> None:
    """.env の var の行をキーに置き換える（なければ最後に足す）。持ち主だけが読める形で、丸ごと入れ替える"""
    path = env_file()
    if path is None:
        raise ValueError("設定のファイル（.env）の場所が分からないので、保存できません。")
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    kept = [line for line in lines if not line.startswith(f"{var}=")]
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.writelines(f"{line}\n" for line in [*kept, f"{var}={key}"])
    os.replace(tmp, path)


def save(provider: str, key: str, check: Callable[[], str], reset: Callable[[], None]) -> str:
    """キーを入れ、check で確かめる。通らなければ（invalid）元に戻して保存しない。

    返すのは check の答え（ok / invalid / unknown）。unknown（確かめられない）のときは、そのまま保存する。
    reset は、キーを覚えている部品（Anthropic の SDK のクライアント）を作り直させるためのもの。
    """
    key = check_form(provider, key)
    var = KEY_VARS[provider]
    with _lock:
        old = os.environ.get(var)
        os.environ[var] = key
        reset()
        status = check()
        if status not in ("ok", "unknown"):
            if old is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = old
            reset()
            return status
        try:
            _write_env(var, key)
        except (OSError, ValueError):
            # 保存できなければ、使うキーも元に戻す
            if old is None:
                os.environ.pop(var, None)
            else:
                os.environ[var] = old
            reset()
            raise
        return status
