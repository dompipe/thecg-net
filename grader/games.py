"""Which game a card belongs to, read from the card data.

Lookup order, first match wins: caller hint, card["game"]/category, border
catalog (borders.csv), known-set tables, game words in set/release/name, then
a sports-only maker. Unknown cards return "" and label "Card".
"""

from __future__ import annotations

# The key used everywhere in the app, and the words a reader sees.
LABELS = {
    "pokemon": "Pokémon",
    "magic": "Magic: The Gathering",
    "onepiece": "One Piece",
    "sports": "Sports Cards",
    "tcg": "TCG",
    "other": "Other",
}

GAME_KEYS = tuple(LABELS)

# The public Search page filters by these named games only.
FILTER_GAMES = ("pokemon", "magic", "onepiece", "sports")

NEUTRAL_LABEL = "Card"

# Spellings a caller may send for the same game.
ALIASES = {
    "pokemon": "pokemon",
    "pokémon": "pokemon",
    "pokemon tcg": "pokemon",
    "magic": "magic",
    "magic: the gathering": "magic",
    "magic the gathering": "magic",
    "mtg": "magic",
    "onepiece": "onepiece",
    "one piece": "onepiece",
    "sports": "sports",
    "sports cards": "sports",
    "sport": "sports",
    "tcg": "tcg",
    "trading card game": "tcg",
    "trading card games": "tcg",
    "other": "other",
    "other card": "other",
    "other cards": "other",
}

POKEMON_SETS = {
    "base set", "base", "jungle", "fossil", "team rocket", "gym heroes",
    "gym challenge", "neo genesis", "neo discovery", "neo revelation",
    "neo destiny", "legendary collection", "expedition", "aquapolis", "skyridge",
    "ruby and sapphire", "sandstorm", "dragon", "hidden legends", "emerald",
    "unseen forces", "delta species", "holon phantoms", "crystal guardians",
    "dragon frontiers", "power keepers", "diamond and pearl", "mysterious treasures",
    "secret wonders", "great encounters", "majestic dawn", "legends awakened",
    "stormfront", "platinum", "rising rivals", "supreme victors", "arceus",
    "heartgold and soulsilver", "unleashed", "undaunted", "triumphant",
    "black and white", "emerging powers", "noble victories", "next destinies",
    "dark explorers", "dragons exalted", "boundaries crossed", "plasma storm",
    "plasma freeze", "plasma blast", "legendary treasures", "xy", "flashfire",
    "furious fists", "phantom forces", "primal clash", "roaring skies",
    "ancient origins", "breakthrough", "breakpoint", "fates collide",
    "steam siege", "evolutions", "sun and moon", "guardians rising",
    "burning shadows", "shining legends", "crimson invasion", "ultra prism",
    "forbidden light", "celestial storm", "dragon majesty", "lost thunder",
    "team up", "unbroken bonds", "unified minds", "hidden fates", "cosmic eclipse",
    "sword and shield", "rebel clash", "darkness ablaze", "champions path",
    "vivid voltage", "shining fates", "battle styles", "chilling reign",
    "evolving skies", "fusion strike", "brilliant stars", "astral radiance",
    "pokemon go", "lost origin", "silver tempest", "crown zenith",
    "scarlet and violet", "paldea evolved", "obsidian flames", "151",
    "paradox rift", "paldean fates", "temporal forces", "twilight masquerade",
    "stellar crown", "surging sparks", "prismatic evolutions",
}

MAGIC_SETS = {
    "alpha", "beta", "unlimited", "revised", "fourth edition", "fifth edition",
    "antiquities", "arabian nights", "legends", "the dark", "fallen empires",
    "homelands", "alliances", "mirage", "visions", "weatherlight", "tempest",
    "stronghold", "exodus", "urzas saga", "urzas legacy", "urzas destiny",
    "mercadian masques", "nemesis", "prophecy", "invasion", "planeshift",
    "apocalypse", "odyssey", "torment", "judgment", "onslaught", "legions",
    "scourge", "mirrodin", "darksteel", "fifth dawn", "champions of kamigawa",
    "betrayers of kamigawa", "saviors of kamigawa", "ravnica", "guildpact",
    "dissension", "time spiral", "future sight", "lorwyn", "morningtide",
    "shadowmoor", "eventide", "shards of alara", "conflux", "alara reborn",
    "zendikar", "worldwake", "rise of the eldrazi", "scars of mirrodin",
    "mirrodin besieged", "new phyrexia", "innistrad", "dark ascension",
    "avacyn restored", "return to ravnica", "gatecrash", "dragons maze",
    "theros", "born of the gods", "journey into nyx", "khans of tarkir",
    "fate reforged", "dragons of tarkir", "battle for zendikar",
    "oath of the gatewatch", "shadows over innistrad", "eldritch moon",
    "kaladesh", "aether revolt", "amonkhet", "hour of devastation", "ixalan",
    "rivals of ixalan", "dominaria", "guilds of ravnica", "ravnica allegiance",
    "war of the spark", "throne of eldraine", "theros beyond death", "ikoria",
    "zendikar rising", "kaldheim", "strixhaven", "adventures in the forgotten realms",
    "midnight hunt", "crimson vow", "kamigawa neon dynasty",
    "streets of new capenna", "dominaria united", "the brothers war",
    "phyrexia all will be one", "march of the machine", "wilds of eldraine",
    "lost caverns of ixalan", "outlaws of thunder junction", "bloomburrow",
    "duskmourn", "foundations",
}

