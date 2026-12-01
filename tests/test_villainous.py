"""Tests for VillainousStrategy with the fandom MediaWiki API mocked from fixture JSON."""
from __future__ import annotations

from mocks import CARD_PNG, FakeResponse, FakeSession, deck, image_response, response_json
from src.exporter import Exporter
from src.models import DeckCard
from src.parser import parse_deck_file, parse_deck_text
from src.strategies.villainous import (
    VillainousStrategy,
    VillainPage,
    _ImageInfo,
    parse_villain_page,
)

DOOF = "Dr. Doofenshmirtz"
VILLAIN_BACK = "DoofVillainBack.png"
FATE_BACK = "DoofFateBack.png"


def _routes(**extra):
    return {
        "action=parse": FakeResponse(json_data=response_json("villainous_doofenshmirtz.json")),
        "prop=imageinfo": FakeResponse(json_data=response_json("villainous_imageinfo.json")),
        "static.wikia.nocookie.net": image_response(),
        **extra,
    }


def _strategy(routes=None):
    strategy = VillainousStrategy()
    strategy._session = FakeSession(_routes() if routes is None else routes)
    return strategy


def _wikitext() -> str:
    return response_json("villainous_doofenshmirtz.json")["parse"]["wikitext"]


# --- Page parsing ----------------------------------------------------------


def test_fixture_page_is_classified_by_section():
    page = parse_villain_page(_wikitext())

    villain, fate = page.decks
    assert (villain.name, villain.back) == ("villain", VILLAIN_BACK)
    assert villain.cards[:3] == [
        ("Trap (Dr Doofenshmirtz).png", 4),
        ("Completely Expected.png", 3),
        ("Ruler of the Tri-State-Area.png", 3),
    ]
    assert sum(q for _, q in villain.cards) == 30
    assert (fate.name, fate.back) == ("fate", FATE_BACK)
    assert sum(q for _, q in fate.cards) == 15
    assert page.realm == ["Doofenshmirtz Realm Front.png"]
    assert page.realm_backs == ["Doofenshmirtz Realm Back.png"]
    assert page.guide == [f"Doof Villain Guide-{n}.png" for n in range(1, 7)]
    assert page.other == ["Doof selector.png"]


def test_parser_handles_layout_variants():
    wikitext = "\n".join([
        "[[File:Selector.png|thumb]] [[File:Quote.ogg]]",
        "==[https://example.org/wiki/Domain Domain]==",
        "[[File:Mover.png|thumb|The [https://x.org mover].]]",
        "[[File:Galactus Realm.png|800px]]",
        "=== Control Panel ===",
        "[[File:Panel.png]]",
        "== Thanos's Villain Deck ==",
        "[[File:Card art.png|thumb|The Villain deck card back.]]",
        "=== Card Gallery ===",
        "==== 2 Copies: ====",
        "[[File:Snap.png]]",
        "===== 1 Copy: =====",
        "== [[File:Gauntlet.png|200px]] [[File:Snap.png]] ==",
        "== [[Anomaly|Anomaly deck]] ==",
        "[[File:Anomaly Back.png|thumb]]",
        "===Card Gallery===",
        "[[File:Ghosts.png]]",
        "== Guide ==",
        "[[File:Selector.png]][[File:Page 1.png]]",
    ])

    page = parse_villain_page(wikitext)

    villain, anomaly = page.decks
    assert villain.back == "Card art.png"  # 'back' in the caption
    assert villain.cards == [("Snap.png", 2), ("Gauntlet.png", 1)]  # repeat dropped
    assert (anomaly.name, anomaly.back) == ("anomaly", "Anomaly Back.png")
    assert anomaly.cards == [("Ghosts.png", 1)]
    assert (page.realm, page.realm_backs) == (["Galactus Realm.png"], [])
    assert page.guide == ["Selector.png", "Page 1.png"]
    assert page.other == ["Mover.png", "Panel.png"]  # audio skipped, guide wins


# --- Expansion --------------------------------------------------------------


def test_villain_line_expands_into_its_whole_box():
    strategy = _strategy()

    entries = strategy.expand_card(DeckCard(quantity=1, name=DOOF))

    cards = [e for e in entries if e.sheet is None]
    assert cards[0] == DeckCard(
        quantity=4, name="Trap (Dr Doofenshmirtz).png", back_name=VILLAIN_BACK
    )
    assert sum(e.quantity for e in cards if e.back_name == VILLAIN_BACK) == 30
    assert sum(e.quantity for e in cards if e.back_name == FATE_BACK) == 15
    assert [e for e in entries if e.sheet == "realm"] == [
        DeckCard(
            quantity=1,
            name="Doofenshmirtz Realm Front.png",
            back_name="Doofenshmirtz Realm Back.png",
            sheet="realm",
        )
    ]
    assert len([e for e in entries if e.sheet == "guide"]) == 6
    # The square selector portrait is not card-shaped: printed as a page.
    assert [e.name for e in entries if e.sheet == "other"] == ["Doof selector.png"]
    # One page read plus one batched imageinfo request for every file.
    calls = strategy._session.calls
    assert sum("action=parse" in c for c in calls) == 1
    assert sum("prop=imageinfo" in c for c in calls) == 1


