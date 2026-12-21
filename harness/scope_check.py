"""PR의 역할 폴더 확인: push 직전 검사의 사람 브랜치 판정을 PR에서 한 번 더 돈다.

팀 저장소의 PR 확인 워크플로(pull_request)가 이 하네스 저장소를 받아 실행한다. PR 코드는 실행하지 않는다.
판정은 push 직전 검사와 같은 규칙을 쓰고, push한 사람 대신 PR 작성자 계정으로 본다.
담당 밖 폴더는 Plane 대신 PR 본문의 "고칠 폴더: ml/serving, libs/x" 줄로 허용한다. 팀 저장소는 공개 저장소라
워크플로에 Plane 키를 두지 않는다. 그 줄이 정당한지는 CODEOWNERS로 지정되는 폴더 담당 리뷰어가 본다.

사용(워크플로가 환경 변수로 값을 넘긴다)
  python harness/scope_check.py pr
  환경 변수: GH_TOKEN, REPO, PR_NUMBER, PR_AUTHOR, PR_BODY, HEAD_REF, BASE_REF, SAME_REPO
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from harness.agent_check import (
    ROLES_FILE,
    human_outside,
    role_scopes,
    scope_problems,
)

BODY_HINT = "담당 밖 폴더를 고쳐야 하면 PR 본문에 `고칠 폴더: ml/serving` 같은 줄을 적는다(여러 개면 쉼표로 나눈다)"
_FOLDER_LINE = re.compile(r"^\s*(?:[-*]\s*)?\**고칠 폴더\**\s*[:：]\s*(.+?)\s*$")

# ---- 판단 ----


def body_folders(body: str) -> list[str]:
    """PR 본문의 '고칠 폴더:' 줄에서 폴더 목록을 읽는다. 백틱과 앞뒤 /는 뗀다."""
    folders: list[str] = []
    for line in (body or "").splitlines():
        m = _FOLDER_LINE.match(line)
        if not m:
            continue
        for part in re.split(r"[,，、]", m.group(1)):
            f = part.strip().strip("`").strip().strip("/")
            if f and f not in folders:
                folders.append(f)
    return folders


def judge(changed, author: str, roles: dict, branch: str, body: str) -> tuple[bool, list[str]]:
    """(통과 여부, 요약 줄)."""
    folders = body_folders(body)
    if branch.startswith("agent/"):
        return judge_agent(changed, author, roles, folders)
    outside, own = human_outside(changed, author, roles, folders)
    if own is None:
        return True, [f"PR 작성자 `{author}`은 harness/roles.json에 역할이 없어 역할 폴더 검사를 하지 않았다."]
    if not outside:
        extra = f" PR 본문의 고칠 폴더({', '.join(folders)})도 허용했다." if folders else ""
        return True, ["바뀐 파일이 모두 작성자의 역할 폴더나 공용 폴더 안이다." + extra]
    shown = ", ".join(outside[:10]) + (f" 외 {len(outside) - 10}개" if len(outside) > 10 else "")
    found = ", ".join(folders) if folders else "없음"
    return False, [f"역할 폴더({', '.join(own)})와 PR 본문의 고칠 폴더({found}) 밖의 파일이다: {shown}", BODY_HINT]


def judge_agent(changed, author: str, roles: dict, folders: list[str]) -> tuple[bool, list[str]]:
    """에이전트 브랜치: push 직전 검사처럼 고칠 폴더가 있으면 그 폴더만, 없으면 역할 폴더만 허용한다."""
    scopes, why = role_scopes(author, roles)
    if why:
        return False, [f"에이전트 브랜치인데 {why}"]
    allowed, label = (folders, "PR 본문의 고칠 폴더") if folders else (scopes, "역할 폴더")
    problems = scope_problems(changed, allowed, label)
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


def pr_body(repo: str, number: str) -> str:
    out = subprocess.run(["gh", "api", f"repos/{repo}/pulls/{number}", "--jq", ".body // \"\""], check=False,
                         capture_output=True, text=True, encoding="utf-8")
    if out.returncode != 0:
        raise RuntimeError(f"GitHub API 오류(PR 본문): {out.stderr.strip()[-300:]}")
    return out.stdout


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
    except RuntimeError as err:
        return finish(False, [f"{err}. 잠시 뒤 다시 실행(Re-run)을 누른다."])
    changed = []
    for f in files:  # 이름을 바꾼 파일은 옛 위치도 바뀐 파일로 본다(push 직전 검사의 --no-renames와 같다)
        for path in (f.get("filename"), f.get("previous_filename")):
            if path and path not in changed:
                changed.append(path)
    roles = json.loads(ROLES_FILE.read_text(encoding="utf-8"))
    body = env.get("PR_BODY")
    if body is None:  # PR_BODY를 넘기지 않는 옛 워크플로 사본
        try:
            body = pr_body(repo, number)
        except RuntimeError as err:
            return finish(False, [f"{err}. 잠시 뒤 다시 실행(Re-run)을 누른다."])
    return finish(*judge(changed, env.get("PR_AUTHOR", ""), roles, env.get("HEAD_REF", ""), body))


if __name__ == "__main__":
    sys.exit(main())
