"""판단: 외부 호출 없이 값만 받아 결정한다. 시험은 이 파일을 중심으로 한다."""
from __future__ import annotations

import html
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

PRIORITY_ORDER = {"urgent": 0, "high": 1, "medium": 2, "low": 3, "none": 4}
SECTIONS = ("목표", "완료 기준", "확인 방법", "고칠 폴더", "손댈 범위", "변경 종류", "검토자", "선행 태스크")
SCOPE_SECTIONS = ("고칠 폴더", "손댈 범위")  # 손댈 범위는 예전 틀의 이름
TARGETS = ("cluster", "storage_vm", "training_ec2")
TARGET_NAMES = {"cluster": "클러스터", "storage_vm": "저장소 가상 머신", "training_ec2": "학습용 EC2"}
MAX_PARALLEL = 3
CODER_NAMES = {"claude": "Claude Code", "codex": "Codex"}
# 구독 사용량 한도 안내(설치된 claude.exe, codex.exe에 들어 있는 문구). 종료 코드가 0이 아닐 때만 본다.
_USAGE_LIMIT = re.compile(r"(hit|reached) your (usage |session |weekly )?limit|usage[ _]limit[ _]reached", re.IGNORECASE)
MAX_CANDIDATES = 4  # Discord 선택 버튼이 4개까지라 후보도 4개까지 보인다
MAX_RESERVATION_HOURS = 8
HEARTBEAT_STALE_MINUTES = 15
SHARED_PREFIXES = ("[예약]", "[생존 신호]")  # Plane 공용 기록 항목 이름의 머리


# ---- 값 ----

@dataclass(frozen=True)
class Task:
    id: str
    ref: str  # 예: MLO01T5R-289
    name: str
    priority: str = "none"
    target_date: str | None = None
    sequence_id: int = 0
    state_id: str = ""
    assignees: tuple[str, ...] = ()
    labels: tuple[str, ...] = ()
    description_html: str = ""


@dataclass(frozen=True)
class Running:
    ref: str
    scope: tuple[str, ...]
    phase: str = "coding"


# 동시 처리 상한에 세는 단계. PR 병합 대기와 사람 필요는 PC 칸은 비우되, 폴더는 병합·정리 전까지 계속 차지한다.
ACTIVE_PHASES = ("starting", "coding", "review")
BUSY_PHASES = ("starting", "coding")  # 하네스를 받지 않는 단계: 한 단계 안에서 규칙이 바뀌지 않게 한다


@dataclass(frozen=True)
class Command:
    kind: str  # start, auto_on, auto_off, approve, changes, unknown
    refs: tuple[str, ...] = ()
    hours: int | None = None
    window: tuple[int, int] | None = None
    note: str = ""


@dataclass(frozen=True)
class Reservation:
    id: str
    who: str
    task: str
    target: str
    purpose: str
    until: datetime


@dataclass
class Sections:
    items: dict[str, list[str]] = field(default_factory=dict)

    def get(self, name: str) -> list[str]:
        return self.items.get(name, [])


# ---- 태스크 설명 읽기 ----

_BLOCK_END = re.compile(r"</(p|li|h[1-6]|div|pre|tr)>|<br\s*/?>", re.IGNORECASE)
_TAG = re.compile(r"<[^>]+>")
_ITEM_MARK = re.compile(r"^\s*(?:\d+[.)]|[-*•])\s*")
# 팀 태스크는 완료 기준 목록 밑에 "SP 0.75(6시간)" 같은 작업량 줄을 둔다. 어느 절의 항목도 아니다.
_STORY_POINT = re.compile(r"^SP\s*\d+(?:\.\d+)?\s*(?:\([^)]*\))?$")  # 줄 전체가 작업량 표기일 때만


def html_to_lines(text: str) -> list[str]:
    plain = _TAG.sub("", _BLOCK_END.sub("\n", text or ""))
    return [html.unescape(line).strip() for line in plain.splitlines() if html.unescape(line).strip()]


