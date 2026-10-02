"""Conversational intent router (REPORTING.md §11.9) - runs BEFORE any model call or report.

A valid report schema is not evidence that the user asked for data. The router decides, from explicit
deterministic cues, which KIND of turn this is:

  greeting      "hello" (whole message)
  capabilities  questions about the assistant itself: what it can do, available reports, what to ask, help,
                "can you compare cameras?" with no concrete scope
  vague         a bare command with no object ("show me", "покажи") and no conversation to refer to
  mixed         a capabilities part AND an explicit data part ("what can you do, and how much usage today?")
  data          explicit data cues: a period, a camera, a person, a quantity/ranking/coverage question,
                an incident number
  unknown       none of the above - the model/rules interpretation decides, but a report is only executed
                when the rules layer ALSO sees a usage question or the conversation gives context

Only greeting / capabilities / vague / mixed are decided here "confidently"; they never depend on the model
(which is not called for them). Everything the router cannot place stays with the existing interpreters.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from app.chat.constraints import normalize

YOU = r"(?:you|u|ya|this assistant|the assistant|this bot|the bot|numenor)"
CAPS = [  # (regex, reason) - about the ASSISTANT itself
    (rf"\bw?h?at (?:else )?(?:can|could|do) {YOU} (?:do|offer|help with|show|answer)\b", "what_can_you_do"),
    (rf"\bwhat {YOU} can do\b", "what_can_you_do"),
    (rf"\bhow (?:can|could|do|does|will|would) {YOU} help\b", "how_can_you_help"),
    (rf"\b(?:your|its|the assistant'?s?) (?:features|capabilities|functions|abilities|skills|options)\b", "features"),
    (r"\bwhat are (?:your|the) (?:capabilities|features|functions|options)\b", "features"),
    (r"\bwhat (?:kinds? of |sorts? of |types? of )?(?:questions|things) (?:can i|could i|should i|do you|can you) (?:ask|answer)\b", "what_to_ask"),
    (r"\bwhat can i ask\b", "what_to_ask"),
    (rf"\b(?:which|what) (?:kinds? of |types? of )?reports? (?:can|could|do|does) {YOU}\b", "available_reports"),
    (r"\b(?:which|what) (?:kinds? of |types? of )?reports? (?:are|is) (?:there|available|supported)\b", "available_reports"),
    (r"\breports? (?:are )?available\b", "available_reports"),
    (r"^\s*(?:help|help me|menu|commands|options)\s*[.!?]*\s*$", "help"),
    (rf"\b(?:who|what) are {YOU}\b", "who_are_you"),
    (rf"\bhow does (?:the )?(?:system|assistant|numenor) work\b", "how_it_works"),
    (rf"\b(?:about|explain) (?:the )?(?:system|assistant|numenor)\b", "who_are_you"),
    # Russian
    (r"что (?:ты|вы) (?:ещё |еще )?(?:умеешь|умеете|можешь|можете)(?! показать [а-я]* ?(?:сегодня|вчера))", "what_can_you_do"),
    (r"(?:^|\s)что умеешь", "what_can_you_do"),
    (r"(?:чем|как) (?:ты |вы )?(?:можешь|можете|сможешь) помочь", "how_can_you_help"),
    (r"как(?:ие|ой|ая) (?:виды )?отч[её]т\w* (?:ты |вы )?(?:можешь|можете|умеешь|есть|доступн)", "available_reports"),
    (r"что (?:у тебя|у вас|тебя|вас) можно спросить|о ч[её]м (?:тебя|вас) можно спросить", "what_to_ask"),
    (r"(?:твои|ваши|свои|его) возможности|возможности (?:ассистента|бота|помощника|системы)", "features"),
    (r"^\s*(?:помощь|справка|помоги)\s*[.!?]*\s*$", "help"),
    (r"(?:^|\s)(?:кто (?:ты|вы)|(?:ты|вы) кто)(?:\s|$|[?.!])", "who_are_you"),
    (r"(?:расскажи|расскажите) о (?:себе|системе)", "who_are_you"),
    (r"как работает (?:система|ассистент|нуменор)", "how_it_works"),
    # Uzbek (Latin & Cyrillic)
    (r"nima(?:lar)?(?:ni)? qila ol(?:asan|asiz)", "what_can_you_do"),
    (r"qanday hisobot\w*", "available_reports"),
    (r"qanday yordam", "how_can_you_help"),
    (r"(?:sendan|sizdan) nima\w* so'ra", "what_to_ask"),
    (r"imkoniyat\w*", "features"),
    (r"(?:sen )?kimsan|(?:siz )?kimsiz|o'zing(?:iz)? haqing(?:iz)?da|tizim haqida", "who_are_you"),
    (r"tizim qanday ishlaydi", "how_it_works"),
    (r"^\s*yordam\s*[.!?]*\s*$", "help"),
    (r"нима(?:лар)?(?:ни)? қила ол(?:асан|асиз)", "what_can_you_do"),
    (r"қандай ҳисобот\w*", "available_reports"),
    (r"қандай ёрдам", "how_can_you_help"),
    (r"(?:сендан|сиздан) нима\w* сўра", "what_to_ask"),
    (r"имконият\w*", "features"),
    (r"(?:сен )?кимсан|(?:сиз )?кимсиз|ўзинг(?:из)? ҳақин(?:гиз)?да|тизим ҳақида", "who_are_you"),
    (r"тизим қандай ишлайди", "how_it_works"),
    (r"^\s*ёрдам\s*[.!?]*\s*$", "help"),
]
# "Can you compare cameras?" - an ABILITY question; only data if it also names a concrete scope
ABILITY = (r"^\s*(?:can|could|do|will) (?:you|u) (?:also )?(?:compare|find|show|list|rank|count|check|track|detect|"
           r"report|see|tell)\b|^\s*(?:ты |вы )?(?:можешь|можете|умеешь) (?:сравн|найти|показ|посчит)|"
           r"(?:solishtira|topa|ko'rsata|hisoblay)\s?olasanmi\s*[?.!]*\s*$")
VAGUE = (r"^\s*(?:show(?: me)?(?: it| that)?|tell me|list|report|give me|display|покажи(?: мне)?|скажи|выведи|"
         r"ko'rsat(?:ing)?|ayt(?:ing)?|ber)\s*[.!?]*\s*$")
QUANTITY = (r"\bhow (?:much|many|long|often)\b|\bwho (?:used|was|spent|had)\b|\bwhich (?:camera|employee|person|incident)|"
            r"\b(?:total|longest|latest|most|compare|comparison|trend|incidents?|alerts?|notifications?|coverage|"
            r"phone use|phone usage|usage|peak|which hours?)\b|\bwas detection\b|\bis detection\b|\bdetection (?:running|working|on)\b|"
            r"сколько|кто (?:больше|чаще|использ)|как(?:ая|ой) камер|сравни|инцидент|уведомлен|использован|пик|в какие час|нарушен|"
            r"обнаружение работал|работало ли обнаружение|работает ли обнаружение|"
            r"qancha|nechta|kim (?:ko'p|eng)|qaysi kamera|solishtir|hodisa|foydalanish|foydalan|aniqlash ishla|pik|qaysi soat|"
            r"sleep|sleeping|posture|сон|спящ|уснул|uyqu|uxla|uxlagan|uxlash|"
            r"zone|zones|workstation|danger|hazard|zona|zonalar|ish o'rni|ish joyi|"
            r"shift|shifts|break|breaks|смена|перерыв|smena|smenalar|tanaffus|tushlik")


@dataclass
class Route:
    intent: str                 # greeting | capabilities | vague | mixed | data | unknown
    confident: bool
    reason: str
    data_text: str | None = None   # the data clause of a mixed question


def _cap(q: str) -> str | None:
    for rx, why in CAPS:
        if re.search(rx, q):
            return why
    return None


def _has_scope(c) -> bool:
    """A concrete, parsed restriction: period, camera, person, exclusion, clock window or incident number."""
    return bool(c.periods or c.cameras or c.unknown_cameras or c.exclude_cameras or c.employees or c.exclude_employees
                or c.employee_tokens or c.time_window or c.issues)


def route(question: str, c, *, has_context: bool, greeting_rx: str) -> Route:
    q = normalize(question)
    if re.search(greeting_rx, q.strip()):
        return Route("greeting", True, "greeting")
    cap = _cap(q)
    scope = _has_scope(c)
    data_cue = scope or bool(re.search(QUANTITY, q)) or bool(re.search(r"#\d|\bincident\s*\d", q))
    if cap:
        # split "what can you do, and how much usage today?" into its parts; the data part must stand alone
        parts = [p for p in re.split(r"\s*(?:,\s*)?(?:\band\b|\balso\b|\bи\b|\bva\b|\bhamda\b|[,;?])\s*", question) if p.strip()]
        data_parts = [p for p in parts if not _cap(normalize(p)) and re.search(QUANTITY, normalize(p))]
        if data_parts and (scope or re.search(QUANTITY, normalize(" ".join(data_parts)))):
            return Route("mixed", True, cap, " ".join(data_parts).strip())
        if scope and not data_parts:
            return Route("data", False, "capability_words_with_scope")      # "what can you show for office2 today"
        return Route("capabilities", True, cap)
    if re.search(ABILITY, q) and not scope:
        return Route("capabilities", True, "ability_question")            # "can you compare cameras?"
    if re.search(VAGUE, q) and not has_context:
        return Route("vague", True, "bare_command")
    if data_cue:
        return Route("data", False, "scope" if scope else "data_words")
    return Route("unknown", False, "no_cue")
