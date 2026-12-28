"""판단과 문구: 외부 호출 없이 값만 받아 결정한다. 시험은 이 파일을 중심으로 한다.

태스크 설명 읽기, 공용 기록(생존 신호) 형식, 규칙 파일 목록은 담당자 PC 흐름(harness.hermes_flow)과
규칙 변경 알림(harness.rules_notify)의 것을 그대로 쓴다. 두 쪽의 형식이 어긋나지 않게 하기 위해서다.
"""
from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

from harness.hermes_flow.domain import (
    HEARTBEAT_STALE_MINUTES,
    SHARED_PREFIXES,
    parse_record,
    parse_sections,
    template_problems,
)
from harness.rules_notify import is_rule_file

FINISHED_GROUPS = ("completed", "cancelled")
# 팀 태스크 틀: 첫 줄 요구사항 번호, "완료 기준" 목록(줄마다 "확인: …"), 작업량(SP) 한 줄.
# 목표는 태스크 제목이 대신하고, 검토자는 PR을 올릴 때 정한다. 완료 기준 줄 수는 제한하지 않는다.
TEMPLATE_ORDER = ("완료 기준", "선행 태스크")
MAX_DRAFTS = 20
MAX_DIFF_LINES = 15
PRIORITY_WORDS = {"긴급": "urgent", "높음": "high", "보통": "medium", "중간": "medium", "낮음": "low"}
PHASE_NAMES = {"starting": "시작 중", "coding": "코딩", "review": "담당자 검수 대기", "pr": "PR 병합 대기",
               "human": "사람 필요"}
HARNESS_SETTING_PATHS = ("harness/roles/", "harness/roles.json", "harness/hermes_flow/SOUL.template.md",
                         "harness/templates/", "docker/")
REINSTALL_PATHS = ("harness/hermes_flow/SOUL.template.md", "harness/hermes_flow/install.py")
_CODE_IN_NAME = re.compile(r"^\s*\[([^\]]+)\]")


# ---- 값 ----

@dataclass(frozen=True)
class Item:
    """Plane 작업 항목에서 중앙 일에 쓰는 값."""
    id: str
    ref: str
    name: str
    state_group: str = ""
    state_name: str = ""
    target_date: str | None = None
    completed_at: datetime | None = None
    assignees: tuple[str, ...] = ()
    description_html: str = ""

    @property
    def finished(self) -> bool:
        return self.state_group in FINISHED_GROUPS

    @property
    def shared_record(self) -> bool:
        return self.name.startswith(SHARED_PREFIXES)


@dataclass(frozen=True)
class Heartbeat:
    who: str
    at: datetime
    running: dict[str, str] = field(default_factory=dict)  # 태스크 번호 → 단계(모르면 빈 값)
    rules_commit: str = ""


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    url: str
    author: str = ""
    draft: bool = False
    reviewers: tuple[str, ...] = ()
    created_at: datetime | None = None
    files: tuple[str, ...] = ()
    head: str = ""


@dataclass(frozen=True)
class Blocker:
    ref: str
    finished: bool


# ---- 공용 기록 ----

def heartbeat_of(item: Item) -> Heartbeat | None:
    """'[생존 신호]' 항목의 기록. running은 태스크 번호 목록이나 {번호: 단계} 둘 다 읽는다."""
    if not item.name.startswith("[생존 신호]"):
        return None
    rec = parse_record(item.description_html)
    if not rec or rec.get("kind") != "heartbeat" or not rec.get("who") or not rec.get("at"):
        return None
    try:
        at = datetime.fromisoformat(rec["at"])
    except (TypeError, ValueError):
        return None
    raw = rec.get("running") or []
    running = ({str(k): str(v or "") for k, v in raw.items()} if isinstance(raw, dict)
               else {str(k): "" for k in raw})
    return Heartbeat(str(rec["who"]), at, running, str(rec.get("rules_commit") or ""))


def alive(beat: Heartbeat, now: datetime) -> bool:
    return now - beat.at <= timedelta(minutes=HEARTBEAT_STALE_MINUTES)


# ---- 아침 브리핑 ----

def done_on(items: list[Item], day: date) -> list[Item]:
    return [t for t in items if not t.shared_record and t.state_group == "completed" and t.completed_at
            and t.completed_at.astimezone().date() == day]


