"""대화 고르기, 보관 목록 판정, 동의 문구(도메인). PM 저장소 tools/team-context의 select.js·manifest.js와 같다."""
from __future__ import annotations

import re
from datetime import UTC, datetime

from harness.team_context.jsjson import JSParseError, js_number, parse, to_units

SOURCES = ("claude", "codex")
_NOT_ALNUM = re.compile(r"[^A-Za-z0-9]")
_NOT_SAFE = re.compile(r"[^A-Za-z0-9._-]")


# ---- 대화 고르기 ----

def claude_folder_name(path: str) -> str:
    """Claude Code가 대화 폴더 이름을 만드는 규칙: 영문·숫자 외 문자를 모두 '-'로(UTF-16 단위로) 바꾼다."""
    return _NOT_ALNUM.sub("-", to_units(str(path)))


def normalize_path(path) -> str:
    return re.sub(r"/+\Z", "", str(path if path is not None else "").replace("\\", "/")).lower()


def is_project_claude_folder(folder_name: str, repo_paths) -> bool:
    for p in repo_paths:
        prefix = claude_folder_name(p)
        if folder_name == prefix or folder_name.startswith(prefix + "-"):
            return True
    return False


def is_project_cwd(cwd, repo_paths) -> bool:
    """작업 폴더가 설정한 저장소 경로(또는 그 하위 폴더)인가. Windows 긴 경로 접두사(\\\\?\\)는 떼고 본다."""
    raw = "" if cwd is None else str(cwd)
    c = normalize_path(raw.removeprefix("\\\\?\\"))
    if not c:
        return False
    return any(c == normalize_path(p) or c.startswith(normalize_path(p) + "/") for p in repo_paths)


def parse_codex_meta(first_line: str) -> dict | None:
    """Codex 세션 파일 첫 줄(session_meta)에서 작업 폴더와 세션 번호를 꺼낸다."""
    try:
        o = parse(first_line)
    except JSParseError:
        return None
    if not isinstance(o, dict) or o.get("type") != "session_meta":
        return None
    payload = o.get("payload") if isinstance(o.get("payload"), dict) else {}
    sid = payload.get("id")
    if sid is None:
        sid = payload.get("session_id")
    return {"cwd": payload.get("cwd"), "id": sid}


def claude_cwd(head: str) -> str | None:
    """Claude 대화 기록 앞부분에서 처음 나오는 작업 폴더(cwd)."""
    for line in re.split(r"\r?\n", str(head)):
        try:
            o = parse(line)
        except JSParseError:
            continue
        if isinstance(o, dict) and isinstance(o.get("cwd"), str) and o["cwd"]:
            return o["cwd"]
    return None


def is_idle(mtime_ms: float, now_ms: float, min_idle_minutes: float) -> bool:
    return now_ms - mtime_ms >= min_idle_minutes * 60 * 1000


# ---- 보관 목록 ----

def safe_name(value) -> str:
    return _NOT_SAFE.sub("_", to_units(str(value)))


def manifest_name(host: str) -> str:
    """같은 팀원이 PC 여러 대에서 모아도 목록이 서로 덮어쓰지 않게 PC 이름을 붙인다."""
    return f"manifest-{safe_name(host)}.json"


def classify(entry: dict | None, digest: str) -> str:
    if not entry:
        return "new"
    return "skip" if entry.get("hash") == digest else "updated"


def archive_path(member: str, source: str, session_id) -> str:
    return f"{safe_name(member)}/{source}/{safe_name(js_string(session_id))}.jsonl"


def js_string(value) -> str:
    """JS String(값): 세션 번호가 숫자일 때도 Node판과 같은 글이 되게 한다."""
    if isinstance(value, (bool, int, float)):
        return js_number(value)
    return "null" if value is None else str(value)


def iso_ms(now_ms: int) -> str:
    """JS new Date(ms).toISOString()."""
    dt = datetime.fromtimestamp(now_ms // 1000, tz=UTC)
    return dt.strftime("%Y-%m-%dT%H:%M:%S") + f".{now_ms % 1000:03d}Z"


# ---- Hermes 태스크 상태 요약(중앙 정리가 '사람 필요' 수를 센다) ----

def hermes_snapshot(state: dict, now_ms: int) -> dict:
    """Hermes 태스크 흐름 상태 파일에서 태스크 번호와 단계만 뽑는다(작업 폴더 경로, 요약 글은 넣지 않는다)."""
    tasks = [{"ref": ref, "phase": str(run.get("phase", "")), "startedAt": str(run.get("started_at", ""))}
             for ref, run in sorted((state.get("running") or {}).items())]
    return {"updatedAt": iso_ms(now_ms), "tasks": tasks}


# ---- 동의 ----

def consent_text(member: str, repo_paths, archive_dir: str, min_idle: int, at: str) -> str:
    paths = "\n".join(f"     - {p}" for p in repo_paths)
    return f"""대화 기록 수집을 켜기 전에 아래를 읽는다.

1. 모으는 것
   - 이 PC의 Claude Code 대화(~/.claude/projects)와 Codex 대화(~/.codex/sessions) 가운데,
     작업 폴더가 아래 폴더 안인 대화만 모은다. 다른 프로젝트의 대화는 모으지 않는다.
{paths}
   - 마지막 수정 뒤 {min_idle}분이 지난 대화만 모은다.
   - Hermes 태스크 흐름의 태스크 번호와 단계(시작 중, 사람 필요 등)도 함께 올린다.
2. 가리는 것
   - 클라우드·GitHub·Plane·Discord·OpenAI·Anthropic 키 형식, JWT, Bearer 토큰, 개인 키
   - 비밀값 대입문(password=…, "api_key": "…"), 주소 속 계정 정보, 사설·내부 IP, 이메일, 계정 식별자
   - 형식이 없는 비밀번호(예: 대화에 그냥 적은 문장)는 놓칠 수 있다. 비밀값은 대화에 붙여 넣지 않는다.
3. 올리는 곳과 쓰임
   - 팀 공유 폴더 {archive_dir}/{safe_name(member)}/ 에 올린다. 팀원과 PM이 볼 수 있다.
   - PM PC가 매일 읽어 팀 맥락 문서 변경안(PR)과 하네스 준수 수치를 만든다. 사람이 PR을 읽고 승인한다.
4. 일정과 끄기
   - 매일 {at}에 이 PC의 작업 스케줄러가 한 번 모은다.
   - 끄려면 `python <하네스>/harness/team_context/cli.py disable`. 이미 올린 파일은 지우지 않으므로,
     지우려면 공유 폴더의 내 폴더를 직접 지운다."""
