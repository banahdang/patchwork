"""Build 분석_리허설.html (one self-contained page, Korean) and 제출보고.md from the two JSON files. All numbers are SYNTHETIC."""
from __future__ import annotations

import html
import json
from pathlib import Path

GRADE_CLASS = {"A": "gA", "B": "gB", "C": "gC", "D": "gD", None: "gN"}
KIND_KO = {"human": "사람", "auto": "자동", "mixed": "혼합", None: ""}
LIMIT_KO = {"G_h": "사람", "G_a": "외관", "G_g": "기하"}


def esc(x):
    return html.escape(str(x))


def f(x, nd=3):
    return "—" if x is None or (isinstance(x, float) and x != x) else (f"{x:.{nd}f}" if isinstance(x, float) else str(x))


def pct(x, nd=0):
    return "—" if x is None else f"{100 * x:.{nd}f}%"


def load(out: Path):
    reh = json.loads((out / "data" / "analysis_rehearsal.json").read_text(encoding="utf-8"))
    rp = out / "data" / "recovery.json"
    rec = json.loads(rp.read_text(encoding="utf-8")) if rp.exists() else None
    return reh, rec


# ------------------------------------------------------------------ change requests (CR) - single source for HTML and markdown
def cr_list(reh, rec):
    bad = (rec or {}).get("bad", {})
    lit = bad.get("literal_early_stop_rule", {})
    sens = reh.get("sensitivity", {})
    return [
        ("CR-A01", "정의 빠짐", "3.4 조기 종료, 4.2, 6.1", "실제 길이 < 60초를 조기 종료로 정하는데, 4 fps 영상의 마지막 표시 시각은 59.75초라서 정상 60초 영상도 모두 조기 종료가 된다(15·30·60 조건 각각도 같음)."
         + (f" 문자 그대로 적용하면 리허설에서 확증 세션의 {pct(lit.get('early_share'))}가 조기 종료였다." if lit else ""),
         "길이 조건 T의 판정을 \"마지막 후보 프레임 t_k(14.5·29.5·59.5초)가 있는가\"로 바꾸거나 허용오차 0.5초를 둔다(코드: `early_stop.tolerance_s`)."),
        ("CR-A02", "정의 빠짐", "6.6, 8.2, 8.3", "평가자 유효 응답이 1명 이하인 항목은 \"판정 불가, 재생성 후 재평가\"인데, 재평가도 실패할 때 P_B와 게이트의 분모·분자에 어떻게 넣는지 없다. 실행 실패와 조기 종료로 빠진 항목도 같다.",
         "분모는 계획된 세션 수(P_B 24 또는 16, 게이트 8)로 고정하고 판정 불가·미측정은 \"B 미만\"으로 센다(보수적, 코드 기본값). 대안(분모에서 뺌)은 민감도로만 보고."),
        ("CR-A03", "모순", "7.1 사람 등급", "A는 형태 왜곡을 보지 않고 B는 본다. Q1≥4, Q2≥4, 형태 왜곡 다수결이면 A인데, Q2≤3이면 C가 된다(등급이 Q2에 대해 단조가 아님).",
         "A 조건에 \"d_shape_distortion이 다수결이 아님\"을 추가한다."),
        ("CR-A04", "모순 + 순서", "0, 3.6, 4.1, 9.4, 3.3 / 컨텍스트팩 3절", "컨텍스트팩은 피드포워드 5종(π3 포함), 프로토콜은 4종이다. 5종이면 확증 A가 120항목이고 평가자 1인 최대 시간이 281분으로 HD-14(240분)를 넘는다. 3.6의 감축 규칙(M1·M2 64항목)은 \"t>1.5분\"일 때만 적혀 있다. Holm 가족 F1은 6쌍으로 고정, 검정력 표도 6쌍 기준이다(5종이면 10쌍, α=0.005).",
         "모델 수 k의 함수로 사전 등록한다: 확증 A는 24k항목이 240분을 넘으면 자동으로 M1·M2(16k)로 줄이고(코드 구현, 리허설 k=5에서 발동), F1 크기는 C(k,2), 검정력 표는 k=5에서 다시 계산한다."),
        ("CR-A05", "순서 미정", "7.2, 9.1 H6, 8.2", "H6 결과(|ρ|<0.2면 G_a 또는 G_g를 등급에서 뺌)가 등급 → P_B → 모델 선택에 영향을 주는데, H6 표본은 선택 뒤에 평가하는 항목(게이트·지도)을 포함한다. 어느 상관(Q1만 / Q1·Q2 중 하나라도)·점추정인지 CI인지, C2C는 어느 항목에 대한 것인지도 없다.",
         "선택 직전에 파일럿 독립 + 확증 A 항목으로 H6를 계산해 7.2 규칙을 적용하고 동결한다(코드 구현). 판정은 Q1과의 Spearman 점추정 |ρ|, C2C는 실외 항목만."),
        ("CR-A06", "정의 빠짐", "8.2-3", "\"1·2위 차이가 3세션 미만이면 동률\"은 후보가 3개 이상일 때 동률 후보군이 불명확하다(2위만? 1위와 3 미만 차이인 모두?). p0_gate_sim은 후자인데 비추이적이다. n이 24보다 작을 때(조기 종료·M1·M2 축소)는 n=16에서 2뿐 정의돼 있다.",
         "후보군 = 1위와 차이 3(=24의 12.5%) 미만인 모델 전부, 임계는 round(3n/24)로 명시(코드 구현)."),
        ("CR-A07", "정의 빠짐", "8.2-4", "타이브레이크 (a) 11장면 평균 등급은 실수라 거의 항상 값이 갈려서 (b)~(e)가 죽은 조항이 된다. 평균의 정의(세션 평균인가 장면 평균인가, 사람 등급과 자동 등급 혼합), 허용오차, 마지막까지 동률일 때의 규칙이 없다."
         + (f" 리허설 반복에서 동률이 된 비율 {pct(rec['main']['selection']['p_tie'])}, 결정 기준 분포 {rec['main']['selection']['by']}." if rec else ""),
         "(a)에 허용오차(0.10 등급점)를 두고, 끝까지 동률이면 고정 시드 추첨으로 정한다고 적는다."),
        ("CR-A08", "모순(기하 등급)", "5.5-5, 5.5-7, 7.1, 7.2, 9.5", "G_g는 \"판정 불가면 D가 아니라 결측\"이라 min에서 빠진다. (i) 방법이 지면 후보 2,000점을 못 만들면(점 부족) 그 방법은 G_g를 피한다: 나쁜 출력이 오히려 유리하다. (ii) 정렬 실패는 어려운 세션에 몰려, 장면 전체가 SfM에 실패하면 그 칸은 G_g 없이 등급이 매겨진다.",
         "정렬은 성공했는데 방법이 점 부족이면 D(코드 옵션 `method_specific_missing_is_d`), 세션 정렬 실패는 결측으로 두되 칸마다 결측 사유와 개수를 표시하고 SA4와 함께 낸다."),
        ("CR-A09", "모순(프로토콜 ↔ 하네스)", "5.5-4c ↔ recon/eval/README 3절", "스케일이 관측 불가이면 프로토콜은 1.45 m 가정으로 스케일을 고정해 G_g를 매긴다. 하네스는 같은 경우를 `judgeable=\"relative_only\"`(상대 비교만, 강조 제외)로 표시한다. 등급에 쓰는지 불명.",
         "프로토콜에 처리를 적는다. 권고: 등급에는 쓰되 칸에 `*`(스케일 가정)를 표시하고 SA4를 병행(코드 옵션 `relative_only_graded`)."),
        ("CR-A10", "정의 빠짐", "9.5, 9.3", "실행 실패의 LPIPS를 1.0으로 대입하는데, 실제 LPIPS 분포(약 0.36±0.07)에서는 지렛대가 너무 커서 실패 1건이 15장소 검정을 지배한다. PSNR·SSIM(SA2·SA3)의 대입값은 정해져 있지 않다."
         + (f" 리허설: H7(B1)의 원 p={f(_t(reh,'H7').get('p_raw'))}, 실패를 1.0으로 대입하면(rc4 규칙) p={f(_t(sens.get('SA_impute_const',{}),'H7').get('p_raw'))}." if reh else ""),
         "1차 분석의 대입값을 \"관측된 정상 실행의 최악값\"으로 바꾸거나(코드 옵션), 실패는 E2와 별도의 실패율 비교로 다루고 LPIPS 검정에서는 짝 제외 + 보고한다. PSNR·SSIM은 같은 방식(최악 관측값)."),
        ("CR-A11", "모순(이름 충돌)", "8.3", "\"(G2) E1 충족\"의 G2(속도 조건)와 \"G2 8세션\"(2단계)이 같은 이름이다. 속도는 선택 자료 24세션의 중앙값(≤60초)인데, 1G 8세션의 처리 시간은 어디에도 쓰이지 않는다. \"60초 이내\"가 중앙값인지 세션마다인지도 04 문서 문구와 다르다.",
         "속도 조건을 GS, 1단계 G1, 2단계 G2로 이름을 나눈다. GS는 선택 모델의 1G 8세션 SPD-1도 함께 보고하고 중앙값 ≤ 60초로 못박는다."),
        ("CR-A12", "정의 빠짐", "8.3, 3.4", "1G 8세션 중 30초 조건이 조기 종료로 없거나 실행이 실패하면 \"7개 이상\" 규칙의 분모가 불명이다. 새 장소를 추가로 찍을 수 있는지도 없다.",
         "분모 8 고정, 결측은 B 미만(코드 기본값). 조기 종료로 결측이 생기면 같은 날 같은 장소 재촬영 1회를 허용하되 장소를 바꾸지 않는다."),
        ("CR-A13", "정의 빠짐", "6.4-3, 6.5", "재교정 뒤 α를 어떤 항목으로 다시 재는지(새 8항목만? 24+8?), \"Q1·Q2 α < 0.667\"이 둘 중 하나인지 둘 다인지 없다. Q1과 Q2의 판정이 다를 때(예: Q1 신뢰, Q2 잠정) 전체 판정도 없다.",
         "재교정은 Q1·Q2 중 하나라도 미만이면 발동, α는 파일럿 24 + 재교정 8의 합계 32항목으로 다시 계산, 전체 판정은 둘 중 낮은 쪽(코드 구현)."),
        ("CR-A14", "정의 빠짐", "3.6, 6.2, 7.1", "실행 상태가 OK가 아닌 항목은 평가자에게 보여줄 영상이 없다. 이 항목은 평가 목록에서 빼고 D(자동)로 센다고 어디에도 적혀 있지 않다. 목록의 항목 수와 시간도 이만큼 줄어든다.",
         "3.6에 \"실패 실행은 항목에서 제외, G_h = D\"를 적고 항목 수 상한은 계획 기준(실패 0)으로 계산한다."),
        ("CR-A15", "정의 빠짐", "부록 A, recon/eval/results.py", "결과 JSON에 gate_block은 정의돼 있지만 하네스가 쓰지 않는다. 우선순위 블록(P1·P2·P3·1G·G2·1N·파일럿), dt_m1_min, dlum, light_note, crowd_note, sfm_ref_fps, 후보 프레임 결손율(SA5), sfm_ref.reproj_px도 없다. results.csv에는 place_id·actual_duration_s·early_stop 열도 없다. 합성 데모의 place_id는 null이다.",
         "부록 A에 `block`(파일럿 포함)을 추가하고 하네스(T-003)에 같은 필드를 쓰게 요청한다. 지금 분석 코드는 `block`이 없으면 \"P?\"로 읽고 확증 세트에 넣지 않는다."),
        ("CR-A16", "정의 빠짐", "7.1, 9.1 H5, 5.5", "어느 장면이 실외·G_g 대상인지 목록이 없다(\"실내 S9–S12\"만 있음). H5의 \"어려운 실외\"는 S5·S7·S8인데 S6은 핵심도 어려운 실외도 아니다. H5의 \"장소 평균 LPIPS\"가 어느 방식·길이의 평균인지도 없다.",
         "부록에 장면표(실내/실외, G_g 대상, H5 군)를 둔다. 리허설은 S1–S8 실외, S6은 H5에서 제외, 30초·세 방식 평균으로 했다."),
        ("CR-A17", "정의 빠짐", "9.1 H7", "B1은 30·60초로 실행하는데 H7이 어느 길이인지 없다. H7의 비교 상대인 \"선택 모델\"은 선택에 쓴 같은 자료라 승자의 저주가 있다(13장 15 인정).", "H7은 30초(주), 60초는 보조로 못박는다."),
        ("CR-A18", "모순", "9.3 H1 표", "검정 통계량은 장소 평균 차이의 평균인데 효과 추정은 Hodges–Lehmann이고 CI는 \"부호 뒤집기 역산\"이다. 서로 다른 통계량이라 CI가 p와 어긋날 수 있다.",
         "CI는 평균 통계량을 역산(코드), 점추정은 평균과 HL을 둘 다 적는다."),
        ("CR-A19", "정의 빠짐", "9.1 H6, 9.4 F6", "H6는 \"ρ ≤ −0.4 기대\" 단측인데 검정 가설(H0)과 p 정의가 없다. 7.2의 |ρ|<0.2 규칙(점추정)과 F6의 Holm 검정이 서로 다른 판정 틀이다.",
         "H0: ρ ≥ 0, p = 군집 부트스트랩에서 ρ ≥ 0인 비율(코드). 기대값 −0.4와 7.2는 해석 기준으로만 쓴다."),
        ("CR-A20", "정의 빠짐", "7.4", "\"90번째 백분위수\"의 계산법이 없고(코드는 선형 보간), 등급마다 항목 수 조건(≥8)이 따로라서 A는 v0, B·C는 보정값이 섞이면 단조가 깨진다. 위반 시 어느 쪽을 고치는지 없다. 파일럿 G_h ≥ A 항목은 8개를 넘기 어렵다(리허설 파일럿 30항목).",
         "백분위수는 numpy 기본(선형)으로 못박고, 위반 시 위쪽 등급을 올려 맞춘다(코드)."),
        ("CR-A21", "범위", "9.3 추정 모형, 9.6", "혼합 모형(lme4 / clmm)과 SA1·SA6·SA7·SA8·SA10·SA12·SA17은 입력(TTPO, 두 번째 지역, SfM fps 등)이 하네스에 없거나 R이 필요해 이 코드에 넣지 못했다. SA5는 필드가 없다.", "R 분석 단계를 별도 카드로 두고, 이 코드가 낸 장소 평균 표를 입력으로 준다."),
    ]


