"""Gem knowledge base and per-product copy generation.

Descriptions are built entirely from each product's own attributes (gem type, carat,
origin, shape, SKU) plus a curated gemology/Vedic knowledge base, so every product gets
distinct text instead of one copy-pasted paragraph.
"""
from __future__ import annotations
import hashlib
import re

# Vedic astrology: nine planets (Navagraha) and their gems, plus common upratna (supporting) gems.
GEMSTONES: dict[str, dict[str, str]] = {
    "moti": {
        "en": "Pearl",
        "about": "Pearl is an organic gemstone formed inside molluscs, where layers of nacre build up around an irritant. It is valued for its soft, lustrous sheen, measures about 2.5-4.5 on the Mohs scale, and should be worn with care.",
        "planet": "the Moon (Chandra)",
        "vedic": "In Vedic astrology, Moti represents the Moon (Chandra) and is traditionally worn to encourage calm, emotional balance and inner peace.",
    },
    "black moti": {
        "en": "Black Pearl",
        "about": "Black Pearl is an organic gemstone formed inside molluscs, prized for its dark, iridescent nacre. Like the common pearl it is relatively soft and benefits from gentle handling.",
        "planet": "the Moon (Chandra)",
        "vedic": "In Vedic tradition, black pearl is associated with the Moon (Chandra) and, in some practices, with Saturn (Shani), and is regarded as a protective upratna.",
    },
    "manik": {
        "en": "Ruby",
        "about": "Ruby is the red variety of the mineral corundum, coloured by chromium. It measures 9 on the Mohs scale and is prized for its deep, saturated red and high brilliance.",
        "planet": "the Sun (Surya)",
        "vedic": "In Vedic astrology, Manik is the gem of the Sun (Surya) and is associated with vitality, confidence and leadership.",
    },
    "ruby": {
        "en": "Ruby",
        "about": "Ruby is the red variety of the mineral corundum, coloured by chromium. It measures 9 on the Mohs scale and is prized for its deep, saturated red and high brilliance.",
        "planet": "the Sun (Surya)",
        "vedic": "In Vedic astrology, ruby (Manik) is the gem of the Sun (Surya) and is associated with vitality, confidence and leadership.",
    },
    "star ruby": {
        "en": "Star Ruby",
        "about": "Star Ruby is a ruby containing fine rutile inclusions that produce a six-rayed star (asterism) under a single light source. It shares the hardness (9 on the Mohs scale) and colour range of ordinary ruby.",
        "planet": "the Sun (Surya)",
        "vedic": "In Vedic astrology, star ruby is linked with the Sun (Surya), like ruby, and is prized for its distinctive asterism.",
    },
    "emerald": {
        "en": "Emerald",
        "about": "Emerald is the green variety of the mineral beryl, coloured by chromium and vanadium. It measures 7.5-8 on the Mohs scale and is typically cut to preserve its rich colour.",
        "planet": "Mercury (Budh)",
        "vedic": "In Vedic astrology, emerald (Panna) is the gem of Mercury (Budh) and is associated with intellect, speech and commerce.",
    },
    "pukhraj": {
        "en": "Yellow Sapphire",
        "about": "Yellow Sapphire is the yellow variety of corundum, coloured by iron and titanium. With a Mohs hardness of 9 it is exceptionally durable and takes a high polish.",
        "planet": "Jupiter (Guru)",
        "vedic": "In Vedic astrology, Pukhraj is the gem of Jupiter (Guru) and is associated with wisdom, prosperity and good fortune.",
    },
    "w-pukhraj": {
        "en": "White Sapphire",
        "about": "White Sapphire is the colourless variety of corundum. With a Mohs hardness of 9 and strong brilliance, it is a popular and durable alternative to diamond.",
        "planet": "Venus (Shukra)",
        "vedic": "In Vedic astrology, white sapphire is often used as a substitute for diamond and is linked with Venus (Shukra).",
    },
    "neelam": {
        "en": "Blue Sapphire",
        "about": "Blue Sapphire is the blue variety of corundum, coloured mainly by iron and titanium. Extremely hard at 9 on the Mohs scale, it is prized for its deep, velvety blue.",
        "planet": "Saturn (Shani)",
        "vedic": "In Vedic astrology, Neelam is the gem of Saturn (Shani) and is associated with discipline, stability and lasting change.",
    },
    "red coral": {
        "en": "Red Coral",
        "about": "Red Coral is an organic gemstone formed by marine coral polyps. It is relatively soft (about 3-4 on the Mohs scale) and is valued for its warm, vivid red tone.",
        "planet": "Mars (Mangal)",
        "vedic": "In Vedic astrology, red coral (Moonga) represents Mars (Mangal) and is associated with courage, energy and vitality.",
    },
    "munga": {
        "en": "Red Coral",
        "about": "Red Coral is an organic gemstone formed by marine coral polyps. It is relatively soft (about 3-4 on the Mohs scale) and is valued for its warm, vivid red tone.",
        "planet": "Mars (Mangal)",
        "vedic": "In Vedic astrology, red coral (Moonga) represents Mars (Mangal) and is associated with courage, energy and vitality.",
    },
    "white coral": {
        "en": "White Coral",
        "about": "White Coral is an organic coral gemstone with a soft, matte white tone. Like other corals it is relatively soft and should be protected from knocks and chemicals.",
        "planet": "the Moon (Chandra)",
        "vedic": "In Vedic tradition, white coral (Safed Moonga) is associated with the Moon (Chandra) and, in some practices, with Mars (Mangal).",
    },
    "cats eye": {
        "en": "Cat's Eye",
        "about": "Cat's Eye is a chatoyant gemstone, usually chrysoberyl, that shows a narrow band of light across its surface. It measures about 8.5 on the Mohs scale.",
        "planet": "Ketu",
        "vedic": "In Vedic astrology, Cat's Eye (Lehsunia) is the gem of Ketu and is associated with intuition and protection.",
    },
    "gomed": {
        "en": "Hessonite Garnet",
        "about": "Hessonite is a brownish-orange variety of grossular garnet with a resinous lustre. It measures about 6.5-7 on the Mohs scale.",
        "planet": "Rahu",
        "vedic": "In Vedic astrology, Gomed is the gem of Rahu and is associated with clarity and protection from confusion.",
    },
    "jamunia": {
        "en": "Amethyst",
        "about": "Amethyst is the purple variety of quartz, coloured by iron. With a Mohs hardness of 7 it is durable and widely used in jewellery.",
        "planet": "Saturn (Shani)",
        "vedic": "In Vedic tradition, Jamunia (amethyst) is often linked with Saturn (Shani) and used as a supporting upratna.",
    },
    "firoza": {
        "en": "Turquoise",
        "about": "Turquoise is a blue to bluish-green phosphate mineral known for its waxy lustre. It measures about 5-6 on the Mohs scale and often forms in massive or nodular shapes.",
        "planet": "Jupiter (Guru)",
        "vedic": "In Vedic tradition, Firoza is regarded as a protective upratna, commonly associated with Jupiter (Guru) and worn for good fortune.",
    },
    "hakik": {
        "en": "Agate",
        "about": "Agate is a banded form of chalcedony (microcrystalline quartz) known for its concentric colour bands. It measures about 6.5-7 on the Mohs scale.",
        "planet": "",
        "vedic": "In Vedic tradition, Hakik (agate) is a widely used upratna (supporting gemstone).",
    },
    "opal": {
        "en": "Opal",
        "about": "Opal is a hydrated silica known for its internal play of colour. It is relatively soft (5.5-6.5 on the Mohs scale) and should be protected from knocks and drying.",
        "planet": "Venus (Shukra)",
        "vedic": "In Vedic tradition, opal is linked with Venus (Shukra) and used as a supporting upratna.",
    },
    "turmuli": {
        "en": "Tourmaline",
        "about": "Tourmaline is a boron-silicate mineral found in a wide range of colours. It measures 7-7.5 on the Mohs scale and is prized for its vivid hues.",
        "planet": "",
        "vedic": "In Vedic tradition, tourmaline (Turmuli) is used as a supporting upratna.",
    },
    "zercon": {
        "en": "Zircon",
        "about": "Zircon is a dense mineral with a high refractive index, giving it strong brilliance. Colourless zircon is a traditional diamond substitute, with a hardness of about 7.5 on the Mohs scale.",
        "planet": "Venus (Shukra)",
        "vedic": "In Vedic tradition, zircon is often used as a substitute for diamond and is linked with Venus (Shukra).",
    },
    "nilli": {
        "en": "Nilli",
        "about": "Nilli is a blue gemstone; its exact mineral family is not confirmed in the supplied catalogue.",
        "planet": "",
        "vedic": "",
    },
    "pyrite": {
        "en": "Pyrite",
        "about": "Pyrite is an iron sulfide with a metallic golden lustre, also known as fool's gold. It measures about 6-6.5 on the Mohs scale.",
        "planet": "",
        "vedic": "In Vedic tradition, pyrite is used as a supporting upratna.",
    },
    "peridot": {
        "en": "Peridot",
        "about": "Peridot is the gem-quality green variety of the mineral olivine, coloured by iron. It measures about 6.5-7 on the Mohs scale.",
        "planet": "Mercury (Budh)",
        "vedic": "In Vedic tradition, peridot is linked with Mercury (Budh) and used as a supporting upratna.",
    },
}

