"""Tests for PDF generation in Exporter (using a fake strategy, low DPI for speed)."""
from __future__ import annotations

import re

import pytest
from PIL import Image

from mocks import CARD_BACK_PNG, CARD_PNG, IMAGES_DIR, FakeStrategy, deck
from src.exporter import Exporter, _source_bleed_mm, estimate_print_dpi
from src.models import DeckCard, ResolvedCard
from src.parser import parse_deck_file
from src.pdf import PdfWriter
from src.strategies.local import LocalStrategy

LOW_DPI = 50


def _page_count(pdf_path) -> int:
    return len(re.findall(rb"/Type\s*/Page(?!s)", pdf_path.read_bytes()))


def _export(strategy, tmp_path, cards):
    return Exporter(strategy, str(tmp_path), target_dpi=LOW_DPI).export_deck("deck", cards)


def test_single_sided_pdf(tmp_path):
    pdf = _export(FakeStrategy(), tmp_path, [DeckCard(quantity=4, name="Bolt")])

    assert pdf == tmp_path / "deck" / "deck.pdf"
    assert pdf.read_bytes().startswith(b"%PDF")
    assert _page_count(pdf) == 1


def test_ten_cards_need_two_pages(tmp_path):
    pdf = _export(FakeStrategy(), tmp_path, [DeckCard(quantity=10, name="Bolt")])
    assert _page_count(pdf) == 2  # 3x3 grid on A4


def test_duplicates_are_downloaded_once(tmp_path):
    strategy = FakeStrategy()
    _export(strategy, tmp_path, [
        DeckCard(quantity=2, name="Bolt"),
        DeckCard(quantity=1, name="Bolt", foil=True),
    ])
    assert strategy.calls == ["Bolt"]


def test_foil_cards_go_to_separate_pdf(tmp_path):
    _export(FakeStrategy(), tmp_path, [
        DeckCard(quantity=1, name="Bolt"),
        DeckCard(quantity=1, name="Shock", foil=True),
    ])
    assert (tmp_path / "deck" / "deck.pdf").exists()
    assert (tmp_path / "deck" / "foil_deck.pdf").exists()


def test_explicit_back_creates_front_and_back_pdfs(tmp_path):
    _export(FakeStrategy(), tmp_path, [DeckCard(quantity=2, name="Delver", back_name="Insectile")])

    front = tmp_path / "deck" / "front_deck.pdf"
    back = tmp_path / "deck" / "back_deck.pdf"
    assert front.exists() and back.exists()
    assert _page_count(front) == _page_count(back)
    assert not (tmp_path / "deck" / "deck.pdf").exists()


def test_merge_faces_puts_backs_in_a_sparse_back_pdf(tmp_path):
    cards = [DeckCard(quantity=3, name="Bolt"), DeckCard(quantity=2, name="Delver", back_name="Insectile")]
    exporter = Exporter(FakeStrategy(), str(tmp_path), target_dpi=LOW_DPI, merge_faces=True)
    resolved = exporter.resolve_images("deck", cards)

    paths = exporter.render_pdfs("deck", resolved)

    deck = tmp_path / "deck"
    assert paths == [deck / "deck.pdf", deck / "back_deck.pdf"]
    assert _page_count(deck / "deck.pdf") == 1  # 5 fronts, single and double sided together
    assert _page_count(deck / "back_deck.pdf") == 1
    assert not (deck / "front_deck.pdf").exists()


def test_merge_faces_without_double_sided_cards_changes_nothing(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), target_dpi=LOW_DPI, merge_faces=True)
    resolved = exporter.resolve_images("deck", [DeckCard(quantity=2, name="Bolt")])

    assert exporter.render_pdfs("deck", resolved) == [tmp_path / "deck" / "deck.pdf"]


def test_automatic_back_from_strategy(tmp_path):
    _export(FakeStrategy(backs={"Delver"}), tmp_path, [DeckCard(quantity=1, name="Delver")])
    assert (tmp_path / "deck" / "front_deck.pdf").exists()
    assert (tmp_path / "deck" / "back_deck.pdf").exists()