def _t(reh_or_tests, hyp):
    tests = reh_or_tests.get("tests", {}).get("tests") if "tests" in reh_or_tests and isinstance(reh_or_tests["tests"], dict) else reh_or_tests.get("tests")
    for t in tests or []:
        if t.get("hypothesis") == hyp:
            return t
    return {}


# ------------------------------------------------------------------ HTML
CSS = """
:root{--ink:#1d2330;--mut:#5b6475;--line:#d9dde5;--bg:#f6f7f9;--gA:#1b7f4b;--gB:#1f5fae;--gC:#b8660b;--gD:#b3261e;--gN:#8a8f99}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.55 -apple-system,"Apple SD Gothic Neo","Noto Sans KR","Malgun Gothic",sans-serif}
.wrap{max-width:1160px;margin:0 auto;padding:18px 20px 60px}
.banner{background:#7a1010;color:#fff;border-radius:10px;padding:16px 20px;margin:0 0 18px;font-weight:700;font-size:22px;letter-spacing:.2px}
.banner small{display:block;font-weight:400;font-size:14px;opacity:.92;margin-top:4px}
h1{font-size:24px;margin:6px 0 4px}h2{font-size:18px;margin:30px 0 10px;border-bottom:2px solid var(--ink);padding-bottom:4px}h3{font-size:15px;margin:18px 0 6px}
p.sub{color:var(--mut);margin:0 0 6px}.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}
.card{background:#fff;border:1px solid var(--line);border-radius:10px;padding:10px 14px}.card b{display:block;font-size:12px;color:var(--mut);font-weight:600}.card span{font-size:18px;font-weight:700}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid var(--line);font-size:13px}th,td{border:1px solid var(--line);padding:5px 8px;text-align:left;vertical-align:top}th{background:#eef0f4;font-weight:600}
td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}.map td{text-align:center;padding:4px;min-width:96px}.map td.rowh{text-align:left;font-weight:600;min-width:150px}
.cell{border-radius:6px;padding:4px 2px;color:#fff;line-height:1.25}.cell .L{font-size:20px;font-weight:800}.cell .m{font-size:11px;opacity:.95}
.gA{background:var(--gA)}.gB{background:var(--gB)}.gC{background:var(--gC)}.gD{background:var(--gD)}.gN{background:var(--gN)}
.pass{color:var(--gA);font-weight:700}.fail{color:var(--gD);font-weight:700}.hold{color:var(--gC);font-weight:700}
.note{font-size:12.5px;color:var(--mut)}.tag{display:inline-block;border:1px solid var(--line);border-radius:999px;padding:0 8px;font-size:12px;background:#fff}
.two{display:grid;grid-template-columns:1fr 1fr;gap:16px}@media(max-width:900px){.two{grid-template-columns:1fr}}
.good{background:#e6f4ec}.bad{background:#fbe9e7}.mid{background:#fff4e0}.sig{font-weight:700}
.watermark{position:fixed;right:10px;bottom:6px;color:#7a1010;opacity:.55;font-weight:800;font-size:13px;pointer-events:none}
"""


