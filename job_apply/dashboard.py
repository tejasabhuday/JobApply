"""End-to-end application tracker: a live, self-contained dashboard.

Two ways to read it:

``job-apply --dashboard``      writes ``output/dashboard/index.html`` (+ JSON)
``job-apply --serve-dashboard`` serves it on http://127.0.0.1:8765 and rebuilds
                               from SQLite on every request, so it is never stale

Design rules, in order of importance:

1. **Never imply a submission that did not happen.** A row is only shown as
   submitted when a confirmation was observed. ``requires_manual_submission`` is
   *not submitted*, ``submission_unverified`` is *clicked, unconfirmed*.
2. **Show the evidence, not a summary.** The résumé that was attached (with its
   SHA-256 and the achievements selected), the exact answers sent, the cover
   letter, the screenshot of the page at the moment the run stopped, and the
   full status timeline.
3. **No network, no CDN, no build step.** Inline CSS/vanilla JS, localhost only.
"""

from __future__ import annotations

import html
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlparse

from .db import Database
from .paths import APPLICATION_DIR, OUTPUT_DIR

__all__ = ["build_dashboard", "collect", "render_html", "serve"]

#: What the tracker tells the candidate each stored status actually means.
STATUS_MEANING: dict[str, tuple[str, str, str]] = {
    # status -> (label shown, css class, is this a submission?)
    "applied": ("Submitted — confirmed", "ok", "yes"),
    "submission_unverified": ("Clicked — not confirmed", "warn", "unverified"),
    "applied_unconfirmed": ("Clicked — not confirmed", "warn", "unverified"),
    "requires_candidate_input": ("Needs you — login / verification", "human", "no"),
    "requires_manual_submission": ("Not submitted — queued", "queued", "no"),
    "ready_to_apply": ("Not submitted — prepared", "queued", "no"),
    "resume_generated": ("Not submitted — resume built", "queued", "no"),
    "applying": ("In progress", "busy", "no"),
    "blocked": ("Blocked", "bad", "no"),
    "failed": ("Failed", "bad", "no"),
    "withdrawn": ("Withdrawn", "muted", "no"),
    "interview": ("Interview", "ok", "yes"),
    "rejected": ("Rejected", "muted", "yes"),
    "offer": ("Offer", "ok", "yes"),
}

_COLUMNS = (
    ("company", "job"),
    ("match_score", "match"),
    ("ats_after", "ats"),
    ("status", "state"),
    ("route", "how"),
    ("platform", "portal"),
    ("updated_at", "updated"),
)


@dataclass(slots=True)
class DashboardData:
    generated_at: str
    totals: dict[str, Any]
    applications: list[dict[str, Any]] = field(default_factory=list)
    pending: list[dict[str, Any]] = field(default_factory=list)


def _safe_json(text: Any, default: Any) -> Any:
    """Stored JSON is ours, but a truncated write must not take the dashboard down."""

    if not text:
        return default
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return default


def _meaning(status: str) -> tuple[str, str, str]:
    return STATUS_MEANING.get(status, (status.replace("_", " "), "muted", "no"))


def _route(app: dict[str, Any], events: list[dict[str, Any]]) -> str:
    """How this application was attempted, from the recorded evidence."""

    detail = " ".join(str(e.get("detail") or "") for e in events[-4:]).lower()
    mode = (app.get("mode") or "").lower()
    if "assisted apply" in detail:
        return "assisted prefill + your click"
    if "browser submission" in detail or "submission retry" in detail:
        return f"browser, {mode}"
    if mode == "review":
        return "review queue (no submit)"
    return mode or "—"


def _package_path(job_id: str) -> Path:
    return APPLICATION_DIR / str(job_id).replace(":", "_")


def _package(job_id: str) -> dict[str, Any]:
    path = _package_path(job_id) / "application.json"
    if not path.exists():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _screenshots(job_id: str) -> list[dict[str, str]]:
    directory = _package_path(job_id)
    if not directory.exists():
        return []
    out = []
    for name in ("result.png", "blocked.png", "unrecognised.png"):
        shot = directory / name
        if shot.exists():
            out.append(
                {
                    "name": name,
                    "url": f"/shot/{directory.name}/{name}",
                    "when": datetime.fromtimestamp(shot.stat().st_mtime, UTC).strftime("%Y-%m-%d %H:%M"),
                }
            )
    return out


