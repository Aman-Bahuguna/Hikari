"""Agent tools, core side (M7): things she can do on the Mac, behind the app's safety tiers.

Requests are recognised in the user's words before the LLM sees them (English and common Hinglish), not left to the
model: a 4B local model calls tools unreliably, and a missed or invented call is worse here than a missed chat line.
Each call goes to the app as `tool.request` with a tier, and the reply gets a note so she talks about it truthfully:

- `open_app` (tier **act**): the app shows a confirm dialog; the app is opened only on `tool.confirm {approved}`.
- `timer.set` / `timer.cancel` / `timer.pause` / `timer.resume` / `timer.extend` (tier **read**: they only touch her own
  state, nothing on the Mac): run at once and logged. When a timer rings she says so herself, in a turn of her own.

Every call ends with `tool.result`, so the app's Activity log and "working" signal see the outcome. `tool.confirm
{callId: "*"}` (the panic hotkey) refuses everything still waiting.
"""

from __future__ import annotations

import asyncio
import logging
import math
import os
import re
import uuid
from bisect import bisect_left
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta, tzinfo
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

log = logging.getLogger("hikari.tools")

APP_DIRS = (
    Path("/Applications"),
    Path("/Applications/Utilities"),
    Path("/System/Applications"),
    Path("/System/Applications/Utilities"),
    Path.home() / "Applications",
)
# What people say → the app's real name (checked against what's installed).
APP_ALIASES = {
    "vs code": "Visual Studio Code",
    "vscode": "Visual Studio Code",
    "code": "Visual Studio Code",
    "chrome": "Google Chrome",
    "google chrome": "Google Chrome",
    "settings": "System Settings",
    "system preferences": "System Settings",
    "preferences": "System Settings",
    "mail": "Mail",
    "email": "Mail",
    "music": "Music",
    "apple music": "Music",
    "messages": "Messages",
    "imessage": "Messages",
    "facetime": "FaceTime",
    "notes": "Notes",
    "calendar": "Calendar",
    "photos": "Photos",
    "maps": "Maps",
    "finder": "Finder",
    "terminal": "Terminal",
    "iterm": "iTerm",
    "word": "Microsoft Word",
    "excel": "Microsoft Excel",
    "powerpoint": "Microsoft PowerPoint",
    "teams": "Microsoft Teams",
    "whatsapp": "WhatsApp",
    "calculator": "Calculator",
    "app store": "App Store",
}
_FINDER = "/System/Library/CoreServices/Finder.app"

_VERB = r"(?:open|launch|start|run|fire up|pull up|bring up)"
_HI_VERB = r"(?:khol(?:o|do|na|iye|ke)?|chalu karo|chala(?:o|do))"
_OPEN_EN = re.compile(
    rf"\b{_VERB}\s+(?:up\s+)?(?:the\s+|my\s+)?(?P<app>[a-z0-9][\w .+&-]{{0,40}}?)(?:\s+(?:app|application))?"
    r"(?=\s*$|\s*[.,!?]|\s+(?:and|then|please|pls|for me|now|na|yaar|real quick)\b)",
    re.IGNORECASE,
)
_OPEN_HI = re.compile(rf"(?:^|[,.!?]\s*)(?:zara\s+)?(?P<app>[a-z0-9][\w .+&-]{{0,40}}?)\s+{_HI_VERB}\b", re.IGNORECASE)
# "open Spotify" / "Hikari, can you launch Figma?": clearly asking, so a name we can't find is worth mentioning.
_ASKS_TO_OPEN = re.compile(
    r"^\W*(?:(?:hey\s+)?\w+,\s*)?(?:please\s+|pls\s+|can you\s+|could you\s+)?(?:open|launch)\b", re.I
)
_NOT_A_REQUEST = re.compile(r"\b(?:don'?t|do not|never|didn'?t|did you|have you|why did)\b", re.IGNORECASE)
_QUESTION_ABOUT_TIMER = re.compile(
    r"^\W*(?:what|why|how|when|where|who|which|is|are|was|were|does)\b"
    r"|^\W*do\s+(?:you|i|we|they|my|the|any|timers?|alarms?)\b"
    r"|^\W*(?:क्या\s+(?:मेरा|कोई|टाइमर)|कितना|कितनी|कितने|कब)\b",
    re.IGNORECASE,
)
_HAS_TIMER_TRIGGER = re.compile(
    r"\b(?:timers?|alarms?|reminders?|remind)\b|टाइमर|अलार्म|रिमाइंडर|याद\s*दिला|\byaad\s+dila",
    re.I,
)

_DIGITS = str.maketrans("०१२३४५६७८९’", "0123456789'")
_TOKEN_RX = re.compile(
    r"(?P<clock>\d{1,2}:\d{2})"
    r"|(?P<frac>\d+/[1-9]\d*)"
    r"|(?P<num>\d+(?:\.\d+)?)"
    r"|(?P<word>[a-zA-Z\u0900-\u0963\u0970-\u097f]+)"
    r"|(?P<punct>[,;&+/.!?।:-])"
    r"|(?P<other>\S)"
)

_EN_ONES = {
    w: i
    for i, w in enumerate(
        "zero one two three four five six seven eight nine "
        "ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split()
    )
}
_EN_TENS = {w: (i + 2) * 10 for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split())} | {
    "fourty": 40
}
_HI_1_TO_60 = (
    "एक दो तीन चार पाँच छह सात आठ नौ दस ग्यारह बारह तेरह चौदह पंद्रह सोलह सत्रह अठारह उन्नीस बीस "
    "इक्कीस बाईस तेईस चौबीस पच्चीस छब्बीस सत्ताईस अट्ठाईस उनतीस तीस इकतीस बत्तीस तैंतीस चौंतीस पैंतीस "
    "छत्तीस सैंतीस अड़तीस उनतालीस चालीस इकतालीस बयालीस तैंतालीस चवालीस पैंतालीस छियालीस सैंतालीस अड़तालीस "
    "उनचास पचास इक्यावन बावन तिरपन चौवन पचपन छप्पन सत्तावन अट्ठावन उनसठ साठ"
).split()
_HI_NUMS: dict[str, int] = {w: i for i, w in enumerate(_HI_1_TO_60, 1)} | {
    "पांच": 5, "छः": 6, "छे": 6, "पन्द्रह": 15, "अठाईस": 28, "सत्तर": 70, "पचहत्तर": 75, "अस्सी": 80, "नब्बे": 90, "सौ": 100,
    "ek": 1, "do": 2, "teen": 3, "char": 4, "chaar": 4, "paanch": 5, "panch": 5, "chhah": 6, "chhe": 6, "che": 6,
    "saat": 7, "aath": 8, "nau": 9, "das": 10, "gyarah": 11, "barah": 12, "baarah": 12, "terah": 13, "chaudah": 14,
    "pandrah": 15, "solah": 16, "satrah": 17, "atharah": 18, "unnis": 19, "unnees": 19, "bees": 20, "ikkis": 21,
    "bais": 22, "baees": 22, "teis": 23, "chaubis": 24, "pachees": 25, "pachchis": 25, "pachis": 25, "chhabbis": 26,
    "sattais": 27, "atthais": 28, "untis": 29, "tees": 30, "paintees": 35, "paintis": 35, "chalis": 40,
    "chaalees": 40, "paintalis": 45, "paintaalees": 45, "pachas": 50, "pachaas": 50, "pachpan": 55, "saath": 60,
    "sattar": 70, "assi": 80, "nabbe": 90, "sau": 100,
}  # fmt: skip

_UNITS: dict[str, tuple[str, float]] = {
    w: (kind, mult)
    for kind, mult, words in (
        ("ms", 0.001, "ms msec msecs millisecond milliseconds"),
        ("sec", 1.0, "sec secs second seconds sekand sekands सेकंड सेकेंड सेकण्ड सेकंड्स सेकेंड्स"),
        ("min", 60.0, "min mins minute minutes minat minats मिनट मिनट्स मिनिट"),
        ("hour", 3600.0, "hr hrs hour hours ghanta ghante ghanto ghanton घंटा घंटे घंटों घण्टा घण्टे घण्टों"),
        ("day", 86400.0, "day days din दिन दिनों"),
        ("week", 604800.0, "week weeks hafta hafte हफ़्ता हफ़्ते हफ्ता हफ्ते सप्ताह"),
    )
    for w in words.split()
}
_DIGIT_ONLY_UNITS: dict[str, tuple[str, float]] = {
    "s": ("sec", 1.0),
    "m": ("min", 60.0),
    "h": ("hour", 3600.0),
    "ms": ("ms", 0.001),
}
_CONNECTORS = frozenset("and aur और & +".split())
_TIMER_NOUNS = frozenset("timer alarm टाइमर अलार्म".split())
_TIMER_VERBS = frozenset("set start put make create run begin add schedule give".split())
_POLITE_LEAD = frozenset(
    (
        "hey hi hello ok okay hikari हिकारी नमस्ते हैलो please pls plz can could would will you do for me "
        "just now quickly also then zara ज़रा जरा yaar यार भाई mujhe मुझे मेरा मेरी मेरे अपना i want need to a an ek एक"
    ).split()
)
_POLITE_TAIL = frozenset(
    (
        "please pls plz now thanks thank you yaar na का की के लिए में ka ki ke liye mein "
        "लगा लगाओ लगाना लगाइए दो देना दीजिए laga lagao lagana do karo करो"
    ).split()
)
_VAGUE_DURATION_WORDS = frozenset("few some several bit while couple कुछ थोड़ी थोड़े थोड़ा देर".split())
_NEW_ACTION_VERBS = frozenset(
    (
        "open launch start run fire pull bring tell say play stop cancel close show check ask set "
        "kholo kholdo chalu chalao batao"
    ).split()
)

_CANCEL_TIMER = re.compile(
    r"\b(?:cancel|stop|clear|turn off|band karo)\b.{0,30}\b(?:timer|alarm)s?\b"
    r"|\b(?:timer|alarm)s?\s+(?:band|cancel|stop|clear)\s+kar(?:o|do|\s+do)\b",
    re.I,
)
_CANCEL_ALL = re.compile(r"\b(?:all|both|every|sab|sabhi|saare|sare)\b|सारे|सभी", re.I)
_MENTIONS_TIMER = re.compile(r"\b(?:timer|alarm)s?\b|टाइमर|अलार्म", re.I)
# What may stand between the verb and "timer": one short phrase, never a second request or a condition.
# Allow a colon inside clock times like `5:10 pm` while still stopping at clause-level colons.
_NO_CLAUSE_BREAK = r"(?:[^.,;:!?।]|(?<=\d):(?=\d))"
_SAME_PHRASE = (
    r"(?:(?!\b(?:and|then|aur|set|start|create|make|when|while|until|till|after|before|once|if)\b| और )"
    rf"{_NO_CLAUSE_BREAK}){{0,40}}"
)
_TIMER_NOUN = r"(?:\b(?:timer|alarm)s?\b|टाइमर|अलार्म)"
_AGAIN = r"(?:\b(?:phir|fir)(?:\s+se)?|\b(?:dobara|wapas)|फिर(?:\s+से)?|दोबारा|वापस)"
# The dotted letters arrive as one character or as two, and are often written without the dot.
_PAUSE_HI = r"पॉ(?:\u095b|\u091c\u093c?)"
_RESUME_HI = r"रि(?:\u095b|\u091c\u093c?)्यूम"
_MORE_HI = r"ब(?:\u095d|\u0922\u093c?)ा|जो(?:\u095c|\u0921\u093c?)"
_PAUSE_TIMER = re.compile(
    rf"\b(?:pause|hold(?!\s+on\b))\b{_SAME_PHRASE}{_TIMER_NOUN}"
    rf"|{_TIMER_NOUN}{_SAME_PHRASE}(?:\bpause\s+kar|\brok(?:o|\s+d[oe])?\b|\bruk(?:o|\s+ja(?:o|iye)?)\b)"
    rf"|{_TIMER_NOUN}{_SAME_PHRASE}(?:रोको|रोक\s*(?:दो|दे|दीजिए)|(?:{_PAUSE_HI})\s*कर)"
    rf"|(?:रोको|रोक\s*(?:दो|दे|दीजिए)|{_PAUSE_HI}){_SAME_PHRASE}{_TIMER_NOUN}",
    re.I,
)
# "timer chalu karo" without "phir"/"dobara" asks for a new timer, so it isn't here.
_RESUME_TIMER = re.compile(
    rf"\b(?:resume|continue|unpause)\b{_SAME_PHRASE}{_TIMER_NOUN}"
    rf"|{_TIMER_NOUN}{_SAME_PHRASE}\b(?:resume|continue|unpause)\s+kar"
    rf"|{_TIMER_NOUN}{_SAME_PHRASE}{_AGAIN}\s+(?:chalu|shuru|चालू|शुरू)"
    rf"|{_TIMER_NOUN}{_SAME_PHRASE}(?:{_RESUME_HI})"
    rf"|(?:{_RESUME_HI}){_SAME_PHRASE}{_TIMER_NOUN}",
    re.I,
)
# English "add" needs "to the … timer": "add a 10 minute timer" asks for a new one.
_EXTEND_TIMER = re.compile(
    rf"\badd\b(?:(?!{_TIMER_NOUN}){_NO_CLAUSE_BREAK}){{0,60}}\b(?:to|on|onto)\b"
    rf"(?:(?!{_TIMER_NOUN}){_SAME_PHRASE}){_TIMER_NOUN}"
    rf"|\b(?:extend|increase)\b{_SAME_PHRASE}{_TIMER_NOUN}"
    rf"|{_TIMER_NOUN}(?:(?!{_TIMER_NOUN}){_NO_CLAUSE_BREAK}){{0,40}}"
    rf"(?:\b(?:add|extend|increase)\s+kar|\b(?:badha|jod)(?:o|\s+d[oe])?\b|{_MORE_HI}|ऐड)"
    rf"|(?:\b(?:badha|jod)(?:o|\s+d[oe])\b|{_MORE_HI}){_SAME_PHRASE}{_TIMER_NOUN}",
    re.I,
)
_NEW_TIMER = re.compile(
    rf"\b(?:set|start|create|make|put|schedule|begin)\b{_SAME_PHRASE}{_TIMER_NOUN}"
    r"|\bremind me\b|याद\s*दिला|\byaad\s+dila",
    re.I,
)
_NEGATED = re.compile(r"\b(?:mat|nahi|nahin)\b|(?<!\S)(?:मत|नहीं)(?!\S)", re.I)
_SET_TIMER_INTENT = re.compile(
    r"(?:"
    r"\b(?:set|start|create|add|put|make|schedule|begin)\s+(?:me\s+|up\s+|on\s+)?"
    r"(?:a\s+|an\s+|another\s+|new\s+)?(?:[\w\s-]{0,30}\s+)?(?:timer|alarm|reminder)\b"
    r"|\bremind me (?:in|at|for)\b"
    r"|\bremind me to\s+[^.!?]{1,60}\s+(?:in|at|for)\s+\S"
    r"|\b(?:timer|alarm|reminder)\s+"
    r"(?:laga(?:o|\s+do)?|set\s+kar(?:o|\s+do)?|shuru\s+kar(?:o|\s+do)?|chalu\s+kar(?:o|\s+do)?)\b"
    r"|(?:टाइमर|अलार्म|रिमाइंडर)\s*(?:लगा(?:ओ|\s*दो)?|सेट\s*कर(?:ो|\s*दो)?|शुरू\s*कर(?:ो|\s*दो)?|चालू\s*कर(?:ो|\s*दो)?)"
    r"|बाद याद दिला|याद\s*दिला|\byaad\s+dila"
    r")",
    re.I,
)
_TIMER_QUESTION = re.compile(
    r"(?:"
    r"\b(?:how|what(?:'s)?|when(?:'s)?|which|where|is|are|does|has|have|will|any)\b"
    r"|\b(?:kitna|kitni|kitne|kab|kya|kaun|konsa|konsi|koi|bacha|bachi|bache|baaki|baki|khatam)\b"
    r"|(?:कितना|कितनी|कितने|कब|क्या|कौन|कोई|बाकी|बचा|बची|बचे|खत्म|पूरा)"
    r"|\?"
    r")",
    re.I,
)
_TIMER_STATUS = re.compile(
    r"(?:"
    r"\b(?:how much time|how long|how many (?:minutes?|mins?|seconds?|secs?|hours?|hrs?)|what(?:'s| is))\s+"
    r"(?:is\s+|are\s+)?(?:left|remaining)\b.{0,40}\b(?:timer|alarm)s?\b"
    r"|\b(?:how long|how much time)\s+(?:until|till|before)\b.{0,40}\b(?:timer|alarm)s?\b"
    r"|\b(?:time|minutes?|mins?|seconds?|secs?|hours?|hrs?)\s+(?:left|remaining)\b.{0,40}\b(?:timer|alarm)s?\b"
    r"|\b(?:is|are)\s+(?:my\s+|the\s+|any\s+)?[^.!?]{0,40}\b(?:timer|alarm)s?\s+"
    r"(?:still\s+)?(?:running|going|active|left)\b"
    r"|\b(?:what|which|any)\s+(?:timers?|alarms?)\s+(?:are\s+)?(?:running|active|set|left)\b"
    r"|(?:(?<!\bto )\bcheck|\bstatus of)\s+(?:my\s+|the\s+)?[^.!?]{0,30}\b(?:timer|alarm)s?\b"
    r"|\b(?:timer|alarm)s?\s+status\b"
    r"|\b(?:timer|alarm)s?\b.{0,30}\b(?:kitna|kitni|kitne)\s+"
    r"(?:time|samay|waqt|der|min(?:ute)?s?|sec(?:ond)?s?|ghante?)\s+(?:bacha|bachi|bache|baaki|baki|reh|raha|rahi)\b"
    r"|\b(?:kitna|kitni|kitne)\s+(?:time|samay|waqt|der|min(?:ute)?s?|sec(?:ond)?s?|ghante?)\s+"
    r"(?:bacha|bachi|bache|baaki|baki)\b.{0,30}\b(?:timer|alarm)s?\b"
    r"|\b(?:timer|alarm)s?\b.{0,20}\b(?:abhi\s+)?(?:chal raha|chal rahi|chal rahe|active|bacha)\s+(?:hai|hain)\b"
    r"|(?:टाइमर|अलार्म).{0,30}(?:कितना|कितनी|कितने)\s+"
    r"(?:समय|टाइम|वक्त|देर|मिनट|सेकंड|घंटे|घंटा)\s+(?:बचा|बची|बचे|बाकी|रह)"
    r"|(?:कितना|कितनी|कितने)\s+(?:समय|टाइम|वक्त|देर|मिनट|सेकंड|घंटे|घंटा)\s+"
    r"(?:बचा|बची|बचे|बाकी).{0,30}(?:टाइमर|अलार्म)"
    r"|(?:टाइमर|अलार्म).{0,20}(?:अभी\s+)?(?:चल रहा|चल रही|चल रहे|बचा)\s+(?:है|हैं)"
    r")",
    re.I,
)