def test_front_only_card_skips_its_automatic_back(tmp_path):
    exporter = Exporter(FakeStrategy(backs={"Delver"}), str(tmp_path), target_dpi=LOW_DPI)
    cards = [DeckCard(quantity=1, name="Delver", front_only=True)]

    resolved = exporter.resolve_images("deck", cards)
    exporter.render_pdfs("deck", resolved)

    assert resolved[0].front_path is not None and resolved[0].back_path is None
    assert resolved[0].card.front_only
    assert (tmp_path / "deck" / "deck.pdf").exists()
    assert not (tmp_path / "deck" / "front_deck.pdf").exists()


def test_common_back_goes_behind_every_card(tmp_path):
    exporter = Exporter(
        FakeStrategy(backs={"Delver"}), str(tmp_path), target_dpi=LOW_DPI, default_back=CARD_BACK_PNG
    )
    cards = [
        DeckCard(quantity=2, name="Bolt"),
        DeckCard(quantity=1, name="Delver"),  # keeps its automatic back
        DeckCard(quantity=1, name="Shock", foil=True),
        DeckCard(quantity=1, name="Token", front_only=True),
    ]
    resolved = exporter.resolve_images("deck", cards)
    pdfs = exporter.render_pdfs("deck", resolved)

    deck_dir = tmp_path / "deck"
    assert [p.name for p in pdfs] == [
        "deck.pdf", "front_deck.pdf", "back_deck.pdf", "foil_front_deck.pdf", "foil_back_deck.pdf",
    ]
    assert exporter._back_of(resolved[0]) == CARD_BACK_PNG
    assert exporter._back_of(resolved[1]) == resolved[1].back_path != CARD_BACK_PNG
    assert exporter._back_of(resolved[3]) is None  # front-only stays in deck.pdf
    assert _page_count(deck_dir / "front_deck.pdf") == _page_count(deck_dir / "back_deck.pdf")


def test_common_back_does_not_replace_a_failed_own_back(tmp_path):
    exporter = Exporter(
        FakeStrategy(known={"Delver"}), str(tmp_path), target_dpi=LOW_DPI, default_back=CARD_BACK_PNG
    )
    resolved = exporter.resolve_images("deck", [DeckCard(quantity=1, name="Delver", back_name="Missing")])

    assert exporter._back_of(resolved[0]) is None


def test_failed_cards_are_skipped(tmp_path):
    pdf = _export(FakeStrategy(known={"Bolt"}), tmp_path, [
        DeckCard(quantity=1, name="Bolt"),
        DeckCard(quantity=1, name="Missing"),
    ])
    assert pdf.exists()


def test_nothing_to_render_raises(tmp_path):
    with pytest.raises(RuntimeError):
        _export(FakeStrategy(known=set()), tmp_path, [DeckCard(quantity=1, name="Missing")])


def test_existing_image_is_not_fetched_again(tmp_path):
    strategy = FakeStrategy()
    cards = [DeckCard(quantity=1, name="Bolt")]
    _export(strategy, tmp_path, cards)
    _export(strategy, tmp_path, cards)
    assert strategy.calls == ["Bolt"]


def test_local_fixture_deck_end_to_end(tmp_path):
    deck_name, cards = parse_deck_file(deck("local"))
    strategy = LocalStrategy(str(IMAGES_DIR))

    pdf = Exporter(strategy, str(tmp_path), target_dpi=LOW_DPI).export_deck(deck_name, cards)

    assert pdf == tmp_path / "local" / "local.pdf"
    assert _page_count(pdf) == 1


def test_resolve_images_keeps_failed_entries(tmp_path):
    exporter = Exporter(FakeStrategy(known={"Bolt"}), str(tmp_path), target_dpi=LOW_DPI)
    resolved = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Bolt"),
        DeckCard(quantity=1, name="Missing"),
    ])

    assert [r.card.name for r in resolved] == ["Bolt", "Missing"]
    assert resolved[0].front_path.exists()
    assert resolved[1].front_path is None
    assert not (tmp_path / "deck" / "deck.pdf").exists()  # nothing rendered yet


