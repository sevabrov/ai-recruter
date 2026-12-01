# ruff: noqa: E501 - the message templates read better unwrapped.
"""
Who writes the words of an outreach draft.

Two writers behind one protocol, chosen the way every other stage is chosen:

* `OpenAIOutreachWriter` — the model, whenever a key is configured. It writes the
  message from the lead's evidence, and on a language switch it *translates* the
  text the user already has, edits included, instead of starting over.
* `TemplateOutreachWriter` — hand-written templates in the interface's three
  languages, for when there is no key or the model fails.

Both also work with the team's own templates (`placeholders.py`): `fill` puts one
person's facts into a template, and `templatize` turns a message written to one
person back into a template for everybody. The model does it with the grammar
right ("Привіт, Олено!", "у Львові"); the templates put the facts in as they are.

One rule both keep: **a draft is in one language.** The lead's own words are
evidence, and they are usually in another language than the one the user wants
to write in; pasting them in as a quote is what made the old drafts read as three
languages at once. The model translates what it uses; the templates quote only a
phrase already in the target language and otherwise name the signal in their own
words.
"""

import json
import re
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from app.core.errors import ProviderAuthError, ProviderError, ProviderUnavailableError
from app.core.logging import get_logger
from app.models.common import (
    HIGH_QUALITY_THRESHOLD,
    OutreachChannel,
    OutreachLanguage,
    OutreachTone,
)
from app.models.lead import Lead
from app.services.extraction.language import detect_codes
from app.services.leads import placeholders

log = get_logger(__name__)

LANGUAGE_NAMES: dict[OutreachLanguage, str] = {
    OutreachLanguage.UK: "Ukrainian",
    OutreachLanguage.EN: "English",
    OutreachLanguage.RU: "Russian",
}


@dataclass(frozen=True)
class DraftText:
    """The words of a draft, before the service adds where they go."""

    body: str
    subject: str | None = None
    invite_note: str | None = None


@dataclass(frozen=True)
class DraftRequest:
    lead: Lead
    channel: OutreachChannel
    tone: OutreachTone
    language: OutreachLanguage
    #: The longest body the channel takes (None: email, no hard limit).
    max_length: int | None
    #: LinkedIn only: the connection note's limit; None means no note is wanted.
    invite_note_max_length: int | None


class OutreachWriter(Protocol):
    name: str

    async def write(self, request: DraftRequest) -> DraftText: ...

    async def translate(self, request: DraftRequest, text: DraftText) -> DraftText: ...

    async def fill(self, request: DraftRequest, template: DraftText) -> DraftText:
        """The team's template with this person's facts in it, its own words kept."""

    async def templatize(self, request: DraftRequest, text: DraftText) -> DraftText:
        """A message written to this person, with their facts made placeholders."""


# --------------------------------------------------------------------- tidy


def tidy(text: str | None) -> str:
    """
    One space between words, at most one blank line between paragraphs.

    Page text arrives with the page's own layout in it — runs of spaces, empty
    lines, tabs — and a draft that inherits them shows up as holes in the message.
    """
    if not text:
        return ""
    text = ungender(text.replace("\r\n", "\n").replace("\r", "\n"))
    lines = [re.sub(r"[ \t ]+", " ", line).strip() for line in text.split("\n")]
    joined = "\n".join(lines)
    return re.sub(r"\n{3,}", "\n\n", joined).strip()


#: "впевнений(-а)", "рад(а)": a split gender form is a form nobody writes in a
#: message. The model is told not to; this is the net for when it does anyway.
SPLIT_GENDER = re.compile(r"(?<=[а-яіїєґё])\s?\((?:-|/)?(?:а|я|ла|на)\)", re.IGNORECASE)


def ungender(text: str) -> str:
    return SPLIT_GENDER.sub("", text)