def parse_sections(description_html: str) -> Sections:
    """태스크 틀의 절(## 목표, 완료 기준 …)마다 항목 줄을 모은다. 굵은 글씨 제목도 절 제목으로 본다."""
    found: dict[str, list[str]] = {}
    current = None
    for line in html_to_lines(description_html):
        title = line.lstrip("#").strip().strip("*").strip().rstrip(":").strip()
        if title in SECTIONS:
            current = title
            found.setdefault(current, [])
            continue
        if current:
            item = _ITEM_MARK.sub("", line).strip()
            if item and not item.startswith("<!--") and not _STORY_POINT.match(item):
                found[current].append(item)
    return Sections(found)


def scope_of(sections: Sections) -> tuple[str, ...]:
    """태스크에 적힌 고칠 폴더. 칸이 없거나 비면 빈 값이다."""
    paths = []
    for line in [x for name in SCOPE_SECTIONS for x in sections.get(name)]:
        path = line.strip("` ").split()[0] if line.strip("` ") else ""
        if path:
            paths.append(path.replace("\\", "/").strip("/"))
    return tuple(dict.fromkeys(p for p in paths if p and p not in ("없음", "-")))


def effective_scope(sections: Sections, role_folders: tuple[str, ...]) -> tuple[str, ...]:
    """고칠 범위: 태스크에 적힌 고칠 폴더, 없으면 담당자 역할의 폴더."""
    return scope_of(sections) or tuple(role_folders)


def quality_change(sections: Sections) -> bool:
    return any("품질 변경" in line for line in sections.get("변경 종류"))


_REF_IN_TEXT = re.compile(r"\b[A-Za-z][A-Za-z0-9]*-\d+\b")


def listed_prereqs(sections: Sections) -> tuple[str, ...]:
    """설명란 '선행 태스크' 칸에 적힌 태스크 번호."""
    found = [m.group(0).upper() for line in sections.get("선행 태스크") for m in _REF_IN_TEXT.finditer(line)]
    return tuple(dict.fromkeys(found))


def template_problems(sections: Sections) -> list[str]:
    """시작 전에 멈춰야 하는 틀 문제. 비면 시작할 수 있다."""
    problems = []
    criteria = sections.get("완료 기준")
    checks = sections.get("확인 방법")
    if not criteria:
        problems.append("완료 기준이 비었습니다")
    elif checks:
        if len(checks) != len(criteria):
            problems.append(f"완료 기준 {len(criteria)}개와 확인 방법 {len(checks)}개의 수가 다릅니다")
    elif not all("확인:" in c or "확인 :" in c for c in criteria):
        problems.append("확인 방법이 비었습니다")
    return problems


# ---- 후보 ----

def parse_time(value: str) -> datetime:
    return datetime.fromisoformat(value)


def current_cycle(cycles: list[dict], now: datetime) -> dict | None:
    """지금이 기간 안에 드는 스프린트. 서버의 '현재' 필터를 믿지 않고 날짜로 고른다."""
    for cycle in cycles:
        start, end = cycle.get("start_date"), cycle.get("end_date")
        if start and end and parse_time(start) <= now <= parse_time(end):
            return cycle
    return None


def sort_key(task: Task) -> tuple:
    return (PRIORITY_ORDER.get(task.priority or "none", 4), task.target_date or "9999-12-31", task.sequence_id)


def prereq_reasons(task: Task, open_blockers: list[str], linked_refs: set[str]) -> list[str]:
    """선행 태스크 때문에 시작하면 안 되는 이유. open_blockers: Plane 관계로 이어진 끝나지 않은 선행.
    linked_refs: Plane 관계로 이어진 선행 전부(끝난 것 포함)."""
    reasons = []
    if open_blockers:
        reasons.append("선행 태스크가 끝나지 않았습니다: " + ", ".join(open_blockers))
    unlinked = [r for r in listed_prereqs(parse_sections(task.description_html)) if r not in linked_refs]
    if unlinked:
        reasons.append("선행 태스크가 설명에만 적혀 있습니다. Plane에서 선행 관계로 연결해야 합니다: " + ", ".join(unlinked))
    return reasons