def test_resolve_images_reports_progress(tmp_path):
    calls = []
    Exporter(FakeStrategy(), str(tmp_path)).resolve_images(
        "deck",
        [DeckCard(quantity=1, name="Bolt"), DeckCard(quantity=1, name="Shock")],
        on_progress=lambda i, total, card: calls.append((i, total, card.name)),
    )
    assert calls == [(0, 2, "Bolt"), (1, 2, "Shock")]


def test_render_pdfs_returns_every_pdf(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), target_dpi=LOW_DPI)
    resolved = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Bolt"),
        DeckCard(quantity=1, name="Delver", back_name="Insectile"),
        DeckCard(quantity=1, name="Shock", foil=True),
    ])

    pdfs = exporter.render_pdfs("deck", resolved)

    assert [p.name for p in pdfs] == [
        "deck.pdf", "front_deck.pdf", "back_deck.pdf", "foil_deck.pdf",
    ]
    assert all(p.exists() for p in pdfs)


def test_render_pdfs_uses_edited_quantities(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path), target_dpi=LOW_DPI)
    resolved = exporter.resolve_images("deck", [DeckCard(quantity=1, name="Bolt")])
    edited = [resolved[0].model_copy(update={"card": resolved[0].card.model_copy(update={"quantity": 10})})]

    pdf = exporter.render_pdfs("deck", edited)[0]

    assert _page_count(pdf) == 2


def test_art_marker_does_not_leak_into_file_name(tmp_path):
    resolved = Exporter(FakeStrategy(), str(tmp_path)).resolve_images(
        "deck", [DeckCard(quantity=1, name="Bolt", art="2x2:117 showcase")]
    )
    assert resolved[0].front_path.name == "Bolt_2x2-117-showcase.png"


def test_star_printing_gets_its_own_file(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path))
    star, plain = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Sol Ring", art="sld:1512★"),
        DeckCard(quantity=1, name="Sol Ring", art="sld:1512"),
    ])
    assert star.front_path != plain.front_path


@pytest.mark.parametrize(
    ("size", "expected"),
    [((69, 94), 3.0), ((3264, 4440), 3.19), ((744, 1040), 0.0), ((63, 88), 0.0), ((100, 100), 0.0)],
)
def test_source_bleed_is_derived_from_the_aspect_ratio(tmp_path, size, expected):
    image = tmp_path / "card.png"
    Image.new("RGB", size).save(image)

    assert _source_bleed_mm(image) == pytest.approx(expected, abs=0.01)


def test_source_bleed_replaces_the_mirrored_bleed(tmp_path):
    image = tmp_path / "mpc.png"
    Image.new("RGB", (69, 94)).save(image)  # 63x88 mm card + 3 mm bleed per side
    exporter = Exporter(FakeStrategy(), str(tmp_path))
    geo = exporter._page_geometry()

    ops = exporter._card_ops(PdfWriter(), geo, image, 0, 0)

    assert ops.count(" Do Q") == 1  # no mirrored strips
    x = geo.start_x
    assert f"{x - geo.bleed:.4f}".rstrip("0") in ops  # clipped at the 1 mm bleed
    assert f"{x - 3 * 72 / 25.4:.4f}".rstrip("0") in ops  # image starts 3 mm before the trim


def test_plain_card_keeps_the_mirrored_bleed(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path))

    ops = exporter._card_ops(PdfWriter(), exporter._page_geometry(), CARD_PNG, 0, 0)

    assert ops.count(" Do Q") == 9  # 8 mirrored strips + the card


@pytest.mark.parametrize(("size", "expected"), [((3264, 4440), 1195), ((745, 1040), 300), ((63, 88), 25)])
def test_estimate_print_dpi_ignores_the_source_bleed(tmp_path, size, expected):
    image = tmp_path / "card.png"
    Image.new("RGB", size).save(image)

    assert estimate_print_dpi(image) == expected


