# Clausewall slides

Open [clausewall-deck.pdf](clausewall-deck.pdf): 14 slides, 16:9, one per page.

The source is beside it:

- `deck.json`: the title and the slide order.
- `deck.css`: the shared styles (system fonts only, no network needed).
- `slides/<id>.html`: one 1920 × 1080 `<section>` per slide, with the speaker notes in its
  `<aside>`. These are fragments, not full pages: to view one in a browser, wrap it in a page
  that loads `deck.css` and hides `aside`.

After changing a slide, export the PDF again (the slides in `deck.json` order in one page,
printed at 1920 × 1080 with the animations off).

Slopify is a fictional company. Numbers come from this repo: [README.md](../README.md),
[TRACE.md](../TRACE.md) and [docs/](../docs/).
