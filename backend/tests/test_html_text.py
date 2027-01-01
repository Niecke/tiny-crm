"""HTML as text, for mail filing and research (#707)."""

import tracemalloc

from app.html_text import MAX_LINK_LENGTH, MAX_LINKS, html_to_text, read_page

BASE = "https://acme.example/de/"


def test_text_without_markup_scripts_or_title() -> None:
    html = "<title>T</title><script>x()</script><p>One\n two</p><div>Three</div>"

    assert html_to_text(html) == "One two\n\nThree"


def test_tel_and_mailto_values_are_part_of_the_text() -> None:
    page = read_page(
        '<p>Call <a href="tel:+43%201%2089193-0">us</a> or '
        '<a href="MAILTO:info@acp.at?subject=Hi">write</a></p>',
        BASE,
    )

    assert page.text.splitlines() == ["Call", "+43 1 89193-0", "us or", "info@acp.at", "write"]
    assert page.links == ()


def test_cells_of_a_page_are_apart_and_of_a_mail_as_before() -> None:
    html = "<table><tr><th>E-Mail</th><td>office@acme.at</td></tr></table>"

    assert read_page(html, BASE).text.split() == ["E-Mail", "office@acme.at"]
    assert html_to_text(html) == "E-Mailoffice@acme.at"


def test_title_and_links() -> None:
    page = read_page(
        "<title> ACME \n Imprint </title>"
        '<a href="impressum#top">Im<b>press</b>um</a>'
        '<a href="/kontakt"> Contact us </a>'
        '<a href="//other.example/x">Other</a>'
        '<a href="javascript:alert(1)">No</a><a href="">No</a><a>No</a>'
        "<svg><title>icon</title></svg>",
        BASE,
    )

    assert page.title == "ACME Imprint"
    assert page.links == (
        ("https://acme.example/de/impressum", "Impressum"),
        ("https://acme.example/kontakt", "Contact us"),
        ("https://other.example/x", "Other"),
    )


def test_broken_html_is_read_as_far_as_it_goes() -> None:
    page = read_page('</p><a href="http://[oops">x</a><a href="/a">open <p>end <<div', BASE)

    assert page.text.startswith("x")
    assert page.links[0][0] == "https://acme.example/a"


def test_links_are_resolved_against_the_first_base() -> None:
    html = (
        '<base target="_blank"><base href="/"><base href="/other/">'
        '<a href="impressum">Impressum</a>'
    )

    links = read_page(html, "https://acme.at/de/").links

    assert links == (("https://acme.at/impressum", "Impressum"),)


def test_links_and_the_base_are_limited() -> None:
    base = f'<base href="https://x.at/{"a" * 100_000}/">'
    many = "".join(f"<a href=y{n}>i</a>" for n in range(2000))
    html = base + many + f'<a href="/{"b" * MAX_LINK_LENGTH}">long</a>'

    tracemalloc.start()
    try:
        links = read_page(html, "https://acme.at/").links
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    # The long base is not used, and the memory stays near the page's own size.
    # The first and the last ones: a footer is not lost behind a long menu.
    kept = [*range(MAX_LINKS // 2), *range(2000 - MAX_LINKS // 2, 2000)]
    assert links == tuple((f"https://acme.at/y{n}", "i") for n in kept)
    assert peak < 10_000_000


def test_a_link_is_kept_once_and_never_to_the_page_itself() -> None:
    html = (
        '<a href="#top">Top</a><a href="/de/">Home</a>'
        '<a href="/impressum"><img></a><a href="/impressum#a">Impressum</a>'
        '<a href="/impressum">Legal</a>'
    )

    links = read_page(html, "https://acme.at/de/").links

    assert links == (("https://acme.at/impressum", "Impressum"),)