def _mixed_exporter(tmp_path, default, others):
    return Exporter(
        default, str(tmp_path), target_dpi=LOW_DPI, strategy_factory=lambda tcg: others[tcg]
    )


def test_mixed_deck_uses_each_card_strategy(tmp_path):
    mtg, lorcana = FakeStrategy(), FakeStrategy()
    local = LocalStrategy(images_dir=str(IMAGES_DIR))
    exporter = _mixed_exporter(tmp_path, mtg, {"lorcana": lorcana, "local": local})
    cards = [
        DeckCard(quantity=1, name="Island"),
        DeckCard(quantity=1, name="Hades", tcg="lorcana"),
        DeckCard(quantity=3, name="Pikachu", tcg="local"),
    ]

    resolved = exporter.resolve_images("deck", cards)
    pdfs = exporter.render_pdfs("deck", resolved)

    assert (mtg.calls, lorcana.calls) == (["Island"], ["Hades"])
    assert all(r.front_path is not None for r in resolved)
    assert resolved[2].front_path.name == "local_Pikachu.png"
    assert [p.name for p in pdfs] == ["deck.pdf"]  # one sheet for every game
    assert _page_count(pdfs[0]) == 1


def test_same_name_in_two_games_gets_two_images(tmp_path):
    exporter = _mixed_exporter(tmp_path, FakeStrategy(), {"lorcana": FakeStrategy()})
    resolved = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Island"),
        DeckCard(quantity=1, name="Island", tcg="lorcana"),
    ])

    assert resolved[0].front_path != resolved[1].front_path


def test_unknown_game_fails_only_its_cards(tmp_path):
    def factory(tcg):
        raise ValueError(f"Unknown TCG strategy: {tcg}")

    exporter = Exporter(FakeStrategy(), str(tmp_path), strategy_factory=factory)
    resolved = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Island"),
        DeckCard(quantity=1, name="Hades", tcg="nope"),
    ])

    assert resolved[0].front_path is not None
    assert resolved[1].front_path is None


def test_file_art_is_copied_from_the_local_images_for_any_game(tmp_path):
    strategy = FakeStrategy(known=set())  # the deck's source finds nothing
    exporter = _mixed_exporter(
        tmp_path, strategy, {"local": LocalStrategy(images_dir=str(IMAGES_DIR))}
    )
    cards = [DeckCard(quantity=1, name="Bolt", art="file:Charizard.jpg", back_name="Shock", back_art="file:Pikachu.png")]

    resolved = exporter.resolve_images("deck", cards)[0]

    assert strategy.calls == []
    assert resolved.front_path.read_bytes() == (IMAGES_DIR / "Charizard.jpg").read_bytes()
    assert resolved.back_path.read_bytes() == (IMAGES_DIR / "Pikachu.png").read_bytes()
    assert resolved.card.art == "file:Charizard.jpg"  # never re-pinned


def test_file_art_front_keeps_the_automatic_back(tmp_path):
    exporter = _mixed_exporter(
        tmp_path, FakeStrategy(backs={"Delver"}), {"local": LocalStrategy(images_dir=str(IMAGES_DIR))}
    )

    resolved = exporter.resolve_images("deck", [DeckCard(quantity=1, name="Delver", art="file:Pikachu.png")])[0]

    assert resolved.back_path is not None and resolved.back_path.name == "Delver_back.png"


def test_saved_decklist_writes_game_sections(tmp_path):
    exporter = _mixed_exporter(tmp_path, FakeStrategy(), {"lorcana": FakeStrategy()})
    resolved = exporter.resolve_images("deck", [
        DeckCard(quantity=1, name="Island"),
        DeckCard(quantity=2, name="Hades", tcg="lorcana"),
    ])

    path = exporter.save_decklist("deck", resolved)

    assert path.read_text(encoding="utf-8") == "[fake]\n1 Island\n[lorcana]\n2 Hades\n"


