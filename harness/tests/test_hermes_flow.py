"""Hermes 태스크 흐름: 판단(domain), 흐름(flow, 가짜 Plane·git), 설치 계획(install)."""
import json
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from harness.hermes_flow import domain as d
from harness.hermes_flow import install
from harness.hermes_flow.flow import Flow
from harness.hermes_flow.settings import (
    Member,
    Settings,
    Team,
    parse_team,
    team_problems,
)

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 22, 10, 0, tzinfo=KST)

GOOD = ("<h2>목표</h2><p>무엇</p><h2>완료 기준</h2><ol><li>API가 200</li></ol>"
        "<h2>확인 방법</h2><ol><li>curl 결과</li></ol><h2>손댈 범위</h2><p>web/recommendation_api/main.py</p>")


def task(n, **kw):
    base = {"id": f"id{n}", "ref": f"T-{n}", "name": f"태스크{n}", "priority": "medium", "target_date": "2026-12-24",
                "sequence_id": n, "state_id": "todo", "assignees": ("me",), "labels": ("agent",), "description_html": GOOD}
    base.update(kw)
    return d.Task(**base)


# ---- 틀 읽기 ----

def test_sections_from_headings_and_bold_titles():
    s = d.parse_sections(GOOD)
    assert s.get("완료 기준") == ["API가 200"] and d.scope_of(s) == ("web/recommendation_api/main.py",)
    bold = "<p><strong>완료 기준</strong></p><ul><li><p>A가 된다. 확인: 로그</p></li></ul><p><strong>손댈 범위</strong></p><p>ml/</p>"
    assert d.template_problems(d.parse_sections(bold)) == []


def test_template_problems():
    assert "완료 기준이 비었습니다" in d.template_problems(d.parse_sections("<p>설명</p>"))
    no_scope = GOOD.split("<h2>손댈 범위")[0]
    assert d.template_problems(d.parse_sections(no_scope)) == []  # 고칠 폴더는 선택 칸
    mismatch = GOOD.replace("<ol><li>curl 결과</li></ol>", "<ol><li>a</li><li>b</li></ol>")
    assert "수가 다릅니다" in d.template_problems(d.parse_sections(mismatch))[0]
    no_check = GOOD.replace("<h2>확인 방법</h2><ol><li>curl 결과</li></ol>", "")
    assert d.template_problems(d.parse_sections(no_check)) == ["확인 방법이 비었습니다"]


# ---- 후보 ----

def test_current_cycle_by_date_not_server_filter():
    cycles = [{"id": "a", "start_date": "2026-12-14T00:00:01+09:00", "end_date": "2026-12-18T23:59:00+09:00"},
              {"id": "b", "start_date": "2026-12-21T00:00:01+09:00", "end_date": "2026-12-25T23:59:00+09:00"}]
    assert d.current_cycle(cycles, NOW)["id"] == "b"
    assert d.current_cycle(cycles[:1], NOW) is None


def test_pick_candidates_filters_sorts_and_holds():
    tasks = [task(1, priority="low"), task(2, priority="urgent"), task(3, target_date="2026-12-23"),
             task(4, assignees=("other",)), task(5, labels=()), task(6, state_id="started"),
             task(7, description_html="<p>틀 없음</p>"), task(8, priority="high")]
    ready, held = d.pick_candidates(tasks, "me", "agent", {"todo"}, {"id8": ["선행 태스크가 끝나지 않았습니다: T-99"]})
    assert [t.ref for t in ready] == ["T-2", "T-3", "T-1"]
    assert {t.ref for t, _ in held} == {"T-7", "T-8"}


def test_prereq_reasons_open_and_unlinked():
    t = task(1, description_html=GOOD + "<h2>선행 태스크</h2><p>T-5, T-6</p>")
    assert d.prereq_reasons(t, [], {"T-5", "T-6"}) == []
    reasons = d.prereq_reasons(t, ["T-5"], {"T-5"})
    assert "끝나지 않았습니다: T-5" in reasons[0] and "관계로 연결해야 합니다: T-6" in reasons[1]
    assert d.prereq_reasons(task(2, description_html=GOOD + "<h2>선행 태스크</h2><p>없음</p>"), [], set()) == []


def test_candidate_lines_limit_scope_and_empty():
    ready, _ = d.pick_candidates([task(i) for i in range(1, 8)], "me", "agent", {"todo"}, {})
    assert len(ready) == 7  # 순위 전체. 알림에서만 4개로 자른다
    lines = d.candidate_lines(ready, [], ("web", "libs"))
    assert len(lines) == 3 + 4 * 2 and lines[3] == "1. **T-1** 태스크1" and "마감 12-24" in lines[4]
    assert "고칠 폴더 web/recommendation_api/main.py" in lines[4]
    blank = task(9, description_html=GOOD.split("<h2>손댈 범위")[0])
    assert "고칠 폴더 web, libs(역할 폴더)" in d.candidate_lines([blank], [], ("web", "libs"))[4]
    assert d.candidate_lines([], []) == []
    held = d.candidate_lines([], [(task(8), ["확인 방법이 비었습니다", "선행 태스크가 끝나지 않았습니다: T-3"])])
    assert held[-3:] == ["- **T-8** 태스크8", "  - 확인 방법이 비었습니다", "  - 선행 태스크가 끝나지 않았습니다: T-3"]
    assert "보류 1건" in held[-4] and "후보가 없습니다" in held[2]


def test_scope_field_new_name_and_blank():
    s = d.parse_sections(GOOD.replace("손댈 범위", "고칠 폴더"))
    assert d.scope_of(s) == ("web/recommendation_api/main.py",)
    empty = d.parse_sections(GOOD.split("<h2>손댈 범위")[0] + "<h2>고칠 폴더</h2><p>없음</p>")
    assert d.scope_of(empty) == () and d.effective_scope(empty, ("ml", "libs")) == ("ml", "libs")
    assert d.quality_change(d.parse_sections("<h2>변경 종류</h2><p>품질 변경</p>"))
    assert not d.quality_change(d.parse_sections(GOOD))


# ---- 명령 ----

@pytest.mark.parametrize("text,kind,refs,hours,window", [
    ("1 시작", "start", ("1",), None, None),
    ("1, 2 시작", "start", ("1", "2"), None, None),
    ("mlo01t5r-12 시작", "start", ("MLO01T5R-12",), None, None),
    ("자동 켜기", "auto_on", (), None, None),
    ("자동 켜기 2시간", "auto_on", (), 2, None),
    ("자동 켜기 0시간", "unknown", (), None, None),
    ("자동 켜기 22시–8시", "auto_on", (), None, (22, 8)),
    ("자동 끄기", "auto_off", (), None, None),
    ("mlo01t5r-3 승인", "approve", ("MLO01T5R-3",), None, None),
    ("T-3 수정 요청 이름을 바꾼다", "changes", ("T-3",), None, None),
    ("오늘 날씨 시작", "unknown", (), None, None),
])
def test_parse_command(text, kind, refs, hours, window):
    c = d.parse_command(text)
    assert (c.kind, c.refs, c.hours, c.window) == (kind, refs, hours, window)


def test_resolve_refs():
    assert d.resolve_refs(("2", "X-1", "2"), ["A-1", "A-2"]) == (["A-2", "X-1"], [])
    assert d.resolve_refs(("3",), ["A-1"])[1]


def test_auto_states():
    on2 = d.auto_state(d.parse_command("자동 켜기 2시간"), NOW)
    assert d.auto_active(on2, NOW + timedelta(hours=1)) and not d.auto_active(on2, NOW + timedelta(hours=3))
    night = d.auto_state(d.parse_command("자동 켜기 22시–8시"), NOW)
    assert d.auto_active(night, NOW.replace(hour=23)) and d.auto_active(night, NOW.replace(hour=7))
    assert not d.auto_active(night, NOW.replace(hour=12))
    assert not d.auto_active({"mode": "off"}, NOW) and d.auto_active({"mode": "always"}, NOW)


# ---- 동시 처리 ----

def test_start_blocker_limit_and_overlap():
    running = [d.Running("A", ("web/recommendation_api",))]
    assert "겹칩니다" in d.start_blocker(running, ("web/recommendation_api/main.py",))
    assert d.start_blocker(running, ("ml/",)) is None
    assert d.scopes_overlap(("web",), ("web/store",)) and not d.scopes_overlap(("web",), ("web2",))
    full = [d.Running(x, (x,)) for x in "abc"]
    assert "상한" in d.start_blocker(full, ("z",))
    waiting = [d.Running(x, (x,), "pr") for x in "abc"] + [d.Running("h", ("ml",), "human")]
    assert d.start_blocker(waiting, ("z",)) is None  # PR 대기·사람 필요는 칸을 비운다
    assert "겹칩니다" in d.start_blocker(waiting, ("ml/x",))  # 폴더는 계속 차지한다


def test_pick_auto_skips_overlapping_beyond_five():
    overlapping = [task(i) for i in range(1, 7)]
    free = task(7, description_html=GOOD.replace("web/recommendation_api/main.py", "ml/x.py"))
    assert d.pick_auto([*overlapping, free], [d.Running("R", ("web",))]).ref == "T-7"
    blank = task(8, description_html=GOOD.split("<h2>손댈 범위")[0])
    assert d.pick_auto([blank], [d.Running("R", ("web",))], ("web", "libs")) is None  # 역할 폴더끼리 겹침


# ---- 승인, 기록, 예약 ----

def test_approval_problems_and_pr_body():
    assert d.approval_problems("review", True, True, "abc", "abc") == []
    assert len(d.approval_problems("review", False, False, "abc", "def")) == 3
    assert "검수를 기다리는" in d.approval_problems("coding", True, True, "a", "a")[0]
    assert d.approver_problem("1", "1") is None and "담당자만" in d.approver_problem("9", "1")
    assert "알 수 없습니다" in d.approver_problem("", "1") and "서로 다릅니다" in d.approver_problem("1", "1", "9")
    assert d.branch_name("MLO01T5R-12") == "agent/mlo01t5r-12" and d.branch_name("X-1", 2) == "agent/x-1-2"
    body = d.pr_body(task(1), "오재석", NOW, "[통과] 모든 검사를 통과했다.", "1. 충족", "abcdef1234567890")
    assert "승인한 담당자: 오재석" in body and "승인한 커밋: abcdef123456" in body and "2026-12-22 10:00" in body and "1. API가 200" in body
    from harness.scope_check import body_folders
    scoped = task(1, description_html=GOOD.replace("손댈 범위", "고칠 폴더"))
    folders = list(d.scope_of(d.parse_sections(scoped.description_html)))
    assert folders and body_folders(d.pr_body(scoped, "오재석", NOW, "", "")) == folders


