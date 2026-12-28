"""One file with everything inside, for opening without a server:  python3 live/app/build_single.py <out.html>"""

import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent


def build() -> str:
    page = (HERE / "index.html").read_text(encoding="utf-8")
    page = page.replace("<title>", '<meta name="live-draft" content="1">\n<title>', 1)  # one file has no server behind it: made-up data unless somebody enters an address
    page = page.replace('<link rel="stylesheet" href="style.css">', "<style>\n" + (HERE / "style.css").read_text(encoding="utf-8") + "</style>")
    return re.sub(r'<script src="([\w-]+\.js)"></script>', lambda m: "<script>\n" + (HERE / m[1]).read_text(encoding="utf-8").replace("</script", "<\\/script") + "</script>", page)


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(build(), encoding="utf-8")
    print(out, out.stat().st_size)