def cell_html(c):
    if not c or c.get("grade") is None:
        return '<div class="cell gN"><div class="L">–</div><div class="m">미측정</div></div>'
    g = c["grade"]
    dist = " ".join(f"{k}{v}" for k, v in (c.get("dist") or {}).items())
    lim = "/".join(LIMIT_KO.get(x, x) for x in (c.get("limiter") or "").split("/") if x)
    prov = " 잠정" if c.get("provisional") else ""
    return (f'<div class="cell {GRADE_CLASS[g]}" title="분포 {esc(dist)}"><div class="L">{g}</div>'
            f'<div class="m">{KIND_KO.get(c.get("kind"), "")} n={c["n"]}{prov}</div><div class="m">{esc(dist)}{(" · 제한 " + esc(lim)) if lim else ""}</div></div>')


def map_table(m, title):
    rows = []
    for i in range(1, 12):
        sc = f"S{i}"
        tds = "".join(f"<td>{cell_html(m.get(f'{sc}|{mo}'))}</td>" for mo in ("M1", "M2", "M3"))
        rows.append(f'<tr><td class="rowh">{sc}{" 실내" if i >= 9 else " 실외"}</td>{tds}</tr>')
    return (f'<h3>{esc(title)}</h3><table class="map"><tr><th>장면</th><th>M1 의도적 스캔</th><th>M2 탐험 중</th><th>M3 걷기</th></tr>' + "".join(rows) + "</table>")