def _resume_detail(conn: sqlite3.Connection, resume_version_id: str | None) -> dict[str, Any]:
    if not resume_version_id:
        return {}
    row = conn.execute("SELECT * FROM resume_versions WHERE id=?", (resume_version_id,)).fetchone()
    if row is None:
        return {}
    row = dict(row)
    pdf = Path(row.get("pdf_path") or "")
    audit: dict[str, Any] = _safe_json(row.get("audit_json"), {})
    return {
        "id": row["id"],
        "file": pdf.name,
        "exists": pdf.exists(),
        "pages": audit.get("pages"),
        "sha256": (row.get("pdf_sha256") or "")[:16],
        "role_family": row.get("role_family"),
        "ats_before": row.get("ats_before"),
        "ats_after": row.get("ats_after"),
        "iterations": audit.get("iterations"),
        "keywords_added": audit.get("keyword_additions") or [],
        "achievements": _safe_json(row.get("achievement_ids_json"), []),
        "validation_passed": (audit.get("validation") or {}).get("passed"),
        "validation_failures": (audit.get("validation") or {}).get("failures") or [],
        "download": f"/resume/{row['id']}",
        "tex": str(Path(row.get("tex_path") or "")),
    }


def collect(db: Database) -> DashboardData:
    rows = db.applications()
    submissions = {"yes": 0, "unverified": 0, "no": 0}
    per_platform: dict[str, int] = {}
    applications: list[dict[str, Any]] = []
    with db.conn() as conn:
        for row in sorted(rows, key=lambda r: r.get("updated_at") or "", reverse=True):
            label, css, submitted = _meaning(row["status"])
            events = [
                dict(e)
                for e in conn.execute(
                    "SELECT event, detail, created_at FROM application_events"
                    " WHERE application_id=? ORDER BY created_at",
                    (row["id"],),
                )
            ]
            package = _package(row["job_id"])
            per_platform[row["source"]] = per_platform.get(row["source"], 0) + 1
            submissions[submitted] += 1
            applications.append(
                {
                    "id": row["id"],
                    "job_id": row["job_id"],
                    "company": row["company"],
                    "title": row["title"],
                    "location": row["location"],
                    "platform": row["source"],
                    "mode": row.get("mode"),
                    "status": row["status"],
                    "status_label": label,
                    "status_css": css,
                    "submitted": submitted,
                    "route": _route(row, events),
                    "match_score": row.get("match_score"),
                    "ats_before": row.get("ats_before"),
                    "ats_after": row.get("ats_after"),
                    "apply_url": row["apply_url"],
                    "updated_at": (row.get("updated_at") or "")[:16].replace("T", " "),
                    "application_date": (row.get("application_date") or "")[:16].replace("T", " "),
                    "confirmation_ref": row.get("confirmation_ref"),
                    "confirmation_evidence": row.get("confirmation_evidence"),
                    "failure_reason": row.get("failure_reason"),
                    "blocking": package.get("blocking") or [],
                    "resume": _resume_detail(conn, row.get("resume_version_id")),
                    "data_sent": package.get("screening_answers") or _safe_json(row.get("screening_json"), {}),
                    "cover_letter": bool(package.get("cover_letter")),
                    "events": events,
                    "screenshots": _screenshots(row["job_id"]),
                }
            )
    totals = {
        "tracked": len(rows),
        "submitted_confirmed": submissions["yes"],
        "submitted_unverified": submissions["unverified"],
        "not_submitted": submissions["no"],
        "needs_you": sum(1 for a in applications if a["status"] == "requires_candidate_input"),
        "portals": per_platform,
    }
    return DashboardData(
        generated_at=datetime.now(UTC).strftime("%Y-%m-%d %H:%M:%S UTC"),
        totals=totals,
        applications=applications,
        pending=db.pending_actions(),
    )


