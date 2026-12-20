"""保存している本文を、区切りの行（「3ページ目（全10ページ）」「5枚目（全12枚）」）でページに分ける。

画面でページごとに手で直すときに使う。区切りの行はサーバーが残し、ページの中身だけを差し替える。
番号 0 は最初の区切りの行より前の部分（区切りのない文書では全文）。
本文の組み立て方は pipeline.to_text と同じ（見出しのあとに空行 1 つ、ページの間に空行 2 つ）。
"""

import re

POSITION_LINE = re.compile(r"^(\d+)(?:ページ|枚)目（全\d+(?:ページ|枚)）$", re.MULTILINE)


class PageNotFound(LookupError):
    pass


class BadPageText(ValueError):
    pass


def _spans(text: str) -> dict[int, tuple[int, int]]:
    """ページの番号 → 本文の中の位置（区切りの行の直後から次の区切りの行の直前まで）。"""
    markers = list(POSITION_LINE.finditer(text))
    if not markers:
        return {0: (0, len(text))}
    spans = {0: (0, markers[0].start())}
    for i, m in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        spans.setdefault(int(m.group(1)), (m.end(), end))  # 同じ番号が 2 度あれば最初のもの
    return spans


def page_body(text: str, number: int) -> str:
    if number not in (spans := _spans(text)):
        raise PageNotFound(number)
    start, end = spans[number]
    return text[start:end].strip()


def replace_page(text: str, number: int, body: str) -> str:
    """number のページの中身を body に差し替えた本文を返す。"""
    spans = _spans(text)
    if number not in spans:
        raise PageNotFound(number)
    body = body.replace("\r\n", "\n").replace("\r", "\n").strip()
    if POSITION_LINE.search(body):
        raise BadPageText("「3ページ目（全10ページ）」のような区切りの行は、ページの中には書けません。")
    start, end = spans[number]
    if number == 0:
        if len(spans) == 1:  # 区切りのない文書：全文
            return body + "\n"
        # 最初の区切りの行より前の部分。空にしたら何も残さない
        return (body + "\n\n\n" if body else "") + text[end:]
    piece = "\n\n" + body if body else ""
    piece += "\n" if end == len(text) else "\n\n\n"
    return text[:start] + piece + text[end:]
