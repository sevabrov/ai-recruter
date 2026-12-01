"""
The placeholders of a message template, and filling them in without a model.

A template is stored with canonical English names — `{name}`, `{city}`,
`{country}`, `{company}`, `{about}` — whatever language the team typed them in:
`{имя}`, `{ім'я}` and `{first_name}` are all `{name}`. The editor shows them in
the interface's language; storage does not care.

Filling them is the model's job when there is one, because a name or a city has
to change form to fit the sentence ("Привіт, Олено!", "у Львові"). The plain fill
here is the fallback: it puts the facts in as they are, and drops a placeholder
whose fact is missing together with the preposition in front of it, so "у {city}"
leaves no "у" hanging.
"""

import re
from collections.abc import Mapping

#: The placeholders a template may use, in the order the editor offers them.
PLACEHOLDERS: tuple[str, ...] = ("name", "city", "country", "company", "about")

#: Every spelling the team may type, in the interface's three languages.
ALIASES: dict[str, str] = {
    # English
    "name": "name",
    "first_name": "name",
    "firstname": "name",
    "city": "city",
    "country": "country",
    "company": "company",
    "brand": "company",
    "about": "about",
    # Russian
    "имя": "name",
    "город": "city",
    "страна": "country",
    "компания": "company",
    "о_человеке": "about",
    "о человеке": "about",
    # Ukrainian (with either apostrophe, or none)
    "ім'я": "name",
    "імʼя": "name",
    "ім’я": "name",
    "імя": "name",
    "місто": "city",
    "країна": "country",
    "компанія": "company",
    "про_людину": "about",
    "про людину": "about",
}

PLACEHOLDER = re.compile(r"\{\s*([^{}\n]{1,40}?)\s*\}")
DOUBLED = re.compile(r"\{\s*(\{[^{}\n]{1,40}\})\s*\}")


def canonical(name: str) -> str | None:
    return ALIASES.get(name.strip().lower())


def unknown_placeholders(text: str | None) -> list[str]:
    """What is in braces but is not a placeholder — it would be sent as typed."""
    return [m.group(0) for m in PLACEHOLDER.finditer(text or "") if canonical(m.group(1)) is None]


def normalize(text: str | None) -> str | None:
    """Every known placeholder in its canonical spelling; the rest untouched."""
    if text is None:
        return None

    def spell(match: re.Match[str]) -> str:
        name = canonical(match.group(1))
        return f"{{{name}}}" if name else match.group(0)

    # "{{name}}" is "{name}" typed by someone used to another template language.
    text = DOUBLED.sub(lambda m: m.group(1) if canonical(m.group(1)[1:-1]) else m.group(0), text)
    return PLACEHOLDER.sub(spell, text)


def used(text: str | None) -> set[str]:
    return {name for m in PLACEHOLDER.finditer(text or "") if (name := canonical(m.group(1)))}


#: A place or a company with nothing to put in it takes the short preposition in
#: front of it along ("у {city}", "in {city}", "з {company}"), and the space before.
TAKES_PREPOSITION = {"city", "country", "company"}


def _missing(name: str) -> re.Pattern[str]:
    token = rf"\{{\s*{re.escape(name)}\s*\}}"
    if name in TAKES_PREPOSITION:
        return re.compile(rf"(?:[ \t]+(?:[^\W\d_]{{1,3}}[ \t]+)?)?{token}", re.IGNORECASE)
    return re.compile(rf"[ \t]*{token}", re.IGNORECASE)


def fill(text: str | None, values: Mapping[str, str | None]) -> str:
    """
    Put the values in as they are. A placeholder without a value goes, with the
    preposition in front of it; an unknown one stays as typed.
    """
    if not text:
        return ""
    text = normalize(text) or ""
    for name in PLACEHOLDERS:
        value = (values.get(name) or "").strip()
        if value:
            text = re.sub(rf"\{{{name}\}}", lambda _m, v=value: v, text)
        else:
            text = _missing(name).sub("", text)
    return _repair(text)


def _repair(text: str) -> str:
    """The punctuation a dropped placeholder leaves behind: "Привіт, !" → "Привіт!"."""
    text = re.sub(r"[ \t]*,[ \t]*([!?.,])", r"\1", text)
    text = re.sub(r"[ \t]+([!?.,:;])", r"\1", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return "\n".join(line.strip() for line in text.split("\n")).strip()


# ----------------------------------------------------------- back to a template
def _forms(word: str, *, keep: int) -> re.Pattern[str] | None:
    """
    A word and its inflected forms, by stem: "Олена" also finds "Олено", "Львів"
    also "Львові". Crude on purpose — the model does this properly, and the user
    checks the result before it is saved.
    """
    word = word.strip()
    if len(word) < 3:
        return None
    stem = word[: max(keep, len(word) - 2)] if len(word) > keep else word
    return re.compile(rf"(?<!\w){re.escape(stem)}\w{{0,4}}(?!\w)", re.IGNORECASE)


def templatize(text: str | None, facts: Mapping[str, str | None]) -> str:
    """
    The person's own facts taken out of a message and replaced by placeholders:
    full name and first name → {name}, city, country, company. `{about}` is not
    guessed here: which sentences are about the person is the model's call.
    """
    if not text:
        return ""
    replacements: list[tuple[re.Pattern[str], str]] = []
    full = (facts.get("full_name") or "").strip()
    if full and " " in full:
        replacements.append((re.compile(re.escape(full), re.IGNORECASE), "{name}"))
    for key, placeholder, keep in (
        ("first_name", "{name}", 3),
        ("city", "{city}", 3),
        ("country", "{country}", 4),
    ):
        value = facts.get(key)
        pattern = _forms(value, keep=keep) if value else None
        if pattern:
            replacements.append((pattern, placeholder))
    company = (facts.get("company") or "").strip()
    if len(company) >= 3:
        replacements.append(
            (re.compile(rf"(?<!\w){re.escape(company)}(?!\w)", re.IGNORECASE), "{company}")
        )
    for pattern, placeholder in replacements:
        text = pattern.sub(placeholder, text)
    return text


# --------------------------------------------------------------- the model's fill
def literal_parts(template: str, *, shortest: int = 12) -> list[str]:
    """The template's own words between placeholders, the ones long enough to check."""
    parts = PLACEHOLDER.split(normalize(template) or "")
    # `split` with one group alternates text and placeholder names.
    texts = parts[0::2]
    chunks = [_core(chunk) for part in texts for chunk in _lines(part)]
    return [chunk for chunk in chunks if len(chunk) >= shortest]


def _core(chunk: str) -> str:
    """
    Without a short word at either end: the model may rightly turn "у {city}"
    into "в Одесі", and that is not a change to the team's wording.
    """
    return re.sub(r"^[^\W\d_]{1,3}\s+|\s+[^\W\d_]{1,3}$", "", chunk).strip()


def _lines(text: str) -> list[str]:
    return [line.strip() for line in text.split("\n") if line.strip()]


def kept_wording(template: str, filled: str, *, at_least: float = 0.75) -> bool:
    """
    Did the model leave the team's words alone? Most of the template's own lines
    must come back verbatim; a few may change where a missing fact was taken out.
    """
    parts = literal_parts(template)
    if not parts:
        return True
    squashed = re.sub(r"\s+", " ", filled)
    total = sum(len(part) for part in parts)
    kept = sum(len(part) for part in parts if re.sub(r"\s+", " ", part) in squashed)
    return kept / total >= at_least


def leftovers(text: str | None) -> bool:
    return bool(text and PLACEHOLDER.search(text) and used(text))