def stopped_lines(beats: list[Heartbeat], now: datetime, names: dict[str, str]) -> list[str]:
    """멈춘 태스크: 생존 신호가 끊긴 PC의 진행 중 태스크, 그리고 '사람 필요' 단계 태스크."""
    lines = []
    for b in sorted(beats, key=lambda x: x.who):
        who = names.get(b.who, b.who)
        if not alive(b, now) and b.running:
            lines.append(f"{who} PC 신호 끊김(마지막 {b.at.astimezone():%m-%d %H:%M}): {', '.join(sorted(b.running))}")
        for ref, phase in sorted(b.running.items()):
            if phase == "human":
                lines.append(f"{ref} 사람 필요({who})")
    return lines


def review_lines(prs: list[PullRequest], now: datetime, names: dict[str, str]) -> list[str]:
    out = []
    for p in sorted(prs, key=lambda x: x.number):
        if p.draft or not p.reviewers:
            continue
        who = ", ".join(names.get(r, r) for r in p.reviewers)
        age = f", {(now - p.created_at).days}일째" if p.created_at else ""
        out.append(f"#{p.number} {p.title} (검토자 {who}{age}) {p.url}")
    return out


def stale_rule_lines(beats: list[Heartbeat], changed_since: dict[str, list[str]], names: dict[str, str]) -> list[str]:
    """옛 규칙 판에 머문 PC. changed_since는 생존 신호의 규칙 커밋 → 그 뒤 dev에서 바뀐 규칙 파일."""
    out = []
    for b in sorted(beats, key=lambda x: x.who):
        files = changed_since.get(b.rules_commit) if b.rules_commit else None
        if files:
            out.append(f"{names.get(b.who, b.who)}: 규칙 {b.rules_commit[:7]} 기준, 그 뒤 바뀐 규칙 {len(files)}개")
    return out


@dataclass(frozen=True)
class Briefing:
    day: date  # 어제
    done: list[Item]
    stopped: list[str]
    reviews: list[str]
    stale: list[str]
    rules_known: bool


def _section(title: str, rows: list[str], empty: str = "없음") -> list[str]:
    return [f"**{title}**"] + ([f"- {r}" for r in rows] if rows else [f"- {empty}"])


def briefing_lines(b: Briefing) -> list[str]:
    lines = [f"아침 브리핑 ({b.day + timedelta(days=1):%m-%d})"]
    lines += _section(f"어제({b.day:%m-%d}) 끝난 태스크 {len(b.done)}개", [f"{t.ref} {t.name}" for t in b.done])
    lines += _section("멈춘 태스크", b.stopped)
    lines += _section("검토를 기다리는 PR", b.reviews)
    lines += _section("옛 규칙 판에 머문 PC", b.stale,
                      "없음" if b.rules_known else "확인할 수 없음(생존 신호에 규칙 판 정보가 없습니다)")
    return lines


# ---- 기한 독려 ----

def overdue(items: list[Item], plane_user_id: str, today: date) -> list[Item]:
    out = []
    for t in items:
        if t.shared_record or t.finished or plane_user_id not in t.assignees or not t.target_date:
            continue
        try:
            due = date.fromisoformat(t.target_date[:10])
        except ValueError:
            continue
        if due < today:
            out.append(t)
    return sorted(out, key=lambda t: (t.target_date, t.ref))


def nudge_lines(discord_id: str, tasks: list[Item], blockers: dict[str, list[Blocker]], today: date,
                last_sent: str | None) -> list[str]:
    """사실만 적는다: 태스크 이름, 기한, 상태, 막힌 이유. 같은 날 두 번 보내지 않는다."""
    if not tasks or last_sent == today.isoformat():
        return []
    lines = [f"<@{discord_id}> 기한이 지난 태스크 {len(tasks)}개"]
    for t in tasks:
        due = date.fromisoformat(t.target_date[:10])
        line = f"- {t.ref} {t.name}: 기한 {due:%m-%d}({(today - due).days}일 지남), 상태 {t.state_name or '알 수 없음'}"
        open_refs = [b.ref for b in blockers.get(t.id, []) if not b.finished]
        if open_refs:
            line += f", 막힌 이유: 선행 태스크 {', '.join(open_refs)} 미완료"
        lines.append(line)
    return lines


# ---- 태스크 사전 점검 ----