# Adjective/qualifier seen in titles -> the place it refers to.
ORIGINS = {
    "srilanka": "Sri Lanka", "sri": "Sri Lanka", "ceylon": "Sri Lanka",
    "colombian": "Colombia", "colombia": "Colombia",
    "brazil": "Brazil", "brazilian": "Brazil",
    "myanmar": "Myanmar", "burma": "Myanmar", "burmese": "Myanmar",
    "japanese": "Japan", "japan": "Japan",
    "bangkok": "Bangkok",
    "odisha": "Odisha, India",
    "italian": "Italy", "italy": "Italy",
    "madagascar": "Madagascar",
    "irani": "Iran", "iran": "Iran",
    "australia": "Australia", "australian": "Australia",
    "russia": "Russia", "russian": "Russia",
    "combodia": "Cambodia", "cambodia": "Cambodia",
    "spain": "Spain", "spanish": "Spain",
    "zambian": "Zambia", "zambia": "Zambia",
    "africa": "Africa", "african": "Africa",
    "yemen": "Yemen", "yemeni": "Yemen",
    "taiwan": "Taiwan",
    "basra": "Basra",
    "japanses": "Japan",
    "south": "the South Seas",
}

_TITLE_CARAT = re.compile(r"(\d{1,3})[.,\-](\d{1,2})\s*carats?\b", re.I)
_TITLE_CARAT_WHOLE = re.compile(r"(\d{1,3})\s*carats?\b", re.I)


