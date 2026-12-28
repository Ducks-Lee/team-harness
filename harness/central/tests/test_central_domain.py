"""중앙 Hermes 판단과 문구(순수 함수)."""
from datetime import date, datetime, timedelta, timezone

from harness.hermes_flow.domain import record_html

from harness.central import domain as d

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 22, 9, 0, tzinfo=KST)


def beat_item(who, at, running, rules=""):
    rec = {"kind": "heartbeat", "who": who, "at": at.isoformat(), "running": running}
    if rules:
        rec["rules_commit"] = rules
    return d.Item("b-" + who, "T-9", f"[생존 신호] {who}", description_html=record_html(rec))


def task_html(**sections):
    return "".join(f"<h2>{k.replace('_', ' ')}</h2>" + "".join(f"<p>- {v}</p>" for v in vals)
                   for k, vals in sections.items())


# ---- 생존 신호 ----

def test_heartbeat_reads_list_and_dict_running():
    a = d.heartbeat_of(beat_item("kim", NOW, ["T-1", "T-2"]))
    assert a.running == {"T-1": "", "T-2": ""} and a.rules_commit == ""
    b = d.heartbeat_of(beat_item("lee", NOW, {"T-3": "human"}, rules="abc"))
    assert b.running == {"T-3": "human"} and b.rules_commit == "abc"


def test_heartbeat_ignores_other_items_and_broken_records():
    assert d.heartbeat_of(d.Item("1", "T-1", "일반 태스크")) is None
    assert d.heartbeat_of(d.Item("1", "T-1", "[생존 신호] kim", description_html="<p>기록 없음</p>")) is None


def test_stopped_lines_report_silent_pc_and_human_phase():
    beats = [d.heartbeat_of(beat_item("kim", NOW - timedelta(hours=2), ["T-1"])),
             d.heartbeat_of(beat_item("lee", NOW, {"T-3": "human", "T-4": "coding"})),
             d.heartbeat_of(beat_item("park", NOW - timedelta(hours=2), []))]
    lines = d.stopped_lines(beats, NOW, {"kim": "김", "lee": "이"})
    assert lines == ["김 PC 신호 끊김(마지막 12-22 07:00): T-1", "T-3 사람 필요(이)"]


# ---- 아침 브리핑 ----

def test_done_on_picks_completed_yesterday_only():
    y = date(2026, 12, 21)
    items = [d.Item("1", "T-1", "a", "completed", completed_at=datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)),
             d.Item("2", "T-2", "b", "completed", completed_at=datetime(2026, 12, 20, 3, 0, tzinfo=timezone.utc)),
             d.Item("3", "T-3", "c", "started", completed_at=datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc)),
             d.Item("4", "T-4", "[생존 신호] kim", "completed",
                    completed_at=datetime(2026, 12, 21, 3, 0, tzinfo=timezone.utc))]
    assert [t.ref for t in d.done_on(items, y)] == ["T-1"]


def test_review_lines_skip_drafts_and_unrequested():
    prs = [d.PullRequest(5, "기능", "u5", reviewers=("kim",), created_at=NOW - timedelta(days=2)),
           d.PullRequest(6, "초안", "u6", draft=True, reviewers=("kim",)),
           d.PullRequest(7, "요청 없음", "u7")]
    assert d.review_lines(prs, NOW, {"kim": "김"}) == ["#5 기능 (검토자 김, 2일째) u5"]


def test_stale_rule_lines_only_when_rules_changed_after_pc_commit():
    beats = [d.Heartbeat("kim", NOW, {}, "a" * 40), d.Heartbeat("lee", NOW, {}, "b" * 40),
             d.Heartbeat("park", NOW, {}, "")]
    changed = {"a" * 40: ["harness/AGENTS.md"], "b" * 40: []}
    assert d.stale_rule_lines(beats, changed, {"kim": "김"}) == ["김: 규칙 aaaaaaa 기준, 그 뒤 바뀐 규칙 1개"]


def test_briefing_says_unknown_when_heartbeats_lack_rule_commit():
    lines = d.briefing_lines(d.Briefing(date(2026, 12, 21), [], [], [], [], rules_known=False))
    assert lines[0] == "아침 브리핑 (12-22)"
    assert "- 확인할 수 없음(생존 신호에 규칙 판 정보가 없습니다)" in lines
    assert lines.count("- 없음") == 3