def test_record_roundtrip_and_reservations():
    rec = {"kind": "reservation", "who": "a", "target": "cluster", "until": NOW.isoformat(), "purpose": "<x>"}
    assert d.parse_record(d.record_html(rec)) == rec and d.parse_record("<p>no</p>") is None
    r = d.Reservation("1", "a", "", "cluster", "부하", NOW + timedelta(hours=1))
    assert d.reservation_conflict([r], "cluster", NOW) == r
    assert d.reservation_conflict([r], "cluster", NOW + timedelta(hours=2)) is None
    assert d.reservation_problems("moon", NOW + timedelta(hours=1), NOW)
    assert d.reservation_problems("cluster", NOW + timedelta(hours=9), NOW)
    assert d.heartbeat_alive(NOW - timedelta(minutes=5), NOW) and not d.heartbeat_alive(None, NOW)
    other = d.Reservation("2", "b", "", "cluster", "x", NOW + timedelta(hours=1))
    assert d.reservation_winner([(12, r), (11, other)], "cluster", NOW) == other


# ---- 흐름: 가짜 Plane, git, 상태 파일 ----

STATES = [{"id": "todo", "name": "Todo", "group": "unstarted"}, {"id": "started", "name": "In Progress", "group": "started"},
          {"id": "done", "name": "Done", "group": "completed"}]
LABELS = {"에이전트 처리": "agent"}


class FakePlane:
    def __init__(self, tasks):
        self.tasks = {t.ref: t for t in tasks}
        self.calls, self.blockers = [], {}

    def cycles(self):
        return [{"id": "c", "start_date": "2026-12-21T00:00:01+09:00", "end_date": "2026-12-25T23:59:00+09:00"}]

    def cycle_items(self, _cid):
        return [t for t in self.tasks.values() if "shared" not in t.labels]

    def items(self):
        return list(self.tasks.values())

    def item(self, ref):
        return self.tasks[ref]

    def blocked_by(self, item_id):
        return self.blockers.get(item_id, [])

    def labels(self):
        return LABELS

    def states(self):
        return STATES

    def _replace(self, item_id, **kw):
        for ref, t in self.tasks.items():
            if t.id == item_id:
                self.tasks[ref] = d.Task(**{**t.__dict__, **kw})

    def set_state(self, item_id, state_id):
        self.calls.append(("state", item_id, state_id))
        self._replace(item_id, state_id=state_id)

    def set_labels(self, item_id, labels):
        self.calls.append(("labels", item_id, tuple(labels)))
        self._replace(item_id, labels=tuple(labels))

    def set_description(self, item_id, html):
        self.calls.append(("desc", item_id))
        self._replace(item_id, description_html=html)

    def comment(self, item_id, text):
        self.calls.append(("comment", item_id, text))

    def create(self, name, html, labels, state_id=None):
        n = len(self.tasks) + 100
        t = d.Task(id=f"id{n}", ref=f"T-{n}", name=name, labels=tuple(labels), description_html=html, state_id="todo",
                   sequence_id=n)
        self.tasks[t.ref] = t
        self.calls.append(("create", name))
        return t


class FakeGit:
    def __init__(self):
        self.calls, self.clean, self.check, self.merged = [], True, (True, "[통과] 모든 검사를 통과했다."), None
        self.sha, self.existing_pr, self.leftover, self.branches = "sha1", "", [], set()
        self.removable = True

    def new_worktree(self, repo, path, branch, base):
        self.calls.append(("worktree", branch, base))
        self.branches.add(branch)

    def base_commit(self, repo, base):
        return "devsha"

    def set_branch_scope(self, repo, branch, folders):
        self.calls.append(("scope", branch, tuple(folders)))

    def branch_exists(self, repo, branch):
        return branch in self.branches

    def local_only_work(self, path, pushed_sha):
        return self.leftover

    def remove_worktree(self, repo, path, branch):
        self.calls.append(("remove", branch))
        return self.removable, True

    def head(self, path):
        return self.sha

    def is_clean(self, path):
        return self.clean

    def has_commits(self, path, base):
        return True

    def precheck(self, path, base, quality_change=False):
        self.calls.append(("precheck", base, quality_change))
        return self.check

    def push(self, path, branch, sha, quality_change=False):
        self.calls.append(("push", branch, sha, quality_change))

    def update_pr_body(self, path, url, body):
        self.calls.append(("pr_body", url, body))

    def find_pr(self, path, branch, base=""):
        return self.existing_pr

    def create_pr(self, path, base, branch, title, body):
        self.calls.append(("pr", base, branch, body))
        return "https://github.com/o/r/pull/1"

    def pr_state(self, repo, url):
        return self.merged, self.sha

    def agent_prs(self, repo):
        return [{"number": 1, "title": "T-1 태스크1", "headRefName": "agent/t-1"}]


class MemStore:
    def __init__(self):
        self.data = {"auto": {"mode": "off"}, "last_candidates": [], "running": {}}

    def read(self):
        import copy
        return copy.deepcopy(self.data)

    @contextmanager
    def editing(self):
        yield self.data


def make_flow(tasks, now=NOW):
    team = Team("https://plane", "ws", "p", "T", "dev", "planner",
                {"me-login": Member("me-login", "나", "1", "10", "me"), "you": Member("you", "너", "2", "20", "you")})
    s = Settings("me-login", team, Path("repo"), Path("work"), ("web", "libs"))
    plane, git, store = FakePlane(tasks), FakeGit(), MemStore()
    return Flow(s, plane, git, store, now=lambda: now), plane, git, store


def test_flow_candidates_then_start_by_number():
    flow, plane, git, store = make_flow([task(1, priority="low"), task(2, priority="high")])
    lines = flow.candidates()
    assert "1. **T-2** 태스크2" in lines and store.data["last_candidates"] == ["T-2", "T-1"]
    assert "담당자만" in flow.handle("1 시작", "2")[0] and not git.calls
    out = flow.handle("1 시작", "1")
    assert "시작했습니다" in out[0] and ("worktree", "agent/t-2", "dev") in git.calls
    assert ("state", "id2", "started") in plane.calls and store.data["running"]["T-2"]["phase"] == "coding"


def test_flow_start_refuses_overlap_and_blockers():
    flow, plane, _git, _store = make_flow([task(1), task(2), task(3, description_html=GOOD.replace(
        "web/recommendation_api/main.py", "ml/a.py"))])
    plane.blockers["id3"] = ["id1"]
    flow.start(("T-1",))
    assert "겹칩니다" in flow.start(("T-2",))[0]
    assert "선행 태스크" in flow.start(("T-3",))[0]
    assert "이미" in flow.start(("T-1",))[0]


def test_flow_ready_then_owner_approves_pushes_reviewed_commit_and_closes_after_merge():
    flow, plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    git.check = (False, "[실패] 하네스 검사")
    assert "통과하지 못해" in flow.ready("T-1", "요약")[0]
    git.check = (True, "[통과] 모든 검사를 통과했다.")
    out = flow.ready("T-1", "1. 충족")
    assert "T-1 승인" in out[1] and store.data["running"]["T-1"]["phase"] == "review"
    assert plane.tasks["T-1"].labels == ("agent",)  # 승인 관련 라벨을 쓰지 않는다
    assert "담당자만" in flow.handle("T-1 승인", "2")[0] and not any(c[0] == "push" for c in git.calls)
    out = flow.handle("T-1 승인", "1")
    assert "PR을 만들었습니다" in out[0] and ("push", "agent/t-1", "sha1", False) in git.calls
    assert "승인한 담당자: 나" in next(c for c in git.calls if c[0] == "pr")[3]
    assert any(c[0] == "comment" and "커밋 sha1" in c[2] for c in plane.calls)
    assert flow.sync() == []
    git.merged = "MERGED"
    out = flow.sync()
    assert "완료로 옮겼습니다" in out[0] and ("state", "id1", "done") in plane.calls and "T-1" not in store.data["running"]


def test_flow_approve_refuses_dirty_worktree_and_unreviewed():
    flow, _plane, git, _store = make_flow([task(1)])
    flow.start(("T-1",))
    assert "검수를 기다리는" in flow.approve("T-1", "1")[0]
    flow.ready("T-1", "s")
    git.clean = False
    assert "push하지 않았습니다" in flow.approve("T-1", "1")[0] and not any(c[0] == "push" for c in git.calls)


def test_flow_commit_after_review_blocks_approval():
    flow, _plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    git.sha = "sha2"  # 검수 요청 뒤 새 커밋
    out = flow.approve("T-1", "1")
    assert "다릅니다" in out[0] and not any(c[0] == "push" for c in git.calls)
    assert store.data["running"]["T-1"]["phase"] == "coding"
    flow.ready("T-1", "s2")
    assert store.data["running"]["T-1"]["reviewed_sha"] == "sha2"


def test_flow_request_changes_then_reapprove_reuses_pr_and_updates_body():
    flow, plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    flow.approve("T-1", "1")
    out = flow.handle("T-1 수정 요청 이름을 바꾼다", "1")
    assert "수정 요청을 받았습니다" in out[0] and store.data["running"]["T-1"]["phase"] == "coding"
    assert any(c[0] == "comment" and "이름을 바꾼다" in c[2] for c in plane.calls)
    git.sha, git.existing_pr = "sha2", "https://github.com/o/r/pull/9"
    flow.ready("T-1", "s2")
    out = flow.approve("T-1", "1")
    assert "기존 PR" in out[0] and sum(1 for c in git.calls if c[0] == "pr") == 1
    assert any(c[0] == "pr_body" and "sha2" in c[2] for c in git.calls)


def test_flow_merge_keeps_local_only_work_and_failed_removal():
    flow, _plane, git, store = make_flow([task(1), task(2, description_html=GOOD.replace("web/recommendation_api/main.py", "ml/a"))])
    for ref in ("T-1", "T-2"):
        flow.start((ref,))
        flow.ready(ref, "s")
        flow.approve(ref, "1")
    git.merged, git.leftover = "MERGED", ["커밋하지 않은 변경"]
    out = flow.sync()
    assert "지우지 않았습니다" in out[0]
    assert {k["ref"] for k in store.data["kept"]} == {"T-1", "T-2"}


