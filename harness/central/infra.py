"""외부 호출(인프라): Plane 읽기·등록, gh, git, 이 도구의 설정과 기록 파일.

시험에서는 같은 메서드를 가진 가짜로 바꿔 끼운다.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from harness.hermes_flow.plane import PlaneClient
from harness.hermes_flow.settings import Team, hermes_home, load_team, plane_api_key
from harness.rules_notify import repo_slug

from harness.central.digest import ArchiveFile, push_failure_lines
from harness.central.domain import Item, PullRequest

# ---- 설정 ----


@dataclass
class CentralSettings:
    team: Team
    team_repo: Path
    harness_repo: Path
    home: Path
    planner_channel_id: str = ""
    notice_channel_id: str = ""
    wbs_file: Path | None = None
    qa_skill_dir: Path | None = None  # 질문 봇 프로필의 skills/team-knowledge/team-rules
    knowledge_files: list[str] = field(default_factory=list)  # 팀 저장소 dev에서 읽을 규칙 파일
    archive_dir: Path | None = None  # 대화 기록 보관 폴더(Nextcloud 동기화 폴더). 매일 정리가 읽는다


DEFAULT_KNOWLEDGE = ["harness/AGENTS.md", "harness/context.md"]


def central_home() -> Path:
    return hermes_home() / "team_central"


def _opt_path(raw: dict, key: str) -> Path | None:
    return Path(raw[key]) if raw.get(key) else None


def load_central(home: Path | None = None) -> CentralSettings:
    home = home or central_home()
    path = home / "settings.json"
    if not path.is_file():
        raise FileNotFoundError(f"중앙 설정이 없습니다: {path}. 하네스 README의 중앙 Hermes 절을 따라 만들어 주세요")
    raw = json.loads(path.read_text(encoding="utf-8"))
    return CentralSettings(team=load_team(Path(raw["team_file"])), team_repo=Path(raw["team_repo"]),
                           harness_repo=Path(raw["harness_repo"]), home=home,
                           planner_channel_id=str(raw.get("planner_channel_id") or ""),
                           notice_channel_id=str(raw.get("notice_channel_id") or ""),
                           wbs_file=_opt_path(raw, "wbs_file"),
                           qa_skill_dir=_opt_path(raw, "qa_skill_dir"),
                           knowledge_files=raw.get("knowledge_files") or list(DEFAULT_KNOWLEDGE),
                           archive_dir=_opt_path(raw, "archive_dir"))


# ---- 기록 파일 ----

class JsonFile:
    """이 도구의 기록(예: 독려 보낸 날, 알린 PR). 잠금 파일로 예약 작업끼리 겹치지 않게 한다."""

    def __init__(self, path: Path):
        self.path = path
        self.lock = path.with_suffix(".lock")

    def read(self) -> dict:
        if not self.path.is_file():
            return {}
        return json.loads(self.path.read_text(encoding="utf-8"))

    def write(self, data: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        os.replace(tmp, self.path)

    @contextmanager
    def editing(self, wait_seconds: float = 30):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.time() + wait_seconds
        while True:
            try:
                fd = os.open(self.lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                break
            except FileExistsError:
                try:
                    stale = time.time() - self.lock.stat().st_mtime > 600
                except FileNotFoundError:
                    continue
                if stale:
                    self.lock.unlink(missing_ok=True)
                    continue
                if time.time() > deadline:
                    raise TimeoutError(f"기록 파일 잠금을 얻지 못했습니다: {self.lock}")
                time.sleep(0.2)
        try:
            data = self.read()
            yield data
            self.write(data)
        finally:
            os.close(fd)
            self.lock.unlink(missing_ok=True)


# ---- Plane ----

def _time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None


class CentralPlane(PlaneClient):
    """담당자 PC 흐름의 Plane 호출에 중앙 일에 필요한 읽기(완료 시각, 상태 묶음)와 초안 등록을 더한다."""

    def state_table(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.states()}

    def to_item(self, x: dict, states: dict[str, dict]) -> Item:
        st = states.get(x.get("state") or "", {})
        return Item(id=x["id"], ref=f"{self.identifier}-{x.get('sequence_id')}", name=x.get("name", ""),
                    state_group=st.get("group", ""), state_name=st.get("name", ""),
                    target_date=x.get("target_date"), completed_at=_time(x.get("completed_at")),
                    assignees=tuple(a["id"] if isinstance(a, dict) else a for a in x.get("assignees") or []),
                    description_html=x.get("description_html") or "")

    def all_items(self) -> list[Item]:
        states = self.state_table()
        return [self.to_item(x, states) for x in self._pages(self.project + "work-items")]

    def create_task(self, name: str, description_html: str, assignees: list[str], target_date: str | None,
                    priority: str) -> str:
        data = {"name": name, "description_html": description_html, "assignees": assignees, "priority": priority}
        if target_date:
            data["target_date"] = target_date
        made = self._call("POST", self.project + "work-items", data)
        return f"{self.identifier}-{made.get('sequence_id')}"


def plane_for(team: Team) -> CentralPlane:
    return CentralPlane(team.plane_base_url, team.workspace, team.project_id, team.project_identifier,
                        plane_api_key())


# ---- git·gh ----

class Git:
    def __init__(self, path: Path, remote: str = "origin"):
        self.path = path
        self.remote = remote

    def run(self, *args: str, check: bool = True) -> str:
        r = subprocess.run(["git", "-C", str(self.path), *args], capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)}: {r.stderr.strip()}")
        return r.stdout

    def fetch(self, branch: str) -> str:
        self.run("fetch", "-q", self.remote, branch)
        return self.run("rev-parse", f"{self.remote}/{branch}").strip()

    def branch(self) -> str:
        return self.run("branch", "--show-current").strip()

    def head(self) -> str:
        return self.run("rev-parse", "HEAD").strip()

    def known(self, sha: str) -> bool:
        return subprocess.run(["git", "-C", str(self.path), "cat-file", "-e", f"{sha}^{{commit}}"],
                              capture_output=True).returncode == 0

    def changed_files(self, old: str, new: str) -> list[str]:
        return [x for x in self.run("diff", "--name-only", f"{old}..{new}").splitlines() if x.strip()]

    def show(self, rev: str, path: str) -> str | None:
        r = subprocess.run(["git", "-C", str(self.path), "show", f"{rev}:{path}"], capture_output=True,
                           text=True, encoding="utf-8", errors="replace")
        return r.stdout if r.returncode == 0 else None

    def dirty(self) -> list[str]:
        return [x[3:] for x in self.run("status", "--porcelain", "--untracked-files=no").splitlines() if x.strip()]

    def is_ancestor(self, old: str, new: str) -> bool:
        return subprocess.run(["git", "-C", str(self.path), "merge-base", "--is-ancestor", old, new],
                              capture_output=True).returncode == 0

    def ff_merge(self, target: str) -> None:
        self.run("merge", "--ff-only", "-q", target)

    def slug(self) -> str:
        return repo_slug(self.run("remote", "get-url", self.remote).strip())


class Gh:
    PR_FIELDS = "number,title,url,author,isDraft,reviewRequests,createdAt,files,headRefOid"

    def __init__(self, slug: str):
        self.slug = slug

    def _run(self, *args: str) -> str:
        r = subprocess.run(["gh", *args, "--repo", self.slug], capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        if r.returncode != 0:
            raise RuntimeError(f"gh {' '.join(args[:2])}: {r.stderr.strip()}")
        return r.stdout

    def open_prs(self) -> list[PullRequest]:
        rows = json.loads(self._run("pr", "list", "--state", "open", "--limit", "100", "--json", self.PR_FIELDS))
        return [to_pr(x) for x in rows]

    def diff(self, number: int) -> str:
        return self._run("pr", "diff", str(number))


def to_pr(x: dict) -> PullRequest:
    reviewers = tuple(r.get("login") or r.get("name") or r.get("slug") or "" for r in x.get("reviewRequests") or [])
    return PullRequest(number=int(x["number"]), title=x.get("title", ""), url=x.get("url", ""),
                       author=(x.get("author") or {}).get("login", ""), draft=bool(x.get("isDraft")),
                       reviewers=tuple(r for r in reviewers if r), created_at=_time(x.get("createdAt")),
                       files=tuple(f.get("path", "") for f in x.get("files") or []), head=x.get("headRefOid", ""))


# ---- 대화 기록 보관 폴더 ----

class Archive:
    """팀원 PC가 올린 기록을 읽기만 한다. 팀원 폴더 바로 아래 파일과 claude/, codex/, hermes/ 아래 대화 파일만 본다."""

    def __init__(self, root: Path):
        self.root = root

    def files(self) -> list[ArchiveFile]:
        if not self.root.is_dir():
            raise FileNotFoundError(f"보관 폴더가 없습니다: {self.root}. Nextcloud 동기화를 확인해 주세요")
        out = []
        for member in sorted(p for p in self.root.iterdir() if p.is_dir()):
            paths = [*member.glob("hermes-*.json"), *member.glob("claude/*.jsonl"), *member.glob("codex/*.jsonl"),
                     *member.glob("hermes/*.jsonl")]
            for path in sorted(paths):
                data = path.read_bytes()
                out.append(ArchiveFile(path.relative_to(self.root).as_posix(), hashlib.sha256(data).hexdigest(),
                                       path.stat().st_mtime))
        return out

    def read(self, rel: str) -> str:
        return (self.root / rel).read_text(encoding="utf-8", errors="replace")


# ---- 팀 맥락 PR 올리기 ----

def _tail(text: str, n: int = 15) -> list[str]:
    return [x for x in text.strip().splitlines() if x.strip()][-n:]


class ContextPublisher:
    """팀 저장소에서 임시 작업 폴더를 만들어 파일 하나를 바꾸고 push와 PR까지 한다. 끝나면 임시 폴더를 지운다."""

    def __init__(self, team_git: Git, slug: str):
        self.git = team_git
        self.slug = slug

    def login(self) -> str:
        r = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", check=False)
        return r.stdout.strip()

    def existing_branches(self, prefix: str) -> set[str]:
        local = self.git.run("branch", "--list", f"{prefix}*", "--format=%(refname:short)").split()
        remote = self.git.run("ls-remote", "--heads", self.git.remote, f"{prefix}*").splitlines()
        return set(local) | {x.split("refs/heads/", 1)[-1] for x in remote if "refs/heads/" in x}

    def publish(self, change: dict) -> tuple[bool, list[str]]:
        """change: branch, base(커밋), path, content, title, body, reviewers, base_branch."""
        tmp = Path(tempfile.mkdtemp(prefix="context-pr-"))
        work = tmp / "repo"
        branch = change["branch"]
        made = False
        try:
            self.git.run("worktree", "add", "-q", "-b", branch, str(work), change["base"])
            made = True
            target = work / change["path"]
            target.write_text(change["content"], encoding="utf-8", newline="\n")
            wt = Git(work, self.git.remote)
            wt.run("add", change["path"])
            wt.run("commit", "-q", "-m", change["title"], "-m", change["body"])
            r = subprocess.run(["git", "-C", str(work), "push", "-u", self.git.remote, branch], capture_output=True,
                               text=True, encoding="utf-8", errors="replace", check=False)
            if r.returncode != 0:
                out = r.stdout + r.stderr
                head = "push 직전 검사에 막혀" if "[하네스]" in out else "push가 거절되어"
                return False, [f"{head} PR을 올리지 않았습니다.", *push_failure_lines(out)]
            args = ["gh", "pr", "create", "--repo", self.slug, "--base", change["base_branch"], "--head", branch,
                    "--title", change["title"], "--body", change["body"]]
            if change["reviewers"]:
                args += ["--reviewer", ",".join(change["reviewers"])]
            r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", check=False)
            if r.returncode != 0:
                return False, [f"브랜치 {branch}는 올렸지만 PR을 만들지 못했습니다:", *_tail(r.stderr)]
            return True, [r.stdout.strip()]
        finally:
            if made:  # 이 명령이 만든 작업 폴더와 로컬 브랜치만 지운다(원격 브랜치는 PR이 쓴다)
                self.git.run("worktree", "remove", "--force", str(work), check=False)
                self.git.run("branch", "-D", branch, check=False)
            shutil.rmtree(tmp, ignore_errors=True)