# ---- 기한 독려 ----

def test_overdue_by_assignee_and_unfinished():
    items = [d.Item("1", "T-1", "a", "started", target_date="2026-12-20", assignees=("u1",)),
             d.Item("2", "T-2", "b", "completed", target_date="2026-12-20", assignees=("u1",)),
             d.Item("3", "T-3", "c", "started", target_date="2026-12-22", assignees=("u1",)),
             d.Item("4", "T-4", "d", "started", target_date="2026-12-19", assignees=("u2",)),
             d.Item("5", "T-5", "e", "unstarted", target_date=None, assignees=("u1",))]
    assert [t.ref for t in d.overdue(items, "u1", date(2026, 12, 22))] == ["T-1"]


def test_nudge_lines_facts_only_and_once_a_day():
    t = d.Item("1", "T-1", "추천 API", "started", "In Progress", target_date="2026-12-20")
    blockers = {"1": [d.Blocker("T-7", False), d.Blocker("T-8", True)]}
    lines = d.nudge_lines("99", [t], blockers, date(2026, 12, 22), None)
    assert lines == ["<@99> 기한이 지난 태스크 1개",
                     "- T-1 추천 API: 기한 12-20(2일 지남), 상태 In Progress, 막힌 이유: 선행 태스크 T-7 미완료"]
    assert d.nudge_lines("99", [t], blockers, date(2026, 12, 22), "2026-12-22") == []
    assert d.nudge_lines("99", [], {}, date(2026, 12, 22), None) == []
    assert not any("담당" in x or "범위" in x for x in lines)


# ---- 사전 점검 ----

TEAM_TASK = ('<p>[FR-REC-06]</p><p><strong>완료 기준</strong></p><ul>'
             '<li><p>평가 결과가 있다. 확인: 지표 표</p></li>'
             '<li><p>12월 데이터를 학습에 쓰지 않았다. 확인: 데이터 구간 기록</p></li></ul>'
             '<p>SP 0.75(6시간)</p>')


def test_machine_problems_accept_team_template():
    """요구사항 번호 + 완료 기준 목록(줄마다 확인:) + SP 한 줄. 목표·검토자 칸은 없다."""
    t = d.Item("1", "T-1", "[7주-ML-01] 평가", description_html=TEAM_TASK)
    assert d.machine_problems(t) == []
    sections = d.parse_sections(TEAM_TASK)
    assert len(sections.get("완료 기준")) == 2  # SP 줄은 완료 기준이 아니다
    sp_first = d.parse_sections("<h2>완료 기준</h2><p>- SP 1 화면에 표시된다. 확인: 화면</p><p>SP 1(8시간)</p>")
    assert sp_first.get("완료 기준") == ["SP 1 화면에 표시된다. 확인: 화면"]  # 작업량 표기만인 줄만 뺀다


def test_machine_problems_do_not_limit_criteria_count():
    many = d.Item("1", "T-1", "a", description_html=task_html(완료_기준=[f"c{i} 확인: v{i}" for i in range(8)]))
    assert d.machine_problems(many) == []


def test_machine_problems_flag_missing_checks():
    no_check = d.Item("1", "T-1", "a", description_html=task_html(완료_기준=["c1 확인: pytest", "c2"]))
    assert d.machine_problems(no_check) == ["확인 방법이 비었습니다"]
    mismatch = d.Item("2", "T-2", "b", description_html=task_html(완료_기준=["1", "2"], 확인_방법=["a"]))
    assert any("수가 다릅니다" in p for p in d.machine_problems(mismatch))
    empty = d.Item("3", "T-3", "c", description_html="<p>설명만 있음</p>")
    assert d.machine_problems(empty) == ["완료 기준이 비었습니다"]


