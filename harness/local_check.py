"""push 직전 검사를 한 커밋에 대해 끝까지 돌린다(미리 검사 명령과 push 직전 훅이 같이 쓴다).

순서
  1. 기준 브랜치(origin/dev)와의 갈림점(merge-base)과 바뀐 파일을 구해 검사 범위를 정한다.
     사람 브랜치(agent/ 아님)는 역할·공용 폴더·태스크 '고칠 폴더' 밖 파일이 있으면 여기서 바로 실패한다(통과 기록보다 먼저 본다).
  2. 같은 (커밋, 갈림점, 하네스 판, 작업 폴더 깨끗함) 묶음의 통과 기록이 있으면 다시 돌리지 않는다.
  3. 에이전트 규칙(agent/ 브랜치): 보호 파일, 역할 폴더, 첫 커밋 테스트, 잠긴 테스트를 git 기록으로 본다.
  4. 검증 절차 파일이 바뀌었으면 절차 점검을 돌린다.
  5. Docker에서 하네스 검사(규칙 파일, 코드 모양·계층, ML 동작 보존), 폴더 테스트, 에이전트 테스트 선행 실패·최종 통과를 동시에 돌린다.
  6. 모두 통과하면 통과 기록을 .git/harness/pass-records.json에 남긴다.

계층: 범위·열쇠 판단은 local_plan(순수 함수), 컨테이너 실행은 docker_runner, 여기서는 흐름만 조립한다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent)) if str(Path(__file__).resolve().parent.parent) not in sys.path else None
from harness import local_plan  # noqa: E402
from harness.paths import HARNESS_HOME, harness_version  # noqa: E402

HERE = Path(__file__).resolve().parent
MAX_RECORDS = 50


# ---- 컨테이너 안에서 돌릴 명령(판단만) ----

FOLDER_TEST_SCRIPTS = {
    "recommendation_api": (
        'export PYTHONPATH="$PWD:$PWD/data-pipeline:$PWD/data-pipeline/data06:$PWD/web" && '
        "cd web/recommendation_api && python -m pytest -q -p no:cacheprovider"),
    "data": (
        # 일부 시험이 저장소 루트의 mlops를 불러오므로 루트를 불러오기 경로에 둔다.
        'export PYSPARK_PYTHON=python PYTHONPATH="$PWD"; f=0; (cd data-pipeline && python -B -m unittest discover -s tests) || f=1; '
        "for d in ml/rec_model/tests ml/rec_model/evaluation/tests ml/retraining/tests ml/conversion_model/tests; do "
        'PYTHONPATH=data-pipeline python -B -m unittest discover -s "$d" -p "test_*.py" || f=1; done; '
        'PYTHONPATH= python -B -m unittest discover -s mlops -p "test_*.py" || f=1; exit $f'),
    "store": (
        "f=0; (cd web && python manage.py test store) || f=1; node --test web/tests/*.test.cjs || f=1; exit $f"),
}


def harness_check_script(scope: local_plan.Scope, quality_change: bool) -> str:
    parts = ["f=0", "python /harness/harness/rules_check.py --root /w || f=1"]
    for folder in scope.ruff_folders:
        parts.append(f"python /harness/harness/ruff_baseline.py check {folder} || f=1")
    if scope.ml and not quality_change:
        parts.append("PYTHONPATH=data-pipeline python /harness/harness/ml_quality/check.py check || f=1")
    parts.append("exit $f")
    return "; ".join(parts)


def agent_run_script(kind: str, group: str) -> str:
    """kind: red-run(첫 커밋에서 실패해야 함) 또는 green-run(최종 코드에서 통과해야 함)."""
    return f"PYSPARK_PYTHON=python python /harness/harness/agent_check.py {kind} --repo /w --plan /plan/plan.json --group {group}"


CHILD_ENV = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}  # Windows 기본 인코딩(CP949)으로 한글이 깨지지 않게


# ---- git 연동 ----

def git(repo: Path, *args: str, check: bool = True) -> str:
    out = subprocess.run(["git", "-C", str(repo), "-c", "core.quotepath=false", *args],
                         capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and out.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} 실패: {out.stderr.strip()}")
    return out.stdout


def has_harness_rules(repo: Path, commit: str) -> bool:
    """하네스가 들어온 커밋인지 본다. doc, infra처럼 dev를 아직 받지 않은 브랜치에는 규칙 파일과 검사 이미지용 의존성 목록이 없다."""
    return bool(git(repo, "cat-file", "-t", f"{commit}:harness/AGENTS.md", check=False).strip())


BASE_CANDIDATES = ("dev", "doc", "infra")


def choose_base(counts: list[tuple[str, int | None]]) -> str | None:
    """[(브랜치 이름, 검사할 커밋에만 있고 그 브랜치에는 없는 커밋 수)] → 가장 가까운 브랜치.
    원격에 없는 브랜치는 수가 None이다. 수가 같으면 앞에 적힌 브랜치를 고른다."""
    best = None
    for name, n in counts:
        if n is not None and (best is None or n < best[1]):
            best = (name, n)
    return best[0] if best else None


def base_branch(repo: Path, remote: str, head: str, explicit: str | None = None, branch: str | None = None) -> str:
    """바뀐 파일을 셀 기준 브랜치. 팀은 dev, doc, infra에서 따로 일하므로 그중 검사할 커밋과 가장 가까운 것을 고른다.
    --base로 주거나 브랜치에 git config branch.<이름>.harnessBase를 적으면 그대로 쓴다(어림이 틀릴 때, 예: doc 커밋을 dev로 옮기는 브랜치).
    git config harness.baseBranch(기본 dev)는 수가 같을 때 먼저 고를 브랜치다."""
    if not explicit and branch:
        explicit = git(repo, "config", "--get", f"branch.{branch}.harnessBase", check=False).strip()
    if explicit:
        return explicit
    first = git(repo, "config", "--get", "harness.baseBranch", check=False).strip() or "dev"
    extra = git(repo, "config", "--get", "harness.baseBranches", check=False).split() or list(BASE_CANDIDATES)
    names = list(dict.fromkeys([first, *extra]))
    if branch in names:  # dev, doc, infra에 바로 올리면 그 브랜치가 기준이다
        return branch
    counts = []
    for name in names:
        ref = f"{remote}/{name}"
        if not git(repo, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}", check=False).strip():
            counts.append((name, None))
            continue
        counts.append((name, int(git(repo, "rev-list", "--count", f"{ref}..{head}").strip() or 0)))
    return choose_base(counts) or first


def git_dir(repo: Path) -> Path:
    raw = git(repo, "rev-parse", "--git-common-dir").strip()
    path = Path(raw)
    return path if path.is_absolute() else (repo / path).resolve()


def is_clean(repo: Path) -> bool:
    return git(repo, "status", "--porcelain", "--untracked-files=no").strip() == ""


def changed_files(repo: Path, base: str, head: str) -> list[str]:
    raw = git(repo, "diff", "--no-renames", "--name-only", "-z", base, head)
    return [p for p in raw.split("\0") if p]


def github_login(repo: Path) -> str | None:
    login = os.environ.get("HARNESS_GITHUB_LOGIN") or git(repo, "config", "--get", "harness.githubLogin", check=False).strip()
    if login:
        return login
    try:
        out = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return None
    return out.stdout.strip() or None if out.returncode == 0 else None


# ---- 통과 기록 ----

def records_path(repo: Path) -> Path:
    return git_dir(repo) / "harness" / "pass-records.json"


def load_records(repo: Path) -> list[dict]:
    try:
        return json.loads(records_path(repo).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def save_record(repo: Path, key: dict) -> None:
    path = records_path(repo)
    path.parent.mkdir(parents=True, exist_ok=True)
    records = [r for r in load_records(repo) if any(r.get(k) != v for k, v in key.items())]
    records.append({**key, "passed_at": datetime.now().isoformat(timespec="seconds")})
    path.write_text(json.dumps(records[-MAX_RECORDS:], ensure_ascii=False, indent=1), encoding="utf-8")


# ---- 흐름 ----

@dataclass
class Target:
    repo: Path
    head: str
    branch: str | None
    base_ref: str = "origin/dev"
    quality_change: bool = False


@dataclass
class Outcome:
    ok: bool
    lines: list[str] = field(default_factory=list)
    reused: bool = False
    key: dict = field(default_factory=dict)
    partial: bool = False  # Docker 검사를 건너뛰었다(하네스가 아직 없는 브랜치). 통과 표시를 붙이지 않는다


def make_key(target: Target, merge_base: str, login: str | None) -> dict:
    """에이전트 브랜치는 검사가 더 많으므로(2장) 브랜치 종류와 push한 사람도 열쇠에 넣는다."""
    key = local_plan.record_key(target.head, merge_base, harness_version(), is_clean(target.repo))
    agent = is_agent_branch(target.branch)
    key.update(quality_change=target.quality_change, agent_branch=agent, login=(login or "") if agent else "",
               task_scope=" ".join(branch_scope(target.repo, target.branch)) if agent else "")
    return key


def is_agent_branch(branch: str | None) -> bool:
    return (branch or "").startswith("agent/")


def _child(cmd: list[str], extra_env: dict | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                          env={**os.environ, **CHILD_ENV, **(extra_env or {})})


def branch_scope(repo: Path, branch: str | None) -> list[str]:
    """Hermes가 태스크를 시작할 때 남긴 태스크의 '고칠 폴더'(git config branch.<브랜치>.harnessScope)."""
    if not branch:
        return []
    return git(repo, "config", "--get", f"branch.{branch}.harnessScope", check=False).split()


def commit_messages(repo: Path, base: str, head: str) -> list[str]:
    raw = git(repo, "log", "--format=%B%x00", f"{base}..{head}", check=False)
    return [m.strip() for m in raw.split("\0") if m.strip()]


@dataclass
class HumanScope:
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def human_scope(target: Target, merge_base: str, resolve_task=None) -> HumanScope:
    """사람이 만든 브랜치의 역할 폴더 검사(막음). 역할·공용 폴더 밖 파일이 있을 때만 태스크와 Plane을 본다.
    resolve_task: 시험에서 바꿔 끼우는 (브랜치, 커밋 메시지) → TaskScope 함수."""
    if is_agent_branch(target.branch):
        return HumanScope()
    from harness import task_scope
    from harness.agent_check import ROLES_FILE, human_outside, human_scope_problems
    roles = json.loads(ROLES_FILE.read_text(encoding="utf-8"))
    login = github_login(target.repo)
    if not login:
        return HumanScope(problems=["GitHub 로그인 이름을 몰라 역할 폴더를 확인하지 못했다"
                                    "(gh auth login 또는 git config harness.githubLogin <이름>)"])
    changed = changed_files(target.repo, merge_base, target.head)
    outside, own = human_outside(changed, login, roles)
    if own is None:
        return HumanScope(notes=[f"[알림] `{login}`은 harness/roles.json에 역할이 없어 역할 폴더 검사를 하지 않았다"])
    if not outside:
        return HumanScope()
    if resolve_task is None:
        def resolve_task(branch, messages):
            cfg, why = task_scope.local_config()
            return task_scope.resolve(branch, messages, cfg, why)
    found = resolve_task(target.branch or "", commit_messages(target.repo, merge_base, target.head))
    return HumanScope(problems=human_scope_problems(changed, login, roles, found.folders, found.refs, found.plane_problem))


def _agent_checks(target: Target, base_sha: str, workdir: Path, login: str | None) -> tuple[list[str], dict | None]:
    """에이전트 규칙(git 기록만 봄)과 선행 실패 계획. agent/ 브랜치가 아니면 건너뛴다."""
    if not is_agent_branch(target.branch):
        return [], None
    problems = []
    checker = [sys.executable, str(HERE / "agent_check.py")]
    if not login:
        problems.append("GitHub 로그인 이름을 몰라 역할 폴더를 확인하지 못했다(gh auth login 또는 git config harness.githubLogin <이름>)")
    else:
        extra = branch_scope(target.repo, target.branch)
        out = _child([*checker, "check", "--repo", str(target.repo), "--base", base_sha, "--head", target.head,
                      "--author", login, "--branch", target.branch, *(["--task-scope", *extra] if extra else [])])
        if out.returncode != 0:  # 출력 모양과 상관없이 종료 코드로 판정한다
            found = [ln for ln in out.stdout.splitlines() if ln.startswith("문제 ")]
            problems += found or [f"에이전트 규칙 검사 실패: {(out.stdout + out.stderr).strip()[-500:]}"]
    plan_out = _child([*checker, "red-plan", "--repo", str(target.repo), "--base", base_sha, "--head", target.head])
    if plan_out.returncode != 0:
        return problems + [f"첫 커밋 테스트 계획을 만들지 못했다: {plan_out.stderr.strip()[-300:]}"], None
    plan = json.loads(plan_out.stdout)
    (workdir / "plan").mkdir(exist_ok=True)
    (workdir / "plan" / "plan.json").write_text(json.dumps(plan, ensure_ascii=False), encoding="utf-8")
    problems += [f"확인 못 함: {line}" for line in plan.get("unsupported", [])]
    return problems, plan


def _verify_plans(scope: local_plan.Scope, head_dir: Path) -> list[str]:
    problems = []
    for rel in scope.verify_plans:
        path = head_dir / rel
        if not path.exists():
            continue  # 지운 절차 파일
        out = _child([sys.executable, str(HERE / "verify_plan_check.py"), str(path)], {"HARNESS_TEAM_REPO": str(head_dir)})
        if out.returncode != 0:
            problems.append(f"검증 절차 점검 실패: {rel}\n{out.stdout.strip()[-800:]}")
    return problems


def _docker_jobs(target, scope, plan, head_dir, first_dir, workdir):
    from harness.docker_runner import Job
    jobs = [Job("하네스 검사", "data", harness_check_script(scope, target.quality_change), head_dir)]
    for group in scope.groups:
        jobs.append(Job(f"폴더 테스트 {group}", group, FOLDER_TEST_SCRIPTS[group], head_dir, needs_db=group == "store"))
    if plan and plan.get("first_commit"):
        mount = ((workdir / "plan", "/plan"),)
        for group in plan.get("groups", []):
            jobs.append(Job(f"선행 실패 {group}", group, agent_run_script("red-run", group), first_dir,
                            needs_db=group == "store", extra_mounts=mount))
            jobs.append(Job(f"최종 통과 {group}", group, agent_run_script("green-run", group), head_dir,
                            needs_db=group == "store", extra_mounts=mount))
    return jobs


def _run_docker(target, scope, plan, workdir: Path, log_dir: Path) -> tuple[list[str], list[str]]:
    from harness import docker_runner as dr
    ready, why = dr.docker_ready()
    if not ready:
        return [why], []
    head_dir = dr.export_commit(target.repo, target.head, workdir / "head")
    first_dir = None
    if plan and plan.get("first_commit"):
        first_dir = dr.export_commit(target.repo, plan["first_commit"], workdir / "first")
    jobs = _docker_jobs(target, scope, plan, head_dir, first_dir, workdir)
    from concurrent.futures import ThreadPoolExecutor
    groups = sorted({j.group for j in jobs})
    try:  # 없는 이미지는 동시에 만든다
        with ThreadPoolExecutor(max_workers=len(groups)) as pool:
            built = pool.map(lambda g: dr.ensure_image(target.repo, target.head, g, log_dir / f"build-{g}.log"), groups)
            images = dict(zip(groups, built))
    except dr.DockerError as err:
        return [str(err)], []
    session = dr.Session(HARNESS_HOME, log_dir)
    try:
        results = dr.run_parallel(session, [(j, images[j.group]) for j in jobs])
    finally:
        session.close()
    problems, timing = [], []
    for r in results:
        timing.append(f"{r.name}: {'통과' if r.rc == 0 else '실패'} ({r.seconds:.0f}초)")
        if r.rc != 0:
            try:
                tail = r.log.read_text(encoding="utf-8", errors="replace").splitlines()[-25:]
            except OSError:
                tail = ["(기록 파일이 없다)"]
            problems.append(f"{r.name} 실패 (전체 기록: {r.log})\n    " + "\n    ".join(tail))
    return problems, timing


def run(target: Target, use_cache: bool = True) -> Outcome:
    started = time.monotonic()
    try:
        base_sha = git(target.repo, "rev-parse", "--verify", f"{target.base_ref}^{{commit}}").strip()
    except RuntimeError:
        return Outcome(False, [f"기준 브랜치 {target.base_ref}를 찾지 못했다. `git fetch origin`을 먼저 실행한다"])
    merge_base = git(target.repo, "merge-base", base_sha, target.head).strip()
    login = github_login(target.repo) if is_agent_branch(target.branch) else None
    key = make_key(target, merge_base, login)
    human = human_scope(target, merge_base)
    notes = human.notes
    if human.problems:  # push가 막힐 것이므로 오래 걸리는 Docker 검사는 돌리지 않는다
        return Outcome(False, [*notes, "[실패] 아래를 고친 뒤 다시 돌린다."] + [f"  - {p}" for p in human.problems], False, key)
    if (not is_agent_branch(target.branch) and not has_harness_rules(target.repo, target.head)
            and not has_harness_rules(target.repo, base_sha)):
        return Outcome(True, [*notes, f"이 커밋({target.head[:12]})과 기준 {target.base_ref}에는 하네스 규칙 파일(harness/AGENTS.md)이 없다. "
                                      "dev가 아직 병합되지 않은 브랜치이므로 비밀값 점검과 역할 폴더 확인만 하고 Docker 검사는 건너뛴다."],
                       False, key, partial=True)
    if use_cache and local_plan.find_reusable(load_records(target.repo), key):
        return Outcome(True, [f"같은 커밋의 통과 기록이 있어 검사를 다시 돌리지 않았다({target.head[:12]})", *notes], True, key)
    scope = local_plan.decide_scope(changed_files(target.repo, merge_base, target.head))
    lines = [f"검사 대상 커밋 {target.head[:12]}, 기준 {target.base_ref}와의 갈림점 {merge_base[:12]}", *scope.notes(), *notes]
    log_dir = git_dir(target.repo) / "harness" / "logs" / datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="harness-") as tmp:
        workdir = Path(tmp)
        problems, plan = _agent_checks(target, base_sha, workdir, login)
        from harness import docker_runner as dr
        head_dir = dr.export_commit(target.repo, target.head, workdir / "verify")
        problems += _verify_plans(scope, head_dir)
        docker_problems, timing = _run_docker(target, scope, plan, workdir, log_dir)
    problems += docker_problems
    lines += timing
    lines.append(f"걸린 시간: {time.monotonic() - started:.0f}초")
    if problems:
        return Outcome(False, lines + ["", "[실패] 아래를 고친 뒤 다시 돌린다."] + [f"  - {p}" for p in problems], False, key)
    save_record(target.repo, key)
    return Outcome(True, lines + ["[통과] 모든 검사를 통과했다."], False, key)
