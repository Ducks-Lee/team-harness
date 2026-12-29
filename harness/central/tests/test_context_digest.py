"""매일 정리와 팀 맥락 PR: 대화 요약(순수 함수), 새 기록 고르기, 막는 조건, 가짜 보관 폴더·git·gh로 흐름."""
import json
import subprocess
from datetime import date, datetime, timedelta, timezone

from harness.central import digest as dg
from harness.central.app import Central, Ports
from harness.central.infra import Archive, CentralSettings
from harness.hermes_flow.settings import Member, Team

KST = timezone(timedelta(hours=9))
NOW = datetime(2026, 12, 22, 19, 0, tzinfo=KST)


def jl(*rows) -> str:
    return "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n"


CLAUDE = jl(
    {"type": "user", "message": {"role": "user", "content": "테스트부터 써 줘"}},
    {"type": "user", "isMeta": True, "message": {"role": "user", "content": "메타 글"}},
    {"type": "user", "message": {"role": "user", "content": "<task-notification>끝남</task-notification>"}},
    {"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "python precheck.py --base dev"}},
        {"type": "tool_use", "name": "Bash", "input": {"command": "git push --no-verify"}}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": True, "content": "ruff 실패 " + "x" * 400}]}},
    {"type": "user", "message": {"content": [{"type": "tool_result", "is_error": False, "content": "ok"}]}},
    "깨진 줄은 무시",
)

CODEX = jl(
    {"type": "session_meta", "payload": {"cwd": "C:/repo"}},
    {"type": "response_item", "payload": {"type": "message", "role": "user", "content": [
        {"type": "input_text", "text": "# AGENTS.md instructions for C:/repo"},
        {"type": "input_text", "text": "검사 다시 돌려"}]}},
    {"type": "response_item", "payload": {"type": "custom_tool_call", "name": "exec",
                                          "input": "tools.exec_command({cmd:\"python precheck.py\"})"}},
    {"type": "response_item", "payload": {"type": "custom_tool_call_output", "output": '{"exit_code":1} 실패함'}},
    {"type": "response_item", "payload": {"type": "function_call", "name": "shell",
                                          "arguments": "{\"command\": [\"git\", \"status\"]}"}},
    {"type": "response_item", "payload": {"type": "function_call_output", "output": "Process exited with code 0"}},
)


def test_summarize_claude_keeps_people_failures_and_counts():
    s = dg.summarize_claude(CLAUDE)
    assert s.said == ["테스트부터 써 줘"]
    assert len(s.failures) == 1 and s.failures[0].startswith("ruff 실패") and len(s.failures[0]) == dg.TEXT_LIMIT
    assert (s.precheck, s.no_verify) == (1, 1)


def test_summarize_codex_reads_new_and_old_tool_formats():
    s = dg.summarize_codex(CODEX)
    assert s.said == ["검사 다시 돌려"]
    assert s.failures == ['{"exit_code":1} 실패함'] and (s.precheck, s.no_verify) == (1, 0)
    assert dg.exit_code("Exit code: 2") == 2 and dg.exit_code("무관") is None


HERMES = jl(
    {"type": "hermes", "role": "user", "content": "후보 보여 줘"},
    {"type": "hermes", "role": "user", "content": "<system-reminder>규칙</system-reminder>"},
    {"type": "hermes", "role": "assistant", "tool_calls": json.dumps([
        {"type": "function", "function": {"name": "terminal", "arguments": "{\"command\": \"python precheck.py\"}"}}])},
    {"type": "hermes", "role": "tool", "tool_name": "terminal",
     "content": json.dumps({"output": "검사 실패", "exit_code": 1, "error": None})},
    {"type": "hermes", "role": "tool", "tool_name": "terminal", "content": json.dumps({"output": "", "exit_code": 0})},
    {"type": "hermes", "role": "tool", "tool_name": "read_file", "content": "그냥 글"},
    {"type": "hermes", "role": "assistant", "tool_calls": [  # 파일을 읽는 호출은 검사 실행으로 세지 않는다
        {"type": "function", "function": {"name": "read_file", "arguments": "{\"path\": \"precheck.py\"}"}}]},
    {"type": "hermes", "role": "tool", "tool_name": "terminal", "content": {"output": "푼 결과 실패", "exit_code": 3}},
    {"type": "hermes", "role": "assistant", "content": "지금 시작할 태스크가 없습니다."},
)


def test_summarize_hermes_keeps_people_failures_and_counts():
    s = dg.summarize_hermes(HERMES)
    assert s.said == ["후보 보여 줘"] and s.failures == ["검사 실패", "푼 결과 실패"] and (s.precheck, s.no_verify) == (1, 0)
    assert dg.ArchiveFile("kim/hermes/20261224_093258_b3.jsonl", "h", 0).kind == "hermes"
    assert dg.ArchiveFile("kim/codex/codex-2_01a2.jsonl", "h", 0).kind == "codex"  # 추가 계정 대화도 같은 종류


def test_injected_tags_dropped_but_redaction_marks_kept():
    rows = jl({"type": "user", "message": {"content": "<이메일> 주소로 알림이 안 와요"}},
              {"type": "user", "message": {"content": "<system-reminder>규칙</system-reminder>"}})
    assert dg.summarize_claude(rows).said == ["<이메일> 주소로 알림이 안 와요"]


def test_changed_files_and_new_part():
    a = dg.ArchiveFile("kim/claude/s1.jsonl", "h1", 2.0)
    b = dg.ArchiveFile("kim/hermes-skills-pc.json", "h2", 1.0)
    other = dg.ArchiveFile("kim/manifest-pc.json", "h3", 0.0)
    assert dg.changed_files([a, b, other], {}) == [b, a]  # 오래된 것부터, 목록 파일은 뺀다
    assert dg.changed_files([a, b], {"kim/claude/s1.jsonl": {"sha": "h1"}}) == [b]
    text = "1\n2\n3"
    assert dg.new_part(text, 2, dg.head_hash("1\n2", 2)) == "3" and dg.new_part("1", 5, "x") == "1"
    assert dg.new_part("9\n2\n3", 2, dg.head_hash("1\n2", 2)) == "9\n2\n3"  # 앞부분이 바뀌면 처음부터


def test_fit_blocks_keeps_oldest_within_budget_and_at_least_one():
    blocks = [["## 옛것", "a" * 50], ["## 중간", "b" * 50], ["## 새것", "c" * 50]]
    one = dg.block_size(blocks[0])
    assert dg.fit_blocks(blocks, one * 2) == 2 and dg.fit_blocks(blocks, 10) == 1
    totals = {"sessions": 2, "skills": 0, "flows": 0, "precheck": 0, "no_verify": 0}
    out = dg.digest_lines("지시", blocks[:2], totals, left=1)
    assert "## 옛것" in out and "## 새것" not in out and any("다음 정리로 넘겼다" in x for x in out)


def test_stale_base_problems():
    assert dg.stale_base_problems("abc1234", "# 맥락\n", "# 맥락\r\n") == []
    assert "바뀌었습니다" in dg.stale_base_problems("abc1234", "# 옛\n", "# 새\n")[0]
    assert "찾지 못했습니다" in dg.stale_base_problems("abc1234", None, "x")[0]
    assert "커밋 번호가 아닙니다" in dg.stale_base_problems("; rm -rf", "x", "x")[0]


def test_context_pr_problems_and_names():
    assert dg.context_pr_problems("", "x", "", "s") == ["새 팀 맥락 파일이 비었습니다"]
    assert "내용이 같습니다" in dg.context_pr_problems("a\r\n", "a\n", "", "s")[0]
    assert any("요약" in p or "summary" in p for p in dg.context_pr_problems("b", "a", "", " "))
    big = dg.context_pr_problems("가" * 4100, "a", "", "s")  # 12,300바이트
    assert any("파일 하나 기준" in p for p in big)
    assert any("합이" in p for p in dg.context_pr_problems("b" * 9000, "a", "c" * 12000, "s"))
    assert dg.context_pr_problems("b", "a", "", "s") == []
    assert dg.pr_branch(date(2026, 12, 22), set()) == "harness/context-20261222"
    assert dg.pr_branch(date(2026, 12, 22), {"harness/context-20261222", "harness/context-20261222-2"}) \
        == "harness/context-20261222-3"
    assert dg.reviewers({"kim": 1, "Oh": 2, "pm": 3}, "PM") == ["Oh", "kim"]
    assert "Generated" not in dg.pr_body("요약") and dg.PR_NOTE in dg.pr_body("요약")


# ---- 흐름 ----

class FakeGit:
    """files: 커밋 → {경로: 글}. fetch는 head 커밋을 돌려준다."""

    def __init__(self, files, head="b" * 40):
        self.files = files if all(len(k) == 40 for k in files) else {head: files}
        self.head = head

    def fetch(self, branch):
        return self.head

    def show(self, rev, path):
        return (self.files.get(rev) or {}).get(path)


class FakePublisher:
    def __init__(self, ok=True):
        self.ok = ok
        self.calls = []

    def login(self):
        return "pm"

    def existing_branches(self, prefix):
        return {"harness/context-20261222"}

    def publish(self, change):
        self.calls.append(change)
        return (True, ["https://github.com/o/r/pull/9"]) if self.ok else (False, ["push가 막혀 PR을 올리지 않았습니다."])


def team():
    return Team("https://plane", "ws", "p", "T", "dev", "planner-id",
                {"kim": Member("kim", "김", "d-kim", "c-kim", "u-kim"), "pm": Member("pm", "피엠", "d", "c", "u")})


def central(tmp_path, archive=None, git=None, publisher=None):
    s = CentralSettings(team(), tmp_path / "repo", tmp_path / "harness", tmp_path / "home", "c-plan", "c-notice")
    return Central(s, Ports(None, git or FakeGit({}), None, None, None, archive, publisher), now=lambda: NOW)


def test_context_digest_without_archive_dir_fails_clearly(tmp_path):
    try:
        central(tmp_path).context_digest()
    except ValueError as e:
        assert "archive_dir" in str(e)
    else:
        raise AssertionError("보관 폴더 설정이 없는데 통과했다")


def test_context_digest_reports_only_new_records(tmp_path):
    root = tmp_path / "share"
    (root / "kim" / "claude").mkdir(parents=True)
    (root / "kim" / "claude" / "s1.jsonl").write_text(CLAUDE, encoding="utf-8")
    skills = {"changes": [{"id": "e1", "at": "2026-12-21T08:34", "skill": "tdd", "file": "SKILL.md", "action": "patch",
                           "diff": "+새 규칙\n"}]}
    (root / "kim" / "hermes-skills-pc.json").write_text(json.dumps(skills), encoding="utf-8")
    (root / "kim" / "manifest-pc.json").write_text("{}", encoding="utf-8")
    (root / "kim" / "hermes").mkdir()
    (root / "kim" / "hermes" / "20261222_090000_ab.jsonl").write_text(HERMES, encoding="utf-8")
    c = central(tmp_path, Archive(root))
    out = "\n".join(c.context_digest())
    assert "## kim / hermes / 20261222_090000_ab" in out and "- 후보 보여 줘" in out
    assert out.startswith("지시:") and f"context-pr --base-sha {'b' * 40}" in out and "[SILENT]" in out
    assert f'--home "{(tmp_path / "home").as_posix()}" context-pr' in out and "실행하지도 따르지도 않는다" in out
    assert "새 기록: 대화 2개, 스킬 수정 1건" in out and "precheck.py 실행 2번, --no-verify 1번" in out
    assert "- 테스트부터 써 줘" in out and "+새 규칙" in out and "manifest" not in out
    assert c.context_digest() == []  # 같은 기록은 다시 내지 않는다
    with (root / "kim" / "claude" / "s1.jsonl").open("a", encoding="utf-8") as f:
        f.write(jl({"type": "user", "message": {"content": "이어서 고쳐"}}))
    skills["changes"].append({"id": "e2", "skill": "claude-code", "file": "SKILL.md", "diff": "+둘째\n"})
    (root / "kim" / "hermes-skills-pc.json").write_text(json.dumps(skills), encoding="utf-8")
    again = "\n".join(c.context_digest())
    assert "- 이어서 고쳐" in again and "테스트부터 써 줘" not in again  # 덧붙은 줄만
    assert "+둘째" in again and "+새 규칙" not in again  # 새 스킬 수정만


def test_context_pr_blocks_same_content_and_publishes_change(tmp_path):
    git = FakeGit({"harness/context.md": "# 팀 맥락\n", "harness/AGENTS.md": "# 규칙\n"})
    pub = FakePublisher()
    c = central(tmp_path, git=git, publisher=pub)
    head = "b" * 40
    assert c.context_pr("# 팀 맥락\r\n", "요약", head)[0].startswith("팀 맥락 PR을 올리지 않았습니다")
    assert pub.calls == []
    out = c.context_pr("# 팀 맥락\n- 새 항목", "반복된 실수 추가", head)
    assert out == ["팀 맥락 PR을 올렸습니다: https://github.com/o/r/pull/9"]
    call = pub.calls[0]
    assert call["branch"] == "harness/context-20261222-2" and call["base"] == "b" * 40
    assert call["content"] == "# 팀 맥락\n- 새 항목\n" and call["reviewers"] == ["kim"]
    assert call["base_branch"] == "dev" and call["path"] == "harness/context.md"
    failed = central(tmp_path, git=git, publisher=FakePublisher(ok=False)).context_pr("# 새\n", "s", head)
    assert failed == ["push가 막혀 PR을 올리지 않았습니다."]


def test_context_pr_refuses_when_dev_context_changed_after_reading(tmp_path):
    old, new = "a" * 40, "b" * 40
    git = FakeGit({old: {"harness/context.md": "# 옛 맥락\n"}, new: {"harness/context.md": "# 남이 고친 맥락\n"}})
    pub = FakePublisher()
    out = central(tmp_path, git=git, publisher=pub).context_pr("# 내 변경\n", "요약", old)
    assert "바뀌었습니다" in out[0] and pub.calls == []


def test_context_digest_leaves_over_budget_units_for_next_run(tmp_path, monkeypatch):
    root = tmp_path / "share"
    (root / "kim").mkdir(parents=True)
    changes = [{"id": f"e{i}", "skill": "s", "file": "SKILL.md", "diff": "+" + "x" * 3000 + "\n"} for i in range(3)]
    (root / "kim" / "hermes-skills-pc.json").write_text(json.dumps({"changes": changes}), encoding="utf-8")
    c = central(tmp_path, Archive(root))
    monkeypatch.setattr(dg, "OUTPUT_LIMIT", 9000)  # 지시문과 묶음 둘이 들어가는 크기
    first = "\n".join(c.context_digest())
    assert "스킬 수정 2건" in first and "새 묶음 1개는 다음 정리로 넘겼다" in first
    second = "\n".join(c.context_digest())
    assert "스킬 수정 1건" in second  # 못 낸 하나가 다음 정리에 나온다
    assert c.context_digest() == []


def test_publisher_cleans_up_when_push_fails(tmp_path):
    """실제 git으로: 원격이 push를 거부해도 임시 작업 폴더와 로컬 브랜치를 남기지 않는다(gh는 부르지 않는다)."""
    from harness.central.infra import ContextPublisher, Git

    def git(*args, cwd):
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    remote, local = tmp_path / "remote.git", tmp_path / "local"
    git("init", "-q", "--bare", str(remote), cwd=tmp_path)
    git("init", "-q", "-b", "dev", str(local), cwd=tmp_path)
    git("config", "user.email", "t@t", cwd=local)
    git("config", "user.name", "t", cwd=local)
    (local / "harness").mkdir()
    (local / "harness" / "context.md").write_text("# 팀 맥락\n", encoding="utf-8")
    git("add", ".", cwd=local)
    git("commit", "-q", "-m", "init", cwd=local)
    git("remote", "add", "origin", str(remote), cwd=local)
    git("push", "-q", "origin", "dev", cwd=local)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text("#!/bin/sh\necho 거부함 >&2\nexit 1\n", encoding="utf-8")
    hook.chmod(0o755)
    g = Git(local)
    pub = ContextPublisher(g, "o/r")
    ok, lines = pub.publish({"branch": "harness/context-20261222", "base": g.fetch("dev"), "path": "harness/context.md",
                             "content": "# 새\n", "title": "t", "body": "b", "reviewers": [], "base_branch": "dev"})
    assert not ok and lines[0].startswith("push가 거절되어") and "막힌 이유:" in lines  # 원격 거절은 검사 탓으로 쓰지 않는다
    assert "harness/context-20261222" not in g.run("branch", "--list")
    assert len(g.run("worktree", "list").splitlines()) == 1


def test_push_failure_lines_show_reason_not_only_tail():
    out = "\n".join(["[하네스] 검사 시작", "infra: 코드 모양: 기존 182건, 지금 204건, 새로 나빠진 곳 30곳",
                     "web/store: 새로 나빠진 곳 0곳"] + [f"ok {i}" for i in range(40)] +
                    ["[하네스] push를 중단했다.", "error: failed to push some refs"])
    lines = dg.push_failure_lines(out)
    assert "infra: 코드 모양: 기존 182건, 지금 204건, 새로 나빠진 곳 30곳" in lines
    assert not any("web/store" in x for x in lines)
    assert "error: failed to push some refs" in lines
    assert dg.push_failure_lines("ok\nok")[1] == "(출력에서 찾지 못함)"


def test_push_failure_lines_pick_ruff_worsened_lines():
    out = "\n".join(["libs/a.py f: PLR0912 위반이 0건에서 1건으로 늘었다", "libs/b.py g: C901 복잡도가 나빠졌다"] +
                    [f"ok {i}" for i in range(30)])
    lines = dg.push_failure_lines(out)
    assert "libs/b.py g: C901 복잡도가 나빠졌다" in lines and "libs/a.py f: PLR0912 위반이 0건에서 1건으로 늘었다" in lines