def _is_timer_status_query(text: str) -> bool:
    """True when `text` asks about a timer's status rather than asking to create one."""
    if not _MENTIONS_TIMER.search(text):
        return False
    # Explicit creation commands ("Set a timer for 10 minutes to check my alarm",
    # "Can you set a 5 minute timer?", "Remind me in 5 minutes to check the timer")
    # must never be hijacked as status queries.
    if _SET_TIMER_INTENT.search(text):
        return False
    return bool(_TIMER_STATUS.search(text) or _TIMER_QUESTION.search(text))


_LABEL_STOPWORDS = frozenset(
    {
        "a", "an", "the", "my", "our", "this", "that", "one", "running", "active", "current", "remaining",
        "still", "on", "in", "for", "of", "to", "is", "are", "left", "all", "both", "every", "any", "cancel",
        "stop", "clear", "turn", "off", "check", "status", "timer", "timers", "alarm", "alarms", "please", "pls",
        "pause", "hold", "resume", "continue", "unpause", "extend", "increase", "add", "by", "more", "extra", "another",
        "mera", "mere", "meri", "wala", "wale", "wali", "ka", "ki", "ke", "mein", "me", "koi", "abhi",
        "sab", "sabhi", "saare", "sare", "band", "karo", "kar", "do", "kya", "hai", "hain", "chal", "raha",
        "rahi", "rahe", "kitna", "kitni", "kitne", "time", "samay", "waqt", "der", "bacha", "bachi", "bache",
        "rok", "roko", "ruk", "ruko", "phir", "fir", "se", "dobara", "wapas", "chalu", "shuru", "badha", "badhao",
        "jod", "jodo", "aur", "ko", "de",
        "मेरा", "मेरे", "मेरी", "वाला", "वाले", "वाली", "का", "की", "के", "में", "कोई", "अभी", "सभी", "सारे",
        "बंद", "करो", "रद्द", "कैंसल", "क्या", "है", "हैं", "चल", "रहा", "रही", "रहे", "कितना", "कितनी", "कितने",
        "समय", "टाइम", "वक्त", "देर", "बचा", "बची", "बचे", "बाकी", "टाइमर", "अलार्म",
        "रोक", "रोको", "पॉज़", "पॉज", "रिज़्यूम", "रिज्यूम", "फिर", "से", "दोबारा", "वापस", "चालू", "शुरू", "बढ़ा", "जोड़",
        "और", "को", "कर", "दो",
    }
)  # fmt: skip
MAX_TIMER_S = 24 * 3600
MAX_DETECT_CHARS = 8192  # bound event-loop parsing work on large pasted messages


@dataclass
class Call:
    tool: str
    tier: str  # read | act | sensitive (protocol ToolRequest.tier)
    summary: str  # exactly what the confirm dialog / Activity log shows
    args: dict
    call_id: str = field(default_factory=lambda: f"c-{uuid.uuid4().hex[:10]}")


@dataclass
class Detected:
    calls: list[Call]
    notes: list[str]  # for the LLM, with this message only (never stored)
    asks_delay: bool = False
    delay_subject: str | None = None
    timer_span: tuple[int, int] | None = None  # slice of `text` consumed by the timer request, if any
    multi_note: bool = False  # True when `notes` was merged from more than one finding
    reply: str | None = None  # filled by the hub only after the action has an outcome
    timer_at: datetime | None = None
    timer_kind: str = "timer"
    too_long: bool = False
    already_passed: bool = False


@dataclass(slots=True)
class _Tok:
    kind: str  # clock | frac | num | word | punct
    low: str
    start: int
    end: int


@dataclass(slots=True)
class _TimerMatch:
    seconds: int | None
    what: str | None
    unreadable: bool
    span: tuple[int, int]
    ends_at: float | None = None
    at_time: datetime | None = None
    kind: str = "timer"
    too_long: bool = False
    already_passed: bool = False


@dataclass(slots=True)
class _ClockSpec:
    hour: int
    minute: int
    explicit_24h: bool = False
    meridiem: str | None = None  # "am" | "pm" | "afternoon" | "night" | None
    day_offset: int | None = None  # 0=today, 1=tomorrow
    weekday: int | None = None  # 0=Monday .. 6=Sunday
    force_too_long: bool = False
    invalid: bool = False
    has_hi: bool = False


_PERIOD_WORDS: dict[str, str] = {
    "morning": "am",
    "subah": "am",
    "subeh": "am",
    "savere": "am",
    "सुबह": "am",
    "सवेरे": "am",
    "प्रातः": "am",
    "afternoon": "afternoon",
    "dopahar": "afternoon",
    "dopehar": "afternoon",
    "दोपहर": "afternoon",
    "evening": "pm",
    "shaam": "pm",
    "sham": "pm",
    "शाम": "pm",
    "night": "night",
    "tonight": "night",
    "raat": "night",
    "रात": "night",
}
_WEEKDAYS: dict[str, int] = {
    "monday": 0,
    "mon": 0,
    "सोमवार": 0,
    "tuesday": 1,
    "tue": 1,
    "tues": 1,
    "मंगलवार": 1,
    "wednesday": 2,
    "wed": 2,
    "बुधवार": 2,
    "thursday": 3,
    "thu": 3,
    "thurs": 3,
    "गुरुवार": 3,
    "बृहस्पतिवार": 3,
    "friday": 4,
    "fri": 4,
    "शुक्रवार": 4,
    "saturday": 5,
    "sat": 5,
    "शनिवार": 5,
    "sunday": 6,
    "sun": 6,
    "रविवार": 6,
    "इतवार": 6,
}
_BAJE_WORDS = frozenset(("बजे", "baje"))
_BAJKAR_WORDS = frozenset(("बजकर", "bajkar", "bajke"))
_CLOCK_NOUNS: dict[str, str] = {
    "alarm": "alarm",
    "अलार्म": "alarm",
    "reminder": "reminder",
    "रिमाइंडर": "reminder",
    "timer": "timer",
    "टाइमर": "timer",
}
_HI_CONNECTORS = frozenset(
    ("pe", "par", "ko", "ka", "ki", "ke", "mujhe", "me", "mein", "पर", "को", "का", "की", "के", "मुझे", "में")
)
_HI_TASK_TAIL = frozenset(("ka", "ki", "ke", "mujhe", "का", "की", "के", "मुझे"))
_YAAD_DILA_REQUEST = frozenset(
    (
        "दिला",
        "दिलाओ",
        "दिलाना",
        "दिलाइये",
        "दिलाइए",
        "दिलादो",
        "दिलादेना",
        "दिलादीजिए",
        "dila",
        "dilao",
        "dilana",
    )
)
_YAAD_PAST_AUX = frozenset(
    (
        "दिया",
        "दी",
        "दिए",
        "दिये",
        "दीं",
        "थी",
        "था",
        "थे",
        "diya",
        "di",
        "diye",
        "tha",
        "thi",
        "the",
        "gaya",
        "gayi",
        "gaye",
        "गया",
        "गई",
        "गए",
    )
)
_HI_PAST_AUX = _YAAD_PAST_AUX | frozenset(
    ("किया", "की", "किए", "kiya", "ki", "kiye", "लगाया", "लगाई", "लगाए", "lagaya", "lagayi", "lagaye")
)
_SELECTOR_TIMER_NOUNS = frozenset(
    ("alarm", "alarms", "timer", "timers", "reminder", "reminders", "अलार्म", "टाइमर", "रिमाइंडर")
)
_SELECTOR_LINKERS = frozenset(("ka", "ki", "ke", "pe", "par", "wala", "wale", "का", "की", "के", "पर", "वाला", "वाले"))
_SELECTOR_AFTER_TAIL = frozenset(("set", "running", "active", "left", "going", "still", "started"))


def local_timezone() -> tzinfo:
    """Return a rule-aware local timezone (ZoneInfo when discoverable) so DST transitions apply accurately."""
    tz_env = os.environ.get("TZ", "").strip()
    if tz_env:
        candidate = tz_env.lstrip(":")
        if "/zoneinfo/" in candidate:
            candidate = candidate.split("/zoneinfo/", 1)[1]
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            pass
    try:
        resolved = os.path.realpath("/etc/localtime")
        if "/zoneinfo/" in resolved:
            return ZoneInfo(resolved.split("/zoneinfo/", 1)[1])
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    try:
        etc_tz = Path("/etc/timezone").read_text(encoding="utf-8").strip()
        if etc_tz:
            return ZoneInfo(etc_tz)
    except (OSError, ZoneInfoNotFoundError, ValueError):
        pass
    return datetime.now().astimezone().tzinfo or UTC


def _aware_now(now: datetime | None) -> datetime:
    if now is None:
        return datetime.now(local_timezone())
    if now.tzinfo is not None:
        return now
    return now.replace(tzinfo=local_timezone())


def format_clock_time(dt: datetime, *, hindi: bool = False) -> str:
    """Format a timezone-aware wall-clock time naturally in English (`5 PM`, `5:30 PM`) or Hindi (`शाम 5:30 बजे`)."""
    h, m = dt.hour, dt.minute
    h12 = h % 12 or 12
    hm = f"{h12}" if m == 0 else f"{h12}:{m:02d}"
    if hindi:
        if 4 <= h < 12:
            period = "सुबह"
        elif 12 <= h < 17:
            period = "दोपहर"
        elif 17 <= h < 21:
            period = "शाम"
        else:
            period = "रात"
        return f"{period} {hm} बजे"
    suffix = "AM" if h < 12 else "PM"
    return f"{hm} {suffix}"


def _read_small_int(tokens: list[_Tok], i: int, *, hi: int = 59) -> tuple[int, int] | None:
    """Read an integer in `[0, hi]` from digits, English words, or Hindi/Hinglish words."""
    if i >= len(tokens):
        return None
    tok = tokens[i]
    if tok.kind == "num" and "." not in tok.low:
        try:
            v = int(tok.low)
        except ValueError:
            return None
        return (v, i + 1) if 0 <= v <= hi else None
    if tok.kind == "word":
        if (en := _read_under_100(tokens, i)) is not None and 0 <= en[0] <= hi:
            return en
        if (hv := _HI_NUMS.get(tok.low)) is not None and 0 <= hv <= hi:
            return hv, i + 1
    return None


def _read_day_prefix(tokens: list[_Tok], i: int) -> tuple[int | None, int | None, bool, int]:
    """Read optional day qualifier before/after a clock time: `(day_offset, weekday, force_too_long, next_i)`."""
    n = len(tokens)
    if i >= n:
        return None, None, False, i
    w = tokens[i].low
    if w in ("today", "aaj", "आज"):
        return 0, None, False, i + 1
    if w in ("tomorrow", "kal", "कल"):
        return 1, None, False, i + 1
    if w in ("parso", "parson", "परसों"):
        return None, None, True, i + 1
    if w == "day" and i + 2 < n and tokens[i + 1].low == "after" and tokens[i + 2].low == "tomorrow":
        return None, None, True, i + 3
    if w == "next" and i + 1 < n:
        nxt = tokens[i + 1].low
        if nxt == "week" or nxt in _WEEKDAYS:
            return None, None, True, i + 2
    if w in ("अगले", "agle") and i + 1 < n and tokens[i + 1].low in ("हफ्ते", "हफ़्ते", "सप्ताह", "hafte", "hafta"):
        return None, None, True, i + 2
    if w == "on" and i + 1 < n and (wd := _WEEKDAYS.get(tokens[i + 1].low)) is not None:
        return None, wd, False, i + 2
    if (wd := _WEEKDAYS.get(w)) is not None:
        return None, wd, False, i + 1
    return None, None, False, i


def _read_meridiem(tokens: list[_Tok], i: int) -> tuple[str | None, int]:
    """Read `am` / `pm` / `a.m.` / `p.m.` starting at `tokens[i]`."""
    n = len(tokens)
    if i >= n or tokens[i].kind != "word":
        return None, i
    w = tokens[i].low
    if w in ("am", "pm"):
        return w, i + 1
    if (
        w in ("a", "p")
        and i + 2 < n
        and tokens[i + 1].low == "."
        and tokens[i + 2].low == "m"
        and (i + 3 >= n or tokens[i + 3].low in (".", ",", "!", "?", ";", "।") or True)
    ):
        j = i + 3
        if j < n and tokens[j].low == ".":
            j += 1
        return f"{w}m", j
    return None, i


def _read_period_after(tokens: list[_Tok], i: int) -> tuple[str | None, int]:
    """Read optional trailing period (`in the morning`, `at night`, `morning`, `shaam ko`)."""
    n = len(tokens)
    j = i
    if j + 2 < n and tokens[j].low == "in" and tokens[j + 1].low == "the":
        if (p := _PERIOD_WORDS.get(tokens[j + 2].low)) is not None:
            return p, j + 3
    if j + 1 < n and tokens[j].low == "at" and tokens[j + 1].low == "night":
        return "night", j + 2
    if j < n and (p := _PERIOD_WORDS.get(tokens[j].low)) is not None:
        return p, j + 1
    return None, i


def _merge_day(
    d1: tuple[int | None, int | None, bool], d2: tuple[int | None, int | None, bool]
) -> tuple[int | None, int | None, bool]:
    return (
        d1[0] if d1[0] is not None else d2[0],
        d1[1] if d1[1] is not None else d2[1],
        d1[2] or d2[2],
    )