def pick_candidates(tasks: list[Task], me: str, agent_label: str, startable_states: set[str],
                    prereq_problems: dict[str, list[str]]):
    """(시작할 수 있는 후보 전부를 순위대로, [(보류 태스크, 이유 목록)]). 알림은 앞 5개만 쓴다.
    대상: 나에게 배정, '에이전트 처리' 라벨, 시작할 수 있는 상태(startable_states)."""
    mine = [t for t in tasks if me in t.assignees and agent_label in t.labels and t.state_id in startable_states]
    ready, held = [], []
    for task in sorted(mine, key=sort_key):
        reasons = template_problems(parse_sections(task.description_html)) + prereq_problems.get(task.id, [])
        (held.append((task, reasons)) if reasons else ready.append(task))
    return ready, held


BUTTON_HINT = "버튼으로 시작하려면 내 봇 채널에서 봇을 멘션하고 `후보`라고 보내 주세요."


def candidate_lines(ready: list[Task], held: list[tuple[Task, list[str]]], role_folders: tuple[str, ...] = (),
                    limit: int = MAX_CANDIDATES, hint: bool = False, in_progress: set[str] = frozenset()) -> list[str]:
    if not ready and not held:
        return []
    # Discord는 표를 그리지 못하므로 제목과 들여쓴 목록으로 보낸다. 한 줄에 정보 하나씩 둔다.
    lines = ["📋 **할 일 후보** — 시작하려면 `1 시작` 또는 `1, 2 시작`(채널에서는 봇을 멘션)", ""]
    if ready:
        lines.append("✅ **시작할 수 있음**")
    for i, task in enumerate(ready[:limit], 1):
        sections = parse_sections(task.description_html)
        due = task.target_date[5:10] if task.target_date else "없음"
        written = scope_of(sections)
        scope = ", ".join(written) if written else ", ".join(role_folders) + "(역할 폴더)"
        mark = " (Plane에서 진행 중)" if task.state_id in in_progress else ""
        lines.append(f"{i}. **{task_code(task)}** {short_name(task)}{mark}")
        lines.append(f"   - 마감 {due} · 완료 기준 {len(sections.get('완료 기준'))}개 · 고칠 폴더 {scope}")
    if not ready:
        lines.append("✅ 지금 시작할 수 있는 후보가 없습니다.")
    if held:
        lines += ["", f"⏸ **보류 {len(held)}건** — 태스크를 고치면 후보가 됩니다"]
    for task, reasons in held:
        lines.append(f"- **{task_code(task)}** {short_name(task)}")
        lines += [f"  - {r}" for r in reasons]
    if hint and ready:
        lines += ["", BUTTON_HINT]
    return lines


# ---- 담당자 채널 명령 ----

_REF = re.compile(r"^[A-Za-z][A-Za-z0-9]*-\d+$")
_AUTO_HOURS = re.compile(r"^자동\s*켜기(?:\s+(\d{1,2})\s*시간)?$")
_AUTO_WINDOW = re.compile(r"^자동\s*켜기\s+(\d{1,2})\s*시\s*[–\-~]\s*(\d{1,2})\s*시$")
_START = re.compile(r"^(.+?)\s*시작$")
_CODE = re.compile(r"^\d+주-[가-힣A-Za-z]+-\d+$")  # 태스크 코드: 6주-PM-01
_NAME_CODE = re.compile(r"^\s*\[(\d+주-[가-힣A-Za-z]+-\d+)\]\s*")


def task_code(task: Task) -> str:
    """태스크 이름 앞의 [6주-PM-01] 코드. 없으면 Plane 태스크 번호."""
    m = _NAME_CODE.match(task.name)
    return m.group(1) if m else task.ref


def short_name(task: Task) -> str:
    """코드를 뗀 태스크 이름."""
    return _NAME_CODE.sub("", task.name, count=1)