def gem_info(product_type: str) -> dict[str, str]:
    key = (product_type or "").strip().lower()
    if key in GEMSTONES:
        return GEMSTONES[key]
    if key.endswith("pukhraj"):
        return GEMSTONES["w-pukhraj"] if key.startswith("w") else GEMSTONES["pukhraj"]
    return {"en": (product_type or "Gemstone").strip(), "about": "", "planet": "", "vedic": ""}


def parse_carat(title: str) -> str:
    text = title or ""
    match = _TITLE_CARAT.search(text)
    if match:
        return f"{match.group(1)}.{match.group(2)}"
    whole = _TITLE_CARAT_WHOLE.search(text)
    return whole.group(1) if whole else ""


def parse_origin(title: str) -> str:
    for token in re.findall(r"[A-Za-z]+", title or ""):
        if token.lower() in ORIGINS:
            return ORIGINS[token.lower()]
    return ""


def ratti_of(carat: str) -> str:
    try:
        return f"{float(str(carat).replace(',', '.')) / 0.91:.2f}"
    except (TypeError, ValueError):
        return ""


def _esc(value: str) -> str:
    return (value or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;")


def _trim(text: str, limit: int) -> str:
    text = (text or "").strip()
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    if " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:-") + "…"


def _seed(handle: str, title: str) -> int:
    return int(hashlib.sha1(f"{handle}|{title}".encode("utf-8")).hexdigest()[:8], 16)


BRAND = "Kanak Jewellers"


def _display_type(en: str, product_type: str) -> str:
    """English name with the local (Vedic) name in brackets, unless they are the same."""
    pt = (product_type or "").strip()
    if pt and pt.lower() != en.lower():
        return f"{en} ({pt})"
    return en


def build_seo_title(en: str, product_type: str, carat: str, origin: str) -> str:
    name = _display_type(en, product_type)
    weight = f" {carat} Carat" if carat else ""
    loc = f" {origin}" if origin else ""
    candidates = [
        f"Buy {name} Stone{weight}{loc} | {BRAND}",
        f"Buy {name}{weight}{loc} | {BRAND}",
        f"Buy {name} Stone{weight}{loc}",
        f"Buy {name}{weight}{loc}",
        f"{name}{weight}{loc}",
    ]
    for candidate in candidates:
        candidate = re.sub(r"\s+", " ", candidate).strip()
        if len(candidate) <= 70:
            return candidate
    return _trim(candidates[-1], 70)