def tests_table(tests):
    rows = []
    for t in tests:
        ci = t.get("ci") or [None, None]
        sig = t.get("p_holm") is not None and t["p_holm"] == t["p_holm"] and t["p_holm"] < 0.05
        rows.append(f'<tr class="{"sig" if sig else ""}"><td>{esc(t["name"])}</td><td>{t["family"]}({t.get("family_size", "")})</td><td class="n">{t["n_places"]}</td>'
                    f'<td class="n">{f(t.get("est"), 4)}</td><td class="n">{f(ci[0], 4)} … {f(ci[1], 4)}</td><td class="n">{f(t["p_raw"], 4)}</td><td class="n">{f(t.get("p_holm"), 4)}</td>'
                    f'<td>{"<b>유의</b>" if sig else ""}{esc(t.get("note") or "")}</td></tr>')
    return ('<table><tr><th>검정</th><th>가족(수)</th><th class="n">장소</th><th class="n">추정(HL 또는 평균 차)</th><th class="n">95% CI(부호 뒤집기 역산)</th><th class="n">p(원)</th><th class="n">p(Holm)</th><th>비고</th></tr>'
            + "".join(rows) + "</table>")


def build(out: Path):
    reh, rec = load(out)
    sel = reh["selection"]
    gate = reh["gate"]
    names = {"FF-MA": "MapAnything", "FF-DA3": "Depth Anything 3", "FF-VG": "VGGT", "FF-PI3": "π3", "FF-AS": "AnySplat"}
    parts = [f'<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>P0 분석 리허설 (가상 데이터)</title><style>{CSS}</style></head><body><div class="wrap">']
    parts.append('<div class="banner">가상 데이터 · 실제 P0 결과가 아님<small>T-011b 분석 리허설. 모든 수치는 난수로 만든 합성 자료이며, 코드가 프로토콜 계산을 끝까지 수행하는지와 참값을 되찾는지를 보기 위한 것이다. 이 숫자로 모델·장면·게이트에 대한 결론을 내리지 않는다.</small></div>')
    parts.append("<h1>P0 평가 분석 리허설</h1>")
    parts.append(f'<p class="sub">p0_eval v1.0-rc4 · 단일 지역 계획(57세션, 피드포워드 {len(reh["ff_methods"])}종) · 난수 씨앗 {reh["seed"]} · 코드 research/analysis/</p>')
    # ---- summary cards
    ca = reh["confirm_a_scope"]
    cards = [("선택된 모델(가상)", f'{names.get(reh["selected"], reh["selected"])} · {sel["by"]}'), ("게이트", f'<span class="{gate["result"].split("_")[0]}">{esc(gate["result"])}</span> · 1G {gate["n_b_1g"]}/{gate["n_1g"]}'),
             ("확증 A 범위", {"full": "전 방식", "m1m2": "M1·M2만(시간 한도)", "over_budget": "한도 초과"}.get(ca["scope"], ca["scope"])),
             ("평가자 1인 시간", f'{reh["workload"]["minutes_at_1.5"]:.0f}분 / {reh["workload"]["limit"]}분'),
             ("Q1 α (확증)", f'{f(reh["alpha_confirm"]["Q1"]["alpha"], 2)} · {reh["alpha_confirm"]["Q1"]["judgement"]}'),
             ("조기 종료", f'{reh["early_stop"]["n_early_stop_sessions"]}/{reh["early_stop"]["n_confirm_sessions"]}세션')]
    parts.append('<div class="cards">' + "".join(f'<div class="card"><b>{k}</b><span>{v}</span></div>' for k, v in cards) + "</div>")
    # ---- map
    parts.append("<h2>1. 장면 유형 × 방식의 등급 지도 (선택 모델, D1-V, 30초)</h2>")
    parts.append('<p class="note">칸 = 세션 최종 등급 min(사람, 외관, 기하)의 중앙값(짝수면 낮은 쪽, 7.3). 사람 = 사람 평가가 들어간 칸, 자동 = min(외관, 기하). 색과 글자를 함께 쓴다. 가상 데이터.</p>')
    parts.append('<div class="two">' + map_table(reh["map"], f'주 지도: {names.get(reh["selected"])}') + map_table(reh["map_sa11"], "SA11 지도: min(사람, 외관) — 기하 제외") + "</div>")
    # ---- selection + gate
    parts.append("<h2>2. 모델 선택과 게이트 판정</h2>")
    rows = []
    for e in reh["eligibility"]:
        m = e["method"]
        mt = reh["model_table"][m]
        rows.append(f'<tr class="{"good" if m == reh["selected"] else ""}"><td>{names.get(m, m)}</td><td class="n">{sel["p_b"].get(m, "—")}/{sel["n_sessions"]}</td><td>{"예" if m in sel["tied"] else ""}</td>'
                    f'<td class="n">{f(e["e1_median_s"], 1)} s {"✓" if e["e1"] else "✗"}</td><td class="n">{pct(e["e2_fail_rate"], 1)} {"✓" if e["e2"] else "✗"}</td><td class="n">{f(mt["lpips_med"], 3)}</td></tr>')
    parts.append(f'<table><tr><th>모델</th><th class="n">P_B (B 이상)</th><th>동률 후보</th><th class="n">E1 속도 중앙값</th><th class="n">E2 실패율</th><th class="n">LPIPS 중앙값(30초)</th></tr>{"".join(rows)}</table>')
    tr = "; ".join(f'{t["criterion"]} → {", ".join(t["kept"])}' for t in sel["tiebreak_trace"]) or "동률 없음"
    parts.append(f'<p class="note">동률 임계 {sel["tie_threshold"]}세션(n={sel["n_sessions"]}), 선택 기준: <b>{esc(sel["by"])}</b>. 타이브레이크 기록: {esc(tr)}. 선택 모델 P_B의 Clopper–Pearson 95% CI {f(sel["selected_ci"][0], 2)}–{f(sel["selected_ci"][1], 2)}.</p>')
    g1 = " ".join(x or "–" for x in gate["grades_1g"])
    st2 = f' · 2단계: 합계 {gate["n_b_total"]}/{gate["n_total"]}' if gate.get("n_b_total") is not None else ""
    parts.append(f'<h3>게이트 (독립 1G 8세션, 선택 모델 하나)</h3><p>1G 등급: <b>{esc(g1)}</b> → B 이상 {gate["n_b_1g"]}/{gate["n_1g"]}, 95% CI {f(gate["ci_1g"][0], 2)}–{f(gate["ci_1g"][1], 2)}; 속도 조건 {"충족" if gate["speed_ok"] else "미충족"}{st2} → <span class="{gate["result"].split("_")[0]}">{esc(gate["result"])}</span>. 통과는 운영 기준의 충족이지 모집단 성공률의 통계적 입증이 아니다(8.3).</p>')
    # ---- agreement
    parts.append("<h2>3. 평가자 일치도 (Krippendorff α, 서열, 세션 군집 부트스트랩)</h2>")
    rows = []
    for lab, a in (("파일럿 독립 24+항목", reh["pilot_alpha"]), ("재교정 후(파일럿+8)", reh.get("recal_alpha")), ("확증(A + 게이트 + 지도)", reh["alpha_confirm"])):
        if not a:
            continue
        for q in ("Q1", "Q2"):
            x = a[q]
            rows.append(f'<tr><td>{lab}</td><td>{q}</td><td class="n">{x["n_units"]}</td><td class="n">{f(x["alpha"], 3)}</td><td class="n">{f(x["ci_low"], 3)} … {f(x["ci_high"], 3)}</td><td>{ {"reliable": "신뢰", "tentative": "잠정", "insufficient": "불충분"}[x["judgement"]] }</td></tr>')
    parts.append('<table><tr><th>자료</th><th>문항</th><th class="n">항목</th><th class="n">α</th><th class="n">95% CI</th><th>판정(6.5)</th></tr>' + "".join(rows) + "</table>")
    fl = reh["alpha_confirm"]["flags"]
    rows = "".join(f'<tr><td>{d}</td><td class="n">{pct(v["prevalence"], 1)}</td><td>{"α " + f(v.get("alpha"), 2) if v["use_alpha"] else "단순 일치율 " + pct(v["raw_agreement"], 0)}</td><td class="n">{v["all_checked"]}</td></tr>' for d, v in fl.items())
    parts.append(f'<h3>결함 플래그 (유병률 10% 미만은 α 대신 단순 일치율)</h3><table><tr><th>플래그</th><th class="n">유병률</th><th>지표</th><th class="n">3인 모두 체크</th></tr>{rows}</table>')
    h6 = reh["h6"]
    parts.append(f'<p class="note">H6(등급 규칙 7.2): Q1–LPIPS ρ={f(h6["lpips"]["rho"], 2)} [{f(h6["lpips"]["ci"][0], 2)}, {f(h6["lpips"]["ci"][1], 2)}], Q1–지면 C2C ρ={f(h6["c2c"]["rho"], 2)} [{f(h6["c2c"]["ci"][0], 2)}, {f(h6["c2c"]["ci"][1], 2)}], n={h6["n"]}. |ρ|&lt;0.2가 아니므로 G_a={"포함" if reh["use_g_a"] else "제외"}, G_g={"포함" if reh["use_g_g"] else "제외"}. 재교정 발동: {"예" if reh["recalibrated"] else "아니오"}.</p>')
    # ---- tests
    parts.append("<h2>4. 사전 등록 가설 검정 (장소 단위 정확 부호 뒤집기, Holm)</h2>")
    parts.append(f'<p class="note">LPIPS(낮을수록 좋음), 선택 모델 {names.get(reh["selected"])}, 30초 기준. 차이 부호: 앞 − 뒤. H1은 쌍마다 모델 간 차이, H4a/b는 짧은 쪽 − 긴 쪽(양수 = 긴 쪽이 좋음), H7은 B1 − 선택 모델(음수 = B1이 좋음). 실패 실행은 1.0 대입(9.5).</p>')
    parts.append(tests_table(reh["tests"]["tests"]))
    sens = reh["sensitivity"]
    wil = {w["name"]: w["p"] for w in sens["SA13_wilcoxon"]}
    sa = []
    for k, lab in (("SA2_psnr", "SA2 PSNR"), ("SA2_ssim", "SA2 SSIM"), ("SA3_psnr_cc", "SA3 색 보정 PSNR"), ("SA9_stabilization_on_excluded", "SA9 흔들림 보정 켠 세션 제외"), ("SA15b_dlum_excluded", "SA15-b 조명 변화 큰 장소 제외"), ("SA_impute_const", "실패 대입 = 1.0 (rc4 규칙, CR-A10)")):
        ts = sens[k]["tests"]
        nsig = sum(1 for t in ts if t.get("p_holm") == t.get("p_holm") and t.get("p_holm") is not None and t["p_holm"] < 0.05)
        base = sum(1 for t in reh["tests"]["tests"] if t.get("p_holm") is not None and t["p_holm"] == t["p_holm"] and t["p_holm"] < 0.05)
        sa.append(f'<tr><td>{lab}</td><td class="n">{nsig}</td><td class="n">{base}</td><td>{esc(", ".join(t["name"].split(" (")[0] for t in ts if t.get("p_holm") is not None and t["p_holm"] == t["p_holm"] and t["p_holm"] < 0.05))}</td></tr>')
    parts.append('<h3>민감도 분석 (계산 가능한 것)</h3><table><tr><th>분석</th><th class="n">Holm 유의 수</th><th class="n">1차(비교)</th><th>유의한 검정</th></tr>' + "".join(sa) + "</table>")
    pbs = "; ".join(f'{k}: ' + ", ".join(f'{names.get(m, m)} {v}' for m, v in sens[k].items()) for k in ("P_B_final", "P_B_sa4", "P_B_sa16"))
    parts.append(f'<p class="note">P_B 비교(사람 평가가 있는 S1–S4 30초): {esc(pbs)}. SA13(세션 단위 Wilcoxon, 비교용) H4a p={f(wil.get("H4a"), 4)}, H4b p={f(wil.get("H4b"), 4)}. 계산하지 못한 것: SA1, SA6, SA7, SA8, SA10, SA12, SA17(하네스 입력 없음), SA5(필드 없음), 혼합 모형(R 필요).</p>')
    # ---- recovery
    parts.append("<h2>5. 참값 회복 점검 (가상 연구를 여러 번 반복)</h2>")
    if rec:
        parts.append(recovery_html(rec, names))
    else:
        parts.append('<p class="note">recovery.json이 아직 없다.</p>')
    # ---- CR
    parts.append("<h2>6. 프로토콜 변경 요청 (구현하다 막힌 곳)</h2>")
    parts.append('<p class="note">전체 설명과 제안은 제출보고.md. 구분: 정의 빠짐 / 모순 / 순서 미정.</p>')
    rows = "".join(f'<tr><td>{c[0]}</td><td>{esc(c[1])}</td><td>{esc(c[2])}</td><td>{esc(c[3])}</td><td>{esc(c[4])}</td></tr>' for c in cr_list(reh, rec))
    parts.append(f'<table><tr><th>번호</th><th>구분</th><th>절</th><th>문제</th><th>제안</th></tr>{rows}</table>')
    parts.append('<p class="note">한계: 합성 모형(잠재 품질 하나가 모든 지표를 구동)이라 실제 지표 간 상관·장면 특성·평가자 행동과 다를 수 있다. 참값 회복률은 이 모형 안에서의 값이며 실제 P0의 성능을 말하지 않는다.</p>')
    parts.append('</div><div class="watermark">가상 데이터 · SYNTHETIC</div></body></html>')
    (out / "분석_리허설.html").write_text("".join(parts), encoding="utf-8")
    write_submission(out, reh, rec)
    return out / "분석_리허설.html"


