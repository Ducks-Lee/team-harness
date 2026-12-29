"""코딩 에이전트(Claude Code, Codex)를 비대화 모드로 부르는 부분(외부 호출: claude, codex, git).

Hermes가 옵션을 스스로 지어 붙이지 않게, 실행 허락 옵션은 여기서만 정한다.
비대화 모드에는 실행을 허락해 줄 사람이 없으므로 테스트 실행·파일 고치기·커밋만 미리 허용하고 push는 막는다.
금지 목록은 실수를 막는 장치다. python 실행을 허용하므로 일부러 돌아가는 명령까지 막지는 못한다.
승인 없는 push는 push 직전 검사와 승인 커밋 대조가 한 번 더 막는다.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from harness.hermes_flow.domain import (
    ACCOUNT_ENV,
    ACCOUNT_FOLDER,
    LIMIT_NOTE,
    LOGIN_FILE,
    usage_limited,
)

TEST_COMMAND = "uv run --no-project --with pytest python -m pytest"
CLAUDE_ALLOWED = ("Read", "Glob", "Grep", "Edit", "Write",
                  "Bash(uv run:*)", "Bash(python:*)", "Bash(python3:*)", "Bash(pytest:*)",
                  "Bash(git status:*)", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)",
                  "Bash(git add:*)", "Bash(git commit:*)", "Bash(git revert:*)", "Bash(git rev-parse:*)",
                  "Bash(git ls-files:*)", "Bash(git ls-tree:*)", "Bash(git check-ignore:*)", "Bash(git cat-file:*)",
                  "Bash(git blame:*)", "Bash(git grep:*)")
CLAUDE_DENIED = ("Bash(git push:*)", "Bash(git commit --amend:*)", "Bash(rm -rf:*)", "Bash(git reset --hard:*)",
                 "Bash(curl:*)", "Bash(wget:*)")
REVIEW_TOOLS = "Read,Glob,Grep,Bash"
REVIEW_ALLOWED = ("Read", "Glob", "Grep", "Bash(git diff:*)", "Bash(git log:*)", "Bash(git show:*)",
                  "Bash(git status:*)")
REVIEW_DENIED = ("Edit", "Write", "NotebookEdit", "Bash(git diff --output:*)", *CLAUDE_DENIED)
COMMIT_LINE = re.compile(r"^\s*커밋 메시지:\s*(.+?)\s*$", re.MULTILINE)
OUTPUT_TAIL = 6000
STDERR_TAIL = 800


def with_review_rules(prompt: str) -> str:
    """리뷰는 읽기만: 테스트와 검사는 미리 검사가 이미 돌렸다."""
    return (f"{prompt.rstrip()}\n\n[리뷰 규칙]\n"
            "- 바뀐 코드를 읽고 지적만 한다. 파일을 고치거나 커밋하지 않는다.\n"
            "- 테스트와 검사는 미리 검사가 이미 돌렸으므로 명령을 실행하지 않는다. "
            "읽기용 git 명령(diff, log, show, status)만 쓴다. 명령을 이어 붙이지 않는다.\n"
            "- 마지막 답에 지적을 번호 목록으로 적는다. 지적이 없으면 \"지적 없음\"이라고 적는다.\n")


CODEX_COMMIT_RULES = (
    "- Codex 샌드박스는 .git 폴더에 쓸 수 없다. git add, commit, revert, reset처럼 git 기록을 바꾸는 명령은 쓰지 않는다. "
    "커밋하라는 지시가 있으면 파일만 고치고, 마지막 답의 마지막 줄에 `커밋 메시지: <메시지>`를 적는다. "
    "하네스가 끝난 뒤 바뀐 파일을 그 메시지로 커밋한다. 한 번 실행에 커밋은 하나다.\n"
    "- 커밋을 되돌리라는 지시가 있으면 `git show <커밋>`으로 바뀐 내용을 읽고 파일을 그 전 내용으로 고친다.\n")


def with_rules(prompt: str, coder: str = "claude") -> str:
    """에이전트에게 늘 붙이는 규칙: 테스트 실행 명령과 push 금지. Codex는 커밋을 하네스가 대신 한다."""
    extra = CODEX_COMMIT_RULES if coder == "codex" else ""
    return (f"{prompt.rstrip()}\n\n[실행 규칙]\n"
            f"- 테스트는 `{TEST_COMMAND} <테스트 파일>`로 돌린다. 테스트에 다른 패키지가 필요하면 "
            "`--with <패키지>`를 더 붙인다. 다른 Python을 찾지 않는다.\n"
            "- git push, PR 생성, 커밋 고쳐 쓰기(--amend), 작업 폴더 밖 파일 수정은 하지 않는다.\n"
            "- 명령은 하나씩 실행한다. `;`, `&&`, `|`로 이어 붙이면 하나만 허락되지 않아도 전체가 막힌다.\n"
            "- 허락되지 않은 명령이 막혀도 돌아가는 명령을 찾지 않는다. 그 명령 없이 할 일을 끝낼 수 있으면 "
            "그대로 계속하고 마지막 답에 막힌 명령을 적는다. 그 명령 없이는 할 일을 끝낼 수 없을 때만 멈춘다.\n" + extra)


def _exe(name: str) -> str:
    """Windows에서 npm으로 깐 명령은 .cmd라서 전체 경로로 부른다."""
    return shutil.which(name) or name


def find_accounts(coder: str, home: Path | None = None) -> list[str]:
    """홈 폴더에서 추가 계정 폴더(.codex-2, .claude-2처럼 기본 폴더 이름 뒤에 '-'를 붙인 폴더)를 이름 순으로 찾는다.
    로그인만 하면 따로 등록하지 않아도 쓴다."""
    root = home or Path.home()
    prefix = ACCOUNT_FOLDER[coder] + "-"
    try:
        return sorted(str(e) for e in root.iterdir() if e.is_dir() and e.name.startswith(prefix))
    except OSError:
        return []


def account_home(coder: str, account: str | None) -> Path:
    """그 계정의 대화 기록이 쌓이는 폴더. 기본 계정은 환경 변수(있으면)나 홈의 .codex·.claude 폴더."""
    if account:
        return Path(account)
    env = os.environ.get(ACCOUNT_ENV[coder])
    return Path(env) if env else Path.home() / ACCOUNT_FOLDER[coder]


def _claude_folder(workdir: Path) -> str:
    from harness.team_context.domain import claude_folder_name
    return claude_folder_name(str(workdir))


def _norm_dir(path) -> str:
    return str(path or "").removeprefix("\\\\?\\").replace("\\", "/").rstrip("/").lower()


def _same_dir(a, b) -> bool:
    return _norm_dir(a) == _norm_dir(b)


def session_files(coder: str, home: Path) -> set[Path]:
    """그 계정 폴더에 지금 있는 대화 파일 목록. 실행 전후를 비교해 이번 실행이 만든 대화를 찾는 데 쓴다."""
    try:
        if coder == "claude":
            return set((home / "projects").glob("*/*.jsonl"))
        return set((home / "sessions").rglob("rollout-*.jsonl"))
    except OSError:
        return set()


def _codex_meta(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            first = json.loads(fh.readline() or "{}")
    except (OSError, ValueError):
        return {}  # 쓰는 도중이라 첫 줄이 덜 써진 파일 등
    payload = first.get("payload") if isinstance(first, dict) else None
    return payload if isinstance(payload, dict) else {}


def new_session(coder: str, home: Path, workdir: Path, before: set[Path]) -> tuple[str, Path] | None:
    """실행 전 목록(before)에 없던, 이 작업 폴더의 대화가 딱 하나면 그 (세션 번호, 파일). 없거나 여럿이면 None.
    같은 폴더에서 다른 실행이 겹쳤을 때 엉뚱한 대화를 이어 받지 않게 하나일 때만 쓴다."""
    found = []
    for f in session_files(coder, home) - before:
        if coder == "claude":
            if f.parent.name == _claude_folder(workdir):
                found.append((f.stem, f))
            continue
        meta = _codex_meta(f)
        if meta.get("id") and _same_dir(meta.get("cwd"), workdir):
            found.append((str(meta["id"]), f))
    return found[0] if len(found) == 1 else None


def copy_session(path: Path, src_home: Path, dst_home: Path) -> Path | None:
    """대화 파일을 다음 계정 폴더의 같은 자리로 복사하고 그 자리를 돌려준다(그 계정이 같은 대화를 이어 하게).
    이미 있어도 원본이 더 새것이면 덮어쓴다."""
    try:
        target = dst_home / path.relative_to(src_home)
        if not target.exists() or path.stat().st_mtime > target.stat().st_mtime:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, target)
        return target
    except (OSError, ValueError):
        return None


def logged_in(coder: str, account: str) -> bool:
    """추가 계정 폴더에 로그인 정보 파일이 있는가. 파일이 있어도 로그인이 만료됐을 수는 있다."""
    return (Path(account) / LOGIN_FILE[coder]).is_file()


def claude_args(review: bool = False) -> list[str]:
    if review:
        return [_exe("claude"), "-p", "--permission-mode", "default", "--tools", REVIEW_TOOLS,
                "--allowedTools", *REVIEW_ALLOWED, "--disallowedTools", *REVIEW_DENIED]
    return [_exe("claude"), "-p", "--permission-mode", "acceptEdits", "--allowedTools", *CLAUDE_ALLOWED,
            "--disallowedTools", *CLAUDE_DENIED]


def _uv_cache_dir() -> str:
    """uv가 잠금 파일을 쓰는 캐시 폴더. Codex 샌드박스는 작업 폴더 밖 쓰기를 막으므로 따로 열어 준다."""
    try:
        r = subprocess.run([_exe("uv"), "cache", "dir"], capture_output=True, text=True, encoding="utf-8",
                           errors="replace", check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def codex_args(workdir: Path, git_dir: str, review: bool = False, uv_cache: str = "") -> list[str]:
    if review:
        return [_exe("codex"), "exec", "-C", str(workdir), "--sandbox", "read-only"]
    args = [_exe("codex"), "exec", "-C", str(workdir), "--sandbox", "workspace-write"]
    for extra in (git_dir, uv_cache):
        if extra:
            args += ["--add-dir", extra]
    return args


def codex_env() -> dict[str, str]:
    """Codex 샌드박스는 인터넷을 막으므로 uv가 설치 때 받아 둔 캐시만 쓰게 한다.
    샌드박스가 만든 캐시 폴더는 일반 사용자가 지울 수 없어 작업 폴더 정리가 막히므로 pytest·Python 캐시를 끈다."""
    return {**os.environ, "UV_OFFLINE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider", "PYTHONDONTWRITEBYTECODE": "1"}


def _kill_tree(proc: subprocess.Popen) -> None:
    """시간 초과 때 에이전트가 띄운 자식 프로세스까지 끈다."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, check=False)
    else:
        proc.kill()


