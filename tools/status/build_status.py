#!/usr/bin/env python3
"""Build the PATCHWORK progress page (진행현황.html) and status table (현황표.md)
from a single source of truth, status.json.

Usage: python3 build_status.py <path/to/운영/status.json>
Outputs are written next to status.json. No third-party dependencies.
"""
import json, sys, html
from datetime import date
from pathlib import Path

STATUS = {  # key: (label, css class, board column)
    "done": ("완료", "ok", 0),
    "review": ("검수·확인 중", "rev", 1),
    "active": ("진행 중", "act", 2),
    "paused": ("중단 → 재개 대기", "pause", 2),
    "queued": ("대기열", "q", 3),
    "waiting_user": ("사용자 차례", "user", 4),
    "blocked": ("막힘", "blk", 4),
}
COLS = ["완료", "검수·확인", "진행·재개", "대기열", "사용자·막힘"]
e = html.escape


def d(s):
    return date.fromisoformat(s)


BASE = ""


def url(u):
    """Absolute link: http(s) as is, otherwise relative to the project root (BASE)."""
    return u if u.startswith(("http://", "https://", "file://")) else BASE + u


def gantt(phases, milestones, today):
    t0, t1 = d("2026-11-15"), d("2027-07-05")
    span = (t1 - t0).days
    W, left, row = 900, 190, 30
    H = 40 + row * len(phases) + 52
    x = lambda dt: left + (W - left - 10) * ((d(dt) if isinstance(dt, str) else dt) - t0).days / span
    out = [f'<svg viewBox="0 0 {W} {H}" class="gantt" role="img" aria-label="타임라인">']
    # month grid
    m = date(2026, 12, 1)
    while m < t1:
        xm = x(m)
        out.append(f'<line x1="{xm:.1f}" y1="22" x2="{xm:.1f}" y2="{H-30}" class="grid"/>'
                   f'<text x="{xm+3:.1f}" y="16" class="mon">{m.year % 100:02d}.{m.month:02d}</text>')
        m = date(m.year + (m.month == 12), m.month % 12 + 1, 1)
    for i, p in enumerate(phases):
        y = 30 + i * row
        xs, xe = x(p["start"]), x(p["end"])
        w = max(xe - xs, 3)
        out.append(f'<text x="{left-8}" y="{y+15}" class="lab" text-anchor="end">{e(p["name"])}</text>')
        out.append(f'<rect x="{xs:.1f}" y="{y+3}" width="{w:.1f}" height="18" rx="4" class="bar"/>')
        if p.get("pct"):
            out.append(f'<rect x="{xs:.1f}" y="{y+3}" width="{w*p["pct"]/100:.1f}" height="18" rx="4" class="fill"/>'
                       f'<text x="{xe+4:.1f}" y="{y+16}" class="pct">{p["pct"]}%</text>')
    ym = 30 + len(phases) * row + 8
    last, lvl = -99, 0
    for ms in milestones:
        xm = x(ms["date"])
        lvl = (lvl + 1) % 2 if xm - last < 24 else 0
        last = xm
        cls = {"available": "msok", "next": "msnext"}.get(ms["status"], "msplan")
        out.append(f'<path d="M{xm:.1f},{ym} l6,7 l-6,7 l-6,-7z" class="{cls}"><title>{e(ms["id"]+" "+ms["title"])}</title></path>'
                   f'<text x="{xm:.1f}" y="{ym+26+lvl*11}" class="msl" text-anchor="middle">{e(ms["id"])}</text>')
    xt = x(today)
    out.append(f'<line x1="{xt:.1f}" y1="22" x2="{xt:.1f}" y2="{H-30}" class="today"/>'
               f'<text x="{xt+4:.1f}" y="30" class="todayl">오늘</text></svg>')
    return "".join(out)


