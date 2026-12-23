"""Plane REST 호출(인프라). 주소 형식은 Plane 공식 파이썬 SDK(plane-sdk)와 같다.

  <PLANE_BASE_URL>/api/v1/workspaces/<워크스페이스>/projects/<프로젝트>/work-items/ …
  인증 머리글: X-Api-Key
시험에서는 같은 메서드를 가진 가짜로 바꿔 끼운다.
"""
from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request

from harness.hermes_flow.domain import Task


class PlaneError(RuntimeError):
    pass


class PlaneClient:
    def __init__(self, base_url: str, workspace: str, project_id: str, project_identifier: str, api_key: str,
                 timeout: int = 30):
        if not api_key:
            raise PlaneError("PLANE_API_KEY 환경 변수가 없다")
        self.root = f"{base_url.rstrip('/')}/api/v1/workspaces/{workspace}/"
        self.web = f"{base_url.rstrip('/')}/{workspace}/"
        self.project = f"projects/{project_id}/"
        self.identifier = project_identifier
        self.key = api_key
        self.timeout = timeout

    # ---- 기본 호출 ----

    def _call(self, method: str, path: str, data: dict | None = None, params: dict | None = None):
        url = self.root + path.strip("/") + "/"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        body = json.dumps(data).encode("utf-8") if data is not None else None
        req = urllib.request.Request(url, data=body, method=method,
                                     headers={"X-Api-Key": self.key, "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # 팀 Plane 주소만 부른다
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise PlaneError(f"Plane {method} {path}: HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise PlaneError(f"Plane에 연결하지 못했다: {e.reason}") from e
        return json.loads(raw) if raw else None

    def _pages(self, path: str, params: dict | None = None) -> list[dict]:
        out, cursor = [], None
        for _ in range(50):
            p = dict(params or {}, per_page=100)
            if cursor:
                p["cursor"] = cursor
            page = self._call("GET", path, params=p)
            if isinstance(page, list):
                return out + page
            out += page.get("results", [])
            if not page.get("next_page_results"):
                return out
            cursor = page.get("next_cursor")
        return out

    # ---- 읽기 ----

    def cycles(self) -> list[dict]:
        return self._pages(self.project + "cycles")

    def cycle_items(self, cycle_id: str) -> list[Task]:
        rows = self._pages(self.project + f"cycles/{cycle_id}/cycle-issues")
        # 응답이 작업 항목이 아니라 연결 행(issue 필드에 작업 항목 ID)이면 작업 항목을 따로 읽는다.
        return [self.to_task(self._call("GET", self.project + f"work-items/{x['issue']}")
                             if "sequence_id" not in x and x.get("issue") else x) for x in rows]

    def items(self) -> list[Task]:
        return [self.to_task(x) for x in self._pages(self.project + "work-items")]

    def item(self, ref: str) -> Task:
        prefix, _, number = ref.upper().rpartition("-")
        return self.to_task(self._call("GET", f"work-items/{prefix}-{number}"))

    def blocked_by(self, item_id: str) -> list[str]:
        rel = self._call("GET", self.project + f"work-items/{item_id}/relations") or {}
        return relation_ids(rel.get("blocked_by"))

    def labels(self) -> dict[str, str]:
        return {x["name"]: x["id"] for x in self._pages(self.project + "labels")}

    def states(self) -> list[dict]:
        return self._pages(self.project + "states")

    # ---- 변동 알림용 읽기 ----

    def assigned(self, user_id: str) -> list[dict]:
        """이 사람이 담당인 작업 항목: {id, ref, name, state, updated}."""
        return [{"id": x["id"], "ref": f"{self.identifier}-{x.get('sequence_id')}", "name": x.get("name", ""),
                 "state": x.get("state") or "", "updated": x.get("updated_at") or ""}
                for x in self._pages(self.project + "work-items") if user_id in _ids(x.get("assignees"))]

    def comments(self, item_id: str) -> list[dict]:
        """댓글을 오래된 것부터: {id, actor, text(HTML)}. Plane은 새것부터 준다."""
        rows = sorted(self._pages(self.project + f"work-items/{item_id}/comments"), key=lambda c: c.get("created_at") or "")
        return [{"id": c["id"], "actor": c.get("actor") or c.get("created_by") or "", "text": c.get("comment_html") or ""}
                for c in rows]

    def state_actor(self, item_id: str) -> str:
        """마지막으로 상태를 바꾼 사람(변경 기록은 오래된 것부터 온다). 모르면 빈 값."""
        changes = [a for a in self._pages(self.project + f"work-items/{item_id}/activities") if a.get("field") == "state"]
        return (changes[-1].get("actor") or "") if changes else ""

    def item_url(self, ref: str) -> str:
        return f"{self.web}browse/{ref}/"

    # ---- 쓰기 ----

    def set_state(self, item_id: str, state_id: str) -> None:
        self._call("PATCH", self.project + f"work-items/{item_id}", {"state": state_id})

    def set_labels(self, item_id: str, label_ids: list[str]) -> None:
        self._call("PATCH", self.project + f"work-items/{item_id}", {"labels": label_ids})

    def set_description(self, item_id: str, description_html: str) -> None:
        self._call("PATCH", self.project + f"work-items/{item_id}", {"description_html": description_html})

    def comment(self, item_id: str, text: str) -> None:
        paragraphs = "".join(f"<p>{_esc(line)}</p>" for line in text.splitlines() if line.strip())
        self._call("POST", self.project + f"work-items/{item_id}/comments", {"comment_html": paragraphs})

    def create(self, name: str, description_html: str, label_ids: list[str], state_id: str | None = None) -> Task:
        data = {"name": name, "description_html": description_html, "labels": label_ids}
        if state_id:
            data["state"] = state_id
        return self.to_task(self._call("POST", self.project + "work-items", data))

    # ---- 변환 ----

    def to_task(self, x: dict) -> Task:
        return Task(id=x["id"], ref=f"{self.identifier}-{x.get('sequence_id')}", name=x.get("name", ""),
                    priority=x.get("priority") or "none", target_date=x.get("target_date"),
                    sequence_id=int(x.get("sequence_id") or 0), state_id=x.get("state") or "",
                    assignees=tuple(_ids(x.get("assignees"))), labels=tuple(_ids(x.get("labels"))),
                    description_html=x.get("description_html") or "")


def _ids(values) -> list[str]:
    return [v["id"] if isinstance(v, dict) else v for v in values or []]


def _esc(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def relation_ids(entries) -> list[str]:
    """관계 목록 → 작업 항목 ID. Plane은 {"project_id", "issue_id"} 묶음으로 주고, 옛 응답은 ID 문자열이다."""
    out = []
    for e in entries or []:
        if isinstance(e, dict):
            e = e.get("issue_id") or e.get("id") or ""
        if isinstance(e, str) and e:
            out.append(e)
    return out
