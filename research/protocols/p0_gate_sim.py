#!/usr/bin/env python3
"""T-008 rc4 8.2–8.3: 모델 선택 + 게이트 자료 재사용의 낙관 편향 시뮬레이션 (GPT-001 지적).

사용: python3 p0_gate_sim.py [nsim]
시드 고정. 출력: 마크다운 표.

모형 (잠재 변수, 전체 분산 1)
  y[m, 장소, 방식] = a_m + δ_방식 + u_장소 + v_세션 + w_{m,장소} + e_{m,세션}
  u 장소(모든 모델 공유), v 세션(모든 모델 공유), w 모델×장소(모든 방식 공유), e 모델×세션. 분산 성분은 COMPS 참조(합 1).
  B 이상 ⇔ y > 0.  δ_M1 = 0, δ_M2 = -0.30, δ_M3 = -0.15 (표준편차 단위, 가정).
  모델 4종: 최선 모델의 M1 참 B 이상 비율 = p*, 나머지 3종은 잠재 평균이 g만큼 낮음.
선택 규칙(8.2): 24세션(S1–S4 × 2장소 × 3방식)의 B 이상 수 P_B가 가장 높은 모델.
  1·2위 차이 < 3이면 동률 → (random) 동률 모델 중 무작위, (oracle) 참 최선을 고르는 이상적 타이브레이크.
게이트 2단계(8.3): X = 선택 모델의 M1 8세션 중 B 이상 수. X ≥ 7 통과, X ≤ 4 미달, 5–6이면 새 8세션 Y를 더해 X+Y ≥ 12 통과.
  (i) 재사용: X는 선택에 쓴 바로 그 8세션. Y는 새 장소.
  (ii) 독립: X도 새 장소 8세션(선택 자료와 분리). Y도 새 장소.
  기준선(nominal): 선택된 모델의 참 비율 p_sel에서의 이항 통과확률(선택 편향 없음).
"""
import sys
import numpy as np
from scipy import stats

NSIM = int(sys.argv[1]) if len(sys.argv) > 1 else 200000
RNG = np.random.default_rng(20261123)
COMPS = {"기본(모델×장소 상호작용 없음)": (0.25, 0.15, 0.00, 0.60), "상호작용 큼(모델×장소 0.30)": (0.20, 0.10, 0.30, 0.40)}  # (장소 u, 세션 v, 모델×장소 w, 모델×세션 e), 합 = 1
DELTA = np.array([0.0, -0.30, -0.15])  # M1, M2, M3
NPL = 8  # 장소 수 (S1–S4 × 2)
NM = 4


def binom_pass(p):
    """2단계 규칙의 이항 통과확률 (p는 배열)."""
    x = np.arange(0, 9)
    px = stats.binom.pmf(x[None, :], 8, p[:, None])  # (n, 9)
    p7 = stats.binom.sf(6, 8, p)  # X>=7
    # 5–6이면 Y 더해 합 >= 12: P(Y >= 12-x)
    cond = sum(px[:, xv] * stats.binom.sf(12 - xv - 1, 8, p) for xv in (5, 6))
    return p7 + cond