_APPROVE = re.compile(r"^([A-Za-z][A-Za-z0-9]*-\d+)\s*승인$")
_CHANGES = re.compile(r"^([A-Za-z][A-Za-z0-9]*-\d+)\s*수정\s*요청\s*[:：]?\s*(.*)$")
PHASE_NAMES = {"starting": "시작 중", "coding": "코딩 중", "review": "담당자 검수 대기", "pr": "PR 병합 대기",
               "human": "사람 필요"}
_RESUME = re.compile(r"^([A-Za-z][A-Za-z0-9]*-\d+)\s*이어\s*하기$")
_RESTART = re.compile(r"^([A-Za-z][A-Za-z0-9]*-\d+)\s*테스트부터\s*다시$")


def parse_command(text: str) -> Command:
    s = " ".join((text or "").strip().split())
    if re.fullmatch(r"자동\s*끄기", s):
        return Command("auto_off")
    m = _AUTO_WINDOW.match(s)
    if m:
        start, end = int(m.group(1)), int(m.group(2))
        if 0 <= start <= 24 and 0 <= end <= 24 and start != end:
            return Command("auto_on", window=(start % 24, end % 24))
        return Command("unknown")
    m = _AUTO_HOURS.match(s)
    if m:
        hours = int(m.group(1)) if m.group(1) else None
        return Command("unknown") if hours == 0 else Command("auto_on", hours=hours)
    m = _APPROVE.match(s)
    if m:
        return Command("approve", refs=(m.group(1).upper(),))
    m = _CHANGES.match(s)
    if m:
        return Command("changes", refs=(m.group(1).upper(),), note=m.group(2).strip())
    for kind, pattern in (("resume", _RESUME), ("restart", _RESTART)):
        m = pattern.match(s)
        if m:
            return Command(kind, refs=(m.group(1).upper(),))
    m = _START.match(s)
    if m:
        refs = tuple(p for p in re.split(r"[,\s]+", m.group(1)) if p)
        if refs and all(p.isdigit() or _REF.match(p) or _CODE.match(p) for p in refs):
            return Command("start", refs=tuple(p if _CODE.match(p) else p.upper() for p in refs))
    return Command("unknown")


def resolve_refs(refs: tuple[str, ...], last_candidates: list[str],
                 codes: dict[str, str] | None = None) -> tuple[list[str], list[str]]:
    """순번과 태스크 코드는 마지막 후보 목록의 태스크 번호로 바꾼다. (태스크 번호들, 문제)."""
    out, problems = [], []
    for ref in refs:
        if _CODE.match(ref):
            if ref in (codes or {}):
                out.append(codes[ref])
            else:
                problems.append(f"후보 목록에 {ref}가 없습니다. 후보 목록을 다시 받아 주세요")
        elif ref.isdigit():
            i = int(ref)
            if 1 <= i <= len(last_candidates):
                out.append(last_candidates[i - 1])
            else:
                problems.append(f"후보 {ref}번이 없습니다. 후보 목록을 다시 받아 주세요")
        else:
            out.append(ref)
    return list(dict.fromkeys(out)), problems


# ---- 자동 시작 ----

def auto_state(cmd: Command, now: datetime) -> dict:
    if cmd.kind == "auto_off":
        return {"mode": "off"}
    if cmd.window:
        return {"mode": "window", "window": list(cmd.window)}
    if cmd.hours is not None:
        return {"mode": "until", "until": (now + timedelta(hours=cmd.hours)).isoformat()}
    return {"mode": "always"}


def auto_active(state: dict | None, now: datetime) -> bool:
    mode = (state or {}).get("mode", "off")
    if mode == "always":
        return True
    if mode == "until":
        return now < parse_time(state["until"])
    if mode == "window":
        start, end = state["window"]
        h = now.hour
        return start <= h < end if start < end else (h >= start or h < end)
    return False


