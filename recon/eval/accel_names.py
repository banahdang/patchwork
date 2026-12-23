"""Names of the MapAnything speed switches (L-008), standard library only: job scripts check them before anything is installed.
What each one does: ``recon.eval.methods.accel``."""

from __future__ import annotations

SWITCHES = ("prep", "mask_threads", "mask_gpu", "direct", "fp16", "channels_last", "compile")
GROUPS = {"fast": ("prep", "mask_gpu", "direct"), "safe": ("prep", "mask_threads")}


def parse(text: str | None) -> tuple:
    """"fast+compile" -> the switches in a fixed order. ValueError for unknown or contradicting ones."""
    on = set()
    for p in (text or "").strip().split("+"):
        if not p:
            continue
        if p not in GROUPS and p not in SWITCHES:
            raise ValueError(f"unknown speed switch {p!r}; known: {', '.join((*SWITCHES, *GROUPS))}")
        on |= set(GROUPS.get(p, (p,)))
    if {"mask_threads", "mask_gpu"} <= on:
        raise ValueError("mask_threads and mask_gpu exclude each other")
    return tuple(s for s in SWITCHES if s in on)


def canonical(text: str | None) -> str:
    return "+".join(parse(text))
