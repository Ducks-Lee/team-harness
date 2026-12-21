"""PR의 역할 폴더 확인: push 직전 검사의 사람 브랜치 판정을 PR에서 한 번 더 돈다.

팀 저장소의 PR 확인 워크플로(pull_request_target)가 이 하네스 저장소를 받아 실행한다. PR 코드는 받지도 실행하지도 않는다.
판정은 push 직전 검사와 같은 함수(agent_check.human_scope_problems)를 쓰고, push한 사람 대신 PR 작성자 계정으로 본다.
태스크 번호는 PR 브랜치 이름에서 먼저 찾고, 없으면 커밋 메시지와 PR 제목에서 찾는다.
Plane 키(PLANE_API_KEY)와 Plane 위치 값이 없으면 역할 폴더와 공용 폴더만 허용하고 그 사실을 적는다.

사용(워크플로가 환경 변수로 값을 넘긴다)
  python harness/scope_check.py pr
  환경 변수: GH_TOKEN, REPO, PR_NUMBER, PR_AUTHOR, PR_TITLE, HEAD_REF, BASE_REF, SAME_REPO,
            PLANE_API_KEY, PLANE_BASE_URL, PLANE_WORKSPACE, PLANE_PROJECT_ID, PLANE_PROJECT_IDENTIFIER(없어도 됨)
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from harness import task_scope
from harness.agent_check import (
    ROLES_FILE,
    human_outside,
    human_scope_problems,
    role_scopes,
    scope_problems,
)

# ---- 판단 ----

def judge(changed, author: str, roles: dict, branch: str, messages, cfg, why_no_cfg: str,
          resolve=task_scope.resolve) -> tuple[bool, list[str]]:
    """(통과 여부, 요약 줄)."""
    if branch.startswith("agent/"):
        return judge_agent(changed, author, roles, branch, messages, cfg, why_no_cfg, resolve)
    outside, own = human_outside(changed, author, roles)
    if own is None:
        return True, [f"PR 작성자 `{author}`은 harness/roles.json에 역할이 없어 역할 폴더 검사를 하지 않았다."]
    if not outside:
        return True, ["바뀐 파일이 모두 작성자의 역할 폴더나 공용 폴더 안이다."]
    found = resolve(branch, messages, cfg, why_no_cfg)
    problems = human_scope_problems(changed, author, roles, found.folders, found.refs, found.plane_problem)
    if not problems:
        return True, [f"역할 밖 파일은 태스크 {', '.join(found.refs)}의 '고칠 폴더' 안이다."]
    return False, problems


def judge_agent(changed, author: str, roles: dict, branch: str, messages, cfg, why_no_cfg: str,
                resolve=task_scope.resolve) -> tuple[bool, list[str]]:
    """에이전트 브랜치: push 직전 검사처럼 태스크 '고칠 폴더'가 있으면 그 폴더만, 없으면 역할 폴더만 허용한다."""
    scopes, why = role_scopes(author, roles)
    if why:
        return False, [f"에이전트 브랜치인데 {why}"]
    found = resolve(branch, messages, cfg, why_no_cfg)
    allowed, label = (found.folders, "태스크의 고칠 폴더") if found.folders else (scopes, "역할 폴더")
    problems = scope_problems(changed, allowed, label)
    if found.plane_problem and not found.folders:
        problems += [f"{found.plane_problem}. 그래서 역할 폴더로 판정했다"] if problems else []
    if problems:
        return False, problems
    return True, [f"에이전트 브랜치의 바뀐 파일이 모두 {label}({', '.join(allowed)}) 안이다."]


def release_pr(head_ref: str, base_ref: str, same_repo: bool) -> bool:
    return same_repo and head_ref == "dev" and base_ref == "main"


# ---- 인프라(gh) ----

def gh_pages(path: str) -> list:
    out = subprocess.run(["gh", "api", "--paginate", "--slurp", path], check=False, capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(f"GitHub API 오류({path}): {out.stderr.strip()[-300:]}")
    return [x for page in json.loads(out.stdout) for x in page]


def finish(ok: bool, lines: list[str]) -> int:
    with open(os.environ.get("GITHUB_STEP_SUMMARY", os.devnull), "a", encoding="utf-8") as fh:
        fh.write("## 역할 폴더 확인\n\n" + "\n".join(f"- {line}" for line in lines) + "\n")
    print("\n".join(lines))
    return 0 if ok else 1


def main(argv=None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if args[:1] != ["pr"]:
        print(__doc__)
        return 2
    env = os.environ
    if release_pr(env.get("HEAD_REF", ""), env.get("BASE_REF", ""), env.get("SAME_REPO") == "true"):
        return finish(True, ["dev에서 main으로 가는 PR이다. dev의 변경은 dev로 들어올 때 확인했다."])
    repo, number = env["REPO"], env["PR_NUMBER"]
    try:
        files = gh_pages(f"repos/{repo}/pulls/{number}/files?per_page=100")
        commits = gh_pages(f"repos/{repo}/pulls/{number}/commits?per_page=100")
    except RuntimeError as err:
        return finish(False, [f"{err}. 잠시 뒤 다시 실행(Re-run)을 누른다."])
    changed = []
    for f in files:  # 이름을 바꾼 파일은 옛 위치도 바뀐 파일로 본다(push 직전 검사의 --no-renames와 같다)
        for path in (f.get("filename"), f.get("previous_filename")):
            if path and path not in changed:
                changed.append(path)
    messages = [c.get("commit", {}).get("message", "") for c in commits] + [env.get("PR_TITLE", "")]
    roles = json.loads(ROLES_FILE.read_text(encoding="utf-8"))
    cfg, why = task_scope.config_from(dict(env))
    if cfg is None and not env.get("PLANE_API_KEY"):
        why = "저장소 비밀값 PLANE_API_KEY가 없어 Plane을 읽지 않았다"
    return finish(*judge(changed, env.get("PR_AUTHOR", ""), roles, env.get("HEAD_REF", ""), messages, cfg, why))


if __name__ == "__main__":
    sys.exit(main())
