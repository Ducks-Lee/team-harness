"""대화 고르기, 보관 목록 판정, 동의 문구(도메인). PM 저장소 tools/team-context의 select.js·manifest.js와 같다."""
from __future__ import annotations

import difflib
import json
import re
from datetime import UTC, datetime

from harness.team_context.jsjson import JSParseError, js_number, parse, to_units

SOURCES = ("claude", "codex")
SCOPE_TEAM_REPO_V1 = "team-repo"  # 같은 팀 저장소의 작업 트리·사본까지 모으는 범위(예전 문구로 동의한 PC)
SCOPE_TEAM_REPO = "team-repo-2"  # 위에 더해 추가 구독 계정 폴더와 Hermes와 나눈 대화까지. 지금 켜는 명령이 남기는 값
WIDE_SCOPES = (SCOPE_TEAM_REPO_V1, SCOPE_TEAM_REPO)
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


def normalize_repo_url(url) -> str:
    """같은 저장소를 가리키는 원격 주소를 한 모양으로: https·ssh 형식, 끝의 .git, 로그인 정보, 대소문자를 맞춘다."""
    u = str(url or "").strip().lower()
    u = re.sub(r"^[a-z+]+://", "", u)
    u = re.sub(r"^[^@/]+@", "", u)  # 로그인 정보(git@, 사용자:토큰@)
    u = re.sub(r"^([^/:]+):(?!\d+/)", r"\1/", u)  # ssh 짧은 형식 host:owner/repo
    return re.sub(r"(\.git)?/*$", "", u)


def is_team_repo_url(url, repo_urls) -> bool:
    """대화를 연 폴더의 원격 주소가 팀 저장소 주소인가. 작업 트리나 다른 위치에 받은 사본도 같은 주소를 쓴다."""
    u = normalize_repo_url(url)
    return bool(u) and u in {normalize_repo_url(x) for x in repo_urls if x}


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
    git = payload.get("git") if isinstance(payload.get("git"), dict) else {}
    return {"cwd": payload.get("cwd"), "id": sid, "repo_url": git.get("repository_url")}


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


# ---- 추가 계정 폴더, Hermes 대화 ----

HERMES_HUMAN_SOURCES = ("discord",)  # 사람이 Discord에서 Hermes와 나눈 세션. 예약 작업(cron)·한 번 실행(oneshot)은 뺀다
HERMES_TOOL_TEXT = 4000  # 도구 결과(파일 내용 등)는 앞부분만 남긴다


def account_tag(folder_name: str) -> str:
    """추가 계정 폴더 이름(.codex-2)을 보관 이름 앞붙이(codex-2)로."""
    return safe_name(str(folder_name).lstrip("."))


def tagged_id(tag: str, session_id):
    """추가 계정 대화는 세션 번호 앞에 계정 이름을 붙인다. 기본 계정은 그대로 둔다(예전 보관 경로와 같게)."""
    return f"{tag}_{js_string(session_id)}" if tag else session_id


