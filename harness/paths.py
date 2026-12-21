"""하네스 저장소와 팀 저장소의 위치를 찾는다.

하네스 코드는 이 저장소(하네스 저장소)에 있고, 검사 대상과 기준 자료(기존 위반 목록, ML 고정 표본)는 팀 저장소에 있다.
  - 팀 저장소: 환경 변수 HARNESS_TEAM_REPO가 있으면 그 폴더, 없으면 지금 폴더가 속한 git 저장소의 맨 위 폴더
  - 하네스 저장소: 이 파일의 위 폴더
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

HARNESS_HOME = Path(__file__).resolve().parent.parent
VERSION_FILE = HARNESS_HOME / "VERSION"
# 팀 저장소 안에서 하네스가 읽는 자료의 자리
TEAM_DATA_DIR = "harness"
MIN_VERSION_FILE = "harness/min-harness-version.txt"


def team_root(cwd: str | Path | None = None) -> Path:
    """검사할 팀 저장소의 맨 위 폴더."""
    env = os.environ.get("HARNESS_TEAM_REPO")
    if env:
        return Path(env).resolve()
    start = Path(cwd or Path.cwd())
    try:
        out = subprocess.run(["git", "-C", str(start), "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, encoding="utf-8")
    except OSError:
        return start.resolve()
    return Path(out.stdout.strip()).resolve() if out.returncode == 0 and out.stdout.strip() else start.resolve()


def base_version() -> str:
    """VERSION 파일의 숫자 판(예: 1.0.0). 팀 저장소의 최소 판과 비교하는 값이다."""
    try:
        return VERSION_FILE.read_text(encoding="utf-8").strip() or "0.0.0"
    except OSError:
        return "0.0.0"


# git 훅 안에서는 git이 GIT_DIR 같은 변수로 팀 저장소를 가리킨다. 하네스 저장소를 읽을 때 빼지 않으면 팀 저장소를 읽는다.
GIT_REPO_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY",
                 "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_PREFIX")


def env_without_git_repo() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in GIT_REPO_VARS}


def harness_version() -> str:
    """통과 표시와 통과 기록에 남기는 하네스 판: '숫자 판+커밋 앞 12자리', 커밋 안 한 변경이 있으면 '-dirty'."""
    def git(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", str(HARNESS_HOME), *args], capture_output=True, text=True, encoding="utf-8",
                              env=env_without_git_repo())

    try:
        head = git("rev-parse", "--short=12", "HEAD")
        dirty = git("status", "--porcelain", "--untracked-files=no")
    except OSError:
        return f"{base_version()}+unknown"
    sha = head.stdout.strip() if head.returncode == 0 and head.stdout.strip() else "nocommit"
    suffix = "-dirty" if dirty.returncode == 0 and dirty.stdout.strip() else ""
    return f"{base_version()}+{sha}{suffix}"


def parse_version(text: str) -> tuple[int, ...] | None:
    """'1.2.3+abc' 꼴에서 숫자 판만 떼어 비교할 수 있게 바꾼다. 형식이 틀리면 None."""
    core = text.strip().split("+", 1)[0].split("-", 1)[0]
    parts = core.split(".")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


def version_at_least(found: str, minimum: str) -> bool:
    a, b = parse_version(found), parse_version(minimum)
    if a is None or b is None:
        return False
    width = max(len(a), len(b))
    return a + (0,) * (width - len(a)) >= b + (0,) * (width - len(b))
