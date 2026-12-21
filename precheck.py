"""미리 검사: push 없이 push 직전 훅과 똑같은 검사를 지금 커밋(HEAD)에 돌린다.

팀 저장소 폴더에서 실행한다.
  python <하네스>/precheck.py                 지금 커밋 검사. 통과하면 기록을 남겨 push 때 다시 돌리지 않는다
  python <하네스>/precheck.py --mark          검사(또는 통과 기록 확인) 뒤 이 커밋에 통과 표시를 붙인다
                                              (GitHub 화면에서 생긴 커밋처럼 이미 올라간 커밋에 쓴다)
  python <하네스>/precheck.py --deliver-marks 붙이지 못하고 남은 통과 표시를 다시 보낸다
  --quality-change  ML 동작 보존 검사를 건너뛴다(추천 품질을 일부러 바꾸는 작업. PR 본문에 품질 변경 보고서를 붙인다)
  --no-cache        통과 기록이 있어도 다시 돌린다
커밋하지 않은 변경은 검사하지 않는다. 그런 상태의 통과 기록은 push 때 다시 쓰지 않는다.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from harness import local_check, pre_push_check, status_mark  # noqa: E402

ZERO = "0" * 40


def secret_check(repo: Path, remote: str, branch: str | None, head: str) -> int:
    """push 직전 훅의 첫 단계(비밀값·민감 파일·파일 수·원격 주소)를 같은 방식으로 돌린다."""
    url = local_check.git(repo, "remote", "get-url", remote, check=False).strip()
    if not url:
        print(f"원격 {remote}가 없어 비밀값 점검을 할 수 없다")
        return 1
    ref = f"refs/heads/{branch}" if branch else "HEAD"
    remote_sha = local_check.git(repo, "rev-parse", "--verify", "-q", f"refs/remotes/{remote}/{branch}", check=False).strip() if branch else ""
    return pre_push_check.main([remote, url], stdin_text=f"{ref} {head} {ref} {remote_sha or ZERO}\n")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="push 직전 검사를 미리 돌린다")
    ap.add_argument("--repo", default=".")
    ap.add_argument("--remote", default="origin")
    ap.add_argument("--base", default=None, help="기준 브랜치(기본: dev, doc, infra 가운데 지금 커밋과 가장 가까운 것)")
    ap.add_argument("--quality-change", action="store_true")
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--mark", action="store_true")
    ap.add_argument("--deliver-marks", action="store_true")
    args = ap.parse_args(argv)
    repo = Path(local_check.git(Path(args.repo), "rev-parse", "--show-toplevel").strip())
    if args.deliver_marks:
        results = status_mark.deliver_all(local_check.git_dir(repo), status_mark.GhClient(), tries=1)
        for ok, message in results:
            print(message)
        print("남은 통과 표시 없음" if not results else "")
        return 0 if all(ok for ok, _ in results) else 1
    head = local_check.git(repo, "rev-parse", "HEAD").strip()
    branch = local_check.git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip()
    base = local_check.base_branch(repo, args.remote, head, args.base, branch if branch != "HEAD" else None)
    if not local_check.is_clean(repo):
        print("[주의] 커밋하지 않은 변경이 있다. 검사는 마지막 커밋만 보고, 이 결과는 push 때 다시 쓰지 않는다.")
    branch_name = branch if branch != "HEAD" else None
    if secret_check(repo, args.remote, branch_name, head) != 0:
        return 1
    outcome = local_check.run(local_check.Target(repo, head, branch_name,
                                                 f"{args.remote}/{base}", args.quality_change), use_cache=not args.no_cache)
    print("\n".join(outcome.lines))
    if not outcome.ok:
        return 1
    if args.mark and outcome.partial:
        print("Docker 검사를 건너뛴 커밋이라 통과 표시를 붙이지 않는다.")
        return 1
    if args.mark:
        url = local_check.git(repo, "remote", "get-url", args.remote).strip()
        slug = status_mark.repo_slug(url)
        if not slug:
            print("GitHub 원격이 아니어서 통과 표시를 붙이지 않는다.")
            return 1
        path = status_mark.queue_mark(local_check.git_dir(repo), slug, head, local_check.harness_version(), args.quality_change)
        ok, message = status_mark.deliver_one(path, status_mark.GhClient(), tries=1)
        print(message)
        return 0 if ok else 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