def test_villain_quantity_multiplies_every_entry():
    entries = _strategy().expand_card(DeckCard(quantity=2, name=DOOF, tcg="villainous"))

    assert entries[0].quantity == 8
    assert all(e.tcg == "villainous" for e in entries)
    assert next(e for e in entries if e.sheet == "realm").quantity == 2


def test_card_shaped_extra_images_become_cards():
    strategy = _strategy({})
    strategy._images = {
        "Special.png": _ImageInfo("u1", 750, 1050),
        "Token.png": _ImageInfo("u2", 500, 500),
    }
    page = VillainPage(other=["Special.png", "Token.png", "Missing.png"])

    entries = strategy._page_entries(DeckCard(quantity=1, name=DOOF), page)

    assert entries == [
        DeckCard(quantity=1, name="Special.png"),
        DeckCard(quantity=1, name="Token.png", sheet="other"),
    ]


def test_file_lines_and_unknown_pages_are_not_expanded():
    strategy = _strategy({
        "action=parse": FakeResponse(
            json_data={"error": {"code": "missingtitle", "info": "nope"}}
        ),
    })

    assert strategy.expand_card(DeckCard(quantity=1, name="Behold.png")) is None
    assert strategy.expand_card(DeckCard(quantity=1, name="Nobody")) is None
    # Only the unknown page was looked up; the file line made no request.
    assert len(strategy._session.calls) == 1
    assert "page=Nobody" in strategy._session.calls[0]


# --- Image download ---------------------------------------------------------


def test_fetches_a_wiki_file_at_its_original_url(tmp_path):
    strategy = _strategy()
    out = tmp_path / "behold.png"

    assert strategy.fetch_card_image("Behold.png", str(out))
    assert out.read_bytes() == CARD_PNG.read_bytes()
    assert any("images/c/cf/Behold.png" in c for c in strategy._session.calls)


def test_prefetch_looks_up_every_file_in_one_request(tmp_path):
    strategy = _strategy()
    cards = parse_deck_text("2 Behold.png / DoofVillainBack.png\n1 Carl.png / DoofFateBack.png")

    strategy.prefetch(cards)
    for name in ("Behold.png", "File:Carl.png", "DoofFateBack.png"):
        assert strategy.fetch_card_image(name, str(tmp_path / "x.png"))

    assert sum("prop=imageinfo" in c for c in strategy._session.calls) == 1


def test_missing_or_invalid_names_fail(tmp_path):
    strategy = _strategy({
        "prop=imageinfo": FakeResponse(
            json_data={"query": {"pages": [{"title": "File:Nope.png", "missing": True}]}}
        ),
    })

    assert not strategy.fetch_card_image("Nope.png", str(tmp_path / "n.png"))
    assert not strategy.fetch_card_image("Some Villain", str(tmp_path / "v.png"))


# --- End to end -------------------------------------------------------------


def test_fixture_deck_exports_cards_realm_guide_and_extras(tmp_path):
    _, cards = parse_deck_file(deck("villainous"))
    exporter = Exporter(_strategy(), str(tmp_path), target_dpi=50)

    resolved = exporter.resolve_images("doof", cards)
    exporter.save_decklist("doof", resolved)
    pdfs = exporter.render_pdfs("doof", resolved)

    assert [p.name for p in pdfs] == [
        "front_doof.pdf",
        "back_doof.pdf",
        "realm_doof.pdf",
        "guide_doof.pdf",
        "other_doof.pdf",
    ]
    saved = (tmp_path / "doof" / "doof.txt").read_text(encoding="utf-8")
    assert saved.startswith("[villainous]\n4 Trap (Dr Doofenshmirtz).png / DoofVillainBack.png\n")
    assert (
        "[villainous:realm]\n"
        "1 Doofenshmirtz Realm Front.png / Doofenshmirtz Realm Back.png\n"
    ) in saved
    assert "[villainous:guide]\n1 Doof Villain Guide-1.png\n" in saved
    assert saved.endswith("[villainous:other]\n1 Doof selector.png\n")
    # The pinned decklist reproduces the deck without reading the villain page.
    def faces(card):
        return card.quantity, card.name, card.back_name, card.sheet

    assert [faces(c) for c in parse_deck_text(saved)] == [faces(r.card) for r in resolved]