ONEPIECE_SETS = {
    "romance dawn", "paramount war", "pillars of strength", "king of the pirates",
    "500 years in the future", "wings of the captain", "two legends",
    "royal blood", "new emperor", "memorial collection",
}

# Words that name the game on the card itself.
GAME_WORDS = {
    "pokemon": "pokemon",
    "pokémon": "pokemon",
    "magic: the gathering": "magic",
    "mtg": "magic",
    "one piece": "onepiece",
}

# Makers that print (or printed) sports cards and nothing else this tool grades.
SPORTS_MAKERS = {
    "fleer", "topps", "donruss", "bowman", "panini", "upper deck", "score",
    "pro set", "leaf", "o-pee-chee", "opeechee", "skybox", "hoops",
    "stadium club", "action packed", "upper deck company", "pacific",
    "collect-a-card", "futera", "sage", "press pass", "razor",
}

# Sports sets that are named after their maker or product line.
SPORTS_SETS = {
    "topps chrome", "bowman chrome", "bowman draft", "panini prizm", "prizm",
    "donruss optic", "optic", "select", "mosaic", "chronicles", "immaculate",
    "national treasures", "flawless", "spectra", "obsidian", "contenders",
    "absolute", "certified", "score", "upper deck", "sp authentic",
    "exquisite", "stadium club", "o-pee-chee", "opc", "pro set", "hoops",
}


def _clean(value) -> str:
    """Lower-case words with plain spacing and no punctuation noise."""
    text = str(value or "").strip().lower()
    text = text.replace("’", "'").replace("&", " and ")
    for ch in ".,:;-_/()[]'":
        text = text.replace(ch, " ")
    return " ".join(text.split())


def key_for(value) -> str | None:
    """The game key for a name a caller sends, or None."""
    if not value:
        return None
    text = _clean(value)
    if text in GAME_KEYS:
        return text
    return ALIASES.get(text)


def label(game) -> str:
    """The words beside the overall grade; 'Card' when the game is unknown."""
    return LABELS.get(str(game or ""), NEUTRAL_LABEL)


def _catalog_rows(set_name: str):
    try:
        from . import borders
    except Exception:  # pragma: no cover - the catalog is optional
        return None, None
    rows = borders.load()
    wanted = borders.normalise_set(set_name) if rows else ""
    return rows, wanted


def _catalog_game(rows: dict, wanted: str) -> str | None:
    found = {row["game"] for row in rows.values() if row["set"] == wanted}
    if len(found) == 1:
        game = found.pop()
        return game if game in GAME_KEYS else None
    return None


def from_borders(set_name: str | None) -> str | None:
    """The set's game from the printed-border catalog, when it lists the set."""
    if not set_name:
        return None
    rows, wanted = _catalog_rows(set_name)
    if not rows or not wanted:
        return None
    return _catalog_game(rows, wanted)


_EXACT_TABLES = (
    ("pokemon", POKEMON_SETS), ("magic", MAGIC_SETS),
    ("onepiece", ONEPIECE_SETS), ("sports", SPORTS_SETS),
)
_SUBSTRING_TABLES = _EXACT_TABLES[:3]
MIN_SUBSTRING_SET_LEN = 6


def _exact_set(name: str) -> str | None:
    for game, table in _EXACT_TABLES:
        if name in table:
            return game
    return None


def _substring_set(name: str) -> str | None:
    for game, table in _SUBSTRING_TABLES:
        for known in table:
            if len(known) >= MIN_SUBSTRING_SET_LEN and known in name:
                return game
    return None


def _set_table(set_name: str) -> str | None:
    name = _clean(set_name)
    if not name:
        return None
    return _exact_set(name) or _substring_set(name)


def _from_words(*values) -> str | None:
    text = " ".join(_clean(value) for value in values if value)
    if not text:
        return None
    for word, game in GAME_WORDS.items():
        if _clean(word) in text:
            return game
    return None


def _stated_game(data: dict) -> str:
    return key_for(data.get("game")) or key_for(data.get("category")) or ""


def _sports_maker(maker: str) -> bool:
    if maker in SPORTS_MAKERS:
        return True
    return any(len(known) >= 5 and known in maker for known in SPORTS_MAKERS)


def resolve(card=None, hint=None) -> str:
    """The game of this card, or '' when it cannot be known."""
    named = key_for(hint)
    if named:
        return named
    data = card if isinstance(card, dict) else {}
    stated = _stated_game(data)
    if stated:
        return stated
    set_name = data.get("set") or data.get("set_name") or ""
    catalog = from_borders(set_name)
    if catalog:
        return catalog
    table = _set_table(set_name)
    if table:
        return table
    words = _from_words(set_name, data.get("release"), data.get("name"))
    if words:
        return words
    return "sports" if _sports_maker(_clean(data.get("maker"))) else ""
