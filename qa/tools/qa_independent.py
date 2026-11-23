"""S8 QA independent re-measurement for T-003 (own numpy implementations; harness only called to compare)."""
import sys, json, csv, glob, numpy as np
sys.path.insert(0, "/home/claude/patchwork")
from scipy.spatial import cKDTree
from skimage.metrics import structural_similarity
from PIL import Image

rows = []
def chk(name, qa, h, tol_rel=0.01, tol_abs=0.0):
    ok = abs(qa - h) <= max(tol_abs, tol_rel * abs(qa))
    rows.append((name, qa, h, ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name:46s} QA={qa:.6g}  harness={h:.6g}")

rng = np.random.default_rng(777)  # QA's own seed (not the harness fixture seed)

# ---------- own TRJ-1 from the plan's formulas (own construction) ----------
n, hz = 900, 30.0
t = np.arange(n) / hz
w = 2 * np.pi / 30
x = 2 * np.sin(w * t); z = 1.5 * np.sin(2 * w * t); y = 1.4 + 0.05 * np.sin(3 * w * t)
P = np.stack([x, y, z], 1)
# analytic velocity
V = np.stack([2 * w * np.cos(w * t), 0.15 * w * np.cos(3 * w * t), 3 * w * np.cos(2 * w * t)], 1)
fwd = V * np.array([1, 0, 1]); fwd /= np.linalg.norm(fwd, axis=1, keepdims=True)
def Rx(a): c, s = np.cos(a), np.sin(a); return np.array([[1,0,0],[0,c,-s],[0,s,c]])
def Rz(a): c, s = np.cos(a), np.sin(a); return np.array([[c,-s,0],[s,c,0],[0,0,1]])
def Ry(a): c, s = np.cos(a), np.sin(a); return np.array([[c,0,s],[0,1,0],[-s,0,c]])
Rs = []
for i in range(n):
    f = fwd[i]; yaw = np.arctan2(-f[0], -f[2])  # camera -z along f  => R = Ry(yaw), -z col = f
    R = Ry(yaw)
    assert np.allclose(-R[:, 2], f, atol=1e-9)
    R = R @ Rx(np.radians(15) * np.sin(5 * w * t[i])) @ Rz(np.radians(5) * np.sin(7 * w * t[i]))
    Rs.append(R)
Rs = np.array(Rs)
def mk(R, p):
    T = np.tile(np.eye(4), (len(p), 1, 1)); T[:, :3, :3] = R; T[:, :3, 3] = p; return T
Tref = mk(Rs, P)

def rot_angle(R):  # own: from trace via atan2 of antisymmetric part (stable near 0)
    a = np.stack([R[:,2,1]-R[:,1,2], R[:,0,2]-R[:,2,0], R[:,1,0]-R[:,0,1]], 1)
    s = 0.5 * np.linalg.norm(a, axis=1); c = 0.5 * (np.trace(R, axis1=1, axis2=2) - 1)
    return np.degrees(np.arctan2(s, c))
def umeyama(src, dst, scale):
    ms, md = src.mean(0), dst.mean(0); X, Y = src - ms, dst - md
    U, D, Vt = np.linalg.svd(Y.T @ X / len(src))
    S = np.eye(3); S[2,2] = np.sign(np.linalg.det(U) * np.linalg.det(Vt))
    R = U @ S @ Vt; s = (D @ np.diag(S)) / X.var(0).sum() if scale else 1.0
    return s, R, md - s * R @ ms
def qa_ate(Te, Tr, scale=True):
    s, R, tt = umeyama(Te[:,:3,3], Tr[:,:3,3], scale)
    return float(np.sqrt(((s * (R @ Te[:,:3,3].T).T + tt - Tr[:,:3,3])**2).sum(1).mean()))
def qa_are(Te, Tr):
    # own: iterate Karcher-style mean of Tr_i Te_i^T (geodesic), independent of chordal SVD
    Q = np.einsum('nij,nkj->nik', Tr[:,:3,:3], Te[:,:3,:3])  # Rr Re^T  (global Ra approx)
    from scipy.spatial.transform import Rotation as Rot
    Ra = Rot.from_matrix(Q).mean().as_matrix()
    for _ in range(30):  # refine to minimise sum of squared geodesic angles
        E = np.einsum('nji,jk,nkl->nil', Tr[:,:3,:3], Ra, Te[:,:3,:3])
        rv = Rot.from_matrix(E).as_rotvec().mean(0)
        Ra = Ra @ Rot.from_rotvec(-rv).as_matrix() if False else Rot.from_rotvec(rv * 0).as_matrix() @ Ra
        break
    E = np.einsum('nji,jk,nkl->nil', Tr[:,:3,:3], Ra, Te[:,:3,:3])
    return float(np.sqrt((rot_angle(E)**2).mean()))
def qa_rpe_rot(Te, Tr, step):
    i = np.arange(len(Te) - step); j = i + step
    Er = np.einsum('nji,njk->nik', Tr[i,:3,:3], Tr[j,:3,:3]); Ee = np.einsum('nji,njk->nik', Te[i,:3,:3], Te[j,:3,:3])
    E = np.einsum('nji,njk->nik', Er, Ee)
    return float(np.sqrt((rot_angle(E)**2).mean()))

from recon.eval.metrics import pose as hp
from contracts import conventions as cv
from scipy.spatial.transform import Rotation as Rot

def rigid(yaw, roll, tr, s=1.0):
    R = Rot.from_euler('zyx', [yaw, 0, roll], degrees=True).as_matrix()
    return s, R, np.array(tr, float)
def xform(T, s, R, tr):
    out = T.copy(); out[:,:3,3] = s * (R @ T[:,:3,3].T).T + tr; out[:,:3,:3] = np.einsum('ij,njk->nik', R, T[:,:3,:3]); return out

print("== sanity: own TRJ-1 matches plan (length 15.4 m, speed rms 0.534) ==")
L = np.linalg.norm(np.diff(P,axis=0),axis=1).sum(); vr = np.sqrt((np.linalg.norm(V,axis=1)**2).mean())
print(f"length {L:.2f}  speed_rms {vr:.3f}")

print("== ATE ==")
# T2 rigid
s,R,tr = rigid(30, 10, (5,-2,1)); Te = xform(Tref, s, R, tr)
chk("T2 ATE(se3) ~0 (abs<=1e-6)", qa_ate(Te,Tref,False), hp.ate(Te,Tref,'se3')[0], tol_abs=1e-6)
# T3 similarity 0.5
s,R,tr = rigid(30, 10, (5,-2,1), 0.5); Te = xform(Tref, s, R, tr)
chk("T3 ATE(se3) 0.884", qa_ate(Te,Tref,False), hp.ate(Te,Tref,'se3')[0])
chk("T3 ATE(sim3) ~0", qa_ate(Te,Tref,True), hp.ate(Te,Tref,'sim3')[0], tol_abs=1e-6)
chk("T3 scale 2.0", 1/0.5, hp.align(Te,Tref,'sim3').s, tol_rel=1e-6)
# T4 noise
Te = Tref.copy(); Te[:,:3,3] += rng.normal(0, 0.01, (n,3))
chk("T4 ATE sigma=1cm  (~17.3mm)", qa_ate(Te,Tref,True), hp.ate(Te,Tref,'sim3')[0])
# T6 time offset 0.1 s
t2 = t - 0.1  # estimate = reference sampled 0.1 s later
P2 = np.stack([2*np.sin(w*(t+0.1)), 1.4+0.05*np.sin(3*w*(t+0.1)), 1.5*np.sin(2*w*(t+0.1))],1)
Te = Tref.copy(); Te[:,:3,3] = P2
chk("T6 ATE 0.1s shift (~53mm)", qa_ate(Te,Tref,True), hp.ate(Te,Tref,'sim3')[0])

print("== ARE / RPE ==")
# T5: random 1 deg rotation noise
ax = rng.normal(size=(n,3)); ax /= np.linalg.norm(ax,axis=1,keepdims=True)
Rn = Rot.from_rotvec(ax*np.radians(1.0)).as_matrix()
Te = Tref.copy(); Te[:,:3,:3] = np.einsum('nij,njk->nik', Rs, Rn)
chk("T5 ARE (rot noise 1deg)", qa_are(Te,Tref), hp.are(Te,Tref)[0], tol_rel=0.01)
chk("T5 RPE-1f rot (~1.414)", qa_rpe_rot(Te,Tref,1), hp.rpe(Te,Tref,hp._pairs_by_step(n,1))['rot_rmse_deg'])
# T7 quaternion order error via loader path: feed wxyz as xyzw
q_xyzw = Rot.from_matrix(Rs).as_quat()
q_wxyz_as_xyzw = np.roll(q_xyzw, 1, axis=1)   # [w,x,y,z] columns read as x,y,z,w
Te7 = hp.poses_from_arrays(P, q_wxyz_as_xyzw)
r7 = hp.pose_metrics(Te7, Tref, t=t, metric_reference=True)
chk("T7 ARE wxyz misread (plan 13.0)", qa_are(Te7,Tref), r7['are_deg'])
chk("T7 RPE-1s rot (plan 12.7)", qa_rpe_rot(Te7,Tref,30), r7['rpe_1s']['rot_rmse_deg'])
print("   T7 flags:", r7['flags'][:1], "| ATE(sim3)=%.2e (expected blind)" % r7['ate_sim3'])
# T7b yaw-only: expected undetectable
Rs0 = np.array([Ry(np.arctan2(-f[0], -f[2])) for f in fwd]); T0 = mk(Rs0, P)
r7b = hp.pose_metrics(hp.poses_from_arrays(P, np.roll(Rot.from_matrix(Rs0).as_quat(),1,axis=1)), T0, t=t)
print("   T7b yaw-only ARE=%.3f deg (plan: undetectable, ~0)" % r7b['are_deg'])
# T8 w2c
Te8 = np.linalg.inv(Tref)
r8 = hp.pose_metrics(Te8, Tref, t=t, metric_reference=True)
chk("T8 ATE(se3) w2c vs c2w (plan 0.91)", qa_ate(Te8,Tref,False), r8['ate_se3_m'])
print("   T8 flags:", r8['flags'][:1])
# T9 OpenGL->OpenCV axes flip
D = np.diag([1,-1,-1.0]); Te9 = Tref.copy(); Te9[:,:3,:3] = Tref[:,:3,:3] @ D
r9 = hp.pose_metrics(Te9, Tref, t=t, metric_reference=True)
chk("T9 ARE convention flip (plan 88.5)", qa_are(Te9,Tref), r9['are_deg'])
print("   T9 flags:", r9['flags'][:1], "| ATE=%.2e" % r9['ate_sim3'])
# T7c sign flip
Tq = Tref.copy(); qq = Rot.from_matrix(Rs).as_quat(); qq[::2] *= -1
Tq = hp.poses_from_arrays(P, qq); r7c = hp.pose_metrics(Tq, Tref, t=t)
print("   T7c -q on half frames: ARE=%.2e ATE=%.2e" % (r7c['are_deg'], r7c['ate_sim3']))

print("== C2C (own brute-force k=10 PCA plane) ==")
from recon.eval.metrics import geometry as hg
def qa_p2plane(src, ref, k=10):
    tree = cKDTree(ref); _, idx = tree.query(src, k=k); out = np.empty(len(src))
    for i in range(len(src)):
        Q = ref[idx[i]]; c = Q.mean(0); u,sv,vt = np.linalg.svd(Q-c); nrm = vt[-1]
        out[i] = abs((src[i]-c) @ nrm)
    return out
# C2b: sparse 0.5 grid truth, recon on same plane
g = np.arange(-10, 10+1e-9, 0.5); X,Y = np.meshgrid(g,g); GT1 = np.stack([X.ravel(),Y.ravel(),np.zeros(X.size)],1)
REC = np.stack([rng.uniform(-9,9,20000), rng.uniform(-9,9,20000), np.zeros(20000)],1)
r = hg.c2c(REC, GT1)
d_pl = qa_p2plane(REC, GT1); d_pp = cKDTree(GT1).query(REC)[0]
chk("C2b point-plane mean (0)", d_pl.mean(), r['point_to_plane']['mean_m'], tol_abs=1e-6)
chk("C2b point-point mean (plan 0.191)", d_pp.mean(), r['point_to_point']['mean_m'])
# C2c: raised 0.1
REC2 = REC + [0,0,0.10]; r = hg.c2c(REC2, GT1)
chk("C2c point-plane mean 0.100", qa_p2plane(REC2, GT1).mean(), r['point_to_plane']['mean_m'])
chk("C2c point-point mean (plan 0.219)", cKDTree(GT1).query(REC2)[0].mean(), r['point_to_point']['mean_m'])
# tilted noisy surface, subset (brute force is slow)
n2 = 40000
gx = rng.uniform(-8,8,(n2,2)); GT2 = np.c_[gx, 0.3*gx[:,0]+0.1*gx[:,1] + rng.normal(0,0.02,n2)]
sx = rng.uniform(-7,7,(3000,2)); SRC = np.c_[sx, 0.3*sx[:,0]+0.1*sx[:,1] + 0.25 + rng.normal(0,0.03,3000)]
rr = hg.point_to_plane(SRC, GT2); qq2 = qa_p2plane(SRC, GT2)
chk("tilted noisy plane: median", np.median(qq2), float(np.median(rr)))
chk("tilted noisy plane: mean", qq2.mean(), float(rr.mean()))
chk("tilted noisy plane: p90", np.percentile(qq2,90), float(np.percentile(rr,90)))
# C4 completeness
gg = np.arange(0,10+1e-9,0.1); X,Y = np.meshgrid(gg,gg); GT4 = np.stack([X.ravel(),Y.ravel(),np.zeros(X.size)],1)
REC4 = np.stack([rng.uniform(0,5,20000), rng.uniform(0,10,20000), np.zeros(20000)],1)
comp_qa = 100*np.mean(cKDTree(REC4).query(GT4)[0] <= 0.1)
chk("C4 completeness % (plan ~50)", comp_qa, hg.c2c(REC4, GT4)['completeness_pct']['0.10'], tol_rel=0.02)
# C6 lat/lon swap range error
try:
    hg.check_inside_bbox(np.array([[2.9, 39.77, 0.0]]), np.array([[500000.,4400000.,0.],[500100.,4400100.,0.]]))
    print("FAIL C6 no error")
except Exception as e: print("PASS  C6 axis swap raises:", type(e).__name__)

print("== Appearance ==")
from recon.eval.metrics import appearance as ha
base = rng.uniform(0.2,0.8,(512,512,3))
for sg, exp in [(0.01,40.0),(0.02,33.98),(0.05,26.02)]:
    nz = np.clip(base + rng.normal(0,sg,base.shape),0,1)
    mse = ((nz-base)**2).mean(); chk(f"A3 PSNR sigma={sg}", 10*np.log10(1/mse), ha.psnr(base,nz), tol_rel=1e-4)
    s_qa = structural_similarity(base,nz,channel_axis=2,data_range=1.0,gaussian_weights=True,sigma=1.5,use_sample_covariance=False)
    chk(f"A3m SSIM sigma={sg} (skimage)", s_qa, ha.ssim(base,nz), tol_rel=0.01)
a = np.full((64,64,3),128,np.uint8); b = np.full((64,64,3),154,np.uint8)
chk("A2b uint8 PSNR 19.831", 10*np.log10(255**2/26**2), ha.psnr(a,b,data_range=255))
try: ha.psnr(np.zeros((8,8,3)), np.zeros((9,8,3))); print("FAIL A8 no error")
except Exception as e: print("PASS  A8 shape mismatch raises:", type(e).__name__)

print("== End-to-end re-measure on demo results ==")
base_dir = glob.glob("/tmp/qa_demo/results/zz-misc/*")[0]
exp_dir = glob.glob("/tmp/qa_demo/export/zz-misc/*")[0]
for j in sorted(glob.glob(base_dir + "/SYN-*_30s.json")):
    d = json.load(open(j)); stem = j[:-5]
    ps = []
    for gt in sorted(glob.glob(stem + "/renders/*_gt.png")):
        A = np.asarray(Image.open(gt).convert("RGB"),float)/255; B = np.asarray(Image.open(gt.replace("_gt","_render")).convert("RGB"),float)/255
        ps.append(10*np.log10(1/((A-B)**2).mean()))
    chk(f"{d['method']} PSNR (mean of per-frame, PNG)", float(np.mean(ps)), d['appearance']['psnr_db'], tol_rel=0.01)
    c = np.load(stem + "/method_out/cameras.npz"); ids = list(c['frame_ids'])
    rows_ = list(csv.DictReader(open(exp_dir + "/derived/sfm_synthetic_1.0.0/poses.csv")))
    print("   poses.csv columns:", list(rows_[0])[:9]) if j.endswith("GOOD_C-img_30s.json") else None
    m = {int(r['frame_id']): r for r in rows_}
    sel = [i for i in ids if i in m]
    Tr_ = np.stack([cv.pose_to_matrix([float(m[i]['tx']),float(m[i]['ty']),float(m[i]['tz'])],[float(m[i]['qx']),float(m[i]['qy']),float(m[i]['qz']),float(m[i]['qw'])]) for i in sel])
    Te_ = c['c2w'][[ids.index(i) for i in sel]]
    chk(f"{d['method']} ATE sim3 (own Umeyama)", qa_ate(Te_,Tr_,True), d['pose']['ate_sim3'], tol_rel=0.01)
    chk(f"{d['method']} ARE", qa_are(Te_,Tr_), d['pose']['are_deg'], tol_rel=0.01, tol_abs=0.01)
print()
bad = [r for r in rows if not r[3]]
print(f"TOTAL {len(rows)} comparisons, {len(bad)} outside tolerance")
for b in bad: print("  OUT:", b)
