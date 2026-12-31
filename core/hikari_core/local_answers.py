"""Short, verifiable answers that don't need a language model or personal memories."""

from __future__ import annotations

import re
from datetime import datetime

from .text.language import has_devanagari
from .tools import Detected, format_clock_time, format_remaining, label

# Only answer standalone requests here. A question *about* a tool, creative writing,
# or a command with a second request still needs the conversation engine.
_LEAD = re.compile(
    r"^(?:(?:hey|hi|hello|नमस्ते|हैलो|ok|okay)[ ,!]+)?(?:hikari|हिकारी)?[ ,!]*"
    r"(?:(?:can|could|would|will) you |please |tell me |ज़रा |जरा )*"
)
_WEATHER = re.compile(
    r"(?:(?:what(?:'s| is)|how(?:'s| is)|check|show me|tell me) (?:the )?)?"
    r"(?:(?:today|tomorrow)(?:'s)? |current |local |live )?(?:weather|forecast|weather forecast)"
    r"(?: (?:like|today|now|right now|tomorrow|outside|this week))*"
    r"(?: (?:in|for|at) [\w\u0900-\u097f -]{1,48})?"
    r"|(?:(?:आज|कल|अभी|यहाँ|वहाँ|[\u0900-\u097f]+ में) )*(?:का )?मौसम(?: कैसा)?(?: है| होगा| रहेगा| बताओ| बताइए)?"
    r"|(?:(?:aaj|kal|abhi) )?(?:ka )?mausam(?: kaisa)?(?: hai| hoga| rahega| batao)?"
)
_REMINDER = re.compile(
    r"(?:remind me (?:to|at|about|on|tomorrow|this|next|in|after)\b|(?:set|create|add|schedule|i need) "
    r"(?:me )?(?:a )?reminder\b|mujhe (?:yaad dila|reminder)|मुझे (?:याद दिला|रिमाइंडर|reminder))"
)
_CLOCK = {
    "time": re.compile(
        r"what time is it(?: now)?|what(?:'s| is) the (?:current )?time|the time|time|"
        r"(?:अभी )?(?:कितने बजे हैं|समय क्या है|क्या समय है)|(?:abhi )?(?:time kya hai|kitne baje hain)"
    ),
    "date": re.compile(
        r"what(?:'s| is) (?:the date(?: today)?|today'?s date)|today'?s date|"
        r"आज (?:क्या तारीख है|कौन सी तारीख है)|aaj (?:ki )?date kya hai"
    ),
    "day": re.compile(r"what day is (?:it|today)|आज कौन सा दिन है|aaj kaun sa din hai"),
}
_WEEK = "सोमवार मंगलवार बुधवार गुरुवार शुक्रवार शनिवार रविवार".split()
_MONTH = "जनवरी फ़रवरी मार्च अप्रैल मई जून जुलाई अगस्त सितंबर अक्तूबर नवंबर दिसंबर".split()


def standalone(text: str) -> str:
    text = " ".join(text.lower().replace("’", "'").split()).strip(" .?!।")
    return _LEAD.sub("", text).removesuffix(" please").strip(" ,")


def _describe_timer(t: dict, *, hindi: bool, hinglish: bool) -> str:
    at = t.get("at") or ""
    name = t.get("label") or ""
    paused = " (रुका हुआ)" if hindi else " (ruka hua)" if hinglish else " (paused)"
    suffix = paused if t.get("paused") else ""
    if at:
        if hindi:
            return (f"{at} का रिमाइंडर ({name})" if name else f"{at} का रिमाइंडर") + suffix
        if hinglish:
            return (f"{at} ka reminder ({name})" if name else f"{at} ka reminder") + suffix
        return (f"{at} reminder for {name}" if name else f"{at} reminder") + suffix
    dur = label(t["seconds"])
    if hindi:
        return (f"{dur} टाइमर ({name})" if name else f"{dur} टाइमर") + suffix
    return (f"{dur} timer for {name}" if name else f"{dur} timer") + suffix