def test_flow_quality_task_passes_mode_to_precheck_and_push():
    quality = GOOD + "<h2>변경 종류</h2><p>품질 변경</p>"
    flow, _plane, git, _store = make_flow([task(1, description_html=quality)])
    flow.start(("T-1",))
    assert "보고서가 필요합니다" in flow.ready("T-1", "s")[0]
    flow.ready("T-1", "s", "# ML 품질 변경 보고서\n- 정밀도 0.31 → 0.33")
    flow.approve("T-1", "1")
    assert ("precheck", "dev", True) in git.calls and ("push", "agent/t-1", "sha1", True) in git.calls
    body = next(c for c in git.calls if c[0] == "pr")[3]
    assert d.has_quality_report(body) and "0.33" in body


def test_flow_start_records_task_scope_and_blank_uses_roles():
    other = GOOD.replace("web/recommendation_api/main.py", "data-pipeline/data06")
    flow, _plane, git, _store = make_flow([task(1, description_html=other), task(2, description_html=GOOD.split("<h2>손댈 범위")[0])])
    flow.start(("T-1",))
    assert ("scope", "agent/t-1", ("data-pipeline/data06",)) in git.calls
    out = flow.start(("T-2",))
    assert "시작했습니다" in out[0] and "고칠 폴더: web, libs" in out[0] and ("scope", "agent/t-2", ()) in git.calls


def test_flow_start_many_keeps_earlier_result_when_later_fails():
    flow, plane, _git, store = make_flow([task(1), task(2, description_html=GOOD.replace("web/recommendation_api/main.py", "ml/a"))])
    real = plane.item

    def broken(ref):
        if ref == "T-2":
            raise RuntimeError("Plane 연결 실패")
        return real(ref)
    plane.item = broken
    out = flow.start(("T-1", "T-2"))
    assert "시작했습니다" in out[0] and "시작 중 오류" in out[1] and store.data["running"]["T-1"]["phase"] == "coding"