def one_line(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def shorten(text: str, limit: int | None) -> str:
    """Cut at a word boundary with an ellipsis, so a quote never ends mid-word."""
    if limit is None or len(text) <= limit:
        return text
    cut = text[: limit - 1]
    space = cut.rfind(" ")
    if space > limit // 2:
        cut = cut[:space]
    return cut.rstrip(" ,.;:-—\n") + "…"


def first_name(lead: Lead) -> str:
    return one_line(lead.name).split(" ")[0] or lead.name


def place(lead: Lead) -> str | None:
    return (lead.location.city or lead.location.country) if lead.location else None


# ----------------------------------------------------------------- templates

#: How each built-in signal is named in a message, per language. A requirement the
#: client wrote for a search is left out: its label is in the client's words.
SIGNAL_PHRASES: dict[str, dict[OutreachLanguage, str]] = {
    "beauty": {
        OutreachLanguage.UK: "ваша любов до б'юті-сфери",
        OutreachLanguage.EN: "your passion for beauty",
        OutreachLanguage.RU: "ваша любовь к бьюти-сфере",
    },
    "mlm": {
        OutreachLanguage.UK: "ваш досвід у мережевому бізнесі",
        OutreachLanguage.EN: "your experience in network marketing",
        OutreachLanguage.RU: "ваш опыт в сетевом бизнесе",
    },
    "recruiting": {
        OutreachLanguage.UK: "те, як ви залучаєте людей у команду",
        OutreachLanguage.EN: "the way you bring people into your team",
        OutreachLanguage.RU: "то, как вы привлекаете людей в команду",
    },
    "leadership": {
        OutreachLanguage.UK: "ваші лідерські якості",
        OutreachLanguage.EN: "your leadership",
        OutreachLanguage.RU: "ваши лидерские качества",
    },
    "personalBrand": {
        OutreachLanguage.UK: "ваш сильний особистий бренд",
        OutreachLanguage.EN: "your strong personal brand",
        OutreachLanguage.RU: "ваш сильный личный бренд",
    },
    "activity": {
        OutreachLanguage.UK: "те, як активно ви ведете сторінку",
        OutreachLanguage.EN: "how actively you run your page",
        OutreachLanguage.RU: "то, как активно вы ведёте страницу",
    },
}

#: Every phrase below is free of the speaker's grammatical gender: in Ukrainian
#: and Russian a past-tense "I saw" is "побачив" or "побачила", and the app does
#: not know which one the user is.
TEMPLATES: dict[OutreachLanguage, dict[str, Any]] = {
    OutreachLanguage.UK: {
        "and": "і",
        "generic": "ваш контент і те, як ви спілкуєтеся з аудиторією",
        "stood_out": "Що мене зацікавило: {what}.",
        "quote": "Особливо відгукнулося: «{quote}»",
        "high": "Ми зараз розширюємо б'юті-команду{in_place}, і ваш профіль — саме те, що ми шукаємо.",
        "low": "Ми зараз розширюємо б'юті-команду{in_place}, і ваш досвід здається дуже доречним.",
        "in_place": " у {place}",
        "open": {
            OutreachTone.WARM: "Привіт, {first}! 👋\n\nВаш профіль трапився мені на очі — і дуже сподобався ✨",
            OutreachTone.DIRECT: "Привіт, {first}!",
            OutreachTone.FORMAL: "Добрий день, {first}!",
        },
        "close": {
            OutreachTone.WARM: "Може, поспілкуємося коротко цього тижня? ☕ Без жодного тиску, просто знайомство 🙂",
            OutreachTone.DIRECT: "Маєте 15 хвилин на дзвінок цього тижня?",
            OutreachTone.FORMAL: "Із задоволенням домовлюся про дзвінок у зручний для вас час.",
        },
        "subject": "{first}, коротке запитання про вашу б'юті-команду",
        "invite_greeting": {
            OutreachTone.WARM: "Привіт, {first}! 👋",
            OutreachTone.DIRECT: "Привіт, {first}!",
            OutreachTone.FORMAL: "Добрий день, {first}!",
        },
        "invite_body": "Ваша робота зацікавила мене — ми розширюємо б'юті-команду{in_place}.",
        "invite_ask": {
            OutreachTone.WARM: "Додамося в контакти? 🙂",
            OutreachTone.DIRECT: "Додамося в контакти?",
            OutreachTone.FORMAL: "Чи не заперечуєте, якщо додамося в контакти?",
        },
    },
    OutreachLanguage.EN: {
        "and": "and",
        "generic": "your content and the way you talk to your audience",
        "stood_out": "What stood out to me: {what}.",
        "quote": "This one especially resonated: “{quote}”",
        "high": "We're growing our beauty team{in_place}, and your profile is exactly what we're looking for.",
        "low": "We're growing our beauty team{in_place}, and your experience looks like a great fit.",
        "in_place": " in {place}",
        "open": {
            OutreachTone.WARM: "Hi {first}! 👋\n\nI came across your profile and really enjoyed it ✨",
            OutreachTone.DIRECT: "Hi {first}!",
            OutreachTone.FORMAL: "Dear {first},",
        },
        "close": {
            OutreachTone.WARM: "Would you be up for a quick chat this week? ☕ No pressure at all, just getting to know each other 🙂",
            OutreachTone.DIRECT: "Open to a 15-minute call this week?",
            OutreachTone.FORMAL: "I would be glad to arrange a call at your convenience.",
        },
        "subject": "{first}, a quick question about your beauty team",
        "invite_greeting": {
            OutreachTone.WARM: "Hi {first}! 👋",
            OutreachTone.DIRECT: "Hi {first}!",
            OutreachTone.FORMAL: "Dear {first},",
        },
        "invite_body": "Your work caught my attention — we're growing our beauty team{in_place}.",
        "invite_ask": {
            OutreachTone.WARM: "Shall we connect? 🙂",
            OutreachTone.DIRECT: "Open to connecting?",
            OutreachTone.FORMAL: "Would you be open to connecting?",
        },
    },
    OutreachLanguage.RU: {
        "and": "и",
        "generic": "ваш контент и то, как вы общаетесь с аудиторией",
        "stood_out": "Что меня зацепило: {what}.",
        "quote": "Особенно откликнулось: «{quote}»",
        "high": "Мы сейчас расширяем бьюти-команду{in_place}, и ваш профиль — именно то, что мы ищем.",
        "low": "Мы сейчас расширяем бьюти-команду{in_place}, и ваш опыт кажется очень подходящим.",
        "in_place": " в {place}",
        "open": {
            OutreachTone.WARM: "Привет, {first}! 👋\n\nВаш профиль попался мне на глаза — и очень понравился ✨",
            OutreachTone.DIRECT: "Привет, {first}!",
            OutreachTone.FORMAL: "Добрый день, {first}!",
        },
        "close": {
            OutreachTone.WARM: "Может, коротко пообщаемся на этой неделе? ☕ Без всякого давления, просто знакомство 🙂",
            OutreachTone.DIRECT: "Есть 15 минут на звонок на этой неделе?",
            OutreachTone.FORMAL: "С удовольствием договорюсь о звонке в удобное для вас время.",
        },
        "subject": "{first}, короткий вопрос о вашей бьюти-команде",
        "invite_greeting": {
            OutreachTone.WARM: "Привет, {first}! 👋",
            OutreachTone.DIRECT: "Привет, {first}!",
            OutreachTone.FORMAL: "Добрый день, {first}!",
        },
        "invite_body": "Ваша работа меня заинтересовала — мы расширяем бьюти-команду{in_place}.",
        "invite_ask": {
            OutreachTone.WARM: "Добавимся в контакты? 🙂",
            OutreachTone.DIRECT: "Добавимся в контакты?",
            OutreachTone.FORMAL: "Не возражаете, если добавимся в контакты?",
        },
    },
}

#: How much of the lead's own words a template quotes back, when it may.
QUOTE_MAX_LENGTH = 140


class TemplateOutreachWriter:
    """The no-model writer: fixed sentences, the lead's facts, one language."""

    name = "template"

    async def write(self, request: DraftRequest) -> DraftText:
        return self.compose(request)

    async def translate(self, request: DraftRequest, text: DraftText) -> DraftText:
        # Templates cannot translate free text, but they say the same thing in
        # every language: the new draft carries the same facts as the old one.
        return self.compose(request)

    async def fill(self, request: DraftRequest, template: DraftText) -> DraftText:
        return self.fill_plainly(request, template)

    async def templatize(self, request: DraftRequest, text: DraftText) -> DraftText:
        facts = person_facts(request.lead)

        def strip(value: str | None) -> str | None:
            return placeholders.templatize(value, facts) or None

        return DraftText(
            body=strip(text.body) or "",
            subject=strip(text.subject),
            invite_note=strip(text.invite_note),
        )

    def fill_plainly(self, request: DraftRequest, template: DraftText) -> DraftText:
        """The facts as they are; `{about}` is the sentence the built-in drafts use."""
        values = self.values(request)
        return DraftText(
            body=placeholders.fill(template.body, values),
            subject=placeholders.fill(template.subject, values) or None,
            invite_note=placeholders.fill(template.invite_note, values) or None,
        )

    def values(self, request: DraftRequest) -> dict[str, str | None]:
        lead, lang = request.lead, request.language
        facts = person_facts(lead)
        return {
            "name": facts["first_name"],
            "city": facts["city"],
            "country": facts["country"],
            "company": facts["company"],
            "about": TEMPLATES[lang]["stood_out"].format(what=self._strengths(lead, lang)),
        }

    def compose(self, request: DraftRequest) -> DraftText:
        lead, tone, lang = request.lead, request.tone, request.language
        words = TEMPLATES[lang]
        first = first_name(lead)
        where = place(lead)
        in_place = words["in_place"].format(place=where) if where else ""

        paragraphs = [words["open"][tone].format(first=first)]
        what = self._strengths(lead, lang)
        quote = self._quote(lead, lang)
        middle = [words["stood_out"].format(what=what)]
        if quote:
            middle.append(words["quote"].format(quote=quote))
        relevance = words["high" if lead.score >= HIGH_QUALITY_THRESHOLD else "low"]
        middle.append(relevance.format(in_place=in_place))
        paragraphs.append(" ".join(middle))
        paragraphs.append(words["close"][tone])

        body = shorten(tidy("\n\n".join(paragraphs)), request.max_length)
        subject = (
            words["subject"].format(first=first)
            if request.channel is OutreachChannel.EMAIL
            else None
        )
        note = (
            self._invite_note(request, first, in_place) if request.invite_note_max_length else None
        )
        return DraftText(body=body, subject=subject, invite_note=note)

    @staticmethod
    def _strengths(lead: Lead, lang: OutreachLanguage) -> str:
        words = TEMPLATES[lang]
        detected = sorted(
            (s for s in lead.signals if s.detected and s.type in SIGNAL_PHRASES),
            key=lambda s: s.confidence,
            reverse=True,
        )
        phrases = [SIGNAL_PHRASES[s.type][lang] for s in detected[:2]]
        if not phrases:
            return words["generic"]
        return f" {words['and']} ".join(phrases)

    @staticmethod
    def _quote(lead: Lead, lang: OutreachLanguage) -> str | None:
        """The lead's strongest evidence, only if it is already in this language."""
        strongest = sorted(
            (s for s in lead.signals if s.detected and s.evidence),
            key=lambda s: s.confidence,
            reverse=True,
        )
        for signal in strongest:
            quote = one_line(signal.evidence).strip('"“”«» ')
            codes = detect_codes(quote)
            if quote and codes and codes[0] == lang.value:
                return shorten(quote, QUOTE_MAX_LENGTH)
        return None

    @staticmethod
    def _invite_note(request: DraftRequest, first: str, in_place: str) -> str:
        """
        Longest first: each shorter version drops what matters least, so a long
        city name costs the place, never the greeting or the question.
        """
        words = TEMPLATES[request.language]
        limit = request.invite_note_max_length or 0
        greeting = words["invite_greeting"][request.tone].format(first=first)
        ask = words["invite_ask"][request.tone]
        candidates = [
            f"{greeting} {words['invite_body'].format(in_place=in_place)} {ask}",
            f"{greeting} {words['invite_body'].format(in_place='')} {ask}",
            f"{greeting} {ask}",
        ]
        for note in candidates:
            if len(note) <= limit:
                return note
        return shorten(f"{greeting} {ask}", limit)


# ---------------------------------------------------------------------- model

WRITE_PROMPT = """\
You write the first message a recruiter sends to a person they found online. The \
recruiter is growing a team in beauty and direct selling (network marketing) and \
is reaching out to someone whose public profile suggests they would fit.

HARD RULES — check the finished message against each one before answering:
1. Language: the whole message is in {language}, and only in {language}. The \
profile facts may be in other languages: translate what you use, and never paste \
a phrase, quote or hashtag in another language. Personal names, brand names and \
city names stay as they are.
2. The writer's gender is unknown. In Ukrainian and Russian NO first-person verb \
or adjective may show it: no past tense about yourself ("побачила", "побачив", \
"звернула увагу", "увидел", "заметила", "натрапив"), no "рад/рада", \
"впевнений/впевнена", "уверен/уверена", and no split forms like "впевнений(-а)". \
Write about the person instead ("Ваш профіль трапився мені на очі", "Ваш профиль \
попался мне на глаза") or use present tense ("думаю", "мне кажется", "бачу, що").
3. Ukrainian and Russian: address the person with the polite "ви"/"вы" (written \
"Ви"/"Вы" in the formal tone), never "ти"/"ты".
4. Nothing invented: only what the facts say. No promises of income or results.

CONTENT:
- Greet the person by their first name in the right grammatical form (Ukrainian \
vocative: "Кириле", "Олено"). If first_name is not a person's name (a brand, a \
job title, a shop), greet without a name.
- Mention one or two concrete things from their profile that genuinely stand out, \
in your own words.
- Say briefly why you are writing: you are growing a beauty team and they look \
like a great fit.
- End with one light, easy question (a short chat or call).

TONE: {tone_rules}

FORMAT:
- Plain text for a {channel}. No markdown, no headings, no hashtags, no \
placeholders like [Name], no signature.
- 3 or 4 short paragraphs, separated by exactly one blank line. A greeting may be \
its own short line.
- The body must be under {body_limit} characters.
- subject: {subject_rule}
- invite_note: {invite_rule}
"""

TRANSLATE_PROMPT = """\
You translate an outreach message a recruiter is about to send, into {language}.

- Translate everything into natural, idiomatic {language} — the way a native \
speaker would write this message, not word for word. Every word must be \
{language}; personal names, brand names and city names stay as they are.
- Keep the meaning, the facts, the tone, the emojis and the paragraph breaks. Do \
not add or drop content.
- Ukrainian and Russian: never mark the writer's gender with a past-tense verb or \
adjective, nor a split form like "впевнений(-а)"; rephrase where needed.
- The body must stay under {body_limit} characters; invite_note under \
{invite_limit} characters. An empty field stays empty.
"""

FILL_PROMPT = """\
You fill in a message template a recruiter's team wrote, for one person they \
found online. The template is in {language}, and the message stays in {language}.

The template has placeholders in curly braces:
- {{name}}: the person's first name. Always put it in when first_name is a \
person's name, in any language or alphabet: a Ukrainian or Russian name takes the \
grammatical form the sentence needs (vocative in a greeting: "Олено", \
"Кириле"); a name in another alphabet stays exactly as written ("Привіт, \
Rachael!"). Only when first_name is plainly not a person's name (a brand, a \
shop, a job title) leave it out and fix the punctuation around it ("Привіт, \
{{name}}!" becomes "Привіт!").
- {{city}}, {{country}}, {{company}}: from the facts, in the form the sentence \
needs ("у {{city}}" becomes "у Львові"), the place written the usual way in \
{language}.
- {{about}}: one short sentence about one or two concrete things that stand out \
on this person's profile, in your own words, in {language}. Translate what you \
use from the facts; never paste a phrase in another language.

HARD RULES — check the answer against each one:
1. Everything outside the placeholders stays exactly as the team wrote it: the \
same words, punctuation, emojis and line breaks. Do not improve, shorten, \
translate or reword it. A preposition right before a placeholder may change to \
fit ("у" / "в").
2. When a fact is missing (no city, say), leave out that placeholder and the \
words that only make sense with it ("у {{city}}"), so the sentence still reads \
naturally. Change nothing else.
3. Nothing invented: only what the facts say.
4. The writer's gender is unknown: in Ukrainian and Russian, nothing you write \
may show it (no "побачила", "рада", "впевнений(-а)").
5. No curly braces in the answer. The body stays under {body_limit} characters.

Answer with subject, body and invite_note: each is the matching template field, \
filled in. A field that is empty in the template stays an empty string.
"""

TEMPLATIZE_PROMPT = """\
A recruiter wants to reuse a message they wrote to one person as a template for \
other people. Turn it into a template by replacing this person's own details \
with placeholders:

- their name, in any grammatical form or spelling ("Олено", "Olena", "Олена \
Петренко") → {name}. Keep the punctuation around it: "Привіт, Олено!" → \
"Привіт, {name}!".
- their city → {city}, their country → {country}, their company or brand → \
{company}, keeping the preposition: "у Львові" → "у {city}".
- the sentence or sentences about this particular person's profile — what they \
post, their experience, what stood out — → a single {about}. Only if the \
message has such sentences.

Keep everything else exactly as written: the same words, language, punctuation, \
emojis and line breaks. Do not translate, improve or shorten anything. Use no \
placeholders other than {name}, {city}, {country}, {company}, {about}.

Answer with subject, body and invite_note, each the matching field of the \
message as a template. A field that is empty in the message stays an empty string.
"""

TONE_RULES: dict[OutreachTone, str] = {
    OutreachTone.WARM: (
        "Warm, friendly and personal, like a message from someone who really liked "
        "their page. Use 2 to 4 fitting emojis spread through the message (for "
        "example 👋 ✨ 💄 🙂 ☕), never more than one in a row."
    ),
    OutreachTone.DIRECT: (
        "Short, confident and to the point: no small talk, no flattery. At most one emoji, or none."
    ),
    OutreachTone.FORMAL: (
        "Polite and professional, formal address (Ви/Вы in Ukrainian and Russian). No emojis."
    ),
}

CHANNEL_NAMES: dict[OutreachChannel, str] = {
    OutreachChannel.INSTAGRAM_DM: "Instagram direct message",
    OutreachChannel.FACEBOOK_DM: "Facebook Messenger message",
    OutreachChannel.LINKEDIN_DM: "LinkedIn message",
    OutreachChannel.EMAIL: "email",
}

#: The model gets some room below each hard limit; the service still cuts.
LIMIT_MARGIN = 0.85
EMAIL_BODY_LIMIT = 1500
EVIDENCE_MAX = 300
SUMMARY_MAX = 600

RESPONSE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "subject": {"type": "string"},
        "body": {"type": "string"},
        "invite_note": {"type": "string"},
    },
    "required": ["subject", "body", "invite_note"],
}