def build_seo_description(en: str, product_type: str, carat: str, origin: str, sku: str = "") -> str:
    name = _display_type(en, product_type)
    weight = f"{carat} carat " if carat else ""
    loc = f"{origin} " if origin else ""
    ref = f" Ref {sku.lstrip(chr(39)).strip()}." if (sku or "").strip() else ""
    return _trim(
        f"Buy a natural {weight}{loc}{name} at {BRAND}. Loose gemstones with secure delivery.{ref} Shop online today.",
        160,
    )


def build_tags(en: str, product_type: str, origin: str, existing: str = "") -> str:
    """Gem keyword tags merged with any tags already on the product."""
    tags: list[str] = []
    lower_en = en.lower()
    lower_type = (product_type or "").strip().lower()
    for tag in [(existing or "")]:
        for piece in tag.split(","):
            piece = piece.strip().lower()
            if piece:
                tags.append(piece)
    for tag in [lower_en, lower_type, f"{lower_en} stone", f"natural {lower_en}", f"loose {lower_en}", "loose gemstone", "gemstone"]:
        if tag:
            tags.append(tag)
    if origin:
        tags.append(f"{origin.lower()} {lower_en}")
    seen, ordered = set(), []
    for tag in tags:
        if tag not in seen:
            seen.add(tag)
            ordered.append(tag)
    return ", ".join(ordered)


def build_product_copy(title: str, product_type: str, sku: str = "", shape: str = "", handle: str = "", existing_tags: str = "") -> dict[str, str]:
    title = re.sub(r"\s+", " ", (title or "Gemstone")).strip()
    info = gem_info(product_type)
    en = info["en"]
    en_lower = en if en.isupper() else en.lower()
    carat = parse_carat(title)
    ratti = ratti_of(carat)
    origin = parse_origin(title)
    shape = (shape or "").strip()
    sku_clean = (sku or "").lstrip("'").strip()

    where = f" from {origin}" if origin else ""
    weight = f"{carat} carats" if carat else ""
    variants = [
        f"<p><strong>{_esc(product_type)} ({_esc(en)})</strong> — a natural {_esc(en_lower)}{f' of {_esc(weight)}' if weight else ''}{f' from {_esc(origin)}' if origin else ''}, offered by Kanak Jewellers.</p>",
        f"<p>Presenting a natural {_esc(en_lower)} ({_esc(product_type)}){f' weighing {_esc(weight)}' if weight else ''}{f' from {_esc(origin)}' if origin else ''}, selected by Kanak Jewellers.</p>",
        f"<p>This natural {_esc(en_lower)} — known in Vedic tradition as {_esc(product_type)} —{f' weighs {_esc(weight)}' if weight else ''}{f' and originates from {_esc(origin)}' if origin else ''}.</p>",
    ]
    intro = variants[_seed(handle, title) % len(variants)]

    parts = [intro]
    if info["about"]:
        parts.append(f"<p>{_esc(info['about'])}</p>")
    if info["vedic"]:
        parts.append(f"<p>{_esc(info['vedic'])}</p>")

    specs = [f"<li><strong>Gemstone:</strong> {_esc(product_type)} ({_esc(en)})</li>"]
    if carat:
        specs.append(f"<li><strong>Weight:</strong> {_esc(carat)} Carat" + (f" (approx. {_esc(ratti)} Ratti)" if ratti else "") + "</li>")
    if shape:
        specs.append(f"<li><strong>Shape:</strong> {_esc(shape)}</li>")
    if origin:
        specs.append(f"<li><strong>Origin:</strong> {_esc(origin)}</li>")
    if sku_clean:
        specs.append(f"<li><strong>SKU:</strong> {_esc(sku_clean)}</li>")
    parts.append(f"<ul>{''.join(specs)}</ul>")
    description_html = "".join(parts)

    brand = BRAND
    seo_title = build_seo_title(en, product_type, carat, origin)
    seo_description = build_seo_description(en, product_type, carat, origin, sku_clean)

    short_bits = [f"Natural {en} ({product_type})"]
    if carat:
        short_bits.append(f"{carat} Carat" + (f" / {ratti} Ratti" if ratti else ""))
    if origin:
        short_bits.append(f"from {origin}")
    short_bits.append(brand)
    if sku_clean:
        short_bits.append(f"SKU {sku_clean}")
    short_description = _trim(" — ".join(short_bits), 255)

    return {
        "description_html": description_html,
        "seo_title": seo_title,
        "seo_description": seo_description,
        "short_description": short_description,
        "product_type": en,
        "tags": build_tags(en, product_type, origin, existing_tags),
    }
