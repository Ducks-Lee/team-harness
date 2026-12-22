"""자동 시작한 태스크를 담당자 채널의 새 스레드에서 진행하게 하는 부분(외부 호출: Discord API, hermes 명령).

Hermes는 자기 봇이 쓴 글에는 답하지 않는다. 그래서 스레드를 만든 뒤 Hermes 칸반 알림의 '깨우기'를 쓴다.
칸반 카드 하나를 만들어 그 스레드를 깨울 곳으로 구독시키고 바로 완료하면, Hermes가 그 스레드의 대화에서
한 차례를 돈다. 그 대화는 보통 Discord 대화와 같아서 버튼(clarify)을 띄울 수 있고 담당자의 답이 이어진다.
"""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass

API = "https://discord.com/api/v10"
PUBLIC_THREAD = 11
ARCHIVE_MINUTES = 10080  # 7일. 검수·병합 대기 동안 스레드가 닫히지 않게 한다


@dataclass(frozen=True)
class Thread:
    id: str
    guild_id: str


class Discord:
    def __init__(self, token: str, timeout: float = 20):
        self.token, self.timeout = token, timeout

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method, headers={
            "Authorization": f"Bot {self.token}", "Content-Type": "application/json", "User-Agent": "team-harness"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                return json.loads(r.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as e:  # 응답 본문에는 토큰이 없다. 상태와 앞부분만 올린다
            raise RuntimeError(f"Discord {method} {path.split('?')[0]} 실패: {e.code} "
                               f"{e.read().decode('utf-8', 'replace')[:200]}") from None

    def create_thread(self, channel_id: str, name: str) -> Thread:
        guild = self._call("GET", f"/channels/{channel_id}").get("guild_id", "")
        made = self._call("POST", f"/channels/{channel_id}/threads",
                          {"name": name[:100], "type": PUBLIC_THREAD, "auto_archive_duration": ARCHIVE_MINUTES})
        return Thread(str(made["id"]), str(guild))

    def post(self, channel_id: str, text: str) -> None:
        self._call("POST", f"/channels/{channel_id}/messages",
                   {"content": text[:2000], "allowed_mentions": {"parse": []}})


def _hermes(hermes: list[str], *args: str) -> str:
    r = subprocess.run([*hermes, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                       timeout=120, check=False)
    if r.returncode != 0:
        raise RuntimeError(f"hermes {' '.join(args[:2])} 실패: {(r.stderr or r.stdout).strip()[-300:]}")
    return r.stdout


def wake_thread(hermes: list[str], thread: Thread, channel_id: str, user_id: str, title: str, instruction: str) -> str:
    """칸반 카드를 만들어 스레드를 깨울 곳으로 구독시키고 바로 완료한다. 카드 번호를 돌려준다.

    카드는 막힘 상태로 만들어 곧바로 완료하므로 칸반 작업자가 실행하지 않는다. user_id는 담당자 Discord ID다. 깨운 대화의 말한 사람이 담당자가 되어,
    그 대화에서 누른 승인 버튼도 담당자 본인 것으로 확인된다."""
    _hermes(hermes, "kanban", "init")
    # 막힘 상태로 만들면 칸반 작업자가 집어 가지 않는다. 구독은 만든 뒤의 사건만 알리므로 완료 한 번만 깨운다.
    out = _hermes(hermes, "kanban", "create", title, "--body", instruction, "--initial-status", "blocked", "--json")
    try:
        card = str(json.loads(out)["id"])
    except (ValueError, KeyError, TypeError):
        raise RuntimeError(f"칸반 카드 번호를 읽지 못했습니다: {out.strip()[:200]}") from None
    _hermes(hermes, "kanban", "notify-subscribe", card, "--platform", "discord", "--chat-id", thread.id,
            "--thread-id", thread.id, "--chat-type", "thread", "--parent-chat-id", channel_id,
            "--guild-id", thread.guild_id, "--user-id", user_id, "--delivery-mode", "wake")
    _hermes(hermes, "kanban", "complete", card, "--result", "자동 시작했습니다", "--summary", instruction)
    return card