def recovery_html(rec, names):
    m = rec["main"]
    s, g = m["selection"], m["gate"]
    def row(label, val, ref, ok=None, note=""):
        cl = {True: "good", False: "bad", None: ""}[ok]
        return f'<tr class="{cl}"><td>{label}</td><td class="n">{val}</td><td class="n">{ref}</td><td>{note}</td></tr>'
    rows = [
        row("가장 좋은 모델(참값 최대)이 선택된 비율", pct(s["p_best"], 1), "기록용", None, f'반복 {s["n"]}회, 선택 분포 {esc(json.dumps({names.get(k, k): v for k, v in s["counts"].items()}, ensure_ascii=False))}; 동률 규칙 발동 {pct(s["p_tie"])}'),
        row("게이트 통과율(경험)", f'{pct(g["empirical_pass"], 1)} ± {pct(1.96 * g["empirical_se"], 1)}', f'이론(포아송 이항) {pct(g["analytic_poisson_binomial"], 1)}', abs(g["empirical_pass"] - g["analytic_poisson_binomial"]) < 2 * g["empirical_se"] + 0.01,
            f'p0_gate_sim의 이항식(평균 p={f(g["mean_true_p_sel"], 3)}) {pct(g["analytic_binomial_p0_gate_sim"], 1)}; 2단계로 간 비율 {pct(g["hold_rate"], 1)}'),
    ]
    nul = rec["null"]["fp"]
    rows.append(row("효과 0일 때 검정별 거짓 양성(p<0.05, 원 p)", pct(nul["per_test_mean"], 1), "≈ 5% 이하(정확 검정은 보수적)", nul["per_test_mean"] < 0.06, f'반복 {nul["n"]}회'))
    for fam, v in nul["family_fwer"].items():
        rows.append(row(f"효과 0, 가족 {fam}의 FWER(Holm)", pct(v, 1), "≤ 5%", v <= 0.06))
    ne = rec.get("null_equal_failure")
    if ne:
        rows.append(row("효과 0 + 실패율도 모델 간 같게(원인 확인)", pct(ne["fp"]["per_test_mean"], 1), "≈ 5%", ne["fp"]["per_test_mean"] < 0.06, "위 거짓 양성 상승은 AnySplat 실패율(6%) 차이 탓: 실패 대입(1.0)이 진짜 효과가 됨"))
    t1 = "<br>".join(f"{esc(k)}: {pct(v)}" for k, v in sorted(m["tests"].items()))
    parts = [f'<table><tr><th>점검</th><th class="n">결과</th><th class="n">기대</th><th>비고</th></tr>{"".join(rows)}</table>']
    parts.append(f'<h3>효과가 있을 때 검출률(Holm 유의, 참 효과: 모델 차 0.15–0.85 SD, M2 −0.30, M3 −0.15, 길이 −0.35/+0.20, B1 +0.45, 어려운 장면 −0.7~−1.0)</h3><p class="note">{t1}</p>')
    tie = rec["tie"]["selection"]
    b = rec["bad"]
    br = []
    br.append(f'<tr><td>두 모델이 사실상 동률(VGGT = π3)</td><td>두 모델 중 하나가 선택된 비율 {pct(tie["p_top_tie_group"], 1)}; 선택 분포 {esc(json.dumps({names.get(k, k): v for k, v in tie["counts"].items()}, ensure_ascii=False))}; 동률 규칙 발동 {pct(tie["p_tie"])}; 결정 기준 {esc(json.dumps(tie["by"], ensure_ascii=False))}</td></tr>')
    r_ = b["random_rater"]
    br.append(f'<tr><td>평가자 1명이 무작위 응답</td><td>가장 좋은 모델 선택 {pct(r_["selection"]["p_best"], 1)}(정상 {pct(s["p_best"], 1)}); 파일럿 α(Q1) 판정 {esc(json.dumps(r_["alpha_q1_judgement"], ensure_ascii=False))}; 재교정 발동 {pct(r_["recalibrated_rate"])}; G_a 유지 {pct(r_["use_a_rate"])}, G_g 유지 {pct(r_["use_g_rate"])}; 게이트 통과 {pct(r_["gate"]["empirical_pass"], 1)}(이론 {pct(r_["gate"]["analytic_poisson_binomial"], 1)})</td></tr>')
    sf = b["scene_all_sfm_fail"]
    br.append(f'<tr><td>한 장면({sf["scene"]})이 전부 SfM 실패</td><td>가장 좋은 모델 선택 {pct(sf["selection"]["p_best"], 1)}; 게이트 통과 {pct(sf["gate"]["empirical_pass"], 1)}(이론 {pct(sf["gate"]["analytic_poisson_binomial"], 1)}). 그 장면은 G_g가 없어 사람·외관 등급만으로 매겨진다(CR-A08).</td></tr>')
    ee = b["many_early_stops"]
    br.append(f'<tr><td>조기 종료가 많음(확증 세션의 {pct(ee["early_share"])})</td><td>가장 좋은 모델 선택 {pct(ee["selection"]["p_best"], 1)}; 평균 P_B 분모 {f(ee["selection"]["mean_n_sessions"], 1)}세션; 게이트 통과 {pct(ee["gate"]["empirical_pass"], 1)}(이론 {pct(ee["gate"]["analytic_poisson_binomial"], 1)})</td></tr>')
    li = b["literal_early_stop_rule"]
    br.append(f'<tr><td>조기 종료 규칙을 문자 그대로(허용오차 0)</td><td>확증 세션의 {pct(li["early_share"])}가 조기 종료로 판정됨; 오류 {li["errors"]}/{li["n"]}; 가장 좋은 모델 선택 {pct(li["selected_best"])}(CR-A01)</td></tr>')
    parts.append(f'<h3>일부러 나쁜 경우</h3><table><tr><th>경우</th><th>결과</th></tr>{"".join(br)}</table>')
    return "".join(parts)