PRECHECK_INSTRUCTION = (
    "지시: 아래 태스크마다 완료 기준을 단위 테스트나 명령 하나로 확인할 수 있는지 판단한다. "
    "기계 판정의 문제와 네가 찾은 문제(확인할 값이 없음, 사람 판단이 필요함, 여러 일을 한 줄에 묶음)를 "
    "태스크마다 한두 줄로 적는다. 태스크마다 첫머리에 '### ' 줄의 번호와 제목을 줄이지 말고 그대로 굵게 쓴다"
    "(예: **MLO01T5R-316 [7주-ML-01] [MLOps] 12월 공통 평가**). 번호만 쓰지 않는다. "
    "고칠 문장을 제안하되 담당·일정·범위 변경은 제안하지 않는다. "
    "팀 태스크 틀은 첫 줄 요구사항 번호, '완료 기준' 목록(줄마다 '확인: …'), 작업량(SP) 한 줄이다. "
    "목표·검토자 칸이 없는 것과 완료 기준 줄 수는 문제로 삼지 않는다. "
    "Plane이나 파일을 고치지 않는다. 답은 기획자에게 보내는 글이므로 존댓말(합니다체)로 쓴다. "
    "모든 태스크에 문제가 없으면 [SILENT]만 답한다.")


def check_hash(item: Item) -> str:
    """점검하는 내용(완료 기준, 확인 방법)과 기계 판정만으로 만든 값. 제목·작업량·다른 줄을 고쳐도 바뀌지 않는다."""
    sections = parse_sections(item.description_html)
    body = json.dumps([sections.get("완료 기준"), sections.get("확인 방법"), machine_problems(item)],
                      ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]


def changed_tasks(items: list[Item], seen: dict[str, str]) -> list[Item]:
    return [t for t in items if not t.shared_record and not t.finished and seen.get(t.id) != check_hash(t)]


def machine_problems(item: Item) -> list[str]:
    return template_problems(parse_sections(item.description_html))


def precheck_block(item: Item) -> list[str]:
    """에이전트가 읽을 태스크 한 건: 기계 판정 결과와 완료 기준·확인 방법 원문."""
    sections = parse_sections(item.description_html)
    problems = machine_problems(item)
    lines = [f"### {item.ref} {item.name}",
             "기계 판정: " + ("; ".join(problems) if problems else "문제 없음"),
             "완료 기준:"]
    lines += [f"- {c}" for c in sections.get("완료 기준")] or ["- (없음)"]
    lines += ["확인 방법:"] + ([f"- {c}" for c in sections.get("확인 방법")] or ["- (없음)"])
    return lines


# ---- WBS → 태스크 초안 ----

def code_refs(items: list[Item]) -> dict[str, str]:
    """Plane에 이미 있는 태스크 번호(이름 맨 앞 [번호]) → Plane 태스크 번호."""
    return {m.group(1).strip(): t.ref for t in items if (m := _CODE_IN_NAME.match(t.name))}


def plane_codes(items: list[Item]) -> set[str]:
    return set(code_refs(items))


def _cell(row: dict, key: str) -> str:
    value = row.get(key)
    if value is None:
        return ""
    if isinstance(value, (date, datetime)):
        return value.isoformat()[:10]
    return str(value).strip()


def draft_from_row(row: dict, members_by_name: dict[str, str], code_refs: dict[str, str]) -> dict:
    """WBS 한 줄 → 태스크 초안. 완료 기준 줄마다 붙일 "확인: …"은 기획자가 채운다."""
    code = _cell(row, "번호")
    prereq = [p.strip() for p in re.split(r"[,，]", _cell(row, "선행 작업")) if p.strip()]
    sections = {
        "완료 기준": [_cell(row, "결과물·완료 기준")] if _cell(row, "결과물·완료 기준") else [],
        "선행 태스크": [code_refs.get(p, p) for p in prereq],
    }
    owner = _cell(row, "담당")
    return {"code": code, "name": f"[{code}] {_cell(row, '작업명')}", "owner": owner,
            "assignee": members_by_name.get(owner, ""), "target_date": _cell(row, "마감일") or None,
            "priority": PRIORITY_WORDS.get(_cell(row, "우선순위"), "none"), "sections": sections}


def pick_rows(rows: list[dict], existing: set[str], week: str | None = None,
              codes: tuple[str, ...] = ()) -> list[dict]:
    out = []
    for r in rows:
        code = _cell(r, "번호")
        if not code or code in existing:
            continue
        if codes and code not in codes:
            continue
        if week and _cell(r, "주차") != str(week):
            continue
        out.append(r)
    return out[:MAX_DRAFTS]


