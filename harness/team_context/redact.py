"""가림 규칙(도메인): 보관함에 올리기 전에 대화 기록의 비밀값, 내부망 주소, 이메일, 계정 번호를 가린다.

PM 저장소 tools/team-context/src/domain/redact.js와 같은 규칙이다. 규칙을 고치면 두 곳을 함께 고치고,
harness/tests/test_team_context.py의 고정 입력 비교 시험(Node판이 만든 기대 결과)을 다시 만든다.
JS 정규식과 같게 동작하도록 ASCII 기준(re.ASCII)으로 맞추고, JS의 \\s는 JS_SPACE로 바꿔 쓰고, 글자 수는 UTF-16 단위로 센다.
"""
from __future__ import annotations

import re

from harness.team_context.jsjson import (
    JS_SPACE_CHARS,
    JSParseError,
    from_units,
    js_blank,
    js_length,
    parse,
    stringify,
    to_units,
)

A, AI = re.ASCII, re.ASCII | re.IGNORECASE
S = f"[{JS_SPACE_CHARS}]"
NOT_LINE_END = "[^\n\r  ]"

SECRET_RULES = [
    re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", A),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}\b|\bgithub_pat_[A-Za-z0-9_]{40,}\b", A),
    re.compile(r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:[A-Z]+ )?PRIVATE KEY-----|\Z)", A),
    re.compile(r"discord(?:app)?\.com/api/webhooks/\d+/[\w-]+", AI),
    re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}\b", A),
    re.compile(r"\bsk-(?:ant-)?[A-Za-z0-9_-]{20,}\b", A),
    re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b", A),
    re.compile(r"\bplane_api_[A-Za-z0-9]{20,}\b", A),
    # 여기부터 대화 기록용 추가 규칙
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b", A),  # JWT
    re.compile(rf"\b(?:Bearer|Basic){S}+[A-Za-z0-9._~+/=-]{{16,}}", AI),
]

KEY_WORDS = "secret|password|passwd|pwd|token|api[_-]?key|access[_-]?key|private[_-]?key|webhook"
# 따옴표로 묶인 값은 공백이 있어도 통째로 가린다. 예: password: "my pass phrase"
QUOTED_ASSIGN_RE = re.compile(rf"(\b[\w.-]*(?:{KEY_WORDS})[\w.-]*[\"']?{S}*[:=]{S}*)([\"'])([^\"'\n]{{6,}}?)\2", AI)
# 대입문: 따옴표가 없는 값. 예: API_KEY=abcd...
ASSIGN_RE = re.compile(rf"(\b[\w.-]*(?:{KEY_WORDS})[\w.-]*[\"']?{S}*[:=]{S}*[\"']?)([^\"'{JS_SPACE_CHARS},;}}]{{8,}})", AI)
PLACEHOLDER_RE = re.compile(
    rf"(?:<[^>]+>|\$\{{?[A-Za-z_][A-Za-z0-9_]*\}}?|x{{6,}}|\*{{3,}}|changeme{NOT_LINE_END}*|example{NOT_LINE_END}*"
    rf"|dummy{NOT_LINE_END}*|your[_-]{NOT_LINE_END}*)\Z", AI)

# 사설·내부 IP 대역(RFC 1918, CGNAT, 링크 로컬). 127.0.0.1은 남긴다.
PRIVATE_IP_RE = re.compile(
    r"\b(?:10(?:\.\d{1,3}){3}|192\.168(?:\.\d{1,3}){2}|172\.(?:1[6-9]|2\d|3[01])(?:\.\d{1,3}){2}"
    r"|100\.(?:6[4-9]|[7-9]\d|1[01]\d|12[0-7])(?:\.\d{1,3}){2}|169\.254(?:\.\d{1,3}){2})\b", A)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b", A)
URL_USERINFO_RE = re.compile(rf"(\b[a-z][a-z0-9+.-]*://)[^{JS_SPACE_CHARS}/@:\"]+(?::[^{JS_SPACE_CHARS}/@\"]*)?@", AI)

# 값 전체를 가릴 키(대화 기록의 계정 식별자 등)
SENSITIVE_KEY_RE = re.compile(
    r"(?:creator_user_id|creator_account_id|account_id|user_id|userId|accountUuid|organizationUuid|email)\Z", AI)
# 이름이 비밀값을 뜻하는 키의 문자열 값도 통째로 가린다. 예: "access_token": "..."
SECRET_KEY_RE = re.compile(
    r"(?:secret|password|passwd|^token\Z|_token\Z|api[_-]?key|access[_-]?key|private[_-]?key|authorization|cookie)", AI)
_NAME = re.compile(r"[\w.-]+", A)


def _keep_assigned(key: str, val: str) -> bool:
    """대입문 값 가운데 비밀이 아닌 것: 자리표시, 토큰 개수 키(inputTokens 등)의 숫자 값."""
    m = _NAME.search(key)
    name = m.group(0) if m else ""
    return bool(PLACEHOLDER_RE.match(val)) or (name.lower().endswith("tokens") and bool(re.fullmatch(r"[0-9]+", val)))


def redact_string(text) -> str:
    s = to_units("" if text is None else str(text))
    s = URL_USERINFO_RE.sub(r"\1***@", s)
    for rule in SECRET_RULES:
        s = rule.sub("***", s)

    def quoted(m):
        key, q, val = m.group(1), m.group(2), m.group(3)
        return m.group(0) if _keep_assigned(key, val) else f"{key}{q}***{q}"

    def assigned(m):
        key, val = m.group(1), m.group(2)
        return m.group(0) if val == "***" or _keep_assigned(key, val) else f"{key}***"

    s = QUOTED_ASSIGN_RE.sub(quoted, s)
    s = ASSIGN_RE.sub(assigned, s)
    s = PRIVATE_IP_RE.sub("<내부IP>", s)
    s = EMAIL_RE.sub("<이메일>", s)
    return from_units(s)


def redact_value(value, key: str = ""):
    if isinstance(value, str):
        if SENSITIVE_KEY_RE.match(key) or (SECRET_KEY_RE.search(key) and js_length(value) >= 8):
            return "***"
        return redact_string(value)
    if isinstance(value, (int, float)) and not isinstance(value, bool) and SENSITIVE_KEY_RE.match(key):
        return "***"  # 숫자로 적힌 계정 식별자(예: "user_id": 12345)
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    if isinstance(value, dict):
        return {k: redact_value(v, k) for k, v in value.items()}
    return value


def redact_jsonl(text: str) -> str:
    """JSONL 대화 기록 전체를 가린다. 줄마다 JSON으로 읽어 가린 뒤 다시 쓴다. JSON이 아닌 줄은 문자열로 가린다."""
    out = []
    for line in re.split(r"\r?\n", str(text)):
        if js_blank(line):
            out.append(line)
            continue
        try:
            out.append(stringify(redact_value(parse(line))))
        except JSParseError:
            out.append(redact_string(line))
    return "\n".join(out)