def _limit(value: int | None, default: int) -> int:
    return int((value or default) * LIMIT_MARGIN)


def person_facts(lead: Lead) -> dict[str, str | None]:
    """The facts a template's placeholders stand for."""
    return {
        "first_name": first_name(lead),
        "full_name": one_line(lead.name),
        "city": lead.location.city if lead.location else None,
        "country": lead.location.country if lead.location else None,
        "company": lead.company,
    }


def lead_facts(lead: Lead) -> dict[str, Any]:
    """What the model may say about the person — their page, nothing else."""
    signals = [
        {
            "signal": signal.label or signal.type,
            "confidence": round(signal.confidence, 2),
            "evidence": shorten(one_line(signal.evidence), EVIDENCE_MAX) or None,
        }
        for signal in sorted(lead.signals, key=lambda s: s.confidence, reverse=True)
        if signal.detected and signal.type != "location"
    ]
    return {
        "first_name": first_name(lead),
        "full_name": one_line(lead.name),
        "headline": one_line(lead.headline) or None,
        "summary": shorten(one_line(lead.summary), SUMMARY_MAX) or None,
        "company": lead.company,
        "city": lead.location.city if lead.location else None,
        "country": lead.location.country if lead.location else None,
        "platforms": sorted({p.platform.value for p in lead.platforms}),
        "fit": "strong" if lead.score >= HIGH_QUALITY_THRESHOLD else "possible",
        "signals": signals,
    }


