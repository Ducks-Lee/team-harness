"""한 작업의 흐름(응용): 읽기 → 판단(domain) → 기록. 출력은 Discord로 갈 줄 목록이다.

빈 목록이면 Hermes 예약 작업이 아무것도 보내지 않는다.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

from harness.central import domain as d
from harness.central.infra import CentralSettings, JsonFile


@dataclass
class Ports:
    """바깥 연결 묶음. 시험에서는 가짜를 넣는다."""
    plane: object
    team_git: object
    harness_git: object
    gh: object
    read_wbs: Callable | None = None


class Central:
    def __init__(self, s: CentralSettings, ports: Ports, now: Callable[[], datetime] | None = None):
        self.s = s
        self.plane = ports.plane
        self.team_git = ports.team_git
        self.harness_git = ports.harness_git
        self.gh = ports.gh
        self.read_wbs = ports.read_wbs
        self._now = now or (lambda: datetime.now().astimezone())

    def now(self) -> datetime:
        return self._now()

    def file(self, name: str) -> JsonFile:
        return JsonFile(self.s.home / f"{name}.json")

    @property
    def names(self) -> dict[str, str]:
        return {login: m.name for login, m in self.s.team.members.items()}

    # ---- 아침 브리핑 ----

    def briefing(self) -> list[str]:
        now = self.now()
        yesterday = now.date() - timedelta(days=1)
        items = self.plane.all_items()
        beats = [b for t in items if not t.finished and (b := d.heartbeat_of(t))]
        changed = self._rule_changes_since({b.rules_commit for b in beats if b.rules_commit})
        return d.briefing_lines(d.Briefing(
            yesterday, d.done_on(items, yesterday), d.stopped_lines(beats, now, self.names),
            d.review_lines(self.gh.open_prs(), now, self.names), d.stale_rule_lines(beats, changed, self.names),
            rules_known=bool(beats) and all(b.rules_commit for b in beats)))

    def _rule_changes_since(self, commits: set[str]) -> dict[str, list[str]]:
        if not commits:
            return {}
        head = self.team_git.fetch(self.s.team.base_branch)
        out = {}
        for c in commits:
            if self.team_git.known(c):
                out[c] = [f for f in self.team_git.changed_files(c, head) if d.is_rule_file(f)]
        return out

    # ---- 기한 독려 ----

    def nudge(self, login: str) -> list[str]:
        member = self.s.team.members.get(login)
        if member is None:
            raise ValueError(f"팀 설정 파일 members에 {login}가 없다")
        today = self.now().date()
        items = self.plane.all_items()
        tasks = d.overdue(items, member.plane_user_id, today)
        with self.file("nudge").editing() as rec:
            if not tasks or rec.get(login) == today.isoformat():
                return []
            lines = d.nudge_lines(member.discord_id, tasks, self._blockers(tasks, items), today, rec.get(login))
            rec[login] = today.isoformat()
        return lines

    def _blockers(self, tasks: list[d.Item], items: list[d.Item]) -> dict[str, list[d.Blocker]]:
        by_id = {t.id: t for t in items}
        out = {}
        for t in tasks:
            ids = self.plane.blocked_by(t.id)
            out[t.id] = [d.Blocker(by_id[i].ref, by_id[i].finished) for i in ids if i in by_id]
        return out

    # ---- 태스크 사전 점검 ----

    def precheck(self) -> list[str]:
        """새로 생기거나 바뀐 태스크를 에이전트가 읽을 형식으로 낸다. 처음 실행은 지금 상태만 적고 조용히 끝난다."""
        items = self.plane.all_items()
        with self.file("precheck").editing() as rec:
            first = "seen" not in rec
            seen = rec.setdefault("seen", {})
            changed = d.changed_tasks(items, seen)
            for t in changed:
                seen[t.id] = d.description_hash(t)
            live = {t.id for t in items}
            for gone in [k for k in seen if k not in live]:
                del seen[gone]
        if first or not changed:
            return []
        lines = [d.PRECHECK_INSTRUCTION, "", f"새로 생기거나 바뀐 태스크 {len(changed)}개"]
        for t in changed:
            lines += d.precheck_block(t)
        return lines

    # ---- WBS → 태스크 초안 ----

    def drafts(self, wbs: Path | None = None, week: str | None = None, codes: tuple[str, ...] = ()) -> list[str]:
        path = wbs or self.s.wbs_file
        if path is None:
            raise ValueError("WBS 파일이 정해지지 않았다(--wbs 또는 중앙 설정 wbs_file)")
        items = self.plane.all_items()
        existing = d.plane_codes(items)
        code_refs = d.code_refs(items)
        members = {m.name: m.plane_user_id for m in self.s.team.members.values()}
        rows = d.pick_rows(self.read_wbs(path), existing, week, codes)
        drafts = [d.draft_from_row(r, members, code_refs) for r in rows]
        if not drafts:
            return []
        today = self.now().date()
        bid = d.batch_id(drafts, today)
        self.file(f"drafts/{bid}").write({"day": today.isoformat(), "drafts": drafts})
        return d.draft_lines(bid, drafts)

    def register(self, bid: str, approver_discord_id: str) -> list[str]:
        """기획자가 승인한 묶음만 Plane에 등록한다. Hermes는 기획자의 '묶음 X 등록' 답을 받았을 때만 부른다.

        등록 직전에 Plane을 다시 읽어 이미 있는 태스크 번호는 건너뛴다(다른 묶음으로 먼저 등록된 경우).
        묶음 안의 선행 태스크는 먼저 만들고, 뒤 태스크의 설명에는 만든 Plane 번호를 적는다.
        """
        saved = self.file(f"drafts/{bid}").read() or None
        with self.file("registered").editing() as reg:
            batches = reg.setdefault("batches", {})
            problems = d.register_problems(bid, saved, approver_discord_id, self.s.team.planner_discord_id, batches)
            if problems:
                return ["등록하지 않았다: " + "; ".join(problems)]
            known = d.code_refs(self.plane.all_items())
            todo = [x for x in d.order_drafts(saved["drafts"]) if x["code"] not in known]
            skipped = [x["code"] for x in saved["drafts"] if x["code"] in known]
            refs, error = self._create_all(todo, known)
            batches[bid] = [r for _, r in refs]
        return d.register_lines(bid, d.Registered(refs, skipped, error), saved["drafts"], known)

    def _create_all(self, drafts: list[dict], known: dict[str, str]) -> tuple[list[tuple[str, str]], str]:
        """만든 (태스크 번호, Plane 번호) 목록과 멈춘 이유. known에 만든 것을 더해 뒤 태스크의 선행에 쓴다."""
        refs = []
        for x in drafts:
            assignees = [x["assignee"]] if x["assignee"] else []
            try:
                ref = self.plane.create_task(x["name"], d.draft_html(d.resolve_prereqs(x, known)), assignees,
                                             x["target_date"], x["priority"])
            except Exception as e:  # 만든 것까지 남겨 같은 묶음이 두 번 등록되지 않게 한다
                return refs, str(e)
            known[x["code"]] = ref
            refs.append((x["code"], ref))
        return refs, ""

    # ---- 규칙 PR 알림 ----

    def rule_pr_notice(self) -> list[str]:
        prs = self.gh.open_prs()
        lines = []
        with self.file("rule_prs").editing() as rec:
            for p in d.rule_prs(prs, rec):
                lines += d.rule_pr_lines(p, d.rule_diff_lines(self.gh.diff(p.number)), self.names)
                rec[str(p.number)] = p.head
        return lines

    # ---- 하네스 받기 ----

    def pull_harness(self, branch: str = "main") -> list[str]:
        return pull_harness(self.harness_git, branch)

    # ---- 질문 봇 지식 ----

    def refresh_knowledge(self) -> list[str]:
        """팀 저장소 dev의 규칙 파일을 질문 봇 스킬 파일로 쓴다. 바뀐 것이 없으면 쓰지 않는다. 출력은 늘 비운다."""
        if self.s.qa_skill_dir is None:
            raise ValueError("중앙 설정 qa_skill_dir가 없다")
        head = self.team_git.fetch(self.s.team.base_branch)
        files = {p: text for p in self.s.knowledge_files if (text := self.team_git.show(head, p)) is not None}
        files.update(self._folder_rules(head))
        target = self.s.qa_skill_dir / "SKILL.md"
        body = d.knowledge_skill(files, head)
        if not target.is_file() or target.read_text(encoding="utf-8") != body:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(body, encoding="utf-8")
        return []

    def _folder_rules(self, head: str) -> dict[str, str]:
        names = self.team_git.run("ls-tree", "-r", "--name-only", head).splitlines()
        out = {}
        for p in names:
            if p.endswith("/AGENTS.md") and p not in self.s.knowledge_files and not p.startswith("harness/"):
                text = self.team_git.show(head, p)
                if text is not None:
                    out[p] = text
        return out


def pull_harness(g, branch: str = "main") -> list[str]:
    """하네스 저장소를 fast-forward로만 받는다. 중앙 Hermes와 팀원 PC Hermes가 같이 쓴다."""
    current = g.branch()
    if current != branch:
        where = current or "브랜치 없음"
        return [f"하네스 저장소가 {branch}가 아니라 {where}에 있어 받지 않았다. {branch}로 돌아간 뒤 다시 받는다"]
    dirty = g.dirty()
    if dirty:
        return d.harness_pull_lines(d.Pull(dirty=dirty))
    old = g.head()
    target = g.fetch(branch)
    if old == target:
        return []
    if not g.is_ancestor(old, target):
        return d.harness_pull_lines(d.Pull(behind=True))
    old_version = (g.show(old, "VERSION") or "?").strip()
    changed = g.changed_files(old, target)
    g.ff_merge(target)
    new_version = (g.show(target, "VERSION") or "?").strip()
    return d.harness_pull_lines(d.Pull([], True, True, old_version, new_version, target, changed))
