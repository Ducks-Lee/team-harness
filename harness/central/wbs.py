"""WBS 읽기(인프라): 엑셀(xlsx)의 'WBS' 시트나 마크다운 표를 머리글 → 값 사전의 목록으로 바꾼다.

표준 라이브러리만 쓴다(xlsx는 zip 안의 XML). 날짜 칸(시작일·마감일)의 엑셀 일련번호는 날짜로 바꾼다.
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from datetime import date, timedelta
from pathlib import Path

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
      "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
      "p": "http://schemas.openxmlformats.org/package/2006/relationships"}
DATE_COLUMNS = ("시작일", "마감일")
EXCEL_EPOCH = date(1899, 12, 30)
EXCEL_EPOCH_1904 = date(1904, 1, 1)
_COL = re.compile(r"[A-Z]+")


def read_rows(path: Path, sheet: str = "WBS") -> list[dict]:
    if path.suffix.lower() == ".xlsx":
        return _xlsx_rows(path, sheet)
    return markdown_rows(path.read_text(encoding="utf-8"))


def markdown_rows(text: str) -> list[dict]:
    """첫 번째 마크다운 표. 머리글 줄과 구분 줄 다음부터 값이다."""
    rows = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    if len(rows) < 2:
        return []
    header = _split(rows[0])
    out = []
    for n, line in enumerate(rows[2:], start=3):
        cells = _split(line)
        if len(cells) != len(header):
            raise ValueError(f"표 {n}번째 줄의 칸 수({len(cells)})가 머리글({len(header)})과 다릅니다: {line[:80]}")
        out.append(_dates(dict(zip(header, cells))))
    return out


def _split(line: str) -> list[str]:
    """칸 나누기. 칸 안의 '\\|'는 글자 '|'로 본다."""
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [c.strip().replace("\\|", "|") for c in re.split(r"(?<!\\)\|", body)]


def _col_index(ref: str) -> int:
    n = 0
    for ch in _COL.match(ref).group(0):
        n = n * 26 + ord(ch) - 64
    return n - 1


def _xlsx_rows(path: Path, sheet: str) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
                shared.append("".join(t.text or "" for t in si.iter(f"{{{NS['m']}}}t")))
        target = _sheet_path(z, sheet)
        root = ET.fromstring(z.read(target))
        epoch = _epoch(z)
    table = []
    for row in root.iter(f"{{{NS['m']}}}row"):
        cells = {_col_index(c.get("r")): _cell_value(c, shared) for c in row.findall("m:c", NS)}
        if cells:
            table.append([cells.get(i, "") for i in range(max(cells) + 1)])
    if not table:
        return []
    header = [h.strip() for h in table[0]]
    return [_dates(dict(zip(header, r)), epoch) for r in table[1:] if any(str(x).strip() for x in r)]


def _epoch(z: zipfile.ZipFile) -> date:
    """엑셀 날짜 기준일. 1904 체계 통합 문서는 기준일이 다르다."""
    pr = ET.fromstring(z.read("xl/workbook.xml")).find("m:workbookPr", NS)
    return EXCEL_EPOCH_1904 if pr is not None and pr.get("date1904") in ("1", "true") else EXCEL_EPOCH


def _cell_value(c: ET.Element, shared: list[str]) -> str:
    kind = c.get("t")
    if kind == "inlineStr":
        return "".join(t.text or "" for t in c.iter(f"{{{NS['m']}}}t"))
    v = c.find("m:v", NS)
    value = "" if v is None else (v.text or "")
    return shared[int(value)] if kind == "s" and value else value


def _sheet_path(z: zipfile.ZipFile, sheet: str) -> str:
    wb = ET.fromstring(z.read("xl/workbook.xml"))
    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
    targets = {r.get("Id"): r.get("Target") for r in rels.findall("p:Relationship", NS)}
    for s in wb.iter(f"{{{NS['m']}}}sheet"):
        if s.get("name") == sheet:
            target = targets[s.get(f"{{{NS['r']}}}id")].lstrip("/")
            return target if target.startswith("xl/") else "xl/" + target
    raise ValueError(f"'{sheet}' 시트가 없습니다")


def _dates(row: dict, epoch: date = EXCEL_EPOCH) -> dict:
    for key in DATE_COLUMNS:
        value = str(row.get(key) or "").strip()
        if re.fullmatch(r"\d+(\.\d+)?", value):
            row[key] = epoch + timedelta(days=int(float(value)))
        elif re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", value):
            row[key] = date.fromisoformat(value[:10])
    return row