def _fields(text: DraftText) -> dict[str, str]:
    return {
        "subject": text.subject or "",
        "body": text.body,
        "invite_note": text.invite_note or "",
    }


class OpenAIOutreachWriter:
    """One structured Chat Completions call per draft. No SDK: one documented POST."""

    name = "openai"

    def __init__(
        self,
        api_key: str,
        *,
        model: str,
        endpoint: str = "https://api.openai.com/v1/chat/completions",
        timeout_seconds: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._key = api_key
        self._model = model
        self._endpoint = endpoint
        self._timeout = timeout_seconds
        self._client = client

    async def write(self, request: DraftRequest) -> DraftText:
        body_limit = _limit(request.max_length, EMAIL_BODY_LIMIT)
        system = WRITE_PROMPT.format(
            language=LANGUAGE_NAMES[request.language],
            tone_rules=TONE_RULES[request.tone],
            channel=CHANNEL_NAMES[request.channel],
            body_limit=body_limit,
            subject_rule=(
                "a short, personal email subject line in the same language."
                if request.channel is OutreachChannel.EMAIL
                else 'empty string "".'
            ),
            invite_rule=(
                "a LinkedIn connection-request note in the same language and tone, "
                f"one or two sentences, under {_limit(request.invite_note_max_length, 200)} "
                "characters."
                if request.invite_note_max_length
                else 'empty string "".'
            ),
        )
        user = json.dumps(lead_facts(request.lead), ensure_ascii=False)
        raw = await self._complete(system, user, temperature=0.5)
        return self._parse(raw, request)

    async def translate(self, request: DraftRequest, text: DraftText) -> DraftText:
        system = TRANSLATE_PROMPT.format(
            language=LANGUAGE_NAMES[request.language],
            body_limit=_limit(request.max_length, EMAIL_BODY_LIMIT),
            invite_limit=_limit(request.invite_note_max_length, 200),
        )
        user = json.dumps(
            {
                "subject": text.subject or "",
                "body": text.body,
                "invite_note": text.invite_note or "",
            },
            ensure_ascii=False,
        )
        raw = await self._complete(system, user, temperature=0.2)
        return self._parse(raw, request)

    async def fill(self, request: DraftRequest, template: DraftText) -> DraftText:
        system = FILL_PROMPT.format(
            language=LANGUAGE_NAMES[request.language],
            body_limit=_limit(request.max_length, EMAIL_BODY_LIMIT),
        )
        user = json.dumps(
            {"template": _fields(template), "person": lead_facts(request.lead)},
            ensure_ascii=False,
        )
        raw = await self._complete(system, user, temperature=0.3)
        text = DraftText(
            body=tidy(raw.get("body")),
            subject=one_line(raw.get("subject")) or None,
            invite_note=one_line(raw.get("invite_note")) or None,
        )
        if not text.body:
            raise ProviderError("The model returned an empty message", provider=self.name)
        # The promise of a template is the team's own words. A model that
        # rewrote them has not filled the template; the plain fill will.
        if not placeholders.kept_wording(template.body, text.body):
            raise ProviderError("The model reworded the template", provider=self.name)
        return text

    async def templatize(self, request: DraftRequest, text: DraftText) -> DraftText:
        user = json.dumps(
            {"message": _fields(text), "person": person_facts(request.lead)},
            ensure_ascii=False,
        )
        raw = await self._complete(TEMPLATIZE_PROMPT, user, temperature=0)
        body = tidy(raw.get("body"))
        if not body:
            raise ProviderError("The model returned an empty template", provider=self.name)
        return DraftText(
            body=body,
            subject=one_line(raw.get("subject")) or None,
            invite_note=one_line(raw.get("invite_note")) or None,
        )

    @staticmethod
    def _parse(raw: dict[str, Any], request: DraftRequest) -> DraftText:
        body = tidy(raw.get("body"))
        if not body:
            raise ProviderError("The model returned an empty message", provider="openai")
        subject = one_line(raw.get("subject")) or None
        note = one_line(raw.get("invite_note")) or None
        return DraftText(
            body=body,
            subject=subject if request.channel is OutreachChannel.EMAIL else None,
            invite_note=note if request.invite_note_max_length else None,
        )

    async def _complete(self, system: str, user: str, *, temperature: float) -> dict[str, Any]:
        payload = {
            "model": self._model,
            "temperature": temperature,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "outreach", "strict": True, "schema": RESPONSE_SCHEMA},
            },
        }
        client = self._client or httpx.AsyncClient(timeout=httpx.Timeout(self._timeout))
        try:
            response = await client.post(
                self._endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {self._key}"},
            )
        except httpx.HTTPError as error:
            raise ProviderUnavailableError(
                f"OpenAI request failed: {error}", provider=self.name
            ) from error
        finally:
            if self._client is None:
                await client.aclose()

        if response.status_code in (401, 403):
            raise ProviderAuthError("OpenAI rejected the API key", provider=self.name)
        if response.status_code >= 400:
            raise ProviderError(
                f"OpenAI answered {response.status_code}: {response.text[:300]}", provider=self.name
            )
        try:
            message = response.json()["choices"][0]["message"]
            if message.get("refusal"):
                raise ProviderError("The model refused to write the message", provider=self.name)
            return json.loads(message["content"])
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise ProviderError(
                "OpenAI returned an unreadable answer", provider=self.name
            ) from error