def test_changed_tasks_only_when_checked_content_changes():
    a = d.Item("1", "T-1", "a", "started", description_html=TEAM_TASK)
    b = d.Item("2", "T-2", "[예약] 클러스터", "started")
    c = d.Item("3", "T-3", "c", "completed")
    assert d.changed_tasks([a, b, c], {}) == [a]
    seen = {"1": d.check_hash(a)}
    retitled = d.Item("1", "T-1", "새 제목", "started",
                      description_html=TEAM_TASK.replace("SP 0.75(6시간)", "SP 1(8시간)").replace("REC-06", "REC-07"))
    assert d.changed_tasks([retitled], seen) == []
    edited = d.Item("1", "T-1", "a", "started", description_html=TEAM_TASK.replace("확인: 지표 표", "확인: 지표 표와 체크섬"))
    assert d.changed_tasks([edited], seen) == [edited]


def test_precheck_block_shows_criteria_and_checks():
    t = d.Item("1", "T-1", "기능", description_html=task_html(완료_기준=["응답이 200"], 확인_방법=["pytest a"]))
    assert d.precheck_block(t) == ["### T-1 기능", "기계 판정: 문제 없음", "완료 기준:", "- 응답이 200",
                                   "확인 방법:", "- pytest a"]
    empty = d.precheck_block(d.Item("2", "T-2", "빈 것"))
    assert "- (없음)" in empty


# ---- WBS 초안 ----

ROW = {"번호": "7주-백엔드-01", "작업명": "추천 API 응답 캐시", "담당": "오재석", "주차": "7",
       "마감일": date(2026, 12, 28), "선행 작업": "6주-백엔드-05, 6주-ML-02",
       "결과물·완료 기준": "같은 요청 두 번째 응답 50ms 이하", "우선순위": "높음"}


def test_draft_from_row_fills_template_and_maps_names():
    x = d.draft_from_row(ROW, {"오재석": "u-oh"}, {"6주-백엔드-05": "MLO-304"})
    assert x["name"] == "[7주-백엔드-01] 추천 API 응답 캐시"
    assert x["assignee"] == "u-oh" and x["target_date"] == "2026-12-28" and x["priority"] == "high"
    assert x["sections"]["선행 태스크"] == ["MLO-304", "6주-ML-02"]
    assert list(x["sections"]) == ["완료 기준", "선행 태스크"]


def test_pick_rows_skips_existing_and_filters():
    rows = [ROW, dict(ROW, 번호="7주-백엔드-02", 주차="8"), dict(ROW, 번호="6주-백엔드-05"), {"번호": ""}]
    assert [r["번호"] for r in d.pick_rows(rows, {"6주-백엔드-05"})] == ["7주-백엔드-01", "7주-백엔드-02"]
    assert [r["번호"] for r in d.pick_rows(rows, set(), week="8")] == ["7주-백엔드-02"]
    assert [r["번호"] for r in d.pick_rows(rows, set(), codes=("7주-백엔드-01",))] == ["7주-백엔드-01"]


def test_code_refs_from_plane_names():
    items = [d.Item("1", "MLO-304", "[6주-백엔드-05] 분류 검토"), d.Item("2", "MLO-5", "이름만")]
    assert d.code_refs(items) == {"6주-백엔드-05": "MLO-304"}


def test_batch_id_stable_and_content_bound():
    x = [d.draft_from_row(ROW, {}, {})]
    day = date(2026, 12, 22)
    assert d.batch_id(x, day) == d.batch_id([dict(x[0])], day) and d.batch_id(x, day).startswith("1222-")
    y = [dict(x[0], name="다른 이름")]
    assert d.batch_id(x, day) != d.batch_id(y, day)


def test_draft_lines_and_html():
    x = d.draft_from_row(ROW, {}, {})
    lines = d.draft_lines("1222-abcdef", [x])
    assert lines[0] == "태스크 초안 1개 (묶음 1222-abcdef)"
    assert "(오재석(팀 설정에 없는 이름), 마감 12-28)" in lines[1]
    assert lines[-1] == "등록하려면 기획자가 '묶음 1222-abcdef 등록'이라고 답해 주세요."
    h = d.draft_html(x["sections"])
    assert h.startswith("<h2>완료 기준</h2><p>- 같은 요청 두 번째 응답 50ms 이하</p><h2>선행 태스크</h2>")
    assert "목표" not in h and "검토자" not in h
    assert d.draft_lines("x", []) == []