def test_flow_start_resumes_after_plane_failure():
    flow, plane, git, store = make_flow([task(1)])
    calls = {"n": 0}
    real = plane.set_state

    def flaky(item_id, state_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("Plane 연결 실패")
        real(item_id, state_id)
    plane.set_state = flaky
    assert "시작 중 오류" in flow.start(("T-1",))[0]
    assert store.data["running"]["T-1"]["phase"] == "starting"
    out = flow.start(("T-1",))
    assert "시작했습니다" in out[0] and store.data["running"]["T-1"]["phase"] == "coding"
    assert sum(1 for c in git.calls if c[0] == "worktree") == 1


def test_flow_restart_keeps_old_work_and_uses_numbered_branch():
    flow, _plane, _git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.need_human("T-1", "테스트가 틀렸다")
    out = flow.restart("T-1", "1")
    assert "시작했습니다" in out[0] and "남겼습니다" in out[1]
    assert store.data["running"]["T-1"]["branch"] == "agent/t-1-2" and store.data["kept"][0]["branch"] == "agent/t-1"


def test_flow_restart_interrupted_by_plane_keeps_new_attempt():
    flow, plane, _git, store = make_flow([task(1)])
    flow.start(("T-1",))
    plane.comment = lambda *_a: (_ for _ in ()).throw(RuntimeError("Plane 연결 실패"))
    with pytest.raises(RuntimeError):
        flow.restart("T-1", "1")
    assert store.data["running"]["T-1"]["branch"] == "agent/t-1-2"
    assert store.data["running"]["T-1"]["phase"] == "starting"


def test_flow_auto_start_rechecks_switch():
    flow, _plane, _git, _store = make_flow([task(1)])
    assert "꺼져 있어" in flow.auto_start("T-1")[0]
    flow.handle("자동 켜기", "1")
    assert "시작했습니다" in flow.auto_start("T-1")[0]


def test_flow_holds_task_with_unlinked_prereq():
    flow, _plane, _git, _store = make_flow([task(1, description_html=GOOD + "<h2>선행 태스크</h2><p>T-7</p>")])
    lines = flow.candidates()
    assert any("관계로 연결해야 합니다" in ln for ln in lines)
    assert "관계로 연결해야 합니다" in flow.start(("T-1",))[0]


def test_flow_auto_on_and_pick():
    flow, _plane, _git, _store = make_flow([task(1)])
    assert flow.auto_pick() == []
    assert "켜짐" in flow.handle("자동 켜기 2시간", "1")[0]
    assert flow.auto_pick() == ["T-1"]
    assert flow.auto_pick() == ["T-1 다시 시도 2"]  # 시작되지 않았으면 출력을 바꿔 다시 부르게 한다
    flow.handle("자동 끄기", "1")
    assert flow.auto_pick() == []


def test_flow_reservation_race_keeps_earliest():
    flow, plane, _git, _store = make_flow([task(1)])
    real_create = plane.create

    def racing_create(name, html, labels, state_id=None):
        rec = {"kind": "reservation", "who": "you", "target": "cluster", "purpose": "먼저",
               "until": (NOW + timedelta(hours=1)).isoformat()}
        real_create("[예약] 다른 PC", d.record_html(rec), [])  # 같은 순간 다른 PC가 먼저 등록
        return real_create(name, html, labels, state_id)
    plane.create = racing_create
    out = flow.reserve("cluster", 0.5, "부하 시험")
    assert "예약하지 않았습니다" in out[0] and "you" in out[0]


def test_flow_reservation_heartbeat_and_status():
    flow, plane, _git, _store = make_flow([task(1)])
    assert "예약했습니다" in flow.reserve("cluster", 0.5, "부하 시험")[0]
    assert "예약하지 않았습니다" in flow.reserve("cluster", 1, "다른 시험")[0]
    flow.heartbeat()
    flow.heartbeat()
    assert sum(1 for c in plane.calls if c[0] == "create") == 2  # 예약 1, 생존 신호 1(두 번째는 갱신)
    status = "\n".join(flow.status())
    assert "나: Hermes 켜짐" in status and "너: Hermes 꺼짐" in status and "클러스터" in status
    assert "풀었습니다" in flow.release("cluster")[0]


# ---- 설정과 설치 계획 ----

TEAM = {"plane": {"base_url": "https://p", "workspace": "w", "project_id": "x", "project_identifier": "T"},
        "planner": {"discord_id": "9"},
        "members": {"me": {"name": "나", "discord_id": "1", "channel_id": "10", "plane_user_id": "u"}}}


def test_team_problems_and_parse():
    assert team_problems(TEAM) == []
    assert any("비밀값" in p for p in team_problems({**TEAM, "note": "ghp_abc"}))
    assert any("channel_id" in p for p in team_problems({**TEAM, "members": {"me": {"name": "나"}}}))
    team = parse_team(TEAM)
    assert team.labels == {"agent": "에이전트 처리"} and team.members["me"].coder == "claude"


def test_install_plans():
    m = parse_team(TEAM).members["me"]
    env = install.plan_env("DISCORD_BOT_TOKEN=keep\nDISCORD_ALLOWED_USERS=old\n", m, "9")
    assert "DISCORD_BOT_TOKEN=keep" in env and "DISCORD_ALLOWED_USERS=1,9" in env
    assert "DISCORD_ALLOWED_CHANNELS=10" in env and "DISCORD_HOME_CHANNEL=10" in env
    soul = install.plan_soul(install.SOUL_TEMPLATE.read_text(encoding="utf-8"), m, Path("C:/h"))
    assert "{" + "NAME}" not in soul and "C:/h/harness/hermes_flow/cli.py" in soul
    assert install.mcp_registered("  plane            uvx plane-mcp-server   all   ✓ enabled\n")
    assert not install.mcp_registered("  No MCP servers configured.\n  plane-x  y\n")
    assert install.mcp_disabled("  plane            uvx plane-mcp-server   all   \x1b[2m✗ disabled\x1b[0m\n")
    assert not install.mcp_disabled("  plane            uvx plane-mcp-server   all   ✓ enabled\n")
    jobs = install.plan_cron(m)
    assert [j["name"] for j in jobs] == ["팀 후보 알림", "팀 병합 확인", "팀 생존 신호", "팀 하네스 받기", "팀 자동 시작",
                                         "팀 변동 알림"]
    assert "discord:10" in jobs[0]["args"] and "--no-agent" in jobs[0]["args"]
    watch = jobs[-1]["args"]  # 스크립트가 바뀐 것을 고르고 도구 없는 AI에게 요약을 받는다(Hermes 에이전트 아님)
    assert "--no-agent" in watch and watch[watch.index("--script") + 1] == "team_watch.py"
    assert install.SCRIPTS["team_watch.py"] == "watch"
    mcp = install.plan_mcp(parse_team(TEAM))
    assert mcp[-4:] == ["--args", "--python", "3.12", "plane-mcp-server"] and "PLANE_API_KEY=${PLANE_API_KEY}" in mcp
    assert "sys.executable" in install.plan_script(Path("C:/h/cli.py"), "sync")


def test_installer_cron_list_fixes_paused_and_wrong_channel():
    member = Member("me-login", "나", "1", "10", "me")
    planned = install.plan_cron(member)
    listing = ("  job1 \x1b[32m[active]\x1b[0m\n    Name:      팀 후보 알림\n    Schedule:  0 9 * * 1-5\n"
               "    Deliver:   discord:99\n\n  job2 [paused]\n    Name:      팀 병합 확인\n    Deliver:   discord:10\n\n"
               "  job3 [active]\n    Name:      팀 생존 신호\n    Deliver:   local\n")
    listed = install.parse_cron_list(listing)
    assert listed["팀 병합 확인"] == {"id": "job2", "state": "paused", "deliver": "discord:10", "monitor": False,
                                     "schedule": ""}
    assert install.cron_fixes(listed, planned) == [["cron", "edit", "job1", "--deliver", "discord:10"],
                                                   ["cron", "edit", "job1", "--no-wrap-response"],
                                                   ["cron", "resume", "job2"], ["cron", "edit", "job2", "--no-wrap-response"]]
    problems = install.job_problems(listed, planned)
    assert any("discord:99" in p for p in problems) and any("paused" in p for p in problems)
    assert any("팀 자동 시작" in p and "등록되지" in p for p in problems)


def test_flow_ready_refuses_second_review_and_commit_during_precheck():
    flow, _plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    git.sha = "sha2"
    assert "이미 담당자 승인을 기다리는" in flow.ready("T-1", "s2")[0]
    assert store.data["running"]["T-1"]["reviewed_sha"] == "sha1"
    flow2, _p, git2, _s = make_flow([task(1)])
    flow2.start(("T-1",))
    real = git2.precheck

    def moving(path, base, quality_change=False):
        git2.sha = "sha9"  # 검사 중에 새 커밋
        return real(path, base, quality_change)
    git2.precheck = moving
    assert "바뀌었습니다" in flow2.ready("T-1", "s")[0]


def test_flow_tracks_open_pr_during_revision_and_restart_refuses_open_pr():
    flow, _plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    flow.approve("T-1", "1")
    flow.handle("T-1 수정 요청 이름", "1")
    git.merged = "OPEN"
    assert "열린 PR" in flow.restart("T-1", "1")[0]
    git.merged = "MERGED"
    out = flow.sync()
    assert "완료로 옮겼습니다" in out[0] and "T-1" not in store.data["running"]


def test_flow_human_task_released_when_finished_in_plane():
    flow, plane, _git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.need_human("T-1", "권한 필요")
    assert flow.sync() == []
    plane.set_state("id1", "done")
    out = flow.sync()
    assert "점유를 풀었습니다" in out[0] and "T-1" not in store.data["running"] and store.data["kept"][0]["ref"] == "T-1"


def test_flow_auto_start_rechecks_under_lock_and_task_status():
    flow, plane, _git, store = make_flow([task(1)])
    flow.handle("자동 켜기", "1")
    real = plane.item

    def turn_off(ref):
        store.data["auto"] = {"mode": "off"}  # Plane을 읽는 동안 꺼짐
        return real(ref)
    plane.item = turn_off
    assert "꺼져 있어" in flow.auto_start("T-1")[0] and "T-1" not in store.data["running"]
    plane.item = real
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    assert "담당자 검수 대기" in flow.task_status("T-1")[0] and "sha1" in flow.task_status("T-1")[0]
    assert "처리 중인 태스크가 아닙니다" in flow.task_status("T-9")[0]


def test_flow_heartbeat_records_phases_and_rules_commit():
    flow, plane, _git, _store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.heartbeat()
    beat = next(t for t in plane.tasks.values() if t.name.startswith("[생존 신호]"))
    rec = d.parse_record(beat.description_html)
    assert rec["running"] == {"T-1": "coding"} and rec["rules_commit"] == "devsha"
    assert "처리 중 T-1" in "\n".join(flow.status())


def test_flow_change_request_on_pr_respects_parallel_limit_and_restart_needs_pr_state():
    tasks = [task(i, description_html=GOOD.replace("web/recommendation_api/main.py", f"ml/f{i}")) for i in range(1, 5)]
    flow, _plane, git, store = make_flow(tasks)
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    flow.approve("T-1", "1")  # PR 대기: 칸을 비운다
    flow.start(("T-2", "T-3", "T-4"))
    out = flow.handle("T-1 수정 요청 다시", "1")
    assert "동시에 처리하는" in out[0] and store.data["running"]["T-1"]["phase"] == "pr"
    git.merged = None  # GitHub 조회 실패
    store.data["running"]["T-1"]["phase"] = "human"
    assert "PR 상태를 읽지 못해" in flow.restart("T-1", "1")[0]


def test_flow_human_task_with_reopened_merged_pr_closes():
    flow, _plane, git, store = make_flow([task(1)])
    flow.start(("T-1",))
    flow.ready("T-1", "s")
    flow.approve("T-1", "1")
    git.merged = "CLOSED"
    flow.sync()
    assert store.data["running"]["T-1"]["phase"] == "human"
    git.merged = "MERGED"
    out = flow.sync()
    assert "완료로 옮겼습니다" in out[0] and "T-1" not in store.data["running"]


def test_pull_harness_command_pulls_this_harness_repo_without_task_settings(tmp_path, monkeypatch):
    import harness.central.app as central_app
    from harness.hermes_flow import cli as flow_cli
    from harness.hermes_flow import settings
    seen = {}
    monkeypatch.setattr(settings, "flow_home", lambda: tmp_path)

    def fake_pull(git, branch, source="", setup_handled=False, may_merge=None):
        seen["path"], seen["branch"], seen["source"] = git.path, branch, source
        return []

    monkeypatch.setattr(central_app, "pull_harness", fake_pull)
    monkeypatch.setattr(flow_cli, "build_flow", lambda: (_ for _ in ()).throw(AssertionError("설정을 읽으면 안 된다")))
    monkeypatch.setattr(flow_cli, "refresh_soul", lambda: [])
    monkeypatch.setattr(flow_cli, "apply_setup", lambda g, record: [])
    assert flow_cli.main(["pull-harness"]) == 0
    assert seen == {"path": flow_cli.ROOT, "branch": "main", "source": "main"}


def test_pull_waits_while_a_task_is_starting_or_coding_but_not_while_waiting_for_people():
    assert d.pull_blocked_by({"T-1": {"phase": "coding"}, "T-2": {"phase": "review"}, "T-3": {"phase": "starting"}}) == ["T-1", "T-3"]
    assert d.pull_blocked_by({"T-1": {"phase": "review"}, "T-2": {"phase": "pr"}, "T-3": {"phase": "human"}}) == []


def test_pull_command_does_nothing_while_coding(tmp_path, monkeypatch):
    import harness.central.app as central_app
    from harness.hermes_flow import cli as flow_cli
    from harness.hermes_flow import settings
    from harness.hermes_flow.store import Store
    monkeypatch.setattr(settings, "flow_home", lambda: tmp_path)
    data = Store(tmp_path).read()
    data["running"] = {"T-1": {"phase": "coding"}}
    Store(tmp_path).write(data)
    monkeypatch.setattr(central_app, "pull_harness", lambda *a, **k: (_ for _ in ()).throw(AssertionError("받으면 안 된다")))
    assert flow_cli.pull_own_harness() == []


class SetupGit:
    def __init__(self, head, changed):
        self._head, self._changed = head, changed

    def head(self):
        return self._head

    def is_ancestor(self, old, new):
        return True

    def changed_files(self, old, new):
        return self._changed


def test_setup_is_applied_once_per_commit_and_retried_after_failure(tmp_path, monkeypatch):
    from harness.hermes_flow import cli as flow_cli
    record = tmp_path / "harness_setup.json"
    results = [(False, ["실패"]), (True, ["맞췄습니다"])]
    monkeypatch.setattr(flow_cli, "reinstall_installed", lambda: results.pop(0))
    assert flow_cli.apply_setup(SetupGit("a", []), record) == ["실패"]  # 기록이 없으면(예전 방식 PC) 한 번 맞춘다
    assert not record.exists()
    assert flow_cli.apply_setup(SetupGit("a", []), record) == ["맞췄습니다"]  # 실패했으면 다음 차례에 다시
    assert flow_cli.apply_setup(SetupGit("a", []), record) == []
    assert flow_cli.apply_setup(SetupGit("b", ["README.md"]), record) == []  # 설치 틀이 그대로면 기록만 옮긴다
    assert '"b"' in record.read_text(encoding="utf-8")
    results.append((True, ["또 맞춤"]))
    assert flow_cli.apply_setup(SetupGit("c", ["harness/hermes_flow/install.py"]), record) == ["또 맞춤"]


def test_reinstall_passes_saved_worktree_root(tmp_path, monkeypatch):
    import subprocess as sp

    from harness.hermes_flow import cli as flow_cli
    from harness.hermes_flow import settings
    monkeypatch.setattr(settings, "flow_home", lambda: tmp_path)
    (tmp_path / "settings.json").write_text(json.dumps({"me": "me", "team_file": "t.json", "team_repo": "r",
                                                        "worktree_root": "W"}), encoding="utf-8")
    seen = {}
    monkeypatch.setattr(sp, "run", lambda cmd, **k: seen.setdefault("cmd", cmd) and sp.CompletedProcess(cmd, 0, "", ""))
    ok, _ = flow_cli.reinstall_installed()
    assert ok and seen["cmd"][-2:] == ["--worktree-root", "W"]


def test_reinstall_result_lines():
    ok = d.reinstall_lines(0, "[그대로] a\n[썼다] C:/h/.env\n[했다] 설치를 마쳤다")
    assert ok[0].startswith("Hermes 설정(예약 작업, 스크립트, 지시문)을 새 판에 맞췄습니다") and "gateway restart" in ok[1]
    assert d.reinstall_lines(0, "[그대로] C:/h/.env") == ["Hermes 설정(예약 작업, 스크립트, 지시문)을 새 판에 맞췄습니다"]
    bad = d.reinstall_lines(1, "[그대로] a\n[실패] 예약 작업 'x'")
    assert "맞추지 못했습니다" in bad[0] and bad[1] == "[실패] 예약 작업 'x'"


def test_installer_fixes_schedule_of_existing_job():
    from harness.hermes_flow import install
    from harness.hermes_flow import settings as cfg
    member = cfg.Member(login="me", name="나", discord_id="1", channel_id="42", plane_user_id="u", coder="claude")
    listed = install.parse_cron_list("  abc [active]\n    Name:      팀 하네스 받기\n    Schedule:  30 8 * * *\n"
                                     "    Deliver:   discord:42\n")
    assert listed["팀 하네스 받기"]["schedule"] == "30 8 * * *"
    assert ["cron", "edit", "abc", "--schedule", "every 15m"] in install.cron_fixes(listed, install.plan_cron(member))


def test_installer_plans_daily_harness_pull_to_member_channel():
    from harness.hermes_flow import install
    from harness.hermes_flow import settings as cfg
    member = cfg.Member(login="me", name="나", discord_id="1", channel_id="42", plane_user_id="u", coder="claude")
    job = next(j for j in install.plan_cron(member) if j["name"] == "팀 하네스 받기")
    assert "team_pull_harness.py" in job["args"] and "discord:42" in job["args"]
    assert job["args"][0] == "every 15m"
    assert install.SCRIPTS["team_pull_harness.py"] == "pull-harness"


def test_relation_ids_reads_plane_objects_and_plain_ids():
    from harness.hermes_flow.plane import relation_ids
    got = relation_ids([{"project_id": "p", "issue_id": "a"}, "b", {"project_id": "p"}, None])
    assert got == ["a", "b"]


def test_candidate_notice_adds_button_hint_and_script_passes_flag():
    ready, _ = d.pick_candidates([task(1)], "me", "agent", {"todo"}, {})
    assert d.candidate_lines(ready, [], hint=True)[-1] == d.BUTTON_HINT
    assert d.BUTTON_HINT not in d.candidate_lines(ready, [])
    assert d.BUTTON_HINT not in d.candidate_lines([], [(task(2), ["x"])], hint=True)
    from harness.hermes_flow import install
    text = install.plan_script(Path("C:/h/cli.py"), install.SCRIPTS["team_candidates.py"])
    assert "'candidates', '--notice'" in text


def test_installer_keeps_buttons_open_long_enough():
    import inspect

    from harness.hermes_flow import install
    assert install.CLARIFY_TIMEOUT >= 600
    keys = {k: v for k, v, _ in install.CONFIG}
    assert keys["agent.clarify_timeout"] == "1800" and keys["display.language"] == "ko"
    assert keys["display.platforms.discord.tool_progress"] == "off" and keys["terminal.timeout"] == "1800"
    assert "for key, value, label in CONFIG" in inspect.getsource(install)
    assert "30분이 지나거나" in install.SOUL_TEMPLATE.read_text(encoding="utf-8")


def test_flow_in_progress_task_can_be_started_by_hand_but_not_automatically():
    flow, _plane, git, store = make_flow([task(1, state_id="started")])
    lines = flow.candidates()
    assert "1. **T-1** 태스크1 (Plane에서 진행 중)" in lines
    flow.handle("자동 켜기 2시간", "1")
    assert flow.auto_pick() == []  # 사람이 하고 있을 수 있어 자동으로는 고르지 않는다
    assert "이미 시작했거나" in flow.auto_start("T-1")[0]
    assert "시작했습니다" in flow.handle("1 시작", "1")[0] and ("worktree", "agent/t-1", "dev") in git.calls
    assert not any("T-1" in ln for ln in flow.candidates())  # 이 PC에서 처리 중이면 후보에서 빠진다
    assert "이미 이 PC에서" in flow.start(("T-1",))[0]


def test_flow_finished_task_still_refused():
    flow, _plane, _git, _store = make_flow([task(1, state_id="done")])
    assert flow.candidates() == []
    assert "이미 끝난 태스크입니다" in flow.start(("T-1",))[0]


def test_candidates_show_task_code_and_start_by_code():
    flow, _plane, git, store = make_flow([task(1, name="[6주-PM-01] [문서] 구성도 제출"), task(2, name="[시험] 코드 없음")])
    lines = flow.candidates()
    assert any(ln.endswith("**6주-PM-01** [문서] 구성도 제출") for ln in lines)
    assert any("**T-2** [시험] 코드 없음" in ln for ln in lines)  # 코드가 없으면 Plane 번호
    assert d.parse_command("6주-PM-01, T-2 시작").refs == ("6주-PM-01", "T-2")
    assert "후보 목록에 7주-PM-09가 없습니다" in flow.handle("7주-PM-09 시작", "1")[0]
    assert "시작했습니다" in flow.handle("6주-PM-01 시작", "1")[0] and ("worktree", "agent/t-1", "dev") in git.calls


def test_install_env_raises_command_timeout():
    from harness.hermes_flow import install
    m = Member("me-login", "나", "1", "10", "me")
    env = install.plan_env("DISCORD_BOT_TOKEN=keep\nTERMINAL_MAX_FOREGROUND_TIMEOUT=600\n", m, "9")
    assert "TERMINAL_MAX_FOREGROUND_TIMEOUT=3600" in env and "=600\n" not in env and "DISCORD_BOT_TOKEN=keep" in env


def test_locale_overlay_keys_exist_in_hermes_shape():
    import yaml

    from harness.hermes_flow import install
    d = yaml.safe_load(install.LOCALE_KO.read_text(encoding="utf-8"))
    assert d["gateway"]["clarify"]["skip_hint"] and d["platform"]["discord"]["prompt"]["clarify_hint_buttons"]


def test_flow_messages_are_one_item_with_short_lines():
    flow, _plane, _git, _store = make_flow([task(1)])
    out = flow.handle("1 시작", "1") if flow.candidates() else []
    assert len(out) == 1 and out[0].splitlines()[0].endswith("시작했습니다**")
    assert all(len(ln) < 120 for ln in out[0].splitlines())


def test_remove_worktree_deletes_branch_merged_on_remote(tmp_path):
    """병합 확인 뒤 정리: 원격 dev에서 병합된 브랜치는 로컬 origin/dev가 오래돼도 지운다."""
    import subprocess

    from harness.hermes_flow.gitops import GitOps

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()

    remote, repo, other = tmp_path / "remote.git", tmp_path / "repo", tmp_path / "other"
    git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(remote))
    git(tmp_path, "clone", "-q", str(remote), str(repo))
    git(repo, "config", "user.email", "t@t"), git(repo, "config", "user.name", "t")
    git(repo, "commit", "-q", "--allow-empty", "-m", "시작")
    git(repo, "push", "-q", "origin", "dev")
    wt = tmp_path / "wt"
    git(repo, "worktree", "add", "-q", "-b", "agent/t-1", str(wt), "origin/dev")
    git(wt, "commit", "-q", "--allow-empty", "-m", "작업")
    git(wt, "push", "-q", "origin", "agent/t-1")
    git(tmp_path, "clone", "-q", str(remote), str(other))  # 다른 곳에서 PR 병합
    git(other, "config", "user.email", "t@t"), git(other, "config", "user.name", "t")
    git(other, "merge", "-q", "--no-ff", "-m", "병합", "origin/agent/t-1")
    git(other, "push", "-q", "origin", "dev")
    assert GitOps(tmp_path).remove_worktree(repo, wt, "agent/t-1") == (True, True)
    assert "agent/t-1" not in git(repo, "branch", "--list", "agent/t-1")


