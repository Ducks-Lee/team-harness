"""규칙·맥락 파일 변경 알림: 팀 저장소 기준 브랜치에서 규칙 파일이 바뀌었으면 세 줄로 알린다.

  python harness/rules_notify.py --repo <팀 저장소 폴더> [--branch dev]

  ① 무엇이 바뀌었나(파일과 요지) ② 왜 바뀌었나(병합한 PR 링크) ③ 사람이 할 일
바뀐 것이 없으면 아무것도 출력하지 않는다. Hermes 예약 작업(--no-agent)은 출력이 비면 보내지 않는다.
마지막으로 알린 커밋은 팀 저장소의 .git/harness/rules-notify.json에 둔다. 처음 실행하면 지금 커밋만 적고 알리지 않는다.
계층: 판단과 문구(is_rule_file, notice_lines)는 순수 함수, git·gh 호출은 Repo에만 있다. 표준 라이브러리만 쓴다.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

RULE_FILES = ("harness/AGENTS.md", "harness/context.md", "harness/min-harness-version.txt")
RULE_NAMES = ("AGENTS.md", "CLAUDE.md")  # 어느 폴더에 있든
RULE_DIRS = (".agents/rules/",)
STATUS_WORDS = {"A": "추가", "M": "수정", "D": "삭제", "R": "이름 바꿈"}
NO_ACTION = "없음. 에이전트는 다음 태스크부터 바뀐 규칙을 읽는다"


# ---- 판단과 문구 ----

@dataclass(frozen=True)
class Change:
    status: str  # A, M, D, R
    path: str


@dataclass(frozen=True)
class PullRequest:
    number: int
    title: str
    url: str


def is_rule_file(path: str) -> bool:
    return (path in RULE_FILES or path.rsplit("/", 1)[-1] in RULE_NAMES
            or any(path.startswith(d) for d in RULE_DIRS))


def rule_changes(changes: list[Change]) -> list[Change]:
    return [c for c in changes if is_rule_file(c.path)]


def action_line(changes: list[Change]) -> str:
    if any(c.path == "harness/min-harness-version.txt" for c in changes):
        return "하네스 저장소를 새로 받는다(git -C $env:HARNESS_HOME pull). 옛 판으로 검사한 커밋의 PR은 실패한다"
    return NO_ACTION


def notice_lines(changes: list[Change], prs: list[PullRequest], head: str) -> list[str]:
    """알릴 세 줄. 규칙 파일 변경이 없으면 빈 목록."""
    rules = rule_changes(changes)
    if not rules:
        return []
    shown = ", ".join(f"{c.path}({STATUS_WORDS.get(c.status[:1], '변경')})" for c in rules[:8])
    if len(rules) > 8:
        shown += f" 외 {len(rules) - 8}개"
    gist = "; ".join(p.title for p in prs[:3]) or "PR 없이 바뀜"
    why = ", ".join(f"#{p.number} {p.url}" for p in prs[:5]) or f"PR을 찾지 못했다(커밋 {head[:12]})"
    return [f"① 바뀐 규칙: {shown} — {gist}", f"② 이유: {why}", f"③ 할 일: {action_line(rules)}"]


def parse_name_status(text: str) -> list[Change]:
    out = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            out.append(Change(parts[0], parts[-1]))  # 이름 바꿈은 새 이름
            if parts[0].startswith(("R", "C")) and len(parts) >= 3:
                out.append(Change("D" if parts[0].startswith("R") else parts[0], parts[1]))  # 옛 이름도 본다(규칙 폴더 밖으로 옮긴 경우)
    return out


def repo_slug(remote_url: str) -> str:
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", remote_url.strip())
    return m.group(1) if m else ""


# ---- git·gh 호출 ----

class Repo:
    def __init__(self, path: Path, remote: str = "origin"):
        self.path, self.remote = path, remote

    def _git(self, *args: str, check: bool = True) -> str:
        proc = subprocess.run(["git", "-C", str(self.path), "-c", "core.quotepath=false", *args], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", check=False)
        if check and proc.returncode != 0:
            raise RuntimeError(f"git {' '.join(args[:2])} 실패: {proc.stderr.strip()[-300:]}")
        return proc.stdout

    def fetch_head(self, branch: str) -> str:
        self._git("fetch", "-q", self.remote, branch)
        return self._git("rev-parse", f"{self.remote}/{branch}").strip()

    def is_ancestor(self, old: str, new: str) -> bool:
        """기록한 커밋이 아직 있고 지금 커밋의 조상인지. 강제 push로 사라졌으면 알리지 않고 새로 기록한다."""
        return subprocess.run(["git", "-C", str(self.path), "merge-base", "--is-ancestor", old, new],
                              capture_output=True, check=False).returncode == 0

    def changes(self, old: str, new: str) -> list[Change]:
        return parse_name_status(self._git("diff", "--name-status", "-M", old, new))

    def rule_commits(self, old: str, new: str, paths: list[str]) -> list[str]:
        return self._git("log", "--format=%H", f"{old}..{new}", "--", *paths).split()

    def pulls_for(self, shas: list[str]) -> list[PullRequest]:
        slug = repo_slug(self._git("remote", "get-url", self.remote, check=False))
        found: dict[int, PullRequest] = {}
        for sha in shas[:20]:
            proc = subprocess.run(["gh", "api", f"repos/{slug}/commits/{sha}/pulls"], capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", check=False)
            if proc.returncode != 0 or not slug:
                continue
            for p in json.loads(proc.stdout or "[]"):
                if p.get("merged_at"):
                    found.setdefault(p["number"], PullRequest(p["number"], p.get("title", ""), p.get("html_url", "")))
        return sorted(found.values(), key=lambda p: p.number)

    def state_file(self) -> Path:
        gdir = Path(self._git("rev-parse", "--absolute-git-dir").strip())
        return gdir / "harness" / "rules-notify.json"


def run(repo: Repo, branch: str) -> list[str]:
    head = repo.fetch_head(branch)
    state_path = repo.state_file()
    last = json.loads(state_path.read_text(encoding="utf-8")).get("last") if state_path.is_file() else None
    lines: list[str] = []
    if last and last != head and repo.is_ancestor(last, head):
        changes = repo.changes(last, head)
        rules = rule_changes(changes)
        if rules:
            prs = repo.pulls_for(repo.rule_commits(last, head, [c.path for c in rules]))
            lines = notice_lines(changes, prs, head)
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({"last": head}), encoding="utf-8")
    return lines


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="규칙·맥락 파일 변경 알림")
    ap.add_argument("--repo", required=True, help="팀 저장소 폴더")
    ap.add_argument("--branch", default="dev")
    ap.add_argument("--remote", default="origin")
    a = ap.parse_args(argv)
    try:
        lines = run(Repo(Path(a.repo), a.remote), a.branch)
    except Exception as e:  # noqa: BLE001 - 예약 작업의 실패 알림으로 그대로 보낸다
        print(f"[오류] 규칙 변경 알림: {e}")
        return 1
    if lines:
        print("**팀 규칙이 바뀌었다**\n" + "\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
