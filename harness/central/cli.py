"""중앙 Hermes 명령 입구(표현). Hermes 예약 작업과 중앙 Hermes 대화가 부른다.

  python <하네스>/harness/central/cli.py briefing                 아침 브리핑
  python <하네스>/harness/central/cli.py nudge --member <로그인>  기한 독려(하루 한 번)
  python <하네스>/harness/central/cli.py precheck                 태스크 사전 점검(에이전트가 읽음)
  python <하네스>/harness/central/cli.py drafts [--wbs 파일] [--week N] [--codes 번호,...]  WBS → 태스크 초안
  python <하네스>/harness/central/cli.py register --batch <묶음> --approver <Discord ID>  승인한 묶음 등록
  python <하네스>/harness/central/cli.py rule-prs                 규칙 파일을 바꾸는 열린 PR 알림
  python <하네스>/harness/central/cli.py pull-harness [--branch main]  하네스 저장소 받기(fast-forward만)
  python <하네스>/harness/central/cli.py refresh-knowledge        질문 봇 규칙 스킬 갱신(출력 없음)
  python <하네스>/harness/central/cli.py context-digest           매일 정리: 새 대화 기록 요약(에이전트가 읽음)
  python <하네스>/harness/central/cli.py context-pr --base-sha <기준 커밋> --file <새 팀 맥락> --summary <무엇을 왜>  팀 맥락 PR
  python <하네스>/harness/central/cli.py jobs [--write]           예약 작업 실행 파일과 등록 명령

출력이 비면 Hermes가 아무것도 보내지 않는다. 실패하면 이유를 표준 오류에 쓰고 1로 끝난다(Hermes가 실패 알림을 보낸다).
설정: <Hermes 폴더>/team_central/settings.json (하네스 README 중앙 Hermes 절)
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HARNESS_ROOT = Path(__file__).resolve().parents[2]
if str(HARNESS_ROOT) not in sys.path:
    sys.path.insert(0, str(HARNESS_ROOT))

from harness.hermes_flow.settings import hermes_home

from harness.central import hermes_jobs
from harness.central.app import Central, Ports
from harness.central.infra import Archive, ContextPublisher, Gh, Git, load_central, plane_for
from harness.central.wbs import read_rows


def build(home: Path | None = None) -> Central:
    s = load_central(home)
    team_git = Git(s.team_repo)
    slug = team_git.slug()
    archive = Archive(s.archive_dir) if s.archive_dir else None
    return Central(s, Ports(plane_for(s.team), team_git, Git(s.harness_repo), Gh(slug), read_rows, archive,
                            ContextPublisher(team_git, slug)))


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="central", description="중앙 Hermes 팀 운영 명령")
    p.add_argument("--home", type=Path, help="중앙 설정 폴더(기본: <Hermes 폴더>/team_central)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("briefing")
    n = sub.add_parser("nudge")
    n.add_argument("--member", required=True)
    sub.add_parser("precheck")
    dr = sub.add_parser("drafts")
    dr.add_argument("--wbs", type=Path)
    dr.add_argument("--week")
    dr.add_argument("--codes", default="")
    r = sub.add_parser("register")
    r.add_argument("--batch", required=True)
    r.add_argument("--approver", required=True)
    sub.add_parser("rule-prs")
    ph = sub.add_parser("pull-harness")
    ph.add_argument("--branch", default="main")
    sub.add_parser("refresh-knowledge")
    sub.add_parser("context-digest")
    cp = sub.add_parser("context-pr")
    cp.add_argument("--file", type=Path, required=True, help="에이전트가 쓴 새 팀 맥락 파일")
    cp.add_argument("--summary", required=True, help="무엇을 왜 바꿨는지 한두 문장")
    cp.add_argument("--base-sha", required=True, help="매일 정리 출력에 적힌 기준 커밋(그 뒤 dev의 팀 맥락이 바뀌면 거부)")
    j = sub.add_parser("jobs")
    j.add_argument("--write", action="store_true", help="Hermes scripts 폴더에 실행 파일을 쓴다")
    return p


def jobs_output(home: Path | None, write: bool) -> list[str]:
    s = load_central(home)
    if not s.planner_channel_id or not s.notice_channel_id:
        raise ValueError("중앙 설정에 planner_channel_id와 notice_channel_id를 넣어 주세요")
    all_jobs = hermes_jobs.jobs({k: m.channel_id for k, m in s.team.members.items()},
                                s.planner_channel_id, s.notice_channel_id, context=s.archive_dir is not None)
    lines = []
    if write:
        written = hermes_jobs.write_wrappers(hermes_home() / "scripts", HARNESS_ROOT, all_jobs,
                                             home.resolve() if home else None)
        lines.append(f"실행 파일 {len(written)}개를 썼습니다: {hermes_home() / 'scripts'}")
    lines.append("예약 작업 등록 명령(PowerShell):")
    lines += [hermes_jobs.cron_command(job) for job in all_jobs]
    return lines


COMMANDS = {  # 인자 없이 부르는 명령
    "briefing": Central.briefing, "precheck": Central.precheck, "rule-prs": Central.rule_pr_notice,
    "context-digest": Central.context_digest, "refresh-knowledge": Central.refresh_knowledge,
}


def run(args: argparse.Namespace) -> list[str]:
    if args.cmd == "jobs":
        return jobs_output(args.home, args.write)
    c = build(args.home)
    if args.cmd in COMMANDS:
        return COMMANDS[args.cmd](c)
    if args.cmd == "nudge":
        return c.nudge(args.member)
    if args.cmd == "drafts":
        codes = tuple(x.strip() for x in args.codes.split(",") if x.strip())
        return c.drafts(args.wbs, args.week, codes)
    if args.cmd == "register":
        return c.register(args.batch, args.approver)
    if args.cmd == "pull-harness":
        return c.pull_harness(args.branch)
    return c.context_pr(args.file.read_text(encoding="utf-8"), args.summary, args.base_sha)


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    args = parser().parse_args(argv)
    try:
        lines = run(args)
    except Exception as e:  # 예약 작업에서는 이유 한 줄이 Discord 실패 알림으로 간다
        print(f"[중앙 Hermes] {args.cmd} 실패: {e}", file=sys.stderr)
        return 1
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