def test_long_image_keys_are_shortened_with_a_hash():
    from src.exporter import MAX_IMAGE_KEY_LENGTH, _image_key

    name = "httpssteamusercontentaakamaihdnetugc2479868001961048427F0DCAA6991EDED8763 1"
    key = _image_key(name, "file:" + "x" * 70 + "-0123456789.png")

    assert len(key) == MAX_IMAGE_KEY_LENGTH and key.startswith("httpssteam")
    assert key != _image_key(name.replace(" 1", " 2"), "file:" + "x" * 70 + "-0123456789.png")
    assert _image_key("Lightning Bolt", "m21") == "Lightning_Bolt_m21"


def _tick_count(ops: str) -> int:
    return ops.count(" l")


def test_crop_marks_skip_empty_bottom_rows(tmp_path):
    exporter = Exporter(FakeStrategy(), str(tmp_path))
    geo = exporter._page_geometry()  # 3x3 on A4
    full = [(c, r) for r in range(geo.rows) for c in range(geo.cols)]

    # Full page: 2 vertical ticks per column edge (top + bottom) and
    # 2 horizontal ticks per row edge (left + right).
    assert _tick_count(exporter._crop_mark_ops(geo, full)) == 2 * 2 * geo.cols + 2 * 2 * geo.rows
    # Only the first row used: the empty rows below get no horizontal ticks.
    first_row = [(c, 0) for c in range(geo.cols)]
    assert _tick_count(exporter._crop_mark_ops(geo, first_row)) == 2 * 2 * geo.cols + 2 * 2
    assert exporter._crop_mark_ops(geo, []) == ""


def _media_boxes(pdf_path) -> list[tuple[float, float]]:
    return [
        (round(float(w)), round(float(h)))
        for w, h in re.findall(rb"/MediaBox \[0 0 ([\d.]+) ([\d.]+)\]", pdf_path.read_bytes())
    ]


def test_sheet_entries_print_one_image_per_page(tmp_path):
    wide = tmp_path / "realm.png"
    Image.new("RGB", (400, 100), "red").save(wide)
    resolved = [
        ResolvedCard(card=DeckCard(quantity=1, name="Bolt"), front_path=CARD_PNG),
        ResolvedCard(
            card=DeckCard(quantity=2, name="Realm", back_name="Back", sheet="realm"),
            front_path=wide,
            back_path=wide,
        ),
        ResolvedCard(card=DeckCard(quantity=1, name="Page", sheet="realm"), front_path=CARD_PNG),
    ]

    pdfs = Exporter(FakeStrategy(), str(tmp_path)).render_pdfs("deck", resolved)

    assert [p.name for p in pdfs] == ["deck.pdf", "realm_deck.pdf"]
    assert _page_count(pdfs[0]) == 1  # the sheet is not in the card grid
    # 2 copies x (front + back) on landscape A4, then the portrait page and
    # its blank back so duplex pairs stay aligned.
    assert _media_boxes(pdfs[1]) == [(842, 595)] * 4 + [(595, 842)] * 2


def test_sheets_ignore_the_common_back(tmp_path):
    resolved = [
        ResolvedCard(card=DeckCard(quantity=1, name="Guide", sheet="guide"), front_path=CARD_PNG),
    ]

    exporter = Exporter(FakeStrategy(), str(tmp_path), default_back=CARD_BACK_PNG)
    pdfs = exporter.render_pdfs("deck", resolved)

    assert [p.name for p in pdfs] == ["guide_deck.pdf"]
    assert _page_count(pdfs[0]) == 1


def test_strategies_can_expand_a_line(tmp_path):
    class Expanding(FakeStrategy):
        def expand_card(self, card):
            if card.name != "Box":
                return None
            return [DeckCard(quantity=2 * card.quantity, name="A"), DeckCard(quantity=1, name="B")]

    resolved = Exporter(Expanding(), str(tmp_path)).resolve_images(
        "deck", [DeckCard(quantity=2, name="Box"), DeckCard(quantity=1, name="C")]
    )

    assert [(r.card.name, r.card.quantity) for r in resolved] == [("A", 4), ("B", 1), ("C", 1)]
