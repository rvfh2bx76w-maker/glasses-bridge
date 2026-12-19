"""Spoken-command grammar for the glasses conductor.

Plain rules first (fast, free, predictable). The LLM router is only asked when
nothing here matches and the phase allows free speech.
"""
import re

_PUNCT = re.compile(r"[^\w\s$.']+")
_SPACES = re.compile(r"\s+")

COMMANDS = {
    # Order matters: earlier entries win when two match the same words.
    "cancel": ["cancel", "cancel that", "never mind", "nevermind", "forget it", "abort", "quit", "cancel it"],
    "undo": ["scratch that", "delete that", "undo", "remove last", "delete last photo", "delete the last one"],
    "restart": ["start over", "restart", "from the top"],
    "repeat": ["repeat", "say that again", "say again", "what did you say", "come again", "repeat that"],
    "status": ["status", "where are we", "how's it going", "how is it going", "what's happening", "progress"],
    "help": ["help", "what can i say", "commands", "what are my options"],
    "retry": ["retry", "try again", "send again"],
    "later": ["later", "save it", "save for later", "not now", "decide later", "keep it for later"],
    "go": ["go", "post it", "looks good", "ship it", "approve", "go ahead", "publish", "list it now", "mark it ready",
           "print it", "send it to the printer"],
    "stop": ["stop", "scrap it", "discard", "throw it away", "drop it", "don't post", "do not post", "don't print"],
    "yes": ["yes", "yeah", "yep", "yup", "confirm", "do it", "correct", "sure", "affirmative", "yes please"],
    "no": ["no", "nope", "negative", "no thanks"],
    "retake": ["retake", "retake photos", "retake the photos", "new photos", "take new photos", "redo the photos",
               "redo photos", "more photos", "add photos", "take more photos", "reshoot"],
    "more": ["add more", "wait", "hold on", "one more thing", "more"],
    "done": ["done", "that's it", "thats it", "that is it", "finished", "i'm done", "im done", "over",
             "all done", "that's all", "thats all", "that's everything", "end"],
    "photo": ["photo", "picture", "take a photo", "take a picture", "snap", "snap it", "shoot", "take one",
              "another", "another one", "next photo", "capture"],
}

# Phrases that may end a longer utterance ("... small dent on the lid, that's it").
TRAILERS = ["that's it", "thats it", "that is it", "that's all", "thats all", "i'm done", "im done", "all done",
            "done", "over", "that's everything"]

NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40,
    "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100,
}
ORDINALS = {"first": 0, "second": 1, "third": 2, "fourth": 3, "fifth": 4, "one": 0, "two": 1, "three": 2,
            "four": 3, "five": 4, "1": 0, "2": 1, "3": 2, "4": 3, "5": 4}


def norm(text: str) -> str:
    t = (text or "").lower().replace("’", "'")
    t = _PUNCT.sub(" ", t)
    t = t.replace(".", " ").replace("$", " $")
    return _SPACES.sub(" ", t).strip()


def command(text: str, allowed=None):
    """Whole-utterance command, or None. 'please', 'okay' and the like are ignored."""
    t = norm(text)
    t = re.sub(r"^(ok|okay|alright|all right|um|uh|hey|so)\s+", "", t)
    t = re.sub(r"\s+(please|now|thanks|thank you)$", "", t)
    for name, phrases in COMMANDS.items():
        if allowed is not None and name not in allowed:
            continue
        if t in phrases:
            return name
    return None


def split_trailer(text: str):
    """'It has a dent, that's it' -> ('It has a dent', True)."""
    raw = (text or "").strip()
    t = norm(raw)
    for p in TRAILERS:
        if t == p:
            return "", True
        if t.endswith(" " + p):
            # cut the same number of words off the raw text
            n = len(p.split())
            words = raw.split()
            return " ".join(words[:-n]).rstrip(" ,.;:-"), True
    return raw, False


def words_to_number(t: str):
    """'forty five' -> 45, 'one hundred twenty' -> 120, '45' -> 45."""
    t = t.replace("-", " ").replace(",", "").strip()
    m = re.fullmatch(r"\$?\s*(\d+(?:\.\d{1,2})?)\s*(?:dollars?|bucks)?", t)
    if m:
        v = float(m.group(1))
        return int(v) if v.is_integer() else v
    total, cur, seen = 0, 0, False
    for w in t.split():
        if w in ("and", "dollars", "dollar", "bucks"):
            continue
        if w not in NUMBER_WORDS:
            return None
        seen = True
        v = NUMBER_WORDS[w]
        if v == 100:
            cur = max(cur, 1) * 100
        else:
            cur += v
    return total + cur if seen else None