def describe_auto(state: dict | None) -> str:
    mode = (state or {}).get("mode", "off")
    if mode == "always":
        return "자동 시작: 켜짐(끌 때까지)"
    if mode == "until":
        return f"자동 시작: 켜짐({state['until'][:16].replace('T', ' ')}까지)"
    if mode == "window":
        return f"자동 시작: 매일 {state['window'][0]}시–{state['window'][1]}시"
    return "자동 시작: 꺼짐"


# ---- 동시 처리 ----

def scopes_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> bool:
    for x in a:
        for y in b:
            x2, y2 = x.strip("/") + "/", y.strip("/") + "/"
            if x2.startswith(y2) or y2.startswith(x2):
                return True
    return False


def start_blocker(running: list[Running], scope: tuple[str, ...], limit: int = MAX_PARALLEL) -> str | None:
    active = [r for r in running if r.phase in ACTIVE_PHASES]
    if len(active) >= limit:
        return f"이 PC에서 이미 {len(active)}개를 처리 중입니다(상한 {limit}개)"
    for r in running:
        if scopes_overlap(r.scope, scope):
            return f"진행 중인 {r.ref}와 손댈 범위가 겹칩니다"
    return None


def pick_auto(ready: list[Task], running: list[Running], role_folders: tuple[str, ...] = (),
              limit: int = MAX_PARALLEL) -> Task | None:
    """자동 시작이 고를 태스크: 순위 전체에서 위부터, 상한과 범위 겹침을 피한 첫 번째."""
    for task in ready:
        scope = effective_scope(parse_sections(task.description_html), role_folders)
        if start_blocker(running, scope, limit) is None:
            return task
    return None


# ---- 승인 확인 ----

def approver_problem(actor_id: str, owner_id: str, session_actor_id: str = "") -> str | None:
    """승인·수정 요청은 이 PC 담당자 본인만 한다. session_actor_id: Hermes가 넘긴 지금 말한 사람(있으면 우선)."""
    who = session_actor_id or actor_id
    if not who:
        return "누가 승인했는지 알 수 없습니다"
    if session_actor_id and actor_id and session_actor_id != actor_id:
        return "승인한 사람 정보가 서로 다릅니다"
    if who != owner_id:
        return "태스크 담당자만 승인하거나 수정을 요청할 수 있습니다"
    return None


def approval_problems(phase: str, check_passed: bool, worktree_clean: bool,
                      head_sha: str = "", reviewed_sha: str = "") -> list[str]:
    if phase != "review":
        return ["검수를 기다리는 태스크가 아닙니다. 먼저 검수 요청(ready)을 해 주세요"]
    problems = []
    if not reviewed_sha or head_sha != reviewed_sha:
        problems.append(f"검수를 요청한 커밋({reviewed_sha[:7] or '없음'})과 지금 커밋({head_sha[:7]})이 다릅니다. "
                        "검수를 다시 요청해야 합니다")
    if not worktree_clean:
        problems.append("작업 폴더에 커밋하지 않은 변경이 있습니다")
    if not check_passed:
        problems.append("미리 검사를 통과하지 못했습니다")
    return problems


QUALITY_REPORT_TITLE = "# ML 품질 변경 보고서"


def has_quality_report(text: str) -> bool:
    """PR 확인 워크플로와 같은 기준: 줄 하나가 정확히 보고서 제목이다."""
    return any(line.strip() == QUALITY_REPORT_TITLE for line in (text or "").splitlines())


def pr_body(task: Task, approver: str, approved_at: datetime, check_line: str, summary: str, commit: str = "",
            report: str = "") -> str:
    sections = parse_sections(task.description_html)
    criteria = sections.get("완료 기준")
    lines = [f"Plane 태스크: {task.ref} {task.name}"]
    folders = scope_of(sections)
    if folders:  # PR 확인 워크플로는 Plane 대신 이 줄로 담당 밖 폴더를 허용한다
        lines.append(f"고칠 폴더: {', '.join(folders)}")
    lines += ["", "## 담당자 승인", f"- 승인한 담당자: {approver}", f"- 승인 시각: {approved_at.strftime('%Y-%m-%d %H:%M')}",
             f"- 승인한 커밋: {commit[:12] or '알 수 없음'}", "",
             "## 검사 결과", f"- {check_line or '미리 검사 통과'}", "",
             "## 완료 기준"]
    lines += [f"{i}. {c}" for i, c in enumerate(criteria, 1)] or ["- (태스크에 완료 기준이 없습니다)"]
    lines += ["", "## 완료 기준별 확인 결과와 수정 요약", summary.strip() or "(에이전트 요약 없음)"]
    if report.strip():
        lines += ["", report.strip()]
    return "\n".join(lines) + "\n"


