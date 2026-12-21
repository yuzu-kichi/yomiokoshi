"""保存している本文を、区切りの行（「3ページ目（全10ページ）」「5枚目（全12枚）」）でページに分ける。
翻訳の版の区切りの行（「Page 3 of 10」など）も同じように扱う。

画面でページごとに手で直すときに使う。区切りの行はサーバーが残し、ページの中身だけを差し替える。
番号 0 は最初の区切りの行より前の部分（区切りのない文書では全文）。
本文の組み立て方は pipeline.to_text と同じ（見出しのあとに空行 1 つ、ページの間に空行 2 つ）。
"""

import re

# 区切りの行の形。原文（日本語）と、翻訳の言語ごとの形（translate.position_line で作るもの）
_POSITION_FORMS = [
    r"(?P<ja>\d+)(?:ページ|枚)目（全\d+(?:ページ|枚)）",  # 原文
    r"(?P<easy>\d+)(?:ページ|枚)目（全部で\d+(?:ページ|枚)）",  # やさしい日本語
    r"(?:Page|Slide) (?P<en>\d+) of \d+",  # 英語
    r"第(?P<zh>\d+)(?:页|张幻灯片)（共\d+(?:页|张)）",  # 中国語（簡体字）
]
# 利用者が名前で指定した言語（translate.custom_language）の区切りの行の形（{n}・{total} を含む）。register_form で足す
_templates: list[str] = []
_pattern = re.compile("^(?:" + "|".join(_POSITION_FORMS) + ")$", re.MULTILINE)


def template_regex(template: str, group: str) -> str:
    """「หน้า {n} จาก {total}」のような形を正規表現にする。番号は group の名前で取り出す。"""
    out = []
    for piece in re.split(r"(\{n\}|\{total\})", template):
        if piece == "{n}":
            out.append(f"(?P<{group}>\\d+)")
        elif piece == "{total}":
            out.append(r"\d+")
        else:
            out.append(re.escape(piece))
    return "".join(out)


def register_form(*templates: str) -> None:
    """区切りの行の形を足す（同じ形は 1 度だけ）。"""
    global _pattern
    _templates.extend(t for t in dict.fromkeys(templates) if t not in _templates)
    extra = [template_regex(t, f"x{i}") for i, t in enumerate(_templates)]
    _pattern = re.compile("^(?:" + "|".join(_POSITION_FORMS + extra) + ")$", re.MULTILINE)


def position_line() -> re.Pattern:
    """区切りの行（どの言語の形でも）に合う正規表現。"""
    return _pattern


def position_number(m: re.Match) -> int:
    """区切りの行の一致から、何ページ目・何枚目かを取り出す。"""
    return int(next(v for v in m.groupdict().values() if v is not None))


class PageNotFound(LookupError):
    pass


class BadPageText(ValueError):
    pass


def _spans(text: str) -> dict[int, tuple[int, int]]:
    """ページの番号 → 本文の中の位置（区切りの行の直後から次の区切りの行の直前まで）。"""
    markers = list(position_line().finditer(text))
    if not markers:
        return {0: (0, len(text))}
    spans = {0: (0, markers[0].start())}
    for i, m in enumerate(markers):
        end = markers[i + 1].start() if i + 1 < len(markers) else len(text)
        spans.setdefault(position_number(m), (m.end(), end))  # 同じ番号が 2 度あれば最初のもの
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
    if position_line().search(body):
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
