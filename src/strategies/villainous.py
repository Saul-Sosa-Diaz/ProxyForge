"""Disney Villainous (homebrew) image-fetching strategy.

Source: the fan wiki https://disney-villainous-homebrew.fandom.com, read
through its MediaWiki API (``/api.php``): the HTML pages sit behind a
Cloudflare challenge, the API does not.

A decklist line naming a villain (``1 Dr. Doofenshmirtz``, the title of its
wiki page) is expanded by :meth:`VillainousStrategy.expand_card` into every
image of the page, classified by the section it appears in:

    - Villain deck / Fate deck (and any other ``... deck`` section, e.g. Bill
      Cipher's Anomaly deck): the card back is the image before the
      ``Card Gallery`` whose name or caption mentions "back"; every gallery
      image is a card whose copies come from the preceding ``'''N Copies:'''``
      marker. Cards are written as ``<qty> <front file> / <back file>``.
    - Realm (``Realm`` / ``Domain``): front and back boards, printed as full
      pages (``realm`` sheet: ``realm_<deck>.pdf``).
    - Villain Guide: its pages, printed as full pages (``guide`` sheet).
    - Anything else (selector portrait, movers, tokens, special cards...):
      card-shaped portrait images become cards, the rest full pages
      (``other`` sheet).

Every resulting entry names a wiki image file (``Behold.png``), which
:meth:`VillainousStrategy.fetch_card_image` downloads at its original
resolution, so the pinned decklist written by the exporter reproduces the
same deck without reading the villain page again.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import requests

from ..models import DeckCard
from .base import TCGStrategy, warn_unsupported_art

logger = logging.getLogger(__name__)

# Sheets (``DeckCard.sheet``) printed as full pages instead of cards.
REALM_SHEET = "realm"
GUIDE_SHEET = "guide"
OTHER_SHEET = "other"

# Image files the wiki pages embed (audio/video files are skipped).
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp", ".gif")

# Width / height of a portrait card image: 63x88 mm (0.716) plus up to
# ~6 mm of print bleed per side (0.75).
CARD_RATIO_RANGE = (0.68, 0.76)


@dataclass
class _ImageInfo:
    url: str
    width: int
    height: int


@dataclass
class VillainDeck:
    """One card deck of a villain page (Villain, Fate, Anomaly...)."""

    name: str
    back: str | None = None
    cards: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class VillainPage:
    """Images of a villain wiki page, grouped by category (file names)."""

    decks: list[VillainDeck] = field(default_factory=list)
    realm: list[str] = field(default_factory=list)
    realm_backs: list[str] = field(default_factory=list)
    guide: list[str] = field(default_factory=list)
    other: list[str] = field(default_factory=list)

    def files(self) -> list[str]:
        """Every image file of the page, without repeats."""
        names: list[str] = []
        for deck in self.decks:
            if deck.back:
                names.append(deck.back)
            names.extend(name for name, _ in deck.cards)
        names += self.realm + self.realm_backs + self.guide + self.other
        return list(dict.fromkeys(names))


class VillainousStrategy(TCGStrategy):
    """Fetch Disney Villainous homebrew villains from their fandom wiki."""

    name = "villainous"

    BASE_URL = "https://disney-villainous-homebrew.fandom.com"
    DEFAULT_TIMEOUT = 30
    # Titles per imageinfo request (MediaWiki limit for anonymous clients).
    IMAGEINFO_BATCH = 50

    def __init__(self, wiki_url: str = BASE_URL, timeout: int = DEFAULT_TIMEOUT) -> None:
        self.wiki_url = wiki_url.rstrip("/")
        self.timeout = timeout
        # Normalized file title -> URL and size (None: missing on the wiki).
        self._images: dict[str, _ImageInfo | None] = {}
        self._session = requests.Session()
        self._session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36"
                ),
                "Referer": f"{self.wiki_url}/",
            }
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def expand_card(self, card: DeckCard) -> list[DeckCard] | None:
        """Expand a villain line into all the images of its wiki page.

        Lines that already name an image file, carry an ``[art]`` / back or
        belong to a sheet are left as they are (``None``), as are pages
        that cannot be read.
        """
        if (
            card.art
            or card.back_name
            or card.front_only
            or card.sheet
            or _is_image_file(card.name)
        ):
            return None
        wikitext = self._fetch_wikitext(card.name)
        if wikitext is None:
            return None
        page = parse_villain_page(wikitext)
        self._lookup_images(page.files())
        entries = self._page_entries(card, page)
        if not entries:
            logger.warning("Villain page '%s' has no images.", card.name)
            return None
        logger.info(
            "Villain '%s' expanded into %d entries (%d decks, %d realm, %d guide pages).",
            card.name,
            len(entries),
            len(page.decks),
            len(page.realm),
            len(page.guide),
        )
        return entries

    def prefetch(self, cards: list[DeckCard]) -> None:
        """Look up the URLs of every image file of the deck in a few requests."""
        names: list[str] = []
        for card in cards:
            names.append(card.name)
            if card.back_name:
                names.append(card.back_name)
        self._lookup_images([name for name in names if _is_image_file(name)])

    def fetch_card_image(
        self,
        card_name: str,
        output_path: str,
        art: str | None = None,
    ) -> bool:
        warn_unsupported_art(card_name, art)
        if not _is_image_file(card_name):
            logger.warning(
                "'%s' is not a wiki image file nor a villain page with images.",
                card_name,
            )
            return False
        self._lookup_images([card_name])
        info = self._images.get(_normalize_title(card_name))
        if info is None:
            logger.warning("Image '%s' not found on %s", card_name, self.wiki_url)
            return False
        return self._download_image(info.url, output_path)

    # ------------------------------------------------------------------
    # Expansion helpers
    # ------------------------------------------------------------------
    def _page_entries(self, card: DeckCard, page: VillainPage) -> list[DeckCard]:
        """Decklist entries of a parsed page, ``card.quantity`` copies of the villain."""
        copies = card.quantity
        entries: list[DeckCard] = []

        def add(name: str, quantity: int, back: str | None = None, sheet: str | None = None) -> None:
            if self._images.get(_normalize_title(name)) is None:
                logger.warning("Skipping '%s': not found on the wiki.", name)
                return
            if back is not None and self._images.get(_normalize_title(back)) is None:
                back = None
            entries.append(
                DeckCard(
                    quantity=quantity * copies,
                    name=name,
                    back_name=back,
                    foil=card.foil and sheet is None,
                    tcg=card.tcg,
                    sheet=sheet,
                )
            )

        for deck in page.decks:
            for name, quantity in deck.cards:
                add(name, quantity, deck.back)
        other_pages: list[str] = []
        for name in page.other:
            info = self._images.get(_normalize_title(name))
            if info is not None and _is_card_shaped(info.width, info.height):
                add(name, 1)
            else:
                other_pages.append(name)
        for index, front in enumerate(page.realm):
            back = page.realm_backs[min(index, len(page.realm_backs) - 1)] if page.realm_backs else None
            add(front, 1, back, REALM_SHEET)
        for name in page.guide:
            add(name, 1, sheet=GUIDE_SHEET)
        for name in other_pages:
            add(name, 1, sheet=OTHER_SHEET)
        return entries

    # ------------------------------------------------------------------
    # MediaWiki API
    # ------------------------------------------------------------------
    def _api(self, params: dict[str, str]) -> dict | None:
        try:
            resp = self._session.get(
                f"{self.wiki_url}/api.php",
                params={**params, "format": "json", "formatversion": "2"},
                timeout=self.timeout,
            )
        except requests.RequestException as exc:
            logger.warning("Wiki API request failed: %s", exc)
            return None
        if resp.status_code != 200:
            logger.warning("Wiki API answered HTTP %s", resp.status_code)
            return None
        try:
            data = resp.json()
        except ValueError:
            logger.warning("Wiki API returned invalid JSON")
            return None
        return data if isinstance(data, dict) else None

    def _fetch_wikitext(self, page: str) -> str | None:
        data = self._api(
            {"action": "parse", "page": page.strip(), "prop": "wikitext", "redirects": "1"}
        )
        if data is None:
            return None
        if "error" in data:
            logger.debug("Wiki page '%s' not found: %s", page, data["error"].get("info"))
            return None
        wikitext = data.get("parse", {}).get("wikitext")
        if isinstance(wikitext, dict):  # formatversion=1 shape
            wikitext = wikitext.get("*")
        return wikitext if isinstance(wikitext, str) else None

    def _lookup_images(self, names: list[str]) -> None:
        """Cache URL and size of the image files not looked up yet."""
        pending = list(
            dict.fromkeys(
                key for key in map(_normalize_title, names) if key and key not in self._images
            )
        )
        for start in range(0, len(pending), self.IMAGEINFO_BATCH):
            batch = pending[start : start + self.IMAGEINFO_BATCH]
            data = self._api(
                {
                    "action": "query",
                    "prop": "imageinfo",
                    "iiprop": "url|size",
                    "redirects": "1",
                    "titles": "|".join(f"File:{name}" for name in batch),
                }
            )
            if data is None:
                continue  # transient failure: not cached, retried later
            query = data.get("query", {})
            aliases: dict[str, str] = {}
            for kind in ("normalized", "redirects"):
                for item in query.get(kind, []):
                    aliases[_normalize_title(item.get("from", ""))] = _normalize_title(
                        item.get("to", "")
                    )
            found: dict[str, _ImageInfo] = {}
            pages = query.get("pages", [])
            if isinstance(pages, dict):  # formatversion=1 shape
                pages = list(pages.values())
            for wiki_page in pages:
                info = (wiki_page.get("imageinfo") or [{}])[0]
                if not info.get("url"):
                    continue
                found[_normalize_title(wiki_page.get("title", ""))] = _ImageInfo(
                    url=info["url"],
                    width=int(info.get("width") or 0),
                    height=int(info.get("height") or 0),
                )
            for key in batch:
                target = key
                while target in aliases and aliases[target] != target:
                    target = aliases[target]
                self._images[key] = found.get(target) or found.get(key)

    def _download_image(self, image_url: str, output_path: str) -> bool:
        try:
            resp = self._session.get(image_url, timeout=self.timeout, stream=True)
        except requests.RequestException as exc:
            logger.warning("Image download failed: %s", exc)
            return False
        if resp.status_code != 200:
            logger.warning("Image download answered HTTP %s: %s", resp.status_code, image_url)
            return False
        out = Path(output_path)
        try:
            out.parent.mkdir(parents=True, exist_ok=True)
            with out.open("wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
        except (OSError, requests.RequestException) as exc:
            logger.warning("Could not save image to '%s': %s", output_path, exc)
            return False
        return out.exists() and out.stat().st_size > 0


# ----------------------------------------------------------------------
# Wikitext parsing
# ----------------------------------------------------------------------
_HEADING = re.compile(r"^(={2,6})(.+?)\1\s*$")
_COPIES = re.compile(r"(\d+)\s*cop(?:y|ies)\b", re.IGNORECASE)
_FILE_TAG = re.compile(r"\[\[\s*(?:file|image)\s*:", re.IGNORECASE)
_EXTERNAL_LINK = re.compile(r"\[(?:https?:)?//\S+\s+([^\]]*)\]")
_EXTERNAL_BARE = re.compile(r"\[(?:https?:)?//[^\]\s]*\]")
_INTERNAL_LINK = re.compile(r"\[\[(?:[^|\]]*\|)?([^\]]*)\]\]")


def parse_villain_page(wikitext: str) -> VillainPage:
    """Classify the images of a villain page by the section they are in.

    Args:
        wikitext: Source of the villain wiki page.

    Returns:
        The page's decks, realm boards, guide pages and other images.
    """
    page = VillainPage()
    category = OTHER_SHEET  # text before the first heading: selector, quote...
    deck: VillainDeck | None = None
    sub_other = False  # inside a subsection that is not the card gallery
    in_gallery = False
    copies = 1
    realm_candidates: list[str] = []
    realm_start = 0  # position in page.other where the realm section began

    def close_realm() -> None:
        named = [n for n in realm_candidates if _looks_like_realm(n)]
        chosen = named or realm_candidates
        for name in chosen:
            (page.realm_backs if _mentions_back(name) else page.realm).append(name)
        # Movers and the like keep their place in page order.
        page.other[realm_start:realm_start] = [n for n in realm_candidates if n not in chosen]
        realm_candidates.clear()

    for line in wikitext.splitlines():
        heading = _HEADING.match(line.strip())
        if heading and not _FILE_TAG.search(heading.group(2)):
            level = len(heading.group(1))
            title = _clean_heading(heading.group(2))
            count = _COPIES.search(title)
            if count and level > 2:
                copies = int(count.group(1))
                continue
            if level == 2:
                if category == REALM_SHEET:
                    close_realm()
                category, deck = _classify_section(title)
                realm_start = len(page.other)
                if deck is not None:
                    page.decks.append(deck)
                sub_other = in_gallery = False
                copies = 1
            elif "gallery" in title:
                in_gallery, sub_other, copies = True, False, 1
            else:
                in_gallery, sub_other = False, True
            continue
        for kind, value, caption in _scan_line(line):
            if kind == "copies":
                copies = int(value)
                continue
            name = value
            if not _is_image_file(name):
                continue
            if category == GUIDE_SHEET:
                page.guide.append(name)
            elif category == REALM_SHEET and not sub_other:
                realm_candidates.append(name)
            elif deck is not None and in_gallery:
                deck.cards.append((name, copies))
            elif deck is not None and not sub_other and deck.back is None and (
                _mentions_back(name) or _mentions_back(caption)
            ):
                deck.back = name
            else:
                page.other.append(name)
    if category == REALM_SHEET:
        close_realm()
    return _dedupe(page)


def _classify_section(title: str) -> tuple[str, VillainDeck | None]:
    """Category of a level-2 section from its (cleaned, lowercase) title."""
    if "guide" in title:
        return GUIDE_SHEET, None
    if "realm" in title or "domain" in title:
        return REALM_SHEET, None
    if "fate" in title:
        return "deck", VillainDeck("fate")
    if "deck" in title:
        if "villain" in title:
            return "deck", VillainDeck("villain")
        name = re.sub(r"\bdeck\b", "", title).strip() or "deck"
        return "deck", VillainDeck(name)
    return OTHER_SHEET, None


def _scan_line(line: str) -> list[tuple[str, str, str]]:
    """``("copies", n, "")`` markers and ``("image", file, caption)`` in line order."""
    items: list[tuple[str, str, str]] = []
    pos = 0
    while True:
        match = _FILE_TAG.search(line, pos)
        text = line[pos : match.start() if match else len(line)]
        items.extend(("copies", m.group(1), "") for m in _COPIES.finditer(text))
        if match is None:
            return items
        end = _closing_brackets(line, match.end())
        parts = _split_options(line[match.end() : end])
        name = parts[0].strip() if parts else ""
        caption = parts[-1] if len(parts) > 1 else ""
        if name:
            items.append(("image", name, caption))
        pos = end + 2


def _closing_brackets(text: str, start: int) -> int:
    """Index of the ``]]`` closing a ``[[File:`` tag whose body starts at ``start``."""
    depth = 0
    i = start
    while i < len(text):
        if text.startswith("[[", i):
            depth += 1
            i += 2
        elif text.startswith("]]", i):
            if depth == 0:
                return i
            depth -= 1
            i += 2
        else:
            i += 1
    return len(text)


def _split_options(body: str) -> list[str]:
    """Split a file tag body on the ``|`` outside nested links."""
    parts: list[str] = []
    depth = 0
    current = ""
    for char in body:
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(0, depth - 1)
        if char == "|" and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += char
    parts.append(current)
    return parts


def _dedupe(page: VillainPage) -> VillainPage:
    """Drop repeated images; deck, realm and guide images leave "other"."""
    used: set[str] = set()
    for deck in page.decks:
        if deck.back:
            used.add(_normalize_title(deck.back))
        cards: list[tuple[str, int]] = []
        for name, quantity in deck.cards:
            key = _normalize_title(name)
            if key not in used:
                cards.append((name, quantity))
                used.add(key)
        deck.cards = cards
    for attr in ("realm", "realm_backs", "guide", "other"):
        kept: list[str] = []
        for name in getattr(page, attr):
            key = _normalize_title(name)
            if key not in used:
                kept.append(name)
                used.add(key)
        setattr(page, attr, kept)
    return page


# ----------------------------------------------------------------------
# Module-level helpers
# ----------------------------------------------------------------------
def _clean_heading(text: str) -> str:
    """Heading text without links or markup, lowercase."""
    text = _EXTERNAL_LINK.sub(r"\1", text)
    text = _EXTERNAL_BARE.sub("", text)
    text = _INTERNAL_LINK.sub(r"\1", text)
    text = re.sub(r"'{2,}", "", text)
    return re.sub(r"\s+", " ", text).strip().lower()


def _normalize_title(name: str) -> str:
    """File title as MediaWiki stores it: no ``File:``, spaces, first letter upper."""
    title = re.sub(r"^\s*(?:file|image)\s*:", "", name, flags=re.IGNORECASE)
    title = re.sub(r"[\s_]+", " ", title).strip()
    return title[:1].upper() + title[1:]


def _is_image_file(name: str) -> bool:
    return name.strip().lower().endswith(IMAGE_EXTENSIONS)


def _is_card_shaped(width: int, height: int) -> bool:
    """Portrait image with the proportions of a 63x88 mm card."""
    if width <= 0 or height <= 0:
        return False
    low, high = CARD_RATIO_RANGE
    return low <= width / height <= high


def _mentions_back(text: str) -> bool:
    return "back" in text.lower()


def _looks_like_realm(name: str) -> bool:
    lowered = name.lower()
    return any(word in lowered for word in ("realm", "domain", "board"))
