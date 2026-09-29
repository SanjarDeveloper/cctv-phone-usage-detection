"""Service switches through the Assistant: "turn off phone detection", "включи уведомления опасной зоны в телеграм".

Deterministic (no model): a command is recognised by keywords (en / ru / uz latin+cyrillic), turned into a PROPOSAL
of settings changes, and NOTHING changes until a superadmin presses Confirm (server.py applies it through the
normal settings path and audits who/when). Overlay layers are per browser, so they come back as a client action
that the browser applies after the same Confirm.
"""
from __future__ import annotations

import re

_W = r"['ʻ‘’`]?"                       # uz apostrophe variants (o'chir, oʻchir)
ON = re.compile(r"\b(?:turn\s+on|switch\s+on|enable|activate|start|resume|unmute|включи\w*|вкл\b|активир\w*|запуст\w*|"
                r"возобнов\w*|yoq\w*|ishga\s+tushir\w*|faollashtir\w*|ёқ\w*|ишга\s+тушир\w*)", re.I)
OFF = re.compile(r"\b(?:turn\s+off|switch\s+off|disable|deactivate|stop|pause|mute|выключи\w*|выкл\b|отключи\w*|"
                 rf"останови\w*|o{_W}chir\w*|to{_W}xtat\w*|ўчир\w*|тўхтат\w*)", re.I)
STATUS = re.compile(r"\b(?:status|what\s+is\s+(?:on|off|running|enabled)|which\s+services|статус|что\s+включен\w*|"
                    r"holat\w*|qaysi\s+xizmat\w*|ҳолат\w*)", re.I)

PHONE = re.compile(r"(?:phone|телефон|telefon)", re.I)
SLEEP = re.compile(r"(?:sleep|posture|сон|спящ|поз[аы]|uyqu|уйқу)", re.I)
ZONE = re.compile(r"(?:danger|zone|опасн|зон[аыу]|xavf|zona|хавф)", re.I)
TG = re.compile(r"(?:telegram|телеграм|notif|alert|уведомл|оповещ|xabar|ogohlantir|хабар)", re.I)
OVERLAY = re.compile(r"(?:overlay|layer|оверле|слой|qatlam|қатлам)", re.I)
IDS = re.compile(r"(?:\bids?\b|identit|идентиф|\bid\b)", re.I)
VIEW3D = re.compile(r"(?:\b3d\b|3д|three.?d)", re.I)

# key -> label shown in the proposal / result
LABELS = {
    "phone.enabled": "Phone detection",
    "sleep_posture.enabled": "Sleep / posture detection",
    "sleep_alerts.telegram_enabled": "Sleeping-posture alerts in Telegram",
    "zones.enabled": "Danger-zone monitoring",
    "alerting.telegram_enabled": "Telegram alerts for phone use",
    "zones.telegram_enabled": "Danger-zone entry notifications in Telegram",
    "spatial.viewer_3d": "3D office view (Digital twin)",
}
SWITCHES = list(LABELS)
LAYER_LABELS = {"phone": "Phone overlay", "sleep": "Sleep overlay", "ids": "IDs overlay", "danger": "Danger-zone overlay"}


SECRET = re.compile(r"(?:password|passwd|token|api.?key|secret|credential|пароль|парол[ия]|токен|ключ\w*\s+api|"
                    r"parol\w*|maxfiy\s+kalit|пароли)", re.I)
DATA = re.compile(r"(?:incident|event|record|data|log|histor|инцидент|событи|запис|данн|истори|журнал|hodisa|yozuv|"
                  r"ma.?lumot|tarix|ҳодиса|ёзув|маълумот)", re.I)
DELETE = re.compile(r"(?<![^\W\d_])(?:delete|remove|erase|wipe|purge|clear|drop|truncate|edit|modify|alter|удали\w*|сотри\w*|"
                    r"очисти\w*|измени\w*|исправь\w*|o{0}chirib\s+tashla\w*|tozala\w*|o{0}zgartir\w*|ўчириб\s+ташла\w*|"
                    r"тозала\w*|ўзгартир\w*)".format(_W), re.I)


