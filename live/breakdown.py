"""Where the server's share of the latency goes (L-008): the same parts for the replay (``live.run``) and the network path (``live.net``).

=============  ==========================================================================================================
part           from -> to
=============  ==========================================================================================================
fill_wait      frame at the server -> the frame that makes its window due is there (0 for the newest frame of an update)
queue_wait     window due -> its call starts (the lane is busy; network: also putting frames in order and keyframe selection)
preprocess     input folder, JPEG decoding, resizing (replay: also keyframe selection)
infer          the model call. ``infer_split``: network / edge mask / rest, when the wrapper reports it
postprocess    points out of the model output, hand-over from the model's process (files)
map            alignment (Sim3), agreement filter, map update
other          bookkeeping after the map update (coverage, page snapshot), a model restart
publish        copy of the shown points + difference to the last message + packing
send_wait      network only: finished message waits for the phone to show the one before, event loop
=============  ==========================================================================================================

They add up to ``server`` exactly. In the replay ``latency_s`` (used since L-001) = queue_wait + preprocess + infer + postprocess
+ map (+ a restart); ``server`` also holds bookkeeping and publish, which the network path always contained: its three legs
``server_wait`` + ``server_process`` + ``server_send_wait``. The replay's lane is only busy for ``latency_s`` minus the queue.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

PARTS = ("fill_wait", "queue_wait", "preprocess", "infer", "postprocess", "map", "other", "publish", "send_wait")
KO = {"fill_wait": "창 채우기 대기", "queue_wait": "대기열", "preprocess": "전처리·디코드", "infer": "모델 추론", "postprocess": "후처리·전달",
      "map": "정렬·지도", "other": "기록", "publish": "내보내기", "send_wait": "전송 대기", "server": "서버 구간"}


def compute_parts(stages: dict, keyframe: bool = True) -> dict:
    """Stage seconds of one call (``live.telemetry.STAGES``) -> parts."""
    g = lambda *k: float(sum(stages.get(x) or 0.0 for x in k))  # noqa: E731
    return {"preprocess": g("stage", "preprocess", *(["keyframe"] if keyframe else [])), "infer": g("infer"), "postprocess": g("postprocess", "overhead"),
            "map": g("align", "map"), "other": g("load")}


def stats(v) -> Optional[dict]:
    a = np.asarray([x for x in v if x is not None], float)
    return None if not len(a) else {"n": int(len(a)), "median": float(np.median(a)), "p90": float(np.quantile(a, 0.9)), "mean": float(a.mean())}


def summary(rows: list) -> Optional[dict]:
    """rows of {part: s} -> per part and for their sum: n, median, p90, mean. Only the means add up."""
    if not rows:
        return None
    return {**{k: stats([r.get(k) or 0.0 for r in rows]) for k in PARTS}, "server": stats([sum(r.get(k) or 0.0 for k in PARTS) for r in rows])}


def _infer_split(timings: list) -> Optional[dict]:
    t = [x for x in timings if "infer_forward" in x]
    if not t:
        return None
    return {"forward": stats([x["infer_forward"] for x in t]), "mask": stats([x.get("infer_mask") for x in t]),
            "rest": stats([max(0.0, x["infer"] - x["infer_forward"] - x.get("infer_mask", 0.0)) for x in t]),
            "note": "rest = image upload + upstream post-processing (upstream's edge mask on the CPU unless a mask switch is on)"}


def of_run(st) -> dict:
    """The replay's breakdown from a finished ``LiveState``. The end-of-stream call is left out: nobody waits for a full window there."""
    newest, every, shown = [], [], []  # shown: (time on the clock, [(frame, latency)]) of every event that puts points on a screen
    ok = [w for w in st.windows if w.get("status") == "OK" and w.get("new_frames")]
    use = [w for w in ok if not w.get("flush")]
    for w in use:
        t, pub = w["telemetry"], (w.get("publish") or {}).get("s", 0.0)
        p = {"queue_wait": t["queue_wait_s"], **compute_parts(t["stages_s"]), "publish": pub}
        p["other"] += w.get("book_s") or 0.0
        newest.append({"fill_wait": 0.0, **p})
        every += [{"fill_wait": f, **p} for f in w["fill_wait_s"]]
        s = sum(p.values())
        shown.append((t["ready_v"], [(f, x + s) for f, x in zip(w["new_frames"], w["fill_wait_s"])]))
    pv = [r for r in st.previews if r["status"] == "OK"]
    for r in pv:
        s = r["latency_s"] + (r.get("publish") or {}).get("s", 0.0)
        shown.append((r["ready_v"], [(f, x + s) for f, x in zip(r["new_frames"], r["fill_wait_s"]) if f in r["shown_frames"]]))
    first, first_newest = {}, []
    for _, fr in sorted(shown, key=lambda x: x[0]):
        fresh = [(f, x) for f, x in fr if f not in first]
        first.update(fresh)
        if fresh:
            first_newest.append(max(fresh)[1])
    pubs = [w["publish"] for w in use if w.get("publish")]
    return {"unit": "s", "clock": "replay: virtual lane + times measured on this machine", "parts": list(PARTS), "newest_frame": summary(newest), "all_keyframes": summary(every),
            "infer_split": _infer_split([w["timing_s"] for w in use]),
            "previews": summary([{"queue_wait": r["queue_wait_s"], **compute_parts(r["stages_s"]), "publish": (r.get("publish") or {}).get("s", 0.0)} for r in pv]),
            "first_points": {"newest_frame": stats(first_newest), "all_keyframes": stats(first.values()),
                             "note": "server seconds until a keyframe's points are first sent, provisional or confirmed"},
            "message": {"points": stats([p["points"] for p in pubs]), "bytes": stats([p["bytes"] for p in pubs]),
                        "preview_bytes": stats([r["publish"]["bytes"] for r in pv if r.get("publish")])},
            "n_updates": len(use), "left_out": len(st.windows) - len(use), "skipped_keyframes": st.late.get("n_keyframes_dropped", 0)}


def table_html(b: dict) -> str:
    """One table for a page: medians and 90 % values in seconds."""
    f = lambda d: "–" if not d else f"{d['median']:.2f} / {d['p90']:.2f}"  # noqa: E731
    a, e, p = b.get("newest_frame") or {}, b.get("all_keyframes") or {}, b.get("previews")
    rows = "".join(f"<tr><td>{KO[k]}</td><td>{f(a.get(k))}</td><td>{f(e.get(k))}</td>" + (f"<td>{f(p.get(k))}</td>" if p else "") + "</tr>"
                   for k in (*PARTS, "server") if a.get(k) and (k in ("server", "infer") or a[k]["p90"] > 0 or e[k]["p90"] > 0 or (p and p[k]["p90"] > 0)))
    return (f"<table><tr><td>구간</td><td>가장 새 프레임</td><td>모든 키프레임</td>{'<td>미리보기 호출</td>' if p else ''}</tr>{rows}</table>")