def write_submission(out: Path, reh, rec):
    """제출보고.md"""
    crs = cr_list(reh, rec)
    names = {"FF-MA": "MapAnything", "FF-DA3": "DA3", "FF-VG": "VGGT", "FF-PI3": "π3", "FF-AS": "AnySplat"}
    L = ["# T-011b 제출보고 (S7 RESEARCH)", "", "> **이 문서의 수치는 모두 합성(가상) 데이터에서 나온 것이다. 실제 P0 결과가 아니다.**", ""]
    L.append("## 요약 (5줄)")
    if rec:
        s, g, nul = rec["main"]["selection"], rec["main"]["gate"], rec["null"]["fp"]
        L += [
            f"1. `research/analysis/`에 등급·모델 선택·게이트(2단계)·평가자 일치도·장소 단위 부호 뒤집기 검정·민감도 분석·평가 항목 목록(1인 240분 이하)·평가 양식 CSV 읽기를 구현했고, 가상 결과 생성기(57세션 × 모델 5종, 평가자 3명)와 함께 끝까지 돈다. `python3 -m pytest -q research` 통과.",
            f"2. 참값 회복: 가장 좋은 모델이 선택된 비율 {pct(s['p_best'], 1)}(반복 {s['n']}회), 게이트 통과율 {pct(g['empirical_pass'], 1)} 대 이론 {pct(g['analytic_poisson_binomial'], 1)}(p0_gate_sim 이항식 {pct(g['analytic_binomial_p0_gate_sim'], 1)}), 효과 0일 때 검정별 거짓 양성 {pct(nul['per_test_mean'], 1)}.",
            "3. 나쁜 경우(평가자 1명 무작위, 한 장면 SfM 전부 실패, 모델 동률, 조기 종료 다수)에서도 중단 없이 판정했고, 영향은 아래 표에 있다.",
            f"4. 프로토콜의 빈 곳·모순 {len(crs)}건을 변경 요청(CR-A01~A{len(crs):02d})으로 적었다. 가장 큰 것: 조기 종료 규칙이 정상 영상을 모두 조기 종료로 만듦, 모델 5종이면 평가 시간 한도(240분) 초과, 실패 LPIPS=1.0 대입이 검정을 지배, G_g 결측 처리가 나쁜 출력에 유리.",
            "5. 보이는 산출물은 `분석_리허설.html`(+ `.png`). 가상 데이터임을 맨 위에 크게 표시했다.", ""]
    else:
        L += ["(recovery.json 없음)", ""]
    L.append("## 참값 회복 결과 표")
    if rec:
        L += ["| 점검 | 결과 | 기대 / 비교 |", "|---|---|---|",
              f"| 가장 좋은 모델 선택 비율 | {pct(s['p_best'], 1)} (n={s['n']}) | 참 최선 = VGGT, 차선 π3(0.25 SD 차) |",
              f"| 동률 규칙 발동 / 결정 기준 | {pct(s['p_tie'])} / {s['by']} | 보고용 |",
              f"| 게이트 통과율 | {pct(g['empirical_pass'], 1)} ± {pct(1.96 * g['empirical_se'], 1)} | 포아송 이항 {pct(g['analytic_poisson_binomial'], 1)}, p0_gate_sim 이항 {pct(g['analytic_binomial_p0_gate_sim'], 1)} |",
              f"| 2단계로 간 비율 | {pct(g['hold_rate'], 1)} | 8.3 표(참 비율 0.6–0.7이면 49–55%) |",
              f"| 효과 0, 검정별 거짓 양성(p<0.05) | {pct(nul['per_test_mean'], 1)} | 5% 이하 |"]
        for fam, v in nul["family_fwer"].items():
            L.append(f"| 효과 0, 가족 {fam} FWER(Holm) | {pct(v, 1)} | ≤ 5% |")
        ne = rec.get("null_equal_failure")
        if ne:
            L.append(f"| 효과 0 + 모델별 실패율도 같게(원인 확인, n=300) | 검정별 {pct(ne['fp']['per_test_mean'], 1)}, FWER " + ", ".join(f"{k} {pct(v, 1)}" for k, v in ne['fp']['family_fwer'].items()) + " | 위 7%대는 AnySplat의 실패율(6%)이 다른 모델(1.5%)보다 높아 \"효과 0\"이 아니게 된 탓. 실패율을 같게 하면 5% 안팎 |")
        L += ["", "나쁜 경우:", "", "| 경우 | 결과 |", "|---|---|"]
        t = rec["tie"]["selection"]
        L.append(f"| 모델 동률(VGGT=π3) | 두 모델 중 하나 선택 {pct(t['p_top_tie_group'], 1)}, 동률 규칙 {pct(t['p_tie'])}, 결정 기준 {t['by']} |")
        b = rec["bad"]
        L.append(f"| 평가자 1명 무작위 | 최선 선택 {pct(b['random_rater']['selection']['p_best'], 1)}, 재교정 {pct(b['random_rater']['recalibrated_rate'])}, α(Q1) 판정 {b['random_rater']['alpha_q1_judgement']} |")
        L.append(f"| S3 전부 SfM 실패 | 최선 선택 {pct(b['scene_all_sfm_fail']['selection']['p_best'], 1)}, 게이트 통과 {pct(b['scene_all_sfm_fail']['gate']['empirical_pass'], 1)} (이론 {pct(b['scene_all_sfm_fail']['gate']['analytic_poisson_binomial'], 1)}) |")
        L.append(f"| 조기 종료 다수({pct(b['many_early_stops']['early_share'])}) | 최선 선택 {pct(b['many_early_stops']['selection']['p_best'], 1)}, P_B 분모 평균 {f(b['many_early_stops']['selection']['mean_n_sessions'], 1)} |")
        L.append(f"| 조기 종료 규칙 문자 그대로 | 확증 세션의 {pct(b['literal_early_stop_rule']['early_share'])}가 조기 종료 판정 |")
        L += ["", f"효과가 있을 때 Holm 유의 비율(검출력): " + "; ".join(f"{k} {pct(v)}" for k, v in sorted(rec['main']['tests'].items())), ""]
    L.append("## 프로토콜 변경 요청 (CR) 목록")
    L.append("분석 코드가 프로토콜을 \"적힌 그대로\" 구현하다가 막힌 곳이다. 기본값이 CR 제안과 다른 곳은 설정 파일(`thresholds_v0.json`)에서 바꾼다.")
    L.append("")
    for c in crs:
        L += [f"### {c[0]} ({c[1]}) — {c[2]}", f"- 문제: {c[3]}", f"- 제안: {c[4]}", ""]
    L += ["## 재현 명령", "```bash", "cd /home/claude/patchwork",
          "python3 -m pytest -q research                                   # 시험",
          "python3 -m research.analysis rehearsal --out OUT/data          # 리허설 1회 + 파일 + 되읽기 재현",
          "python3 -m research.analysis recovery  --out OUT/data --reps 400   # 참값 회복 (약 6분, 2코어)",
          "python3 -m research.analysis report    --out OUT               # HTML + 제출보고.md",
          "python3 /home/claude/shot.py OUT/분석_리허설.html OUT/분석_리허설.png 1200", "```",
          "OUT = /mnt/user-data/outputs/작업결과/T-011b. 난수 씨앗은 SimParams.seed(20261215)와 반복별 seed0+i로 고정.", ""]
    L += ["## 한계",
          "- 합성 모형이다. 잠재 품질 하나가 LPIPS, C2C, 사람 점수를 모두 구동하고 지표별 잡음은 독립이다. 실제 지표 사이의 상관과 장면별 특성, 평가자 행동은 다르다. 참값 회복률은 이 모형 안의 값이다.",
          "- 하네스 JSON을 그대로 읽는 경로(`loader.load_results`)와 평가 양식 CSV 경로(`human.read_forms`)는 시험했지만 실제 하네스 출력은 쓰지 못했다(T-011 결과가 아직 없음). 하네스에 없는 필드(CR-A15)는 생성기가 채웠다.",
          "- 구현하지 않은 것: 혼합 모형(lme4 / clmm), SA1·SA6·SA7·SA8·SA10·SA12·SA17(입력 부재), SA5(필드 부재), C2C 임계값 보정(7.4의 5번), 선택 뒤 B1 게이트 평가(예비 풀 ③).",
          "- 실제 평가에서는 평가가 단계별(교정 → 확증 A → 선택 → 게이트)로 일어난다. `pipeline.run_study`는 `rate(items, stage)` 호출 형태로 이를 모사하며, 실제로는 단계마다 항목 목록 CSV를 내보내고 양식을 받아 다시 호출해야 한다(단계별 재개는 구현하지 않음).",
          "- H8(자세 입력 이득)은 계산하지 않았다(D1-N 세션은 생성하지 않음).", ""]
    (out / "제출보고.md").write_text("\n".join(L), encoding="utf-8")