def branch_name(ref: str, attempt: int = 1) -> str:
    """태스크 브랜치. 테스트부터 다시 시작하면 번호가 붙는다: agent/mlo01t5r-12, agent/mlo01t5r-12-2."""
    return f"agent/{ref.lower()}" + (f"-{attempt}" if attempt > 1 else "")


# ---- 공용 기록(Plane 항목에 넣는 기계용 기록) ----

_RECORD = re.compile(r"<pre>(.*?)</pre>", re.DOTALL | re.IGNORECASE)


def record_html(data: dict) -> str:
    body = html.escape(json.dumps(data, ensure_ascii=False, sort_keys=True))
    return f"<p>Hermes가 쓰고 읽는 기록입니다. 손으로 고치지 마세요.</p><pre>{body}</pre>"


def parse_record(description_html: str) -> dict | None:
    m = _RECORD.search(description_html or "")
    if not m:
        return None
    try:
        data = json.loads(html.unescape(m.group(1)))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def reservation_problems(target: str, until: datetime, now: datetime) -> list[str]:
    problems = []
    if target not in TARGETS:
        problems.append(f"예약할 수 있는 곳은 {', '.join(TARGETS)}뿐입니다")
    if until <= now:
        problems.append("끝나는 시각이 지금보다 뒤여야 합니다")
    elif until - now > timedelta(hours=MAX_RESERVATION_HOURS):
        problems.append(f"한 번에 {MAX_RESERVATION_HOURS}시간까지만 예약할 수 있습니다")
    return problems


def active_reservations(reservations: list[Reservation], now: datetime) -> list[Reservation]:
    return [r for r in reservations if r.until > now]


def reservation_conflict(reservations: list[Reservation], target: str, now: datetime) -> Reservation | None:
    for r in active_reservations(reservations, now):
        if r.target == target:
            return r
    return None


def reservation_winner(reservations: list[tuple[int, Reservation]], target: str, now: datetime) -> Reservation | None:
    """같은 곳의 살아 있는 예약 중 Plane 등록 번호가 가장 작은(먼저 만든) 것. 동시에 잡으면 이것만 인정한다."""
    alive = [(seq, r) for seq, r in reservations if r.target == target and r.until > now]
    return min(alive, key=lambda x: x[0])[1] if alive else None


def heartbeat_alive(beat_at: datetime | None, now: datetime) -> bool:
    return beat_at is not None and now - beat_at <= timedelta(minutes=HEARTBEAT_STALE_MINUTES)


# ---- 자동 시작 스레드 ----

AUTO_THREAD_MARK = "자동 시작"


def auto_thread_name(ref: str, name: str) -> str:
    """스레드 이름(Discord 한도 100자)."""
    return f"{ref} {name}"[:90] + f" · {AUTO_THREAD_MARK}"


def auto_thread_title(ref: str) -> str:
    """깨우기 알림의 제목. Hermes 지시문 5장이 이 모양을 보고 자동 시작 진행으로 알아본다."""
    return f"{ref} {AUTO_THREAD_MARK}"


def auto_thread_instruction(ref: str) -> str:
    return (f"자동 시작한 {ref}를 이 스레드에서 진행한다. `cli status {ref}`로 작업 폴더를 확인하고 "
            "SOUL.md 2장 1번부터 진행한다. 검수 요청과 버튼도 이 스레드에 띄운다.")