def _read_clock_time(tokens: list[_Tok], i: int, *, allow_bare: bool = False) -> tuple[_ClockSpec, int] | None:
    """Parse a clock time in English, Hinglish, or Hindi starting at `tokens[i]`.

    Returns `(spec, next_tok_idx)` or `None`. Never treats a duration like `20 minutes` as a clock time.
    """
    n = len(tokens)
    if i >= n:
        return None
    j = i
    day_off, wkday, force_tl, j = _read_day_prefix(tokens, j)
    if j < n and tokens[j].low in ("at", "for", "ko", "को", "pe", "par", "पर") and j > i:
        j += 1

    # Optional leading period word ("shaam 5 baje", "सुबह 7 बजे", "raat ko 10 baje")
    lead_period: str | None = None
    if j < n and (p := _PERIOD_WORDS.get(tokens[j].low)) is not None:
        if tokens[j].low == "tonight" and day_off is None:
            day_off = 0
        lead_period = p
        j += 1
        if j < n and tokens[j].low in ("ko", "ke", "ki", "को", "के", "की", "at"):
            j += 1
    if j >= n:
        return None

    has_hi = any("\u0900" <= ch <= "\u097f" for ch in tokens[j].low) or (
        lead_period is not None and any("\u0900" <= ch <= "\u097f" for ch in tokens[i].low)
    )

    tok = tokens[j]
    hour: int | None = None
    minute = 0
    explicit_24h = False
    is_bare_num = False
    has_clock_marker = False
    needs_clock_marker = False
    invalid = False
    rolled_across_12 = False
    k = j

    # 1. Special words: noon / midday / midnight
    if tok.low in ("noon", "midday"):
        hour, minute, explicit_24h, has_clock_marker, k = 12, 0, True, True, j + 1
    elif tok.low == "midnight":
        hour, minute, explicit_24h, has_clock_marker, k = 0, 0, True, True, j + 1
    # 2. Hindi/Hinglish fractional clock idioms: साढ़े 7 बजे, सवा 6 बजे, पौने 7 बजे, डेढ़ बजे, ढाई बजे
    # Require an explicit clock marker (`बजे`/`baje`, `बजकर`, AM/PM, or period word) and never match a duration unit.
    elif tok.low in ("साढ़े", "साढे", "sadhe", "saadhe", "सवा", "sawa", "sava", "पौने", "paune"):
        if (hv := _read_small_int(tokens, j + 1, hi=12)) is not None and 1 <= hv[0] <= 12:
            raw_h, k = hv
            if k < n and (
                _read_unit(tokens, k, after_digit=tokens[j + 1].kind == "num") is not None
                or tokens[k].low in _DIGIT_ONLY_UNITS
            ):
                return None
            if tok.low in ("साढ़े", "साढे", "sadhe", "saadhe"):
                hour, minute = raw_h, 30
            elif tok.low in ("सवा", "sawa", "sava"):
                hour, minute = raw_h, 15
            else:
                hour, minute = (12 if raw_h == 1 else raw_h - 1), 45
                rolled_across_12 = raw_h == 12
            needs_clock_marker = True
        else:
            return None
    elif tok.low in ("डेढ़", "dedh"):
        if j + 1 < n and (
            _read_unit(tokens, j + 1, after_digit=False) is not None or tokens[j + 1].low in _DIGIT_ONLY_UNITS
        ):
            return None
        hour, minute, needs_clock_marker, k = 1, 30, True, j + 1
    elif tok.low in ("ढाई", "dhai", "dhaai"):
        if j + 1 < n and (
            _read_unit(tokens, j + 1, after_digit=False) is not None or tokens[j + 1].low in _DIGIT_ONLY_UNITS
        ):
            return None
        hour, minute, needs_clock_marker, k = 2, 30, True, j + 1
    # 3. English spoken: "half past six", "[a] quarter past/to 7", "10 past/to 7"
    elif tok.low == "half" and j + 1 < n and tokens[j + 1].low == "past":
        if (hv := _read_small_int(tokens, j + 2, hi=12)) is not None and 1 <= hv[0] <= 12:
            hour, minute, has_clock_marker, k = hv[0], 30, True, hv[1]
    elif (tok.low == "quarter" and j + 1 < n and tokens[j + 1].low in ("past", "to")) or (
        tok.low == "a" and j + 2 < n and tokens[j + 1].low == "quarter" and tokens[j + 2].low in ("past", "to")
    ):
        prep_idx = j + 1 if tok.low == "quarter" else j + 2
        prep = tokens[prep_idx].low
        if (hv := _read_small_int(tokens, prep_idx + 1, hi=12)) is not None and 1 <= hv[0] <= 12:
            if prep == "past":
                hour, minute = hv[0], 15
            else:
                hour, minute = (12 if hv[0] == 1 else hv[0] - 1), 45
                rolled_across_12 = hv[0] == 12
            has_clock_marker = True
            k = hv[1]
    # 4. HH:MM colon format
    elif tok.kind == "clock":
        h_s, m_s = tok.low.split(":", 1)
        h_v, m_v = int(h_s), int(m_s)
        if not (0 <= h_v <= 23 and 0 <= m_v <= 59):
            invalid = True
            hour, minute = h_v, m_v
        else:
            hour, minute = h_v, m_v
            if h_v == 0 or h_v >= 13 or h_s.startswith("0"):
                explicit_24h = True
        has_clock_marker = True
        k = j + 1
    # 5. Numeric or word hour (+ optional past/to, o'clock, spoken minutes, bajkar/baje)
    else:
        if (mv := _read_small_int(tokens, j, hi=59)) is not None:
            val, next_k = mv
            if next_k < n and tokens[next_k].low in ("past", "to") and 1 <= val <= 59:
                prep = tokens[next_k].low
                if (hv := _read_small_int(tokens, next_k + 1, hi=12)) is not None and 1 <= hv[0] <= 12:
                    if prep == "past":
                        hour, minute = hv[0], val
                    else:
                        hour, minute = (12 if hv[0] == 1 else hv[0] - 1), 60 - val
                        if minute == 60:
                            hour, minute = hv[0], 0
                        else:
                            rolled_across_12 = hv[0] == 12
                    has_clock_marker = True
                    k = hv[1]
            if hour is None and 0 <= val <= 23:
                # Reject immediately following duration unit ("20 minutes", "5 hours", "30s")
                if next_k < n and (
                    _read_unit(tokens, next_k, after_digit=tok.kind == "num") is not None
                    or tokens[next_k].low in _DIGIT_ONLY_UNITS
                ):
                    return None
                hour, k = val, next_k
                is_bare_num = True
                # "<h> o'clock" / "<h> o clock" / "<h> oclock"
                if k < n and tokens[k].low == "oclock":
                    has_clock_marker, is_bare_num, k = True, False, k + 1
                elif k + 1 < n and tokens[k].low == "o" and tokens[k + 1].low == "clock":
                    has_clock_marker, is_bare_num, k = True, False, k + 2
                elif k + 2 < n and tokens[k].low == "o" and tokens[k + 1].low == "'" and tokens[k + 2].low == "clock":
                    has_clock_marker, is_bare_num, k = True, False, k + 3
                # Spoken "<h> oh <1..9>" (e.g. "seven oh five")
                elif (
                    k + 1 < n
                    and tokens[k].low in ("oh", "o")
                    and 1 <= val <= 12
                    and (om := _read_small_int(tokens, k + 1, hi=9)) is not None
                    and 1 <= om[0] <= 9
                    and not (
                        om[1] < n
                        and (
                            _read_unit(tokens, om[1], after_digit=tokens[k + 1].kind == "num") is not None
                            or tokens[om[1]].low in _DIGIT_ONLY_UNITS
                        )
                    )
                ):
                    minute = om[0]
                    k = om[1]
                    is_bare_num = False
                    has_clock_marker = True
                # Spoken "<h> <m>" with AM/PM/period ("five thirty pm"), or bare "seven thirty" / "7 30"
                elif (sp_m := _read_small_int(tokens, k, hi=59)) is not None and 0 <= val <= 12:
                    m_after = _read_meridiem(tokens, sp_m[1])
                    p_after = _read_period_after(tokens, sp_m[1])
                    next_is_unit = sp_m[1] < n and (
                        _read_unit(tokens, sp_m[1], after_digit=tokens[k].kind == "num") is not None
                        or tokens[sp_m[1]].low in _DIGIT_ONLY_UNITS
                    )
                    looks_like_minutes = (
                        allow_bare
                        and 1 <= val <= 12
                        and not next_is_unit
                        and (10 <= sp_m[0] <= 59 or (tokens[k].kind == "num" and len(tokens[k].low) == 2))
                    )
                    if m_after[0] is not None or p_after[0] is not None or looks_like_minutes:
                        minute = sp_m[0]
                        k = sp_m[1]
                        is_bare_num = False
                        has_clock_marker = True
        else:
            return None

    if hour is None:
        return None

    # Hindi/Hinglish trailing markers: बजकर/bajkar/bajke <m> [मिनट/minutes], बजे/baje
    if k < n and tokens[k].low in _BAJKAR_WORDS:
        has_hi = has_hi or any("\u0900" <= ch <= "\u097f" for ch in tokens[k].low)
        has_clock_marker = True
        is_bare_num = False
        k += 1
        if (bm := _read_small_int(tokens, k, hi=59)) is not None:
            minute = bm[0]
            k = bm[1]
            if (
                k < n
                and _read_unit(tokens, k, after_digit=True) is not None
                and tokens[k].low
                in (
                    "min",
                    "mins",
                    "minute",
                    "minutes",
                    "मिनट",
                    "मिनिट",
                )
            ):
                k += 1
        else:
            invalid = True
    elif k < n and tokens[k].low in _BAJE_WORDS:
        has_hi = has_hi or any("\u0900" <= ch <= "\u097f" for ch in tokens[k].low)
        has_clock_marker = True
        is_bare_num = False
        k += 1

    # Explicit AM/PM
    meridiem, k_after_m = _read_meridiem(tokens, k)
    if meridiem is not None:
        has_clock_marker = True
        is_bare_num = False
        k = k_after_m
        if not (1 <= hour <= 12):
            invalid = True
    else:
        # Trailing period word ("7 in the morning", "10 at night", "5 tonight")
        p_trail, k_after_p = _read_period_after(tokens, k)
        if p_trail is not None:
            if tokens[k].low == "tonight" and day_off is None:
                day_off = 0
            meridiem = lead_period or p_trail
            has_clock_marker = True
            is_bare_num = False
            k = k_after_p
        elif lead_period is not None:
            meridiem = lead_period
            has_clock_marker = True
            is_bare_num = False

    # Flip AM/PM when subtracting minutes from 12 crossed noon/midnight ("quarter to 12 pm" -> 11:45 AM).
    if rolled_across_12 and meridiem == "pm":
        meridiem = "am"
    elif rolled_across_12 and meridiem == "am":
        meridiem = "pm"

    # Hindi/Hinglish fractional clock idioms must have a clock marker (`बजे`/`baje`, `बजकर`, AM/PM, or period).
    if needs_clock_marker and not has_clock_marker:
        return None

    # Bare number without am/pm, period, o'clock, baje, or HH:MM
    if is_bare_num and not has_clock_marker:
        if not allow_bare or not (1 <= hour <= 12):
            return None
        # Still reject if followed by a duration unit
        if k < n and (
            _read_unit(tokens, k, after_digit=tokens[j].kind == "num") is not None or tokens[k].low in _DIGIT_ONLY_UNITS
        ):
            return None

    # Optional trailing day qualifier ("7 am tomorrow", "5 pm today")
    if day_off is None and wkday is None and not force_tl:
        t_day, t_wk, t_tl, k_after_d = _read_day_prefix(tokens, k)
        if (t_day is not None or t_wk is not None or t_tl) and k_after_d > k:
            day_off, wkday, force_tl = _merge_day((day_off, wkday, force_tl), (t_day, t_wk, t_tl))
            k = k_after_d

    # Reject invalid bare hours outside 1..12 when meridiem/baje was present, or >23 otherwise
    if not invalid:
        if meridiem is not None and not (1 <= hour <= 12):
            invalid = True
        elif not (0 <= hour <= 23 and 0 <= minute <= 59):
            invalid = True
        elif tok.kind == "clock" and meridiem is None and not explicit_24h and not (1 <= hour <= 12):
            explicit_24h = True

    spec = _ClockSpec(
        hour=hour,
        minute=minute,
        explicit_24h=explicit_24h,
        meridiem=meridiem,
        day_offset=day_off,
        weekday=wkday,
        force_too_long=force_tl,
        invalid=invalid,
        has_hi=has_hi,
    )
    return spec, k


def _candidate_hours(spec: _ClockSpec) -> list[int]:
    h = spec.hour
    if spec.meridiem == "am":
        return [0 if h == 12 else h]
    if spec.meridiem == "pm":
        return [12 if h == 12 else h + 12]
    if spec.meridiem == "afternoon":
        return [12 if h == 12 else (h + 12 if 1 <= h <= 6 else h)]
    if spec.meridiem == "night":
        return [0 if h == 12 else (h + 12 if 6 <= h <= 11 else h)]
    if spec.explicit_24h:
        return [h]
    # Ambiguous 12-hour clock time (1..12 with no AM/PM or period): try both AM and PM.
    base = h % 12
    return [base, base + 12]


def _local_instants(d: date, h: int, m: int, tz: tzinfo) -> list[datetime]:
    """Return valid timezone-aware datetimes for wall-clock `(d, h, m)` in `tz`.

    Handles spring-forward gaps (snaps to first valid post-gap instant) and fall-back folds (both occurrences).
    """
    c0 = datetime(d.year, d.month, d.day, h, m, tzinfo=tz, fold=0)
    rt0 = c0.astimezone(UTC).astimezone(tz)
    if (rt0.date(), rt0.hour, rt0.minute) != (d, h, m):
        hi = int(rt0.timestamp())
        lo = hi - 4 * 3600
        target_key = (d, h, m)
        while lo < hi:
            mid = (lo + hi) // 2
            dt_mid = datetime.fromtimestamp(mid, tz)
            if (dt_mid.date(), dt_mid.hour, dt_mid.minute) >= target_key:
                hi = mid
            else:
                lo = mid + 1
        return [datetime.fromtimestamp(lo, tz)]
    c1 = datetime(d.year, d.month, d.day, h, m, tzinfo=tz, fold=1)
    if c0.timestamp() != c1.timestamp():
        return sorted((c0, c1), key=lambda dt: dt.timestamp())
    return [c0]


def _resolve_clock_time(spec: _ClockSpec, now: datetime) -> tuple[datetime | None, str]:
    """Resolve `_ClockSpec` relative to timezone-aware `now`.

    Returns `(target_dt, status)` where status is `"ok"`, `"too_long"`, or `"past"`.
    """
    if spec.force_too_long:
        return None, "too_long"
    tz = now.tzinfo
    assert tz is not None
    hours = _candidate_hours(spec)
    if spec.day_offset is not None:
        dates = [now.date() + timedelta(days=spec.day_offset)]
        # "12 tonight" / "aaj raat 12 baje" / "आज रात 1 बजे" refers to the upcoming night after midnight.
        if spec.day_offset == 0 and spec.meridiem == "night" and all(0 <= h <= 5 for h in hours):
            dates.append(now.date() + timedelta(days=1))
    elif spec.weekday is not None:
        delta = (spec.weekday - now.weekday()) % 7
        dates = [now.date() + timedelta(days=delta), now.date() + timedelta(days=delta + 7)]
    else:
        dates = [now.date(), now.date() + timedelta(days=1)]

    now_ts = now.timestamp()
    candidates: list[datetime] = []
    for d in dates:
        for h in hours:
            for inst in _local_instants(d, h, spec.minute, tz):
                if inst.timestamp() > now_ts:
                    candidates.append(inst)
    if not candidates:
        return None, "past" if spec.day_offset == 0 else "too_long"
    target = min(candidates, key=lambda dt: dt.timestamp())
    if target.timestamp() - now_ts > MAX_TIMER_S:
        return target, "too_long"
    return target, "ok"


def _tokenize(text: str) -> list[_Tok]:
    norm = text.translate(_DIGITS)
    return [_Tok(m.lastgroup or "word", m.group().lower(), m.start(), m.end()) for m in _TOKEN_RX.finditer(norm)]


