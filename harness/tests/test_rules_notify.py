"""규칙·맥락 파일 변경 알림: 판단과 문구(순수 함수), 그리고 실제 git 저장소로 처음 실행·변경·무변경."""
import json
import subprocess

from harness import rules_notify as rn


def test_rule_files_and_others():
    for p in ("harness/AGENTS.md", "harness/context.md", "web/AGENTS.md", "ml/rec_model/CLAUDE.md", "AGENTS.md",
              ".agents/rules/team.md", "harness/min-harness-version.txt"):
        assert rn.is_rule_file(p), p
    for p in ("web/app.py", "docs/AGENTS.md.bak", "harness/roles.json", ".agents/other.md"):
        assert not rn.is_rule_file(p), p


def test_notice_lines_three_lines_or_nothing():
    assert rn.notice_lines([rn.Change("M", "web/app.py")], [], "a" * 40) == []
    lines = rn.notice_lines([rn.Change("M", "harness/AGENTS.md"), rn.Change("A", "web/AGENTS.md"),
                             rn.Change("M", "web/app.py")],
                            [rn.PullRequest(12, "규칙 정리", "https://github.com/o/r/pull/12")], "b" * 40)
    assert len(lines) == 3
    assert "harness/AGENTS.md(수정)" in lines[0] and "web/AGENTS.md(추가)" in lines[0] and "web/app.py" not in lines[0]
    assert "규칙 정리" in lines[0] and "#12 https://github.com/o/r/pull/12" in lines[1]
    assert lines[2].endswith(rn.NO_ACTION)
    no_pr = rn.notice_lines([rn.Change("D", "ml/CLAUDE.md")], [], "c" * 40)
    assert "ml/CLAUDE.md(삭제)" in no_pr[0] and "PR을 찾지 못했다(커밋 cccccccccccc)" in no_pr[1]
    bump = rn.notice_lines([rn.Change("M", "harness/min-harness-version.txt")], [], "d" * 40)
    assert "하네스 저장소를 새로 받는다" in bump[2]


def test_parse_name_status_and_slug():
    assert rn.parse_name_status("M\tweb/AGENTS.md\nR100\told.md\t.agents/rules/new.md\n") == [
        rn.Change("M", "web/AGENTS.md"), rn.Change("R100", ".agents/rules/new.md"), rn.Change("D", "old.md")]
    moved_out = rn.parse_name_status("R100\tweb/AGENTS.md\tweb/notes.md\n")
    assert [c.path for c in rn.rule_changes(moved_out)] == ["web/AGENTS.md"]  # 규칙 폴더 밖으로 옮겨 사라진 규칙
    assert rn.repo_slug("https://github.com/encore-ai-campus/MLO01-FINAL-5TEAM.git") == "encore-ai-campus/MLO01-FINAL-5TEAM"
    assert rn.repo_slug("git@github.com:o/r.git") == "o/r" and rn.repo_slug("https://example.com/x") == ""


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


def _commit(repo, files, msg):
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "-m", msg)


def test_first_run_records_only_then_reports_rule_change(tmp_path, monkeypatch):
    origin, clone = tmp_path / "origin", tmp_path / "clone"
    origin.mkdir()
    _git(origin, "init", "-q", "-b", "dev")
    _commit(origin, {"web/app.py": "x = 1\n"}, "base")
    subprocess.run(["git", "clone", "-q", str(origin), str(clone)], check=True)
    monkeypatch.setattr(rn.Repo, "pulls_for", lambda self, shas: [rn.PullRequest(3, "웹 규칙", "u3")])
    repo = rn.Repo(clone)
    assert rn.run(repo, "dev") == []  # 처음: 기록만
    state = json.loads((clone / ".git" / "harness" / "rules-notify.json").read_text(encoding="utf-8"))
    assert state["last"] == _git(origin, "rev-parse", "HEAD")
    _commit(origin, {"web/app.py": "x = 2\n"}, "code only")
    assert rn.run(repo, "dev") == []  # 규칙 파일이 아니면 조용히
    _commit(origin, {"web/AGENTS.md": "# 규칙\n"}, "rules")
    lines = rn.run(repo, "dev")
    assert len(lines) == 3 and "web/AGENTS.md(추가)" in lines[0] and "#3 u3" in lines[1]
    assert rn.run(repo, "dev") == []  # 같은 변경을 두 번 알리지 않는다
