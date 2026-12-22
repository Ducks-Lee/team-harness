"""대화 기록 수집 명령(표현).

  python <하네스>/harness/team_context/cli.py enable --archive-dir <보관 폴더> [--member <이름>] [--repo <폴더> ...] [--at 18:00] [--yes]
      무엇을 모으고 무엇을 가리는지 보여 준 뒤 동의를 받고, 하루 한 번 모으는 예약 작업을 등록한다.
      --member와 --repo를 빼면 Hermes 태스크 흐름 설정의 GitHub 계정, 팀 저장소 폴더, 작업 폴더를 쓴다.
  python <하네스>/harness/team_context/cli.py disable      끈다(예약 작업을 지운다)
  python <하네스>/harness/team_context/cli.py collect      지금 한 번 모은다(꺼져 있으면 아무것도 하지 않는다)
  python <하네스>/harness/team_context/cli.py status       켜짐·꺼짐, 보관 폴더, 마지막 모은 시각
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from harness.team_context import app
from harness.team_context.scheduler import WindowsScheduler, python_for_task


def hermes_defaults() -> tuple[str, list[str], Path | None]:
    """Hermes 태스크 흐름 설정이 있으면 (GitHub 계정, [팀 저장소, 작업 폴더], 상태 파일)."""
    try:
        from harness.hermes_flow import settings
        s = settings.load_settings()
    except (OSError, ValueError, KeyError):
        return "", [], None
    return s.me, [str(s.team_repo), str(s.worktree_root)], settings.flow_home() / "state.json"


def hermes_state_path() -> Path | None:
    try:
        from harness.hermes_flow import settings
        return settings.flow_home() / "state.json"
    except (OSError, ValueError, KeyError):
        return None


def hermes_home_path() -> Path | None:
    try:
        from harness.hermes_flow import settings
        return settings.hermes_home()
    except (OSError, ValueError, KeyError):
        return None


def ask(text: str) -> bool:
    print(text)
    print()
    try:
        answer = input("동의하고 켜려면 '동의'를 입력한다: ").strip()
    except EOFError:
        return False
    return answer == "동의"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="대화 기록 수집(동의한 팀원만)")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("enable")
    e.add_argument("--archive-dir", required=True)
    e.add_argument("--member", default="")
    e.add_argument("--repo", action="append", default=[])
    e.add_argument("--at", default=app.DEFAULT_AT)
    e.add_argument("--yes", action="store_true", help="동의 문구를 보여 주되 묻지 않고 켠다(본인이 이미 읽고 동의했을 때만)")
    sub.add_parser("disable")
    sub.add_parser("collect")
    sub.add_parser("status")
    args = p.parse_args(argv)
    base = app.home()
    if args.cmd == "enable":
        member, repos, _ = hermes_defaults()
        repos = args.repo or repos
        confirm = (lambda text: print(text) or True) if args.yes else ask
        command = [python_for_task(), str(Path(__file__).resolve()), "collect"]
        rc, lines = app.enable(base, args.member or member, repos, args.archive_dir, args.at, confirm,
                               WindowsScheduler(), command)
    elif args.cmd == "disable":
        rc, lines = app.disable(base, WindowsScheduler())
    elif args.cmd == "collect":
        rc, lines = app.run_collect(base, hermes_state_path(), hermes_home=hermes_home_path())
    else:
        state, text = app.status(base)
        rc, lines = 0, [f"[{state}] {text}"]
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
