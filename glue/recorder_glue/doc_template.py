"""Builds the meeting-notes template Doc once, in recorder@'s Drive, with the same look as the team's hand-written notes: Docs defaults (Arial 11, A4), a centred title and subtitle, a two-column header table, Agenda, Notes, Action Items as a checklist, and a second tab for the transcript.

Every meeting Doc is a copy of this template with the {{PLACEHOLDERS}} replaced, so the styling never depends on HTML import. Rebuild with scripts/make_doc_template.py; the id lives in .secrets/secrets.json as meeting_recorder.doc_template_id."""
from __future__ import annotations

from typing import Any

PLACEHOLDERS = ["DATE", "TITLE", "ATTENDEES", "INTERACTION", "MEET", "CALENDAR", "RECORDING", "AGENDA", "NOTES", "DECISIONS", "QUESTIONS", "ACTIONS", "TRANSCRIPT"]

# Paragraph order of the Notes tab. (text, named style, alignment or None, bullet preset or None)
SKELETON: list[tuple[str, str, str | None, str | None]] = [
    ("{{DATE}}", "TITLE", "CENTER", None),
    ("{{TITLE}}", "SUBTITLE", "CENTER", None),
    ("", "NORMAL_TEXT", None, None),  # the header table goes after this paragraph
    ("", "HEADING_2", None, None),  # spacer, as in the hand-written template
    ("Agenda", "HEADING_2", None, None),
    ("{{AGENDA}}", "NORMAL_TEXT", None, "BULLET_DISC_CIRCLE_SQUARE"),
    ("", "SUBTITLE", None, None),
    ("Notes", "HEADING_2", None, None),
    ("{{NOTES}}", "NORMAL_TEXT", None, "BULLET_DISC_CIRCLE_SQUARE"),
    ("Decisions", "HEADING_3", None, None),
    ("{{DECISIONS}}", "NORMAL_TEXT", None, "BULLET_DISC_CIRCLE_SQUARE"),
    ("Open questions", "HEADING_3", None, None),
    ("{{QUESTIONS}}", "NORMAL_TEXT", None, "BULLET_DISC_CIRCLE_SQUARE"),
    ("", "SUBTITLE", None, None),
    ("Action Items", "HEADING_2", None, None),
    ("{{ACTIONS}}", "NORMAL_TEXT", None, "BULLET_CHECKBOX"),
]
TABLE_ROWS = [("Attendees", "{{ATTENDEES}}"), ("Interaction", "{{INTERACTION}}"), ("Meet link", "{{MEET}}"), ("Calendar", "{{CALENDAR}}"), ("Recording", "{{RECORDING}}")]
A4 = {"width": {"magnitude": 595.2755905511812, "unit": "PT"}, "height": {"magnitude": 841.8897637795277, "unit": "PT"}}
PT = lambda n: {"magnitude": n, "unit": "PT"}  # noqa: E731


def _paragraphs(content: list[dict[str, Any]]) -> list[tuple[int, int, str]]:
    out = []
    for el in content:
        p = el.get("paragraph")
        if p:
            out.append((el["startIndex"], el["endIndex"], "".join(r.get("textRun", {}).get("content", "") for r in p["elements"]).rstrip("\n")))
    return out


