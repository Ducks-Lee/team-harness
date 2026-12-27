"""중앙 Hermes 흐름: 가짜 Plane·gh와 실제 git 저장소, WBS 읽기, 예약 작업 명령."""
import subprocess
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from harness.hermes_flow.domain import record_html
from harness.hermes_flow.settings import Member, Team

from harness.central import domain as d
from harness.central import hermes_jobs
from harness.central.app import Central, Ports
from harness.central.infra import CentralSettings, Git, to_pr
from harness.central.wbs import markdown_rows, read_rows

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=KST)


class FakePlane:
    def __init__(self, items, blocked=None, fail_after=None):
        self.items = list(items)
        self.blocked = blocked or {}
        self.created = []
        self.fail_after = fail_after

    def all_items(self):
        return list(self.items)

    def blocked_by(self, item_id):
        return self.blocked.get(item_id, [])

    def create_task(self, name, description_html, assignees, target_date, priority):
        if self.fail_after is not None and len(self.created) >= self.fail_after:
            raise RuntimeError("HTTP 500")
        self.created.append((name, assignees, target_date, priority))
        return f"T-{100 + len(self.created)}"


class FakeGh:
    def __init__(self, prs=(), diffs=None):
        self.prs = list(prs)
        self.diffs = diffs or {}

    def open_prs(self):
        return list(self.prs)

    def diff(self, n):
        return self.diffs.get(n, "")


class FakeGit:
    def __init__(self, head="h" * 40, changed=None):
        self._head = head
        self.changed = changed or {}

    def fetch(self, branch):
        return self._head

    def known(self, sha):
        return sha in self.changed

    def changed_files(self, old, new):
        return self.changed.get(old, [])


def team():
    return Team("https://plane", "ws", "p", "T", "dev", "planner-id",
                {"kim": Member("kim", "김", "d-kim", "c-kim", "u-kim"),
                 "oh": Member("oh", "오재석", "d-oh", "c-oh", "u-oh")})


def central(tmp_path, plane, gh=None, team_git=None, **kw):
    s = CentralSettings(team(), tmp_path / "repo", tmp_path / "harness", tmp_path / "home", "c-plan", "c-notice")
    now = kw.get("now", NOW)
    ports = Ports(plane, team_git or FakeGit(), kw.get("harness_git"), gh or FakeGh(), kw.get("read_wbs"))
    return Central(s, ports, now=lambda: now)


def beat(who, at, running, rules=""):
    rec = {"kind": "heartbeat", "who": who, "at": at.isoformat(), "running": running}
    if rules:
        rec["rules_commit"] = rules
    return d.Item("b-" + who, "T-90", f"[생존 신호] {who}", "started", description_html=record_html(rec))


# ---- 아침 브리핑 ----

def test_briefing_collects_all_sections(tmp_path):
    items = [d.Item("1", "T-1", "끝난 일", "completed", completed_at=datetime(2026, 12, 21, 5, tzinfo=KST)),
             beat("kim", NOW - timedelta(hours=3), ["T-2"], rules="a" * 40)]
    gh = FakeGh([d.PullRequest(9, "기능", "u9", reviewers=("oh",), created_at=NOW - timedelta(days=1))])
    c = central(tmp_path, FakePlane(items), gh, FakeGit(changed={"a" * 40: ["web/AGENTS.md", "web/app.py"]}))
    lines = c.briefing()
    assert "- T-1 끝난 일" in lines
    assert "- 김 PC 신호 끊김(마지막 12-22 06:00): T-2" in lines
    assert "- #9 기능 (검토자 오재석, 1일째) u9" in lines
    assert "- 김: 규칙 aaaaaaa 기준, 그 뒤 바뀐 규칙 1개" in lines


def test_briefing_without_rule_commit_marks_unknown(tmp_path):
    c = central(tmp_path, FakePlane([beat("kim", NOW, [])]))
    assert "- 확인할 수 없음(생존 신호에 규칙 판 정보가 없습니다)" in c.briefing()


# ---- 기한 독려 ----