def _skip_hyphen(tokens: list[_Tok], i: int) -> int:
    return i + 1 if i < len(tokens) and tokens[i].low == "-" else i


def _read_unit(tokens: list[_Tok], i: int, *, after_digit: bool) -> tuple[str, float, int] | None:
    if i >= len(tokens) or tokens[i].kind != "word":
        return None
    w = tokens[i].low
    if w in _DIGIT_ONLY_UNITS:
        return (*_DIGIT_ONLY_UNITS[w], i + 1) if after_digit else None
    if hit := _UNITS.get(w):
        return (*hit, i + 1)
    return None


def _read_under_100(tokens: list[_Tok], i: int) -> tuple[int, int] | None:
    if i >= len(tokens) or tokens[i].kind != "word":
        return None
    w = tokens[i].low
    if (v := _EN_ONES.get(w)) is not None:
        return v, i + 1
    if (tens := _EN_TENS.get(w)) is not None:
        j = _skip_hyphen(tokens, i + 1)
        if j < len(tokens) and tokens[j].kind == "word" and 1 <= _EN_ONES.get(tokens[j].low, 0) <= 9:
            return tens + _EN_ONES[tokens[j].low], j + 1
        return tens, i + 1
    return None


def _read_en_int(tokens: list[_Tok], i: int) -> tuple[int, int] | None:
    """Compositional English number words (`twenty five`, `twenty-five`, `one hundred and twenty`)."""
    j = i
    total = 0
    scaled = False

    def scale_lead(pos: int, allow_tens: bool) -> tuple[int, int] | None:
        if pos < len(tokens) and tokens[pos].low in ("a", "an"):
            return 1, pos + 1
        if allow_tens:
            return _read_under_100(tokens, pos)
        if pos < len(tokens) and (v := _EN_ONES.get(tokens[pos].low)) is not None and v >= 1:
            return v, pos + 1
        return None

    if lead := scale_lead(j, allow_tens=True):
        k = _skip_hyphen(tokens, lead[1])
        if k < len(tokens) and tokens[k].low == "thousand":
            total += lead[0] * 1000
            j = k + 1
            scaled = True

    k = j + 1 if scaled and j < len(tokens) and tokens[j].low == "and" else j
    if lead := scale_lead(k, allow_tens=False):
        m = _skip_hyphen(tokens, lead[1])
        if m < len(tokens) and tokens[m].low == "hundred":
            total += lead[0] * 100
            j = m + 1
            scaled = True

    k = j + 1 if scaled and j < len(tokens) and tokens[j].low == "and" else j
    if rem := _read_under_100(tokens, k):
        total += rem[0]
        j = rem[1]
    return (total, j) if j > i else None


def _read_word_fraction(tokens: list[_Tok], i: int) -> tuple[float, int] | None:
    """Standalone fractional phrases (`half an`, `a quarter of an`, `three-quarters`)."""
    n = len(tokens)
    if i >= n or tokens[i].kind != "word":
        return None
    j = i
    has_det = tokens[j].low in ("a", "an", "one")
    if has_det:
        j += 1
    if j < n and tokens[j].low in ("half", "quarter", "third"):
        val = 0.5 if tokens[j].low == "half" else 0.25 if tokens[j].low == "quarter" else 1.0 / 3.0
        j += 1
    elif not has_det and tokens[i].low in ("two", "three"):
        k = _skip_hyphen(tokens, i + 1)
        if k < n and tokens[k].low == "quarters" and tokens[i].low == "three":
            val, j = 0.75, k + 1
        elif k < n and tokens[k].low == "thirds" and tokens[i].low == "two":
            val, j = 2.0 / 3.0, k + 1
        else:
            return None
    else:
        return None
    if j < n and tokens[j].low == "of":
        j += 1
    if j < n and tokens[j].low in ("a", "an"):
        j += 1
    return val, j


def _parse_frac(raw: str) -> float | None:
    try:
        num_s, den_s = raw.split("/", 1)
        den = int(den_s)
        if den <= 0:
            return None
        val = int(num_s) / den
        return val if math.isfinite(val) else None
    except (ValueError, ZeroDivisionError, OverflowError):
        return None


def _parse_num(raw: str) -> float | None:
    try:
        val = float(raw)
        return val if math.isfinite(val) else None
    except (ValueError, OverflowError):
        return None


def _read_hi_scale(tokens: list[_Tok], i: int) -> tuple[float, int] | None:
    """Return `(multiplier, next_index)` for Hindi/Hinglish scale words (`सौ`/`sau`, `हज़ार`/`hazaar`)."""
    if i >= len(tokens) or tokens[i].kind != "word":
        return None
    w = tokens[i].low
    if w in ("सौ", "sau"):
        return 100.0, i + 1
    if w in ("हज़ार", "हजार", "hazar", "hazaar"):
        return 1000.0, i + 1
    return None


def _read_simple_base_number(tokens: list[_Tok], i: int) -> tuple[float, int] | None:
    if i >= len(tokens):
        return None
    if tokens[i].kind == "num":
        val = _parse_num(tokens[i].low)
        if val is None:
            return None
        if sc := _read_hi_scale(tokens, i + 1):
            return val * sc[0], sc[1]
        return val, i + 1
    if (v := _HI_NUMS.get(tokens[i].low)) is not None:
        if v < 100 and (sc := _read_hi_scale(tokens, i + 1)):
            return float(v) * sc[0], sc[1]
        return float(v), i + 1
    if en := _read_en_int(tokens, i):
        return float(en[0]), en[1]
    return None


def _unit_follows(tokens: list[_Tok], i: int, *, after_digit: bool = False) -> bool:
    return _read_unit(tokens, _skip_hyphen(tokens, i), after_digit=after_digit) is not None


def _read_mixed_tail(tokens: list[_Tok], i: int) -> tuple[float, int] | None:
    """`... and a half` / `... and 1/2` immediately before a unit (`one and a half hours`, `1 1/2 mins`)."""
    n = len(tokens)
    if i < n and tokens[i].kind == "frac":
        if (fv := _parse_frac(tokens[i].low)) is not None and _unit_follows(tokens, i + 1, after_digit=True):
            return fv, i + 1
    if i < n and tokens[i].low == "and":
        if i + 1 < n and tokens[i + 1].kind == "frac":
            if (fv := _parse_frac(tokens[i + 1].low)) is not None and _unit_follows(tokens, i + 2, after_digit=True):
                return fv, i + 2
        if (wf := _read_word_fraction(tokens, i + 1)) and _unit_follows(tokens, wf[1], after_digit=True):
            return wf[0], wf[1]
    return None