_PRICE = re.compile(r"^(?:(?:change|set|make|put|update)\s+)?(?:the\s+)?(?:list\s+|listing\s+|asking\s+)?price\s+"
                    r"(?:to\s+|at\s+|of\s+|is\s+|should be\s+)?(.+)$")
_PRICE2 = re.compile(r"^(?:list|sell)\s+(?:it\s+)?(?:for|at)\s+(.+)$")
_TITLE = re.compile(r"^(?:change|set|make|update)\s+(?:the\s+)?title\s+(?:to\s+)?(.+)$")
_COND = re.compile(r"^(?:(?:change|set)\s+(?:the\s+)?)?condition\s+(?:to\s+|is\s+)?(new|like new|open box|used|good|"
                   r"very good|excellent|fair|acceptable|for parts|for parts or not working)$")


def edit(text: str):
    """Spoken edit -> dict for job.decision edits, or None."""
    t = norm(text)
    for rx in (_PRICE, _PRICE2):
        m = rx.match(t)
        if m:
            v = words_to_number(m.group(1))
            if v is not None:
                return {"price": v}
    m = _TITLE.match(t)
    if m:
        # keep his own casing from the raw text where we can
        raw = re.split(r"(?i)\btitle\s+(?:to\s+)?", text, maxsplit=1)
        return {"title": (raw[1] if len(raw) == 2 else m.group(1)).strip(" .")}
    m = _COND.match(t)
    if m:
        return {"condition": m.group(1)}
    if t in ("free shipping", "use free shipping", "make shipping free"):
        return {"shipping_mode": "free"}
    return None


def pick_option(text: str, options):
    """Match a spoken answer to one of the offered options. Returns the option text or None."""
    if not options:
        return None
    t = norm(text)
    m = re.fullmatch(r"(?:option\s+|number\s+|the\s+)?(\w+)(?:\s+one|\s+option)?", t)
    if m and m.group(1) in ORDINALS and ORDINALS[m.group(1)] < len(options):
        return options[ORDINALS[m.group(1)]]
    best, score = None, 0.0
    tw = set(t.split())
    for o in options:
        on = norm(o)
        if not on:
            continue
        if t == on or (len(t) >= 3 and (t in on or on in t)):
            return o
        ow = set(on.split())
        s = len(tw & ow) / max(len(ow), 1)
        if s > score:
            best, score = o, s
    return best if score >= 0.6 else None


def module_for(text: str, modules: dict):
    """'list it' -> 'list-it'. modules: {id: {phrases: [...]}}"""
    t = norm(text)
    for mid, m in modules.items():
        for p in m.get("phrases", []):
            pn = norm(p)
            if t == pn or t.startswith(pn + " ") or t.endswith(" " + pn):
                return mid
    return None


VOICE_EXIT = (
    "hang up", "goodbye", "good bye", "bye", "bye bye", "end conversation",
    "end voice", "end chat", "end call", "stop talking", "exit voice",
    "close voice", "disconnect", "that's all for now", "thats all for now",
)
VOICE_NEW_CHAT = (
    "new chat", "new conversation", "new thread", "fresh chat",
    "start a new chat", "start new chat", "start a new conversation",
)
VOICE_SWITCH_HERMES = (
    "switch to hermes", "talk to hermes", "hand off to hermes", "ask hermes",
    "connect to hermes", "change to hermes", "use hermes",
)
VOICE_SWITCH_AGY = (
    "switch to antigravity", "switch to agy", "talk to antigravity", "talk to agy",
    "hand off to antigravity", "hand off to agy", "ask antigravity", "ask agy",
    "connect to antigravity", "connect to agy", "change to antigravity", "change to agy",
    "use antigravity", "use agy",
)


def _clean_voice_phrase(text: str) -> str:
    t = norm(text)
    t = re.sub(r"^(ok|okay|alright|all right|um|uh|hey|so|please)\s+", "", t)
    t = re.sub(r"\s+(please|now|thanks|thank you)$", "", t)
    return t


def voice_exit(text: str) -> bool:
    """True when the user wants to end a live 2-way voice session."""
    return _clean_voice_phrase(text) in VOICE_EXIT


def voice_new_chat(text: str) -> bool:
    """True when the user wants to start a fresh thread in live voice mode."""
    return _clean_voice_phrase(text) in VOICE_NEW_CHAT


def voice_switch(text: str):
    """Return 'hermes', 'antigravity', or None for a mid-conversation switch."""
    t = _clean_voice_phrase(text)
    if t in VOICE_SWITCH_HERMES:
        return "hermes"
    if t in VOICE_SWITCH_AGY:
        return "antigravity"
    return None