def test_nudge_once_a_day_per_member(tmp_path):
    items = [d.Item("1", "T-1", "늦은 일", "started", "In Progress", "2026-12-20", assignees=("u-kim",)),
             d.Item("7", "T-7", "선행", "started")]
    plane = FakePlane(items, blocked={"1": ["7"]})
    c = central(tmp_path, plane)
    lines = c.nudge("kim")
    assert lines[0] == "<@d-kim> 기한이 지난 태스크 1개" and "선행 태스크 T-7 미완료" in lines[1]
    assert c.nudge("kim") == []
    assert c.nudge("oh") == []
    tomorrow = central(tmp_path, plane, now=NOW + timedelta(days=1))
    assert tomorrow.nudge("kim")


def test_nudge_unknown_member_fails(tmp_path):
    with pytest.raises(ValueError):
        central(tmp_path, FakePlane([])).nudge("nobody")


# ---- 사전 점검 ----

def test_precheck_first_run_silent_then_reports_changes(tmp_path):
    t1 = d.Item("1", "T-1", "기존", "started", description_html="<h2>목표</h2><p>x</p>")
    plane = FakePlane([t1])
    c = central(tmp_path, plane)
    assert c.precheck() == []
    assert c.precheck() == []
    t2 = d.Item("2", "T-2", "새 태스크", "unstarted", description_html="<h2>완료 기준</h2><p>- 응답 200</p>")
    plane.items = [t1, t2]
    lines = c.precheck()
    assert lines[0] == d.PRECHECK_INSTRUCTION and "새로 생기거나 바뀐 태스크 1개" in lines
    assert "### T-2 새 태스크" in lines
    assert c.precheck() == []


def test_precheck_rebaselines_old_record_silently(tmp_path):
    """예전 기록(설명 전체로 만든 값)만 있으면 열린 태스크를 모두 다시 알리지 않고 조용히 새로 적는다."""
    t1 = d.Item("1", "T-1", "기존", "started", description_html="<h2>완료 기준</h2><p>- 응답 200</p>")
    plane = FakePlane([t1])
    c = central(tmp_path, plane)
    with c.file("precheck").editing() as rec:
        rec["seen"] = {"1": "old-hash"}
    assert c.precheck() == []
    with c.file("precheck").editing() as rec:
        assert "seen" not in rec and "1" in rec["checked"]
    plane.items = [d.Item("1", "T-1", "제목만 바꿈", "started", description_html=t1.description_html)]
    assert c.precheck() == []


# ---- WBS 초안과 등록 ----

ROWS = [{"번호": "7주-백엔드-01", "작업명": "응답 캐시", "담당": "오재석", "주차": "7", "마감일": date(2026, 12, 28),
         "선행 작업": "6주-백엔드-05", "결과물·완료 기준": "두 번째 응답 50ms 이하", "우선순위": "높음"},
        {"번호": "6주-백엔드-05", "작업명": "이미 있음", "담당": "오재석", "주차": "6"}]


def test_drafts_then_register_by_planner_only_once(tmp_path):
    plane = FakePlane([d.Item("1", "T-304", "[6주-백엔드-05] 분류 검토", "completed")])
    c = central(tmp_path, plane, read_wbs=lambda p: ROWS)
    lines = c.drafts(tmp_path / "wbs.xlsx")
    bid = lines[0].split("묶음 ")[1].rstrip(")")
    assert lines[0] == f"태스크 초안 1개 (묶음 {bid})"
    assert c.register(bid, "someone")[0].startswith("등록하지 않았습니다: 등록 승인은 기획자만")
    out = c.register(bid, "planner-id")
    assert out[0] == f"묶음 {bid}의 태스크 1개를 등록했습니다: T-101"
    assert plane.created == [("[7주-백엔드-01] 응답 캐시", ["u-oh"], "2026-12-28", "high")]
    assert "이미 등록했습니다" in c.register(bid, "planner-id")[0]


def test_register_refuses_edited_batch(tmp_path):
    c = central(tmp_path, FakePlane([]), read_wbs=lambda p: ROWS[:1])
    bid = c.drafts(tmp_path / "w.md")[0].split("묶음 ")[1].rstrip(")")
    f = c.file(f"drafts/{bid}")
    data = f.read()
    data["drafts"][0]["name"] = "몰래 바꿈"
    f.write(data)
    assert "내용이 보낸 뒤 바뀌었습니다" in c.register(bid, "planner-id")[0]


