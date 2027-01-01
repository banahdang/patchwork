"""The front end as a folder for a plain static host (Netlify and the like): no server behind it, the live server is joined by its connection code.

    python3 live/app/build_static.py <folder> [--engine 'https://*.trycloudflare.com' ...]

Puts nothing anywhere: it only writes the folder (a new one, or one it made before). ``_headers`` holds the security headers of live/net/server.py plus: which addresses the
page may talk to (``--engine``), not in a frame, not for search engines.
The live server must be started with ``LIVE_ORIGINS=<address of this page>``, or only the live connection works, not the result files (live/net/README.md).
"""

import argparse
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ENGINES = ("https://*.trycloudflare.com",)  # the quick tunnels of live.net.serve: a new name every time
ENGINE_RE = re.compile(r"https://(\*\.)?[a-z0-9]([a-z0-9.-]*[a-z0-9])?(:\d{1,5})?|http://(127\.0\.0\.1|localhost):\d{1,5}")
MARK = ".patchwork-live-static"


def headers(engines) -> str:
    ask = " ".join(f"{e} {re.sub('^http', 'ws', e)}" for e in engines)
    return "\n".join(["/*", *("  " + x for x in (
        f"Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob: mediastream:; connect-src 'self' {ask}; "
        "object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
        "Permissions-Policy: camera=(self), geolocation=(self), microphone=()", "Referrer-Policy: no-referrer", "X-Content-Type-Options: nosniff", "X-Frame-Options: DENY",
        "X-Robots-Tag: noindex, nofollow, noarchive", "Cache-Control: no-cache"))]) + "\n"


def build(out: Path, engines=ENGINES) -> list:
    for e in engines:
        if not ENGINE_RE.fullmatch(e):
            raise ValueError(f"--engine: {e!r} is not an address like https://name.example or https://*.name.example")
    if out.exists() and any(out.iterdir()) and not (out / MARK).is_file():
        raise ValueError(f"{out} has other files in it: give a new folder")
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    page = (HERE / "index.html").read_text(encoding="utf-8")
    page = page.replace("<title>", '<meta name="live-fixed" content="1">\n<meta name="robots" content="noindex, nofollow">\n'
                        '<meta name="apple-mobile-web-app-capable" content="yes">\n<meta name="apple-mobile-web-app-title" content="3D 시험">\n<title>', 1)
    (out / "index.html").write_text(page, encoding="utf-8")
    for name in ["style.css", *re.findall(r'<script src="([\w-]+\.js)"></script>', page)]:
        shutil.copyfile(HERE / name, out / name)
    (out / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (out / "_headers").write_text(headers(engines), encoding="utf-8")
    (out / MARK).write_text("made by live/app/build_static.py\n", encoding="utf-8")
    return sorted(p.name for p in out.iterdir())


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--engine", action="append", help="an address the page may join; may begin with *. ; more than one: repeat. Default: " + ", ".join(ENGINES))
    a = ap.parse_args()
    try:
        print("\n".join(build(a.out, tuple(a.engine or ENGINES))))
    except ValueError as exc:
        sys.exit(str(exc))