_STYLE = """
:root{color-scheme:dark}
*{box-sizing:border-box}
body{margin:0;padding:1.25rem 1.5rem 3rem;font:14px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#0f1115;color:#e6e8eb}
h1{font-size:1.3rem;margin:0}
.sub{color:#9aa4b2;font-size:.8rem;margin:.15rem 0 1.1rem}
.kpis{display:flex;gap:.6rem;flex-wrap:wrap;margin-bottom:1.1rem}
.kpi{background:#171a21;border:1px solid #232733;border-radius:10px;padding:.55rem .85rem;min-width:7.5rem}
.kpi b{display:block;font-size:1.3rem;line-height:1.2}
.kpi span{color:#9aa4b2;font-size:.68rem;text-transform:uppercase;letter-spacing:.05em}
.kpi.ok b{color:#5fe08a}.kpi.warn b{color:#e5c05f}.kpi.bad b,.kpi.human b{color:#f07777}.kpi.queued b{color:#b79cf0}
.controls{display:flex;gap:.5rem;flex-wrap:wrap;align-items:center;margin-bottom:.9rem}
input[type=search]{background:#171a21;border:1px solid #232733;color:#e6e8eb;border-radius:8px;padding:.45rem .7rem;min-width:16rem;font-size:.85rem}
.chip{background:#171a21;border:1px solid #232733;border-radius:999px;padding:.3rem .7rem;font-size:.75rem;cursor:pointer;color:#b7c0cc;user-select:none}
.chip[aria-pressed=true]{border-color:#4b7bec;color:#eaf0ff;background:#1b2330}
table{width:100%;border-collapse:collapse;background:#171a21;border:1px solid #232733;border-radius:10px;overflow:hidden}
th,td{padding:.5rem .65rem;text-align:left;vertical-align:top;border-bottom:1px solid #232733;font-size:.83rem}
th{background:#1d2129;color:#b7c0cc;font-size:.7rem;text-transform:uppercase;letter-spacing:.05em;cursor:pointer;white-space:nowrap}
th.sorted-desc::after{content:" ▼"}.th.sorted-asc::after{content:" ▲"}
tr.row{cursor:pointer}tr.row:hover{background:#1b1f27}
tr.detail>td{background:#12151b;border-bottom:2px solid #232733}
.pill{display:inline-block;padding:.1rem .5rem;border-radius:999px;font-size:.7rem;font-weight:600;white-space:nowrap}
.ok{background:#12331f;color:#5fe08a}.warn{background:#332a12;color:#e5c05f}
.human,.bad{background:#331717;color:#f07777}.queued{background:#2a2333;color:#b79cf0}
.busy,.muted{background:#232733;color:#b7c0cc}
.muted{color:#9aa4b2}.num{font-variant-numeric:tabular-nums}
a{color:#7fb2ff;text-decoration:none}a:hover{text-decoration:underline}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(19rem,1fr));gap:.9rem}
.card{background:#171a21;border:1px solid #232733;border-radius:9px;padding:.7rem .8rem}
.card h4{margin:0 0 .45rem;font-size:.7rem;text-transform:uppercase;letter-spacing:.05em;color:#9aa4b2}
pre{white-space:pre-wrap;word-break:break-word;background:#0f1115;border:1px solid #232733;border-radius:7px;padding:.5rem;font-size:.72rem;color:#cfd6df;max-height:15rem;overflow:auto;margin:.25rem 0 0}
img.shot{max-width:100%;border:1px solid #232733;border-radius:7px;margin-top:.35rem}
ul.tl{list-style:none;margin:0;padding:0;font-size:.75rem}
ul.tl li{padding:.15rem 0;border-left:2px solid #232733;padding-left:.6rem;margin-left:.2rem}
.kv{display:flex;gap:.4rem;font-size:.76rem}.kv b{min-width:6.5rem;color:#9aa4b2;font-weight:600}
.badge{font-size:.68rem;padding:.05rem .4rem;border-radius:5px;background:#232733;color:#b7c0cc}
.note{margin-top:1rem;color:#9aa4b2;font-size:.75rem}
"""