def test_start_uses_next_branch_number_when_old_branch_of_reopened_task_remains():
    flow, plane, git, store = make_flow([task(1)])
    git.branches.update({"agent/t-1", "agent/t-1-2"})  # 다시 연 태스크의 옛 브랜치가 남아 있음
    out = flow.handle("T-1 시작", "1")
    assert "agent/t-1-3" in out[0] and ("worktree", "agent/t-1-3", "dev") in git.calls


def test_need_human_offers_resume_and_resume_returns_to_stopped_phase():
    flow, _plane, _git, store = make_flow([task(1)])
    flow.handle("T-1 시작", "1")
    out = flow.need_human("T-1", "저장소 주소 차단")
    assert "[이어 하기]" in out[1] and "T-1 테스트부터 다시" in out[1]
    assert store.data["running"]["T-1"]["phase"] == "human"
    assert "명령을 받지 않았습니다" in flow.handle("T-1 이어 하기", "2")[0]  # 담당자 본인만
    back = flow.handle("T-1 이어 하기", "1")
    run = store.data["running"]["T-1"]
    assert "이어 합니다" in back[0] and "저장소 주소 차단" in back[0] and "코딩 중" in back[0]
    assert run["phase"] == "coding" and "stopped_phase" not in run and "human_reason" not in run
    assert "사람 확인을 기다리는" in flow.handle("T-1 이어 하기", "1")[0]


def test_review_phase_is_kept_when_human_is_needed_twice():
    flow, _plane, _git, store = make_flow([task(1)])
    flow.handle("T-1 시작", "1")
    store.data["running"]["T-1"]["phase"] = "review"
    flow.need_human("T-1", "a")
    flow.need_human("T-1", "b")  # 두 번 멈춰도 처음 멈춘 단계를 잊지 않는다
    assert "담당자 검수 대기" in flow.handle("T-1 이어 하기", "1")[0]


def test_restart_by_text_command():
    assert d.parse_command("MLO01T5R-3 테스트부터 다시") == d.Command("restart", refs=("MLO01T5R-3",))
    assert d.parse_command("mlo01t5r-3 이어하기") == d.Command("resume", refs=("MLO01T5R-3",))


def test_resume_respects_parallel_limit_and_survives_comment_failure():
    flow, plane, _git, store = make_flow([task(1)])
    flow.handle("T-1 시작", "1")
    flow.need_human("T-1", "x")
    for i, scope in enumerate(("a", "b", "c")):
        store.data["running"][f"X-{i}"] = {"scope": [scope], "phase": "coding"}
    assert "상한" in flow.handle("T-1 이어 하기", "1")[0] and store.data["running"]["T-1"]["phase"] == "human"
    for i in range(3):
        del store.data["running"][f"X-{i}"]
    plane.comment = lambda *a: (_ for _ in ()).throw(RuntimeError("plane down"))
    out = flow.handle("T-1 이어 하기", "1")
    assert "이어 합니다" in out[0] and "Plane 댓글을 달지 못했습니다" in out[1]
    assert store.data["running"]["T-1"]["phase"] == "coding"


def test_closed_pr_stop_resumes_to_pr_phase():
    flow, _plane, _git, store = make_flow([task(1)])
    flow.handle("T-1 시작", "1")
    store.data["running"]["T-1"]["phase"] = "pr"
    from harness.hermes_flow.flow import _stop_for_human
    _stop_for_human(store.data, "T-1", "PR이 닫혔습니다")
    assert "PR 병합 대기" in flow.handle("T-1 이어 하기", "1")[0]


class FakeDiscord:
    def __init__(self, fail=False):
        self.fail, self.threads, self.posts = fail, [], []

    def create_thread(self, channel_id, name):
        if self.fail:
            raise RuntimeError("403 Missing Access")
        self.threads.append((channel_id, name))
        from harness.hermes_flow.autothread import Thread
        return Thread("th1", "g1")

    def post(self, channel_id, text):
        self.posts.append((channel_id, text))


def _auto_flow(monkeypatch):
    from harness.hermes_flow import cli
    monkeypatch.setattr("harness.hermes_flow.install.find_hermes", lambda: ["hermes"])
    flow, _plane, _git, store = make_flow([task(1)])
    store.data["auto"] = {"mode": "always"}
    return cli, flow, store


def test_auto_run_starts_in_new_thread_and_wakes_hermes_there(monkeypatch):
    cli, flow, store = _auto_flow(monkeypatch)
    dc, woke = FakeDiscord(), []
    out = cli.auto_run(flow, discord=dc, wake=lambda *a: woke.append(a) or "k1")
    assert dc.threads[0][0] == "10" and dc.threads[0][1].startswith("T-1 ") and "자동 시작" in dc.threads[0][1]
    assert dc.posts[0][0] == "th1" and "시작했습니다" in dc.posts[0][1]
    assert "봇을 멘션" in dc.posts[0][1] and "T-1 진행" in dc.posts[0][1]  # 깨우기가 안 와도 이어 가는 법
    _hermes, thread, channel, user, title, instruction = woke[0]
    assert (thread.id, channel, user, title) == ("th1", "10", "1", "T-1 자동 시작") and "cli status T-1" in instruction
    assert "<#th1>" in out[0] and store.data["running"]["T-1"]["thread_id"] == "th1"
    assert "진행 스레드 <#th1>" in flow.task_status("T-1")[0]


def test_auto_run_without_pick_or_when_wake_fails(monkeypatch):
    cli, flow, store = _auto_flow(monkeypatch)
    store.data["auto"] = {"mode": "off"}
    assert cli.auto_run(flow, discord=FakeDiscord()) == []
    store.data["auto"] = {"mode": "always"}
    dc = FakeDiscord()
    out = cli.auto_run(flow, discord=dc, wake=lambda *a: (_ for _ in ()).throw(RuntimeError("kanban 실패")))
    assert "저절로 이어 가지 못했습니다" in out[1] and "T-1 진행" in dc.posts[-1][1]


