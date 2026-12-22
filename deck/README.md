# Clausewall slides

Open [clausewall-deck.pdf](clausewall-deck.pdf): 9 slides, 16:9, one per page. Details that did not fit in
five minutes are in [clausewall-appendix.pdf](clausewall-appendix.pdf): 6 slides.

The source is beside it:

- `deck.json`: the title, the slide order and the appendix.
- `deck.css`: the shared styles (system fonts only, no network needed).
- `slides/<id>.html`: one 1920 × 1080 `<section>` per slide, with the speaker notes in its
  `<aside>`. These are fragments, not full pages: to view one in a browser, wrap it in a page
  that loads `deck.css` and hides `aside`.

After changing a slide, export the PDF again from the repo root:

```bash
python deck/export.py                  # writes deck/clausewall-deck.pdf
python deck/export.py --appendix       # writes deck/clausewall-appendix.pdf
python deck/export.py --png /tmp/deck  # also one image per slide (needs PyMuPDF)
```

It needs Chrome (`CHROME=/path/to/chrome` if it is not found) and reports text that leaves its
slide or card, or is under 28 px. The design is flat on purpose: Preview on macOS draws CSS shadows as hard grey
rectangles, so look at the result in Preview too.

Slopify is a fictional company. Numbers come from this repo: [README.md](../README.md),
[TRACE.md](../TRACE.md) and [docs/](../docs/).