def _read_quantity(tokens: list[_Tok], i: int) -> tuple[float, bool, int] | None:
    if i >= len(tokens):
        return None
    tok = tokens[i]
    if tok.kind == "num":
        val = _parse_num(tok.low)
        if val is None:
            return None
        if "." not in tok.low and (mixed := _read_mixed_tail(tokens, i + 1)):
            return val + mixed[0], tokens[mixed[1] - 1].kind == "frac", mixed[1]
        return val, True, i + 1
    if tok.kind == "frac":
        val = _parse_frac(tok.low)
        if val is None:
            return None
        j = i + 1
        if j < len(tokens) and tokens[j].low == "of":
            j += 1
        if j < len(tokens) and tokens[j].low in ("a", "an"):
            j += 1
        return val, j == i + 1, j
    if tok.kind != "word":
        return None
    w = tok.low

    # Hindi / Hinglish fractional idioms: साढ़े तीन, सवा दो, पौने दो, सवा सौ, डेढ़ सौ, ढाई सौ, आधा.
    if w in ("साढ़े", "साढे", "sadhe", "saadhe"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 1.5 * sc[0], False, sc[1]
        if base := _read_simple_base_number(tokens, i + 1):
            # "साढ़े दो सौ" = 2.5 * 100 = 250; "साढ़े तीन" = 3.5.
            if base[1] > i + 2 and (scale := _read_hi_scale(tokens, base[1] - 1)):
                lead_val = base[0] / scale[0]
                return (lead_val + 0.5) * scale[0], False, base[1]
            return base[0] + 0.5, False, base[1]
        return None
    if w in ("सवा", "sawa", "sava"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 1.25 * sc[0], False, sc[1]
        if base := _read_simple_base_number(tokens, i + 1):
            if base[1] > i + 2 and (scale := _read_hi_scale(tokens, base[1] - 1)):
                lead_val = base[0] / scale[0]
                return (lead_val + 0.25) * scale[0], False, base[1]
            return base[0] + 0.25, False, base[1]
        return 1.25, False, i + 1
    if w in ("पौने", "paune"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 0.75 * sc[0], False, sc[1]
        if base := _read_simple_base_number(tokens, i + 1):
            if base[1] > i + 2 and (scale := _read_hi_scale(tokens, base[1] - 1)):
                lead_val = base[0] / scale[0]
                return (0.75 if lead_val <= 1 else lead_val - 0.25) * scale[0], False, base[1]
            return (0.75 if base[0] <= 1 else base[0] - 0.25), False, base[1]
        return 0.75, False, i + 1
    if w in ("पौना", "pauna", "चौथाई"):
        val = 0.25 if w == "चौथाई" else 0.75
        if sc := _read_hi_scale(tokens, i + 1):
            return val * sc[0], False, sc[1]
        return val, False, i + 1
    if w in ("एक", "ek") and i + 1 < len(tokens) and tokens[i + 1].low == "चौथाई":
        return 0.25, False, i + 2
    if w in ("आधा", "आधे", "aadha", "aadhe"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 0.5 * sc[0], False, sc[1]
        return 0.5, False, i + 1
    if w in ("डेढ़", "dedh"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 1.5 * sc[0], False, sc[1]
        return 1.5, False, i + 1
    if w in ("ढाई", "dhai", "dhaai"):
        if sc := _read_hi_scale(tokens, i + 1):
            return 2.5 * sc[0], False, sc[1]
        return 2.5, False, i + 1

    if wf := _read_word_fraction(tokens, i):
        return wf[0], False, wf[1]

    # "a couple (of) minutes"
    j = i + 1 if w in ("a", "an") else i
    if j < len(tokens) and tokens[j].low == "couple":
        k = j + 2 if j + 1 < len(tokens) and tokens[j + 1].low == "of" else j + 1
        return 2.0, False, k

    if en := _read_en_int(tokens, i):
        if mixed := _read_mixed_tail(tokens, en[1]):
            return en[0] + mixed[0], False, mixed[1]
        return float(en[0]), False, en[1]

    if (hv := _HI_NUMS.get(w)) is not None:
        if hv == 1 and i + 1 < len(tokens) and tokens[i + 1].low in ("सौ", "sau"):
            j = i + 2
            if (rem := _HI_NUMS.get(tokens[j].low if j < len(tokens) else "")) and rem < 100:
                return float(100 + rem), False, j + 1
            return 100.0, False, j
        if hv < 100 and (sc := _read_hi_scale(tokens, i + 1)):
            return float(hv) * sc[0], False, sc[1]
        return float(hv), False, i + 1

    if w in ("a", "an"):
        return 1.0, False, i + 1
    return None


def _read_segment(tokens: list[_Tok], i: int) -> tuple[str, float, int] | None:
    qty_hit = _read_quantity(tokens, i)
    if qty_hit is None:
        return None
    qty, is_digit, j = qty_hit
    j = _skip_hyphen(tokens, j)
    unit_hit = _read_unit(tokens, j, after_digit=is_digit)
    if unit_hit is None:
        return None
    unit_kind, mult, k = unit_hit
    # Post-unit fraction ("an hour and a half"), but NOT when another unit (incl. shorthand) follows.
    if k < len(tokens) and tokens[k].low in ("and", "&") and (wf := _read_word_fraction(tokens, k + 1)):
        if not _unit_follows(tokens, wf[1], after_digit=True):
            qty += wf[0]
            k = wf[1]
    secs = qty * mult
    if not math.isfinite(secs):
        return unit_kind, float(MAX_TIMER_S + 1), k
    return unit_kind, min(secs, 1e12), k


def _read_duration(tokens: list[_Tok], i: int) -> tuple[int, int, bool] | None:
    """Parse a maximal run of `<number> <unit>` segments starting at `tokens[i]`."""
    first = _read_segment(tokens, i)
    if first is None:
        return None
    seen = {first[0]}
    total = first[1]
    cur = first[2]
    duplicate = False
    n = len(tokens)
    while cur < n:
        sep = cur + 1 if tokens[cur].low == "," else cur
        if sep < n and tokens[sep].low in _CONNECTORS:
            sep += 1
        nxt = _read_segment(tokens, sep)
        if nxt is None:
            break
        if nxt[0] in seen:
            duplicate = True
        seen.add(nxt[0])
        total += nxt[1]
        cur = nxt[2]
    return int(round(min(total, 1e12))), cur, duplicate


def _starts_new_timer(tokens: list[_Tok], idx: int) -> bool:
    """True when `tokens[idx]` begins a separate timer/reminder request (`timer for`, `remind me in`)."""
    w = tokens[idx].low
    n = len(tokens)
    return (w in ("timer", "alarm") and idx + 1 < n and tokens[idx + 1].low in ("for", "of", "in", "on")) or (
        w == "remind" and idx + 2 < n and tokens[idx + 1].low == "me" and tokens[idx + 2].low in ("in", "after")
    )


def _has_duration_clue(tokens: list[_Tok]) -> bool:
    for idx, t in enumerate(tokens):
        if t.kind in ("num", "frac", "clock") or t.low in _VAGUE_DURATION_WORDS:
            return True
        if _read_unit(tokens, idx, after_digit=idx > 0 and tokens[idx - 1].kind == "num") is not None:
            return True
        if t.low not in ("a", "an") and _read_quantity(tokens, idx) is not None:
            return True
    return False


def _tail_has_unparsed_duration(tokens: list[_Tok], i: int) -> bool:
    """After a valid duration following `timer for` / `remind me in`, reject any dangling second part."""
    n = len(tokens)
    if i >= n:
        return False
    first = tokens[i]
    # A bare number, fraction, clock time, or unit (including shorthand `s`/`m`/`h`/`ms`) immediately after the parsed
    # duration means part failed to parse.
    if (
        first.kind in ("num", "frac", "clock")
        or first.low in _DIGIT_ONLY_UNITS
        or _read_unit(tokens, i, after_digit=False) is not None
    ):
        return True
    if _read_quantity(tokens, i) is not None and first.low not in ("a", "an", "do"):
        return True

    # Comma or connector ("and foo seconds", "and 30", ", foo seconds", ", 30"): only a new clause/verb is OK.
    if first.low == ",":
        after = i + 1
        while after < n and tokens[after].low in _POLITE_TAIL:
            after += 1
        if after >= n:
            return False
        if tokens[after].low in _CONNECTORS:
            return _tail_has_unparsed_duration(tokens, after)
        if (
            tokens[after].low in _NEW_ACTION_VERBS
            or _starts_new_timer(tokens, after)
            or tokens[after].low
            in (
                "i",
                "it",
                "we",
                "you",
                "he",
                "she",
                "they",
                "that",
                "this",
                "there",
                "so",
                "because",
                "while",
            )
        ):
            return False
        if tokens[after].kind in ("num", "frac", "clock"):
            return True
        clause = []
        for idx in range(after, n):
            t = tokens[idx]
            if t.low in (".", "!", "?", ";", "।") or t.low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, idx):
                break
            clause.append(t)
        return _has_duration_clue(clause)

    if first.low in _CONNECTORS:
        after = i + 1
        if after >= n:
            return True  # trailing "and" with missing second part
        if tokens[after].low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, after):
            return False  # e.g. "set a timer for 5 minutes and open VS Code"
        clause = []
        for idx in range(after, n):
            t = tokens[idx]
            if t.low in (".", "!", "?", ";", "।") or t.low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, idx):
                break
            clause.append(t)
        return True if not clause or _has_duration_clue(clause) else False

    # Unconnected trailing tokens before a clause break, e.g. "1 minute twentyish seconds" or "1 minute some seconds".
    if first.low in (".", "!", "?", ";", "।", "to", "for", "about", "because", "while", "so", "before", "after"):
        return False
    k = i
    while k < n and tokens[k].low in _POLITE_TAIL:
        k += 1
    if k >= n or tokens[k].low in (",", ".", "!", "?", ";", "।") or tokens[k].low in _CONNECTORS:
        if k < n and tokens[k].low in _CONNECTORS:
            return _tail_has_unparsed_duration(tokens, k)
        return False
    clause = []
    for t in tokens[k:]:
        if t.low in (",", ".", "!", "?", ";", "।") or t.low in _NEW_ACTION_VERBS:
            break
        clause.append(t)
    return any(_read_unit(clause, idx, after_digit=False) is not None for idx in range(len(clause)))


_GARBLED_NUM = re.compile(
    r"(?:zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen|"
    r"sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fourty|fifty|sixty|seventy|eighty|ninety|"
    r"hundred|thousand).+",
    re.IGNORECASE,
)


def _looks_like_unparsed_number(tok: _Tok) -> bool:
    w = tok.low
    return (
        tok.kind in ("num", "frac", "clock")
        or w in _HI_NUMS
        or w in _EN_ONES
        or w in _EN_TENS
        or w in _VAGUE_DURATION_WORDS
        or w in ("hundred", "thousand", "half", "quarter", "आधा", "आधे", "डेढ़", "ढाई", "सवा", "साढ़े", "पौने")
        or _GARBLED_NUM.fullmatch(w) is not None
    )


def _prefix_has_unparsed_duration(tokens: list[_Tok], dur_start: int) -> tuple[bool, int]:
    """Check tokens preceding `<DURATION> timer` for an unparsed leading part; also return span start token index."""
    if dur_start == 0:
        return False, 0
    # Walk back to the start of the current clause. A comma only splits clauses when it isn't a list separator
    # inside a broken compound duration ("foo hours, 30 minutes timer" vs "Open Chrome, 10 minute timer").
    clause_start = 0
    has_verb_after_comma = False
    for idx in range(dur_start - 1, -1, -1):
        w = tokens[idx].low
        if w in _TIMER_VERBS:
            has_verb_after_comma = True
        if w in (";", ".", "!", "?", "।"):
            clause_start = idx + 1
            break
        if (w == "," or w in ("and", "then", "aur", "और")) and idx > 0:
            prev = tokens[idx - 1]
            prev_is_unit = _read_unit(tokens, idx - 1, after_digit=idx >= 2 and tokens[idx - 2].kind == "num")
            prev_is_num = (
                prev.kind in ("num", "frac")
                or prev.low in _HI_NUMS
                or prev.low in _EN_ONES
                or prev.low in _EN_TENS
                or prev.low in ("half", "quarter", "hundred", "thousand", "आधा", "आधे", "डेढ़", "ढाई")
            )
            if has_verb_after_comma or (not prev_is_unit and not prev_is_num):
                clause_start = idx + 1
                break

    before = tokens[clause_start:dur_start]
    if not before:
        return False, dur_start

    # Strip trailing connector to inspect what sat before it ("foo minutes and 30 seconds timer", "1 and 30s timer").
    core = before[:-1] if before[-1].low in _CONNECTORS or before[-1].low == "," else before
    if before[-1].low in _CONNECTORS and not core:
        return True, clause_start
    if core:
        last_idx = clause_start + len(core) - 1
        if _read_unit(tokens, last_idx, after_digit=last_idx > 0 and tokens[last_idx - 1].kind == "num") is not None:
            return True, clause_start
        last = core[-1]
        is_article = last.low in ("a", "an", "ek", "एक") and len(before) == len(core)
        if not is_article and _looks_like_unparsed_number(last):
            return True, clause_start

    # If a timer-setting verb ("set", "start", "put on", "give me") appears in `before`, allow ordinary modifiers
    # ("the", "my", "quick", "pomodoro") while rejecting unparsed number/unit tokens anywhere after the verb.
    verb_pos = next((i for i in range(len(before) - 1, -1, -1) if before[i].low in _TIMER_VERBS), None)
    if verb_pos is not None:
        for offset in range(verb_pos + 1, len(before)):
            tok = before[offset]
            if tok.low in ("a", "an", "ek", "एक"):
                continue
            tok_idx = clause_start + offset
            if (
                _looks_like_unparsed_number(tok)
                or _read_unit(tokens, tok_idx, after_digit=tok_idx > 0 and tokens[tok_idx - 1].kind == "num")
                is not None
            ):
                return True, clause_start + verb_pos
        return False, clause_start + verb_pos

    # No verb before `<DURATION> timer`: refuse only when words before the number look like an unreadable
    # number or time unit (ordinary words like 'bhai', 'quick', 'another', 'turn on' are allowed).
    for offset, tok in enumerate(before):
        if tok.low in ("a", "an", "ek", "एक"):
            continue
        tok_idx = clause_start + offset
        # English verb "do" ("let's do a 25 minute timer", "can you do a 5 minute timer") is not Hindi "do" (2).
        if (
            tok.low == "do"
            and tok_idx + 1 < len(tokens)
            and tokens[tok_idx + 1].low in ("a", "an", "the", "my", "another", "quick")
        ):
            continue
        if (
            _looks_like_unparsed_number(tok)
            or _read_unit(tokens, tok_idx, after_digit=tok_idx > 0 and tokens[tok_idx - 1].kind == "num") is not None
        ):
            return True, clause_start
    return False, clause_start


def _extract_what_span(text: str, tokens: list[_Tok], i: int) -> tuple[str, int] | None:
    if i + 1 < len(tokens) and tokens[i].low == "to":
        start = tokens[i + 1].start
        raw = text[start:]
        m = re.match(r"([^.!?।]{1,60})", raw)
        if m:
            what = m.group(1).strip()
            if what:
                return what, start + m.end()
    return None


def _extract_what(text: str, tokens: list[_Tok], i: int) -> str | None:
    hit = _extract_what_span(text, tokens, i)
    return hit[0] if hit else None


def _match_prefix_triggers(tokens: list[_Tok]) -> list[tuple[int, int, bool, bool]]:
    """Return `(span_start_tok, dur_start_tok, is_remind, has_explicit_verb)` candidates."""
    out: list[tuple[int, int, bool, bool]] = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        w = tok.low
        # "remind me in/after ..."
        if w == "remind" and i + 2 < n and tokens[i + 1].low == "me" and tokens[i + 2].low in ("in", "after"):
            out.append((i, i + 3, True, True))
            continue
        # Hindi / Hinglish prefix: "टाइमर लगा दो 5 मिनट का" / "timer laga do 5 minute ka"
        if (
            w in _TIMER_NOUNS
            and i + 1 < n
            and tokens[i + 1].low
            in (
                "लगा",
                "लगाओ",
                "लगाना",
                "लगाइए",
                "सेट",
                "laga",
                "lagao",
                "lagana",
                "set",
            )
        ):
            j = i + 2
            while j < n and tokens[j].low in ("दो", "देना", "दीजिए", "कर", "करो", "do", "kar", "karo"):
                j += 1
            span_s = i - 1 if i > 0 and tokens[i - 1].low in ("एक", "ek", "a", "an") else i
            out.append((span_s, j, False, True))
            continue
        # "[set/start [a/an/second]] (timer|alarm) [on] (for|of|in) ..." or "set a timer <duration>"
        if w in ("timer", "alarm"):
            span_s = i
            has_verb = False
            for back in range(max(0, i - 4), i):
                if tokens[back].low in _TIMER_VERBS:
                    if all(
                        tokens[m].low in ("up", "on", "me", "a", "an", "the", "my", "another", "second", "new")
                        for m in range(back + 1, i)
                    ):
                        span_s = back
                        has_verb = True
                        break
            prep = i + 2 if i + 1 < n and tokens[i + 1].low == "on" else i + 1
            if prep < n and tokens[prep].low in ("for", "of", "in"):
                out.append((span_s, prep + 1, False, has_verb))
            elif has_verb:
                # "set a timer 5 minutes" or bare "set a timer" (only when no duration preceded `timer`)
                prev_unit = i > 0 and _read_unit(tokens, i - 1, after_digit=i >= 2 and tokens[i - 2].kind == "num")
                if not prev_unit:
                    out.append((span_s, prep, False, True))
            continue
    return out


def _index_durations(tokens: list[_Tok]) -> tuple[dict[int, tuple[int, int, bool]], dict[int, tuple[int, int, bool]]]:
    """Index all maximal duration runs in a single linear pass: `(by_start, by_end)`.

    `by_start[s] = (secs, end, dup)` and `by_end[end] = (secs, start, dup)`.
    """
    by_start: dict[int, tuple[int, int, bool]] = {}
    by_end: dict[int, tuple[int, int, bool]] = {}
    i, n = 0, len(tokens)
    while i < n:
        hit = _read_duration(tokens, i)
        if hit is None:
            i += 1
        else:
            secs, end, dup = hit
            by_start[i] = (secs, end, dup)
            by_end.setdefault(end, (secs, i, dup))
            i = max(i + 1, end)
    return by_start, by_end


_TAIL_SKIP = frozenset(("please", "pls", "plz", "now", "yaar", "na", ".", "!", "?", "।"))


def _extract_what_from_span(text: str, tokens: list[_Tok], i: int) -> tuple[str | None, int | None]:
    """Find `to <subject>` at or after `i` within the same reminder clause (stop at independent actions)."""
    for idx in range(i, len(tokens)):
        w = tokens[idx].low
        if w in (",", ".", "!", "?", ";", "।") or w in _NEW_ACTION_VERBS or _starts_new_timer(tokens, idx):
            return None, None
        if w == "to":
            hit = _extract_what_span(text, tokens, idx)
            return hit if hit else (None, None)
    return None, None


def _has_overlap(claimed: list[tuple[int, int]], span: tuple[int, int]) -> bool:
    idx = bisect_left(claimed, span)
    return (idx > 0 and span[0] < claimed[idx - 1][1]) or (idx < len(claimed) and claimed[idx][0] < span[1])


def _claim_span(claimed: list[tuple[int, int]], span: tuple[int, int]) -> bool:
    idx = bisect_left(claimed, span)
    if (idx > 0 and span[0] < claimed[idx - 1][1]) or (idx < len(claimed) and claimed[idx][0] < span[1]):
        return False
    claimed.insert(idx, span)
    return True


def _unreadable_tail_end(tokens: list[_Tok], start: int) -> int:
    """Exclusive end index of an unreadable timer tail, leaving independent app/timer commands intact."""
    end = len(tokens)
    for idx in range(start, len(tokens)):
        w = tokens[idx].low
        if w in (".", "!", "?", ";", "।"):
            end = idx
            break
        if w in _NEW_ACTION_VERBS or _starts_new_timer(tokens, idx):
            end = idx - 1 if idx > start and tokens[idx - 1].low in _CONNECTORS else idx
            break
    return max(start, end)


def _match_suffix_triggers(tokens: list[_Tok], dur_by_start: dict[int, tuple[int, int, bool]]) -> list[tuple[int, int]]:
    """Return `(dur_end_tok, span_end_tok)` where a suffix trigger (`[का] टाइमर`, `timer`, `बाद याद दिला`) sits."""
    out: list[tuple[int, int]] = []
    n = len(tokens)
    for i, tok in enumerate(tokens):
        w = tok.low
        if w in _TIMER_NOUNS:
            # Skip ordinal "a second timer for 5 minutes" when `for <duration>` follows `timer`.
            if (
                i >= 2
                and tokens[i - 1].low == "second"
                and tokens[i - 2].low in ("a", "the")
                and i + 2 < n
                and tokens[i + 1].low in ("for", "of", "in")
                and i + 2 in dur_by_start
            ):
                continue
            dur_end = i
            if dur_end > 0 and tokens[dur_end - 1].low in ("एक", "ek", "a", "an"):
                if dur_end >= 2 and tokens[dur_end - 2].low in ("का", "की", "के", "में", "ka", "ki", "ke", "mein"):
                    dur_end -= 2
                elif (
                    dur_end >= 3
                    and tokens[dur_end - 2].low in ("लिए", "liye")
                    and tokens[dur_end - 3].low in ("के", "ke")
                ):
                    dur_end -= 3
            elif dur_end >= 2 and tokens[dur_end - 1].low in ("लिए", "liye") and tokens[dur_end - 2].low in ("के", "ke"):
                dur_end -= 2
            elif dur_end > 0 and tokens[dur_end - 1].low in ("का", "की", "के", "में", "ka", "ki", "ke", "mein", "long"):
                dur_end -= 1
            span_end = i + 1
            while span_end < n and tokens[span_end].low in (
                "लगा",
                "लगाओ",
                "लगाना",
                "लगाइए",
                "दो",
                "देना",
                "दीजिए",
                "चाहिए",
                "laga",
                "lagao",
                "lagana",
                "do",
                "chahiye",
            ):
                span_end += 1
            out.append((dur_end, span_end))
        elif w in ("बाद", "में", "baad", "mein") and i + 1 < n:
            j = i + 1
            if tokens[j].low in ("मुझे", "mujhe") and j + 1 < n:
                j += 1
            if (
                j < n
                and tokens[j].low in ("याद", "yaad")
                and j + 1 < n
                and tokens[j + 1].low in _YAAD_DILA_REQUEST
                and not (j + 2 < n and tokens[j + 2].low in _YAAD_PAST_AUX)
            ):
                dur_end = i - 1 if i > 0 and tokens[i - 1].low in ("के", "ke") else i
                out.append((dur_end, j + 2))
    return out


def _in_question_clause(text: str, char_start: int) -> bool:
    sent_start = max((text.rfind(sep, 0, char_start) for sep in ".!?;।"), default=-1) + 1
    return _QUESTION_ABOUT_TIMER.search(text[sent_start:]) is not None


def _trim_hi_task(raw: str) -> str:
    """Trim leading/trailing Hindi/Hinglish postpositions from a reminder task phrase."""
    words = raw.strip(" ,.!?;।").split()
    while words and words[0].lower() in _HI_CONNECTORS:
        words.pop(0)
    while words and words[-1].lower() in _HI_TASK_TAIL:
        words.pop()
    return " ".join(words)


def _clock_to_match(
    spec: _ClockSpec,
    span: tuple[int, int],
    *,
    what: str | None,
    kind: str,
    now: datetime,
) -> _TimerMatch:
    if spec.invalid:
        return _TimerMatch(None, what, True, span, kind=kind)
    target, status = _resolve_clock_time(spec, now)
    if status == "past":
        return _TimerMatch(None, what, False, span, kind=kind, already_passed=True)
    if status == "too_long" or target is None:
        return _TimerMatch(None, what, False, span, at_time=target, kind=kind, too_long=True)
    seconds = max(1, int(round(target.timestamp() - now.timestamp())))
    return _TimerMatch(
        seconds,
        what,
        False,
        span,
        ends_at=target.timestamp(),
        at_time=target,
        kind=kind,
        too_long=False,
    )


def _day_prefix_back(tokens: list[_Tok], idx: int) -> int:
    """Walk back over an optional day qualifier immediately preceding `tokens[idx]` (`at`/`for`)."""
    if (
        idx >= 3
        and tokens[idx - 3].low == "day"
        and tokens[idx - 2].low == "after"
        and tokens[idx - 1].low == "tomorrow"
    ):
        return idx - 3
    if (
        idx >= 2
        and tokens[idx - 2].low == "next"
        and (tokens[idx - 1].low == "week" or tokens[idx - 1].low in _WEEKDAYS)
    ):
        return idx - 2
    if (
        idx >= 2
        and tokens[idx - 2].low in ("अगले", "agle")
        and tokens[idx - 1].low
        in (
            "हफ्ते",
            "हफ़्ते",
            "सप्ताह",
            "hafte",
            "hafta",
        )
    ):
        return idx - 2
    if idx >= 2 and tokens[idx - 2].low == "on" and tokens[idx - 1].low in _WEEKDAYS:
        return idx - 2
    if idx >= 1 and (
        tokens[idx - 1].low in ("today", "tomorrow", "aaj", "kal", "parso", "parson", "आज", "कल", "परसों")
        or tokens[idx - 1].low in _WEEKDAYS
    ):
        return idx - 1
    return idx


def _is_meridiem_dot(tokens: list[_Tok], idx: int) -> bool:
    """True for the dots inside `a.m.` / `p.m.` so sentence splitting keeps them intact."""
    if idx >= len(tokens) or tokens[idx].low != ".":
        return False
    if idx > 0 and idx + 1 < len(tokens) and tokens[idx - 1].low in ("a", "p") and tokens[idx + 1].low == "m":
        return True
    return idx >= 3 and tokens[idx - 1].low == "m" and tokens[idx - 2].low == "." and tokens[idx - 3].low in ("a", "p")


def _sentence_bounds(tokens: list[_Tok], pos: int) -> tuple[int, int]:
    start = pos
    while start > 0 and (tokens[start - 1].low not in (".", "!", "?", ";", "।") or _is_meridiem_dot(tokens, start - 1)):
        start -= 1
    end = pos
    while end < len(tokens) and (tokens[end].low not in (".", "!", "?", ";", "।") or _is_meridiem_dot(tokens, end)):
        end += 1
    return start, end


def _is_action_boundary(tokens: list[_Tok], start: int, sent_end: int) -> bool:
    """True when `tokens[start:sent_end]` holds only polite tail words or an independent action clause."""
    k = start
    while k < sent_end and tokens[k].low in _TAIL_SKIP:
        k += 1
    if k >= sent_end:
        return True
    if tokens[k].low == ",":
        k += 1
        while k < sent_end and tokens[k].low in _TAIL_SKIP:
            k += 1
        if k >= sent_end:
            return True
    if tokens[k].low in _CONNECTORS and k + 1 < sent_end:
        nxt = k + 1
        return tokens[nxt].low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, nxt)
    return tokens[k].low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, k)