def test_register_partial_failure_records_created(tmp_path):
    rows = [dict(ROWS[0], 번호=f"7주-백엔드-0{i}") for i in range(1, 4)]
    plane = FakePlane([], fail_after=1)
    c = central(tmp_path, plane, read_wbs=lambda p: rows)
    bid = c.drafts(tmp_path / "w.md")[0].split("묶음 ")[1].rstrip(")")
    out = c.register(bid, "planner-id")
    assert "중간에 멈췄습니다" in out[0] and "T-101" in out[0]
    assert "이미 등록했습니다: T-101" in c.register(bid, "planner-id")[0]


def test_drafts_empty_when_nothing_new(tmp_path):
    plane = FakePlane([d.Item("1", "T-1", "[7주-백엔드-01] x"), d.Item("2", "T-2", "[6주-백엔드-05] y")])
    assert central(tmp_path, plane, read_wbs=lambda p: ROWS).drafts(tmp_path / "w.md") == []


# ---- 규칙 PR ----

def test_rule_pr_notice_once_per_pr(tmp_path):
    pr = d.PullRequest(12, "규칙", "u12", author="kim", files=("harness/AGENTS.md",), head="s1")
    diff = "diff --git a/harness/AGENTS.md b/harness/AGENTS.md\n+++ b/harness/AGENTS.md\n+새 줄\n"
    c = central(tmp_path, FakePlane([]), FakeGh([pr], {12: diff}))
    lines = c.rule_pr_notice()
    assert lines[0] == "규칙 파일을 바꾸는 PR이 열렸습니다: #12 규칙 (김) u12"
    assert lines[-1] == "  harness/AGENTS.md: +새 줄"
    assert c.rule_pr_notice() == []


def test_to_pr_reads_gh_json():
    p = to_pr({"number": 3, "title": "t", "url": "u", "author": {"login": "kim"}, "isDraft": False,
               "reviewRequests": [{"login": "oh"}, {"name": "team-a"}], "createdAt": "2026-12-20T01:00:00Z",
               "files": [{"path": "a.py"}], "headRefOid": "abc"})
    assert p.reviewers == ("oh", "team-a") and p.files == ("a.py",) and p.created_at.year == 2026


# ---- 실제 git 저장소: 하네스 받기, 질문 봇 지식 ----

def git(path, *args):
    return subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True, text=True).stdout