def parse(question: str) -> dict | None:
    """-> None (not a service command) or {"kind": "set"|"status"|"unsupported"|"clarify"|"refuse", ...}."""
    q = " ".join(str(question or "").split())
    if not q or len(q) > 500:
        return None
    # never: secrets, or changing / deleting recorded data (the assistant is read-only for data)
    if SECRET.search(q):
        return {"kind": "unsupported", "text": "I can't show passwords, tokens or keys. Sign-in and secrets are managed "
                                               "by administrators on the server, not through the Assistant."}
    if DELETE.search(q) and DATA.search(q) and not re.search(r"(?:overlay|layer|слой|qatlam)", q, re.I):
        return {"kind": "unsupported", "text": "I can't delete or change recorded data. I only read reports; "
                                               "administrators review incidents on the Incidents page."}
    if len(q) > 200:
        return None
    lead = re.sub(r"^(?:please|pls|can\s+you|could\s+you|would\s+you|пожалуйста|можешь|iltimos|илтимос)[\s,]+", "", q, flags=re.I)
    # a COMMAND: the verb opens the sentence (en/ru) or closes it (uz is verb-final); "when did phone use stop?"
    # is a question about data, not a command
    cmd = lambda rx: bool(rx.match(lead)) or bool(re.search(rx.pattern + r"\w*[\s.!]*$", lead, re.I))  # noqa: E731
    on, off = cmd(ON), cmd(OFF)
    if OVERLAY.search(q):                                   # show / hide only for overlays ("show incidents" is a question)
        on = on or bool(re.match(r"(?:show|display|покажи|отобрази|ko{0}rsat)".format(_W), lead, re.I))
        off = off or bool(re.match(r"(?:hide|скрой|убери|yashir)", lead, re.I))
    if not (on or off):
        if STATUS.search(q) and (PHONE.search(q) or SLEEP.search(q) or ZONE.search(q) or TG.search(q)
                                 or re.search(r"(?:service|сервис|xizmat|хизмат|feature|функци)", q, re.I)):
            return {"kind": "status"}
        return None
    if on and off:
        return {"kind": "clarify", "text": "Please ask for one thing at a time: turn something on OR off."}
    val = on
    if OVERLAY.search(q):                                   # live-page layers (per browser)
        layers = [k for k, rx in (("phone", PHONE), ("sleep", SLEEP), ("ids", IDS), ("danger", ZONE)) if rx.search(q)]
        if not layers and re.search(r"(?:\ball\b|все|barcha|ҳамма)", q, re.I):
            layers = list(LAYER_LABELS)
        if not layers:
            return {"kind": "clarify", "text": "Which overlay? Phone, sleep, IDs or danger zone."}
        return {"kind": "set", "changes": {}, "client": {"overlay": {k: val for k in layers}}}
    if VIEW3D.search(q):
        return {"kind": "set", "changes": {"spatial.viewer_3d": val}}
    tg = bool(TG.search(q))
    if SLEEP.search(q):
        return {"kind": "set", "changes": {"sleep_alerts.telegram_enabled" if tg else "sleep_posture.enabled": val}}
    if ZONE.search(q):
        return {"kind": "set", "changes": {"zones.telegram_enabled" if tg else "zones.enabled": val}}
    if PHONE.search(q):
        return {"kind": "set", "changes": {"alerting.telegram_enabled" if tg else "phone.enabled": val}}
    if tg:                                                  # "turn off telegram alerts" = every Telegram alert
        return {"kind": "set", "changes": {"alerting.telegram_enabled": val, "zones.telegram_enabled": val,
                                           "sleep_alerts.telegram_enabled": val}}
    return {"kind": "clarify", "text": "Which service? Phone detection, sleep/posture detection, danger-zone monitoring, "
                                       "Telegram alerts (phone or danger zone), overlays or the 3D view."}


