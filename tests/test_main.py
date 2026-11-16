"""Tests for the command-line entry point (offline: local strategy only)."""
from __future__ import annotations

from mocks import CARD_BACK_PNG, IMAGES_DIR
from src.main import main


def _run(tmp_path, text: str, tcg: str = "local", *extra: str) -> int:
    deck_file = tmp_path / "mixed.txt"
    deck_file.write_text(text, encoding="utf-8")
    return main([
        "--input", str(deck_file), "--tcg", tcg, "--output", str(tmp_path / "out"),
        "--local-dir", str(IMAGES_DIR), "--dpi", "50", *extra,
    ])


def test_section_games_are_fetched_by_their_strategy(tmp_path):
    # '[local]' inside a Pokémon deck: no network needed for these lines.
    code = _run(tmp_path, "[local]\n2 Pikachu\n1 Charizard\n", tcg="pokemon")

    assert code == 0
    assert (tmp_path / "out" / "pokemon" / "mixed" / "mixed.pdf").exists()
    assert (tmp_path / "out" / "pokemon" / "mixed" / "images" / "local_Pikachu.png").exists()
    saved = tmp_path / "out" / "pokemon" / "mixed" / "mixed.txt"
    assert saved.read_text(encoding="utf-8") == "[local]\n2 Pikachu\n1 Charizard\n"


def test_unknown_section_is_a_deck_error(tmp_path):
    assert _run(tmp_path, "1 Pikachu\n[yugioh]\n1 Kuriboh\n") == 2


def test_foil_tone_options():
    from src.main import _build_parser, _foil_tone
    from src.pdf import ToneAdjustment

    def tone(*extra):
        return _foil_tone(_build_parser().parse_args(["--input", "d.txt", "--tcg", "local", *extra]))

    assert tone() is None
    assert tone("--foil-lighten") == ToneAdjustment()
    assert tone("--foil-exposure", "20") == ToneAdjustment(exposure=0.20)


def test_card_back_prints_every_card_double_sided(tmp_path):
    code = _run(tmp_path, "2 Pikachu\n1 Charizard\n", "local", "--card-back", str(CARD_BACK_PNG))

    deck_dir = tmp_path / "out" / "local" / "mixed"
    assert code == 0
    assert (deck_dir / "front_mixed.pdf").exists() and (deck_dir / "back_mixed.pdf").exists()
    assert not (deck_dir / "mixed.pdf").exists()


def test_missing_card_back_is_an_input_error(tmp_path):
    assert _run(tmp_path, "1 Pikachu\n", "local", "--card-back", str(tmp_path / "nope.png")) == 2
