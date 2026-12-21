"""Node(JavaScript)의 JSON.parse·JSON.stringify·문자열 길이와 같은 결과를 내는 도구(도메인, 표준 라이브러리만).

보관함의 파일과 해시가 Node판 collect와 바이트까지 같아야 하므로 아래 차이를 맞춘다.
  1. 숫자: JS는 모든 숫자가 double이다. 1.0 → 1, 1e21 이상은 지수, 2^53을 넘는 정수는 반올림된다.
  2. 객체 키 순서: JS는 배열 번호처럼 생긴 키("0", "12")를 숫자 순서로 앞에 둔다.
  3. 문자열: JS는 UTF-16 단위로 센다. 짝이 없는 서로게이트는 \\udxxx로 쓴다.
  4. NaN, Infinity 글자는 JSON이 아니다(JS는 읽기 실패).
"""
from __future__ import annotations

import json
import math
import re
from decimal import Decimal

_ASTRAL = re.compile("[\U00010000-\U0010ffff]")
_SURROGATE = re.compile("[\ud800-\udfff]")
_INDEX_KEY = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\f": "\\f", "\n": "\\n", "\r": "\\r", "\t": "\\t"}
_NEEDS_ESCAPE = re.compile('["\\\\\x00-\x1f\ud800-\udfff]')

# JS의 \s와 String.prototype.trim이 공백으로 보는 글자
JS_SPACE_CHARS = "\t\n\v\f\r    -     　﻿"
_ONLY_SPACE = re.compile(f"[{JS_SPACE_CHARS}]*\\Z")


class JSParseError(ValueError):
    pass


# ---- UTF-16 단위 ----

def to_units(s: str) -> str:
    """BMP 밖 글자를 서로게이트 두 글자로 나눈다. JS 정규식(u 플래그 없음)처럼 UTF-16 단위로 다루기 위해 쓴다."""
    if not _ASTRAL.search(s):
        return s
    out = []
    for ch in s:
        c = ord(ch)
        if c > 0xFFFF:
            c -= 0x10000
            out.append(chr(0xD800 + (c >> 10)) + chr(0xDC00 + (c & 0x3FF)))
        else:
            out.append(ch)
    return "".join(out)


def from_units(s: str) -> str:
    """to_units를 되돌린다. 짝이 맞는 서로게이트만 합치고 짝 없는 것은 그대로 둔다."""
    if not _SURROGATE.search(s):
        return s
    return s.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "surrogatepass")


def js_length(s: str) -> int:
    return len(s) + len(_ASTRAL.findall(s))


def js_blank(s: str) -> bool:
    """JS에서 s.trim()이 빈 문자열인가."""
    return bool(_ONLY_SPACE.match(s))


# ---- 숫자 ----

def _parse_int(text: str):
    n = int(text)
    return float(n) if abs(n) > 2 ** 53 else n


def _reject_constant(name: str):
    raise JSParseError(f"JSON이 아닌 값: {name}")


def js_number(x) -> str:
    if isinstance(x, bool):
        return "true" if x else "false"
    if isinstance(x, int):
        return str(x)
    if not math.isfinite(x):
        return "null"
    if x == 0:
        return "0"
    sign = "-" if x < 0 else ""
    digits_t, exp = Decimal(repr(abs(x))).as_tuple()[1:]
    digits = list(digits_t)
    while len(digits) > 1 and digits[-1] == 0:
        digits.pop()
        exp += 1
    s = "".join(map(str, digits))
    k = len(s)
    n = exp + k  # 값 = 0.s × 10^n
    if k <= n <= 21:
        body = s + "0" * (n - k)
    elif 0 < n <= 21:
        body = s[:n] + "." + s[n:]
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + s
    else:
        e = n - 1
        mant = s if k == 1 else s[0] + "." + s[1:]
        body = f"{mant}e{'+' if e >= 0 else '-'}{abs(e)}"
    return sign + body


# ---- 읽기·쓰기 ----

def parse(text: str):
    """JS JSON.parse와 같은 값을 돌려준다. JSON이 아니면 JSParseError."""
    try:
        return json.loads(text, parse_int=_parse_int, parse_constant=_reject_constant)
    except (ValueError, RecursionError) as err:
        raise JSParseError(str(err)) from err


def _quote(s: str) -> str:
    def esc(m):
        ch = m.group(0)
        return _ESCAPES.get(ch) or f"\\u{ord(ch):04x}"
    return '"' + _NEEDS_ESCAPE.sub(esc, s) + '"'


def _ordered_keys(obj: dict) -> list:
    index = sorted((k for k in obj if _INDEX_KEY.match(k) and int(k) < 2 ** 32 - 1), key=int)
    taken = set(index)
    return index + [k for k in obj if k not in taken]


def stringify(value, indent: int = 0, _level: int = 0) -> str:
    """JS JSON.stringify(value) 또는 JSON.stringify(value, null, indent)와 같은 글."""
    if value is None:
        return "null"
    if isinstance(value, str):
        return _quote(value)
    if isinstance(value, (bool, int, float)):
        return js_number(value)
    pad = "\n" + " " * (indent * (_level + 1)) if indent else ""
    end = "\n" + " " * (indent * _level) if indent else ""
    if isinstance(value, list):
        if not value:
            return "[]"
        items = [stringify(v, indent, _level + 1) for v in value]
        return "[" + pad + ("," + pad).join(items) + end + "]"
    if isinstance(value, dict):
        keys = _ordered_keys(value)
        if not keys:
            return "{}"
        sep = ": " if indent else ":"
        items = [_quote(str(k)) + sep + stringify(value[k], indent, _level + 1) for k in keys]
        return "{" + pad + ("," + pad).join(items) + end + "}"
    raise TypeError(f"JSON으로 쓸 수 없는 값: {type(value).__name__}")
