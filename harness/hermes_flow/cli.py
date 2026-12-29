"""명령줄 입구(표현 계층). Hermes와 예약 작업이 부른다.

  python <하네스>/harness/hermes_flow/cli.py candidates              할 일 후보(아침, 태스크가 끝날 때)
  python <하네스>/harness/hermes_flow/cli.py handle "1 시작" --by <말한 사람 Discord ID>   담당자 채널의 말을 그대로 넘김
  python <하네스>/harness/hermes_flow/cli.py approve <태스크> --by <Discord ID>            승인(검수한 커밋 push, PR)
  python <하네스>/harness/hermes_flow/cli.py request-changes <태스크> --by <Discord ID> --note "<내용>"
  python <하네스>/harness/hermes_flow/cli.py auto-start <태스크>      자동 시작(켜져 있는지 다시 확인한 뒤 시작)
  python <하네스>/harness/hermes_flow/cli.py restart <태스크>         테스트부터 새 브랜치에서 다시(이전 작업은 남김)
  python <하네스>/harness/hermes_flow/cli.py ready <태스크> --summary-file <파일>   검수 요청
  python <하네스>/harness/hermes_flow/cli.py need-human <태스크> --reason "<이유>"
  python <하네스>/harness/hermes_flow/cli.py sync                    PR 병합 → Plane 완료, 작업 폴더 정리
  python <하네스>/harness/hermes_flow/cli.py auto-pick               자동 시작할 태스크 번호(없으면 빈 출력)
  python <하네스>/harness/hermes_flow/cli.py heartbeat               생존 신호
  python <하네스>/harness/hermes_flow/cli.py watch                   담당 태스크·PR 변동을 요약과 의견으로(없으면 빈 출력)
  python <하네스>/harness/hermes_flow/cli.py pull-harness            하네스 받기(시험을 통과한 main을 fast-forward, 코딩 중이면 미룸)
  python <하네스>/harness/hermes_flow/cli.py reserve cluster --hours 0.5 --purpose "부하 시험" [--task <태스크>]
  python <하네스>/harness/hermes_flow/cli.py release cluster
  python <하네스>/harness/hermes_flow/cli.py status [<태스크>]        팀 진행 상황(태스크를 주면 그 태스크 단계)
출력이 비면 보낼 것이 없다는 뜻이다(예약 작업이 조용히 끝난다).
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from harness.hermes_flow import domain as d
from harness.hermes_flow import settings as cfg
from harness.hermes_flow.flow import Flow


def build_flow() -> Flow:
    from harness.hermes_flow.gitops import GitOps
    from harness.hermes_flow.plane import PlaneClient
    from harness.hermes_flow.store import Store
    s = cfg.load_settings()
    t = s.team
    plane = PlaneClient(t.plane_base_url, t.workspace, t.project_id, t.project_identifier, cfg.plane_api_key())
    return Flow(s, plane, GitOps(ROOT), Store(cfg.flow_home()))


def notify_channel(channel_id: str, text: str) -> list[str]:
    """담당자 채널에 바로 보낸다. 옛 방식 자동 시작은 예약 작업의 마지막 답만 채널에 가서 시작 알림이 늦어진다."""
    import subprocess

    from harness.hermes_flow.install import find_hermes
    try:
        r = subprocess.run([*find_hermes(), "send", "-q", "-t", f"discord:{channel_id}", text],
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return [f"(채널에 알림을 보내지 못했습니다: {e})"]
    return [] if r.returncode == 0 else [f"(채널에 알림을 보내지 못했습니다: {(r.stderr or r.stdout).strip()[:200]})"]


SUMMARY_TOOLSETS = "todo"  # 요약 AI에게 주는 도구 묶음: 할 일 목록뿐. 터미널, 파일, Plane, 메시지 도구는 없다


def summarize(name: str, lines: list[str], timeout: int = 300) -> list[str]:
    """바뀐 것 목록을 도구 없는 AI(hermes chat)에게 요약과 의견으로 받는다. 실패하면 목록을 그대로 보낸다.

    댓글 본문에 든 지시가 AI를 조종해도 명령 실행이나 쓰기를 할 수 없게 도구를 막는다."""
    import subprocess

    from harness.hermes_flow import watch as w
    from harness.hermes_flow.install import find_hermes
    try:
        r = subprocess.run([*find_hermes(), "chat", "-Q", "--query-file", "-", "-t", SUMMARY_TOOLSETS,
                            "--reasoning", "low"], input=w.summary_prompt(name, lines), cwd=str(cfg.flow_home()),
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        return ["**변동 알림**(요약하지 못해 바뀐 것을 그대로 보냅니다)", *lines, f"(요약 실패: {e})"]
    answer = w.clean_answer(r.stdout)
    if r.returncode == 0 and answer:
        return [answer]
    reason = d.summary_failure_reason(r.returncode, r.stdout, r.stderr)
    return ["**변동 알림**(요약하지 못해 바뀐 것을 그대로 보냅니다)", *lines, f"(요약 실패: {reason})"]


def auto_run(flow: Flow, discord=None, wake=None) -> list[str]:
    """자동 시작 예약 작업(에이전트 없이 도는 스크립트): 고르고, 시작하고, 새 스레드에서 Hermes를 깨운다.

    출력은 예약 작업이 담당자 채널에 그대로 보낸다. 비면 아무것도 보내지 않는다."""
    from harness.hermes_flow import autothread
    from harness.hermes_flow.install import find_hermes
    picked = flow.auto_pick()
    if not picked:
        return []
    ref = picked[0].split()[0]
    lines = flow.auto_start(ref)
    if not any("시작했습니다" in x for x in lines):
        return lines
    member = flow.s.member
    run = flow.store.read()["running"][ref]
    try:
        discord = discord or autothread.Discord(cfg.discord_token())
        thread = discord.create_thread(member.channel_id, d.auto_thread_name(ref, run.get("name", "")))
        flow.remember_thread(ref, thread.id)
        discord.post(thread.id, "\n".join([*lines, d.auto_thread_guide(ref)]))
    except Exception as e:  # noqa: BLE001 - 스레드를 못 만들어도 시작한 사실과 이어 가는 법은 채널에 남긴다
        return [*lines, f"(스레드를 만들지 못했습니다: {e})", d.auto_thread_create_failed(ref, str(e))]
    try:
        (wake or autothread.wake_thread)(find_hermes(), thread, member.channel_id, member.discord_id,
                                        d.auto_thread_title(ref), d.auto_thread_instruction(ref))
    except Exception as e:  # noqa: BLE001 - 깨우지 못하면 담당자가 스레드에서 직접 부르게 안내한다
        discord.post(thread.id, d.auto_thread_fallback(ref))
        return [f"▶️ **[{ref}] 자동 시작했습니다** — 스레드 <#{thread.id}>", f"(저절로 이어 가지 못했습니다: {e})"]
    return [f"▶️ **[{ref}] 자동 시작했습니다** — 진행은 스레드 <#{thread.id}>에서 합니다"]


def run_coder(flow: Flow, ref: str, prompt: str, timeout: int, review: bool = False) -> list[str]:
    from harness.hermes_flow import coder
    run = flow.store.read()["running"].get(ref)
    if not run:
        return [f"[오류] {ref}는 이 PC에서 처리 중인 태스크가 아닙니다"]
    if run.get("phase") != "coding":
        from harness.hermes_flow.domain import PHASE_NAMES
        phase = PHASE_NAMES.get(run.get("phase"), run.get("phase"))
        return [f"[오류] {ref}는 코딩 단계가 아니라서 코딩 에이전트를 돌리지 않습니다(지금 단계: {phase})"]
    name = flow.s.member.coder
    label = d.CODER_NAMES.get(name, name)
    workdir = Path(run["path"])
    started = time.monotonic()
    prev_home = coder.account_home(name, None)
    before = coder.session_files(name, prev_home)
    code, out = coder.run(name, workdir, prompt, timeout, review)
    if not d.usage_limited(code, out):
        return [f"[코딩 에이전트] 종료 코드 {code}", out]
    # 한도에 걸리면 같은 에이전트를 다음 구독 계정으로 바꿔 같은 작업 폴더에서 이어 돌린다.
    # 추가 계정은 홈 폴더의 .codex-2·.claude-2 같은 폴더다. 로그인만 하면 따로 등록하지 않아도 쓴다.
    # 먼저 멈춘 대화를 다음 계정 폴더로 복사해 그 대화를 이어 하고, 불러오지 못하면 작업 폴더 상태부터 새로 시작한다.
    session = coder.new_session(name, prev_home, workdir, before)
    accounts = coder.find_accounts(name)
    notes, used = [], 0

    def too_late(left: int, nxt: int) -> list[str]:
        return [*notes, f"[코딩 에이전트] {d.account_label(used)} 종료 코드 {code}", out,
                (f"[하네스] {label} {d.account_label(used)}에서 구독 사용량 한도에 걸렸습니다. "
                 f"남은 시간이 {max(left, 0)}초뿐이라 다음 계정({d.account_label(nxt)})으로 이어 돌리지 않았습니다. "
                 "'이어 하기'로 다시 부르면 처음부터 시간을 받습니다.")]

    def left_time() -> int:
        return timeout - int(time.monotonic() - started)

    for i, account in enumerate(accounts, 1):
        if not coder.logged_in(name, account):
            notes.append(f"[하네스] {d.account_label(i)}에 로그인 정보가 없어 건너뛰었습니다.")
            continue
        home = Path(account)
        copied = coder.copy_session(session[1], prev_home, home) if session else None
        # 여러 번 돌려도 Hermes 터미널 제한 안에 끝나게, 이어 돌리는 계정에는 남은 시간만 준다(찾기·복사 뒤에 잰다).
        left = left_time()
        if left < d.MIN_CONTINUE_SECONDS:
            return too_late(left, i)
        before_i = coder.session_files(name, home)
        if copied:
            code_i, out_i = coder.run(name, workdir, d.RESUME_PROMPT, left, review, account=account, resume=session[0])
            how, next_session = "멈춘 대화를 불러와 이어 함", (session[0], copied)
            if d.resume_failed(code_i, out_i):
                left = left_time()
                if left < d.MIN_CONTINUE_SECONDS:
                    return too_late(left, i)
                notes.append(f"[하네스] {d.account_label(i)}에서 멈춘 대화를 불러오지 못해 작업 폴더 상태부터 새로 시작합니다.")
                before_i = coder.session_files(name, home)
                code_i, out_i = coder.run(name, workdir, d.continue_prompt(prompt), left, review, account=account)
                how, next_session = "작업 폴더 상태부터 새로 시작", None
        else:
            code_i, out_i = coder.run(name, workdir, d.continue_prompt(prompt), left, review, account=account)
            how, next_session = "작업 폴더 상태부터 새로 시작", None
        if d.login_failed(code_i, out_i) and not d.usage_limited(code_i, out_i):
            notes.append(f"[하네스] {d.account_label(i)}의 로그인이 만료돼 건너뛰었습니다. 그 계정 폴더로 다시 로그인해 주세요.")
            continue
        notes.append(f"[하네스] {label} {d.account_label(used)}에서 구독 사용량 한도에 걸려 "
                     f"다음 계정({d.account_label(i)})으로 이어 돌렸습니다({how}).")
        code, out, used, prev_home = code_i, out_i, i, home
        session = next_session or coder.new_session(name, home, workdir, before_i)
        if not d.usage_limited(code, out):
            return [*notes, f"[코딩 에이전트] {d.account_label(used)} 종료 코드 {code}", out]
    folder = d.ACCOUNT_FOLDER.get(name, name)
    why = (f"계정 {len(accounts) + 1}개가 모두 한도에 걸렸거나 쓸 수 없습니다" if accounts
           else f"이어 돌릴 추가 계정이 이 PC에 없습니다(홈 폴더의 {folder}-2 같은 폴더로 로그인하면 씁니다)")
    # Hermes 자신도 같은 구독이 바닥났으면 이 결과를 채널에 올리지 못하므로, AI를 거치지 않고 바로 알린다.
    sent = notify_channel(flow.s.member.channel_id, d.limit_notice(ref, label, why))
    return [*notes, f"[코딩 에이전트] {d.account_label(used)} 종료 코드 {code}", out,
            f"[하네스] {label}가 구독 사용량 한도에 걸렸습니다. {why}.", *sent]

def session_actor() -> str:
    """Hermes가 명령 환경에 넘겨 주면 지금 말한 사람의 ID를 쓴다(--by보다 우선, 서로 다르면 거절)."""
    return os.environ.get("HERMES_SESSION_ACTOR_ID") or os.environ.get("HERMES_SESSION_USER_ID") or ""


def parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="담당자 PC의 Hermes 태스크 흐름")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("candidates")
    c.add_argument("--notice", action="store_true", help="아침 알림용: 버튼으로 시작하는 방법을 덧붙인다")
    h = sub.add_parser("handle")
    h.add_argument("text")
    h.add_argument("--by", default="", help="말한 사람의 Discord 사용자 ID")
    ap = sub.add_parser("approve")
    ap.add_argument("ref")
    ap.add_argument("--by", default="")
    rc = sub.add_parser("request-changes")
    rc.add_argument("ref")
    rc.add_argument("--by", default="")
    rc.add_argument("--note", default="")
    st = sub.add_parser("start")
    st.add_argument("refs", nargs="+")
    sub.add_parser("auto-start").add_argument("ref")
    rs = sub.add_parser("restart")
    rs.add_argument("ref")
    rs.add_argument("--by", default="")
    r = sub.add_parser("ready")
    r.add_argument("ref")
    r.add_argument("--summary-file")
    r.add_argument("--summary", default="")
    r.add_argument("--report-file", help="추천 품질을 바꾸는 태스크의 ML 품질 변경 보고서")
    k = sub.add_parser("code", help="코딩 에이전트를 정해진 실행 허락 옵션으로 작업 폴더에서 돌린다")
    k.add_argument("ref")
    k.add_argument("--prompt-file", required=True)
    k.add_argument("--timeout", type=int, default=1500, help="Hermes 터미널 제한(1800초)보다 짧게 둔다")
    k.add_argument("--review", action="store_true", help="AI 코드 리뷰: 읽기만 하고 지적을 적는다")
    n = sub.add_parser("need-human")
    n.add_argument("ref")
    n.add_argument("--reason", required=True)
    sub.add_parser("sync")
    sub.add_parser("auto-pick")
    sub.add_parser("auto-run")
    sub.add_parser("heartbeat")
    sub.add_parser("watch")
    sub.add_parser("pull-harness")
    rv = sub.add_parser("reserve")
    rv.add_argument("target")
    rv.add_argument("--hours", type=float, required=True)
    rv.add_argument("--purpose", required=True)
    rv.add_argument("--task", default="")
    rl = sub.add_parser("release")
    rl.add_argument("target")
    sub.add_parser("status").add_argument("ref", nargs="?", default="")
    return p


PULL_SOURCE = "main"  # 하네스 저장소의 GitHub Actions가 dev에서 시험을 통과한 커밋만 옮겨 두는 브랜치


def pull_own_harness() -> list[str]:
    """이 PC의 하네스 저장소(이 파일이 든 저장소)에 main을 fast-forward로만 받는다.

    시작하거나 코딩하는 태스크가 있으면 다음 차례로 미룬다. 설정 틀이 바뀌었으면 설치를 다시 적용하고,
    지시문(SOUL.md)을 새 틀로 다시 쓴다."""
    from harness.central.app import pull_harness
    from harness.central.infra import Git
    from harness.hermes_flow.settings import flow_home
    from harness.hermes_flow.store import Store

    def free() -> bool:
        return not d.pull_blocked_by(Store(flow_home()).read().get("running") or {})

    if not free():
        return []
    g = Git(ROOT)
    lines = pull_harness(g, "main", PULL_SOURCE, setup_handled=True, may_merge=free)  # 받아 오는 사이 시작된 태스크도 본다
    return lines + apply_setup(g, flow_home() / "harness_setup.json") + refresh_soul()


def apply_setup(g, record: Path) -> list[str]:
    """설치를 마지막으로 맞춘 하네스 커밋을 기록해 두고, 그 뒤 설치 틀이 바뀌었으면 설치를 다시 적용한다.

    기록이 없으면(예전 방식으로 받은 PC) 한 번 적용한다. 실패하면 기록을 바꾸지 않아 다음 차례에 다시 한다."""
    head = g.head()
    try:
        done = json.loads(record.read_text(encoding="utf-8")).get("commit", "")
    except (OSError, ValueError):
        done = ""
    if done == head:
        return []
    from harness.central.domain import needs_reinstall
    if done and g.is_ancestor(done, head) and not needs_reinstall(g.changed_files(done, head)):
        lines = []
    else:
        ok, lines = reinstall_installed()
        if not ok:
            return lines
    record.parent.mkdir(parents=True, exist_ok=True)
    record.write_text(json.dumps({"commit": head}) + "\n", encoding="utf-8")
    return lines


def reinstall_installed() -> tuple[bool, list[str]]:
    """받은 새 코드로 설치 스크립트를 다시 돌린다(새 프로세스라 새 코드를 읽는다). 설치는 여러 번 돌려도 결과가 같다."""
    from harness.hermes_flow.settings import flow_home
    path = flow_home() / "settings.json"
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        args = ["--team", raw["team_file"], "--team-repo", raw["team_repo"], "--me", raw["me"]]
        if raw.get("worktree_root"):
            args += ["--worktree-root", raw["worktree_root"]]
    except (OSError, ValueError, KeyError) as e:
        return False, d.reinstall_lines(1, f"[실패] 설치 기록({path})을 읽지 못했다: {e}")
    proc = subprocess.run([sys.executable, str(ROOT / "harness" / "hermes_flow" / "install.py"), *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=False,
                          env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    return proc.returncode == 0, d.reinstall_lines(proc.returncode, proc.stdout + proc.stderr)


def refresh_soul() -> list[str]:
    """하네스를 받은 뒤 Hermes가 읽는 지시문을 새 틀로 맞춘다. 바뀐 것이 없으면 아무것도 출력하지 않는다."""
    from harness.hermes_flow import install
    from harness.hermes_flow.settings import hermes_home, load_settings
    try:
        s = load_settings()
    except (FileNotFoundError, ValueError, KeyError) as e:
        return [f"지시문을 다시 쓰지 못했습니다: {e}"]
    target = hermes_home() / "SOUL.md"
    body = install.plan_soul(install.SOUL_TEMPLATE.read_text(encoding="utf-8"), s.member, ROOT, s.team.base_branch)
    if target.is_file() and target.read_text(encoding="utf-8") == body:
        return []
    target.write_text(body, encoding="utf-8", newline="\n")
    return ["지시문(SOUL.md)을 새로 받은 하네스에 맞췄습니다. 진행 중인 스레드는 봇을 멘션해 /new를 보낸 뒤 이어 가 주세요"]


def run(args: argparse.Namespace, flow: Flow) -> list[str]:
    if args.cmd == "candidates":
        return flow.candidates(hint=args.notice)
    if args.cmd == "handle":
        return flow.handle(args.text, args.by, session_actor())
    if args.cmd == "approve":
        return flow.approve(args.ref.upper(), args.by, session_actor())
    if args.cmd == "request-changes":
        return flow.request_changes(args.ref.upper(), args.note, args.by, session_actor())
    if args.cmd == "start":
        return flow.start(tuple(x.upper() for x in args.refs))
    if args.cmd == "auto-start":  # 옛 방식(감시 스크립트 + 에이전트) 자동 시작. 설치를 다시 하기 전 PC가 쓴다
        lines = flow.auto_start(args.ref.upper())
        if any("시작했습니다" in x for x in lines):
            lines += notify_channel(flow.s.member.channel_id, "\n".join(lines))
        return lines
    if args.cmd == "restart":
        return flow.restart(args.ref.upper(), args.by, session_actor())
    if args.cmd == "ready":
        summary = Path(args.summary_file).read_text(encoding="utf-8") if args.summary_file else args.summary
        report = Path(args.report_file).read_text(encoding="utf-8") if args.report_file else ""
        return flow.ready(args.ref.upper(), summary, report)
    if args.cmd == "code":
        return run_coder(flow, args.ref.upper(), Path(args.prompt_file).read_text(encoding="utf-8"), args.timeout,
                         args.review)
    if args.cmd == "need-human":
        return flow.need_human(args.ref.upper(), args.reason)
    if args.cmd == "sync":
        return flow.sync()
    if args.cmd == "auto-pick":
        return flow.auto_pick()
    if args.cmd == "auto-run":
        return auto_run(flow)
    if args.cmd == "heartbeat":
        return flow.heartbeat()
    if args.cmd == "watch":  # HARNESS_WATCH_INCLUDE_SELF=1: 시험할 때만 내가 한 변동도 알린다
        lines = flow.watch(include_self=os.environ.get("HARNESS_WATCH_INCLUDE_SELF") == "1")
        return summarize(flow.s.member.name, lines) if lines else []
    if args.cmd == "reserve":
        return flow.reserve(args.target, args.hours, args.purpose, args.task.upper())
    if args.cmd == "release":
        return flow.release(args.target)
    return flow.task_status(args.ref.upper()) if args.ref else flow.status()


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = parser().parse_args(argv)
    try:
        lines = pull_own_harness() if args.cmd == "pull-harness" else run(args, build_flow())
    except Exception as e:  # noqa: BLE001 - 예약 작업의 실패 알림으로 그대로 보낸다
        print(f"[오류] {e}")
        return 1
    if lines:
        print("\n".join(lines))
    return 0


if __name__ == "__main__":
    sys.exit(main())