_SCRIPT = """
(function(){
  const state={q:'',f:new Set(),sort:'updated_at',dir:-1};
  const rows=Array.from(document.querySelectorAll('tr.row'));
  const byId=new Map(rows.map(r=>[r.dataset.id,r]));
  const search=document.getElementById('q');
  function apply(){
    const q=state.q.toLowerCase();
    rows.forEach(r=>{
      const hit=!q||r.dataset.search.includes(q);
      const fac=!state.f.size||state.f.has(r.dataset.group);
      r.style.display=(hit&&fac)?'':'none';
      if(r.style.display==='none'){const d=byId.get(r.dataset.id+'_d');if(d)d.style.display='none';}
    });
    const list=rows.slice().sort((a,b)=>{
      const k=state.sort;
      const av=parseFloat(a.dataset[k]),bv=parseFloat(b.dataset[k]);
      const an=isNaN(av)?String(a.dataset[k]||''):av, bn=isNaN(bv)?String(b.dataset[k]||''):bv;
      return (an>bn?1:an<bn?-1:0)*state.dir;
    });
    const body=document.getElementById('tb');
    list.forEach(r=>{body.appendChild(r);const d=byId.get(r.dataset.id+'_d');if(d&&d.style.display!=='none')body.appendChild(d);});
  }
  search&&search.addEventListener('input',e=>{state.q=e.target.value;apply();});
  document.querySelectorAll('.chip').forEach(c=>c.addEventListener('click',()=>{
    const g=c.dataset.group;
    if(g==='all'){state.f.clear();document.querySelectorAll('.chip').forEach(x=>x.setAttribute('aria-pressed',x===c?'true':'false'));apply();return;}
    const on=state.f.has(g);on?state.f.delete(g):state.f.add(g);
    document.querySelector('.chip[data-group=all]').setAttribute('aria-pressed',state.f.size?'false':'true');
    c.setAttribute('aria-pressed',on?'false':'true');apply();
  }));
  document.querySelectorAll('th[data-sort]').forEach(th=>th.addEventListener('click',()=>{
    const k=th.dataset.sort;
    if(state.sort===k)state.dir*=-1;else{state.sort=k;state.dir=-1;}
    document.querySelectorAll('th').forEach(x=>x.className='');
    th.className='sorted-'+(state.dir<0?'desc':'asc');apply();
  }));
  rows.forEach(r=>r.addEventListener('click',()=>{
    const d=byId.get(r.dataset.id+'_d');if(d)d.style.display=d.style.display==='none'?'':'none';
  }));
  apply();
})();
"""


def _num(value: Any) -> str:
    try:
        return "—" if value is None else f"{float(value):.1f}"
    except (TypeError, ValueError):  # a text value in a numeric column is not fatal
        return "—"


def _detail_cells(app: dict[str, Any]) -> str:
    resume = app.get("resume") or {}
    sent = app.get("data_sent") or {}
    timeline = "".join(
        f'<li><span class="muted">{html.escape((e.get("created_at") or "")[:19])}</span> '
        f'<b>{html.escape(str(e.get("event")))}</b>'
        f'{(" — " + html.escape(str(e.get("detail")))) if e.get("detail") else ""}</li>'
        for e in app["events"]
    )
    shots = "".join(
        f'<div class="kv"><b>{html.escape(s["name"].replace(".png", ""))}</b>'
        f'<span class="muted">{html.escape(s["when"])}</span></div>'
        f'<img class="shot" loading="lazy" src="{html.escape(s["url"])}" alt="{html.escape(s["name"])}">'
        for s in app["screenshots"]
    ) or '<div class="muted">no screenshot captured</div>'
    resume_block = (
        '<div class="muted">no resume recorded</div>'
        if not resume
        else "".join(
            (
                f'<div class="kv"><b>file</b><a href="{html.escape(resume["download"])}" target="_blank" '
                f'rel="noopener">{html.escape(resume["file"])}</a>'
                f'{" <span class=badge>missing on disk</span>" if not resume["exists"] else ""}</div>',
                f'<div class="kv"><b>sha256</b><span class="num">{html.escape(resume["sha256"])}…</span></div>',
                f'<div class="kv"><b>pages</b>{html.escape(str(resume.get("pages") or "—"))}'
                f' · <b>ATS</b> {_num(resume.get("ats_before"))} → <b>{_num(resume.get("ats_after"))}</b>'
                f' · <b>tuned</b> {html.escape(str(resume.get("iterations") or 1))} pass(es)</div>',
                f'<div class="kv"><b>variant</b>{html.escape(str(resume.get("role_family") or "—"))}</div>',
                '<div class="kv"><b>evidence ids</b></div><pre>'
                + html.escape("\n".join(resume.get("achievements") or []) or "none")
                + "</pre>",
                (
                    '<div class="kv"><b>keywords added</b><span class="muted">only where your CV already '
                    "supports them</span></div><pre>"
                    + html.escape(", ".join(resume.get("keywords_added") or []) or "none")
                    + "</pre>"
                ),
                '<div class="kv"><b>validation</b>'
                + (
                    '<span class="pill ok">passed</span>'
                    if resume.get("validation_passed")
                    else '<span class="pill bad">'
                    + html.escape("; ".join(resume.get("validation_failures") or ["not run"]))
                    + "</span>"
                )
                + "</div>",
            )
        )
    )
    return f"""<td colspan="7"><div class="grid">
  <div class="card"><h4>Resume attached</h4>{resume_block}</div>
  <div class="card"><h4>Data submitted to the form</h4>
    <div class="kv"><b>fields sent</b>{len(sent)}</div>
    <pre>{html.escape(json.dumps(sent, indent=1, sort_keys=True) or "{{}}")}</pre>
    <div class="kv"><b>cover letter</b>{"generated from evidenced achievements" if app["cover_letter"] else "not attached"}</div>
  </div>
  <div class="card"><h4>Submission trail</h4>
    <div class="kv"><b>route</b>{html.escape(app["route"])}</div>
    <div class="kv"><b>state</b>{html.escape(app["status_label"])}</div>
    <div class="kv"><b>job url</b><a href="{html.escape(app["apply_url"])}" target="_blank" rel="noopener">{html.escape(app["apply_url"][:70])}</a></div>
    {"<div class='kv'><b>confirmation</b>" + html.escape(str(app["confirmation_ref"] or app["confirmation_evidence"] or "—")) + "</div>" if app["submitted"] != "no" else ""}
    {"<div class='kv'><b>why not</b>" + html.escape(str(app["failure_reason"] or "; ".join(app["blocking"]) or "—")) + "</div>" if app["submitted"] == "no" else ""}
    <ul class="tl">{timeline or '<li class="muted">no events</li>'}</ul>
  </div>
  <div class="card"><h4>Page at the moment the run stopped</h4>{shots}</div>
</div></td>"""