def _is_in_remind_span(claimed: list[tuple[int, int]], span: tuple[int, int]) -> bool:
    return _has_overlap(claimed, span)


def _asks_second_clock(tokens: list[_Tok], start_k: int, end_k: int, bounds: tuple[int, int]) -> bool:
    """True when the clock time at `tokens[start_k:end_k]` is one of two in the same request ("7 am and another for
    8 am", "7 aur 8 baje ka alarm"). Setting only one of them would lose the other without a word."""
    ss, sent_end = bounds
    k = end_k
    if k < sent_end and tokens[k].low == ",":
        k += 1
    if k < sent_end and tokens[k].low in _CONNECTORS:
        k += 1
    if k > end_k and k < sent_end and not _starts_new_timer(tokens, k):
        while k < sent_end and tokens[k].low in ("another", "one", "a", "second", "also", "for", "at", "ek", "एक"):
            k += 1
        hit = _read_clock_time(tokens, k, allow_bare=True) if k < sent_end else None
        if hit is not None and hit[1] <= sent_end:
            after = hit[1]
            if after < sent_end and tokens[after].low in ("to", "for", "ka", "ki", "ke", "का", "की", "के"):
                return True
            if _is_action_boundary(tokens, after, sent_end):
                return True
    if start_k - 2 >= ss and tokens[start_k - 1].low in _CONNECTORS:
        for j in range(max(ss, start_k - 9), start_k - 1):
            hit = _read_clock_time(tokens, j, allow_bare=tokens[start_k - 2].kind == "num")
            if hit is not None and hit[1] == start_k - 1:
                return True
    return False


def _detect_clock_triggers(
    text: str,
    tokens: list[_Tok],
    *,
    now: datetime,
    allow_questions: bool,
    claimed: list[tuple[int, int]],
) -> list[_TimerMatch]:
    """Match strictly intent-gated clock-time alarms and reminders in English, Hinglish, and Hindi."""
    out: list[_TimerMatch] = []
    n = len(tokens)

    def add(m: _TimerMatch) -> None:
        if not allow_questions and _in_question_clause(text, m.span[0]):
            return
        if _claim_span(claimed, m.span):
            out.append(m)

    # Pattern A: "remind me [day] (at|for) <clock> [to <what>]" or "remind me [day] <hi_clock> [to <what>]"
    for i in range(n - 2):
        if tokens[i].low != "remind" or tokens[i + 1].low != "me":
            continue
        _ss, sent_end = _sentence_bounds(tokens, i)
        j = i + 2
        if j < sent_end and tokens[j].low in ("today", "tomorrow", "aaj", "kal", "parso", "parson", "आज", "कल", "परसों"):
            day_start = j
            j += 1
        elif (
            j + 2 < sent_end
            and tokens[j].low == "day"
            and tokens[j + 1].low == "after"
            and tokens[j + 2].low == "tomorrow"
        ):
            day_start = j
            j += 3
        elif (
            j + 1 < sent_end
            and tokens[j].low == "next"
            and (tokens[j + 1].low == "week" or tokens[j + 1].low in _WEEKDAYS)
        ):
            day_start = j
            j += 2
        elif j + 1 < sent_end and tokens[j].low == "on" and tokens[j + 1].low in _WEEKDAYS:
            day_start = j
            j += 2
        elif j < sent_end and tokens[j].low in _WEEKDAYS:
            day_start = j
            j += 1
        else:
            day_start = None
        if j < sent_end and tokens[j].low in ("at", "for"):
            clock_start = day_start if day_start is not None else j + 1
            hit = _read_clock_time(tokens, clock_start, allow_bare=True)
            if hit is not None:
                spec, end_k = hit
                if end_k <= sent_end:
                    if _asks_second_clock(tokens, clock_start, end_k, (_ss, sent_end)):
                        add(_TimerMatch(None, None, True, (tokens[i].start, tokens[end_k - 1].end), kind="reminder"))
                        continue
                    what, what_end = _extract_what_from_span(text, tokens, end_k)
                    end_char = what_end if what_end is not None else tokens[end_k - 1].end
                    add(_clock_to_match(spec, (tokens[i].start, end_char), what=what, kind="reminder", now=now))
                    continue
        # Mixed Hinglish: "remind me shaam 5 baje to call mom"
        clock_start = day_start if day_start is not None else i + 2
        if clock_start < sent_end and tokens[clock_start].low not in ("in", "after", "to", "about"):
            hit = _read_clock_time(tokens, clock_start, allow_bare=False)
            if hit is not None:
                spec, end_k = hit
                if end_k <= sent_end and (spec.has_hi or spec.meridiem is not None or spec.explicit_24h):
                    what, what_end = _extract_what_from_span(text, tokens, end_k)
                    end_char = what_end if what_end is not None else tokens[end_k - 1].end
                    add(_clock_to_match(spec, (tokens[i].start, end_char), what=what, kind="reminder", now=now))

    # Pattern B: "remind me to <what> [,] [day] (at|for) <clock>"
    for i in range(n - 4):
        if tokens[i].low != "remind" or tokens[i + 1].low != "me" or tokens[i + 2].low != "to":
            continue
        if _is_in_remind_span(claimed, (tokens[i].start, tokens[i + 2].end)):
            continue
        _ss, sent_end = _sentence_bounds(tokens, i)
        for j in range(sent_end - 2, i + 3, -1):
            if tokens[j].low not in ("at", "for"):
                continue
            day_s = _day_prefix_back(tokens, j)
            clock_start = day_s if day_s < j else j + 1
            hit = _read_clock_time(tokens, clock_start, allow_bare=tokens[j].low == "at")
            if hit is None:
                continue
            spec, end_k = hit
            if end_k > sent_end:
                continue
            # Ensure only trailing polite words/punctuation or an independent action remain after the clock time.
            if not _is_action_boundary(tokens, end_k, sent_end):
                continue
            task_end_tok = day_s if day_s < j else j
            if task_end_tok <= i + 3:
                continue
            what = text[tokens[i + 3].start : tokens[task_end_tok].start].strip(" ,")
            if not what:
                continue
            add(
                _clock_to_match(
                    spec,
                    (tokens[i].start, tokens[end_k - 1].end),
                    what=what,
                    kind="reminder",
                    now=now,
                )
            )
            break

    # Pattern C: English prefix alarm/reminder/timer
    for i, tok in enumerate(tokens):
        kind = _CLOCK_NOUNS.get(tok.low)
        if kind is None or tok.low in ("अलार्म", "रिमाइंडर", "टाइमर"):
            continue
        if _is_in_remind_span(claimed, (tok.start, tok.end)):
            continue
        _ss, sent_end = _sentence_bounds(tokens, i)
        span_s = i
        has_verb = False
        for back in range(max(_ss, i - 4), i):
            if tokens[back].low in _TIMER_VERBS:
                if all(
                    tokens[m].low in ("up", "on", "me", "a", "an", "the", "my", "another", "second", "new")
                    for m in range(back + 1, i)
                ):
                    span_s = back
                    has_verb = True
                    break
        if not has_verb:
            continue
        prep = i + 2 if i + 1 < sent_end and tokens[i + 1].low == "on" else i + 1
        # C1: "<verb> [a/an] (alarm|reminder|timer) (for|at) <clock> [(to|for) <what>]"
        if prep < sent_end and tokens[prep].low in ("for", "at"):
            allow_bare = tokens[prep].low == "at" or kind in ("alarm", "reminder")
            hit = _read_clock_time(tokens, prep + 1, allow_bare=allow_bare)
            if hit is not None:
                spec, end_k = hit
                if end_k <= sent_end:
                    if _asks_second_clock(tokens, prep + 1, end_k, (_ss, sent_end)):
                        add(_TimerMatch(None, None, True, (tokens[span_s].start, tokens[end_k - 1].end), kind=kind))
                        continue
                    what, what_end = _extract_what_from_span(text, tokens, end_k)
                    if what is None and end_k + 1 < sent_end and tokens[end_k].low == "for":
                        stop_idx = sent_end
                        for scan_k in range(end_k + 1, sent_end):
                            tok_w = tokens[scan_k].low
                            if tok_w in (",", ".", "!", "?", ";", "।") or _starts_new_timer(tokens, scan_k):
                                stop_idx = scan_k
                                break
                            if (
                                tok_w in _CONNECTORS
                                and scan_k + 1 < sent_end
                                and (
                                    tokens[scan_k + 1].low in _NEW_ACTION_VERBS or _starts_new_timer(tokens, scan_k + 1)
                                )
                            ):
                                stop_idx = scan_k
                                break
                            if tok_w in _NEW_ACTION_VERBS and scan_k > end_k + 1:
                                stop_idx = scan_k
                                break
                        if stop_idx > end_k + 1:
                            raw = text[tokens[end_k + 1].start : tokens[stop_idx - 1].end]
                            cand = raw.strip(" .,!?।")
                            if cand:
                                what = cand
                                what_end = tokens[stop_idx - 1].end
                    end_char = what_end if what_end is not None else tokens[end_k - 1].end
                    add(_clock_to_match(spec, (tokens[span_s].start, end_char), what=what, kind=kind, now=now))
                    continue
        # C2: "<verb> [a/an] (alarm|reminder) to <what> (for|at) <clock>"
        if prep < sent_end and tokens[prep].low == "to" and kind in ("alarm", "reminder"):
            for j in range(sent_end - 2, prep + 1, -1):
                if tokens[j].low not in ("at", "for"):
                    continue
                day_s = _day_prefix_back(tokens, j)
                clock_start = day_s if day_s < j else j + 1
                hit = _read_clock_time(tokens, clock_start, allow_bare=True)
                if hit is None or hit[1] > sent_end:
                    continue
                spec, end_k = hit
                if not _is_action_boundary(tokens, end_k, sent_end):
                    continue
                task_end_tok = day_s if day_s < j else j
                what = text[tokens[prep + 1].start : tokens[task_end_tok].start].strip(" ,")
                if what:
                    add(
                        _clock_to_match(
                            spec,
                            (tokens[span_s].start, tokens[end_k - 1].end),
                            what=what,
                            kind=kind,
                            now=now,
                        )
                    )
                    break

    # Pattern C3: "<verb> [a/an/my] <clock> (alarm|reminder|timer) [(to|for) <what>]"
    # Pattern D: Hindi/Hinglish suffix "<clock> [ka/ki/ke/pe/par] (alarm|timer|reminder|अलार्म|टाइमर|रिमाइंडर) ..."
    for i, tok in enumerate(tokens):
        kind = _CLOCK_NOUNS.get(tok.low)
        if kind is None:
            continue
        if _is_in_remind_span(claimed, (tok.start, tok.end)):
            continue
        _ss, sent_end = _sentence_bounds(tokens, i)
        # Skip ordinal/status phrases like "when is my 7 am alarm?" (caught by _in_question_clause/status query).
        noun_end = i + 1
        has_hi_verb = False
        while noun_end < sent_end and tokens[noun_end].low in (
            "लगा",
            "लगाओ",
            "लगाना",
            "लगाइए",
            "सेट",
            "कर",
            "करो",
            "दो",
            "देना",
            "दीजिए",
            "चाहिए",
            "laga",
            "lagao",
            "lagana",
            "set",
            "kar",
            "karo",
            "do",
            "chahiye",
        ):
            has_hi_verb = True
            noun_end += 1
        # Past-tense statements like "उसने 5 बजे का अलार्म लगा दिया" / "alarm set kiya" must not create an alarm.
        if has_hi_verb and noun_end < sent_end and tokens[noun_end].low in _HI_PAST_AUX:
            has_hi_verb = False
        # Check for an English verb before the clock time
        target_end = i
        if target_end > _ss and tokens[target_end - 1].low in (
            "ka",
            "ki",
            "ke",
            "pe",
            "par",
            "का",
            "की",
            "के",
            "पर",
        ):
            target_end -= 1
        # Scan backwards from target_end for a clock time that ends right at target_end
        matched_d = False
        for start_k in range(max(_ss, target_end - 8), target_end):
            hit = _read_clock_time(tokens, start_k, allow_bare=False)
            if hit is None or hit[1] != target_end:
                continue
            spec, _ = hit
            # Verify creation intent: either Hindi/Hinglish verb after noun, or English verb before clock time.
            span_s = start_k
            has_en_verb = False
            for back in range(max(_ss, start_k - 4), start_k):
                if tokens[back].low in _TIMER_VERBS:
                    if all(
                        tokens[m].low in ("up", "on", "me", "a", "an", "the", "my", "another", "second", "new")
                        for m in range(back + 1, start_k)
                    ):
                        span_s = back
                        has_en_verb = True
                        break
            if not (has_hi_verb or has_en_verb):
                continue
            if _asks_second_clock(tokens, start_k, target_end, (_ss, target_end)):
                add(_TimerMatch(None, None, True, (tokens[span_s].start, tokens[noun_end - 1].end), kind=kind))
                matched_d = True
                break
            what, what_end = _extract_what_from_span(text, tokens, noun_end)
            end_char = what_end if what_end is not None else tokens[noun_end - 1].end
            add(_clock_to_match(spec, (tokens[span_s].start, end_char), what=what, kind=kind, now=now))
            matched_d = True
            break
        if matched_d:
            continue

        # Pattern E: Hindi/Hinglish prefix "(alarm|timer|reminder|अलार्म|टाइमर|रिमाइंडर) laga do <clock> [ka]"
        if has_hi_verb and noun_end < sent_end:
            hit = _read_clock_time(tokens, noun_end, allow_bare=False)
            if hit is not None:
                spec, end_k = hit
                if end_k <= sent_end:
                    if end_k < sent_end and tokens[end_k].low in ("ka", "ki", "ke", "का", "की", "के"):
                        end_k += 1
                    add(_clock_to_match(spec, (tok.start, tokens[end_k - 1].end), what=None, kind=kind, now=now))

    # Pattern F: Hindi/Hinglish "[mujhe] <clock> [pe/par/ko] [<what>] [mujhe] (yaad dila...|याद दिला...)"
    for i in range(n - 1):
        w = tokens[i].low
        if not (w in ("याद", "yaad") and tokens[i + 1].low in _YAAD_DILA_REQUEST):
            continue
        _ss, sent_end = _sentence_bounds(tokens, i)
        if i + 2 < sent_end and tokens[i + 2].low in _YAAD_PAST_AUX:
            continue
        yaad_end = i + 2
        while yaad_end < sent_end and tokens[yaad_end].low in (
            "दो",
            "देना",
            "दीजिए",
            "करो",
            "करना",
            "do",
            "dena",
            "dijiye",
        ):
            yaad_end += 1
        # Find the clock time before `yaad dila` within the same sentence
        best_hit: tuple[_ClockSpec, int, int] | None = None
        for start_k in range(_ss, i):
            hit = _read_clock_time(tokens, start_k, allow_bare=False)
            if hit is not None and hit[1] <= i:
                if best_hit is None or (hit[1] - start_k) > (best_hit[1] - best_hit[2]):
                    best_hit = (hit[0], hit[1], start_k)
        if best_hit is None:
            continue
        spec, clk_end, start_k = best_hit
        span_s = start_k - 1 if start_k > _ss and tokens[start_k - 1].low in ("मुझे", "mujhe") else start_k
        if _is_in_remind_span(claimed, (tokens[span_s].start, tokens[yaad_end - 1].end)):
            continue
        raw_task = text[tokens[clk_end - 1].end : tokens[i].start]
        what = _trim_hi_task(raw_task) or None
        add(
            _clock_to_match(
                spec,
                (tokens[span_s].start, tokens[yaad_end - 1].end),
                what=what,
                kind="reminder",
                now=now,
            )
        )

    return out