def auto_thread_guide(ref: str) -> str:
    """스레드 첫 글에 늘 붙이는 안내. 스크립트가 만든 스레드는 봇이 아직 참여한 스레드로 기록하지 않아,
    처음 글로 답할 때는 멘션이 필요하다(버튼은 멘션 없이 된다)."""
    return (f"Hermes가 곧 이 스레드에서 진행합니다. 몇 분이 지나도 소식이 없으면 이 스레드에서 봇을 멘션하고 "
            f"`{ref} 진행`이라고 보내 주세요. 이 스레드에 처음 글로 답할 때는 봇을 멘션해 주세요(버튼은 그냥 누르면 됩니다).")


def auto_thread_create_failed(ref: str, error: str) -> str:
    if "403" in error or "50013" in error or "50001" in error:  # Discord 권한 오류
        return ("봇에 이 채널의 '공개 스레드 만들기'와 '스레드에서 메시지 보내기' 권한을 준 뒤, "
                f"채널에서 봇을 멘션하고 `{ref} 진행`이라고 보내 주세요.")
    return f"채널에서 봇을 멘션하고 `{ref} 진행`이라고 보내 주세요."


def auto_thread_fallback(ref: str) -> str:
    return (f"Hermes가 이 스레드에서 저절로 이어 가지 못했습니다. 이 스레드에서 봇을 멘션하고 "
            f"`{ref} 진행`이라고 보내 주세요.")



def pull_blocked_by(running: dict) -> list[str]:
    """하네스 받기를 미룰 태스크: 시작하거나 코딩하는 중인 것. 사람 확인·병합을 기다리는 태스크는 막지 않는다."""
    return sorted(ref for ref, r in running.items() if (r or {}).get("phase", "coding") in BUSY_PHASES)


def reinstall_lines(rc: int, output: str) -> list[str]:
    """받은 뒤 다시 돌린 설치의 결과를 채널에 보낼 줄로 줄인다."""
    lines = output.splitlines()
    if rc != 0:
        failed = [x for x in lines if x.startswith("[실패]")] or lines[-3:]
        return ["Hermes 설정을 새 판에 맞추지 못했습니다. 설치 스크립트(harness/hermes_flow/install.py)를 직접 다시 실행해 주세요", *failed[:5]]
    out = ["Hermes 설정(예약 작업, 스크립트, 지시문)을 새 판에 맞췄습니다"]
    if any(x.startswith("[썼다]") and x.rstrip().endswith(".env") for x in lines):
        out.append("Hermes를 다시 켜야 적용되는 설정이 바뀌었습니다. 진행 중인 태스크가 없을 때 hermes gateway restart를 실행해 주세요")
    return out


# ---- 코딩 에이전트 한도 ----

def usage_limited(code: int, output: str) -> bool:
    """코딩 에이전트가 구독 사용량 한도에 걸려 멈췄는지. 정상 종료한 출력 속 같은 낱말은 보지 않는다."""
    return code != 0 and bool(_USAGE_LIMIT.search(output or ""))


_LOGIN_FAILED = re.compile(r"not logged in|please run /login|oauth token (has )?expired|invalid api key|"
                           r"401 unauthorized|authentication_error|refresh token", re.IGNORECASE)


def login_failed(code: int, output: str) -> bool:
    """추가 계정의 로그인이 없거나 만료돼 에이전트가 돌지 못했는지. 그 계정은 건너뛰고 다음 계정으로 간다."""
    return code != 0 and bool(_LOGIN_FAILED.search(output or ""))