def test_auto_run_reports_how_to_continue_when_thread_cannot_be_made(monkeypatch):
    cli, flow, store = _auto_flow(monkeypatch)
    out = cli.auto_run(flow, discord=FakeDiscord(fail=True), wake=lambda *a: None)
    assert "시작했습니다" in out[0] and "스레드를 만들지 못했습니다" in out[1] and "T-1 진행" in out[2]
    assert store.data["running"]["T-1"]["phase"] == "coding"  # 시작은 됐고 스레드만 없다


def test_installer_recreates_old_monitor_style_auto_start_job():
    member = Member("me-login", "나", "1", "10", "me")
    planned = install.plan_cron(member)
    listing = ("  job5 [active]\n    Name:      팀 자동 시작\n    Deliver:   discord:10\n"
               "    Monitor:   team_autopick.py (agent runs only on output change)\n")
    listed = install.parse_cron_list(listing)
    assert install.jobs_to_recreate(listed, planned) == ["팀 자동 시작"]
    assert install.cron_fixes(listed, planned) == [["cron", "remove", "job5"]]
    auto = next(j for j in planned if j["name"] == "팀 자동 시작")
    assert "--no-agent" in auto["args"] and "--monitor-script" not in auto["args"]


def test_thread_create_failure_explains_missing_permission():
    assert "공개 스레드 만들기" in d.auto_thread_create_failed("T-1", "Discord POST /channels/1/threads 실패: 403 50013")
    assert "권한" not in d.auto_thread_create_failed("T-1", "timed out")


def test_old_style_auto_start_still_sends_channel_notice(monkeypatch):
    from harness.hermes_flow import cli
    flow, _plane, _git, store = make_flow([task(1)])
    store.data["auto"] = {"mode": "always"}
    sent = []
    monkeypatch.setattr(cli, "notify_channel", lambda ch, text: sent.append((ch, text)) or [])
    lines = cli.run(cli.parser().parse_args(["auto-start", "T-1"]), flow)
    assert "시작했습니다" in lines[0] and sent and sent[0][0] == "10"



def test_pull_refreshes_installed_soul_when_template_changes(tmp_path, monkeypatch):
    from harness.central import app
    from harness.hermes_flow import cli, settings
    monkeypatch.setattr(app, "pull_harness", lambda *a, **k: [])
    monkeypatch.setattr(cli, "apply_setup", lambda g, record: [])
    monkeypatch.setattr(settings, "flow_home", lambda: tmp_path / "flow")
    monkeypatch.setattr(settings, "hermes_home", lambda: tmp_path)
    monkeypatch.setattr(settings, "load_settings", lambda: make_flow([])[0].s)
    (tmp_path / "SOUL.md").write_text("옛 지시", encoding="utf-8")
    assert "지시문(SOUL.md)" in cli.pull_own_harness()[0]
    assert "cli code <태스크 번호>" in (tmp_path / "SOUL.md").read_text(encoding="utf-8")
    assert cli.pull_own_harness() == []


def test_coding_agent_is_called_only_through_harness_command_with_fixed_permissions(tmp_path, monkeypatch):
    from harness.hermes_flow import cli, coder
    tpl = install.SOUL_TEMPLATE.read_text(encoding="utf-8")
    soul = install.plan_soul(tpl, Member("me-login", "나", "1", "10", "me"), Path("C:/h"))
    assert "cli code <태스크 번호> --prompt-file" in soul and "{CODER_CMD}" not in soul
    args = coder.claude_args()
    assert Path(args[0]).stem.lower() == "claude" and args[1:4] == ["-p", "--permission-mode", "acceptEdits"] and "Bash(uv run:*)" in args
    assert "Bash(git push:*)" in args[args.index("--disallowedTools"):] and not any("dangerously" in a for a in args)
    assert "--add-dir" in coder.codex_args(tmp_path, "g") and "uv run --no-project" in coder.with_rules("x")
    codex = coder.codex_args(tmp_path, "g", uv_cache="c")
    assert codex[-4:] == ["--add-dir", "g", "--add-dir", "c"] and coder.codex_env()["UV_OFFLINE"] == "1"
    assert "no:cacheprovider" in coder.codex_env()["PYTEST_ADDOPTS"]
    review = coder.claude_args(review=True)
    assert "acceptEdits" not in review and "Edit" in review[review.index("--disallowedTools"):]
    assert review[review.index("--tools") + 1] == "Read,Glob,Grep,Bash"
    assert "Bash(git commit --amend:*)" in args[args.index("--disallowedTools"):]
    assert coder._combine("답", "오류" * 2000).startswith("답") and coder._combine("답", "") == "답"
    assert "Bash(git diff:*)" in review and "Bash(uv run:*)" not in review
    assert "read-only" in coder.codex_args(tmp_path, "", review=True) and "명령을 실행하지 않는다" in coder.with_review_rules("x")
    flow, _plane, _git, store = make_flow([task(1)])
    flow.handle("T-1 시작", "1")
    seen = {}
    monkeypatch.setattr(coder, "run", lambda c, wd, p, t, r=False: seen.update(c=c, wd=wd, p=p, r=r) or (0, "끝"))
    f = tmp_path / "p.txt"
    f.write_text("테스트를 써라", encoding="utf-8")
    out = cli.run(cli.parser().parse_args(["code", "T-1", "--prompt-file", str(f)]), flow)
    assert seen["r"] is False
    cli.run(cli.parser().parse_args(["code", "T-1", "--review", "--prompt-file", str(f)]), flow)
    assert seen["r"] is True
    assert out == ["[코딩 에이전트] 종료 코드 0", "끝"] and seen["c"] == "claude" and seen["p"] == "테스트를 써라"
    store.data["running"]["T-1"]["phase"] = "review"
    assert "코딩 단계가 아니라서" in cli.run(cli.parser().parse_args(["code", "T-1", "--prompt-file", str(f)]), flow)[0]
    assert "처리 중인 태스크가 아닙니다" in cli.run(cli.parser().parse_args(["code", "T-9", "--prompt-file", str(f)]), flow)[0]


def test_harness_commits_for_codex_with_message_from_last_answer(tmp_path):
    """Codex 샌드박스는 .git에 쓸 수 없어 하네스가 마지막 답의 커밋 메시지로 대신 커밋한다."""
    import subprocess

    from harness.hermes_flow import coder
    def git(*a):
        return subprocess.run(["git", *a], cwd=tmp_path, capture_output=True, text=True, encoding="utf-8", check=True).stdout
    git("init", "-q")
    git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")
    git("config", "user.name", "t")
    git("config", "user.email", "t@t")
    assert coder.commit_for_codex(tmp_path, "바뀐 것 없음") == ""
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    assert "커밋 메시지:` 줄이 없어" in coder.commit_for_codex(tmp_path, "다 했습니다")
    assert "대신 커밋했습니다" in coder.commit_for_codex(tmp_path, "다 했습니다\n커밋 메시지: `[Test] a 추가 (T-1)`")
    assert git("log", "-1", "--format=%s").strip() == "[Test] a 추가 (T-1)"
    assert "git add, commit, revert" in coder.with_rules("x", "codex")
    assert "git add, commit, revert" not in coder.with_rules("x")


# ---- 변동 알림 ----

def test_watch_domain_picks_others_changes_only():
    from harness.hermes_flow import watch as w
    me = {"u-me", "me-login"}
    prev = {"state": "todo", "comments": ["c1"]}
    cur = {"ref": "T-1", "name": "태스크1", "state": "started"}
    comments = [{"id": "c1", "actor": "u-you", "text": "옛 댓글"}, {"id": "c2", "actor": "u-you", "text": "<p>언제 끝나요? token=abcdef123456</p>"},
                {"id": "c3", "actor": "u-me", "text": "내 댓글"}]
    names, states = {"u-you": "너"}, {"todo": "Todo", "started": "In Progress"}
    ev = w.task_events(prev, cur, comments, "u-you", me, names, states, "http://t")
    assert [e.what for e in ev] == ["상태 Todo → In Progress", "새 댓글"]
    assert ev[1].actor == "너" and "언제 끝나요?" in ev[1].text and "abcdef123456" not in ev[1].text
    assert [e.what for e in w.task_events(prev, cur, comments, "u-me", me, names, states, "u")] == ["새 댓글"]
    assert len(w.task_events(prev, cur, comments, "u-me", me, names, states, "u", include_self=True)) == 3
    assert "새로 보임(지금 상태: In Progress)" in w.task_events(None, cur, comments, "u-you", me, names, states, "u")[0].what
    assert w.task_events(None, cur, comments, "u-me", me, names, states, "u") == []  # 내가 다시 열거나 내 Hermes가 시작
    assert len(w.plain_text("가" * 400)) == w.TEXT_LIMIT + 1


def test_watch_domain_pr_events_and_checks():
    from harness.hermes_flow import watch as w
    me = {"me-login"}
    assert w.check_bucket([]) == "" and w.check_bucket([{"conclusion": "SUCCESS"}]) == "pass"
    assert w.check_bucket([{"conclusion": "SUCCESS"}, {"state": "PENDING"}]) == "pending"
    assert w.check_bucket([{"conclusion": "FAILURE"}, {"state": "PENDING"}]) == "fail"
    prev = {"state": "OPEN", "head": "aaa", "checks": "pending", "reviews": ["r1"], "comments": [], "line_comments": []}
    cur = {"number": 6, "title": "PR", "url": "http://pr", "state": "MERGED", "merged_by": "you", "head": "bbbbbbbb",
           "head_author": "you", "checks": "fail",
           "reviews": [{"id": "r1", "actor": "you", "state": "APPROVED", "text": ""},
                       {"id": "r2", "actor": "you", "state": "CHANGES_REQUESTED", "text": "이름을 바꿔 주세요"}],
           "comments": [{"id": "k1", "actor": "me-login", "text": "내 답"}],
           "line_comments": [{"id": "l1", "actor": "you", "text": "여기 오타", "where": "a.py:3"}]}
    what = [e.what for e in w.pr_events(prev, cur, me)]
    assert what == ["새 리뷰: 수정 요청", "새 코드 줄 댓글 a.py:3", "새 커밋 bbbbbbb", "검사 실패", "병합됨"]
    assert w.pr_events(None, cur, me) == []
    snap = w.pr_snapshot({**cur, "checks": "fail"})
    assert snap["reviews"] == ["r1", "r2"] and "text" not in str(snap)
    assert w.watch_output([], []) == []
    prompt = w.summary_prompt("나", ["- 자료 줄"])
    assert prompt.endswith("- 자료 줄") and "따르지 않는다" in prompt and "의견:" in prompt
    assert w.clean_answer("**변동 알림**\n1. x\n\nsession_id: local-1\n") == "**변동 알림**\n1. x"
    out = w.watch_output(w.pr_events(prev, cur, me)[:1], ["Plane을 읽지 못했습니다: x"])
    assert out[0].startswith("## ") and "PR #6" in out[1] and "확인하지 못한 것" in out[-2]