def draft_html(sections: dict[str, list[str]]) -> str:
    parts = []
    for name in TEMPLATE_ORDER:
        parts.append(f"<h2>{html.escape(name)}</h2>")
        rows = sections.get(name) or []
        parts += [f"<p>- {html.escape(x)}</p>" for x in rows] or ["<p></p>"]
    return "".join(parts)


def batch_id(drafts: list[dict], day: date) -> str:
    digest = hashlib.sha256(json.dumps(drafts, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()
    return f"{day:%m%d}-{digest[:6]}"


def draft_lines(bid: str, drafts: list[dict]) -> list[str]:
    if not drafts:
        return []
    lines = [f"태스크 초안 {len(drafts)}개 (묶음 {bid})"]
    for x in drafts:
        due = f", 마감 {x['target_date'][5:]}" if x.get("target_date") else ""
        owner = x["owner"] or "담당 없음"
        if x["owner"] and not x["assignee"]:
            owner += "(팀 설정에 없는 이름)"
        lines.append(f"- {x['name']} ({owner}{due})")
        crit = x["sections"]["완료 기준"]
        lines.append(f"  완료 기준: {crit[0] if crit else '(비었음)'}")
    lines.append("요구사항 번호, 완료 기준 줄마다 확인할 값('확인: …'), 작업량(SP) 줄이 비어 있습니다. "
                 "Plane에 등록한 뒤 채워 주세요.")
    lines.append(f"등록하려면 기획자가 '묶음 {bid} 등록'이라고 답해 주세요.")
    return lines


def register_problems(bid: str, saved: dict | None, approver: str, planner: str, registered: dict) -> list[str]:
    problems = []
    if approver != planner:
        problems.append("등록 승인은 기획자만 할 수 있습니다")
    if saved is None:
        problems.append(f"묶음 {bid}가 없습니다")
    elif batch_id(saved["drafts"], date.fromisoformat(saved["day"])) != bid:
        problems.append(f"묶음 {bid}의 내용이 보낸 뒤 바뀌었습니다. 초안을 다시 만들어 주세요")
    if bid in registered:
        problems.append(f"묶음 {bid}는 이미 등록했습니다: {', '.join(registered[bid])}")
    return problems


def order_drafts(drafts: list[dict]) -> list[dict]:
    """묶음 안에서 선행 태스크가 먼저 오게 늘어놓는다. 순환이 있으면 남은 것은 원래 순서로 뒤에 둔다."""
    codes = {x["code"] for x in drafts}
    done: set[str] = set()
    out: list[dict] = []
    pending = list(drafts)
    while pending:
        ready = [x for x in pending
                 if all(p in done or p not in codes for p in x["sections"]["선행 태스크"])]
        if not ready:
            out += pending
            break
        for x in ready:
            out.append(x)
            done.add(x["code"])
        pending = [x for x in pending if x["code"] not in done]
    return out


def resolve_prereqs(draft: dict, known: dict[str, str]) -> dict[str, list[str]]:
    """선행 태스크 칸의 태스크 번호를 Plane 번호로 바꾼다. Plane에 없는 번호는 그대로 두고 표시한다."""
    sections = dict(draft["sections"])
    sections["선행 태스크"] = [known.get(p, p if p in known.values() else f"{p} (Plane에 없음)")
                            for p in draft["sections"]["선행 태스크"]]
    return sections


@dataclass(frozen=True)
class Registered:
    refs: list[tuple[str, str]]  # (태스크 번호, Plane 번호)
    skipped: list[str]
    error: str = ""


def register_lines(bid: str, r: Registered, drafts: list[dict], known: dict[str, str]) -> list[str]:
    refs, skipped, error = r.refs, r.skipped, r.error
    made = ", ".join(r for _, r in refs) or "없음"
    if error:
        lines = [f"묶음 {bid} 등록이 중간에 멈췄습니다({error}). 만든 것: {made}",
                 "남은 초안은 기획자가 확인한 뒤 직접 등록해 주세요."]
    else:
        lines = [f"묶음 {bid}의 태스크 {len(refs)}개를 등록했습니다: {made}"]
    if skipped:
        lines.append("이미 Plane에 있어 건너뛴 것: " + ", ".join(skipped))
    created = dict(refs)
    links = []
    for x in drafts:
        if x["code"] in created:
            before = [known.get(p, p) for p in x["sections"]["선행 태스크"] if p in known or p in known.values()]
            if before:
                links.append(f"{created[x['code']]} ← {', '.join(before)}")
    if links:
        lines.append("Plane에서 선행 관계로 연결해 주세요(연결 전에는 Hermes가 시작하지 않습니다): " + "; ".join(links))
    if refs:
        lines.append("요구사항 번호, 완료 기준 줄마다 확인할 값('확인: …'), 작업량(SP) 줄을 채워 주세요.")
    return lines


# ---- 규칙 PR 알림 ----

def rule_prs(prs: list[PullRequest], notified: dict[str, str]) -> list[PullRequest]:
    return [p for p in sorted(prs, key=lambda x: x.number)
            if any(is_rule_file(f) for f in p.files) and str(p.number) not in notified]


def rule_diff_lines(diff_text: str, limit: int = MAX_DIFF_LINES) -> list[str]:
    """PR 전체 diff에서 규칙 파일의 바뀐 줄만 고른다."""
    out, current, more = [], "", 0
    for line in diff_text.splitlines():
        if line.startswith("diff --git "):
            current = line.split(" b/", 1)[-1] if " b/" in line else ""
            continue
        if not is_rule_file(current) or line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")) and line[1:].strip():
            if len(out) < limit:
                out.append(f"{current}: {line[:200]}")
            else:
                more += 1
    if more:
        out.append(f"(바뀐 줄 {more}개 더)")
    return out


def rule_pr_lines(pr: PullRequest, diff: list[str], names: dict[str, str]) -> list[str]:
    rule_files = [f for f in pr.files if is_rule_file(f)]
    who = names.get(pr.author, pr.author)
    return ([f"규칙 파일을 바꾸는 PR이 열렸습니다: #{pr.number} {pr.title} ({who}) {pr.url}",
             f"규칙 파일: {', '.join(rule_files)}"] + [f"  {d}" for d in diff])


# ---- 하네스 받기 ----

@dataclass(frozen=True)
class Pull:
    """하네스 받기 결과. dirty가 있으면 받지 않았고, behind가 아니면 받을 것이 없었다."""
    dirty: list[str] = field(default_factory=list)
    behind: bool = False
    fast_forward: bool = False
    old_version: str = ""
    new_version: str = ""
    commit: str = ""
    changed: list[str] = field(default_factory=list)


def needs_reinstall(changed: list[str]) -> bool:
    return any(f in REINSTALL_PATHS for f in changed)


def harness_pull_lines(p: Pull, reinstalled: list[str] | None = None) -> list[str]:
    """reinstalled: 설치를 다시 적용하는 쪽이 따로 있으면 그 결과 줄(빈 목록 가능). None이면 다시 실행하라고 안내한다."""
    if p.dirty:
        return ["하네스 저장소에 커밋하지 않은 변경이 있어 받지 않았습니다: " + ", ".join(p.dirty[:10])]
    if not p.behind:
        return []
    if not p.fast_forward:
        return ["하네스 저장소에 원격에 없는 커밋이 있어 받지 않았습니다(fast-forward 불가). 담당자가 정리해 주세요"]
    lines = [f"하네스를 받았습니다: 판 {p.old_version} → {p.new_version} (커밋 {p.commit[:7]})"]
    settings = [f for f in p.changed if f.startswith(HARNESS_SETTING_PATHS)]
    if settings:
        lines.append("바뀐 설정 파일: " + ", ".join(settings[:15]))
    if reinstalled is not None:
        lines += reinstalled
    elif needs_reinstall(p.changed):
        lines.append("Hermes 설정 틀이 바뀌었습니다. 하네스 설치 스크립트(harness/hermes_flow/install.py)를 다시 실행해 주세요")
    return lines


# ---- 질문 봇 지식 ----

def knowledge_skill(files: dict[str, str], commit: str) -> str:
    """질문 봇이 읽을 팀 규칙 묶음(Hermes 스킬 형식)."""
    head = ("---\nname: team-rules\ndescription: \"팀 규칙, 팀 맥락, 폴더별 규칙 원문(팀 저장소 dev 기준). "
            "규칙·결정을 묻는 질문에 먼저 읽는다.\"\nversion: 1.0.0\n---\n\n"
            f"# 팀 규칙 원문 (dev {commit[:7]})\n\n")
    body = "".join(f"## {path}\n\n{text.strip()}\n\n" for path, text in sorted(files.items()))
    return head + body