def test_register_problems():
    x = [d.draft_from_row(ROW, {}, {})]
    day = date(2026, 12, 22)
    bid = d.batch_id(x, day)
    saved = {"day": day.isoformat(), "drafts": x}
    assert d.register_problems(bid, saved, "p", "p", {}) == []
    assert d.register_problems(bid, saved, "m", "p", {}) == ["등록 승인은 기획자만 할 수 있습니다"]
    assert d.register_problems("x", None, "p", "p", {}) == ["묶음 x가 없습니다"]
    changed = {"day": day.isoformat(), "drafts": [dict(x[0], name="바뀜")]}
    assert "내용이 보낸 뒤 바뀌었습니다" in d.register_problems(bid, changed, "p", "p", {})[0]
    assert "이미 등록했습니다" in d.register_problems(bid, saved, "p", "p", {bid: ["T-1"]})[0]


# ---- 규칙 PR ----

def test_rule_prs_only_rule_files_not_notified():
    prs = [d.PullRequest(3, "a", "u", files=("web/AGENTS.md",)), d.PullRequest(4, "b", "u", files=("web/app.py",)),
           d.PullRequest(5, "c", "u", files=("harness/context.md",))]
    assert [p.number for p in d.rule_prs(prs, {"5": "sha"})] == [3]


DIFF = """diff --git a/web/app.py b/web/app.py
--- a/web/app.py
+++ b/web/app.py
+print(1)
diff --git a/harness/AGENTS.md b/harness/AGENTS.md
--- a/harness/AGENTS.md
+++ b/harness/AGENTS.md
@@ -1,2 +1,2 @@
 그대로
-옛 규칙
+새 규칙
+
"""


def test_rule_diff_lines_only_rule_file_changes():
    assert d.rule_diff_lines(DIFF) == ["harness/AGENTS.md: -옛 규칙", "harness/AGENTS.md: +새 규칙"]
    assert d.rule_diff_lines(DIFF, limit=1) == ["harness/AGENTS.md: -옛 규칙", "(바뀐 줄 1개 더)"]


def test_rule_pr_lines():
    p = d.PullRequest(3, "규칙 정리", "https://x/3", author="kim", files=("web/AGENTS.md", "web/a.py"))
    assert d.rule_pr_lines(p, ["web/AGENTS.md: +x"], {"kim": "김"}) == [
        "규칙 파일을 바꾸는 PR이 열렸습니다: #3 규칙 정리 (김) https://x/3", "규칙 파일: web/AGENTS.md",
        "  web/AGENTS.md: +x"]


# ---- 하네스 받기 ----

def test_harness_pull_lines_cases():
    assert d.harness_pull_lines(d.Pull(dirty=["README.md"]))[0].startswith("하네스 저장소에 커밋하지 않은")
    assert d.harness_pull_lines(d.Pull()) == []
    assert "fast-forward 불가" in d.harness_pull_lines(d.Pull(behind=True))[0]
    lines = d.harness_pull_lines(d.Pull([], True, True, "1.0", "1.1", "c" * 40,
                                        ["harness/roles.json", "harness/hermes_flow/SOUL.template.md", "README.md"]))
    assert lines[0] == "하네스를 받았습니다: 판 1.0 → 1.1 (커밋 ccccccc)"
    assert lines[1] == "바뀐 설정 파일: harness/roles.json, harness/hermes_flow/SOUL.template.md"
    assert "설치 스크립트" in lines[2]


def test_knowledge_skill_format():
    text = d.knowledge_skill({"harness/context.md": "# 맥락\n", "harness/AGENTS.md": "# 규칙"}, "d" * 40)
    assert text.startswith("---\nname: team-rules\n")
    assert text.index("## harness/AGENTS.md") < text.index("## harness/context.md")
    assert "(dev ddddddd)" in text


def test_precheck_instruction_asks_for_task_title_not_only_number():
    """알림을 읽는 사람이 번호만 보고는 어느 태스크인지 모르므로 번호와 제목을 함께 쓰게 한다."""
    assert "번호와 제목" in d.PRECHECK_INSTRUCTION and "번호만 쓰지 않는다" in d.PRECHECK_INSTRUCTION
