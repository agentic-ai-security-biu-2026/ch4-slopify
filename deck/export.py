"""Export the deck to PDF: ``python deck/export.py [--appendix] [--out FILE] [--png DIR]``.

Puts the slides of ``deck.json``, in order, on one page each (1920 x 1080, animations off, notes
hidden) and prints them with a headless Chrome that uses its own temporary profile. It first
reports text that leaves its slide or card, or is under 28 px, and exits 1 if there is any.
Standard library only; ``--png``, one image per page to look at, also needs PyMuPDF. ``CHROME``
names the browser when it is not found by itself.
"""

import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

DECK = Path(__file__).resolve().parent
MAC_CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
CHROME_NAMES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
TIMEOUT_SECONDS = 120

PAGE_CSS = """
@page { size: 1920px 1080px; margin: 0 }
* { margin: 0; animation: none !important; print-color-adjust: exact;
    -webkit-print-color-adjust: exact }
html, body { width: 1920px }
body > section { width: 1920px; height: 1080px; overflow: hidden; box-sizing: border-box;
    position: relative; break-after: page; break-inside: avoid }
body > section:last-of-type { break-after: auto }
aside { display: none !important }
"""

# Writes one finding per line into the title, which --dump-dom then prints.
CHECK_JS = """
addEventListener('load', () => {
  const found = [];
  document.querySelectorAll('section').forEach(slide => {
    const page = slide.getBoundingClientRect();
    const note = slide.querySelector('.footnote');
    const floor = note ? note.getBoundingClientRect().top - 6 : page.bottom - 48;
    slide.querySelectorAll('*').forEach(el => {
      if (el.closest('aside, svg')) return;
      const box = el.getBoundingClientRect();
      if (!box.width) return;
      const say = what => found.push(`${slide.id}: ${what}: ${el.textContent.trim().slice(0, 50)}`);
      const inNote = note && note.contains(el);
      if (box.bottom > (inNote ? page.bottom - 48 : floor)) say('too low');
      if (box.right > page.right - 100) say('too wide');
      const own = [...el.childNodes].some(n => n.nodeType === 3 && n.data.trim());
      if (own && parseFloat(getComputedStyle(el).fontSize) < 28) say('too small');
      const card = el.parentElement.closest('.card, .term');
      const edge = card && card.getBoundingClientRect();
      if (edge && (box.bottom > edge.bottom - 8 || box.right > edge.right - 8)) say('leaves card');
    });
  });
  document.title = 'checked|' + found.join('|');
});
"""


def find_chrome() -> str:
    candidates = [os.environ.get("CHROME"), *map(shutil.which, CHROME_NAMES), MAC_CHROME]
    for path in candidates:
        if path and Path(path).exists():
            return path
    sys.exit("Chrome not found: set CHROME to its path")


def build_page(part: str, script: str = "") -> str:
    deck = json.loads((DECK / "deck.json").read_text(encoding="utf-8"))
    slides = [(DECK / "slides" / f"{s}.html").read_text(encoding="utf-8") for s in deck[part]]
    css = PAGE_CSS + (DECK / "deck.css").read_text(encoding="utf-8")
    return (
        f'<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{html.escape(deck['title'])}</title><style>{css}</style>"
        f"<script>{script}</script></head><body>{''.join(slides)}</body></html>"
    )


def run_chrome(chrome: str, work: Path, page: str, *args: str) -> str:
    source = work / "deck.html"
    source.write_text(page, encoding="utf-8")
    command = [chrome, "--headless=new", "--disable-gpu", "--no-first-run"]
    command += [f"--user-data-dir={work / 'profile'}", "--window-size=1920,1300", *args]
    done = subprocess.run(
        [*command, source.as_uri()], capture_output=True, text=True, timeout=TIMEOUT_SECONDS
    )
    if done.returncode != 0:
        sys.exit(f"Chrome failed ({done.returncode}): {done.stderr[-500:]}")
    return done.stdout


def layout_problems(chrome: str, work: Path, part: str) -> list[str]:
    dom = run_chrome(
        chrome, work, build_page(part, CHECK_JS), "--virtual-time-budget=3000", "--dump-dom"
    )
    title = re.search(r"<title>checked\|(.*?)</title>", dom, re.DOTALL)
    if title is None:
        sys.exit("the layout check did not run")
    return [html.unescape(line) for line in title[1].split("|") if line]


def write_pngs(pdf: Path, out_dir: Path) -> None:
    try:
        import fitz
    except ImportError:
        sys.exit("--png needs PyMuPDF (pip install pymupdf)")
    out_dir.mkdir(parents=True, exist_ok=True)
    for number, page in enumerate(fitz.open(pdf), 1):
        zoom = 1920 / page.rect.width
        page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).save(out_dir / f"{number:02d}.png")


def main() -> int:
    parser = argparse.ArgumentParser(description="Export the deck to PDF.")
    parser.add_argument("--appendix", action="store_true", help="export the appendix instead")
    parser.add_argument("--out", type=Path)
    parser.add_argument("--png", type=Path, metavar="DIR", help="also write one image per slide")
    args = parser.parse_args()
    part, name = ("appendix", "appendix") if args.appendix else ("order", "deck")
    chrome, out = find_chrome(), (args.out or DECK / f"clausewall-{name}.pdf").resolve()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        problems = layout_problems(chrome, work, part)
        out.unlink(missing_ok=True)  # never mistake an old export for this one
        run_chrome(
            chrome, work, build_page(part), "--no-pdf-header-footer", f"--print-to-pdf={out}"
        )
    if not out.exists():
        sys.exit("Chrome wrote no PDF")
    print(f"wrote {out}")
    for problem in problems:
        print(f"layout: {problem}", file=sys.stderr)
    if args.png:
        write_pngs(out, args.png)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
