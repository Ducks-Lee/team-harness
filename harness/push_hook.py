"""git pre-push 훅 본체: 비밀값 점검 → 하네스 검사 전체 → 통과 표시 예약.

git이 부를 때: push_hook.py <원격 이름> <원격 주소>  + 표준 입력(git이 넘기는 ref 줄들)
  1. 비밀값·민감 파일·파일 수·원격 주소 점검(pre_push_check). 걸리면 push 중단
  2. 올라가는 브랜치 커밋마다 local_check.run(같은 커밋의 통과 기록이 있으면 다시 돌리지 않음)
  3. 모두 통과하면 통과 표시를 예약하고 뒤에서 GitHub에 붙인다(status_mark)
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent)) if str(Path(__file__).resolve().parent.parent) not in sys.path else None
from harness import local_check, paths, pre_push_check, status_mark  # noqa: E402

ZERO = "0" * 40


def branch_targets(ref_lines: list[tuple[str, str, str, str]]) -> list[tuple[str, str]]:
    """(원격 브랜치 이름, 올릴 커밋) 목록. 지우는 push와 태그는 검사하지 않는다."""
    targets = []
    for _local_ref, local_sha, remote_ref, _remote_sha in ref_lines:
        if local_sha == ZERO or not remote_ref.startswith("refs/heads/"):
            continue
        targets.append((remote_ref[len("refs/heads/"):], local_sha))
    return targets


def quality_change_requested(repo: Path) -> bool:
    if os.environ.get("HARNESS_QUALITY_CHANGE") == "1":
        return True
    return local_check.git(repo, "config", "--get", "harness.qualityChange", check=False).strip().lower() == "true"


def main(argv: list[str] | None = None, stdin_text: str | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) < 2:
        print("사용법: push_hook.py <원격 이름> <원격 주소> (git이 부른다)", file=sys.stderr)
        return 2
    remote_name, remote_url = argv[0], argv[1]
    for name in paths.GIT_REPO_VARS:  # 아래 git 호출이 작업 폴더에서 저장소를 스스로 찾게 한다
        os.environ.pop(name, None)
    ref_text = sys.stdin.read() if stdin_text is None else stdin_text
    rc = pre_push_check.main([remote_name, remote_url], stdin_text=ref_text)
    if rc != 0:
        return rc
    repo = Path(local_check.git(Path.cwd(), "rev-parse", "--show-toplevel").strip())
    quality = quality_change_requested(repo)
    passed = []
    for branch, sha in branch_targets(pre_push_check.parse_ref_lines(ref_text)):
        print(f"[하네스] {branch} 검사 시작", file=sys.stderr, flush=True)
        base = local_check.base_branch(repo, remote_name, sha, branch=branch)
        outcome = local_check.run(local_check.Target(repo, sha, branch, f"{remote_name}/{base}", quality))
        for line in outcome.lines:
            print(f"[하네스] {line}", file=sys.stderr)
        if not outcome.ok:
            print("[하네스] push를 중단했다. 고친 뒤 `python <하네스>/precheck.py`로 먼저 확인할 수 있다.", file=sys.stderr)
            return 1
        if not outcome.partial:
            passed.append(sha)
    _queue_marks(repo, remote_url, passed, quality)
    return 0


def _queue_marks(repo: Path, remote_url: str, shas: list[str], quality: bool) -> None:
    if not shas:
        return
    slug = status_mark.repo_slug(remote_url)
    if not slug:
        print("[하네스] GitHub 주소가 아니어서 통과 표시를 붙이지 않는다.", file=sys.stderr)
        return
    if shutil.which("gh") is None:
        print("[하네스] gh 명령이 없어 통과 표시를 붙이지 못한다. PR 확인이 실패하므로 설치 안내서의 gh 설치를 따른다.", file=sys.stderr)
        return
    gdir = local_check.git_dir(repo)
    version = local_check.harness_version()
    for sha in shas:
        status_mark.queue_mark(gdir, slug, sha, version, quality)
    status_mark.spawn_delivery(gdir)
    print("[하네스] 통과 표시를 GitHub에 붙이는 중이다(1분 안팎, 기록: .git/harness/marks.log).", file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