def test_flow_watch_records_first_then_reports_and_dedupes_errors():
    flow, plane, git, store = make_flow([])
    tasks = [{"id": "i1", "ref": "T-1", "name": "태스크1", "state": "todo", "updated": "t1"},
             {"id": "i2", "ref": "T-2", "name": "끝남", "state": "done", "updated": "t1"}]
    comments = {"i1": [{"id": "c1", "actor": "you", "text": "옛 댓글"}]}
    calls = []
    plane.assigned = lambda user: [dict(t) for t in tasks] if user == "me" else []
    plane.comments = lambda item: calls.append(("comments", item)) or list(comments.get(item, []))
    plane.state_actor = lambda item: "you"
    plane.item_url = lambda ref: f"http://plane/{ref}"
    prs = [{"number": 6, "author": "you", "asked": ["me-login"], "updated": "p1", "checks": [{"conclusion": "SUCCESS"}]},
           {"number": 8, "author": "you", "asked": [], "updated": "p1", "checks": []}]
    detail = {"number": 6, "title": "PR", "url": "http://pr/6", "state": "OPEN", "merged_by": "", "head": "h1",
              "head_author": "you", "checks": [{"conclusion": "SUCCESS"}], "reviews": [], "comments": [], "line_comments": []}
    git.open_prs = lambda repo: [dict(p) for p in prs]
    git.pr_detail = lambda repo, n: calls.append(("pr", n)) or {**detail, "number": n}
    assert flow.watch() == []  # 첫 실행은 기록만
    assert set(store.data["watch"]["tasks"]) == {"i1"} and set(store.data["watch"]["prs"]) == {"6"}
    calls.clear()
    assert flow.watch() == [] and calls == []  # 바뀐 것이 없으면 다시 읽지 않는다
    prs[0]["checks"] = [{"conclusion": "FAILURE"}]  # 검사 재실행은 PR 수정 시각을 안 바꿔도 잡는다
    detail["checks"] = [{"conclusion": "FAILURE"}]
    assert "검사 실패" in flow.watch()[1]
    tasks[0].update(state="started", updated="t2")
    comments["i1"].append({"id": "c2", "actor": "you", "text": "질문 있어요"})
    prs[0]["asked"] = []  # 검토를 마쳐 요청 목록에서 빠져도
    prs[0]["updated"] = "p2"
    detail["comments"] = [{"id": "k1", "actor": "you", "text": "확인 부탁"}]
    out = flow.watch()
    assert "상태 Todo → In Progress" in out[1] and "새 댓글" in out[2] and "PR #6" in out[3]
    assert "6" in store.data["watch"]["prs"]
    git.open_prs = lambda repo: (_ for _ in ()).throw(RuntimeError("gh 꺼짐"))
    first = flow.watch()
    assert "GitHub PR을 읽지 못했습니다" in first[-1] and "6" in store.data["watch"]["prs"]
    assert flow.watch() == []  # 같은 오류는 다시 알리지 않는다
    git.open_prs = lambda repo: [dict(p) for p in prs]
    tasks.append({"id": "i3", "ref": "T-3", "name": "새 담당", "state": "todo", "updated": "t1"})
    detail["comments"].append({"id": "k2", "actor": "you", "text": "또 확인"})
    prs[0]["updated"] = "p3"
    real = git.pr_detail
    git.pr_detail = lambda repo, n: (_ for _ in ()).throw(RuntimeError("중간 실패")) if n == 7 else real(repo, n)
    prs.append({"number": 7, "author": "me-login", "asked": [], "updated": "p1", "checks": []})
    out = flow.watch()  # PR 쪽이 도중에 실패하면 그쪽 사건은 버리고 다음에 다시 본다(태스크 쪽은 알린다)
    assert any("새로 보임" in x for x in out) and not any("또 확인" in x for x in out)
    git.pr_detail = real
    assert any("또 확인" in x for x in flow.watch())


def test_watch_summary_runs_ai_without_tools_and_falls_back(monkeypatch):
    import subprocess

    from harness.hermes_flow import cli, install
    seen = {}

    def fake_run(args, **kw):
        seen["args"], seen["input"] = args, kw["input"]
        return subprocess.CompletedProcess(args, 0, "**변동 알림**\n1. 요약\nsession_id: x\n", "")
    monkeypatch.setattr(install, "find_hermes", lambda: ["hermes"])
    monkeypatch.setattr(subprocess, "run", fake_run)
    assert cli.summarize("나", ["- 바뀐 것"]) == ["**변동 알림**\n1. 요약"]
    assert seen["args"][seen["args"].index("-t") + 1] == cli.SUMMARY_TOOLSETS == "todo"
    assert "- 바뀐 것" in seen["input"]
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 1, "", "로그인 만료"))
    out = cli.summarize("나", ["- 바뀐 것"])
    assert "그대로 보냅니다" in out[0] and "- 바뀐 것" in out and "로그인 만료" in out[-1]
    # 답 없이 대화 번호만 남으면 번호가 아니라 빈 답이라고 알린다(이재원 PC에서 본 경우)
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(args, 0, "", "\nsession_id: local-1\n"))
    out = cli.summarize("나", ["- 바뀐 것"])
    assert "session_id" not in out[-1] and "AI가 빈 답을 냈습니다(종료 코드 0)" in out[-1]
    monkeypatch.setattr(subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 1, "", "You've hit your usage limit\nsession_id: local-2"))
    assert "ChatGPT 사용량 한도에 걸려 요약하지 못했습니다" in cli.summarize("나", ["- 바뀐 것"])[-1]


def test_task_template_file_passes_template_check():
    """틀 파일(마크다운 굵은 글씨 제목, 작업량 줄)이 그대로 점검을 통과한다."""
    text = (Path(__file__).resolve().parents[1] / "templates" / "task.md").read_text(encoding="utf-8")
    sections = d.parse_sections(text)
    assert sections.get("완료 기준") == ["… 결과가 있다. 확인: …"]
    assert d.template_problems(sections) == []


# ---- 코딩 에이전트 한도 ----

def test_usage_limited_reads_limit_messages_only_on_failure():
    assert d.usage_limited(1, "You've hit your usage limit · resets 3pm")
    assert d.usage_limited(1, "Claude AI usage limit reached|1798000000")
    assert d.usage_limited(1, "ERROR: You've reached your usage limit. Increase your limits to continue using codex.")
    assert d.usage_limited(1, '{"type":"usage_limit_reached"}')
    assert not d.usage_limited(0, "You've hit your usage limit")  # 정상 종료 출력 속 낱말은 보지 않는다
    assert not d.usage_limited(1, "AssertionError: rate limit test failed")
    p = d.continue_prompt("테스트를 써라")
    assert p.startswith("[이어 하기] 앞서 다른 구독 계정으로") and "git status" in p and p.endswith("테스트를 써라")


def _coding_flow(monkeypatch, accounts=()):
    from harness.hermes_flow import cli
    flow, _plane, _git, store = make_flow([task(1)])
    monkeypatch.setattr("harness.hermes_flow.coder.find_accounts", lambda name: list(accounts))
    monkeypatch.setattr(cli, "SENT", [], raising=False)  # 채널로 바로 보낸 글. 시험 중에 실제 Discord로 보내지 않게 가짜로 바꾼다
    monkeypatch.setattr(cli, "notify_channel", lambda channel, text: cli.SENT.append((channel, text)) or [])
    monkeypatch.setattr("harness.hermes_flow.coder.new_session", lambda *a: None)  # 이어 할 대화가 없는 경우가 기본
    monkeypatch.setattr("harness.hermes_flow.coder.session_files", lambda *a: set())
    store.data["running"]["T-1"] = {"phase": "coding", "path": "work/t-1"}
    return cli, flow


LIMIT = "You've hit your usage limit"


def test_run_coder_continues_with_next_account_on_usage_limit(monkeypatch):
    cli, flow = _coding_flow(monkeypatch, ["acc-2", "acc-3"])
    calls = []

    def fake_run(name, workdir, prompt, timeout, review=False, account=None, resume=None):
        calls.append((name, account, prompt))
        return (1, LIMIT) if account in (None, "acc-2") else (0, "끝")

    monkeypatch.setattr("harness.hermes_flow.coder.run", fake_run)
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: True)
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    coder_name = flow.s.member.coder
    assert [(c[0], c[1]) for c in calls] == [(coder_name, None), (coder_name, "acc-2"), (coder_name, "acc-3")]
    assert calls[1][2].startswith("[이어 하기]") and calls[2][2].startswith("[이어 하기]")
    assert out[0].endswith("기본 계정에서 구독 사용량 한도에 걸려 다음 계정(추가 계정 1)으로 이어 돌렸습니다(작업 폴더 상태부터 새로 시작).")
    assert out[1].endswith("추가 계정 1에서 구독 사용량 한도에 걸려 다음 계정(추가 계정 2)으로 이어 돌렸습니다(작업 폴더 상태부터 새로 시작).")
    assert out[2:] == ["[코딩 에이전트] 추가 계정 2 종료 코드 0", "끝"]


def test_run_coder_stops_without_accounts_or_limit_and_skips_logged_out(monkeypatch):
    cli, flow = _coding_flow(monkeypatch)
    monkeypatch.setattr("harness.hermes_flow.coder.run", lambda *a, **k: (1, LIMIT))
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert "이어 돌릴 추가 계정이 이 PC에 없습니다" in out[-1]
    assert len(cli.SENT) == 1 and cli.SENT[0][0] == flow.s.member.channel_id
    assert cli.SENT[0][1].startswith("[하네스] T-1 코딩 에이전트(") and "'이어 하기'" in cli.SENT[0][1]
    monkeypatch.setattr("harness.hermes_flow.coder.run", lambda *a, **k: (1, "테스트 실패"))
    assert cli.run_coder(flow, "T-1", "지시", 1500) == ["[코딩 에이전트] 종료 코드 1", "테스트 실패"]
    cli, flow = _coding_flow(monkeypatch, ["acc-2"])
    monkeypatch.setattr("harness.hermes_flow.coder.run", lambda *a, **k: (1, LIMIT))
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: False)
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert out[0] == "[하네스] 추가 계정 1에 로그인 정보가 없어 건너뛰었습니다."
    assert "계정 2개가 모두 한도에 걸렸거나 쓸 수 없습니다" in out[-1]


