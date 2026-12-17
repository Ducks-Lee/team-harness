"""통과 표시: 검사를 통과한 커밋에 GitHub 커밋 상태(harness/local)를 붙인다.

push 직전에는 그 커밋이 아직 GitHub에 없어 상태를 바로 붙일 수 없다. 그래서 두 단계로 나눈다.
  1. 훅이 "붙일 표시"를 .git/harness/marks/<커밋>.json에 적고, 뒤에서 도는 전달 프로세스를 띄운다.
  2. 전달 프로세스가 커밋이 GitHub에 생길 때까지 10초 간격으로 최대 10분 기다렸다가 상태를 붙이고 파일을 지운다.
못 붙인 표시는 `python <하네스>/precheck.py --deliver-marks`로 다시 보낸다.

사용
  python harness/status_mark.py deliver --git-dir <.git 폴더>   (훅이 뒤에서 띄움)
계층: 판단(표시 내용 만들기)은 순수 함수, gh 호출은 GhClient 하나에만 있다(시험에서 가짜로 바꿔 끼운다).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CONTEXT = "harness/local"
QUALITY_TAG = "quality-change"
TRIES, WAIT_SECONDS = 60, 10


# ---- 판단 ----

def mark_description(version: str, quality_change: bool) -> str:
    """상태 설명(최대 140자). PR 확인 워크플로가 판을 읽는다: 'harness <판>[; quality-change]'."""
    text = f"harness {version}" + (f"; {QUALITY_TAG}" if quality_change else "")
    return text[:140]


def parse_description(text: str) -> tuple[str | None, bool]:
    """'harness 1.0.0+abc; quality-change' → ('1.0.0+abc', True)."""
    if not text or not text.startswith("harness "):
        return None, False
    parts = [p.strip() for p in text[len("harness "):].split(";")]
    return (parts[0] or None), QUALITY_TAG in parts[1:]


def repo_slug(remote_url: str) -> str | None:
    """github.com 주소에서 '조직/저장소'를 뽑는다."""
    import re
    m = re.search(r"github\.com[:/]+([^/\s]+)/([^/\s]+?)(?:\.git)?/?$", remote_url.strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


# ---- gh 호출 ----

class GhClient:
    """gh 명령으로 GitHub를 부른다. 시험에서는 같은 메서드를 가진 가짜로 바꾼다."""

    def commit_exists(self, slug: str, sha: str) -> bool:
        out = subprocess.run(["gh", "api", f"repos/{slug}/commits/{sha}", "--jq", ".sha"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        return out.returncode == 0 and out.stdout.strip() == sha

    def post_status(self, slug: str, sha: str, description: str) -> tuple[bool, str]:
        out = subprocess.run(["gh", "api", "-X", "POST", f"repos/{slug}/statuses/{sha}",
                              "-f", "state=success", "-f", f"context={CONTEXT}", "-f", f"description={description}"],
                             capture_output=True, text=True, encoding="utf-8", errors="replace")
        return out.returncode == 0, (out.stderr or out.stdout).strip()


# ---- 기록 파일 ----

def marks_dir(git_dir: Path) -> Path:
    return git_dir / "harness" / "marks"


def queue_mark(git_dir: Path, slug: str, sha: str, version: str, quality_change: bool = False) -> Path:
    path = marks_dir(git_dir) / f"{sha}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"slug": slug, "sha": sha, "description": mark_description(version, quality_change),
                                "queued_at": datetime.now(timezone.utc).isoformat()}, ensure_ascii=False), encoding="utf-8")
    return path


def _log(git_dir: Path, line: str) -> None:
    log = git_dir / "harness" / "marks.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(f"{datetime.now().isoformat(timespec='seconds')} {line}\n")


def try_once(path: Path, gh) -> tuple[str, str]:
    """표시 하나를 한 번 시도한다. ('done'|'wait'|'fail', 설명). 다른 전달 프로세스가 먼저 처리했으면 'done'."""
    try:
        mark = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "done", f"이미 처리됨: {path.stem[:12]}"
    except ValueError:
        return "fail", f"표시 파일을 읽지 못함: {path}"
    if not gh.commit_exists(mark["slug"], mark["sha"]):
        return "wait", f"커밋 {mark['sha'][:12]}이 GitHub에 보이지 않아 표시를 붙이지 못함(push가 실패했거나 아직 안 됨)"
    ok, message = gh.post_status(mark["slug"], mark["sha"], mark["description"])
    if not ok:
        return "fail", f"통과 표시를 붙이지 못함: {mark['sha'][:12]} ({message})"
    path.unlink(missing_ok=True)
    return "done", f"통과 표시를 붙임: {mark['sha'][:12]} ({mark['description']})"


def deliver_paths(paths: list[Path], gh, tries: int = TRIES, wait=WAIT_SECONDS, sleep=time.sleep) -> list[tuple[bool, str]]:
    """표시를 돌아가며 시도한다. 한 표시가 기다리는 동안 다른 표시를 막지 않는다."""
    pending, results = list(paths), {}
    for attempt in range(tries):
        still = []
        for path in pending:
            state, message = try_once(path, gh)
            results[path] = (state == "done", message)
            if state == "wait":
                still.append(path)
        pending = still
        if not pending:
            break
        if attempt + 1 < tries:
            sleep(wait)
    return [results[p] for p in paths]


def deliver_one(path: Path, gh, tries: int = TRIES, wait=WAIT_SECONDS, sleep=time.sleep) -> tuple[bool, str]:
    return deliver_paths([path], gh, tries, wait, sleep)[0]


def deliver_all(git_dir: Path, gh, tries: int = TRIES, sleep=time.sleep) -> list[tuple[bool, str]]:
    results = deliver_paths(sorted(marks_dir(git_dir).glob("*.json")), gh, tries=tries, sleep=sleep)
    for ok, message in results:
        _log(git_dir, ("성공 " if ok else "실패 ") + message)
    return results


def spawn_delivery(git_dir: Path) -> None:
    """전달 프로세스를 뒤에서 띄운다. push 명령은 기다리지 않고 끝난다."""
    cmd = [sys.executable, str(Path(__file__).resolve()), "deliver", "--git-dir", str(git_dir)]
    kw: dict = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "close_fds": True}
    if os.name == "nt":
        kw["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP  # type: ignore[attr-defined]
    else:
        kw["start_new_session"] = True
    subprocess.Popen(cmd, **kw)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="통과 표시 전달")
    sub = ap.add_subparsers(dest="cmd", required=True)
    d = sub.add_parser("deliver")
    d.add_argument("--git-dir", required=True)
    d.add_argument("--tries", type=int, default=TRIES)
    args = ap.parse_args(argv)
    results = deliver_all(Path(args.git_dir), GhClient(), tries=args.tries)
    for ok, message in results:
        print(message)
    return 0 if all(ok for ok, _ in results) else 1


if __name__ == "__main__":
    sys.exit(main())