def _unpack(value):
    """JSON 글이면 풀어 객체로 둔다. 보관할 때 키 이름 규칙(cookie, user_id 등)으로도 가려지게 하기 위해서다."""
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _clip_tool(value):
    """도구 결과는 글 칸만 앞부분으로 줄이고, 종료 코드 같은 칸은 그대로 둔다."""
    if isinstance(value, str):
        return value if len(value) <= HERMES_TOOL_TEXT else value[:HERMES_TOOL_TEXT] + "…"
    if isinstance(value, dict):
        return {k: _clip_tool(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_clip_tool(v) for v in value[:50]]
    return value


def hermes_jsonl(messages) -> str:
    """Hermes 대화 메시지(state.db messages 줄)를 한 줄에 하나씩 쓴 글로. 도구 결과는 글 칸마다 앞부분만 남긴다."""
    lines = []
    for m in messages:
        content = _unpack(m.get("content"))
        if m.get("role") == "tool":
            content = _clip_tool(content)
        row = {"type": "hermes", "role": m.get("role"), "content": content, "tool_name": m.get("tool_name"),
               "tool_calls": _unpack(m.get("tool_calls")), "timestamp": m.get("timestamp")}
        lines.append(json.dumps({k: v for k, v in row.items() if v is not None}, ensure_ascii=False))
    return "\n".join(lines)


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



HERMES_ACTORS = ("curator", "agent")  # 사람이 직접 고친 것(user)은 올리지 않는다


def _files(rows) -> dict[str, str]:
    """수정 기록의 before/after 목록 → 경로별 sha256. 모양이 틀린 항목은 건너뛴다."""
    rows = rows if isinstance(rows, list) else []
    return {str(f["path"]): str(f.get("sha256") or "") for f in rows if isinstance(f, dict) and f.get("path")}


def _lines(text: str) -> list[str]:
    """비교용 줄 목록. 줄 끝(CR)은 빼고, 줄바꿈 없이 끝나는 마지막 줄은 diff 표기대로 알린다."""
    lines = text.replace("\r", "").splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    return lines


def _file_change(label: str, old: str | None, new: str | None) -> str:
    if old is None or new is None:  # 원본을 못 찾음
        return ""
    return "".join(difflib.unified_diff(_lines(old), _lines(new), f"수정 전/{label}", f"수정 후/{label}"))


def skill_changes(entries: list[dict], read_blob, now_ms: int) -> dict:
    """Hermes가 스스로 고친 스킬 기록(수정 기록 한 줄씩)과 수정 전후 원본으로 전후 차이를 만든다.

    read_blob(sha256) -> 원본 글 또는 None. kind: 수정·추가·삭제. 원본을 못 찾으면 diff는 빈 글이다.
    모양이 틀린 기록과 사람이 직접 고친 기록은 건너뛴다.
    """
    out = []
    for e in entries:
        if not isinstance(e, dict) or e.get("actor") not in HERMES_ACTORS:
            continue
        before, after = _files(e.get("before")), _files(e.get("after"))
        for path in sorted(set(before) | set(after)):
            kind = "추가" if path not in before else "삭제" if path not in after else "수정"
            name = re.split(r"[\\/]", path)[-1]
            label = f"{e.get('skill', '')}/{name}"
            old = read_blob(before[path]) if path in before else ""
            new = read_blob(after[path]) if path in after else ""
            out.append({"id": str(e.get("id", "")), "at": str(e.get("ts", "")), "actor": str(e.get("actor")),
                        "action": str(e.get("action", "")), "skill": str(e.get("skill", "")), "file": name,
                        "kind": kind, "diff": _file_change(label, old, new)})
    return {"updatedAt": iso_ms(now_ms), "changes": out}

# ---- 동의 ----

def consent_text(member: str, repo_paths, archive_dir: str, min_idle: int, at: str) -> str:
    paths = "\n".join(f"     - {p}" for p in repo_paths)
    return f"""대화 기록 수집을 켜기 전에 아래를 읽는다.

1. 모으는 것
   - 이 PC의 Claude Code 대화(~/.claude/projects)와 Codex 대화(~/.codex/sessions), 그리고 한도 때 이어 쓰는
     추가 구독 계정 폴더(~/.claude-2/projects, ~/.codex-2/sessions처럼 이름 뒤에 '-'를 붙인 폴더)의 대화 가운데,
     작업 폴더가 아래 폴더 안인 대화와, 작업 폴더의 원격 저장소 주소가 아래 폴더의 주소와 같은 대화
     (같은 팀 저장소의 작업 트리, 다른 위치에 받은 사본)만 모은다. 다른 프로젝트의 대화는 모으지 않는다.
{paths}
   - 이 PC의 Hermes(Discord 봇)와 Discord에서 나눈 대화도 모은다. 예약 작업이 혼자 돌린 대화는 모으지 않는다.
     도구 결과(읽은 파일 내용 등)는 앞부분만 남긴다.
   - 마지막 수정 뒤 {min_idle}분이 지난 대화만 모은다.
   - Hermes 태스크 흐름의 태스크 번호와 단계(시작 중, 사람 필요 등)도 함께 올린다.
   - Hermes가 스스로 고친 스킬 파일의 수정 전후 차이도 함께 올린다.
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
