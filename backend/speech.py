"""読み上げテキストを声にして、1 本の音声ファイル（MP3）にする。

もとにするのは版の本文（原文でも翻訳でも）。区切りの行（「3ページ目（全10ページ）」）ごとに分け、
長いページは空行のところで分けて、区切りごとに LLM（音声のモデル）に読ませる。区切りの行も一緒に読ませるので、
聞きながら今どのページかが分かる。区切りごとの音声は MP3 にして残し、最後に、間に短い無音をはさんでつなぐ。
"""

import lameenc

import llm
import translate
from estimate import count_chars
from llm import USD_JPY

STAGE_SPEECH = "音声ファイルの作成"
STAGE_SAVE = "保存"

# 1 回に読ませる長さの上限（文字）。1 回で作れる音声は約 10 分（出力 16,384 トークン）なので、余裕をみて 6 分ほどにする
CHUNK_CHARS = 2000
# MP3 の質（キロビット毎秒）。声だけなので低めでよい（1 時間で約 21 MB）
BITRATE = 48
# 区切りと区切りの間にはさむ無音（秒）
GAP_SECONDS = 0.6

# ---- 料金の見込み
# 1 分で読む字数（空白と改行を除く）。日本語は Gemini 3.8 Flash TTS で測った値、ほかの言語は目安
CHARS_PER_MINUTE = {"ja": 340, "ja-easy": 300, "en": 700, "zh-Hans": 250, "zh-Hant": 250, "ko": 300}
DEFAULT_CHARS_PER_MINUTE = 300
# 音声 1 秒あたりの出力トークン数（Gemini の音声は 1 秒 25 トークン）
AUDIO_TOKENS_PER_SECOND = 25
INPUT_PER_CHAR = 0.5
LOW_FACTOR = 0.8
HIGH_FACTOR = 1.3


def split(text: str) -> list[str]:
    """本文を、読ませる区切りに分ける。区切りの行は、そのページの最初の区切りの頭に付ける。"""
    markers = translate.positions(text)
    pieces: list[tuple[str, str]] = [("", text[: markers[0].start] if markers else text)]
    for i, m in enumerate(markers):
        end = markers[i + 1].start if i + 1 < len(markers) else len(text)
        pieces.append((text[m.start : m.end], text[m.end : end]))
    chunks: list[str] = []
    for label, body in pieces:
        parts = translate.split_chunks(body, CHUNK_CHARS)
        if label:
            parts = [f"{label}\n\n{parts[0]}" if parts else label, *parts[1:]]
        chunks.extend(p for p in parts if p.strip())
    return chunks


def chars_per_minute(lang: str) -> int:
    return CHARS_PER_MINUTE.get(lang, DEFAULT_CHARS_PER_MINUTE)


def estimate(text: str, lang: str, model: llm.Model) -> dict:
    """音声の長さと料金の見込み（LLM は呼ばない）。lang は本文の言語（ja・en・ja-easy など）。"""
    chars = count_chars(text)
    seconds = chars / chars_per_minute(lang) * 60
    usd = (chars * INPUT_PER_CHAR * model.price.input + seconds * AUDIO_TOKENS_PER_SECOND * model.price.output) / 1_000_000
    low, high = usd * LOW_FACTOR, usd * HIGH_FACTOR
    return {
        "chars": chars,
        "seconds": round(seconds),
        "requests": len(split(text)),
        "model": model.id,
        "usd_low": round(low, 4),
        "usd_high": round(high, 4),
        "jpy_low": round(low * USD_JPY, 1),
        "jpy_high": round(high * USD_JPY, 1),
        "usd_jpy_rate": USD_JPY,
    }


def encoder(rate: int) -> lameenc.Encoder:
    enc = lameenc.Encoder()
    enc.set_bit_rate(BITRATE)
    enc.set_in_sample_rate(rate)
    enc.set_channels(1)
    enc.set_quality(2)
    return enc


def to_mp3(pcm: bytes, rate: int) -> bytes:
    """PCM（16 ビット・モノラル）を MP3 にする。"""
    enc = encoder(rate)
    return bytes(enc.encode(pcm)) + bytes(enc.flush())


def silence(rate: int, seconds: float = GAP_SECONDS) -> bytes:
    return to_mp3(b"\0\0" * int(rate * seconds), rate)