def render_html(data: DashboardData, *, refresh_seconds: int = 0) -> str:
    totals = data.totals
    kpi_specs = (
        ("tracked", "tracked", ""),
        ("submitted_confirmed", "submitted", "ok"),
        ("submitted_unverified", "unverified", "warn"),
        ("not_submitted", "not submitted", "queued"),
        ("needs_you", "need you", "human"),
    )
    kpis = "".join(
        f'<div class="kpi {cls}"><b>{totals.get(key, 0)}</b><span>{label}</span></div>'
        for key, label, cls in kpi_specs
    )
    portals = " ".join(
        f'<span class="badge">{html.escape(name)} {count}</span>'
        for name, count in sorted(totals.get("portals", {}).items(), key=lambda kv: -kv[1])
    )
    groups = sorted({a["status"] for a in data.applications})
    chips = '<span class="chip" data-group="all" aria-pressed="true">all</span>' + "".join(
        f'<span class="chip" data-group="{html.escape(g)}" aria-pressed="false">{html.escape(_meaning(g)[0])}</span>'
        for g in groups
    )
    head = "".join(
        f'<th data-sort="{key}" class="{"sorted-desc" if key == "updated_at" else ""}">{html.escape(title)}</th>'
        for key, title in _COLUMNS
    )
    body: list[str] = []
    for app in data.applications:
        search = " ".join(
            str(app.get(k) or "")
            for k in ("company", "title", "location", "platform", "status_label", "route")
        ).lower()
        body.append(
            f'<tr class="row" data-id="{html.escape(app["id"])}" data-group="{html.escape(app["status"])}" '
            f'data-search="{html.escape(search)}" '
            f'data-match_score="{app["match_score"] or 0}" data-ats_after="{app["ats_after"] or 0}" '
            f'data-updated_at="{html.escape(app["updated_at"])}">'
            f'<td><b>{html.escape(app["company"])}</b><br><span class="muted">{html.escape(app["title"])}'
            f' · {html.escape(app["location"])}</span></td>'
            f'<td class="num">{_num(app["match_score"])}</td>'
            f'<td class="num">{_num(app["ats_after"])}<br><span class="muted">was {_num(app["ats_before"])}</span></td>'
            f'<td><span class="pill {app["status_css"]}">{html.escape(app["status_label"])}</span></td>'
            f'<td>{html.escape(app["route"])}</td>'
            f'<td>{html.escape(app["platform"])}</td>'
            f'<td class="muted num">{html.escape(app["updated_at"])}</td></tr>'
            f'<tr class="detail" id="{html.escape(app["id"])}_d" data-id="{html.escape(app["id"])}_d" '
            f'style="display:none">{_detail_cells(app)}</tr>'
        )
    refresh = f'<meta http-equiv="refresh" content="{refresh_seconds}">' if refresh_seconds else ""
    banner = (
        '<div class="sub"><b>Only rows marked “Submitted — confirmed” reached an employer.</b> '
        '“Clicked — not confirmed” means the submit control was pressed but no confirmation was '
        'observed; “Not submitted — queued” and “Needs you” never left this machine.</div>'
    )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">{refresh}