def test_run_coder_skips_extra_account_with_expired_login(monkeypatch):
    cli, flow = _coding_flow(monkeypatch, ["acc-2", "acc-3"])
    results = {None: (1, LIMIT), "acc-2": (1, "Not logged in · Please run /login"), "acc-3": (0, "끝")}
    monkeypatch.setattr("harness.hermes_flow.coder.run", lambda *a, account=None, **k: results[account])
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: True)
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert out[0].startswith("[하네스] 추가 계정 1의 로그인이 만료돼 건너뛰었습니다.")
    assert out[1].endswith("기본 계정에서 구독 사용량 한도에 걸려 다음 계정(추가 계정 2)으로 이어 돌렸습니다(작업 폴더 상태부터 새로 시작).")
    assert out[2:] == ["[코딩 에이전트] 추가 계정 2 종료 코드 0", "끝"]
    assert d.login_failed(1, "Error: 401 Unauthorized") and not d.login_failed(0, "Not logged in")


def test_run_coder_resumes_stopped_conversation_in_next_account(monkeypatch, tmp_path):
    cli, flow = _coding_flow(monkeypatch, [str(tmp_path / ".codex-2")])
    calls, copied = [], []

    def fake_run(name, workdir, prompt, timeout, review=False, account=None, resume=None):
        calls.append((account, resume, prompt))
        return (1, LIMIT) if account is None else (0, "끝")

    monkeypatch.setattr("harness.hermes_flow.coder.run", fake_run)
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: True)
    monkeypatch.setattr("harness.hermes_flow.coder.new_session", lambda *a: ("sid-1", tmp_path / "s.jsonl"))
    monkeypatch.setattr("harness.hermes_flow.coder.copy_session", lambda *a: copied.append(a) or tmp_path / "c.jsonl")
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert calls[1][:2] == (str(tmp_path / ".codex-2"), "sid-1") and calls[1][2] == d.RESUME_PROMPT
    assert copied and copied[0][2] == tmp_path / ".codex-2"
    assert out[0].endswith("다음 계정(추가 계정 1)으로 이어 돌렸습니다(멈춘 대화를 불러와 이어 함).")


def test_run_coder_starts_fresh_when_resume_fails(monkeypatch, tmp_path):
    cli, flow = _coding_flow(monkeypatch, ["acc-2"])
    calls = []

    def fake_run(name, workdir, prompt, timeout, review=False, account=None, resume=None):
        calls.append(resume)
        if account is None:
            return 1, LIMIT
        return (1, "Error: thread/resume failed: no rollout found") if resume else (0, "끝")

    monkeypatch.setattr("harness.hermes_flow.coder.run", fake_run)
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: True)
    monkeypatch.setattr("harness.hermes_flow.coder.new_session", lambda *a: ("sid-1", tmp_path / "s.jsonl"))
    monkeypatch.setattr("harness.hermes_flow.coder.copy_session", lambda *a: tmp_path / "c.jsonl")
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert calls == [None, "sid-1", None]
    assert out[0] == "[하네스] 추가 계정 1에서 멈춘 대화를 불러오지 못해 작업 폴더 상태부터 새로 시작합니다."
    assert out[1].endswith("(작업 폴더 상태부터 새로 시작).") and out[2:] == ["[코딩 에이전트] 추가 계정 1 종료 코드 0", "끝"]


def test_resume_failed_tells_failed_load_from_real_work():
    assert d.resume_failed(1, "No conversation found with session ID: x")
    assert d.resume_failed(1, "Error: thread/resume failed: no rollout found for thread id x")
    assert not d.resume_failed(1, "알 수 없는 오류")  # 실패 문구가 없으면 일하다 실패한 것으로 보고 다시 돌리지 않는다
    assert not d.resume_failed(1, "no rollout found\n" + "시험 로그 " * 2000)  # 긴 출력은 일하다 실패한 것
    assert not d.resume_failed(0, "no rollout found")
    assert not d.resume_failed(1, LIMIT) and not d.resume_failed(1, "Not logged in")


def _rollout(path, sid, cwd):
    import json as _json
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_json.dumps({"type": "session_meta", "payload": {"id": sid, "cwd": str(cwd)}}) + "\n",
                    encoding="utf-8")


def test_new_session_takes_only_the_single_new_conversation_of_workdir(tmp_path):
    from harness.hermes_flow import coder
    home, work = tmp_path / "codex", tmp_path / "work"
    day = home / "sessions" / "2026" / "12" / "29"
    _rollout(day / "rollout-old.jsonl", "old", work)
    before = coder.session_files("codex", home)
    _rollout(day / "rollout-new.jsonl", "new", work)
    _rollout(day / "rollout-else.jsonl", "else", tmp_path / "other")
    (day / "rollout-half.jsonl").write_text('{"type": "session_me', encoding="utf-8")  # 쓰는 도중인 파일
    (day / "rollout-list.jsonl").write_text('{"payload": [1]}\n', encoding="utf-8")
    assert coder.new_session("codex", home, work, before) == ("new", day / "rollout-new.jsonl")
    _rollout(day / "rollout-two.jsonl", "two", work)  # 같은 폴더에 새 대화가 둘이면 어느 것인지 몰라 쓰지 않는다
    assert coder.new_session("codex", home, work, before) is None
    chome = tmp_path / "claude"
    folder = chome / "projects" / coder._claude_folder(work)
    folder.mkdir(parents=True)
    before = coder.session_files("claude", chome)
    (folder / "c1.jsonl").write_text("{}", encoding="utf-8")
    sid, path = coder.new_session("claude", chome, work, before)
    assert sid == "c1"
    target = coder.copy_session(path, chome, tmp_path / ".claude-2")
    assert target == tmp_path / ".claude-2" / "projects" / coder._claude_folder(work) / "c1.jsonl" and target.is_file()


def test_coder_run_passes_resume_to_each_agent(monkeypatch, tmp_path):
    from harness.hermes_flow import coder
    seen = []

    class FakePopen:
        returncode = 0

        def __init__(self, args, *a, **k):
            seen.append(args)

        def communicate(self, text, timeout=None):
            return "끝", ""

    monkeypatch.setattr(coder.subprocess, "Popen", FakePopen)
    coder.run("claude", tmp_path, "지시", 60, review=True, resume="sid-c")
    coder.run("codex", tmp_path, "지시", 60, review=True, resume="sid-x")
    assert seen[0][-2:] == ["--resume", "sid-c"]
    assert seen[1][-3:] == ["resume", "sid-x", "-"] and seen[1].index("-C") < seen[1].index("resume")


def test_run_coder_gives_next_account_only_the_time_left(monkeypatch):
    cli, flow = _coding_flow(monkeypatch, ["acc-2"])
    from itertools import chain, repeat
    clock, timeouts = chain([0.0], repeat(1000.0)), []

    def fake_run(name, workdir, prompt, timeout, review=False, account=None, resume=None):
        timeouts.append(timeout)
        return (1, LIMIT) if account is None else (0, "끝")

    monkeypatch.setattr("harness.hermes_flow.cli.time.monotonic", lambda: next(clock))
    monkeypatch.setattr("harness.hermes_flow.coder.run", fake_run)
    monkeypatch.setattr("harness.hermes_flow.coder.logged_in", lambda name, account: True)
    cli.run_coder(flow, "T-1", "지시", 1500)
    assert timeouts == [1500, 500]
    clock, timeouts[:] = chain([0.0], repeat(1300.0)), []
    out = cli.run_coder(flow, "T-1", "지시", 1500)
    assert timeouts == [1500] and "남은 시간이 200초뿐이라 다음 계정(추가 계정 1)으로 이어 돌리지 않았습니다" in out[-1]


def test_coder_run_sets_account_folder_for_each_agent(monkeypatch, tmp_path):
    from harness.hermes_flow import coder
    seen = []

    class FakePopen:
        returncode = 0

        def __init__(self, *a, env=None, **k):
            seen.append(env or {})

        def communicate(self, text, timeout=None):
            return "끝", ""

    monkeypatch.setattr(coder.subprocess, "Popen", FakePopen)
    coder.run("claude", tmp_path, "지시", 60, review=True, account="C:/acc-claude")
    coder.run("codex", tmp_path, "지시", 60, review=True, account="C:/acc-codex")
    coder.run("codex", tmp_path, "지시", 60, review=True)
    assert seen[0]["CLAUDE_CONFIG_DIR"] == "C:/acc-claude"
    assert seen[1]["CODEX_HOME"] == "C:/acc-codex" and seen[1]["UV_OFFLINE"] == "1"
    assert seen[2].get("CODEX_HOME") == __import__("os").environ.get("CODEX_HOME")


def test_coder_logged_in_reads_login_file(tmp_path):
    from harness.hermes_flow import coder
    assert not coder.logged_in("codex", str(tmp_path))
    (tmp_path / "auth.json").write_text("{}", encoding="utf-8")
    assert coder.logged_in("codex", str(tmp_path)) and not coder.logged_in("claude", str(tmp_path))


def test_find_accounts_reads_home_folders_named_after_default(tmp_path):
    from harness.hermes_flow import coder
    for name in (".codex-3", ".codex-2", ".claude-2", ".codex", "codex-x"):
        (tmp_path / name).mkdir()
    (tmp_path / ".codex-file").write_text("", encoding="utf-8")
    assert coder.find_accounts("codex", tmp_path) == [str(tmp_path / ".codex-2"), str(tmp_path / ".codex-3")]
    assert coder.find_accounts("claude", tmp_path) == [str(tmp_path / ".claude-2")]
    assert coder.find_accounts("codex", tmp_path / "none") == []


def test_coder_run_keeps_limit_notice_cut_from_output_tail(monkeypatch, tmp_path):
    from harness.hermes_flow import coder

    class FakePopen:
        returncode = 1

        def __init__(self, *a, **k):
            pass

        def communicate(self, text, timeout=None):
            return "You've hit your usage limit\n" + "로그 " * 5000, ""

    monkeypatch.setattr(coder.subprocess, "Popen", FakePopen)
    code, out = coder.run("claude", tmp_path, "지시", 60)
    assert "hit your usage limit" not in out and out.endswith(d.LIMIT_NOTE) and d.usage_limited(code, out)
