"""Per-message response language (REPORTING.md §11.11, docs/LANGUAGE_POLICY.md).

Deterministic and testable; no model call is made for language. Precedence:
  1. an explicit output-language instruction in the CURRENT message ("answer in Russian", "по-английски",
     "o'zbekcha yoz", "кириллицада") - a presentation constraint: the rest of the message is still the task;
  2. the language of the current substantive request (marker words / letters, after removing identifiers);
  3. the previous response language of this conversation, for short or ambiguous input ("office2", "Carol",
     "2026-09-20", "ok");
  4. the dashboard language, only when a new conversation starts with ambiguous input.
Cyrillic is NOT assumed to be Russian: Uzbek Cyrillic letters/words decide Uzbek, Russian-only letters/words
decide Russian, and Cyrillic without either signal is "unresolved" (-> step 3/4), never a silent Russian guess.
Camera ids, directory names, numbers, dates, quoted text and code-like identifiers never decide the language.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass

SUPPORTED = ("en", "ru", "uz")

APOS = "'ʻʼ‘’`"
_A = f"[{APOS}]"

# ---------------------------------------------------------------- explicit instructions
_LANG_WORDS = {
    "en": r"english|англ\w*|ingliz\w*|инглиз\w*",
    "ru": r"russian|рус\w*|по-русски|rus(?:cha|\s+tilida)|рус\w*ча",
    "uz": rf"uzbek|o{_A}?zbek\w*|узбек\w*|ўзбек\w*|по-узбекски",
}
_SCRIPT_WORDS = {"cyrl": r"cyrillic|кирилл\w*|kirill\w*", "latn": r"latin|латин\w*|lotin\w*"}
_VERB = (r"(?:answer|reply|respond|write|say|tell me|explain|show|give|repeat|translate|continue|speak|"
         r"ответь|отвечай|ответьте|напиши|пиши|скажи|объясни|покажи|повтори|переведи|продолжай|говори|"
         rf"javob\s*ber\w*|yoz\w*|ayt\w*|tushuntir\w*|ko{_A}rsat\w*|takrorla\w*|tarjima\s*qil\w*|gapir\w*|"
         r"жавоб\s*бер\w*|ёз\w*|айт\w*|кўрсат\w*|такрорла\w*)")
_PLEASE = r"(?:please|пожалуйста|iltimos|илтимос)"


def _instr_patterns():
    out = []
    for lang, w in _LANG_WORDS.items():
        # "answer in Russian", "please reply in english", "in English please", "на русском", "по-русски"
        out.append((lang, rf"(?:{_PLEASE}\s*,?\s*)?(?:{_VERB}\s+(?:it\s+|that\s+|this\s+|me\s+|это\s+|мне\s+)?)?"
                          rf"(?:in|into|на|по)\s+(?:the\s+)?(?:{w})(?:\s+(?:language|языке|языком))?(?:\s*,?\s*{_PLEASE})?"))
        # "по-русски", "o'zbekcha", "inglizcha", "ruscha", "ўзбекча" (+ optional verb)
        po = {"en": "по-английски", "ru": "по-русски", "uz": "по-узбекски"}[lang]
        out.append((lang, rf"(?:{_VERB}\s+)?(?:{po}|(?:{w})(?:cha|ча|\s+tilida|\s+тилида)\b)"
                          rf"(?:\s+{_VERB})?(?:\s*,?\s*{_PLEASE})?"))
    return out


INSTR = [(lang, re.compile(rx, re.I)) for lang, rx in _instr_patterns()]
SCRIPT_INSTR = {s: re.compile(rf"\b(?:in\s+|на\s+)?(?:{w})(?:\s+(?:script|alphabet|yozuv\w*|ёзув\w*|алфавит\w*))?", re.I)
                for s, w in _SCRIPT_WORDS.items()}

# ---------------------------------------------------------------- language markers
EN = set("""the a an how much many what which who whom whose when where why is are was were be been did do does done
show list give tell me my our your you can could would please today yesterday tomorrow total hours hour minutes
minute seconds usage phone phones camera cameras incident incidents compare with than and or but only now same
period week month last this that these those of for on in at by to from all everyone every most least longest
hi hello hey thanks thank start over again repeat detection running alerts alert notifications
false alarms mean means meaning does report reports employees employee people person did use used using help
about more less spent time long anyone somebody any other except excluding between morning afternoon evening""".split())
UZ_LAT = set("""bugun kecha ertaga qancha necha nechta nima nimani qaysi kim kimning qachon qayerda nega uchun bilan va
yoki ham lekin faqat hozir shu bu u ular men biz siz sizga menga yordam ber bering bera olaman salom assalomu
alaykum rahmat raxmat xayr ha yo'q yoq emas edi bo'ldi bo'lgan bo'yicha ko'rsat ko'rsating ko'p kam eng hafta oy
kun soat daqiqa soniya hodisa hodisalar hodisani xodim xodimlar kamera kamerada kameralar telefon telefondan
foydalanish foydalanilgan foydalangan ishlatgan ishlatdi ishladimi aniqlash tekshir solishtir jami umumiy qayta
boshidan hisobot hisobotlar davr davomida oldin keyin ertalab kechqurun tushdan tanla yana iltimos""".split())
UZ_LAT_RX = re.compile(rf"\b\w*(?:o{_A}|g{_A})\w*\b|\b\w+(?:ning|dagi|lari|larni|chi|mi|miz|ingiz|yapti|moqda)\b", re.I)
RU = set("""и в во на за по с со к ко у о об от до из для что как какой какая какие сколько сегодня вчера завтра
покажи показать скажи был была было были это этот эта эти все всего всех только сейчас тоже ещё еще а но или
камера камеры камере инцидент инциденты инцидентов использование использования телефон телефона телефоном
кто больше меньше неделя неделю месяц день часы часов минут секунд спасибо привет здравствуйте пожалуйста
сравни итог итого время начать заново сначала повтори период нет да ли же""".split())
RU_ONLY_LETTERS = re.compile(r"[ыщьЫЩЬ]")                       # not in the Uzbek Cyrillic alphabet
RU_SUFFIX = re.compile(r"\b[а-яё]+(?:ая|ое|ые|ого|ому|ыми|ться|тся|ешь|ишь|ает|яет|ует|ите|ала|ило)\b", re.I)
UZ_CYR_LETTERS = re.compile(r"[ўқғҳЎҚҒҲ]")
UZ_CYR = set("""бугун кеча эртага қанча неча нечта нима нимани қайси ким қачон учун билан ва ёки ҳам лекин фақат
ҳозир шу бу мен биз сиз ёрдам салом ассалому алайкум раҳмат рахмат ха йўқ эмас эди бўлди бўлган бўйича кўрсат
кўп кам энг ҳафта ой кун соат дақиқа сония ҳодиса ходим камера телефон фойдаланиш аниқлаш жами""".split())
UZ_CYR_SUFFIX = re.compile(r"\b[а-яўқғҳ]+(?:нинг|даги|лари|ларни|дан|га|чи|ми)\b", re.I)

QUOTED = re.compile(r"\"[^\"]*\"|“[^”]*”|«[^»]*»|„[^“”]*[“”]|'[^'\n]{4,}'")
IDENT = re.compile(r"\b[\w.-]*\d[\w.-]*\b|\b\w+_\w+\b|https?://\S+|\S+@\S+")


@dataclass
class LangDecision:
    message: str | None          # language detected in THIS message (None = no usable signal)
    message_script: str | None   # latn | cyrl (Uzbek only)
    response: str                # resolved response language
    script: str                  # latn | cyrl for Uzbek; "native" otherwise
    reason: str                  # explicit_instruction | message_language | previous_language | dashboard_fallback
    previous: str | None
    explicit: bool
    task: str                    # the message with the language instruction removed (the actual task)

    def meta(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k != "task"}


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKC", s)
    for a in APOS[1:]:
        s = s.replace(a, "'")
    return s


def strip_protected(text: str, protected=()) -> str:
    """Remove what must never decide the language: quoted text, identifiers, numbers, dates, camera ids, names."""
    t = QUOTED.sub(" ", _fold(text))
    for p in sorted((x for x in protected if x), key=len, reverse=True):
        t = re.sub(rf"(?<!\w){re.escape(_fold(p))}(?!\w)", " ", t, flags=re.I)
    t = re.sub(r"\b[A-Z]{2,}\b", " ", t)                   # SQL keywords, acronyms, codes
    return IDENT.sub(" ", t)


def detect(text: str, protected=()) -> tuple[str | None, str | None, dict]:
    """-> (lang | None, uz script | None, scores). None when the message carries no usable signal."""
    t = strip_protected(text, protected)
    words = re.findall(r"[^\W\d_]+(?:'[^\W\d_]+)*", t.lower())
    cyr = sum(1 for ch in t if "а" <= ch.lower() <= "я" or ch in "ёЁўқғҳЎҚҒҲ")
    lat = sum(1 for ch in t if "a" <= ch.lower() <= "z")
    sc = {"en": 0.0, "ru": 0.0, "uz": 0.0}
    if cyr > lat:
        sc["uz"] += 2 * len(UZ_CYR_LETTERS.findall(t)) + sum(w in UZ_CYR for w in words) + 0.5 * len(UZ_CYR_SUFFIX.findall(t))
        sc["ru"] += 2 * len(RU_ONLY_LETTERS.findall(t)) + sum(w in RU for w in words) + 0.5 * len(RU_SUFFIX.findall(t))
        script = "cyrl"
    elif lat:
        sc["uz"] += sum(w in UZ_LAT or w.replace("'", "") in UZ_LAT for w in words) + 0.8 * len(UZ_LAT_RX.findall(t))
        sc["en"] += sum(w in EN for w in words)
        script = "latn"
    else:
        return None, None, sc
    best = max(sc, key=sc.get)
    ordered = sorted(sc.values(), reverse=True)
    if ordered[0] < 0.5 or ordered[0] == ordered[1]:
        return None, None, sc                          # no marker, or a tie -> genuinely ambiguous
    return best, (script if best == "uz" else None), sc


def _explicit(text: str) -> tuple[str | None, str | None, str]:
    """-> (language, script, text without the instruction)."""
    t = _fold(text)
    found, span = None, None
    for lang, rx in INSTR:
        m = rx.search(t)
        if m and m.group(0).strip() and (span is None or m.start() < span[0]):
            # "in English" must be an instruction, not a camera/report name: require a verb, a please, or that it
            # ends/starts the message or sits next to a separator
            before, after = t[:m.start()].strip(), t[m.end():].strip()
            has_verb = re.match(rf"(?:{_PLEASE}\s*,?\s*)?{_VERB}", m.group(0).strip(), re.I) or re.search(_PLEASE, m.group(0), re.I)
            standalone = (not before or before[-1:] in ".,:;!?-–—") or (not after or after[:1] in ".,:;!?-–—")
            if has_verb or standalone or re.search(r"по-|cha\b|ча\b|tilida|тилида", m.group(0), re.I):
                found, span = lang, (m.start(), m.end())
    script = None
    for s, rx in SCRIPT_INSTR.items():
        if rx.search(t):
            script = s
            if found is None and re.search(rf"(?:{_VERB}|{_PLEASE})", t, re.I):
                found = "uz"                          # "write it in Cyrillic" = Uzbek Cyrillic
                span = span or rx.search(t).span()
    if found is None:
        return None, None, text
    rest = (t[:span[0]] + " " + t[span[1]:]) if span else t
    for s, rx in SCRIPT_INSTR.items():
        rest = rx.sub(" ", rest)
    rest = re.sub(rf"^\s*(?:and|и|va|ва|,|:|;|-|–|—)\s*|\s*(?:and|и|va|ва|,|:|;|-|–|—)\s*$", " ", rest.strip(), flags=re.I)
    rest = re.sub(r"\s+", " ", rest).strip(" .,:;")
    if re.fullmatch(rf"(?:(?:{_VERB}|{_PLEASE}|it|that|this|me|это|мне|buni|shuni)\s*)*", rest, re.I):
        rest = ""                                     # only the instruction was given (e.g. "Write it in Cyrillic")
    if found == "uz" and script is None:
        script = "cyrl" if re.search(r"[а-яўқғҳ]", t[span[0]:span[1]] if span else "", re.I) else "latn"
    return found, script, rest


def resolve(text: str, *, previous: str | None = None, previous_script: str | None = None,
            dashboard: str = "en", protected=()) -> LangDecision:
    dashboard = dashboard if dashboard in SUPPORTED else "en"
    previous = previous if previous in SUPPORTED else None
    lang, script, task = _explicit(text or "")
    msg_lang, msg_script, _ = detect(task if lang else (text or ""), protected)
    if lang:
        return LangDecision(msg_lang, msg_script, lang, script or "native" if lang != "uz" else script or "latn",
                            "explicit_instruction", previous, True, task)
    if msg_lang:
        return LangDecision(msg_lang, msg_script, msg_lang, msg_script if msg_lang == "uz" else "native",
                            "message_language", previous, False, text)
    if previous:
        return LangDecision(None, None, previous, previous_script if previous == "uz" and previous_script else
                            ("latn" if previous == "uz" else "native"), "previous_language", previous, False, text)
    return LangDecision(None, None, dashboard, "latn" if dashboard == "uz" else "native", "dashboard_fallback",
                        None, False, text)


# ---------------------------------------------------------------- Uzbek Latin -> Cyrillic (server text only)
_DI = [("o'", "ў"), ("g'", "ғ"), ("sh", "ш"), ("ch", "ч"), ("yo", "ё"), ("yu", "ю"), ("ya", "я"), ("ye", "е"),
       ("ts", "ц")]
_SI = dict(zip("abdefghijklmnopqrstuvxyz", "абдефгҳижклмнопқрстувхйз"))
_HOLD_OPEN, _HOLD_CLOSE, _HOLD_BASE = "\ue000", "\ue001", 0xE100     # private-use: no digits, no letters


def to_cyrillic(text: str, protected=()) -> str:
    """Transliterate SERVER-rendered Uzbek Latin text to Uzbek Cyrillic. Protected strings (camera ids, names,
    incident ids, anything with a digit, URLs) are kept byte for byte."""
    if not text:
        return text
    keep: list[str] = []

    def hold(m):
        keep.append(m.group(0))
        return _HOLD_OPEN + chr(_HOLD_BASE + len(keep) - 1) + _HOLD_CLOSE
    t = text
    for p in sorted((x for x in protected if x), key=len, reverse=True):
        t = re.sub(rf"(?<!\w){re.escape(p)}(?!\w)", hold, t)
    # URLs, anything with a digit, product names, IANA timezone ids ("Asia/Tashkent") stay as they are
    t = re.sub(r"https?://\S+|\b[A-Z][A-Za-z_]+/[A-Za-z_/]+\b|\b[\w.-]*\d[\w.-]*\b|Numenor|Telegram|AI\b|v\d[\d.]*", hold, t)
    t = t.replace("ʻ", "'").replace("‘", "'").replace("’", "'")

    def word(m):
        w = m.group(0)
        out, i, low = [], 0, w.lower()
        while i < len(low):
            rep = next((b for a, b in _DI if low.startswith(a, i)), None)
            n = 2 if rep else 1
            if rep is None:
                c = low[i]
                rep = ("э" if i == 0 else "е") if c == "e" else "ъ" if c == "'" else _SI.get(c, c)
            out.append(rep)
            i += n
        s = "".join(out)
        if len(w) > 1 and w.isupper():
            return s.upper()
        return s[:1].upper() + s[1:] if w[:1].isupper() else s
    t = re.sub(r"[A-Za-z]+(?:'[A-Za-z]+)*'?", word, t)
    return re.sub(f"{_HOLD_OPEN}(.){_HOLD_CLOSE}", lambda m: keep[ord(m.group(1)) - _HOLD_BASE], t)


_TO_LAT = {"ў": "o'", "ғ": "g'", "ш": "sh", "ч": "ch", "ё": "yo", "ю": "yu", "я": "ya", "ц": "ts", "қ": "q", "ҳ": "h",
           "х": "x", "ж": "j", "й": "y", "ъ": "'", "ь": "", "э": "e", "а": "a", "б": "b", "в": "v", "г": "g", "д": "d",
           "е": "e", "з": "z", "и": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s",
           "т": "t", "у": "u", "ф": "f"}


def to_latin(text: str) -> str:
    """Uzbek Cyrillic -> Uzbek Latin, used ONLY to interpret the question (the deterministic parser and the model's
    vocabulary are Latin); the reply keeps the user's script. Word-initial "е" is "ye"."""
    def word(m):
        w = m.group(0)
        out = []
        for i, ch in enumerate(w):
            low = ch.lower()
            rep = "ye" if low == "е" and i == 0 else _TO_LAT.get(low, ch)
            out.append(rep.capitalize() if ch.isupper() and rep else rep)
        return "".join(out)
    return re.sub(r"[А-Яа-яЁёЎўҚқҒғҲҳ]+", word, text)


SKIP_KEYS = {"kind", "code", "report", "type", "key", "id", "link", "interpreted", "evidence", "audit_id", "lang",
             "interpreter", "primary", "reply_state", "presentation", "contract", "request", "_scope", "options",
             "incident_ids", "values", "partial", "partial_parts"}


def localize_answer(answer: dict, script: str, protected=()) -> dict:
    """Uzbek Cyrillic: transliterate every user-visible string of an answer rendered in Uzbek Latin."""
    if script != "cyrl":
        return answer

    def walk(v, key=None):
        if key in SKIP_KEYS:
            return v
        if isinstance(v, str):
            return to_cyrillic(v, protected)
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            return {k: walk(x, k) for k, x in v.items()}
        return v
    return {k: walk(v, k) for k, v in answer.items()}