def _detect_timers(text: str, *, allow_questions: bool = False, now: datetime | None = None) -> list[_TimerMatch]:
    """Return all non-overlapping timer matches in sentence order."""
    if len(text) > MAX_DETECT_CHARS or not _HAS_TIMER_TRIGGER.search(text):
        return []
    tokens = _tokenize(text)
    if not tokens:
        return []

    dur_by_start, dur_by_end = _index_durations(tokens)
    prefix_triggers = _match_prefix_triggers(tokens)
    matches: list[_TimerMatch] = []
    claimed: list[tuple[int, int]] = []

    def add(match: _TimerMatch) -> None:
        if not allow_questions and _in_question_clause(text, match.span[0]):
            return
        if _claim_span(claimed, match.span):
            matches.append(match)

    # Claim readable-duration reminders BEFORE clock-time detection so nested alarm phrases like
    # "remind me in 5 minutes to set an alarm for 7 am" keep their countdown duration and label.
    for span_s, dur_s, is_remind, _has_verb in prefix_triggers:
        if not is_remind:
            continue
        if (hit := dur_by_start.get(dur_s)) is not None:
            secs, dur_end, dup = hit
            if not dup and not _tail_has_unparsed_duration(tokens, dur_end):
                what_hit = _extract_what_span(text, tokens, dur_end)
                what, end_char = what_hit if what_hit else (None, tokens[dur_end - 1].end)
                add(_TimerMatch(secs, what, False, (tokens[span_s].start, end_char)))

    # Readable task-first `remind me to <what> in <duration>` before clock detection too.
    n_tok = len(tokens)
    for i in range(n_tok - 4):
        if tokens[i].low == "remind" and tokens[i + 1].low == "me" and tokens[i + 2].low == "to":
            if _has_overlap(claimed, (tokens[i].start, tokens[i + 2].end)):
                continue
            sent_end = n_tok
            for j in range(i + 3, n_tok):
                if tokens[j].low in (".", "!", "?", ";", "।"):
                    sent_end = j
                    break
            for j in range(sent_end - 1, i + 3, -1):
                if tokens[j].low in _TAIL_SKIP:
                    continue
                if (hit := dur_by_end.get(j + 1)) is None:
                    continue
                secs, dur_s, dup = hit
                if dur_s <= i + 3 or tokens[dur_s - 1].low != "in":
                    continue
                in_tok = dur_s - 1
                what = text[tokens[i + 3].start : tokens[in_tok].start].strip(" ,")
                if not what:
                    continue
                if not dup and not _tail_has_unparsed_duration(tokens, j + 1):
                    add(_TimerMatch(secs, what, False, (tokens[i].start, tokens[j].end)))
                break

    # Clock-time alarms and reminders (#205): run before unreadable-duration fallbacks so
    # "set an alarm for 7 am" and "7 बजे का अलार्म लगा दो" resolve cleanly instead of asking for a delay.
    now_dt = _aware_now(now)
    matches.extend(_detect_clock_triggers(text, tokens, now=now_dt, allow_questions=allow_questions, claimed=claimed))

    # Unreadable `remind me in/after ...` fallbacks run after clock detection.
    for span_s, dur_s, is_remind, _has_verb in prefix_triggers:
        if not is_remind or _has_overlap(claimed, (tokens[span_s].start, tokens[dur_s - 1].end)):
            continue
        if (hit := dur_by_start.get(dur_s)) is not None:
            secs, dur_end, dup = hit
            if dup or _tail_has_unparsed_duration(tokens, dur_end):
                what, what_end = _extract_what_from_span(text, tokens, dur_end)
                end_char = (
                    what_end
                    if what_end is not None
                    else tokens[max(dur_s, _unreadable_tail_end(tokens, dur_end) - 1)].end
                )
                add(_TimerMatch(None, what, True, (tokens[span_s].start, end_char)))
            else:
                what_hit = _extract_what_span(text, tokens, dur_end)
                what, end_char = what_hit if what_hit else (None, tokens[dur_end - 1].end)
                add(_TimerMatch(secs, what, False, (tokens[span_s].start, end_char)))
        else:
            # Also claim unreadable reminder subjects before suffix triggers scan inside `to <subject>`.
            what, what_end = _extract_what_from_span(text, tokens, dur_s)
            tail_end = _unreadable_tail_end(tokens, dur_s)
            end_char = what_end if what_end is not None else tokens[max(dur_s - 1, tail_end - 1)].end
            add(_TimerMatch(None, what, True, (tokens[span_s].start, end_char)))

    # Unreadable task-first `remind me to <what> in <duration>` fallback.
    for i in range(n_tok - 4):
        if tokens[i].low == "remind" and tokens[i + 1].low == "me" and tokens[i + 2].low == "to":
            if _has_overlap(claimed, (tokens[i].start, tokens[i + 2].end)):
                continue
            sent_end = n_tok
            for j in range(i + 3, n_tok):
                if tokens[j].low in (".", "!", "?", ";", "।"):
                    sent_end = j
                    break
            for j in range(sent_end - 1, i + 3, -1):
                if tokens[j].low in _TAIL_SKIP:
                    continue
                if (hit := dur_by_end.get(j + 1)) is None:
                    continue
                secs, dur_s, dup = hit
                if dur_s <= i + 3 or tokens[dur_s - 1].low != "in":
                    continue
                in_tok = dur_s - 1
                what = text[tokens[i + 3].start : tokens[in_tok].start].strip(" ,")
                if not what:
                    continue
                if dup or _tail_has_unparsed_duration(tokens, j + 1):
                    end_char = tokens[max(dur_s, _unreadable_tail_end(tokens, j + 1) - 1)].end
                    add(_TimerMatch(None, what, True, (tokens[i].start, end_char)))
                else:
                    add(_TimerMatch(secs, what, False, (tokens[i].start, tokens[j].end)))
                break

    # 1. Suffix triggers next (handles "set a 5 minute timer for pasta").
    for dur_end, span_end in _match_suffix_triggers(tokens, dur_by_start):
        if dur_end <= 0:
            continue
        if (hit := dur_by_end.get(dur_end)) is not None:
            secs, best_start, dup = hit
            bad_prefix, span_start_tok = _prefix_has_unparsed_duration(tokens, best_start)
            span = (tokens[span_start_tok].start, tokens[span_end - 1].end)
            add(_TimerMatch(None, None, True, span) if bad_prefix or dup else _TimerMatch(secs, None, False, span))
            continue
        # No valid duration ended at `dur_end`: if a time unit or clock time sits right before `timer`/`टाइमर`,
        # the user tried to give a duration before `timer` that we couldn't read ("कुछ मिनट का टाइमर", "7 बजे का अलार्म").
        prev = tokens[dur_end - 1]
        if (
            _read_unit(tokens, dur_end - 1, after_digit=dur_end >= 2 and tokens[dur_end - 2].kind == "num") is not None
            or prev.low in _DIGIT_ONLY_UNITS
            or prev.low in ("बजे", "baje", "am", "pm")
            or prev.kind == "clock"
        ):
            clause_s = next(
                (k + 1 for k in range(dur_end - 1, -1, -1) if tokens[k].low in (",", ";", ".", "!", "?", "।")),
                0,
            )
            add(_TimerMatch(None, None, True, (tokens[clause_s].start, tokens[span_end - 1].end)))

    # 2. Prefix triggers ("set a timer for ...", "टाइमर लगा दो ...").
    for span_s, dur_s, is_remind, has_verb in prefix_triggers:
        if is_remind or _has_overlap(claimed, (tokens[span_s].start, tokens[dur_s - 1].end)):
            continue
        first_rel = next((t for t in tokens[dur_s:] if t.low not in _TAIL_SKIP), None)
        if first_rel is None or first_rel.low in (",", ";") or first_rel.low in _CONNECTORS:
            if has_verb:
                add(_TimerMatch(None, None, True, (tokens[span_s].start, tokens[dur_s - 1].end)))
            continue
        hit = dur_by_start.get(dur_s)
        if hit is not None:
            secs, dur_end, dup = hit
            if dup or _tail_has_unparsed_duration(tokens, dur_end):
                what, what_end = _extract_what_from_span(text, tokens, dur_end)
                tail_end = _unreadable_tail_end(tokens, dur_end)
                end_char = what_end if what_end is not None else tokens[max(dur_s, tail_end - 1)].end
                add(_TimerMatch(None, what, True, (tokens[span_s].start, end_char)))
                continue
            end_char = tokens[dur_end - 1].end
            while dur_end < len(tokens) and tokens[dur_end].low in (
                "का",
                "की",
                "के",
                "लिए",
                "में",
                "ka",
                "ki",
                "ke",
                "liye",
                "mein",
            ):
                end_char = tokens[dur_end].end
                dur_end += 1
            add(_TimerMatch(secs, None, False, (tokens[span_s].start, end_char)))
            continue
        # `hit is None`: distinguish "set a timer for twentyish minutes" from "I bought a timer for my kitchen".
        # Stop at independent action boundaries so "set a timer for foo minutes and open Safari" still opens Safari.
        end_idx = _unreadable_tail_end(tokens, dur_s)
        clause = tokens[dur_s:end_idx]
        if has_verb or _has_duration_clue(clause):
            what, what_end = _extract_what_from_span(text, tokens, dur_s)
            end_char = what_end if what_end is not None else (clause[-1] if clause else tokens[dur_s - 1]).end
            add(_TimerMatch(None, what, True, (tokens[span_s].start, end_char)))

    matches.sort(key=lambda m: m.span[0])
    return matches


def _detect_timer(text: str) -> _TimerMatch | None:
    matches = _detect_timers(text)
    return matches[0] if matches else None


def _without_timer(text: str, span: tuple[int, int] | None) -> str:
    return f"{text[: span[0]]}.{text[span[1] :]}" if span else text


def needs_app_lookup(text: str) -> bool:
    """Keep directory scans off the normal chat path, including timer-only requests."""
    if _NOT_A_REQUEST.search(text.replace("’", "'")):
        return False
    tm = _detect_timer(text)
    cleaned = _without_timer(text, tm.span if tm else None)
    return any(
        not re.search(r"\b(?:timer|alarm)\b", m.group("app"), re.I)
        for rx in (_OPEN_EN, _OPEN_HI)
        for m in rx.finditer(cleaned)
    )


def installed_apps(dirs: tuple[Path, ...] = APP_DIRS) -> dict[str, str]:
    """lower-case name → app name, for every .app in the usual folders."""
    apps: dict[str, str] = {"finder": "Finder"}
    for d in dirs:
        try:
            for p in d.iterdir():
                if p.suffix == ".app":
                    apps.setdefault(p.stem.lower(), p.stem)
        except OSError:
            continue
    return apps


def find_app(query: str, apps: dict[str, str]) -> str | None:
    q = re.sub(r"\s+", " ", query.lower().strip(" .,!?'\"")).removesuffix(" app")
    q = re.sub(r"^(?:the|my)\s+", "", q)
    if not q or len(q) > 40:
        return None
    alias = APP_ALIASES.get(q)
    if alias and alias.lower() in apps:
        return apps[alias.lower()]
    if q in apps:
        return apps[q]
    if len(q) >= 4:  # "visual studio" → Visual Studio Code, "chrome canary" → Google Chrome Canary
        hits = sorted((n for n in apps if n.startswith(q) or f" {q}" in f" {n}"), key=len)
        if hits:
            return apps[hits[0]]
    return None


def label(seconds: int) -> str:
    """25-minute, 1-hour, 90-second, 1-hour 30-minute (for "a … timer")."""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    if seconds < 60:
        return f"{s}-second"
    parts = ([f"{h}-hour"] if h else []) + ([f"{m}-minute"] if m else []) + ([f"{s}-second"] if s else [])
    return " ".join(parts)


def format_remaining(remaining_s: float, *, hindi: bool = False, hinglish: bool = False) -> str:
    """Human-readable remaining time, right to the minute for >= 1 minute."""
    if remaining_s <= 0:
        return "1 मिनट से कम" if hindi else "1 minute se kam" if hinglish else "less than a minute"
    if remaining_s < 60:
        s = max(1, round(remaining_s))
        if hindi:
            return f"{s} सेकंड"
        return f"{s} second{'s' if s != 1 else ''}"
    total_min = max(1, round(remaining_s / 60))
    h, m = divmod(total_min, 60)
    if hindi:
        parts = ([f"{h} घंटे"] if h else []) + ([f"{m} मिनट"] if m else [])
        return " ".join(parts)
    parts = ([f"{h} hour{'s' if h != 1 else ''}"] if h else []) + ([f"{m} minute{'s' if m != 1 else ''}"] if m else [])
    return " ".join(parts)


def _strip_edge_stopwords(text: str) -> str:
    """Trim leading/trailing filler words without corrupting internal words like 'water the plants'."""
    words = text.strip(" .,!?।").split()
    while words and words[0].lower() in _LABEL_STOPWORDS:
        words.pop(0)
    while words and words[-1].lower() in _LABEL_STOPWORDS:
        words.pop()
    return " ".join(words)


_COMPOUND_HM = r"(\d{1,3})\s*(?:hours?|hrs?)\s+(?:and\s+)?(\d{1,3})\s*min(?:ute)?s?"


def _extract_clock_target(text: str) -> tuple[str | None, tuple[int, int] | None]:
    """Extract a clock-time selector (e.g. '7 AM', '5:30 PM', '7') from a timer selector phrase only."""
    tokens = _tokenize(text)
    if not tokens:
        return None, None
    best: tuple[_ClockSpec, int, int] | None = None
    allowed_after = _TAIL_SKIP | _SELECTOR_AFTER_TAIL

    for i, tok in enumerate(tokens):
        if tok.low not in _SELECTOR_TIMER_NOUNS:
            continue
        ss, sent_end = _sentence_bounds(tokens, i)

        # 1. Clock time immediately before the timer noun (allowing bare hour like "cancel the 7 alarm").
        target_end = i
        while target_end > ss and tokens[target_end - 1].low in _SELECTOR_LINKERS:
            target_end -= 1
        for start_k in range(max(ss, target_end - 8), target_end):
            hit = _read_clock_time(tokens, start_k, allow_bare=True)
            if hit is None:
                continue
            spec, end_k = hit
            if spec.invalid or end_k != target_end:
                continue
            if best is None or (end_k - start_k) > (best[1] - best[2]):
                best = (spec, end_k, start_k)
        # Also allow a non-bare clock earlier in the modifier ("cancel my 7 am gym alarm").
        if best is None:
            for start_k in range(ss, target_end):
                hit = _read_clock_time(tokens, start_k, allow_bare=False)
                if hit is None:
                    continue
                spec, end_k = hit
                if spec.invalid or end_k > target_end:
                    continue
                if best is None or (end_k - start_k) > (best[1] - best[2]):
                    best = (spec, end_k, start_k)

        # 2. Clock time immediately after "<noun> (at|for)" (never inside "<noun> to <task>").
        if best is None and i + 2 < sent_end and tokens[i + 1].low in ("at", "for"):
            hit = _read_clock_time(tokens, i + 2, allow_bare=True)
            if hit is not None:
                spec, end_k = hit
                if (
                    not spec.invalid
                    and end_k <= sent_end
                    and all(t.low in allowed_after for t in tokens[end_k:sent_end])
                ):
                    best = (spec, end_k, i + 2)

    if best is None:
        return None, None
    spec, end_k, start_k = best
    span = (tokens[start_k].start, tokens[end_k - 1].end)
    if spec.meridiem is not None or spec.explicit_24h:
        h = _candidate_hours(spec)[0]
        h12 = h % 12 or 12
        hm = f"{h12}" if spec.minute == 0 else f"{h12}:{spec.minute:02d}"
        suffix = "AM" if h < 12 else "PM"
        return f"{hm} {suffix}", span
    h12 = spec.hour % 12 or 12
    hm = f"{h12}" if spec.minute == 0 else f"{h12}:{spec.minute:02d}"
    return hm, span