def make_remote(tmp_path):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    work = tmp_path / "seed"
    git(tmp_path, "clone", "-q", str(origin), str(work))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        git(work, "config", k, v)
    (work / "VERSION").write_text("1.0\n")
    (work / "harness").mkdir()
    (work / "harness" / "AGENTS.md").write_text("# 규칙\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "init")
    git(work, "push", "-q", "origin", "HEAD:main")
    local = tmp_path / "local"
    git(tmp_path, "clone", "-q", str(origin), str(local))
    for k, v in (("user.email", "t@t"), ("user.name", "t")):
        git(local, "config", k, v)
    return work, local


def push_change(work, path, text, version=None):
    p = work / path
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    if version:
        (work / "VERSION").write_text(version + "\n")
    git(work, "add", "-A")
    git(work, "commit", "-qm", "change")
    git(work, "push", "-q", "origin", "HEAD:main")


def test_pull_harness_fast_forward_and_quiet_when_current(tmp_path):
    work, local = make_remote(tmp_path)
    c = central(tmp_path, FakePlane([]), harness_git=Git(local))
    assert c.pull_harness() == []
    push_change(work, "harness/roles.json", "{}", version="1.1")
    lines = c.pull_harness()
    assert lines[0].startswith("하네스를 받았습니다: 판 1.0 → 1.1")
    assert lines[1] == "바뀐 설정 파일: harness/roles.json"
    assert (local / "harness" / "roles.json").is_file()


def test_pull_harness_takes_only_tested_branch_and_can_wait_before_merge(tmp_path):
    from harness.central.app import pull_harness
    work, local = make_remote(tmp_path)
    push_change(work, "harness/hermes_flow/install.py", "# 새 설치\n", version="1.2")
    git(work, "push", "-q", "origin", "HEAD:stable")
    assert pull_harness(Git(local), "main", "stable", may_merge=lambda: False) == []  # 받는 사이 태스크가 시작됨
    lines = pull_harness(Git(local), "main", "stable", setup_handled=True)
    assert lines == [lines[0]] and lines[0].startswith("하네스를 받았습니다: 판 1.0 → 1.2")  # 설치 안내는 부르는 쪽 몫
    push_change(work, "README.md", "x", version="1.3")  # 시험을 통과하기 전(main에만 있음)에는 받지 않는다
    assert pull_harness(Git(local), "main", "stable") == []
    git(work, "push", "-q", "origin", "HEAD:stable")
    assert pull_harness(Git(local), "main", "stable")[0].startswith("하네스를 받았습니다: 판 1.2 → 1.3")


def test_pull_harness_refuses_dirty_or_diverged(tmp_path):
    work, local = make_remote(tmp_path)
    c = central(tmp_path, FakePlane([]), harness_git=Git(local))
    (local / "VERSION").write_text("손댐\n")
    assert c.pull_harness()[0].startswith("하네스 저장소에 커밋하지 않은 변경")
    git(local, "checkout", "-q", "VERSION")
    (local / "mine.txt").write_text("x")
    git(local, "add", "-A")
    git(local, "commit", "-qm", "local")
    push_change(work, "other.txt", "y")
    assert "fast-forward 불가" in c.pull_harness()[0]


def test_refresh_knowledge_writes_skill_only_when_changed(tmp_path):
    work, local = make_remote(tmp_path)
    git(tmp_path, "-C", str(local), "branch", "-q", "dev")  # 기준 브랜치 이름 맞추기
    git(work, "push", "-q", "origin", "HEAD:dev")
    s = CentralSettings(team(), local, local, tmp_path / "home", qa_skill_dir=tmp_path / "skill",
                        knowledge_files=["harness/AGENTS.md", "harness/없는파일.md"])
    push_change(work, "web/AGENTS.md", "# 웹 규칙\n")
    git(work, "push", "-q", "origin", "HEAD:dev")
    c = Central(s, Ports(FakePlane([]), Git(local), None, FakeGh()), now=lambda: NOW)
    assert c.refresh_knowledge() == []
    text = (tmp_path / "skill" / "SKILL.md").read_text(encoding="utf-8")
    assert "## harness/AGENTS.md" in text and "## web/AGENTS.md" in text and "없는파일" not in text
    before = (tmp_path / "skill" / "SKILL.md").stat().st_mtime_ns
    c.refresh_knowledge()
    assert (tmp_path / "skill" / "SKILL.md").stat().st_mtime_ns == before


# ---- WBS 읽기 ----

def test_markdown_rows_with_dates():
    text = "| 번호 | 작업명 | 마감일 |\n|---|---|---|\n| 7주-PM-01 | 정리 | 2026-12-28 |\n"
    assert markdown_rows(text) == [{"번호": "7주-PM-01", "작업명": "정리", "마감일": date(2026, 12, 28)}]


@pytest.mark.parametrize("pr,serial", [("", "46384"), ('<workbookPr date1904="1"/>', str(46384 - 1462))])
def test_xlsx_rows_shared_strings_and_serial_dates(tmp_path, pr, serial):
    path = tmp_path / "wbs.xlsx"
    m = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
    r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("xl/workbook.xml", f'<workbook xmlns="{m}" xmlns:r="{r}">{pr}<sheets>'
                   f'<sheet name="안내" sheetId="1" r:id="rId1"/><sheet name="WBS" sheetId="2" r:id="rId2"/>'
                   f'</sheets></workbook>')
        z.writestr("xl/_rels/workbook.xml.rels",
                   '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                   '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                   '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
        z.writestr("xl/sharedStrings.xml", f'<sst xmlns="{m}"><si><t>번호</t></si><si><t>마감일</t></si>'
                   f'<si><t>7주-PM-01</t></si></sst>')
        z.writestr("xl/worksheets/sheet1.xml", f'<worksheet xmlns="{m}"><sheetData/></worksheet>')
        z.writestr("xl/worksheets/sheet2.xml", f'<worksheet xmlns="{m}"><sheetData>'
                   f'<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                   f'<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2"><v>{serial}</v></c></row>'
                   '</sheetData></worksheet>')
    assert read_rows(path) == [{"번호": "7주-PM-01", "마감일": date(2026, 12, 28)}]


# ---- 예약 작업 ----

def test_jobs_commands_and_wrappers(tmp_path):
    all_jobs = hermes_jobs.jobs({"Kim": "c-kim"}, "c-plan", "c-notice")
    names = [j.name for j in all_jobs]
    assert names == ["central-briefing", "central-precheck", "central-rule-prs", "central-pull-harness",
                     "central-knowledge", "central-nudge-kim"]
    with_context = [j.name for j in hermes_jobs.jobs({"Kim": "c-kim"}, "c-plan", "c-notice", context=True)]
    assert "central-context" in with_context and "central-context" not in names
    cmds = {j.name: hermes_jobs.cron_command(j) for j in all_jobs}
    assert cmds["central-briefing"] == ("hermes cron create --name central-briefing --script central-briefing.py "
                                        "--deliver discord:c-notice --no-wrap-response --no-agent '0 9 * * *'")
    assert "--no-agent" not in cmds["central-precheck"] and cmds["central-precheck"].endswith(
        f"'every 30m' '{hermes_jobs.PRECHECK_PROMPT}'")
    assert "--deliver local" in cmds["central-knowledge"]
    written = hermes_jobs.write_wrappers(tmp_path / "scripts", Path("C:/h"), all_jobs)
    text = written[-1].read_text(encoding="utf-8")
    assert "sys.exit(main(['nudge', '--member', 'Kim']))" in text and "'C:" in text


# ---- 교차검토 뒤 더한 시험 ----

def test_register_skips_codes_already_in_plane(tmp_path):
    plane = FakePlane([])
    c = central(tmp_path, plane, read_wbs=lambda p: ROWS[:1])
    bid = c.drafts(tmp_path / "w.md")[0].split("묶음 ")[1].rstrip(")")
    plane.items = [d.Item("9", "T-9", "[7주-백엔드-01] 다른 묶음으로 먼저 등록")]
    out = c.register(bid, "planner-id")
    assert plane.created == [] and "이미 Plane에 있어 건너뛴 것: 7주-백엔드-01" in out


def test_register_creates_prereq_first_and_writes_plane_refs(tmp_path):
    rows = [dict(ROWS[0], 번호="7주-백엔드-02", 작업명="뒤", **{"선행 작업": "7주-백엔드-01, 6주-ML-09"}),
            dict(ROWS[0], 번호="7주-백엔드-01", 작업명="앞", **{"선행 작업": ""})]
    plane = FakePlane([])
    html_seen = []
    real_create = plane.create_task

    def create(name, description_html, *rest):
        html_seen.append((name, description_html))
        return real_create(name, description_html, *rest)

    plane.create_task = create
    c = central(tmp_path, plane, read_wbs=lambda p: rows)
    bid = c.drafts(tmp_path / "w.md")[0].split("묶음 ")[1].rstrip(")")
    out = c.register(bid, "planner-id")
    assert [n for n, _ in html_seen] == ["[7주-백엔드-01] 앞", "[7주-백엔드-02] 뒤"]
    assert "<p>- T-101</p>" in html_seen[1][1] and "6주-ML-09 (Plane에 없음)" in html_seen[1][1]
    assert any(line.endswith("T-102 ← T-101") for line in out)


def test_pull_harness_refuses_other_branch(tmp_path):
    work, local = make_remote(tmp_path)
    git(local, "checkout", "-q", "-b", "work")
    c = central(tmp_path, FakePlane([]), harness_git=Git(local))
    assert c.pull_harness()[0].startswith("하네스 저장소가 main가 아니라 work에 있어")


def test_markdown_escaped_pipe_and_column_mismatch():
    text = "| 번호 | 완료 기준 |\n|---|---|\n| 1 | a \\| b |\n"
    assert markdown_rows(text) == [{"번호": "1", "완료 기준": "a | b"}]
    with pytest.raises(ValueError):
        markdown_rows("| 번호 | 이름 |\n|---|---|\n| 1 | a | b |\n")


def test_wrapper_passes_home(tmp_path):
    job = hermes_jobs.jobs({}, "p", "n")[0]
    assert "main(['--home', 'C:\\\\set', 'briefing'])" in hermes_jobs.wrapper(Path("C:/h"), job, Path("C:\\set"))