<title>job-apply — application tracker</title><style>{_STYLE}</style></head><body>
<h1>job-apply — application tracker</h1>
<div class="sub">generated {html.escape(data.generated_at)} · local SQLite, no network calls</div>
<div class="kpis">{kpis}</div>
<div class="sub">{portals}</div>
{banner}
<div class="controls"><input id="q" type="search" placeholder="filter by company, role, city, portal…" aria-label="filter">
{chips}<span class="muted">click a row for resume, data sent, trail and screenshot · click a header to sort</span></div>
<table><thead><tr>{head}</tr></thead><tbody id="tb">{''.join(body) or '<tr><td colspan="7" class="muted">nothing tracked yet</td></tr>'}</tbody></table>
<div class="note">Scores are internal estimates from this skill's published weights, never an employer's ATS result.
Résumé content is limited to achievements you approved and cleared for external use.</div>
<script>{_SCRIPT}</script></body></html>"""


def build_dashboard(db: Database, *, out_dir: Path | None = None, refresh_seconds: int = 0) -> tuple[Path, Path]:
    """Write a static snapshot: ``(html_path, json_path)``."""

    directory = Path(out_dir or (OUTPUT_DIR / "dashboard"))
    directory.mkdir(parents=True, exist_ok=True)
    data = collect(db)
    html_path = directory / "index.html"
    json_path = directory / "dashboard.json"
    html_path.write_text(render_html(data, refresh_seconds=refresh_seconds), encoding="utf-8")
    json_path.write_text(
        json.dumps(
            {"generated_at": data.generated_at, "totals": data.totals, "applications": data.applications},
            indent=2,
            sort_keys=True,
            default=str,
        ),
        encoding="utf-8",
    )
    return html_path, json_path


def _within_output(path: str) -> Path | None:
    """Resolve a request path, refusing anything outside ``output/``."""

    raw = unquote(path).lstrip("/")
    if ".." in Path(raw).parts:  # refuse traversal before touching the filesystem
        return None
    root = OUTPUT_DIR.resolve()
    candidate = (root / raw).resolve()
    if root != candidate and root not in candidate.parents:
        return None
    return candidate if candidate.is_file() else None


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args: Any) -> None:  # quiet
        return

    def _send(self, status: int, body: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("content-type", content_type)
        self.send_header("content-length", str(len(body)))
        self.send_header("cache-control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        db: Database = self.server.db  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        parts = [p for p in parsed.path.split("/") if p]
        if parsed.path in ("/", "/index.html"):
            try:
                refresh = int(getattr(self.server, "refresh", 0) or 0)
            except (TypeError, ValueError):
                refresh = 0
            self._send(200, render_html(collect(db), refresh_seconds=refresh).encode(), "text/html; charset=utf-8")
            return
        if parsed.path == "/api/data":
            data = collect(db)
            payload = json.dumps(
                {"generated_at": data.generated_at, "totals": data.totals, "applications": data.applications},
                indent=2,
                sort_keys=True,
                default=str,
            )
            self._send(200, payload.encode(), "application/json")
            return
        if len(parts) == 2 and parts[0] == "resume":
            with db.conn() as conn:
                row = conn.execute("SELECT pdf_path FROM resume_versions WHERE id=?", (parts[1],)).fetchone()
            path = _within_output(str((row or [""])[0]).split("output/")[-1]) if row else None
            if path is None:
                self._send(404, b"resume not found", "text/plain")
                return
            self._send(200, path.read_bytes(), "application/pdf")
            return
        if len(parts) == 3 and parts[0] == "shot":
            path = _within_output(f"applications/{parts[1]}/{parts[2]}")
            if path is None:
                self._send(404, b"screenshot not found", "text/plain")
                return
            self._send(200, path.read_bytes(), "image/png")
            return
        self._send(404, b"not found", "text/plain")


def serve(db: Database | None = None, *, host: str = "127.0.0.1", port: int = 8765, refresh: int = 0) -> None:
    """Serve the live tracker on localhost only, rebuilt on every request."""

    httpd: ThreadingHTTPServer = ThreadingHTTPServer((host, port), _Handler)
    httpd.db = db or Database()  # type: ignore[attr-defined]
    httpd.refresh = refresh  # type: ignore[attr-defined]
    print(f"dashboard: http://{host}:{port}/  (ctrl-c to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