def run(pstar, gap, tiebreak, comps, variant="all"):
    SU, SV, SW, SE = comps
    a = np.full(NM, -gap)
    a[0] = stats.norm.ppf(pstar)
    u = RNG.normal(0, np.sqrt(SU), (NSIM, 1, NPL, 1))
    v = RNG.normal(0, np.sqrt(SV), (NSIM, 1, NPL, 3))
    w = RNG.normal(0, np.sqrt(SW), (NSIM, NM, NPL, 1))
    e = RNG.normal(0, np.sqrt(SE), (NSIM, NM, NPL, 3))
    y = a[None, :, None, None] + DELTA[None, None, None, :] + u + v + w + e
    ok = y > 0  # (sim, model, place, mode)
    pb = ok.reshape(NSIM, NM, -1).sum(2) if variant == "all" else ok[..., 1:].reshape(NSIM, NM, -1).sum(2)  # (sim, model) 24세션 또는 M2·M3 16세션
    top = pb.max(1)
    TH = 3 if variant == "all" else 2  # 동률 임계: 24세션 3 → 16세션 2 (같은 비율 ≈12.5%)
    within = (top[:, None] - pb) < TH  # 동률 후보
    # 1위와 2위 차이 >= 3이면 1위 단독. 아니면 동률.
    srt = np.sort(pb, 1)
    clear = (srt[:, -1] - srt[:, -2]) >= TH
    if tiebreak == "oracle":
        sel_tied = np.argmax(within * (a[None, :] + 10), 1)  # 동률 중 참 a가 가장 큰 모델
    else:
        r = RNG.random((NSIM, NM)) * within
        sel_tied = np.argmax(r, 1)
    sel_clear = np.argmax(pb, 1)
    sel = np.where(clear, sel_clear, sel_tied)
    p_sel = stats.norm.cdf(a[sel])  # 선택 모델의 참 M1 비율
    X_reuse = ok[np.arange(NSIM), sel, :, 0].sum(1)  # M1 8세션
    # 새 장소 세션(독립): 선택 모델의 참 잠재 평균으로 새 u, v, e
    def fresh():
        uu = RNG.normal(0, np.sqrt(SU), (NSIM, NPL))
        vv = RNG.normal(0, np.sqrt(SV), (NSIM, NPL))
        ww = RNG.normal(0, np.sqrt(SW), (NSIM, NPL))
        ee = RNG.normal(0, np.sqrt(SE), (NSIM, NPL))
        return ((a[sel][:, None] + uu + vv + ww + ee) > 0).sum(1)
    Y = fresh()
    X_ind = fresh()

    def passed(X, Y):
        return (X >= 7) | (((X == 5) | (X == 6)) & (X + Y >= 12)), (X <= 4), ((X == 5) | (X == 6))

    pr, mr, hr = passed(X_reuse, Y)
    pi, mi, hi = passed(X_ind, Y)
    nominal = binom_pass(p_sel)
    n_sessions_reuse = 8 + 8 * hr.mean()
    return dict(
        p_sel=p_sel.mean(), best=float((sel == 0).mean()), reuse=pr.mean(), indep=pi.mean(), nominal=nominal.mean(),
        x_reuse=X_reuse.mean(), x_ind=X_ind.mean(), hold_r=hr.mean(), hold_i=hi.mean(),
    )


if __name__ == "__main__":
    print(f"# NSIM={NSIM}, 방식 오프셋 M2 -0.30, M3 -0.15, 모델 4종, 동률 처리 random(보수적), 시드 20261123")
    print("# (i) 재사용 = rc3 설계 (24세션으로 선택, 같은 M1 8세션으로 게이트)")
    print("# (iii) 방식 분할 = 선택은 M2·M3 16세션(동률 임계 2), 게이트는 같은 장소의 M1 (참고용 변형)")
    print("# (ii) 독립 = 게이트를 새 장소 8세션으로")
    for cname, comps in COMPS.items():
        for gap in (0.0, 0.3):
            print(f"\n## 분산 성분: {cname}; 차선 모델 잠재 열세 g = {gap} SD")
            print("| p* | 선택 모델 평균 참 비율 | 기준(선택 편향 없음) | (i) 재사용 | (iii) 방식 분할 | (ii) 독립 | (i)−기준 | (iii)−기준 |")
            print("|---|---|---|---|---|---|---|---|")
            for ps in (0.5, 0.6, 0.7, 0.8, 0.9):
                r = run(ps, gap, "random", comps, "all")
                r3 = run(ps, gap, "random", comps, "split")
                print(f"| {ps:.1f} | {r['p_sel']:.3f} | {r['nominal']:.3f} | {r['reuse']:.3f} | {r3['reuse']:.3f} (기준 {r3['nominal']:.3f}) | {r['indep']:.3f} | {r['reuse']-r['nominal']:+.3f} | {r3['reuse']-r3['nominal']:+.3f} |")
