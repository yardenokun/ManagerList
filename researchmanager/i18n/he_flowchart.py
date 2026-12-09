"""Hebrew catalog part: Flowchart widget (process diagram: legend, node kinds, statuses, edge kinds, accessibility)."""

PART: dict[str, str] = {
    # ------------------------------------------------------------------ widget chrome
    "flowchart.name": "תרשים תהליך",
    "flowchart.empty": "אין שלבים להצגה בתרשים. הוסיפו שלבים לתהליך כדי לראות אותו כאן.",
    "flowchart.zoom_in": "הגדלת התרשים",
    "flowchart.zoom_out": "הקטנת התרשים",
    "flowchart.zoom_fit": "התאמת התרשים לחלון",
    "flowchart.zoom_level": "רמת ההגדלה הנוכחית",
    "flowchart.zoom_label": "{percent}%",
    "flowchart.legend_toggle": "הצגה או הסתרה של מקרא התרשים",
    "flowchart.legend_title": "מקרא",
    # ------------------------------------------------------------------ node kinds (legend, descriptions)
    "flowchart.node.stage": "שלב",
    "flowchart.node.optional": "שלב אופציונלי",
    "flowchart.node.start": "התחלה",
    "flowchart.node.end": "סיום",
    "flowchart.node.decision": "החלטה",
    "flowchart.optional": "אופציונלי",
    # ------------------------------------------------------------------ node statuses (shown on the node)
    "flowchart.status.pending": "טרם התחיל",
    "flowchart.status.active": "בביצוע",
    "flowchart.status.completed": "הושלם",
    "flowchart.status.skipped": "דולג",
    "flowchart.status.returned": "הוחזר לתיקון",
    "flowchart.status.blocked": "חסום",
    # ------------------------------------------------------------------ edge kinds (legend, descriptions)
    "flowchart.edge.advance": "מעבר",
    "flowchart.edge.skip": "דילוג על שלב",
    "flowchart.edge.branch": "הסתעפות",
    "flowchart.edge.rework": "החזרה לתיקון",
    "flowchart.edge.reopen": "פתיחה מחדש",
    # ------------------------------------------------------------------ textual alternative (screen readers)
    "flowchart.describe.node": "{kind}: {label}",
    "flowchart.describe.node_status": "{kind}: {label}, מצב: {status}",
    "flowchart.describe.edge": "{kind} מ-{src} אל {dst}",
    "flowchart.describe.edge_label": "{kind} ({label}) מ-{src} אל {dst}",
    "flowchart.accessible_selected": "{name}. נבחר: {node}",
    # ------------------------------------------------------------------ errors
    "error.flowchart_empty": "אין מה לייצא: התרשים ריק.",
    "error.flowchart_export_failed": "שמירת התרשים לקובץ נכשלה, ולא נשאר קובץ חלקי. הנתיב: {path}",
}
