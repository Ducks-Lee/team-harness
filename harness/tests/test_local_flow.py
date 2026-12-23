"""push 직전 검사 흐름 시험: 범위 판단, 통과 기록 재사용과 무효화, 통과 표시(가짜 gh), 판 비교, PR 확인 워크플로."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from harness import local_check, local_plan, paths, push_hook, status_mark
from harness.docker_runner import image_tag

# ---- 범위 판단 ----


def test_scope_for_store_only_change_runs_store_tests_and_its_shape_check():
    s = local_plan.decide_scope(["web/store/views.py"])
    assert s.groups == ["store"] and s.ruff_folders == ["web/store"] and not s.ml and not s.run_all


def test_scope_for_ml_change_runs_ml_check_and_both_python_groups():
    s = local_plan.decide_scope(["ml/rec_model/train.py"])
    assert s.ml and s.groups == ["recommendation_api", "data"] and s.ruff_folders == ["ml"]


def test_scope_for_team_harness_data_runs_everything():
    s = local_plan.decide_scope(["harness/baselines/ml.json"])
    assert s.run_all and s.ml and s.groups == ["recommendation_api", "data", "store"]
    assert s.ruff_folders == list(local_plan.RUFF_FOLDERS)


def test_scope_for_rule_docs_only_runs_rule_check_only():
    s = local_plan.decide_scope(["harness/context.md", "harness/AGENTS.md", "web/store/AGENTS.md", "CLAUDE.md",
                                 ".agents/rules/store.md"])
    assert not s.run_all and not s.ml and s.groups == [] and s.ruff_folders == []
    assert len(s.rule_docs) == 5 and any("규칙 파일 검사만" in x for x in s.notes())


def test_rule_doc_mixed_with_other_files_is_judged_as_before():
    s = local_plan.decide_scope(["web/store/AGENTS.md", "web/store/views.py"])
    assert s.rule_docs == [] and s.groups == ["store"] and s.ruff_folders == ["web/store"]
    assert local_plan.decide_scope(["harness/context.md", ".gitattributes"]).run_all  # 전에도 harness/ 변경으로 전체 검사


def test_rule_doc_with_other_harness_data_still_runs_everything():
    s = local_plan.decide_scope(["harness/context.md", "harness/baselines/infra.json"])
    assert s.run_all and s.groups == ["recommendation_api", "data", "store"]


def test_scope_for_docs_runs_nothing_and_finds_verify_plans():
    s = local_plan.decide_scope(["docs/a.md", "verification/v1/plan.json", "verification/v1/notes.md"])
    assert s.groups == [] and s.ruff_folders == [] and not s.ml
    assert s.verify_plans == ["verification/v1/plan.json"]


def test_store_root_files_count_but_other_web_files_do_not():
    assert local_plan.decide_scope(["web/manage.py"]).groups == ["store"]
    assert local_plan.decide_scope(["web/README.md"]).groups == []


# ---- 통과 기록 열쇠 ----

KEY = local_plan.record_key("h1", "m1", "1.0.0+abc", True)


def test_same_key_is_reused():
    assert local_plan.find_reusable([dict(KEY, passed_at="t")], KEY)


@pytest.mark.parametrize("field,value", [("head", "h2"), ("merge_base", "m2"), ("harness_version", "1.0.1+def")])
def test_any_changed_field_invalidates(field, value):
    assert local_plan.find_reusable([dict(KEY)], dict(KEY, **{field: value})) is None


def test_dirty_work_folder_or_dirty_record_is_never_reused():
    assert local_plan.find_reusable([dict(KEY)], dict(KEY, clean=False)) is None
    assert local_plan.find_reusable([dict(KEY, clean=False)], KEY) is None


@pytest.mark.parametrize("version", ["1.0.0+abc-dirty", "1.0.0+nocommit", "1.0.0+unknown"])
def test_uncommitted_harness_is_never_reused(version):
    key = dict(KEY, harness_version=version)
    assert local_plan.find_reusable([dict(key)], key) is None


# ---- 판 비교 ----

@pytest.mark.parametrize("found,minimum,ok", [
    ("1.0.0+abc", "1.0.0", True), ("1.2.0", "1.10.0", False), ("1.10.0+x-dirty", "1.2", True),
    ("2", "1.9.9", True), ("abc", "1.0.0", False), ("1.0.0", "", False)])
def test_version_at_least(found, minimum, ok):
    assert paths.version_at_least(found, minimum) is ok


# ---- 통과 표시(가짜 gh) ----

class FakeGh:
    def __init__(self, appears_after=0, post_ok=True):
        self.checks, self.posts = 0, []
        self.appears_after, self.post_ok = appears_after, post_ok

    def commit_exists(self, slug, sha):
        self.checks += 1
        return self.checks > self.appears_after

    def post_status(self, slug, sha, description):
        self.posts.append((slug, sha, description))
        return self.post_ok, "" if self.post_ok else "403"


def test_mark_waits_until_commit_appears_then_posts_and_removes_file(tmp_path):
    path = status_mark.queue_mark(tmp_path, "org/repo", "a" * 40, "1.0.0+abc")
    gh, sleeps = FakeGh(appears_after=2), []
    ok, _ = status_mark.deliver_one(path, gh, tries=5, sleep=sleeps.append)
    assert ok and not path.exists() and len(sleeps) == 2
    assert gh.posts == [("org/repo", "a" * 40, "harness 1.0.0+abc")]


def test_mark_kept_for_retry_when_commit_never_appears_or_post_fails(tmp_path):
    path = status_mark.queue_mark(tmp_path, "org/repo", "b" * 40, "1.0.0")
    ok, message = status_mark.deliver_one(path, FakeGh(appears_after=9), tries=3, sleep=lambda s: None)
    assert not ok and path.exists() and "보이지 않아" in message
    ok, _ = status_mark.deliver_one(path, FakeGh(post_ok=False), tries=1, sleep=lambda s: None)
    assert not ok and path.exists()


def test_description_round_trip_and_quality_flag():
    text = status_mark.mark_description("1.0.0+abc", True)
    assert text == "harness 1.0.0+abc; quality-change"
    assert status_mark.parse_description(text) == ("1.0.0+abc", True)
    assert status_mark.parse_description("other") == (None, False)


@pytest.mark.parametrize("url", ["https://github.com/org/repo.git", "git@github.com:org/repo.git", "https://x:t@github.com/org/repo"])
def test_repo_slug(url):
    assert status_mark.repo_slug(url) == "org/repo"


# ---- push 훅이 검사할 ref ----

def test_branch_targets_skip_deletes_and_tags():
    z = push_hook.ZERO
    lines = [("refs/heads/a", "1" * 40, "refs/heads/a", z), ("(delete)", z, "refs/heads/b", "2" * 40),
             ("refs/tags/v1", "3" * 40, "refs/tags/v1", z)]
    assert push_hook.branch_targets(lines) == [("a", "1" * 40)]


# ---- 이미지 이름 ----

def test_image_tag_changes_only_with_dockerfile_or_requirements():
    a = image_tag("data", b"FROM x", {"r.txt": b"numpy==1"})
    assert a == image_tag("data", b"FROM x", {"r.txt": b"numpy==1"}) and a.startswith("harness-data:")
    assert a != image_tag("data", b"FROM x", {"r.txt": b"numpy==2"})
    assert a != image_tag("data", b"FROM y", {"r.txt": b"numpy==1"})


# ---- 통과 기록 재사용(실제 git 저장소, Docker는 가짜) ----

def _git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout


@pytest.fixture
def team(tmp_path, monkeypatch):
    remote, work = tmp_path / "remote.git", tmp_path / "work"
    _git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(remote))
    _git(tmp_path, "init", "-q", "-b", "dev", str(work))
    for k, v in [("user.email", "a@b.c"), ("user.name", "t"), ("commit.gpgsign", "false")]:
        _git(work, "config", k, v)
    _git(work, "remote", "add", "origin", str(remote))
    (work / "a.txt").write_text("1\n")
    (work / "harness").mkdir()
    (work / "harness" / "AGENTS.md").write_text("# 규칙\n", encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "init")
    _git(work, "push", "-q", "origin", "dev")
    _git(work, "checkout", "-qb", "feat")
    (work / "web").mkdir()
    (work / "web" / "manage.py").write_text("x = 1\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "store")
    calls = []
    monkeypatch.setattr(local_check, "harness_version", lambda: "1.0.0+abc")
    monkeypatch.setenv("HARNESS_GITHUB_LOGIN", "not-in-roles")  # gh 로그인이 없는 PC에서도 같게 돈다(역할 검사 제외 계정)
    monkeypatch.setattr(local_check, "_run_docker", lambda t, s, p, w, logs: calls.append(s.groups) or ([], ["가짜"]))
    return work, calls


def _run(work, **kw):
    head = _git(work, "rev-parse", "HEAD").strip()
    return local_check.run(local_check.Target(work, head, "feat", "origin/dev", **kw))


def test_second_run_reuses_record_and_skips_checks(team):
    work, calls = team
    first = _run(work)
    assert first.ok and not first.reused and calls == [["store"]]
    records = json.loads((work / ".git" / "harness" / "pass-records.json").read_text(encoding="utf-8"))
    assert records[0]["head"] == _git(work, "rev-parse", "HEAD").strip() and records[0]["clean"] is True
    second = _run(work)
    assert second.ok and second.reused and calls == [["store"]]


def test_uncommitted_change_or_new_commit_or_new_base_runs_again(team):
    work, calls = team
    _run(work)
    (work / "web" / "manage.py").write_text("x = 2\n")   # 커밋 안 한 변경
    assert not _run(work).reused
    _git(work, "commit", "-qam", "two")                    # 새 커밋
    assert not _run(work).reused
    assert _run(work).reused
    _git(work, "checkout", "-q", "dev")                    # 기준 브랜치가 앞으로 가고 그 위로 다시 얹음
    (work / "b.txt").write_text("b\n")
    _git(work, "add", "-A")
    _git(work, "commit", "-qm", "dev2")
    _git(work, "push", "-q", "origin", "dev")
    _git(work, "checkout", "-q", "feat")
    _git(work, "merge", "-q", "--no-edit", "dev")
    assert not _run(work).reused


def test_quality_change_flag_is_part_of_the_key(team):
    work, _ = team
    _run(work)
    assert not _run(work, quality_change=True).reused


def test_failed_run_leaves_no_record(team, monkeypatch):
    work, _ = team
    monkeypatch.setattr(local_check, "_run_docker", lambda *a: (["폴더 테스트 store 실패"], []))
    out = _run(work)
    assert not out.ok and any("실패" in line for line in out.lines)
    assert not (work / ".git" / "harness" / "pass-records.json").exists()


def test_missing_base_branch_explains_fetch(team):
    work, _ = team
    head = _git(work, "rev-parse", "HEAD").strip()
    out = local_check.run(local_check.Target(work, head, "feat", "origin/nope"))
    assert not out.ok and "git fetch" in out.lines[0]


# ---- PR 확인 워크플로(팀 저장소 파일, HARNESS_TEAM_REPO가 있을 때) ----

def _workflow_namespace():
    team_repo = os.environ.get("HARNESS_TEAM_REPO")
    path = Path(team_repo or "") / ".github" / "workflows" / "harness-mark.yml"
    if not team_repo or not path.exists():
        pytest.skip("팀 저장소(HARNESS_TEAM_REPO)의 harness-mark.yml이 없다")
    import yaml
    wf = yaml.safe_load(path.read_text(encoding="utf-8"))
    run = wf["jobs"]["mark"]["steps"][0]["run"]
    body = run.split("<<'PY'\n", 1)[1].rsplit("\nPY", 1)[0]
    import textwrap
    ns: dict = {"__name__": "workflow"}
    exec(textwrap.dedent(body), ns)
    return ns, wf


def test_workflow_passes_only_with_success_mark_at_or_above_minimum():
    ns, wf = _workflow_namespace()
    assert wf["permissions"] == {"contents": "read", "statuses": "read", "pull-requests": "read"}
    good = {"context": "harness/local", "state": "success", "description": "harness 1.2.0+abc"}
    assert ns["judge"](good, "1.0.0\n", "")[0]
    assert not ns["judge"](good, "1.3.0\n", "")[0]
    missing_ok, lines = ns["judge"](None, "1.0.0", "")
    assert not missing_ok and any("precheck.py --mark" in line for line in lines)
    assert not ns["judge"](dict(good, state="failure"), "1.0.0", "")[0]


def test_workflow_quality_change_needs_report_in_pr_body():
    ns, _ = _workflow_namespace()
    mark = {"context": "harness/local", "state": "success", "description": "harness 1.0.0; quality-change"}
    assert not ns["judge"](mark, "1.0.0", "본문")[0]
    assert ns["judge"](mark, "1.0.0", "# ML 품질 변경 보고서\n...")[0]


def test_workflow_takes_newest_mark_and_its_version_rule_matches_harness():
    ns, _ = _workflow_namespace()
    newest = {"context": "harness/local", "state": "success", "description": "harness 1.0.0"}
    assert ns["latest_mark"]([{"context": "other"}, newest, dict(newest, state="failure")]) is newest
    for found, minimum in [("1.2.0", "1.10.0"), ("1.10.0+x", "1.2"), ("x", "1")]:
        assert ns["version_at_least"](found, minimum) == paths.version_at_least(found, minimum)


def test_waiting_mark_does_not_block_others_and_vanished_file_counts_as_done(tmp_path):
    slow = status_mark.queue_mark(tmp_path, "org/repo", "c" * 40, "1.0.0")
    fast = status_mark.queue_mark(tmp_path, "org/repo", "d" * 40, "1.0.0")

    class Gh(FakeGh):
        def commit_exists(self, slug, sha):
            return sha == "d" * 40

    gh = Gh()
    results = status_mark.deliver_paths([slow, fast], gh, tries=3, sleep=lambda s: None)
    assert results[1][0] and not results[0][0] and gh.posts[0][1] == "d" * 40 and len(gh.posts) == 1
    slow.unlink()
    assert status_mark.try_once(slow, FakeGh())[0] == "done"


def test_workflow_runs_from_pr_branch_and_skips_only_dev_to_main():
    ns, wf = _workflow_namespace()
    assert "pull_request" in (wf.get(True) or wf.get("on") or {})
    assert ns["release_pr"]("dev", "main", True)
    assert not ns["release_pr"]("dev", "main", False) and not ns["release_pr"]("agent/x", "dev", True)


def test_workflow_report_title_must_be_its_own_line():
    ns, _ = _workflow_namespace()
    assert ns["has_report"]("앞\n# ML 품질 변경 보고서\n뒤")
    assert not ns["has_report"]("문장 속 # ML 품질 변경 보고서 언급")


def test_record_from_normal_branch_is_not_reused_for_agent_branch_or_other_login(team, monkeypatch):
    work, _ = team
    monkeypatch.setattr(local_check, "_agent_checks", lambda *a: ([], None))
    monkeypatch.setattr(local_check, "github_login", lambda repo: "kim")
    head = _git(work, "rev-parse", "HEAD").strip()
    assert local_check.run(local_check.Target(work, head, "feat", "origin/dev")).ok
    agent = local_check.run(local_check.Target(work, head, "agent/x", "origin/dev"))
    assert agent.ok and not agent.reused and agent.key["agent_branch"] and agent.key["login"] == "kim"
    assert local_check.run(local_check.Target(work, head, "agent/x", "origin/dev")).reused
    monkeypatch.setattr(local_check, "github_login", lambda repo: "lee")
    assert not local_check.run(local_check.Target(work, head, "agent/x", "origin/dev")).reused


def test_agent_check_failure_is_judged_by_exit_code_not_output_shape(tmp_path, monkeypatch):
    calls = []

    def fake_child(cmd, extra_env=None):
        calls.append(cmd)
        if "check" in cmd:
            return subprocess.CompletedProcess(cmd, 1, "깨진 출력", "")
        return subprocess.CompletedProcess(cmd, 0, json.dumps({"first_commit": "", "runs": [], "unsupported": [], "groups": []}), "")

    monkeypatch.setattr(local_check, "_child", fake_child)
    target = local_check.Target(tmp_path, "h", "agent/x")
    problems, _ = local_check._agent_checks(target, "b", tmp_path, "kim")
    assert problems and "에이전트 규칙 검사 실패" in problems[0]


def test_branch_scope_is_read_from_branch_config_and_human_scope_blocks_outside_role(tmp_path, monkeypatch):
    from harness.task_scope import TaskScope
    repo = tmp_path / "r"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "dev", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "branch.agent/t-1.harnessScope", "data-pipeline/data06 ml/x"],
                   check=True)
    assert local_check.branch_scope(repo, "agent/t-1") == ["data-pipeline/data06", "ml/x"]
    assert local_check.branch_scope(repo, "agent/t-2") == [] and local_check.branch_scope(repo, None) == []
    target = local_check.Target(repo, "HEAD", "agent/t-1", "origin/dev")
    assert local_check.human_scope(target, "HEAD").problems == []
    monkeypatch.setattr(local_check, "github_login", lambda r: "vvjeffvv3")
    monkeypatch.setattr(local_check, "changed_files", lambda r, b, h: ["web/a.py", "ml/b.py", "libs/c.py"])
    monkeypatch.setattr(local_check, "commit_messages", lambda r, b, h: ["MLO01T5R-4 작업"])
    human = local_check.Target(repo, "HEAD", "feat/x", "origin/dev")
    seen = []

    def no_task(branch, messages):
        seen.append((branch, messages))
        return TaskScope(plane_problem="Plane 설정이 없다(PLANE_API_KEY)")

    blocked = local_check.human_scope(human, "HEAD", no_task)
    text = "\n".join(blocked.problems)
    assert "ml/b.py" in text and "libs/c.py" not in text and "PLANE_API_KEY" in text and "태스크 번호" in text
    assert seen == [("feat/x", ["MLO01T5R-4 작업"])]
    allowed = local_check.human_scope(human, "HEAD", lambda b, m: TaskScope(["MLO01T5R-4"], ["ml"]))
    assert allowed.problems == []
    monkeypatch.setattr(local_check, "github_login", lambda r: "someone-else")
    skipped = local_check.human_scope(human, "HEAD", no_task)
    assert skipped.problems == [] and "역할이 없어" in skipped.notes[0]




def test_choose_base_picks_closest_branch_and_keeps_order_on_ties():
    assert local_check.choose_base([("dev", 62), ("doc", 1), ("infra", None)]) == "doc"
    assert local_check.choose_base([("dev", 2), ("doc", 2)]) == "dev"
    assert local_check.choose_base([("dev", None)]) is None


def test_base_branch_follows_the_branch_the_work_started_from(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "dev")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / "a.txt").write_text("a", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "a")
    _git(repo, "checkout", "-q", "-b", "doc")
    for i in range(3):
        (repo / f"d{i}.md").write_text(str(i), encoding="utf-8")
        _git(repo, "add", ".")
        _git(repo, "commit", "-q", "-m", f"d{i}")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "dev")
    _git(repo, "update-ref", "refs/remotes/origin/doc", "doc")
    _git(repo, "checkout", "-q", "-b", "doc-work")
    (repo / "new.md").write_text("n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "n")
    head = _git(repo, "rev-parse", "HEAD").strip()
    assert local_check.base_branch(repo, "origin", head) == "doc"
    assert local_check.base_branch(repo, "origin", head, explicit="dev") == "dev"
    _git(repo, "checkout", "-q", "dev")
    dev_head = _git(repo, "rev-parse", "HEAD").strip()
    assert local_check.base_branch(repo, "origin", dev_head) == "dev"


def test_branch_without_harness_rules_skips_docker_but_agent_branch_does_not(team):
    work, calls = team
    _git(work, "checkout", "-q", "--orphan", "old-doc")
    _git(work, "rm", "-rq", "--cached", ".")
    for p in list(work.iterdir()):
        if p.name != ".git":
            import shutil
            shutil.rmtree(p) if p.is_dir() else p.unlink()
    (work / "README.md").write_text("doc\n")
    _git(work, "add", "README.md")
    _git(work, "commit", "-qm", "doc")
    _git(work, "update-ref", "refs/remotes/origin/dev", "HEAD~0")
    head = _git(work, "rev-parse", "HEAD").strip()
    out = local_check.run(local_check.Target(work, head, "doc-work", "origin/dev"))
    assert out.ok and out.partial and calls == [] and "Docker 검사는 건너뛴다" in out.lines[-1]
    assert not local_check.has_harness_rules(work, head)
    assert local_check.has_harness_rules(work, "dev")


def test_branch_override_and_removed_rules_do_not_skip(team):
    work, calls = team
    _git(work, "config", "branch.feat.harnessBase", "doc")
    head = _git(work, "rev-parse", "HEAD").strip()
    assert local_check.base_branch(work, "origin", head, branch="feat") == "doc"
    assert local_check.base_branch(work, "origin", head, explicit="dev", branch="feat") == "dev"
    _git(work, "rm", "-q", "harness/AGENTS.md")
    _git(work, "commit", "-qm", "drop rules")
    head = _git(work, "rev-parse", "HEAD").strip()
    local_check.run(local_check.Target(work, head, "feat", "origin/dev"))
    assert calls, "기준 브랜치에 규칙 파일이 있으면 지운 커밋도 Docker 검사를 돈다"


def test_precheck_main_runs_and_pushing_to_a_base_branch_uses_it(team, monkeypatch, capsys):
    import precheck
    work, calls = team
    monkeypatch.setattr(precheck, "secret_check", lambda *a: 0)
    assert precheck.main(["--repo", str(work), "--no-cache"]) == 0
    assert "기준 origin/dev" in capsys.readouterr().out
    head = _git(work, "rev-parse", "HEAD").strip()
    assert local_check.base_branch(work, "origin", head, branch="dev") == "dev"
    _git(work, "update-ref", "refs/remotes/origin/doc", head)
    assert local_check.base_branch(work, "origin", head, branch="dev") == "dev"
    assert local_check.base_branch(work, "origin", head) == "doc"
