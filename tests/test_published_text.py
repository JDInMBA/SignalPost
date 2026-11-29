"""What reaches the envelope as the company's own words.

The description family is one of the few places this agent publishes text it did
not copy from a register, so the text has to survive the trip intact and has to
belong to the company it is filed under.
"""
from __future__ import annotations

from signalpost.normalize import looks_like_address, name_tokens, normalise_text
from signalpost.sources.website import _decode, _names_the_company, _title_of


def test_a_title_is_published_as_the_page_writes_it():
    """Routing a published title through the lower-casing matcher turned every
    company's own title into mangled text with the escaping left in."""
    assert _title_of("<title>F&aelig;r &ndash; F&aelig;r</title>") == "Fær – Fær"
    assert _title_of(
        "<title>Profilering, skilt &amp; bildekor Drammen | Reprofil AS</title>"
    ) == "Profilering, skilt & bildekor Drammen | Reprofil AS"
    assert _title_of("<title>  S&oslash;vik &amp;  Sk&aring;ravik AS </title>") == (
        "Søvik & Skåravik AS")
    assert _title_of("<p>no title here</p>") is None


def test_a_meta_description_is_decoded_before_it_is_published():
    assert _decode("Vi er spesialister p&aring; dekk.&nbsp;Kom innom") == (
        "Vi er spesialister på dekk. Kom innom")


def test_an_entity_encoded_name_still_matches_its_own_site():
    """A page that writes its own name as `S&oslash;vik` does not contain the
    token `søvik` until the entity is resolved, so the identity check was
    failing on exactly the Norwegian names it most needed to read."""
    page = "<h1>S&oslash;vik &amp; Sk&aring;ravik AS</h1><p>Entrepren&oslash;r</p>"
    blob = normalise_text(page)
    assert "søvik" in blob and "skåravik" in blob
    assert _names_the_company(page, "SØVIK & SKÅRAVIK AS", "810034882",
                              "sovikskaravik.no")


def test_an_address_shaped_name_does_not_adopt_the_page_that_lists_it():
    """A company named after a building proves nothing by appearing on a page:
    the page is quoting an address. AS FRIDTJOF NANSENS PLASS 6 took its
    landlord's homepage this way and published the group's description - a
    different legal name, three business areas - as its own activity."""
    assert looks_like_address("AS FRIDTJOF NANSENS PLASS 6")
    landlord = ("<h1>Andvord Eiendom</h1>"
                "<p>AndvordGruppen AS forvalter Fridtjof Nansens plass 6 i Oslo.</p>")
    assert _names_the_company(landlord, "AS FRIDTJOF NANSENS PLASS 6",
                              "810034882", "andvordeiendom.no") is False

    # The organisation number remains proof, so a page that identifies the
    # company by number is unaffected by the guard.
    assert _names_the_company("<p>Org.nr. 810 034 882</p>",
                              "AS FRIDTJOF NANSENS PLASS 6", "810034882",
                              "andvordeiendom.no") is True


def test_a_name_that_is_not_address_shaped_still_matches_normally():
    assert not looks_like_address("BUSKERUD VENTILASJON AS")
    assert name_tokens("BUSKERUD VENTILASJON AS") == ["buskerud", "ventilasjon"]
    assert _names_the_company("<title>Buskerud Ventilasjon</title>",
                              "BUSKERUD VENTILASJON AS", "810034882",
                              "buskerudventilasjon.no")


def test_a_group_site_is_still_refused_for_a_member_company():
    """The original case the check exists for, which must keep working."""
    assert _names_the_company("<title>Thon Eiendom</title>", "THON SENTER BERGEN AS",
                              "810034882", "thon.no") is False