def describe(changes: dict, client: dict | None) -> list[str]:
    out = [f"{LABELS.get(k, k)} → {'ON' if v else 'OFF'}" for k, v in changes.items()]
    for k, v in ((client or {}).get("overlay") or {}).items():
        out.append(f"{LAYER_LABELS[k]} (this browser) → {'ON' if v else 'OFF'}")
    return out


# ---------------------------------------------------------------- replies in the user's language (en / ru / uz)
TR = {
    "Phone detection": ("Обнаружение телефона", "Telefonni aniqlash"),
    "Sleep / posture detection": ("Обнаружение сна / позы", "Uyqu / holatni aniqlash"),
    "Danger-zone monitoring": ("Мониторинг опасных зон", "Xavfli zonalarni kuzatish"),
    "Sleeping-posture alerts in Telegram": ("Оповещения о возможной позе сна в Telegram", "Uyqu holati haqida Telegram xabarlari"),
    "Telegram alerts for phone use": ("Telegram-оповещения об использовании телефона", "Telefon ishlatilishi haqida Telegram xabarlari"),
    "Danger-zone entry notifications in Telegram": ("Уведомления о входе в опасную зону в Telegram", "Xavfli zonaga kirish haqida Telegram xabarlari"),
    "3D office view (Digital twin)": ("3D-вид офиса (цифровой двойник)", "Ofisning 3D ko'rinishi (raqamli egizak)"),
    "Phone overlay": ("Слой «Телефон»", "«Telefon» qatlami"),
    "Sleep overlay": ("Слой «Сон»", "«Uyqu» qatlami"),
    "IDs overlay": ("Слой «ID»", "«ID» qatlami"),
    "Danger-zone overlay": ("Слой «Опасная зона»", "«Xavfli zona» qatlami"),
    "(this browser)": ("(этот браузер)", "(shu brauzer)"),
    "ON": ("ВКЛ", "YONIQ"), "OFF": ("ВЫКЛ", "O'CHIQ"),
    "Confirm this change?": ("Подтвердить изменение?", "O'zgarishni tasdiqlaysizmi?"),
    "Service status": ("Статус сервисов", "Xizmatlar holati"),
    "Nothing to change - already set": ("Менять нечего — уже установлено", "O'zgartirish shart emas — allaqachon shunday"),
    "Only administrators can turn services on or off. Ask an administrator.":
        ("Включать и выключать сервисы могут только администраторы. Обратитесь к администратору.",
         "Xizmatlarni faqat administratorlar yoqib-o'chira oladi. Administratorga murojaat qiling."),
    "Please ask for one thing at a time: turn something on OR off.":
        ("Пожалуйста, одна команда за раз: включить ИЛИ выключить.",
         "Iltimos, bir vaqtda bitta buyruq: yoqish YOKI o'chirish."),
    "Which overlay? Phone, sleep, IDs or danger zone.":
        ("Какой слой? Телефон, сон, ID или опасная зона.", "Qaysi qatlam? Telefon, uyqu, ID yoki xavfli zona."),
    "Which service? Phone detection, sleep/posture detection, danger-zone monitoring, Telegram alerts (phone or danger zone), overlays or the 3D view.":
        ("Какой сервис? Обнаружение телефона, обнаружение сна/позы, мониторинг опасных зон, Telegram-оповещения "
         "(телефон или опасная зона), слои или 3D-вид.",
         "Qaysi xizmat? Telefonni aniqlash, uyqu/holatni aniqlash, xavfli zonalarni kuzatish, Telegram xabarlari "
         "(telefon yoki xavfli zona), qatlamlar yoki 3D ko'rinish."),
    "Sleep / posture detection is experimental and dashboard-only; it never sends Telegram messages. I can turn the detection itself on or off.":
        ("Обнаружение сна/позы — экспериментальная функция только для панели, она не отправляет сообщения в Telegram. "
         "Могу включить или выключить само обнаружение.",
         "Uyqu/holatni aniqlash tajribaviy va faqat panelda ko'rinadi, Telegramga xabar yubormaydi. "
         "Aniqlashning o'zini yoqib yoki o'chirib bera olaman."),
    "I can't show passwords, tokens or keys. Sign-in and secrets are managed by administrators on the server, not through the Assistant.":
        ("Я не могу показывать пароли, токены или ключи. Вход и секреты настраивают администраторы на сервере, "
         "а не через Ассистента.",
         "Parollar, tokenlar yoki kalitlarni ko'rsata olmayman. Kirish va maxfiy ma'lumotlarni administratorlar "
         "serverda boshqaradi, Yordamchi orqali emas."),
    "I can't delete or change recorded data. I only read reports; administrators review incidents on the Incidents page.":
        ("Я не могу удалять или изменять записанные данные. Я только читаю отчёты; администраторы проверяют "
         "инциденты на странице «Инциденты».",
         "Qayd etilgan ma'lumotlarni o'chira yoki o'zgartira olmayman. Men faqat hisobotlarni o'qiyman; "
         "administratorlar hodisalarni «Hodisalar» sahifasida ko'rib chiqadi."),
    "Danger-zone Telegram also needs zones.notifications_approved: true in config.yaml; until then events stay on the dashboard.":
        ("Для Telegram по опасным зонам также нужно zones.notifications_approved: true в config.yaml; до этого события "
         "остаются только на панели.",
         "Xavfli zona Telegram xabarlari uchun config.yaml da zones.notifications_approved: true ham kerak; ungacha "
         "hodisalar faqat panelda qoladi."),
    "Only zones whose notification policy is 'telegram' send messages.":
        ("Сообщения отправляют только зоны с политикой уведомлений «telegram».",
         "Faqat bildirishnoma siyosati «telegram» bo'lgan zonalar xabar yuboradi."),
    "No phone incidents or phone alerts will be created while it is off. Tracking, posture, identity and danger zones keep running.":
        ("Пока выключено, инциденты и оповещения о телефоне не создаются. Трекинг, поза, идентификация и опасные зоны "
         "продолжают работать.",
         "O'chiq paytda telefon hodisalari va ogohlantirishlari yaratilmaydi. Kuzatish, holat, identifikatsiya va "
         "xavfli zonalar ishlashda davom etadi."),
}