def answer(
    text: str, language: str, found: Detected, result: dict | None = None, *, now: datetime | None = None
) -> str | None:
    """Use only completed call results. Never turn a detected intention into a success claim."""
    s = standalone(text)
    # "5 minutes and 30 seconds" / "an hour and a half" use `and`/`और` inside one timer duration, not a second clause.
    check = standalone(f"{text[: found.timer_span[0]]} {text[found.timer_span[1] :]}") if found.timer_span else s
    if not s or re.search(r"\b(?:and|then|also|aur|but|or|instead|don't|never)\b|[;?!]| और | मत ", check):
        return None
    if found.calls and len(found.calls) == 1 and (subj := found.calls[0].args.get("label")):
        if re.search(r"\b(?:and|then|also|aur|but|or|instead|don't|never)\b|[;?!]| और | मत ", subj.lower()):
            return None
    if re.search(r"[;?!]|\b(?:don't|never)\b| मत ", s):
        return None
    hindi = language == "hi" or (language == "hinglish" and has_devanagari(text))
    mixed = language == "hinglish" and not hindi

    def say(en, hi, hinglish):
        return hi if hindi else hinglish if mixed else en

    if found.calls:
        if len(found.calls) != 1 or result is None or found.multi_note:
            return None
        call = found.calls[0]
        if call.tool == "timer.status" and "timers" in result:
            total = result.get("total", len(result["timers"]))
            timers = result["timers"]
            if total == 0:
                return say("No timers are running.", "कोई टाइमर नहीं चल रहा।", "Koi timer nahi chal raha.")
            if not timers:
                return say(
                    "I couldn't find a matching timer running.",
                    "ऐसा कोई टाइमर नहीं चल रहा।",
                    "Aisa koi timer nahi chal raha.",
                )
            if len(timers) == 1:
                t = timers[0]
                rem = format_remaining(t["remainingSeconds"], hindi=hindi, hinglish=mixed)
                desc = _describe_timer(t, hindi=hindi, hinglish=mixed)
                return say(
                    f"About {rem} left on your {desc}.",
                    f"आपके {desc} में लगभग {rem} बाकी हैं।",
                    f"Aapke {desc} mein lagbhag {rem} bache hain.",
                )
            parts = [
                f"{_describe_timer(t, hindi=hindi, hinglish=mixed)} "
                f"({format_remaining(t['remainingSeconds'], hindi=hindi, hinglish=mixed)})"
                for t in timers
            ]
            joined = ", ".join(parts)
            return say(
                f"Running timers: {joined}.",
                f"चल रहे टाइमर: {joined}।",
                f"Chal rahe timers: {joined}.",
            )
        if call.tool in {"timer.pause", "timer.resume", "timer.extend"}:
            action = result.get("action", call.tool.removeprefix("timer."))
            if result.get("ambiguous"):
                joined = ", ".join(_describe_timer(t, hindi=hindi, hinglish=mixed) for t in result["matches"])
                return say(
                    f"Which one did you mean? {joined}. I have not changed any of them.",
                    f"आपका मतलब किससे था? {joined}। मैंने किसी को नहीं बदला।",
                    f"Aapka matlab kis se tha? {joined}. Maine kisi ko nahi badla.",
                )
            if result.get("notFound"):
                return say(
                    "I could not find a matching timer, so I have not changed anything.",
                    "ऐसा कोई टाइमर नहीं मिला, इसलिए मैंने कुछ नहीं बदला।",
                    "Aisa koi timer nahi mila, isliye maine kuch nahi badla.",
                )
            if result.get("wrongState"):
                if action == "pause":
                    return say(
                        "That timer is already paused.",
                        "वह टाइमर पहले से रुका हुआ है।",
                        "Woh timer pehle se ruka hua hai.",
                    )
                return say(
                    "That timer is not paused.",
                    "वह टाइमर रुका हुआ नहीं है।",
                    "Woh timer ruka hua nahi hai.",
                )
            if result.get("tooLong"):
                return say(
                    "That would take the timer past 24 hours, so I have not changed it.",
                    "इससे टाइमर 24 घंटे से आगे चला जाएगा, इसलिए मैंने उसे नहीं बदला।",
                    "Isse timer 24 ghante se aage chala jayega, isliye maine use nahi badla.",
                )
            if result.get("changed"):
                timers = result.get("timers") or []
                rem = ", ".join(format_remaining(t["remainingSeconds"], hindi=hindi, hinglish=mixed) for t in timers)
                if action == "pause":
                    return say(
                        f"Paused. About {rem} left.",
                        f"रोक दिया। लगभग {rem} बाकी हैं।",
                        f"Rok diya. Lagbhag {rem} bache hain.",
                    )
                if action == "resume":
                    return say(
                        f"Resumed. About {rem} left.",
                        f"फिर चालू कर दिया। लगभग {rem} बाकी हैं।",
                        f"Phir chalu kar diya. Lagbhag {rem} bache hain.",
                    )
                added = format_remaining(result.get("addedSeconds") or 0, hindi=hindi, hinglish=mixed)
                return say(
                    f"Added {added}. About {rem} left now.",
                    f"{added} और जोड़ दिए। अब लगभग {rem} बाकी हैं।",
                    f"{added} aur jod diye. Ab lagbhag {rem} bache hain.",
                )
            return say(
                "No timers are running or paused.",
                "अभी कोई टाइमर नहीं है।",
                "Abhi koi timer nahi hai.",
            )
        if call.tool == "timer.cancel" and "cancelled" in result:
            if result.get("ambiguous"):
                matches = result.get("matches") or []
                options = ", ".join(_describe_timer(t, hindi=hindi, hinglish=mixed) for t in matches)
                return say(
                    f"More than one timer matches: {options}. Which one should I cancel?",
                    f"एक से ज़्यादा टाइमर मेल खाते हैं: {options}। कौन सा बंद करूँ?",
                    f"Ek se zyada timer match karte hain: {options}. Kaun sa band karoon?",
                )
            if result.get("notFound"):
                return say(
                    "I couldn't find a matching timer to cancel.",
                    "बंद करने के लिए वैसा कोई टाइमर नहीं मिला।",
                    "Band karne ke liye waisa koi timer nahi mila.",
                )
            if result["cancelled"]:
                cancelled_list = result.get("cancelledTimers") or []
                if result["cancelled"] == 1 and len(cancelled_list) == 1:
                    desc = _describe_timer(cancelled_list[0], hindi=hindi, hinglish=mixed)
                    return say(
                        f"Cancelled your {desc}.",
                        f"आपका {desc} बंद कर दिया।",
                        f"Aapka {desc} band kar diya.",
                    )
                return say("Timers cancelled.", "टाइमर बंद कर दिए।", "Timers band kar diye.")
            return say("No timers are running.", "कोई टाइमर नहीं चल रहा।", "Koi timer nahi chal raha.")
        if call.tool == "timer.set" and result.get("seconds") == call.args["seconds"]:
            if found.timer_at is not None or call.args.get("at"):
                at_en = call.args.get("at") or format_clock_time(found.timer_at)
                at_hi = format_clock_time(found.timer_at, hindi=True) if found.timer_at else at_en
                subject = call.args.get("label") or ""
                if subject:
                    return say(
                        f"I'll remind you at {at_en} to {subject}.",
                        f"मैं {at_hi} याद दिलाऊँगी: {subject}।",
                        f"Main aapko {at_en} pe yaad dilaungi: {subject}.",
                    )
                if found.timer_kind == "alarm":
                    return say(
                        f"Alarm set for {at_en}.",
                        f"{at_hi} का अलार्म लगा दिया।",
                        f"{at_en} ka alarm laga diya.",
                    )
                return say(
                    f"I'll remind you at {at_en}.",
                    f"मैं {at_hi} याद दिलाऊँगी।",
                    f"Main aapko {at_en} pe yaad dilaungi.",
                )
            seconds = result["seconds"]
            h, rest = divmod(seconds, 3600)
            m, sec = divmod(rest, 60)
            parts = [(h, "hour", "घंटे"), (m, "minute", "मिनट"), (sec, "second", "सेकंड")]
            dur = " ".join(f"{n} {u}{'s' if n != 1 else ''}" for n, u, _ in parts if n)
            local = " ".join(f"{n} {u}" for n, _, u in parts if n)
            return say(
                f"Timer started. I'll remind you in {dur}.",
                f"टाइमर शुरू हो गया। {local} बाद याद दिलाऊँगी।",
                f"Timer shuru ho gaya. {dur} baad yaad dilaungi.",
            )
        return None
    if found.already_passed and not found.multi_note:
        return say(
            "That time has already passed today. What time would you like instead?",
            "वह समय आज बीत चुका है। किसी दूसरे समय के लिए लगाऊँ?",
            "Woh time aaj beet chuka hai. Kis dusre time ke liye lagaun?",
        )
    if found.too_long and not found.multi_note:
        return say(
            "Timers go up to 24 hours, so I can't set one that far ahead.",
            "टाइमर अधिकतम 24 घंटे तक के होते हैं, इसलिए इतना आगे का नहीं लगा सकती।",
            "Timers sirf 24 hours tak ke hote hain, isliye itna aage ka nahi laga sakti.",
        )
    if found.asks_delay and not found.multi_note and len(found.notes) <= 1:
        return say(
            "How long should I set the timer for?",
            "कितनी देर का टाइमर लगाऊँ?",
            "Kitni der ka timer lagaun?",
        )
    if _WEATHER.fullmatch(s):
        return say("I can't check live weather.", "मौसम की ताज़ा जानकारी नहीं है।", "Live weather available nahi hai.")
    if not found.multi_note and (
        _REMINDER.match(s) or re.search(r"(?:मुझे )?(?:reminder|रिमाइंडर) चाहिए$|reminder chahiye$", s)
    ):
        found.asks_delay = True
        return say(
            "How long from now? I can set a timer for up to 24 hours while Hikari stays open.",
            "कितनी देर बाद? ऐप खुला रहे तो मैं २४ घंटे तक का टाइमर लगा सकती हूँ।",
            "Kitni der baad? App khula rahe toh main 24 hours tak ka timer laga sakti hoon.",
        )
    now = now or datetime.now()
    if _CLOCK["time"].fullmatch(s):
        clock = now.strftime("%I:%M %p").lstrip("0") if not hindi else now.strftime("%H:%M")
        return say(f"It's {clock}.", f"अभी {clock} बजे हैं।", f"Abhi {clock} baje hain.")
    if _CLOCK["day"].fullmatch(s):
        return say(f"It's {now:%A}.", f"आज {_WEEK[now.weekday()]} है।", f"Aaj {now:%A} hai.")
    if _CLOCK["date"].fullmatch(s):
        return say(
            f"Today is {now:%B} {now.day}, {now.year}.",
            f"आज {now.day} {_MONTH[now.month - 1]} {now.year} है।",
            f"Aaj {now.day} {now:%B} {now.year} hai.",
        )
    return None
