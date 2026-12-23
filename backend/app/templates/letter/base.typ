// base.typ – the look of the letter, ported from niecke-it-consulting/typst.
// Page setup, fonts, colours, letterhead and footer. The sender is not read
// from a file: it comes in the input data (`absender`), set from the company
// settings and the user's own data, so no sender data lives in this repository.

#let data = json(bytes(sys.inputs.data))
#let absender = data.absender

// ── Colours ────────────────────────────────────────────────────────────────
#let ink = rgb("#111111")
#let gray = rgb("#555555")
#let line-gray = rgb("#C0C0C0")
#let grid-gray = rgb("#CCCCCC")
#let tint-gray = rgb("#F2F2F2")

// ── Fonts (vendored in fonts/) ────────────────────────────
#let body-font = "Carlito"
#let mono-font = "Liberation Mono"

#let page-width = 210mm
#let page-height = 297mm

// Paragraph leading that gives a baseline-to-baseline distance `baseline`
// for text of `size`. doc() sets the text edges to 0.8em / -0.2em, so every
// line box is exactly 1em high whatever the font.
#let lh(size, baseline) = baseline - size

// Place `body` so that its (first) baseline sits `y` below the top edge of the
// surrounding container and `x` from its left (or right) edge.
#let baseline-at(x, y, body, side: left) = place(
  top + side,
  dx: if side == right { -x } else { x },
  dy: y,
  text(top-edge: "baseline", bottom-edge: "baseline", body),
)

// Same, measured from the bottom edge of the page (use in page background).
#let baseline-from-bottom(x, y, body, side: left) = baseline-at(x, page-height - y, body, side: side)

// ── Letterhead: wordmark top right plus tagline ────────────────────────────
#let letterhead(x: 20mm) = {
  baseline-at(x, page-height - 277mm, side: right,
    text(font: body-font, weight: "bold", size: 12pt, fill: ink, absender.firma))
  baseline-at(x, page-height - 272mm, side: right,
    text(font: body-font, size: 8pt, fill: gray, absender.tagline))
}

// ── Footer: rule at 18 mm, two 7 pt lines at 13.5 / 10 mm, optional right text
#let page-number-text(mode) = {
  if mode == "x" {
    context [Seite #counter(page).display()]
  } else if mode == "x von y" {
    context [Seite #counter(page).display() von #counter(page).final().first()]
  } else { none }
}

#let std-footer(lines, x: 20mm, rule-color: ink, rule-width: 0.5pt, right-text: none) = {
  place(top + left, dx: x, dy: page-height - 18mm,
    line(length: page-width - 2 * x, stroke: rule-width + rule-color))
  let ys = (13.5mm, 10mm)
  for (i, l) in lines.enumerate() {
    baseline-from-bottom(x, ys.at(i), text(font: body-font, size: 7pt, fill: gray, l))
  }
  if right-text != none {
    baseline-from-bottom(x, 13.5mm, side: right,
      text(font: body-font, size: 7pt, fill: gray, right-text))
  }
}

// ── Document setup ─────────────────────────────────────────────────────────
// footer: auto draws the standard footer from footer-lines; pass content to
// draw your own, or none for no footer.
#let doc(
  title: none,
  margin: (x: 20mm, top: 20mm, bottom: 26mm),
  footer-lines: (),
  footer-rule-color: ink,
  footer-rule-width: 0.5pt,
  page-numbers: none,
  footer: auto,
  background: none,
  body,
) = {
  set document(title: title, author: absender.inhaber)
  set page(
    paper: "a4",
    margin: margin,
    background: {
      background
      if footer == auto {
        std-footer(footer-lines, rule-color: footer-rule-color,
          rule-width: footer-rule-width, right-text: page-number-text(page-numbers))
      } else {
        footer
      }
    },
  )
  set text(font: body-font, size: 9.5pt, fill: ink, lang: "de",
    top-edge: 0.8em, bottom-edge: -0.2em)
  set par(leading: lh(9.5pt, 13pt), spacing: lh(9.5pt, 13pt))
  show raw: set text(font: mono-font)
  body
}
