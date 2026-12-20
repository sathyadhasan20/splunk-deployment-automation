"""Run reports. build() gathers one plain data structure; render_html() and render_pdf() lay it out.

Both layouts carry the same sections, in this order: result and key facts, result by
server and step, what needs attention, sign-offs, time per step, server facts, detail
per server, and the commands that were run.
"""
from __future__ import annotations

import io
import time
from html import escape

from . import __version__
from .models import ROLE_LABELS, Project
from .steps import PHASES, STEPS

DONE = ("ok", "changed", "skipped")
STATUS_TEXT = {"ok": "ok", "changed": "changed", "skipped": "no change", "warn": "warning", "fail": "failed",
               "blocked": "blocked", "running": "not finished", "": "not run"}
FACT_CHECKS = [("os", "Operating system"), ("cpus", "CPUs"), ("ram", "Memory"), ("disk", "Free disk"), ("fs", "File system")]
MAX_COMMANDS = 80   # per server in the PDF; the HTML page and the debug bundle have all of them


def stamp(t: float | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "-"


def span(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "-"
    seconds = int(round(seconds))
    return f"{seconds}s" if seconds < 60 else f"{seconds // 60}m {seconds % 60:02d}s"


def build(run: dict, project: Project | None, events: list[dict], signoffs: dict, connection: dict) -> dict:
    """Everything a report shows.

    signoffs and connection are the project's sign-offs and newest connection-phase results,
    passed only when the run belongs to the project's current setup revision.
    """
    steps = [s for s in STEPS if s in PHASES[run["phase"]]]
    hosts = {h.id: h for h in project.hosts} if project else {}
    by = {(r["host_id"], r["step"]): r for r in run["results"]}

    timing: dict[str, dict] = {}
    commands: dict[str, list[dict]] = {h: [] for h in run["hosts"]}
    for e in events:
        if e["type"] == "step_started":
            timing[e["step"]] = {"t0": e["ts"]}
        elif e["type"] == "step_finished":
            timing.setdefault(e["step"], {})["t1"] = e["ts"]
        elif e["type"] == "cmd" and e.get("host") in commands:
            commands[e["host"]].append({"step": e.get("step", ""), "command": e["command"], "exit": None, "duration": None})
        elif e["type"] == "out" and commands.get(e.get("host")):
            commands[e["host"]][-1].update(exit=e["exit"], duration=e["duration"])

    servers, attention = [], []
    for host_id in run["hosts"]:
        h = hosts.get(host_id)
        label = h.label if h else host_id
        if not project or not h:
            login = ""
        else:
            login = f"{project.creds_for(h).ssh_user} ({'own' if h.creds else 'shared'} login)"
        cells = []
        for s in steps:
            r = by.get((host_id, s.id))
            status = r["status"] if r else ""
            cells.append({
                "id": s.id, "number": s.number, "title": s.title, "status": status,
                "summary": r["summary"] if r else "Not run", "parts": (r["detail"].get("parts") or []) if r else [],
                "checks": (r["detail"].get("checks") or []) if r else [],
            })
            if status in ("fail", "blocked", "warn"):
                attention.append({"server": label, "step": f"{s.number}. {s.title}", "status": status, "summary": r["summary"]})
        servers.append({
            "id": host_id, "label": label, "address": h.address if h else "",
            "roles": ", ".join(ROLE_LABELS[r] for r in h.roles) if h else "", "login": login,
            "steps": cells, "commands": commands.get(host_id, []),
        })
    order = {"fail": 0, "blocked": 1, "warn": 2}
    attention.sort(key=lambda a: order[a["status"]])

    step_rows = []
    for s in steps:
        statuses = [by[(h, s.id)]["status"] for h in run["hosts"] if (h, s.id) in by]
        t = timing.get(s.id, {})
        step_rows.append({
            "number": s.number, "title": s.title,
            "seconds": (t["t1"] - t["t0"]) if "t0" in t and "t1" in t else None,
            "done": sum(x in DONE for x in statuses), "changed": statuses.count("changed"), "warn": statuses.count("warn"),
            "fail": statuses.count("fail"), "blocked": statuses.count("blocked"), "total": len(run["hosts"]),
        })

    # Server facts come from the prerequisite checks: this run's own, or the connection phase before it.
    facts = []
    for sv in servers:
        source = by.get((sv["id"], "prereq")) or connection.get((sv["id"], "prereq"))
        found = {c["id"]: c for c in (source or {}).get("detail", {}).get("checks", [])}
        if found:
            facts.append({"server": sv["label"], "values": [str(found[k]["value"]) if k in found else "-" for k, _ in FACT_CHECKS]})

    step_title = {s.id: f"{s.number}. {s.title}" for s in STEPS}
    signed = [
        {"server": hosts[h].label if h in hosts else h, "step": step_title.get(step, step), "reason": row["reason"], "when": stamp(row["ts"])}
        for (h, step), row in sorted(signoffs.items(), key=lambda kv: kv[1]["ts"])
    ]

    all_status = [r["status"] for r in run["results"]]
    failed_servers = len({r["host_id"] for r in run["results"] if r["status"] in ("fail", "blocked")})
    n, warns = len(run["hosts"]), all_status.count("warn")
    what = "The connection phase checks access and prerequisites and copies the package. It installs nothing." \
        if run["phase"] == "connection" else "The deployment phase installs Splunk, starts it, enables boot-start, configures each role and validates the result."
    if run["dry_run"]:
        headline = f"Dry run over {n} servers: the commands were listed and nothing was changed."
    elif run["status"] == "passed":
        headline = f"All {n} servers completed every step."
    elif run["status"] == "warning":
        headline = f"All {n} servers completed. {warns} result{'s' if warns != 1 else ''} carr{'y' if warns != 1 else 'ies'} a warning to review."
    elif run["status"] == "failed":
        headline = f"{failed_servers} of {n} servers failed or were blocked. The other servers continued."
    else:
        headline = f"The run ended as '{run['status']}' before every step finished."

    phase = "Connection" if run["phase"] == "connection" else "Deployment"
    return {
        "title": f"{phase} report", "phase": phase, "what": what, "headline": headline,
        "status": run["status"], "dry_run": bool(run["dry_run"]), "run_id": run["id"],
        "project": project.name if project else run["project_id"],
        "started": stamp(run["started"]), "finished": stamp(run["finished"]),
        "duration": span(run["finished"] - run["started"]) if run["finished"] else "-",
        "generated": stamp(time.time()), "version": __version__,
        "facts_head": [label for _, label in FACT_CHECKS],
        "key_facts": [
            ("Customer", project.customer if project else ""), ("Environment", project.environment if project else ""),
            ("Splunk version", project.splunk_version if project else ""), ("Install path", project.splunk_home if project else ""),
            ("Splunk runs as", project.splunk_user if project else ""), ("Servers", str(n)),
            ("Run", run["id"] + (" (dry run)" if run["dry_run"] else "")), ("Setup revision", str(run.get("revision", ""))),
            ("Started", stamp(run["started"])), ("Finished", stamp(run["finished"])),
        ],
        "totals": [
            ("Servers", n, ""), ("Results completed", sum(x in DONE for x in all_status), "ok"),
            ("Changes made", all_status.count("changed"), "ok"), ("Warnings", warns, "warn" if warns else ""),
            ("Failed or blocked", all_status.count("fail") + all_status.count("blocked"),
             "fail" if all_status.count("fail") + all_status.count("blocked") else ""),
        ],
        "steps": step_rows, "servers": servers, "attention": attention, "signoffs": signed, "facts": facts,
    }


# ---- HTML -----------------------------------------------------------------
CSS = """
:root{--ink:#15202a;--muted:#566573;--line:#d3dae1;--bg:#f3f5f7;--accent:#0b6b73;
--ok:#1b7548;--oks:#e3f3ea;--warn:#9a5a00;--warns:#fbefd9;--fail:#b02e28;--fails:#fbe5e3}
*{box-sizing:border-box}
body{font:14px/1.5 "Segoe UI",system-ui,Arial,sans-serif;color:var(--ink);background:var(--bg);margin:0}
.page{max-width:1040px;margin:0 auto;padding:24px 20px 60px}
header{background:var(--accent);color:#fff;border-radius:12px;padding:22px 26px;display:flex;gap:18px;align-items:flex-end;flex-wrap:wrap}
header small{display:block;font:600 11px/1 Consolas,monospace;letter-spacing:.12em;text-transform:uppercase;opacity:.8;margin-bottom:8px}
header h1{font-size:28px;line-height:1.15;margin:0}
header p{margin:6px 0 0;opacity:.92}
header .grow{flex:1;min-width:260px}
.result{background:#fff;color:var(--ink);border-radius:10px;padding:10px 16px;text-align:center;min-width:150px}
.result b{display:block;font-size:20px;text-transform:capitalize}
.btn{display:inline-block;border:1px solid var(--line);border-radius:7px;padding:8px 13px;font-weight:600;color:var(--ink);text-decoration:none;background:#fff}
.bar{display:flex;gap:10px;justify-content:flex-end;margin:14px 0 0}
section{background:#fff;border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin-top:16px}
h2{font-size:17px;margin:0 0 12px}
h3{font-size:15px;margin:0 0 2px}
.lead{font-size:16px;margin:0 0 4px}
.muted{color:var(--muted)} .small{font-size:12.5px}
.facts{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px 22px;margin:0}
.facts dt{font-size:12px;color:var(--muted)} .facts dd{margin:0;font-weight:600;overflow-wrap:anywhere}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:16px}
.tile{border:1px solid var(--line);border-radius:10px;padding:10px 14px;border-left-width:4px}
.tile b{display:block;font-size:26px;line-height:1.2;font-variant-numeric:tabular-nums}
.tile.ok{border-left-color:var(--ok)} .tile.warn{border-left-color:var(--warn)} .tile.fail{border-left-color:var(--fail)}
.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%}
th,td{border-bottom:1px solid var(--line);padding:7px 9px;text-align:left;vertical-align:top}
th{font:600 11.5px/1.3 Consolas,monospace;letter-spacing:.03em;text-transform:uppercase;color:var(--muted);background:var(--bg)}
tr:last-child td{border-bottom:0}
td.c,th.c{text-align:center} td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.tag{display:inline-block;font:600 11.5px/1 Consolas,monospace;padding:4px 7px;border-radius:4px;white-space:nowrap;color:var(--muted);background:var(--bg)}
.tag.ok,.tag.changed,.tag.pass,.tag.passed{color:var(--ok);background:var(--oks)}
.tag.warn,.tag.warning{color:var(--warn);background:var(--warns)}
.tag.fail,.tag.failed,.tag.blocked,.tag.cancelled,.tag.interrupted{color:var(--fail);background:var(--fails)}
.meter{height:8px;border-radius:99px;background:var(--bg);min-width:120px;overflow:hidden}
.meter i{display:block;height:100%;border-radius:99px;background:var(--accent)}
.server{border-top:1px solid var(--line);padding-top:16px;margin-top:16px}
.server:first-of-type{border-top:0;padding-top:0;margin-top:0}
details{margin-top:8px} summary{cursor:pointer;color:var(--accent);font-weight:600}
pre{font:12px/1.5 Consolas,"Courier New",monospace;background:#0f151b;color:#d5dde5;border-radius:8px;padding:10px 12px;overflow-x:auto;white-space:pre-wrap;word-break:break-word;margin:8px 0 0}
footer{color:var(--muted);font-size:12.5px;margin-top:18px}
@media print{body{background:#fff}.page{padding:0;max-width:none}.bar{display:none}section{break-inside:avoid-page;border-color:#bbb}
  .server{break-inside:avoid-page}details{display:none}header{print-color-adjust:exact;-webkit-print-color-adjust:exact}}
"""


def _tag(status: str, text: str | None = None) -> str:
    return f'<span class="tag {escape(status)}">{escape(text if text is not None else STATUS_TEXT.get(status, status))}</span>'


def render_html(d: dict) -> str:
    e = escape
    facts = "".join(f"<div><dt>{e(k)}</dt><dd>{e(v) or '-'}</dd></div>" for k, v in d["key_facts"])
    tiles = "".join(f'<div class="tile {cls}"><b>{n}</b>{e(label)}</div>' for label, n, cls in d["totals"])
    head = "".join(f'<th class="c">{s["number"]}. {e(s["title"])}</th>' for s in d["steps"])
    matrix = "".join(
        f'<tr><td><b>{e(sv["label"])}</b><div class="muted small">{e(sv["address"])} · {e(sv["roles"])}</div></td>'
        + "".join(f'<td class="c">{_tag(c["status"])}</td>' for c in sv["steps"]) + "</tr>"
        for sv in d["servers"]
    )
    longest = max([s["seconds"] or 0 for s in d["steps"]] + [1])
    step_rows = "".join(
        f'<tr><td><b>{s["number"]}. {e(s["title"])}</b></td><td class="n">{span(s["seconds"])}</td>'
        f'<td><div class="meter"><i style="width:{round(100 * (s["seconds"] or 0) / longest)}%"></i></div></td>'
        f'<td class="n">{s["done"]} of {s["total"]}</td><td class="n">{s["changed"]}</td><td class="n">{s["warn"]}</td>'
        f'<td class="n">{s["fail"] + s["blocked"]}</td></tr>'
        for s in d["steps"]
    )
    parts = [f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(d['title'])} - {e(d['project'])}</title><style>{CSS}</style></head><body><div class="page">
<header><div class="grow"><small>Splunk Deployer · {e(d['phase'])} phase</small><h1>{e(d['title'])}</h1>
<p>{e(d['project'])} · run {e(d['run_id'])}{' · dry run' if d['dry_run'] else ''}</p></div>
<div class="result"><span class="muted small">Overall result</span><b>{e(d['status'])}</b><span class="small">{e(d['duration'])}</span></div></header>
<div class="bar"><a class="btn" href="/api/runs/{e(d['run_id'])}/report.pdf">Download PDF</a><a class="btn" href="/api/runs/{e(d['run_id'])}/bundle">Debug bundle</a></div>
<section><p class="lead"><b>{e(d['headline'])}</b></p><p class="muted">{e(d['what'])}</p>
<dl class="facts">{facts}</dl><div class="tiles">{tiles}</div></section>
<section><h2>Result by server and step</h2><div class="scroll"><table><tr><th>Server</th>{head}</tr>{matrix}</table></div></section>"""]
    if d["attention"]:
        rows = "".join(f'<tr><td><b>{e(a["server"])}</b></td><td>{e(a["step"])}</td><td>{_tag(a["status"])}</td><td>{e(a["summary"])}</td></tr>' for a in d["attention"])
        parts.append(f'<section><h2>Needs attention</h2><div class="scroll"><table><tr><th>Server</th><th>Step</th><th>Result</th><th>What happened</th></tr>{rows}</table></div></section>')
    if d["signoffs"]:
        rows = "".join(f'<tr><td><b>{e(s["server"])}</b></td><td>{e(s["step"])}</td><td>{e(s["reason"])}</td><td>{e(s["when"])}</td></tr>' for s in d["signoffs"])
        parts.append(f'<section><h2>Warnings signed off</h2><p class="muted">Warnings from the connection phase that an engineer accepted, with the reason given.</p>'
                     f'<div class="scroll"><table><tr><th>Server</th><th>Step</th><th>Reason</th><th>When</th></tr>{rows}</table></div></section>')
    parts.append(f'<section><h2>Time per step</h2><div class="scroll"><table><tr><th>Step</th><th class="n">Time</th><th></th><th class="n">Completed</th>'
                 f'<th class="n">Changed</th><th class="n">Warnings</th><th class="n">Failed or blocked</th></tr>{step_rows}</table></div></section>')
    if d["facts"]:
        rows = "".join(f'<tr><td><b>{e(f["server"])}</b></td>' + "".join(f"<td>{e(v)}</td>" for v in f["values"]) + "</tr>" for f in d["facts"])
        parts.append('<section><h2>Server facts</h2><p class="muted">Measured on each server by the prerequisite check.</p><div class="scroll"><table><tr><th>Server</th>'
                     + "".join(f"<th>{e(x)}</th>" for x in d["facts_head"]) + f"</tr>{rows}</table></div></section>")
    detail = []
    for sv in d["servers"]:
        rows = ""
        for c in sv["steps"]:
            what = "<br>".join(f'<b>{e(p["stage"])}:</b> {e(p["summary"])}' for p in c["parts"]) if len(c["parts"]) > 1 else e(c["summary"])
            if c["checks"]:
                order = {"fail": 0, "warn": 1, "pass": 2, "info": 3}
                checks = "".join(
                    f'<tr><td>{e(k["label"])}</td><td>{e(str(k["value"]))}</td><td class="muted">{e(k["rule"])}</td><td>{_tag(k["status"], k["status"])}</td></tr>'
                    for k in sorted(c["checks"], key=lambda k: order.get(k["status"], 4))
                )
                what += (f'<details><summary>{len(c["checks"])} checks</summary><table><tr><th>Check</th><th>Measured</th><th>Rule</th>'
                         f"<th>Result</th></tr>{checks}</table></details>")
            rows += f'<tr><td style="width:190px"><b>{c["number"]}. {e(c["title"])}</b></td><td style="width:100px">{_tag(c["status"])}</td><td>{what}</td></tr>'
        cmds = ""
        if sv["commands"]:
            lines = "\n".join(
                f'{c["step"]:<9} $ {c["command"]}' + (f'   [exit {c["exit"]}, {c["duration"]}s]' if c["exit"] is not None else "")
                for c in sv["commands"]
            )
            cmds = f'<details><summary>{len(sv["commands"])} commands run on this server</summary><pre>{e(lines)}</pre></details>'
        detail.append(f'<div class="server"><h3>{e(sv["label"])}</h3><p class="muted small">{e(sv["address"])} · {e(sv["roles"])}'
                      f'{" · login: " + e(sv["login"]) if sv["login"] else ""}</p><div class="scroll"><table>{rows}</table></div>{cmds}</div>')
    parts.append(f'<section><h2>Detail per server</h2>{"".join(detail)}</section>')
    parts.append(f'<footer>Generated {e(d["generated"])} by Splunk Deployer {e(d["version"])}. Secrets are masked. '
                 'Full command output is in the debug bundle for this run.</footer></div></body></html>')
    return "".join(parts)


# ---- PDF ------------------------------------------------------------------
def render_pdf(d: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.pdfgen import canvas
    from reportlab.platypus import CondPageBreak, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    ink, muted, line, bg = colors.HexColor("#15202a"), colors.HexColor("#566573"), colors.HexColor("#d3dae1"), colors.HexColor("#f3f5f7")
    accent = colors.HexColor("#0b6b73")
    tone = {
        "ok": ("#1b7548", "#e3f3ea"), "changed": ("#1b7548", "#e3f3ea"), "pass": ("#1b7548", "#e3f3ea"), "passed": ("#1b7548", "#e3f3ea"),
        "warn": ("#9a5a00", "#fbefd9"), "warning": ("#9a5a00", "#fbefd9"),
        "fail": ("#b02e28", "#fbe5e3"), "failed": ("#b02e28", "#fbe5e3"), "blocked": ("#b02e28", "#fbe5e3"),
        "cancelled": ("#b02e28", "#fbe5e3"), "interrupted": ("#b02e28", "#fbe5e3"),
    }
    width = A4[0] - 36 * mm

    def clean(text) -> str:
        """Text the built-in PDF fonts can draw, escaped for a Paragraph."""
        return escape(str(text).encode("cp1252", "replace").decode("cp1252"), quote=False)

    base = ParagraphStyle("base", fontName="Helvetica", fontSize=9, leading=12.5, textColor=ink)
    small = ParagraphStyle("small", parent=base, fontSize=8, leading=10.5, textColor=muted)
    head = ParagraphStyle("head", parent=base, fontName="Helvetica-Bold", fontSize=7.5, leading=10, textColor=muted)
    h2 = ParagraphStyle("h2", parent=base, fontName="Helvetica-Bold", fontSize=13, leading=16, spaceBefore=14, spaceAfter=6)
    h3 = ParagraphStyle("h3", parent=base, fontName="Helvetica-Bold", fontSize=10.5, leading=13, spaceBefore=10, spaceAfter=1)
    lead = ParagraphStyle("lead", parent=base, fontName="Helvetica-Bold", fontSize=11, leading=14.5)
    mono = ParagraphStyle("mono", parent=base, fontName="Courier", fontSize=6.8, leading=8.6, textColor=ink)

    def p(text, style=base) -> Paragraph:
        return Paragraph(clean(text), style)

    def status(s: str, text: str | None = None) -> Paragraph:
        fg, _ = tone.get(s, ("#566573", "#f3f5f7"))
        return Paragraph(f'<font color="{fg}"><b>{clean(text if text is not None else STATUS_TEXT.get(s, s))}</b></font>', base)

    def table(rows, widths, header=True, extra=()) -> Table:
        t = Table(rows, colWidths=widths, repeatRows=1 if header else 0)
        style = [("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, -2), 0.5, line),
                 ("LEFTPADDING", (0, 0), (-1, -1), 5), ("RIGHTPADDING", (0, 0), (-1, -1), 5),
                 ("TOPPADDING", (0, 0), (-1, -1), 4), ("BOTTOMPADDING", (0, 0), (-1, -1), 4)]
        if header:
            style.append(("BACKGROUND", (0, 0), (-1, 0), bg))
        t.setStyle(TableStyle(style + list(extra)))
        return t

    story = []

    def heading(text: str) -> None:
        # A section heading never sits alone at the foot of a page.
        story.append(CondPageBreak(45 * mm))
        story.append(p(text, h2))

    # Title band with the overall result.
    fg, soft = tone.get(d["status"], ("#566573", "#f3f5f7"))
    title = Table(
        [[[Paragraph(f'<font color="#cfe6e8" size="7.5"><b>SPLUNK DEPLOYER · {clean(d["phase"]).upper()} PHASE</b></font>', base),
           Paragraph(f'<font color="#ffffff" size="20"><b>{clean(d["title"])}</b></font>', ParagraphStyle("t", parent=base, leading=26)),
           Paragraph(f'<font color="#ffffff">{clean(d["project"])} · run {clean(d["run_id"])}{" · dry run" if d["dry_run"] else ""}</font>', base)],
          [Paragraph('<font size="7.5" color="#566573">OVERALL RESULT</font>', base),
           Paragraph(f'<font size="15" color="{fg}"><b>{clean(d["status"]).capitalize()}</b></font>', ParagraphStyle("r", parent=base, leading=20)),
           Paragraph(f'<font size="8" color="#566573">{clean(d["duration"])}</font>', base)]]],
        colWidths=[width - 42 * mm, 42 * mm],
    )
    title.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (0, 0), accent), ("BACKGROUND", (1, 0), (1, 0), colors.HexColor(soft)),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
        ("TOPPADDING", (0, 0), (-1, -1), 12), ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
    ]))
    story += [title, Spacer(1, 10), p(d["headline"], lead), p(d["what"], small), Spacer(1, 8)]

    facts = d["key_facts"]
    rows = []
    for i in range(0, len(facts), 2):
        pair = facts[i:i + 2] + [("", "")] * (2 - len(facts[i:i + 2]))
        rows.append([p(pair[0][0], small), p(pair[0][1] or "-"), p(pair[1][0], small), p(pair[1][1] or "-" if pair[1][0] else "")])
    story.append(table(rows, [28 * mm, width / 2 - 28 * mm, 28 * mm, width / 2 - 28 * mm], header=False))
    story.append(Spacer(1, 8))
    tiles = Table(
        [[[Paragraph(f'<font size="16"><b>{n}</b></font>', ParagraphStyle("n", parent=base, leading=20)), p(label, small)] for label, n, _ in d["totals"]]],
        colWidths=[width / len(d["totals"])] * len(d["totals"]),
    )
    tile_style = [("BOX", (i, 0), (i, 0), 0.5, line) for i in range(len(d["totals"]))]
    tile_style += [("LINEBEFORE", (i, 0), (i, 0), 2.5, colors.HexColor(tone[cls][0])) for i, (_, _, cls) in enumerate(d["totals"]) if cls]
    tiles.setStyle(TableStyle(tile_style + [("LEFTPADDING", (0, 0), (-1, -1), 8), ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    story.append(tiles)

    # Result by server and step, with each cell tinted by its result.
    heading("Result by server and step")
    n_steps = len(d["steps"])
    first = 50 * mm
    rows = [[p("SERVER", head)] + [p(f'{s["number"]}. {s["title"]}'.upper(), head) for s in d["steps"]]]
    tint = []
    for r, sv in enumerate(d["servers"], 1):
        rows.append([[p(sv["label"], ParagraphStyle("b", parent=base, fontName="Helvetica-Bold")), p(sv["roles"], small)]]
                    + [status(c["status"]) for c in sv["steps"]])
        tint += [("BACKGROUND", (i, r), (i, r), colors.HexColor(tone[c["status"]][1])) for i, c in enumerate(sv["steps"], 1) if c["status"] in tone]
    story.append(table(rows, [first] + [(width - first) / n_steps] * n_steps, extra=tint))

    if d["attention"]:
        heading("Needs attention")
        rows = [[p("SERVER", head), p("STEP", head), p("RESULT", head), p("WHAT HAPPENED", head)]]
        rows += [[p(a["server"]), p(a["step"]), status(a["status"]), p(a["summary"])] for a in d["attention"]]
        story.append(table(rows, [26 * mm, 36 * mm, 20 * mm, width - 82 * mm]))
    if d["signoffs"]:
        heading("Warnings signed off")
        story.append(p("Warnings from the connection phase that an engineer accepted, with the reason given.", small))
        rows = [[p("SERVER", head), p("STEP", head), p("REASON", head), p("WHEN", head)]]
        rows += [[p(s["server"]), p(s["step"]), p(s["reason"]), p(s["when"])] for s in d["signoffs"]]
        story.append(table(rows, [26 * mm, 40 * mm, width - 100 * mm, 34 * mm]))

    heading("Time per step")
    rows = [[p("STEP", head), p("TIME", head), p("COMPLETED", head), p("CHANGED", head), p("WARNINGS", head), p("FAILED OR BLOCKED", head)]]
    rows += [[p(f'{s["number"]}. {s["title"]}'), p(span(s["seconds"])), p(f'{s["done"]} of {s["total"]}'), p(s["changed"]), p(s["warn"]),
              p(s["fail"] + s["blocked"])] for s in d["steps"]]
    story.append(table(rows, [width - 120 * mm, 22 * mm, 26 * mm, 22 * mm, 22 * mm, 28 * mm]))

    if d["facts"]:
        heading("Server facts")
        story.append(p("Measured on each server by the prerequisite check.", small))
        rows = [[p("SERVER", head)] + [p(x.upper(), head) for x in d["facts_head"]]]
        rows += [[p(f["server"])] + [p(v) for v in f["values"]] for f in d["facts"]]
        story.append(table(rows, [24 * mm, width - 112 * mm, 16 * mm, 22 * mm, 24 * mm, 26 * mm]))

    heading("Detail per server")
    for sv in d["servers"]:
        block = [p(sv["label"], h3), p(" · ".join(x for x in (sv["address"], sv["roles"], f'login: {sv["login"]}' if sv["login"] else "") if x), small), Spacer(1, 3)]
        rows = []
        for c in sv["steps"]:
            what = [p(f'{x["stage"]}: {x["summary"]}') for x in c["parts"]] if len(c["parts"]) > 1 else [p(c["summary"])]
            rows.append([p(f'{c["number"]}. {c["title"]}'), status(c["status"]), what])
        block.append(table(rows, [40 * mm, 22 * mm, width - 62 * mm], header=False))
        story.append(KeepTogether(block))
        for c in sv["steps"]:
            notable = [k for k in c["checks"] if k["status"] in ("fail", "warn")]
            if c["checks"]:
                passed = sum(k["status"] == "pass" for k in c["checks"])
                story.append(p(f'{len(c["checks"])} checks on {sv["label"]}: {passed} passed'
                               + (f', {len(notable)} shown below' if notable else '. The full list is in the HTML report.'), small))
            if notable:
                rows = [[p("CHECK", head), p("MEASURED", head), p("RULE", head), p("RESULT", head)]]
                rows += [[p(k["label"]), p(k["value"]), p(k["rule"]), status(k["status"], k["status"])] for k in notable]
                story.append(table(rows, [44 * mm, width - 124 * mm, 60 * mm, 20 * mm]))

    if any(sv["commands"] for sv in d["servers"]):
        heading("Commands run")
        story.append(p("Every command sent to each server, in order, with secrets masked. Output is in the debug bundle.", small))
        for sv in d["servers"]:
            if not sv["commands"]:
                continue
            story.append(p(f'{sv["label"]} ({len(sv["commands"])} commands)', h3))
            for c in sv["commands"][:MAX_COMMANDS]:
                tail = f'  [exit {c["exit"]}]' if c["exit"] is not None else ""
                text = c["command"] if len(c["command"]) <= 400 else c["command"][:400] + " ..."
                story.append(Paragraph(f'<font color="#566573">{clean(c["step"])}</font> $ {clean(text)}<font color="#566573">{clean(tail)}</font>', mono))
            if len(sv["commands"]) > MAX_COMMANDS:
                story.append(p(f'{len(sv["commands"]) - MAX_COMMANDS} more commands are in the HTML report and the debug bundle.', small))

    class Numbered(canvas.Canvas):
        """Draws the page header and 'Page x of y' once the page count is known."""

        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self.pages = []

        def showPage(self):
            self.pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for state in self.pages:
                self.__dict__.update(state)
                self.setFont("Helvetica", 7.5)
                self.setFillColor(muted)
                self.drawString(18 * mm, A4[1] - 11 * mm, clean(f'Splunk Deployer · {d["title"]} · {d["project"]}'))
                self.drawRightString(A4[0] - 18 * mm, A4[1] - 11 * mm, clean(f'Run {d["run_id"]}'))
                self.drawString(18 * mm, 10 * mm, clean(f'Generated {d["generated"]} · version {d["version"]} · secrets are masked'))
                self.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Page {self._pageNumber} of {len(self.pages)}")
                self.setStrokeColor(line)
                self.line(18 * mm, A4[1] - 13 * mm, A4[0] - 18 * mm, A4[1] - 13 * mm)
                super().showPage()
            super().save()

    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=18 * mm, bottomMargin=16 * mm,
                            title=f'{d["title"]} - {d["project"]}', author="Splunk Deployer", subject=f'Run {d["run_id"]}')
    doc.build(story, canvasmaker=Numbered)
    return out.getvalue()
