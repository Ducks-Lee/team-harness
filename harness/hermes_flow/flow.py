"""응용: 한 작업의 흐름을 조립한다. 판단은 domain, 외부 호출은 plane·gitops·store에 맡긴다.

메서드는 담당자 채널에 보낼 줄 목록을 돌려준다. 빈 목록이면 보낼 것이 없다(예약 작업이 조용히 끝난다).

진행 중 태스크의 단계(상태 파일 running[태스크].phase)
  starting  작업 폴더는 만들었고 Plane 기록이 아직이다. 같은 시작 명령을 다시 보내면 이어서 한다.
  coding    에이전트가 테스트와 코드를 쓰는 중
  review    검수 요청을 보냈다. reviewed_sha가 담당자가 볼 커밋이다. 승인 대기는 Hermes 대화가 아니라
            이 상태 파일에 있으므로 버튼이 사라지거나 PC를 다시 켜도 "<태스크> 승인" 글로 승인할 수 있다.
  pr        담당자 승인 뒤 push하고 PR을 만들었다. 병합을 기다린다.
  human     사람이 봐야 한다('사람 필요').
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

from harness.hermes_flow import domain as d
from harness.hermes_flow import watch as w
from harness.hermes_flow.settings import Settings

STARTABLE_GROUPS = {"backlog", "unstarted"}  # 자동 시작이 고르는 상태
MANUAL_GROUPS = STARTABLE_GROUPS | {"started"}  # 담당자가 직접 시작할 수 있는 상태(In Progress 포함)
FINISHED_GROUPS = {"completed", "cancelled"}


def _stop_for_human(data: dict, ref: str, reason: str) -> None:
    """사람 필요로 멈춘다. 이어 하기가 돌아갈 단계를 처음 멈출 때 한 번만 남긴다."""
    run = data["running"].get(ref)
    if not run:
        return
    if run.get("phase") != "human":
        run["stopped_phase"] = run.get("phase", "coding")
    run.update(phase="human", human_reason=reason)


class Flow:
    def __init__(self, settings: Settings, plane, git, store, now=None):
        self.s = settings
        self.plane = plane
        self.git = git
        self.store = store
        self._now = now or (lambda: datetime.now().astimezone())
        self._labels: dict[str, str] | None = None
        self._states: list[dict] | None = None
        self._items: dict[str, d.Task] | None = None

    # ---- 공통 ----

    def now(self) -> datetime:
        return self._now()

    def label(self, key: str) -> str:
        if self._labels is None:
            self._labels = self.plane.labels()
        name = self.s.team.labels[key]
        if name not in self._labels:
            raise RuntimeError(f"Plane에 '{name}' 라벨이 없습니다. PM에게 만들어 달라고 해 주세요")
        return self._labels[name]

    def states(self) -> list[dict]:
        if self._states is None:
            self._states = self.plane.states()
        return self._states

    def state_id(self, key: str) -> str:
        name = self.s.team.states[key]
        for st in self.states():
            if st["name"] == name:
                return st["id"]
        raise RuntimeError(f"Plane에 '{name}' 상태가 없습니다")

    def state_ids(self, groups: set[str]) -> set[str]:
        return {st["id"] for st in self.states() if st.get("group") in groups}

    def items(self) -> dict[str, d.Task]:
        if self._items is None:
            self._items = {t.id: t for t in self.plane.items()}
        return self._items

    def running(self, data: dict) -> list[d.Running]:
        return [d.Running(ref, tuple(r.get("scope", [])), r.get("phase", "coding")) for ref, r in data["running"].items()]

    def prereq_problems(self, task: d.Task) -> list[str]:
        everything, finished = self.items(), self.state_ids(FINISHED_GROUPS)
        linked = self.plane.blocked_by(task.id)
        refs = {everything[b].ref for b in linked if b in everything}
        open_ = [everything[b].ref if b in everything else b for b in linked
                 if b not in everything or everything[b].state_id not in finished]
        return d.prereq_reasons(task, open_, refs)

    def scope(self, task: d.Task) -> tuple[str, ...]:
        return d.effective_scope(d.parse_sections(task.description_html), self.s.role_folders)

    # ---- 후보 ----

    def _candidates(self):
        cycle = d.current_cycle(self.plane.cycles(), self.now())
        if cycle is None:
            return [], [], "지금 진행 중인 스프린트를 찾지 못했습니다"
        tasks = self.plane.cycle_items(cycle["id"])
        me, agent = self.s.member.plane_user_id, self.label("agent")
        problems = {t.id: self.prereq_problems(t) for t in tasks if me in t.assignees and agent in t.labels}
        busy = {r.ref for r in self.running(self.store.read())}  # 이 PC에서 처리 중인 태스크는 후보에서 뺀다
        tasks = [t for t in tasks if t.ref not in busy]
        ready, held = d.pick_candidates(tasks, me, agent, self.state_ids(MANUAL_GROUPS), problems)
        return ready, held, ""

    def candidates(self, hint: bool = False) -> list[str]:
        ready, held, problem = self._candidates()
        if problem:
            return [problem]
        with self.store.editing() as data:
            data["last_candidates"] = [t.ref for t in ready[:d.MAX_CANDIDATES]]
            data["candidate_codes"] = {d.task_code(t): t.ref for t in ready + [t for t, _ in held]}
        return d.candidate_lines(ready, held, self.s.role_folders, hint=hint,
                                 in_progress=self.state_ids({"started"}))

    # ---- 담당자 채널 명령 ----

    def handle(self, text: str, actor_id: str = "", session_actor_id: str = "") -> list[str]:
        cmd = d.parse_command(text)
        if cmd.kind in ("start", "auto_on", "auto_off"):
            problem = d.approver_problem(actor_id, self.s.member.discord_id, session_actor_id)
            if problem:
                return [f"명령을 받지 않았습니다: {problem}"]
        if cmd.kind == "start":
            return self.start(cmd.refs)
        if cmd.kind == "approve":
            return self.approve(cmd.refs[0], actor_id, session_actor_id)
        if cmd.kind == "changes":
            return self.request_changes(cmd.refs[0], cmd.note, actor_id, session_actor_id)
        if cmd.kind == "resume":
            return self.resume(cmd.refs[0], actor_id, session_actor_id)
        if cmd.kind == "restart":
            return self.restart(cmd.refs[0], actor_id, session_actor_id)
        if cmd.kind in ("auto_on", "auto_off"):
            state = d.auto_state(cmd, self.now())
            with self.store.editing() as data:
                data["auto"] = state
            return [d.describe_auto(state)]
        return [("알아듣지 못한 명령입니다. 예: \"1 시작\", \"MLO01T5R-12 시작\", \"MLO01T5R-12 승인\", "
                 "\"MLO01T5R-12 수정 요청 <내용>\", \"MLO01T5R-12 이어 하기\", \"MLO01T5R-12 테스트부터 다시\", "
                 "\"자동 켜기 2시간\", \"자동 끄기\"")]

    def start(self, refs: tuple[str, ...]) -> list[str]:
        data = self.store.read()
        resolved, problems = d.resolve_refs(refs, data["last_candidates"], data.get("candidate_codes"))
        lines = list(problems)
        for ref in resolved:
            try:
                lines += self._start_one(ref)
            except Exception as e:  # noqa: BLE001 - 한 태스크의 실패가 앞 태스크 안내를 지우지 않게 한다
                lines.append(f"[{ref}] 시작 중 오류: {e}. 같은 명령을 다시 보내면 이어서 합니다")
        return lines

    def remember_thread(self, ref: str, thread_id: str) -> None:
        """자동 시작 스레드를 태스크 기록에 남긴다(어느 스레드에서 진행하는지 status에 보인다)."""
        with self.store.editing() as data:
            if ref in data["running"]:
                data["running"][ref]["thread_id"] = thread_id

    def auto_start(self, ref: str) -> list[str]:
        """자동 시작 경로. 시작 직전에 자동 시작이 아직 켜져 있는지 다시 본다."""
        if not d.auto_active(self.store.read()["auto"], self.now()):
            return [f"[{ref}] 자동 시작이 꺼져 있어 시작하지 않았습니다"]
        return self._start_one(ref, auto=True)

    def _start_one(self, ref: str, attempt: int = 1, auto: bool = False) -> list[str]:
        existing = self.store.read()["running"].get(ref)
        if existing and existing.get("phase") == "starting":
            return self._finish_start(ref)
        if existing:
            return [f"[{ref}] 이미 이 PC에서 처리 중입니다. 작업 폴더: {existing['path']}"]
        task = self.plane.item(ref)
        sections = d.parse_sections(task.description_html)
        scope = self.scope(task)
        reasons = []
        if self.s.member.plane_user_id not in task.assignees:
            reasons.append("나에게 배정된 태스크가 아닙니다")
        if self.label("agent") not in task.labels:
            reasons.append("'에이전트 처리' 라벨이 없습니다")
        allowed = STARTABLE_GROUPS if auto else MANUAL_GROUPS
        if attempt == 1 and task.state_id not in self.state_ids(allowed):
            reasons.append("이미 끝난 태스크입니다" if not auto else "이미 시작했거나 끝난 태스크입니다")
        reasons += d.template_problems(sections) + self.prereq_problems(task)
        with self.store.editing() as data:
            if auto and not d.auto_active(data["auto"], self.now()):  # Plane을 읽는 동안 꺼졌을 수 있다
                return [f"[{ref}] 자동 시작이 꺼져 있어 시작하지 않았습니다"]
            blocker = d.start_blocker(self.running(data), scope)
            if blocker:
                reasons.append(blocker)
            if reasons:
                return [f"[{ref}] 시작하지 않았습니다: " + "; ".join(reasons)]
            branch = self._free_branch(ref, attempt)
            path = self.s.worktree_root / branch.split("/", 1)[1]
            self.git.new_worktree(self.s.team_repo, path, branch, self.s.team.base_branch)
            data["rules_commit"] = self.git.base_commit(self.s.team_repo, self.s.team.base_branch)
            # 고칠 폴더를 적은 태스크는 push 직전 검사가 그 폴더만 허용한다. 비었으면 역할 폴더를 쓴다.
            self.git.set_branch_scope(self.s.team_repo, branch, d.scope_of(sections))
            data["running"][ref] = {"id": task.id, "name": task.name, "branch": branch, "path": str(path),
                                    "scope": list(scope), "quality": d.quality_change(sections),
                                    "attempt": attempt, "phase": "starting", "started_at": self.now().isoformat()}
        return self._finish_start(ref)

    def _free_branch(self, ref: str, attempt: int) -> str:
        """쓸 수 있는 브랜치 이름. 다시 연 태스크처럼 같은 이름의 옛 브랜치가 남아 있으면 다음 번호를 쓴다."""
        n = attempt
        while self.git.branch_exists(self.s.team_repo, d.branch_name(ref, n)):
            n += 1
        return d.branch_name(ref, n)

    def _finish_start(self, ref: str) -> list[str]:
        """Plane 기록을 남기고 coding으로 넘긴다. 여기서 실패하면 같은 시작 명령으로 다시 이어 한다."""
        run = self.store.read()["running"][ref]
        if run.get("attempt", 1) == 1:
            self.plane.set_state(run["id"], self.state_id("started"))
            self.plane.comment(run["id"], f"Hermes가 작업을 시작했습니다. 작업 브랜치: {run['branch']}")
        else:
            self.plane.comment(run["id"], f"테스트부터 다시 시작했습니다. 새 작업 브랜치: {run['branch']}")
        with self.store.editing() as data:
            data["running"][ref]["phase"] = "coding"
        scope = ", ".join(run["scope"]) or "없음"
        return ["\n".join([f"▶️ **[{ref}] 시작했습니다**", f"- 고칠 폴더: {scope}", f"- 브랜치: `{run['branch']}`",
                           f"- 작업 폴더: `{run['path']}`"])]

    def restart(self, ref: str, actor_id: str = "", session_actor_id: str = "") -> list[str]:
        """테스트가 틀렸다는 지적: 이전 작업 폴더와 브랜치는 그대로 두고 새 브랜치에서 테스트부터 다시 한다."""
        problem = d.approver_problem(actor_id, self.s.member.discord_id, session_actor_id)
        if problem:
            return [f"[{ref}] 다시 시작하지 않았습니다: {problem}"]
        with self.store.editing() as data:
            old = data["running"].get(ref)
            if not old:
                return [f"[{ref}] 이 PC에서 처리 중인 태스크가 아닙니다"]
            if old.get("pr_url"):
                state = self.git.pr_state(self.s.team_repo, old["pr_url"])[0]
                if state is None:
                    return [f"[{ref}] PR 상태를 읽지 못해 다시 시작하지 않았습니다. 잠시 뒤 다시 보내 주세요: {old['pr_url']}"]
                if state == "OPEN":
                    return [f"[{ref}] 열린 PR이 있습니다. PR을 닫은 뒤 다시 시작해 주세요: {old['pr_url']}"]
            data.setdefault("kept", []).append({**old, "ref": ref, "kept_at": self.now().isoformat()})
            del data["running"][ref]
        attempt = old.get("attempt", 1) + 1  # 남은 브랜치는 _start_one이 피한다(실패하면 아래에서 되돌린다)
        try:
            lines = self._start_one(ref, attempt)
        except Exception:
            if ref not in self.store.read()["running"]:  # 새 시도가 기록됐으면 같은 명령으로 이어 한다
                self._undo_restart(ref, old)
            raise
        if ref not in self.store.read()["running"]:
            self._undo_restart(ref, old)  # 새 브랜치를 만들지 않았으면 이전 작업을 되돌려 놓는다
            return lines
        return [*lines, f"이전 작업은 지우지 않고 남겼습니다. 작업 폴더: {old['path']} 브랜치: {old['branch']}"]

    def _undo_restart(self, ref: str, old: dict) -> None:
        with self.store.editing() as data:
            data["running"][ref] = old
            data["kept"] = [k for k in data.get("kept", []) if k.get("branch") != old["branch"]]

    # ---- 검수 요청, 사람 필요 ----

    def ready(self, ref: str, summary: str, report: str = "") -> list[str]:
        run = self.store.read()["running"].get(ref)
        if not run:
            return [f"[{ref}] 이 PC에서 처리 중인 태스크가 아닙니다"]
        if run.get("phase") == "review":
            return [(f"[{ref}] 이미 담당자 승인을 기다리는 검수가 있습니다(커밋 {run.get('reviewed_sha', '')[:12]}). "
                    "담당자의 승인이나 수정 요청을 받은 뒤 다시 요청해 주세요")]
        if run.get("quality") and not d.has_quality_report(report):
            return [(f"[{ref}] 추천 품질을 바꾸는 태스크라 ML 품질 변경 보고서가 필요합니다. "
                    "`python <하네스>/harness/ml_quality/check.py report` 출력을 파일로 저장해 --report-file로 넘겨 주세요")]
        path = Path(run["path"])
        if not self.git.is_clean(path):
            return [f"[{ref}] 작업 폴더에 커밋하지 않은 변경이 있습니다. 커밋한 뒤 다시 요청해 주세요"]
        if not self.git.has_commits(path, self.s.team.base_branch):
            return [f"[{ref}] 기준 브랜치보다 앞선 커밋이 없습니다"]
        sha = self.git.head(path)  # 검사한 커밋을 먼저 잡는다
        ok, last = self.git.precheck(path, self.s.team.base_branch, run.get("quality", False))
        if not ok:
            return [f"[{ref}] 미리 검사를 통과하지 못해 승인을 요청하지 않았습니다: {last}"]
        if self.git.head(path) != sha or not self.git.is_clean(path):
            return [f"[{ref}] 미리 검사 중에 작업 폴더가 바뀌었습니다. 검사를 다시 돌린 뒤 요청해 주세요"]
        task = self.plane.item(ref)
        self.plane.comment(task.id, f"담당자 검수를 기다립니다. 검수할 커밋: {sha[:12]}\n"
                                    "이 커밋 뒤에 커밋이 생기면 승인할 수 없고 검수를 다시 요청해야 합니다.\n"
                                    f"미리 검사: {last}\n{summary}")
        with self.store.editing() as data:
            if ref in data["running"]:
                data["running"][ref].update(phase="review", summary=summary, check_line=last, reviewed_sha=sha,
                                            report=report)
        return ["\n".join([f"🔍 **[{ref}] 검수를 요청했습니다**", f"- 브랜치: `{run['branch']}`", f"- 커밋: `{sha[:12]}`",
                           f"- 미리 검사: {last}"]),
                "\n".join([f"승인: [승인] 버튼 또는 `{ref} 승인`",
                           f"고칠 점: [수정 요청] 버튼 또는 `{ref} 수정 요청 <내용>`",
                           "글로 보낼 때: 이 스레드에서는 그냥, 채널에서는 봇을 멘션하고 보냅니다"])]

    def approve(self, ref: str, actor_id: str, session_actor_id: str = "") -> list[str]:
        """담당자 승인: 검수한 커밋이 그대로인지 보고 push하고 PR을 만든다(이미 있으면 그 PR에 더한다)."""
        problem = d.approver_problem(actor_id, self.s.member.discord_id, session_actor_id)
        run = self.store.read()["running"].get(ref)
        if problem or not run:
            return [f"[{ref}] 승인하지 않았습니다: {problem or '이 PC에서 처리 중인 태스크가 아닙니다'}"]
        path = Path(run["path"])
        clean = self.git.is_clean(path)
        head = self.git.head(path)
        same = head == run.get("reviewed_sha")
        ok, last = (self.git.precheck(path, self.s.team.base_branch, run.get("quality", False))
                    if run.get("phase") == "review" and clean and same else (False, ""))
        problems = d.approval_problems(run.get("phase", ""), ok, clean, head, run.get("reviewed_sha", ""))
        if problems:
            if run.get("phase") == "review" and not same:
                with self.store.editing() as data:
                    if ref in data["running"]:
                        data["running"][ref]["phase"] = "coding"
            return [f"[{ref}] 승인했지만 push하지 않았습니다: " + "; ".join(problems)]
        task = self.plane.item(ref)
        at = self.now()
        self.git.push(path, run["branch"], head, run.get("quality", False))
        body = d.pr_body(task, self.s.member.name, at, last or run.get("check_line", ""), run.get("summary", ""), head,
                         run.get("report", ""))
        url = self.git.find_pr(path, run["branch"], self.s.team.base_branch)
        if url:
            self.git.update_pr_body(path, url, body)
            what = f"기존 PR에 새 커밋을 push하고 PR 본문을 이번 승인으로 고쳤습니다: {url}"
        else:
            url = self.git.create_pr(path, self.s.team.base_branch, run["branch"], f"{ref} {task.name}", body)
            what = f"push하고 PR을 만들었습니다: {url}"
        with self.store.editing() as data:  # Plane 댓글이 실패해도 병합 확인은 이어지게 먼저 저장한다
            if ref in data["running"]:
                data["running"][ref].update(phase="pr", pr_url=url, pushed_sha=head,
                                            approved_by=self.s.member.name, approved_at=at.isoformat())
        note = f"{self.s.member.name}이(가) {at:%Y-%m-%d %H:%M}에 커밋 {head[:12]}을 승인했습니다. {what}"
        self.plane.comment(task.id, note)
        return ["\n".join([f"✅ **[{ref}] 승인했습니다**", f"- 승인: {self.s.member.name}, {at:%m-%d %H:%M}, 커밋 `{head[:12]}`",
                           f"- {what.rsplit(': ', 1)[0]}", f"- PR: {url}"])]

    def request_changes(self, ref: str, note: str, actor_id: str, session_actor_id: str = "") -> list[str]:
        problem = d.approver_problem(actor_id, self.s.member.discord_id, session_actor_id)
        run = self.store.read()["running"].get(ref)
        if problem or not run:
            return [f"[{ref}] 수정 요청을 받지 않았습니다: {problem or '이 PC에서 처리 중인 태스크가 아닙니다'}"]
        if run.get("phase") not in ("review", "pr"):
            return [f"[{ref}] 검수를 기다리는 태스크가 아닙니다"]
        with self.store.editing() as data:
            if run.get("phase") == "pr":  # PR 대기는 칸을 비워 두므로, 코딩으로 돌아올 때 동시 처리 상한을 다시 본다
                active = [r for r in self.running(data) if r.ref != ref and r.phase in d.ACTIVE_PHASES]
                if len(active) >= d.MAX_PARALLEL:
                    return [(f"[{ref}] 동시에 처리하는 태스크가 {d.MAX_PARALLEL}개라 수정 요청을 받지 않았습니다. "
                            "다른 태스크가 끝난 뒤 다시 보내 주세요")]
            if ref in data["running"]:
                data["running"][ref]["phase"] = "coding"
        self.plane.comment(run["id"], f"담당자 수정 요청: {note or '(내용 없음)'}")
        return [f"[{ref}] 수정 요청을 받았습니다. 같은 작업 폴더에서 고친 뒤 검수를 다시 요청합니다: {note or '(내용 없음)'}"]

    def need_human(self, ref: str, reason: str) -> list[str]:
        task = self.plane.item(ref)
        self.plane.comment(task.id, f"사람 필요: {reason}")
        with self.store.editing() as data:
            _stop_for_human(data, ref, reason)
        return [f"⚠️ **[{ref}] 사람 확인이 필요합니다**\n- 이유: {reason}",
                "\n".join([f"원인을 해결했으면: [이어 하기] 버튼 또는 `{ref} 이어 하기`",
                           f"테스트가 틀렸으면: [테스트부터 다시] 버튼 또는 `{ref} 테스트부터 다시`",
                           "글로 보낼 때: 이 스레드에서는 그냥, 채널에서는 봇을 멘션하고 보냅니다"])]

    def resume(self, ref: str, actor_id: str = "", session_actor_id: str = "") -> list[str]:
        """사람 필요로 멈춘 태스크를 멈춘 단계로 되돌린다. 담당자 본인만."""
        problem = d.approver_problem(actor_id, self.s.member.discord_id, session_actor_id)
        if problem:
            return [f"명령을 받지 않았습니다: {problem}"]
        with self.store.editing() as data:
            run = data["running"].get(ref)
            if not run:
                return [f"[{ref}] 이 PC에서 처리 중인 태스크가 아닙니다"]
            if run.get("phase") != "human":
                return [f"[{ref}] 사람 확인을 기다리는 태스크가 아닙니다(지금 단계: {d.PHASE_NAMES.get(run.get('phase'), run.get('phase'))})"]
            phase = run.get("stopped_phase", "coding")
            if phase in d.ACTIVE_PHASES:  # 멈춘 사이 다른 태스크가 시작됐을 수 있다
                others = [r for r in self.running(data) if r.ref != ref]
                blocker = d.start_blocker(others, (), limit=d.MAX_PARALLEL)
                if blocker:
                    return [f"[{ref}] 이어 하지 않았습니다: {blocker}. 다른 태스크가 끝난 뒤 다시 보내 주세요"]
            reason = run.pop("human_reason", "")
            run.pop("stopped_phase", None)
            run["phase"] = phase
        lines = ["\n".join([f"▶️ **[{ref}] 이어 합니다**", f"- 멈췄던 이유: {reason or '(기록 없음)'}",
                            f"- 이어 할 단계: {d.PHASE_NAMES.get(phase, phase)}"])]
        try:
            self.plane.comment(run["id"], "담당자가 원인을 해결해 멈춘 단계부터 이어 합니다.")
        except Exception as e:  # noqa: BLE001 - 댓글 실패로 이어 하기를 되돌리지 않는다
            lines.append(f"(Plane 댓글을 달지 못했습니다: {e})")
        return lines

    # ---- 주기 확인: 변동 알림 ----

    def watch(self, include_self: bool = False) -> list[str]:
        """담당 태스크와 내 PR·검토 요청 PR의 변동. 첫 실행은 지금 상태를 기록만 한다.

        바뀐 것만 다시 읽는다: 태스크는 수정 시각이 바뀐 것(Plane은 댓글을 달아도 수정 시각을 올린다),
        PR은 수정 시각이나 검사 결과가 바뀐 것. 알릴 것이 없으면 빈 목록."""
        old = self.store.read().get("watch")
        first = old is None
        old = old or {"tasks": {}, "prs": {}, "errors": []}
        member = self.s.member
        me = {member.plane_user_id, member.login}
        events, errors = [], []
        # 한 곳에서 도중에 실패하면 그곳의 기록도 사건도 버린다(다음 확인에서 다시 본다. 같은 사건을 두 번 알리지 않는다).
        try:
            found: list = []
            tasks = self._watch_tasks(old["tasks"], first, me, include_self, found)
            events += found
        except Exception as e:  # noqa: BLE001 - Plane이 안 돼도 GitHub 변동은 알린다
            tasks = old["tasks"]
            errors.append(f"Plane을 읽지 못했습니다: {e}")
        try:
            found = []
            prs = self._watch_prs(old["prs"], first, me, include_self, found)
            events += found
        except Exception as e:  # noqa: BLE001 - GitHub가 안 돼도 Plane 변동은 알린다
            prs = old["prs"]
            errors.append(f"GitHub PR을 읽지 못했습니다: {e}")
        with self.store.editing() as data:
            data["watch"] = {"tasks": tasks, "prs": prs, "errors": errors}
        # 같은 오류는 처음 한 번만 알린다(5분마다 같은 오류로 AI를 깨우지 않는다).
        return w.watch_output(events, [x for x in errors if x not in old.get("errors", [])])

    def _watch_tasks(self, old: dict, first: bool, me: set[str], include_self: bool, events: list) -> dict:
        state_names = {st["id"]: st["name"] for st in self.states()}
        finished = self.state_ids(FINISHED_GROUPS)
        names = {m.plane_user_id: m.name for m in self.s.team.members.values()}
        out = {}
        for cur in self.plane.assigned(self.s.member.plane_user_id):
            prev = old.get(cur["id"])
            if prev is None and cur["state"] in finished:
                continue  # 이미 끝난 태스크는 보지 않는다
            snap = {"ref": cur["ref"], "name": cur["name"], "state": cur["state"], "updated": cur["updated"],
                    "comments": (prev or {}).get("comments", [])}
            if prev is None or prev.get("updated") != cur["updated"]:
                comments = self.plane.comments(cur["id"])
                actor = self.plane.state_actor(cur["id"]) if not prev or prev.get("state") != cur["state"] else ""
                if not first:
                    events += w.task_events(prev, cur, comments, actor, me, names, state_names,
                                            self.plane.item_url(cur["ref"]), include_self)
                snap["comments"] = [c["id"] for c in comments]
            if cur["state"] not in finished:  # 끝난 태스크는 알린 뒤 기록에서 뺀다
                out[cur["id"]] = snap
        return out

    def _watch_prs(self, old: dict, first: bool, me: set[str], include_self: bool, events: list) -> dict:
        login = self.s.member.login
        open_ = {str(p["number"]): p for p in self.git.open_prs(self.s.team_repo)}
        mine = {n for n, p in open_.items() if p["author"] == login or login in p["asked"]}
        out = {}
        for number in sorted(mine | set(old), key=int):  # 검토를 마치면 요청 목록에서 빠지므로 닫힐 때까지 계속 본다
            prev = old.get(number)
            listed = open_.get(number)
            if prev and listed and prev.get("updated") == listed["updated"] \
                    and prev.get("checks") == w.check_bucket(listed["checks"]):
                out[number] = prev
                continue
            cur = self.git.pr_detail(self.s.team_repo, int(number))
            cur["checks"] = w.check_bucket(cur["checks"])
            if listed:  # 다음 비교는 목록의 수정 시각과 한다
                cur["updated"] = listed["updated"]
            if not first:
                events += w.pr_events(prev, cur, me, include_self)
            if cur["state"] == "OPEN":
                out[number] = w.pr_snapshot(cur)
        return out

    # ---- 주기 확인: 병합 → 완료 ----

    def sync(self) -> list[str]:
        lines = []
        for ref, run in list(self.store.read()["running"].items()):
            try:
                if run.get("phase") == "human":
                    # 닫혔던 PR을 다시 열어 병합했을 수 있으므로 PR이 있으면 병합부터 본다
                    merged = run.get("pr_url") and self.git.pr_state(self.s.team_repo, run["pr_url"])[0] == "MERGED"
                    lines += self._close_if_merged(ref, run) if merged else self._release_if_finished(ref, run)
                elif run.get("pr_url"):  # 수정 중(coding·review)에도 열린 PR이 병합되는지 계속 본다
                    lines += self._close_if_merged(ref, run)
            except Exception as e:  # noqa: BLE001 - 한 태스크의 실패가 다른 태스크 확인을 막지 않게 한다
                lines.append(f"[{ref}] 확인 중 오류: {e}")
        return lines

    def _release_if_finished(self, ref: str, run: dict) -> list[str]:
        """사람에게 넘긴 태스크를 사람이 Plane에서 끝내면 폴더 점유를 푼다. 작업 폴더는 지우지 않고 남긴다."""
        task = self.plane.item(ref)
        if task.state_id not in self.state_ids(FINISHED_GROUPS):
            return []
        with self.store.editing() as data:
            data["running"].pop(ref, None)
            data.setdefault("kept", []).append({**run, "ref": ref, "kept_at": self.now().isoformat()})
        return [f"[{ref}] 사람이 Plane에서 태스크를 끝냈습니다. 폴더 점유를 풀었습니다. 작업 폴더는 남겼습니다: {run['path']}"]

    def _close_if_merged(self, ref: str, run: dict) -> list[str]:
        state, pr_head = self.git.pr_state(self.s.team_repo, run.get("pr_url") or run["branch"])
        url = run.get("pr_url", "")
        if state == "MERGED":
            self.plane.set_state(run["id"], self.state_id("done"))
            self.plane.comment(run["id"], f"PR 병합을 확인했습니다: {url}")
            path = Path(run["path"])
            leftover = self.git.local_only_work(path, pr_head or run.get("pushed_sha", ""))
            if leftover:
                note = f"작업 폴더는 지우지 않았습니다({', '.join(leftover)}): {path}"
            else:
                removed, branch_gone = self.git.remove_worktree(self.s.team_repo, path, run["branch"])
                if not removed:
                    leftover = ["폴더 지우기 실패"]
                    note = f"작업 폴더를 지우지 못했습니다(다른 프로그램이 쓰는 중일 수 있습니다): {path}"
                else:
                    note = "작업 폴더를 지웠습니다" + ("" if branch_gone else f". 브랜치 {run['branch']}는 남겼습니다(git branch -d가 거절)")
            with self.store.editing() as data:
                data["running"].pop(ref, None)
                if leftover:
                    data.setdefault("kept", []).append({**run, "ref": ref, "kept_at": self.now().isoformat()})
            return [f"[{ref}] 병합을 확인하고 Plane 태스크를 완료로 옮겼습니다. {note}", *self.candidates()]
        if state == "CLOSED":
            with self.store.editing() as data:
                _stop_for_human(data, ref, f"PR이 병합되지 않고 닫혔습니다: {url}")
            return [f"[{ref}] PR이 병합되지 않고 닫혔습니다. 담당자가 확인해 주세요: {url}"]
        return []

    # ---- 자동 시작 ----

    def auto_pick(self) -> list[str]:
        data = self.store.read()
        if not d.auto_active(data["auto"], self.now()):
            return []
        ready, _held, problem = self._candidates()
        if problem:
            return []
        todo = self.state_ids(STARTABLE_GROUPS)  # In Progress는 사람이 하고 있을 수 있어 자동으로 고르지 않는다
        task = d.pick_auto([t for t in ready if t.state_id in todo], self.running(data), self.s.role_folders)
        if not task:
            return []
        # 같은 출력이면 Hermes가 다시 부르지 않는다. 지난번에 고른 태스크가 아직 시작되지 않았으면 횟수를 붙여 출력을 바꾼다.
        with self.store.editing() as data:
            last = data.get("auto_offer") or {}
            count = last.get("count", 0) + 1 if last.get("ref") == task.ref else 1
            data["auto_offer"] = {"ref": task.ref, "count": count}
        return [task.ref if count == 1 else f"{task.ref} 다시 시도 {count}"]

    # ---- 팀 공용 기록(Plane) ----

    def _shared(self) -> list[d.Task]:
        """공용 기록 항목: 이름이 [예약]·[생존 신호]로 시작하고 설명에 Hermes 기록이 있는, 끝나지 않은 항목."""
        finished = self.state_ids(FINISHED_GROUPS)
        return [t for t in self.plane.items() if t.name.startswith(d.SHARED_PREFIXES) and t.state_id not in finished
                and d.parse_record(t.description_html)]

    def _reservations(self) -> list[tuple[d.Task, d.Reservation]]:
        out = []
        for t in self._shared():
            rec = d.parse_record(t.description_html)
            if rec and rec.get("kind") == "reservation":
                out.append((t, d.Reservation(t.id, rec["who"], rec.get("task", ""), rec["target"],
                                             rec.get("purpose", ""), d.parse_time(rec["until"]))))
        return out

    def heartbeat(self) -> list[str]:
        """생존 신호를 갱신하고, 시간이 지난 내 예약을 닫는다."""
        now = self.now()
        for t, r in self._reservations():
            if r.who == self.s.me and r.until <= now:
                self.plane.set_state(t.id, self.state_id("done"))
        data = self.store.read()
        rec = {"kind": "heartbeat", "who": self.s.me, "at": self.now().isoformat(),
               "running": {ref: run.get("phase", "") for ref, run in sorted(data["running"].items())},
               "rules_commit": data.get("rules_commit", "")}
        name = f"[생존 신호] {self.s.me}"
        for t in self._shared():
            if t.name == name:
                self.plane.set_description(t.id, d.record_html(rec))
                return []
        self.plane.create(name, d.record_html(rec), [])
        return []

    def reserve(self, target: str, hours: float, purpose: str, task_ref: str = "") -> list[str]:
        now = self.now()
        until = now + timedelta(hours=hours)
        problems = d.reservation_problems(target, until, now)
        if problems:
            return ["예약하지 않았습니다: " + "; ".join(problems)]
        clash = d.reservation_conflict([r for _, r in self._reservations()], target, now)
        if clash:
            return [self._clash_line(target, clash)]
        rec = {"kind": "reservation", "who": self.s.me, "task": task_ref, "target": target, "purpose": purpose,
               "until": until.isoformat()}
        mine = self.plane.create(f"[예약] {d.TARGET_NAMES[target]} {self.s.member.name} {purpose} ~{until:%m-%d %H:%M}",
                                 d.record_html(rec), [])
        # 다른 PC가 같은 순간에 잡았을 수 있다. 다시 읽어 먼저 등록된 예약만 인정한다.
        pairs = self._reservations()
        winner = d.reservation_winner([(t.sequence_id, r) for t, r in pairs], target, now)
        if winner is not None and winner.id != mine.id:
            self.plane.set_state(mine.id, self.state_id("done"))
            return [self._clash_line(target, winner)]
        return [f"{d.TARGET_NAMES[target]}를 {until:%m-%d %H:%M}까지 예약했습니다({purpose})"]

    @staticmethod
    def _clash_line(target: str, clash: d.Reservation) -> str:
        return (f"예약하지 않았습니다: {d.TARGET_NAMES[target]}는 {clash.who}가 {clash.until:%m-%d %H:%M}까지 "
                f"예약했습니다({clash.purpose})")

    def release(self, target: str) -> list[str]:
        done = self.state_id("done")
        released = 0
        for t, r in self._reservations():
            if r.who == self.s.me and r.target == target:
                self.plane.set_state(t.id, done)
                released += 1
        return [f"{d.TARGET_NAMES.get(target, target)} 예약을 풀었습니다" if released else "풀 예약이 없습니다"]

    def task_status(self, ref: str) -> list[str]:
        run = self.store.read()["running"].get(ref)
        if not run:
            return [f"[{ref}] 이 PC에서 처리 중인 태스크가 아닙니다"]
        line = (f"[{ref}] {d.PHASE_NAMES.get(run.get('phase'), run.get('phase'))}. 브랜치 {run['branch']}, "
                f"작업 폴더 {run['path']}, 시작 {run.get('started_at', '')[:16]}")
        extra = [f"검수할 커밋 {run['reviewed_sha'][:12]}"] if run.get("phase") == "review" and run.get("reviewed_sha") else []
        if run.get("thread_id"):
            extra.append(f"진행 스레드 <#{run['thread_id']}>")
        extra += [f"PR {run['pr_url']}"] if run.get("pr_url") else []
        return [line + (". " + ", ".join(extra) if extra else "")]

    def status(self) -> list[str]:
        now = self.now()
        lines = ["**팀 진행 상황**"]
        beats = {}
        for t in self._shared():
            rec = d.parse_record(t.description_html)
            if rec and rec.get("kind") == "heartbeat":
                beats[rec["who"]] = rec
        for login, m in self.s.team.members.items():
            rec = beats.get(login)
            alive = d.heartbeat_alive(d.parse_time(rec["at"]) if rec else None, now)
            doing = ", ".join(rec.get("running", [])) if rec else ""
            lines.append(f"- {m.name}: Hermes {'켜짐' if alive else '꺼짐 또는 응답 없음'}"
                         + (f", 처리 중 {doing}" if alive and doing else ""))
        active = d.active_reservations([r for _, r in self._reservations()], now)
        booked = "; ".join(f"{d.TARGET_NAMES[r.target]} {r.who} {r.purpose} ~{r.until:%m-%d %H:%M}" for r in active)
        lines.append("공용 환경 예약: " + (booked or "없음"))
        prs = self.git.agent_prs(self.s.team_repo)
        lines.append("열린 에이전트 PR: " + (", ".join(f"#{p['number']} {p['title']}" for p in prs) or "없음"))
        return lines