def build_template(docs: Any, drive: Any, name: str, folder_id: str) -> str:
    """docs and drive are googleapiclient services. Returns the new Doc's id."""
    doc_id = drive.files().create(body={"name": name, "mimeType": "application/vnd.google-apps.document", "parents": [folder_id]}, fields="id", supportsAllDrives=True).execute()["id"]
    tab = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()["tabs"][0]["tabProperties"]["tabId"]

    # 1. Page setup and the whole text skeleton in one insert.
    text = "\n".join(t for t, _, _, _ in SKELETON) + "\n"
    docs.documents().batchUpdate(documentId=doc_id, body={"requests": [
        {"updateDocumentStyle": {"documentStyle": {"pageSize": A4, "marginTop": PT(72), "marginBottom": PT(72), "marginLeft": PT(72), "marginRight": PT(72)}, "fields": "pageSize,marginTop,marginBottom,marginLeft,marginRight"}},
        {"updateDocumentTabProperties": {"tabProperties": {"tabId": tab, "title": "Notes"}, "fields": "title"}},
        {"insertText": {"location": {"tabId": tab, "index": 1}, "text": text}},
    ]}).execute()

    # 2. Paragraph styles and bullets, computed from the real indices. Styles first (they do not move indices), bullets from the bottom up.
    content = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()["tabs"][0]["documentTab"]["body"]["content"]
    paras = _paragraphs(content)
    assert len(paras) >= len(SKELETON), f"expected {len(SKELETON)} paragraphs, found {len(paras)}"
    reqs: list[dict[str, Any]] = []
    for (start, end, _), (_, style, align, _) in zip(paras, SKELETON):
        ps: dict[str, Any] = {"namedStyleType": style}
        fields = "namedStyleType"
        if align:
            ps["alignment"] = align
            fields += ",alignment"
        reqs.append({"updateParagraphStyle": {"range": {"tabId": tab, "startIndex": start, "endIndex": end}, "paragraphStyle": ps, "fields": fields}})
    for (start, end, _), (_, _, _, bullet) in reversed(list(zip(paras, SKELETON))):
        if bullet:
            reqs.append({"createParagraphBullets": {"range": {"tabId": tab, "startIndex": start, "endIndex": end}, "bulletPreset": bullet}})
    docs.documents().batchUpdate(documentId=doc_id, body={"requests": reqs}).execute()

    # 3. The header table after the empty paragraph that follows the subtitle.
    content = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()["tabs"][0]["documentTab"]["body"]["content"]
    paras = _paragraphs(content)
    docs.documents().batchUpdate(documentId=doc_id, body={"requests": [{"insertTable": {"location": {"tabId": tab, "index": paras[2][0]}, "rows": len(TABLE_ROWS), "columns": 2}}]}).execute()
    content = docs.documents().get(documentId=doc_id, includeTabsContent=True).execute()["tabs"][0]["documentTab"]["body"]["content"]
    table_el = next(el for el in content if "table" in el)
    table_start = table_el["startIndex"]
    cells = [(cell["content"][0]["startIndex"], ri, ci) for ri, row in enumerate(table_el["table"]["tableRows"]) for ci, cell in enumerate(row["tableCells"])]
    reqs = []
    for idx, ri, ci in sorted(cells, reverse=True):  # bottom-up so earlier indices stay valid
        reqs.append({"insertText": {"location": {"tabId": tab, "index": idx}, "text": TABLE_ROWS[ri][ci]}})
    reqs.append({"updateTableColumnProperties": {"tableStartLocation": {"tabId": tab, "index": table_start}, "columnIndices": [0], "tableColumnProperties": {"widthType": "FIXED_WIDTH", "width": PT(149.25)}, "fields": "widthType,width"}})
    reqs.append({"updateTableColumnProperties": {"tableStartLocation": {"tabId": tab, "index": table_start}, "columnIndices": [1], "tableColumnProperties": {"widthType": "FIXED_WIDTH", "width": PT(318.75)}, "fields": "widthType,width"}})
    reqs.append({"updateTableCellStyle": {"tableStartLocation": {"tabId": tab, "index": table_start}, "tableCellStyle": {"paddingLeft": PT(5), "paddingRight": PT(5), "paddingTop": PT(5), "paddingBottom": PT(5)}, "fields": "paddingLeft,paddingRight,paddingTop,paddingBottom"}})
    docs.documents().batchUpdate(documentId=doc_id, body={"requests": reqs}).execute()

    # 4. Second tab for the transcript.
    res = docs.documents().batchUpdate(documentId=doc_id, body={"requests": [{"addDocumentTab": {"tabProperties": {"title": "Transcript", "index": 1}}}]}).execute()
    tr = res["replies"][0]["addDocumentTab"]["tabProperties"]["tabId"]
    docs.documents().batchUpdate(documentId=doc_id, body={"requests": [{"insertText": {"location": {"tabId": tr, "index": 1}, "text": "{{TRANSCRIPT}}"}}]}).execute()
    return doc_id