def build(src: Path):
    global BASE
    s = json.loads(src.read_text(encoding="utf-8"))
    BASE = s.get("base_url", "")
    today = d(s["today"])
    cards = s["cards"]
    done = sum(c["status"] == "done" for c in cards)
    # milestones
    ms_html = []
    for ms in s["milestones"]:
        tag = {"available": ("지금 볼 수 있음", "ok"), "next": ("다음", "act")}.get(ms["status"], ("예정", "q"))
        links = " ".join(f'<a href="{e(url(u))}">{e(t)}</a>' for t, u in ms.get("links", []))
        need = f'<div class="need">필요: {e(ms["needs"])}</div>' if ms.get("needs") else ""
        ms_html.append(f'<div class="ms {tag[1]}"><div class="mh"><b>{e(ms["id"])}</b> <span class="pill {tag[1]}">{tag[0]}</span>'
                       f'<span class="date">{e(ms["date"])}</span></div><div>{e(ms["title"])}</div>{need}<div class="links">{links}</div></div>')
    # board
    cols = [[] for _ in COLS]
    for c in sorted(cards, key=lambda c: c.get("priority", 9)):
        lab, cls, col = STATUS[c["status"]]
        pr = f'<span class="pri">우선 {c["priority"]}</span>' if c.get("priority") else ""
        mdl = f'<span class="mdl">{e(c["model"])}</span>' if c.get("model") else ""
        nxt = f'<div class="nx">→ {e(c["next"])}</div>' if c.get("next") else ""
        vis = f'<div class="vis">보이는 것: {e(c["visible"])}</div>' if c.get("visible") else ""
        if c.get("link"):
            vis += f'<div class="links"><a href="{e(url(c["link"]))}">열기</a></div>'
        cols[col].append(f'<div class="card {cls}"><div><b>{e(c["id"])}</b> {pr}{mdl}</div><div class="ti">{e(c["title"])}</div>'
                         f'<div class="ro">{e(c["role"])} · {lab}</div>{nxt}{vis}</div>')
    board = "".join(f'<div class="col"><h3>{COLS[i]} <span>{len(cs)}</span></h3>{"".join(cs)}</div>' for i, cs in enumerate(cols))
    ua = "".join('<tr><td>' + e(a["what"]) + (f' <a href="{e(url(a["link"]))}">열기</a>' if a.get("link") else "")
                 + f'</td><td>{e(a["unblocks"])}</td><td class="due{" late" if d(a["due"]) < today else ""}">{e(a["due"][5:])}</td></tr>'
                 for a in s["user_actions"] if not a.get("done"))
    dst = {"prompt_ready": ("프롬프트 준비됨 → 사용자 실행", "user"), "running": ("ChatGPT 실행 중", "act"),
           "result_in": ("결과 도착 → HUB 반영", "rev"), "done": ("반영 완료", "ok")}
    dl = "".join(f'<div class="card {dst[g["status"]][1]}"><div><b>{e(g["id"])}</b> <span class="mdl">ChatGPT</span></div>'
                 f'<div class="ti">{e(g["title"])}</div><div class="ro">{dst[g["status"]][0]}</div>'
                 f'<div class="vis">대신하는 것: {e(g.get("replaces", ""))}</div><div class="links"><a href="{e(url(g["link"]))}">프롬프트 열기</a></div></div>'
                 for g in s.get("delegations", []))
    win = "".join(f'<div class="win"><b>{e(w["id"])}</b> <span class="date">{e(w["when"])}</span><ul>{"".join(f"<li>{e(i)}</li>" for i in w["items"])}</ul></div>'
                  for w in s["windows"])
    page = f"""<!DOCTYPE html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>PATCHWORK 진행 현황</title><style>
:root{{--bg:#f6f5f1;--fg:#1f2328;--mut:#6b7078;--line:#dcd9d0;--ok:#2f8f5b;--act:#2c6fbb;--rev:#8a5cc7;--user:#c9771a;--blk:#c0392b;--q:#8b9096}}
*{{box-sizing:border-box}}body{{margin:0;font:14px/1.5 -apple-system,"Apple SD Gothic Neo","Noto Sans KR",sans-serif;background:var(--bg);color:var(--fg)}}
main{{max-width:1100px;margin:0 auto;padding:20px 16px 60px}}h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:16px;margin:28px 0 10px;border-bottom:1px solid var(--line);padding-bottom:4px}}
.sub{{color:var(--mut)}}.kpi{{display:flex;gap:10px;flex-wrap:wrap;margin:14px 0}}.k{{background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px 14px;min-width:150px}}
.k b{{display:block;font-size:22px}}.gantt{{width:100%;background:#fff;border:1px solid var(--line);border-radius:10px}}
.grid{{stroke:#eee}}.mon,.pct,.msl,.todayl{{font-size:10px;fill:var(--mut)}}.lab{{font-size:11px;fill:var(--fg)}}.bar{{fill:#e7e4dc}}.fill{{fill:var(--act)}}
.today{{stroke:var(--blk);stroke-dasharray:3 3}}.msok{{fill:var(--ok)}}.msnext{{fill:var(--act)}}.msplan{{fill:#b9bcc2}}
.mss{{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}}.ms{{background:#fff;border:1px solid var(--line);border-left:4px solid var(--q);border-radius:8px;padding:10px}}
.ms.ok{{border-left-color:var(--ok)}}.ms.act{{border-left-color:var(--act)}}.mh{{display:flex;gap:6px;align-items:center}}.date{{margin-left:auto;color:var(--mut);font-size:12px}}
.pill{{font-size:11px;padding:1px 7px;border-radius:9px;color:#fff;background:var(--q)}}.pill.ok{{background:var(--ok)}}.pill.act{{background:var(--act)}}
.need{{color:var(--user);font-size:12px}}.links a{{display:inline-block;margin:4px 6px 0 0;font-size:12px}}
.board{{display:grid;grid-template-columns:repeat(5,1fr);gap:8px}}@media(max-width:820px){{.board{{grid-template-columns:1fr 1fr}}}}
.col h3{{font-size:13px;margin:0 0 6px}}.col h3 span{{color:var(--mut)}}.card{{background:#fff;border:1px solid var(--line);border-top:3px solid var(--q);border-radius:8px;padding:8px;margin-bottom:8px;font-size:12px}}
.card.ok{{border-top-color:var(--ok)}}.card.act{{border-top-color:var(--act)}}.card.pause{{border-top-color:var(--act);border-top-style:dashed}}.card.rev{{border-top-color:var(--rev)}}.card.user{{border-top-color:var(--user)}}.card.blk{{border-top-color:var(--blk)}}
.ti{{font-weight:600;margin:2px 0}}.ro,.vis{{color:var(--mut)}}.nx{{color:var(--act)}}.pri{{font-size:10px;background:#fde7c8;border-radius:6px;padding:0 5px;margin-left:4px}}.mdl{{font-size:10px;background:#e6eefc;border-radius:6px;padding:0 5px;margin-left:4px}}
table{{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:8px;font-size:13px}}td{{padding:6px 8px;border-top:1px solid var(--line)}}.due{{white-space:nowrap;color:var(--mut)}}.late{{color:var(--blk);font-weight:600}}
.wins{{display:grid;grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:10px}}.win{{background:#fff;border:1px solid var(--line);border-radius:8px;padding:10px}}.win ul{{margin:6px 0 0;padding-left:18px}}
footer{{margin-top:30px;color:var(--mut);font-size:12px}}</style></head><body><main>
<h1>PATCHWORK 진행 현황</h1><div class="sub">마지막 갱신 {e(s["updated"])} · {e(s["headline"])}</div>
<div class="kpi"><div class="k"><b>{done}/{len(cards)}</b>스프린트 1 카드 완료</div><div class="k"><b>{s["phases"][0]["pct"]}%</b>{e(s["phases"][0]["name"])}</div>
<div class="k"><b>{sum(1 for a in s["user_actions"] if not a.get("done"))}</b>사용자 할 일</div><div class="k"><b>{e(next((m["id"] for m in s["milestones"] if m["status"]=="next"),"-"))}</b>다음 체감 단계</div></div>
<h2>타임라인 (계획 초안 · 게이트 결과에 따라 조정)</h2>{gantt(s["phases"], s["milestones"], today)}
<h2>단계마다 눈으로 확인할 것</h2><div class="mss">{"".join(ms_html)}</div>
<h2>작업 카드</h2><div class="board">{board}</div>
<h2>사용자 할 일 (막고 있는 것부터)</h2><table>{ua}</table>
<h2>ChatGPT 위임 (사용자가 붙여 넣고 결과를 저장)</h2><div class="mss">{dl}</div>
<h2>사용량 창 계획 (한 창 = 사용량 한도 1회분)</h2><div class="wins">{win}</div>
<footer>원본: 운영/status.json → tools/status/build_status.py 로 생성. 재개 방법: 운영/재개_체크포인트.md</footer>
</main></body></html>"""
    (src.parent / "진행현황.html").write_text(page, encoding="utf-8")
    md = [f"# 현황표 (자동 생성, {s['updated']})", "", "| 카드 | 역할 | 제목 | 상태 | 우선 | 다음 |", "|---|---|---|---|---|---|"]
    for c in cards:
        md.append(f"| {c['id']} | {c['role']} | {c['title']} | {STATUS[c['status']][0]} | {c.get('priority','')} | {c.get('next','')} |")
    (src.parent / "현황표.md").write_text("\n".join(md) + "\n", encoding="utf-8")
    print("wrote 진행현황.html, 현황표.md")


if __name__ == "__main__":
    build(Path(sys.argv[1]))