def summary_failure_reason(code: int, stdout: str, stderr: str) -> str:
    """변동 알림 요약(hermes chat)이 답을 못 냈을 때 보여 줄 이유. 대화 번호 줄은 이유가 아니므로 뺀다."""
    text = "\n".join(x for x in f"{stdout or ''}\n{stderr or ''}".splitlines()
                     if x.strip() and not x.startswith("session_id:")).strip()
    if _USAGE_LIMIT.search(text):
        return "Hermes의 ChatGPT 사용량 한도에 걸려 요약하지 못했습니다. 한도가 풀리면 다시 요약합니다"
    if _LOGIN_FAILED.search(text):
        return "Hermes의 ChatGPT 로그인이 없거나 만료됐습니다. hermes auth status openai-codex 로 확인합니다"
    if not text:
        return (f"AI가 빈 답을 냈습니다(종료 코드 {code}). Hermes의 ChatGPT 사용량 한도나 로그인을 확인합니다"
                "(hermes auth status openai-codex)")
    return text[-200:]


def limit_notice(ref: str, coder_label: str, why: str) -> str:
    """코딩 에이전트가 모든 계정에서 한도에 걸렸을 때 담당자 채널에 바로 보내는 글(Hermes AI를 거치지 않는다)."""
    return (f"[하네스] {ref} 코딩 에이전트({coder_label})가 구독 사용량 한도에 걸려 멈췄습니다. {why}. "
            "한도가 풀리면 태스크 스레드에서 '이어 하기'라고 보내 다시 시작합니다.")


MIN_CONTINUE_SECONDS = 300  # 남은 시간이 이보다 적으면 다른 계정으로 이어 돌려도 끝내지 못하므로 멈추고 알린다
LIMIT_NOTE = "[하네스] 출력에서 구독 사용량 한도 안내를 찾았습니다(usage limit reached)"


# 같은 에이전트를 다른 구독 계정으로 돌릴 때 바꾸는 환경 변수와, 그 계정 폴더에 로그인 정보가 있는지 볼 파일
ACCOUNT_ENV = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}
LOGIN_FILE = {"claude": ".credentials.json", "codex": "auth.json"}
ACCOUNT_FOLDER = {"claude": ".claude", "codex": ".codex"}  # 기본 계정 폴더 이름. 추가 계정은 이 이름 뒤에 "-2"처럼 붙인다


def account_label(index: int) -> str:
    """0은 이 PC에 원래 로그인한 계정, 1부터는 추가 계정."""
    return "기본 계정" if index == 0 else f"추가 계정 {index}"


RESUME_PROMPT = ("[이어 하기] 앞선 구독 계정이 사용량 한도에 걸려 이 대화가 멈췄고, 다른 계정으로 같은 대화를 이어 받았다. "
                 "먼저 `git status`로 지금 상태를 확인한 뒤, 처음 지시에서 남은 일을 이어서 끝까지 한다.")
_RESUME_FAILED = re.compile(r"no rollout found|thread/resume failed|no conversation found|could not resume|"
                            r"encrypted[ _]content|invalid_encrypted_content", re.IGNORECASE)
RESUME_FAIL_OUTPUT = 4000  # 불러오기 실패는 곧바로 짧게 끝난다. 이보다 긴 출력은 이어 받아 일하다 실패한 것으로 본다


def resume_failed(code: int, output: str) -> bool:
    """대화 이어 하기가 대화를 불러오지 못하고 곧바로 끝났는가(대화를 못 찾음, 다른 계정이라 기록을 못 읽음 등).
    한도와 로그인 실패는 따로 다룬다. 일하다 실패한 실행을 새로 다시 돌리지 않게, 짧은 출력의 실패 문구만 본다."""
    text = output or ""
    if code == 0 or usage_limited(code, text) or login_failed(code, text) or len(text) > RESUME_FAIL_OUTPUT:
        return False
    return bool(_RESUME_FAILED.search(text))


def continue_prompt(prompt: str) -> str:
    """한도에 걸린 계정의 일을 다른 계정이 이어 받을 때 붙이는 안내."""
    return ("[이어 하기] 앞서 다른 구독 계정으로 같은 지시를 받아 일하다 사용량 한도에 걸려 멈췄다. "
            "먼저 `git status`와 `git log --oneline -5`로 이미 한 일(고친 파일, 커밋)을 확인하고, "
            "끝난 일은 다시 하지 말고 남은 일부터 이어 한다.\n\n" + prompt)