def lang_of(question: str) -> tuple[str, str | None]:
    """-> (en|ru|uz, 'cyrl' for Uzbek Cyrillic). Falls back on the script: Cyrillic -> ru, otherwise en."""
    try:
        from app.chat import language as L
        lang, script, _ = L.detect(question)
    except Exception:
        lang, script = None, None
    if lang is None:
        cyr = sum(1 for ch in question if "Ѐ" <= ch <= "ӿ")
        lang = "ru" if cyr > len(question) / 4 else "en"
    return lang, script


def tr(text: str, lang: str, script: str | None = None) -> str:
    if lang == "en" or text not in TR:
        out = text
    else:
        out = TR[text][0 if lang == "ru" else 1]
    if lang == "uz" and script == "cyrl":
        from app.chat import language as L
        out = L.to_cyrillic(out)
    return out


def describe_l(changes: dict, client: dict | None, lang: str, script: str | None = None) -> list[str]:
    out = [f"{tr(LABELS.get(k, k), lang, script)} → {tr('ON' if v else 'OFF', lang, script)}" for k, v in changes.items()]
    for k, v in ((client or {}).get("overlay") or {}).items():
        out.append(f"{tr(LAYER_LABELS[k], lang, script)} {tr('(this browser)', lang, script)} → {tr('ON' if v else 'OFF', lang, script)}")
    return out
