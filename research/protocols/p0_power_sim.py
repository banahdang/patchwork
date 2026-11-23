#!/usr/bin/env python3
"""T-008 rc4 3.3: 장소 단위 정확 부호 뒤집기 검정의 검정력 몬테카를로.

사용: python3 p0_power_sim.py [--quick]
출력: 표준 출력(마크다운 표). 시드 고정(결정적).

모형: 장소 i의 평균 차이 d_i ~ F(mu, 1) (장소 수준 dz = mu). 검정: 양측 부호 뒤집기
순열 검정(통계량 = 평균). n <= 15는 2^n 배치를 모두 계산(정확), n > 15는
무작위 부호 뒤집기 NFLIP회(근사, p = (1 + #{|T*| >= |T|}) / (1 + NFLIP)).
세션 수준 dz로의 환산: dz_session = dz_place * sqrt((1 + (m-1) rho) / m), m = 장소당 세션 수 = 3
(GPT-001 재계산식과 같다. t 근사 검증용으로 scipy 비중심 t 값도 함께 출력한다).
"""
import sys
import numpy as np
from scipy import stats, optimize

QUICK = "--quick" in sys.argv
RNG = np.random.default_rng(20261123)
NFLIP = 20000 if QUICK else 40000
NSIM = 600 if QUICK else 3000
CASES = [  # (이름, 장소 수, 알파)
    ("H1 모델 쌍, 최소 세트 (15장소, Holm 최악 α=0.05/6)", 15, 0.05 / 6),
    ("H1 모델 쌍, 전체 세트 (22장소, α=0.05/6)", 22, 0.05 / 6),
    ("H1 모델 쌍, 36세션 중단 (12장소, α=0.05/6)", 12, 0.05 / 6),
    ("H4 길이, 최소 세트 (15장소, α=0.05/3)", 15, 0.05 / 3),
    ("H2·H3 방식, 최소 세트 (15장소, α=0.025)", 15, 0.025),
    ("H2·H3 방식, 전체 세트 (22장소, α=0.025)", 22, 0.025),
    ("H2·H3 방식, 36세션 중단 (12장소, α=0.025)", 12, 0.025),
]
RHOS = (0.0, 0.3, 0.5, 0.8)
M = 3


def signs_exact(n):
    idx = np.arange(2 ** n, dtype=np.int64)
    bits = ((idx[:, None] >> np.arange(n)) & 1).astype(np.float32)
    return 1.0 - 2.0 * bits  # (2^n, n)


_CACHE = {}


def get_signs(n):
    if n not in _CACHE:
        _CACHE[n] = signs_exact(n) if n <= 15 else (1.0 - 2.0 * (RNG.random((NFLIP, n)) < 0.5)).astype(np.float32)
    return _CACHE[n]


def draw(n, mu, dist, size):
    if dist == "normal":
        z = RNG.standard_normal((size, n))
    elif dist == "t3":  # 두꺼운 꼬리, 분산 1로 재척도
        z = RNG.standard_t(3, (size, n)) / np.sqrt(3.0)
    else:
        raise ValueError(dist)
    return z + mu


def power(n, alpha, mu, dist="normal"):
    S = get_signs(n)
    exact = n <= 15
    rej = 0
    B = 200
    for s in range(0, NSIM, B):
        d = draw(n, mu, dist, min(B, NSIM - s)).astype(np.float32)
        obs = np.abs(d.sum(1))  # (B,)
        stat = np.abs(S @ d.T)  # (flips, B)
        if exact:
            p = (stat >= obs - 1e-6).mean(0)
        else:
            p = (1 + (stat >= obs - 1e-6).sum(0)) / (1 + S.shape[0])
        rej += int((p <= alpha).sum())
    return rej / NSIM


def mde(n, alpha, dist):
    grid = np.arange(0.6, 1.8, 0.1)
    pw = np.array([power(n, alpha, g, dist) for g in grid])
    # 80%를 가로지르는 구간에서 선형 보간
    for i in range(len(grid) - 1):
        if pw[i] < 0.8 <= pw[i + 1]:
            return grid[i] + (0.8 - pw[i]) / (pw[i + 1] - pw[i]) * 0.1, grid, pw
    return float("nan"), grid, pw


def t_mde(n, alpha):
    """대응 t 검정(양측)의 80% 검정력 최소 검출 효과. statsmodels TTestPower (ARE 보정 없음)."""
    from statsmodels.stats.power import TTestPower
    return float(TTestPower().solve_power(nobs=n, alpha=alpha, power=0.8, alternative="two-sided"))


if __name__ == "__main__":
    print(f"# 설정: NSIM={NSIM}, 근사 순열 NFLIP={NFLIP} (n>15), 시드 20261123, M={M}")
    for dist in ("normal", "t3"):
        print(f"\n## 장소 평균 차이 분포: {dist}")
        print("| 비교 | 장소 | α | t 검정 MDE(dz 장소) | 부호 뒤집기 MDE(dz 장소) | 세션 dz ρ=0 | ρ=0.3 | ρ=0.5 | ρ=0.8 |")
        print("|---|---|---|---|---|---|---|---|---|")
        for name, n, a in CASES:
            m, grid, pw = mde(n, a, dist)
            tm = t_mde(n, a)
            conv = [m * np.sqrt((1 + (M - 1) * r) / M) for r in RHOS]
            print(f"| {name} | {n} | {a:.4f} | {tm:.3f} | {m:.3f} | " + " | ".join(f"{c:.3f}" for c in conv) + " |")
        if dist == "normal":
            n, a = 15, 0.05 / 6
            S = get_signs(15)
            print("\n(15장소, α=0.05/6 검정력 곡선, 정규)")
            for g in (0.8, 1.0, 1.1, 1.2, 1.4):
                print(f"  dz_place={g:.1f}: power={power(n, a, g):.3f}")
            # 이산성: 부호 뒤집기 p의 최솟값
            print(f"  2^15 = {2**15}, 양측 최소 p = {2/2**15:.2e}")
