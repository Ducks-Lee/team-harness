"""git, gh, 미리 검사 호출(인프라). 시험에서는 같은 메서드를 가진 가짜로 바꿔 끼운다."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


class GitError(RuntimeError):
    pass


def _run(args: list[str], cwd: Path | str, check: bool = True, timeout: int = 1800,
         env: dict | None = None) -> subprocess.CompletedProcess:
    proc = subprocess.run(args, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, check=False, env={**os.environ, **env} if env else None)
    if check and proc.returncode != 0:
        raise GitError(f"{' '.join(args[:3])} 실패: {(proc.stderr or proc.stdout).strip()[-400:]}")
    return proc


class GitOps:
    def __init__(self, harness_home: Path):
        self.harness_home = harness_home

    def new_worktree(self, repo: Path, path: Path, branch: str, base: str) -> None:
        _run(["git", "fetch", "origin", base], repo)
        path.parent.mkdir(parents=True, exist_ok=True)
        _run(["git", "worktree", "add", "-b", branch, str(path), f"origin/{base}"], repo)

    def base_commit(self, repo: Path, base: str) -> str:
        """마지막으로 받은 기준 브랜치(origin/<base>) 커밋. 생존 신호에 '이 PC가 읽은 규칙 판'으로 올린다."""
        return _run(["git", "rev-parse", f"refs/remotes/origin/{base}"], repo, check=False).stdout.strip()

    def set_branch_scope(self, repo: Path, branch: str, folders: tuple[str, ...]) -> None:
        """이 태스크 브랜치에서 고칠 수 있는 폴더. push 직전 검사(local_check)가 역할 폴더 대신 쓴다."""
        key = f"branch.{branch}.harnessScope"
        _run(["git", "config", "--unset-all", key], repo, check=False)
        if folders:
            _run(["git", "config", key, " ".join(folders)], repo)

    def branch_exists(self, repo: Path, branch: str) -> bool:
        """이 PC에 있거나 원격(origin)에 있는 브랜치. 원격에 남은 옛 브랜치와 같은 이름이면 push가 거절된다."""
        if _run(["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}"], repo, check=False).returncode == 0:
            return True
        r = _run(["git", "ls-remote", "--exit-code", "--heads", "origin", branch], repo, check=False, timeout=60)
        if r.returncode in (0, 2):  # 2: 원격에 그 브랜치가 없다
            return r.returncode == 0
        raise RuntimeError(f"원격 브랜치를 확인하지 못했습니다: {(r.stderr or r.stdout).strip()[:200]}")

    def local_only_work(self, path: Path, pushed_sha: str) -> list[str]:
        """작업 폴더를 지우면 사라질 것: 커밋하지 않은 변경, PR에 들어가지 않은 커밋."""
        found = []
        if not path.exists():
            return found
        if _run(["git", "status", "--porcelain"], path, check=False).stdout.strip():
            found.append("커밋하지 않은 변경")
        out = _run(["git", "rev-list", "--count", f"{pushed_sha}..HEAD"], path, check=False)
        if out.returncode != 0 or not out.stdout.strip().isdigit():
            found.append("PR에 들어간 커밋과 비교하지 못함")
        elif int(out.stdout.strip()) > 0:
            found.append(f"PR에 없는 커밋 {out.stdout.strip()}개")
        return found

    def remove_worktree(self, repo: Path, path: Path, branch: str) -> tuple[bool, bool]:
        """작업 폴더를 지우고 브랜치는 병합된 경우에만 지운다(-d). (폴더를 지웠는지, 브랜치를 지웠는지)."""
        if path.exists() and _run(["git", "worktree", "remove", str(path)], repo, check=False).returncode != 0:
            return False, False  # 다른 프로그램이 폴더를 쓰는 중일 수 있다. 다음에 다시 한다
        self.set_branch_scope(repo, branch, ())
        # -d는 브랜치가 따라가는 원격 브랜치(origin/dev)에 병합됐는지 본다. 그 원격 브랜치를 먼저 받아야 병합을 안다.
        upstream = _run(["git", "rev-parse", "--abbrev-ref", f"{branch}@{{upstream}}"], repo, check=False).stdout.strip()
        if "/" in upstream:
            remote, ref = upstream.split("/", 1)
            _run(["git", "fetch", "-q", remote, ref], repo, check=False, timeout=120)
        return True, _run(["git", "branch", "-d", branch], repo, check=False).returncode == 0

    def head(self, path: Path) -> str:
        return _run(["git", "rev-parse", "HEAD"], path).stdout.strip()

    def is_clean(self, path: Path) -> bool:
        return _run(["git", "status", "--porcelain"], path).stdout.strip() == ""

    def has_commits(self, path: Path, base: str) -> bool:
        out = _run(["git", "rev-list", "--count", f"origin/{base}..HEAD"], path, check=False).stdout.strip()
        return out.isdigit() and int(out) > 0

    def precheck(self, path: Path, base: str, quality_change: bool = False) -> tuple[bool, str]:
        """하네스 미리 검사. 같은 커밋의 통과 기록이 있으면 1초 남짓에 끝난다. (통과 여부, 마지막 줄)."""
        args = [sys.executable, str(self.harness_home / "precheck.py"), "--base", base]
        proc = _run(args + (["--quality-change"] if quality_change else []), path, check=False, timeout=3600)
        lines = [line for line in (proc.stdout + proc.stderr).splitlines() if line.strip()]
        return proc.returncode == 0, (lines[-1].strip() if lines else "")

    def push(self, path: Path, branch: str, sha: str, quality_change: bool = False) -> None:
        """승인한 커밋(sha)만 올린다. 그 사이 브랜치에 새 커밋이 생겼어도 그 커밋은 올라가지 않는다."""
        # push 직전 검사가 품질 변경 태스크를 알 수 있게 넘긴다(harness/push_hook.py).
        _run(["git", "push", "origin", f"{sha}:refs/heads/{branch}"], path, timeout=3600,
             env={"HARNESS_QUALITY_CHANGE": "1"} if quality_change else None)

    def update_pr_body(self, path: Path, url: str, body: str) -> None:
        proc = subprocess.run(["gh", "pr", "edit", url, "--body-file", "-"], cwd=str(path), input=body,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if proc.returncode != 0:
            raise GitError(f"PR 본문을 고치지 못했다: {(proc.stderr or proc.stdout).strip()[-300:]}")

    def find_pr(self, path: Path, branch: str, base: str = "") -> str:
        """이 브랜치에서 기준 브랜치로 가는 열린 PR 주소. 없으면 빈 값."""
        proc = _run(["gh", "pr", "list", "--head", branch, *(["--base", base] if base else []), "--state", "open",
                     "--json", "url", "--limit", "1"], path, check=False)
        if proc.returncode != 0:
            raise GitError(f"PR 목록을 읽지 못했다: {(proc.stderr or proc.stdout).strip()[-300:]}")
        found = json.loads(proc.stdout or "[]")
        return found[0]["url"] if found else ""

    def create_pr(self, path: Path, base: str, branch: str, title: str, body: str) -> str:
        proc = subprocess.run(
            ["gh", "pr", "create", "--base", base, "--head", branch, "--title", title, "--body-file", "-"],
            cwd=str(path), input=body, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
        if proc.returncode != 0:
            raise GitError(f"PR을 만들지 못했다: {(proc.stderr or proc.stdout).strip()[-400:]}")
        return proc.stdout.strip().splitlines()[-1]

    def pr_state(self, repo: Path, url: str) -> tuple[str | None, str]:
        """(상태 OPEN·MERGED·CLOSED, PR 머리 커밋 SHA)."""
        proc = _run(["gh", "pr", "view", url, "--json", "state,headRefOid"], repo, check=False)
        if proc.returncode != 0:
            return None, ""
        data = json.loads(proc.stdout or "{}")
        return data.get("state"), data.get("headRefOid", "")

    def agent_prs(self, repo: Path) -> list[dict]:
        proc = _run(["gh", "pr", "list", "--state", "open", "--json", "number,title,headRefName,author,url",
                     "--limit", "100"], repo, check=False)
        if proc.returncode != 0:
            return []
        return [p for p in json.loads(proc.stdout or "[]") if str(p.get("headRefName", "")).startswith("agent/")]

    # ---- 변동 알림용 읽기 ----

    def open_prs(self, repo: Path) -> list[dict]:
        """열린 PR: {number, author, asked(검토 요청 받은 계정들), updated, checks(검사 묶음)}.

        검사를 다시 돌려도 PR 수정 시각은 바뀌지 않을 수 있어 검사 묶음을 목록에서 함께 읽는다."""
        proc = _run(["gh", "pr", "list", "--state", "open", "--json",
                     "number,author,reviewRequests,updatedAt,statusCheckRollup", "--limit", "500"],
                    repo, check=False, timeout=120)
        if proc.returncode != 0:
            raise GitError(f"PR 목록을 읽지 못했다: {(proc.stderr or proc.stdout).strip()[-300:]}")
        return [{"number": p["number"], "author": (p.get("author") or {}).get("login", ""),
                 "asked": [r.get("login", "") for r in p.get("reviewRequests") or [] if r.get("login")],
                 "updated": p.get("updatedAt", ""), "checks": p.get("statusCheckRollup") or []}
                for p in json.loads(proc.stdout or "[]")]

    def pr_detail(self, repo: Path, number: int) -> dict:
        """PR 하나의 리뷰, 댓글, 코드 줄 댓글, 검사, 머리 커밋, 상태. 형식은 watch.pr_events의 cur."""
        fields = "number,title,url,state,mergedBy,headRefOid,commits,reviews,comments,statusCheckRollup,updatedAt"
        proc = _run(["gh", "pr", "view", str(number), "--json", fields], repo, check=False, timeout=120)
        if proc.returncode != 0:
            raise GitError(f"PR #{number}을 읽지 못했다: {(proc.stderr or proc.stdout).strip()[-300:]}")
        p = json.loads(proc.stdout or "{}")
        lines = _run(["gh", "api", "--paginate", "--jq", ".[]", f"repos/{{owner}}/{{repo}}/pulls/{number}/comments"], repo,
                     check=False, timeout=120)
        if lines.returncode != 0:
            raise GitError(f"PR #{number} 코드 줄 댓글을 읽지 못했다: {(lines.stderr or lines.stdout).strip()[-300:]}")
        commits = p.get("commits") or []
        authors = (commits[-1].get("authors") or [{}]) if commits else [{}]

        def who(x: dict | None) -> str:
            return (x or {}).get("login", "")

        return {"number": p["number"], "title": p.get("title", ""), "url": p.get("url", ""), "state": p.get("state", ""),
                "merged_by": who(p.get("mergedBy")), "head": p.get("headRefOid", ""),
                "head_author": authors[0].get("login", ""), "updated": p.get("updatedAt", ""),
                "checks": p.get("statusCheckRollup") or [],
                "reviews": [{"id": str(r.get("id", "")), "actor": who(r.get("author")), "state": r.get("state", ""),
                             "text": r.get("body", "")} for r in p.get("reviews") or []],
                "comments": [{"id": str(c.get("id", "")), "actor": who(c.get("author")), "text": c.get("body", "")}
                             for c in p.get("comments") or []],
                "line_comments": [{"id": str(c.get("id", "")), "actor": who(c.get("user")), "text": c.get("body", ""),
                                   "where": f"{c.get('path', '')}:{c.get('line') or c.get('original_line') or ''}"}
                                  for c in (json.loads(x) for x in lines.stdout.splitlines() if x.strip())]}