def _extract_duration(text: str) -> tuple[int | None, str | None, tuple[int, int] | None]:
    """Extract a timer duration (in seconds), optional 'to <what>' label, and matched span from `text`."""
    matches = _detect_timers(text, allow_questions=True)
    if matches:
        tm = matches[0]
        if tm.at_time is None and not tm.unreadable and tm.seconds is not None:
            return tm.seconds, tm.what, tm.span
    # Also allow bare duration right before "wala/wale/ka/ki/ke timer" inside status/cancel questions.
    tokens = _tokenize(text)
    if tokens:
        by_start, _ = _index_durations(tokens)
        if by_start:
            s = min(by_start)
            secs, end, dup = by_start[s]
            if not dup and secs > 0:
                return secs, None, (tokens[s].start, tokens[end - 1].end)
    return None, None, None


def _extract_timer_target(text: str) -> dict:
    """Extract optional `seconds`, `at`, and/or `label` filter from a timer status or cancel message."""
    args: dict = {}
    clock_at, clock_span = _extract_clock_target(text)
    label_source = text
    if clock_at and clock_span is not None:
        args["at"] = clock_at
        # Remove the clock phrase (and any directly preceding `for`/`to`) so it is never treated as a label or duration.
        prefix = re.sub(r"\s+(?:for|to|at)\s*$", "", text[: clock_span[0]], flags=re.I)
        label_source = re.sub(r"\s+", " ", f"{prefix} {text[clock_span[1] :]}").strip()
    seconds, what, span = _extract_duration(label_source)
    if seconds is not None and seconds > 0:
        args["seconds"] = seconds
    if what:
        args["label"] = what
        return args
    # Check "timer for <label>" / "timer to <label>" (when <label> is not a duration)
    if m := re.search(r"\b(?:timer|alarm)\s+(?:for|to)\s+([^.!?।]{1,50})", label_source, re.I):
        cand = m.group(1).strip(" .,!?।")
        if cand and _read_duration(_tokenize(cand), 0) is None:
            cleaned = _strip_edge_stopwords(cand)
            if cleaned:
                args["label"] = cleaned
                return args
    # Remove any already-recognized duration phrase (e.g. "half an hour") before inferring a label.
    label_text = f"{label_source[: span[0]]} timer {label_source[span[1] :]}" if span is not None else label_source
    # Check "<label> timer" (e.g. "cancel my tea timer", "how long left on the pasta timer")
    if m := re.search(
        r"(?:my|the|for|on|cancel|stop|clear|check|pause|hold|resume|continue|extend|add|to|mera|mere|मेरा|मेरे)\s+"
        r"([a-zA-Z\u0900-\u097f][\w\u0900-\u097f -]{0,30}?)\s+"
        r"(?:(?:wala|wale|ka|ki|ke|वाला|वाले|का|की|के)\s+)?(?:timer|alarm|टाइमर|अलार्म)s?\b",
        label_text,
        re.I,
    ):
        cand = _strip_edge_stopwords(m.group(1))
        if cand:
            words = [w for w in re.split(r"[\s-]+", cand) if w]
            non_dur = [
                w
                for w in words
                if (low := w.lower()) not in _LABEL_STOPWORDS
                and not re.fullmatch(r"\d+(?:\.\d+)?", w)
                and low not in _HI_NUMS
                and low not in _EN_ONES
                and low not in _EN_TENS
                and low not in _UNITS
                and low not in _DIGIT_ONLY_UNITS
                and low not in ("half", "quarter", "hundred", "thousand")
            ]
            if non_dur:
                args["label"] = cand
    return args


def _timer_change(text: str) -> tuple[str, dict, tuple[int, int] | None] | None:
    """(tool, args, where the added time stands) for a request to pause, resume or extend a timer.

    An extend without `add_seconds` means they didn't say how much.
    """
    if _QUESTION_ABOUT_TIMER.search(text) or re.search(r"^\W*(?:did|has|have|should)\b", text, re.I):
        return None
    if hit := _PAUSE_TIMER.search(text):
        tool = "timer.pause"
    elif hit := _RESUME_TIMER.search(text):
        tool = "timer.resume"
    elif hit := _EXTEND_TIMER.search(text):
        tool = "timer.extend"
    else:
        return None
    new = _NEW_TIMER.search(text)
    if new and new.start() < hit.start():  # "set a timer for 10 minutes to pause the oven timer"
        return None
    if tool != "timer.extend":
        return tool, _extract_timer_target(text), None
    tokens = _tokenize(text)
    durations: list[tuple[int, int, int]] = []  # seconds, start, end
    i = 0
    while i < len(tokens):
        found = _read_duration(tokens, i)
        if found is None:
            i += 1
            continue
        if not found[2]:
            durations.append((found[0], tokens[i].start, tokens[found[1] - 1].end))
        i = found[1]
    noun = re.search(_TIMER_NOUN, text, re.I)
    by = re.search(r"\bby\b", text, re.I)
    after_noun = next((d for d in durations if d[1] >= noun.end()), None)
    if by:
        added = next((d for d in durations if d[1] >= by.end()), None)
    elif re.search(rf"\b(?:extend|increase)\b{_SAME_PHRASE}{_TIMER_NOUN}", text, re.I):
        # "extend my 10 minute timer" only names the timer, and "to 15 minutes" is a new length, not time to add.
        added = None if re.search(rf"{_TIMER_NOUN}\s+to\b", text, re.I) else after_noun
    elif re.search(r"\badd\b(?!\s+kar)", text, re.I) and hit.group().lower().startswith("add"):
        added = next((d for d in durations if d[1] >= hit.start()), None)
    else:
        added = after_noun or next(iter(durations), None)
    if added is None or added[0] <= 0:
        return tool, {}, None
    args = _extract_timer_target(text[: added[1]] + " " + text[added[2] :])
    return tool, {**args, "add_seconds": added[0]}, added[1:]


def countdown_reply(text: str) -> str | None:
    """Accept a duration or clock time alone in response to a timer clarification."""
    value = text.strip().rstrip(" .!?।")
    inner = re.sub(r"^(?:in|after|for)\s+", "", value, flags=re.I)
    inner = re.sub(r"\s+(?:please|pls|from now|baad|mein|बाद|में)$", "", inner, flags=re.I).strip()
    if not inner:
        return None
    has_hi = any("\u0900" <= ch <= "\u097f" for ch in value)
    tokens = _tokenize(inner)
    hit = _read_duration(tokens, 0)
    if hit is not None and hit[1] == len(tokens) and not hit[2]:
        return f"{inner} का टाइमर" if has_hi else f"timer for {inner}"
    # Also accept a standalone clock-time follow-up ("at 5 pm", "7 am", "17:30", "shaam 5 baje", "सुबह 7 बजे").
    stripped_at = re.sub(r"^at\s+", "", inner, flags=re.I).strip()
    clk_tokens = _tokenize(stripped_at)
    if clk_tokens:
        had_at = len(stripped_at) != len(inner)
        clk_hit = _read_clock_time(clk_tokens, 0, allow_bare=had_at)
        if clk_hit is not None and clk_hit[1] == len(clk_tokens) and not clk_hit[0].invalid:
            return f"{stripped_at} का अलार्म लगा दो" if has_hi else f"set an alarm for {stripped_at}"
    return None


def detect(text: str, apps: dict[str, str] | None = None, timers: int = 0, *, now: datetime | None = None) -> Detected:
    """The tool calls in one user message, and what to tell the LLM about them. `timers` = how many are running."""
    out = Detected([], [])
    if (
        not text.strip()
        or _NOT_A_REQUEST.search(text.replace("’", "'"))
        or re.search(r"बंद मत|(?:नहीं|मत)\s*(?:कर|लगा)|(?:nahi|nahin|mat)\s+(?:kar(?:\s+do|\w*)|laga\w*)", text, re.I)
    ):
        return out
    # Timers first: "start a 25 minute timer" is a timer, not an app called "a 25 minute timer".
    seconds, what = None, None
    clock_match: _TimerMatch | None = None
    if _CANCEL_TIMER.search(text) or re.search(r"टाइमर (?:बंद|रद्द|कैंसल) कर", text):
        target = _extract_timer_target(text)
        if not target and (_CANCEL_ALL.search(text) or re.search(r"\b(?:timers|alarms)\b", text, re.I)):
            target["all"] = True
        out.calls.append(Call("timer.cancel", "read", "Cancel the running timer(s)", target))
        out.notes.append(
            "(You just cancelled their timer, as they asked. Say so in a few words.)"
            if timers
            else "(They asked you to cancel a timer, but none is running. Tell them briefly.)"
        )
    elif (change := _timer_change(text)) is not None:
        tool, target, out.timer_span = change
        if _NEGATED.search(text):
            return Detected([], [])
        if tool == "timer.extend" and "add_seconds" not in target:
            # Not `asks_delay`: a bare "5 minutes" after that would start a second timer.
            out.notes.append(
                "(No timer was changed: they want more time on a timer but did not say how much. Ask them to say both, "
                'like "add 5 minutes to the timer".)'
            )
        elif target.get("add_seconds", 0) > MAX_TIMER_S:
            out.notes.append(
                "(No timer was changed: they asked to add more than 24 hours, and timers go up to 24 hours. "
                "Tell them briefly.)"
            )
        else:
            named = {"seconds", "label", "at"} & target.keys()
            if not named and (_CANCEL_ALL.search(text) or re.search(r"\b(?:timers|alarms)\b", text, re.I)):
                target["all"] = True
            summary = {
                "timer.pause": "Pause the running timer(s)",
                "timer.resume": "Resume the paused timer(s)",
                "timer.extend": f"Add {label(target.get('add_seconds', 0))} to the timer(s)",
            }[tool]
            out.calls.append(Call(tool, "read", summary, target))
            out.notes.append(
                "(They asked you to change a timer. Tell them briefly what happened.)"
                if timers
                else "(They asked you to change a timer, but none is running or paused. Tell them briefly.)"
            )
    elif _is_timer_status_query(text):
        target = _extract_timer_target(text)
        out.calls.append(Call("timer.status", "read", "Check the running timer(s)", target))
        out.notes.append(
            "(Check the running timers and tell them how much time is left.)"
            if timers
            else "(They asked about a timer, but none is running. Tell them briefly.)"
        )
    elif timer_matches := _detect_timers(text, now=now):
        tm = timer_matches[0]
        out.timer_span = tm.span
        if tm.already_passed:
            out.already_passed = True
            out.timer_kind = tm.kind
            out.notes.append(
                "(That time has already passed today. Tell them briefly and ask what other time they want.)"
            )
        elif tm.too_long:
            out.too_long = True
            out.timer_kind = tm.kind
            out.notes.append(
                "(They asked for a reminder or alarm more than 24 hours away; timers go up to 24 hours only. "
                "Tell them briefly without guessing.)"
            )
        elif tm.unreadable:
            out.asks_delay = True
            out.delay_subject = tm.what or ""
            out.notes.append(
                "(No timer was set because you couldn't read the full duration they asked for. "
                "Ask how long they want the timer for instead of guessing part of it.)"
            )
        else:
            seconds, what = tm.seconds, tm.what
            if tm.at_time is not None:
                clock_match = tm
            elif seconds is not None and not what:
                if m := re.search(r"\b(?:timer|alarm)\s+for\s+([^.!?।]{1,50})", text, re.I):
                    if m.start(1) >= tm.span[1]:
                        cand = m.group(1).strip(" .,!?।")
                        if cand and _read_duration(_tokenize(cand), 0) is None:
                            what = cand
        if len(timer_matches) > 1:
            out.notes.append(
                "(They also asked for another timer in the same message, which was ignored — "
                "only one timer can be set per message. Mention it briefly.)"
            )
    if seconds is not None:
        if seconds > MAX_TIMER_S:
            out.too_long = True
            out.notes.append("(They asked for a timer you can't set: up to 24 hours only. Tell them briefly.)")
        elif seconds < 1:
            out.notes.append(
                "(They asked for a timer under 1 second; timers must be between 1 second and 24 hours. "
                "Tell them briefly.)"
            )
        elif clock_match is not None and clock_match.at_time is not None:
            at_str = format_clock_time(clock_match.at_time)
            out.timer_at = clock_match.at_time
            out.timer_kind = clock_match.kind
            about = f" to {what}" if what else ""
            call_args: dict = {"seconds": seconds, "ends_at": clock_match.ends_at, "at": at_str}
            if what:
                call_args["label"] = what
            out.calls.append(
                Call(
                    "timer.set",
                    "read",
                    f"Set an alarm for {at_str}{about}"
                    if clock_match.kind == "alarm"
                    else f"Set a reminder for {at_str}{about}",
                    call_args,
                )
            )
            out.notes.append(
                f"(Already done: a reminder is set for {at_str}{about}, and you'll tell them when it's time. "
                "Mention the time in a few words.)"
            )
        else:
            about = f" to {what}" if what else ""
            out.calls.append(
                Call(
                    "timer.set",
                    "read",
                    f"Set a {label(seconds)} timer{about}",
                    {"seconds": seconds, **({"label": what} if what else {})},
                )
            )
            out.notes.append(
                f"(Already done: a {label(seconds)} timer{about} is running for them, and you'll tell them when "
                "it rings. Mention it in a few words.)"
            )
    if (
        not seconds
        and not out.asks_delay
        and not out.too_long
        and not out.already_passed
        and re.search(r"\bremind me (?:to|about|at|on|tomorrow)\b", text, re.I)
    ):
        out.asks_delay = True
        out.notes.append(
            "(No reminder was created. You can only set a countdown of up to 24 hours while the app runs. "
            "Ask how many minutes or hours from now.)"
        )
    if re.search(r"\b(?:weather|forecast|mausam)\b|मौसम", text, re.I):
        out.notes.append("(No live weather data is available. Say so without guessing the conditions.)")
    # A reminder label or timer phrase is never an instruction to open an app right now.
    scan_text = _without_timer(text, out.timer_span)
    if reminder := re.search(r"\bremind me\b|\b(?:set|add|schedule|create) (?:a )?reminder\b", scan_text, re.I):
        scan_text = scan_text[: reminder.start()]
    apps = installed_apps() if apps is None else apps
    for rx in (_OPEN_EN, _OPEN_HI):
        for m in rx.finditer(scan_text):
            query = m.group("app")
            if re.search(r"\b(?:timer|alarm)\b", query, re.I):
                continue
            name = find_app(query, apps)
            if name and not any(c.args.get("app") == name for c in out.calls):
                out.calls.append(Call("open_app", "act", f"Open {name}", {"app": name}))
                out.notes.append(
                    f"(Waiting for their OK: {name} opens once they click Allow in the confirm dialog on their "
                    f"screen. That dialog is only for {name}. Tell them in a few words; don't say it's open yet.)"
                )
            elif not name and rx is _OPEN_EN and len(scan_text.split()) <= 8 and _ASKS_TO_OPEN.match(scan_text):
                out.notes.append(
                    f'(They asked you to open "{query.strip()}", but no app by that name is installed on this Mac. '
                    "Tell them briefly and ask which app they mean.)"
                )
    if len(out.notes) > 1:  # small models mention one and forget the rest unless told there are several
        out.multi_note = True
        items = " ".join(f"{i}) {n.strip('()')}" for i, n in enumerate(out.notes, 1))
        out.notes = [f"(They asked for {len(out.notes)} things; mention each one, briefly: {items})"]
    return out


async def open_app(name: str) -> None:
    target = _FINDER if name == "Finder" else name
    proc = await asyncio.create_subprocess_exec(
        "open", "-a", target, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE
    )
    _, err = await proc.communicate()
    if proc.returncode != 0:
        raise RuntimeError(err.decode(errors="replace").strip() or f"open exited {proc.returncode}")