def _combine(stdout: str, stderr: str) -> str:
    """최종 답이 잘리지 않게 표준 출력 끝부분을 앞에 두고, 오류 출력은 짧게 붙인다."""
    out = stdout.strip()[-OUTPUT_TAIL:]
    err = stderr.strip()
    return f"{out}\n[오류 출력 끝부분]\n{err[-STDERR_TAIL:]}" if err else out


def run(coder: str, workdir: Path, prompt: str, timeout: int, review: bool = False,
        account: str | None = None, resume: str | None = None) -> tuple[int, str]:
    """에이전트를 돌리고 (종료 코드, 출력 끝부분)을 돌려준다. 지시는 표준 입력으로 넘긴다.
    account: 추가 계정 폴더. 주면 그 폴더에 로그인한 구독 계정으로 돌린다(비우면 이 PC의 기본 계정).
    resume: 이어 할 대화의 세션 번호. 주면 그 대화에 이어서 지시를 보낸다."""
    text = with_review_rules(prompt) if review else with_rules(prompt, coder)
    tail = ["resume", resume, "-"] if resume else ["-"]
    if coder == "claude":
        args = [*claude_args(review), *(["--resume", resume] if resume else [])]
    elif review:
        args = [*codex_args(workdir, "", review=True), *tail]
    else:
        git_dir = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=workdir,
                                 capture_output=True, text=True, encoding="utf-8", errors="replace",
                                 check=False).stdout.strip()
        args = [*codex_args(workdir, git_dir, uv_cache=_uv_cache_dir()), *tail]
    env = codex_env() if coder == "codex" else None
    if account:
        env = {**(env or os.environ), ACCOUNT_ENV[coder]: account}
    try:
        proc = subprocess.Popen(args, cwd=workdir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace", env=env)
    except OSError as e:
        return 127, f"코딩 에이전트를 실행하지 못했습니다: {e}"
    try:
        stdout, stderr = proc.communicate(text, timeout=timeout)
    except subprocess.TimeoutExpired:
        _kill_tree(proc)
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return 124, f"코딩 에이전트가 {timeout}초 안에 끝나지 않아 멈췄습니다"
    out = _combine(stdout, stderr)
    # 출력 끝부분만 돌려주므로, 한도 안내가 잘려 나갈 수 있다. 자르기 전 전체에서 찾아 한 줄로 남긴다.
    if usage_limited(proc.returncode, stdout + "\n" + stderr) and not usage_limited(proc.returncode, out):
        out = f"{out}\n{LIMIT_NOTE}"
    if coder == "codex" and not review and proc.returncode == 0:
        note = commit_for_codex(workdir, stdout)
        out = f"{out}\n{note}" if note else out
    return proc.returncode, out


def _git(workdir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=workdir, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", check=False)


def commit_for_codex(workdir: Path, answer: str) -> str:
    """Codex가 고친 파일을 마지막 답의 `커밋 메시지:` 줄로 커밋한다(.git 무시 목록을 따른다)."""
    if not _git(workdir, "status", "--porcelain").stdout.strip():
        return ""
    found = COMMIT_LINE.findall(answer)
    if not found:
        return "[하네스] 바뀐 파일이 있지만 마지막 답에 `커밋 메시지:` 줄이 없어 커밋하지 않았습니다"
    message = found[-1].strip("`")
    added = _git(workdir, "add", "-A")
    done = _git(workdir, "commit", "-m", message) if added.returncode == 0 else added
    if done.returncode != 0:
        return f"[하네스] Codex 대신 커밋하지 못했습니다: {(done.stderr or done.stdout).strip()[-400:]}"
    sha = _git(workdir, "rev-parse", "--short", "HEAD").stdout.strip()
    return f"[하네스] Codex 대신 커밋했습니다: {sha} {message}"
