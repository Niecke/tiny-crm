// letter.typ – DIN 5008 Form B business letter (window envelope C5, C6/5, DL),
// ported from niecke-it-consulting/typst/letter.typ.
//
// Data (JSON in sys.inputs.data, built by app/letter_pdf.py):
//   absender   sender (company settings and the letter owner's data)
//   empfaenger lines of the address block, the first is bold
//   datum, betreff
//   absaetze   body: a list of block nodes (see `blocks`)
//   gruss      closing: one block node
//   qr_url     string or none
//   datenschutz  privacy notice: a list of block nodes, or none
//
// Letter text is data only. A block is a dictionary the Python side built from
// a fixed set of node types; this file draws those and nothing else, and never
// calls eval. Text is passed to `text`/`raw` as a string, so it cannot be code.
#import "base.typ": *
#import "vendor/tiaoma/lib.typ": qrcode

#let inline(nodes) = for n in nodes {
  if n.t == "text" { n.v }
  else if n.t == "code" { raw(n.v) }
  else if n.t == "strong" { strong(inline(n.c)) }
  else if n.t == "em" { emph(inline(n.c)) }
  else if n.t == "br" { linebreak() }
  else if n.t == "link" { link(n.href, inline(n.c)) }
}

#let blocks(nodes) = for n in nodes {
  if n.t == "p" { par(inline(n.c)) }
  else if n.t == "h" { par(strong(inline(n.c))) }
  else if n.t == "ul" { list(..n.items.map(i => blocks(i))) }
  else if n.t == "ol" { enum(start: n.start, ..n.items.map(i => blocks(i))) }
  else if n.t == "quote" { quote(block: true, blocks(n.c)) }
  else if n.t == "code" { block(raw(n.v, block: true)) }
}

#let din-elements = {
  // Fold marks at 105 / 210 mm, hole mark at 148.5 mm
  let mark(y, len) = place(top + left, dx: 4mm, dy: y,
    line(length: len, stroke: 0.4pt + line-gray))
  mark(105mm, 5mm)
  mark(148.5mm, 7mm)
  mark(210mm, 5mm)
  // Return line in the window, 53 mm from the top
  baseline-at(20mm, 53mm, text(size: 7pt, fill: gray,
    [#absender.firma · #absender.adresse_zeile1 · #absender.ort_kurz]))
  letterhead()
}

#show: doc.with(
  title: data.betreff,
  margin: (x: 20mm, top: 58mm, bottom: 22mm),
  background: din-elements,
  footer-lines: (
    (
      absender.firma,
      if absender.firmeninhaber != none { "Inhaber: " + absender.firmeninhaber },
      absender.fn,
      absender.gericht,
      "GISA " + absender.gisa,
    ).filter(part => part != none).join(" · "),
    [#absender.adresse_zeile1, #absender.adresse_zeile2 · E-Mail: #absender.email · Web: #absender.web],
  ),
)

#show link: underline
#show regex("https?://[^\s]+"): underline
#set par(leading: lh(9.5pt, 14pt), spacing: 9pt)

// 0. Privacy notice: floats to the bottom of page 1, above the footer rule.
// It takes its own height from the text area, so text never runs into it.
#if data.datenschutz != none {
  place(bottom, float: true, clearance: 3mm,
    block(width: 100%, {
      set text(size: 6.5pt, fill: gray)
      set par(leading: lh(6.5pt, 8pt), spacing: lh(6.5pt, 8pt))
      blocks(data.datenschutz)
    }))
}

// 1. Address block
#block(spacing: 0pt, {
  set par(leading: lh(9.5pt, 13.5pt))
  let lines = data.empfaenger
  strong(lines.at(0))
  for l in lines.slice(1) { linebreak(); l }
})
#v(10mm)

// 2. Date
#align(right, text(size: 9pt, fill: gray, data.datum))
#v(4mm)

// 3. Subject
#block(above: 0pt, below: 13pt,
  par(leading: lh(11.5pt, 16pt), text(size: 11.5pt, weight: "bold", data.betreff)))

// 4. Body
#for p in data.absaetze { block(above: 0pt, below: 9pt, blocks((p,))) }
#v(3mm)

// 5. Greeting, signature and optional QR code
#let closing = block({
  blocks((data.gruss,))
  v(2 * 14pt - 9pt)
  strong(absender.inhaber)
  linebreak()
  text(size: 8pt, fill: gray, absender.rolle)
})
#if data.qr_url != none {
  grid(columns: (130mm, 40mm),
    closing,
    align(right, qrcode(data.qr_url, width: 27mm)),
  )
} else {
  closing
}
