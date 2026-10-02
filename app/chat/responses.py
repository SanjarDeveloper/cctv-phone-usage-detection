"""Deterministic, localized answers built only from report results (no model text, no model math).

Output is structured (headline, blocks, chips, how-calculated, limitations, evidence) and rendered by
the UI as TEXT. Names that come from data (cameras, employees) are inserted as values, never as
markup or format strings.
"""
from __future__ import annotations

from datetime import datetime

from app.analytics.periods import get_tz

LANGS = ("en", "ru", "uz")
MONTHS = {"en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]}


def _ru_plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return one
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return few
    return many


def n_inc(n: int, lang: str, case: str = "nom") -> str:
    """'8 incidents' / '8 инцидентов' / '8 ta hodisa'; case 'prep' -> 'в 8 инцидентах' form (ru only)."""
    if lang == "ru":
        if case == "prep":
            return f"{n} " + ("инциденте" if n % 10 == 1 and n % 100 != 11 else "инцидентах")
        return f"{n} " + _ru_plural(n, "инцидент", "инцидента", "инцидентов")
    if lang == "uz":
        return f"{n} ta hodisa"
    return f"{n} incident" + ("" if n == 1 else "s")


import contextvars

# requested presentation unit for THIS answer ("in hours", "hours and minutes", "in minutes"); set by the
# service around rendering. Conversion and rounding stay here, server-side - never in a model.
UNIT = contextvars.ContextVar("numenor_duration_unit", default=None)


def _dec(v: float, nd: int, lang: str) -> str:
    s = f"{v:.{nd}f}"
    return s.replace(".", ",") if lang in ("ru", "uz") else s


def fmt_dur(s, lang: str) -> str:
    if s is None:
        return {"en": "unavailable", "ru": "нет данных", "uz": "ma'lumot yo'q"}[lang]
    s = float(s)
    u = {"en": ("s", "min", "h"), "ru": ("с", "мин", "ч"), "uz": ("soniya", "daqiqa", "soat")}[lang]
    unit = UNIT.get()
    if unit == "h":
        h = s / 3600
        if 0 < h < 0.005:                                  # never show a real, non-zero time as "0.00 h"
            return f"< {_dec(0.01, 2, lang)} {u[2]}"
        return f"{_dec(h, 2, lang)} {u[2]}"
    if unit == "hm":
        t = int(round(s / 60))
        if s > 0 and t == 0:
            return f"< 1 {u[1]}"
        return f"{t // 60} {u[2]} {t % 60} {u[1]}"
    if unit == "min":
        return f"{_dec(s / 60, 1, lang)} {u[1]}"
    if s < 60:
        v = round(s, 1)
        v = int(v) if v == int(v) else v
        txt = str(v).replace(".", ",") if lang in ("ru", "uz") else str(v)
        return f"{txt} {u[0]}"
    t = int(round(s))
    h, m, sec = t // 3600, (t % 3600) // 60, t % 60
    if h:
        return f"{h} {u[2]} {m} {u[1]}"
    return f"{m} {u[1]} {sec} {u[0]}" if sec else f"{m} {u[1]}"


def fmt_signed_dur(s, lang):
    return ("+" if s > 0 else "−" if s < 0 else "±") + fmt_dur(abs(s), lang)


def pct(x: float, lang: str) -> str:
    v = round(100 * x, 1)
    v = int(v) if v == int(v) else v
    t = str(v).replace(".", ",") if lang in ("ru", "uz") else str(v)
    return f"{t} %" if lang in ("ru", "uz") else f"{t}%"


def _dt(t: float, tz: str) -> datetime:
    return datetime.fromtimestamp(t, get_tz(tz))


def fmt_hm(t, tz):
    return _dt(t, tz).strftime("%H:%M")


def fmt_date(t_or_iso, tz, lang):
    d = _dt(t_or_iso, tz).date() if isinstance(t_or_iso, (int, float)) else datetime.fromisoformat(t_or_iso).date()
    if lang == "en":
        return f"{d.day} {MONTHS['en'][d.month - 1]} {d.year}"
    return d.strftime("%d.%m.%Y")


def fmt_dt(t, tz, lang):
    return f"{fmt_date(t, tz, lang)}, {_dt(t, tz).strftime('%H:%M:%S')}"


# ---------------------------------------------------------------- vocabulary
W = {
    "en": {"today": "Today", "yesterday": "Yesterday", "this_week": "This week", "last_week": "Last week",
           "this_month": "This month", "last_n_days": "Last {n} days",
           "morning": "morning", "afternoon": "afternoon", "evening": "evening", "work": "working hours",
           "until": "until {t}",
           "supported": "Supported phone use", "incidents": "Incidents", "anyone": "Time anyone was using a phone",
           "monitored": "Detection running", "camera": "Camera", "incident": "Incident", "started": "Started",
           "ended": "Ended", "status": "Status", "review": "Review", "span": "Elapsed span", "person": "Person",
           "unassigned": "Unassigned", "notification": "Notification", "assigned": "Assigned to",
           "video_down": "Video down", "no_data": "No data", "hour": "Hour", "day": "Day",
           "delivered": "Delivered", "partial": "Partly delivered", "failed": "Failed", "pending": "Sending",
           "suppressed": "Suppressed (limit)", "correct": "Confirmed", "false_alarm": "False alarm",
           "none": "Not reviewed", "st_live": "In progress", "st_interrupted": "Interrupted",
           "st_total_only": "Total only", "st_missing": "No duration", "st_exact": "Complete",
           "tz": "Time zone: {tz}", "cams": "Cameras: {c}", "excluded": "Not included: {c} (view only)",
           "rv_default": "False alarms excluded", "rv_confirmed": "Confirmed only", "rv_unreviewed": "Not reviewed only",
           "rv_false_alarm": "False alarms only", "detector": "Detector-only records included",
           "as_of": "As of {t} ({tz})", "yes": "yes", "no": "no",
           "same_elapsed": "{b} is counted only up to the same time of day ({t}) for a fair comparison.",
           "shown": "Showing {k} of {n}."},
    "ru": {"today": "Сегодня", "yesterday": "Вчера", "this_week": "Эта неделя", "last_week": "Прошлая неделя",
           "this_month": "Этот месяц", "last_n_days": "Последние {n} {days}",
           "morning": "утро", "afternoon": "день", "evening": "вечер", "work": "рабочее время",
           "until": "до {t}",
           "supported": "Подтверждённое использование телефона", "incidents": "Инциденты",
           "anyone": "Время, когда кто-либо пользовался телефоном", "monitored": "Обнаружение работало",
           "camera": "Камера", "incident": "Инцидент", "started": "Начало", "ended": "Конец", "status": "Статус",
           "review": "Проверка", "span": "Общая продолжительность", "person": "Сотрудник",
           "unassigned": "Не назначено", "notification": "Уведомление", "assigned": "Назначен",
           "video_down": "Нет видео", "no_data": "Нет данных", "hour": "Час", "day": "День",
           "delivered": "Доставлено", "partial": "Доставлено частично", "failed": "Не доставлено",
           "pending": "Отправляется", "suppressed": "Подавлено (лимит)", "correct": "Подтверждён",
           "false_alarm": "Ложная тревога", "none": "Не проверен", "st_live": "Идёт", "st_interrupted": "Прерван",
           "st_total_only": "Только итог", "st_missing": "Нет длительности", "st_exact": "Полные данные",
           "tz": "Часовой пояс: {tz}", "cams": "Камеры: {c}", "excluded": "Не учтены: {c} (только просмотр)",
           "rv_default": "Без ложных тревог", "rv_confirmed": "Только подтверждённые",
           "rv_unreviewed": "Только непроверенные", "rv_false_alarm": "Только ложные тревоги",
           "detector": "Учтены записи только детектора", "as_of": "По состоянию на {t} ({tz})",
           "yes": "да", "no": "нет",
           "same_elapsed": "Для честного сравнения период «{b}» учтён только до того же времени суток ({t}).",
           "shown": "Показано {k} из {n}."},
    "uz": {"today": "Bugun", "yesterday": "Kecha", "this_week": "Shu hafta", "last_week": "O'tgan hafta",
           "this_month": "Shu oy", "last_n_days": "Oxirgi {n} kun",
           "morning": "ertalab", "afternoon": "tushdan keyin", "evening": "kechqurun", "work": "ish vaqti",
           "until": "soat {t} gacha",
           "supported": "Tasdiqlangan telefon foydalanishi", "incidents": "Hodisalar",
           "anyone": "Kimdir telefondan foydalangan vaqt", "monitored": "Aniqlash ishlagan",
           "camera": "Kamera", "incident": "Hodisa", "started": "Boshlangan", "ended": "Tugagan", "status": "Holat",
           "review": "Tekshiruv", "span": "Umumiy davomiylik", "person": "Xodim", "unassigned": "Biriktirilmagan",
           "notification": "Bildirishnoma", "assigned": "Biriktirilgan", "video_down": "Video yo'q",
           "no_data": "Ma'lumot yo'q", "hour": "Soat", "day": "Kun",
           "delivered": "Yetkazildi", "partial": "Qisman yetkazildi", "failed": "Yetkazilmadi",
           "pending": "Yuborilmoqda", "suppressed": "Bostirildi (limit)", "correct": "Tasdiqlangan",
           "false_alarm": "Yolg'on signal", "none": "Ko'rib chiqilmagan", "st_live": "Davom etmoqda",
           "st_interrupted": "Uzilgan", "st_total_only": "Faqat jami", "st_missing": "Davomiylik yo'q",
           "st_exact": "To'liq ma'lumot",
           "tz": "Vaqt mintaqasi: {tz}", "cams": "Kameralar: {c}", "excluded": "Hisobga olinmagan: {c} (faqat ko'rish)",
           "rv_default": "Yolg'on signallarsiz", "rv_confirmed": "Faqat tasdiqlanganlar",
           "rv_unreviewed": "Faqat ko'rib chiqilmaganlar", "rv_false_alarm": "Faqat yolg'on signallar",
           "detector": "Faqat detektor yozuvlari ham hisobga olingan", "as_of": "{t} holatiga ko'ra ({tz})",
           "yes": "ha", "no": "yo'q",
           "same_elapsed": "Adolatli taqqoslash uchun «{b}» davri faqat kunning shu vaqtigacha ({t}) hisoblangan.",
           "shown": "{n} tadan {k} tasi ko'rsatildi."},
}

MSG = {
    "out_of_scope": {
        "en": "I can help with Numenor phone-usage incidents, reports, and monitoring status. I can’t answer unrelated questions.",
        "ru": "Я могу помочь с инцидентами использования телефона, отчётами и состоянием мониторинга Numenor. На посторонние вопросы я не отвечаю.",
        "uz": "Men faqat Numenor tizimidagi ofis telefon kuzatuvi, hodisalar va monitoring statistikasi bo'yicha yordam bera olaman. Iltimos, ofisdagi telefon foydalanishiga oid savol bering."},
    "judgement": {
        "en": "I can report recorded phone-use incidents, but I can’t judge anyone’s motivation, productivity, conduct or discipline.",
        "ru": "Я могу сообщать о зафиксированных инцидентах использования телефона, но не оцениваю мотивацию, продуктивность, поведение или дисциплину сотрудников.",
        "uz": "Men qayd etilgan telefon foydalanish hodisalari haqida xabar bera olaman, lekin xodimlarning motivatsiyasi, samaradorligi, xulqi yoki intizomiga baho bermayman."},
    "declined_part": {
        "en": "I answered only the Numenor part of your question; I can’t help with the unrelated part.",
        "ru": "Ответ дан только на часть вопроса о Numenor; на остальное я ответить не могу.",
        "uz": "Savolingizning faqat Numenor'ga oid qismiga javob berildi; qolgan qismiga yordam bera olmayman."},
    "c_which_period": {
        "en": "Which period do you mean? For example: today, yesterday, this week or a date (2026-09-20).",
        "ru": "За какой период? Например: сегодня, вчера, эта неделя или дата (2026-09-20).",
        "uz": "Qaysi davr nazarda tutilgan? Masalan: bugun, kecha, shu hafta yoki sana (2026-09-20)."},
    "c_which_camera": {
        "en": "I don’t know that camera. Available cameras: {cams}.",
        "ru": "Такой камеры нет. Доступные камеры: {cams}.",
        "uz": "Bunday kamera yo'q. Mavjud kameralar: {cams}."},
    "c_which_incident": {
        "en": "Which incident? Give its number, for example “incident 123”.",
        "ru": "Какой инцидент? Укажите номер, например «инцидент 123».",
        "uz": "Qaysi hodisa? Raqamini yozing, masalan: «hodisa 123»."},
    "c_work_schedule": {
        "en": "Working hours are not configured, so I can’t calculate “during work”. Ask about a whole day or a part of the day (morning, afternoon, evening) instead.",
        "ru": "Рабочее время не настроено, поэтому посчитать «в рабочее время» нельзя. Спросите про весь день или его часть (утро, день, вечер).",
        "uz": "Ish vaqti sozlanmagan, shuning uchun «ish vaqtida» hisoblab bo'lmaydi. Butun kun yoki kunning bir qismi (ertalab, tushdan keyin, kechqurun) haqida so'rang."},
    "c_ambiguous": {
        "en": "I’m not sure what you’d like to see. Pick a suggested question or ask about usage, incidents, notifications or monitoring.",
        "ru": "Не совсем понятно, что показать. Выберите предложенный вопрос или спросите об использовании, инцидентах, уведомлениях или мониторинге.",
        "uz": "Nimani ko'rsatish kerakligi aniq emas. Taklif etilgan savollardan birini tanlang yoki foydalanish, hodisalar, bildirishnomalar yoki kuzatuv haqida so'rang."},
    "denied_employee": {
        "en": "Named employee reports are not available for your role. Here are the longest recorded incidents instead.",
        "ru": "Отчёты по сотрудникам недоступны для вашей роли. Вместо этого — самые длинные зафиксированные инциденты.",
        "uz": "Xodimlar bo'yicha hisobotlar sizning rolingiz uchun mavjud emas. Buning o'rniga eng uzun qayd etilgan hodisalar."},
    "no_identity": {
        "en": "Employee identities have not been assigned. I can show the longest recorded incidents instead.",
        "ru": "Сотрудники для инцидентов не назначены. Вместо этого могу показать самые длинные зафиксированные инциденты.",
        "uz": "Hodisalarga xodimlar biriktirilmagan. Buning o'rniga eng uzun qayd etilgan hodisalarni ko'rsatishim mumkin."},
    "e_provider_unavailable": {
        "en": "The AI interpreter is unavailable right now. The suggested questions still work.",
        "ru": "ИИ-интерпретатор сейчас недоступен. Предложенные вопросы по-прежнему работают.",
        "uz": "Sun'iy intellekt talqinchisi hozir mavjud emas. Taklif etilgan savollar ishlashda davom etadi."},
    "e_provider_timeout": {
        "en": "Interpreting the question took too long. Please try again or use a suggested question.",
        "ru": "Разбор вопроса занял слишком много времени. Попробуйте ещё раз или выберите предложенный вопрос.",
        "uz": "Savolni tahlil qilish juda uzoq davom etdi. Qaytadan urinib ko'ring yoki taklif etilgan savolni tanlang."},
    "e_provider_bad_output": {
        "en": "I couldn’t interpret that reliably. Please rephrase it or use a suggested question.",
        "ru": "Не удалось надёжно разобрать вопрос. Переформулируйте его или выберите предложенный вопрос.",
        "uz": "Savolni ishonchli tushunib bo'lmadi. Boshqacha yozing yoki taklif etilgan savolni tanlang."},
    "w_permission_revoked": {
        "en": "This earlier answer is hidden because your current access no longer covers it. Ask again to see what you may view now.",
        "ru": "Этот прежний ответ скрыт: ваш текущий доступ его больше не охватывает. Задайте вопрос снова, чтобы увидеть доступные данные.",
        "uz": "Bu avvalgi javob yashirildi: joriy ruxsatingiz endi uni qamramaydi. Hozir ko'rishingiz mumkin bo'lgan ma'lumotni ko'rish uchun qaytadan so'rang."},
    "w_legacy_unscoped": {
        "en": "This earlier answer was saved before access checks were recorded, so it is hidden. Ask again to see current results.",
        "ru": "Этот прежний ответ сохранён до того, как стали записываться проверки доступа, поэтому он скрыт. Задайте вопрос снова.",
        "uz": "Bu avvalgi javob ruxsat tekshiruvlari yozilishidan oldin saqlangan, shuning uchun yashirildi. Qaytadan so'rang."},
    "e_too_large": {
        "en": "This period contains too many records to answer completely ({n} > {limit}). No partial total is shown; choose a shorter period or fewer cameras.",
        "ru": "В этом периоде слишком много записей для полного ответа ({n} > {limit}). Частичный итог не показывается; выберите период короче или меньше камер.",
        "uz": "Bu davrda to'liq javob berish uchun yozuvlar juda ko'p ({n} > {limit}). Qisman jami ko'rsatilmaydi; qisqaroq davr yoki kamroq kamera tanlang."},
    "e_report_timeout": {
        "en": "This report took too long to calculate completely, so no partial numbers are shown. Try a shorter period or fewer cameras.",
        "ru": "Расчёт этого отчёта занял слишком много времени, поэтому частичные числа не показываются. Выберите период короче или меньше камер.",
        "uz": "Bu hisobotni to'liq hisoblash juda uzoq davom etdi, shuning uchun qisman raqamlar ko'rsatilmaydi. Qisqaroq davr yoki kamroq kamera tanlang."},
    "e_busy": {
        "en": "The assistant is busy right now. Please try again in a moment.",
        "ru": "Ассистент сейчас занят. Попробуйте ещё раз через минуту.",
        "uz": "Yordamchi hozir band. Birozdan keyin qaytadan urinib ko'ring."},
    "greeting": {
        "en": "Hello! I’m Numenor Assistant. How can I help you with phone-usage reports today?",
        "ru": "Здравствуйте! Я ассистент Numenor. Чем помочь с отчётами об использовании телефонов?",
        "uz": "Assalomu alaykum! Men Numenor yordamchisiman. Telefon foydalanish hisobotlari bo'yicha qanday yordam bera olaman?"},
    "thanks": {
        "en": "You’re welcome! Ask me any time about phone-usage reports.",
        "ru": "Пожалуйста! Обращайтесь с вопросами об отчётах по использованию телефонов.",
        "uz": "Arzimaydi! Telefon foydalanish hisobotlari bo'yicha istalgan vaqtda so'rang."},
    "reset": {
        "en": "Okay, starting over - earlier filters are cleared. What would you like to see?",
        "ru": "Хорошо, начнём сначала - прежние фильтры сброшены. Что показать?",
        "uz": "Mayli, boshidan boshlaymiz - oldingi filtrlar tozalandi. Nimani ko'rsatay?"},
    "lang_only": {
        "en": "Okay, I’ll answer in English.", "ru": "Хорошо, буду отвечать по-русски.",
        "uz": "Mayli, o'zbek tilida javob beraman."},
    "nothing_to_repeat": {
        "en": "There is no earlier report in this conversation to show again. What would you like to see?",
        "ru": "В этом разговоре ещё нет отчёта, который можно показать снова. Что показать?",
        "uz": "Bu suhbatda qayta ko'rsatiladigan hisobot hali yo'q. Nimani ko'rsatay?"},
    "rerendered_as_of": {
        "en": "Same result as before (as of {t}); ask again to refresh it.",
        "ru": "Тот же результат, что и раньше (на {t}); спросите снова, чтобы обновить.",
        "uz": "Avvalgi natija ({t} holatiga ko'ra); yangilash uchun qaytadan so'rang."},
    "fu_by_camera": {"en": "Would you like a breakdown by camera?", "ru": "Показать разбивку по камерам?",
                     "uz": "Kameralar bo'yicha taqsimotini ko'rsataymi?"},
    "fu_incidents": {"en": "Would you like to see the incidents?", "ru": "Показать сами инциденты?",
                     "uz": "Hodisalarning o'zini ko'rsataymi?"},
    "fu_compare_yesterday": {"en": "Would you like to compare it with yesterday?", "ru": "Сравнить со вчерашним днём?",
                             "uz": "Kechagi kun bilan solishtiraymi?"},
    "capabilities": {
        "en": "I answer questions about Numenor's recorded data: supported phone-use time and incidents for a period, rankings by camera (and by person where reviewed assignments exist and your role allows it), comparisons, the longest or latest incidents, Telegram delivery, and whether detection was running. Every number comes from Numenor's reports, with its period, cameras and limitations. I can't answer unrelated questions or judge people.",
        "ru": "Я отвечаю на вопросы о данных Numenor: подтверждённое время использования телефона и инциденты за период, рейтинги по камерам (и по сотрудникам, если есть проверенные назначения и это разрешено вашей роли), сравнения, самые длинные или последние инциденты, доставка в Telegram и работа обнаружения. Все числа берутся из отчётов Numenor с указанием периода, камер и ограничений. На посторонние вопросы я не отвечаю и людей не оцениваю.",
        "uz": "Men Numenor ma'lumotlari haqidagi savollarga javob beraman: davr bo'yicha tasdiqlangan telefon foydalanish vaqti va hodisalar, kameralar bo'yicha reyting (tekshirilgan biriktirishlar bo'lsa va rolingiz ruxsat bersa, xodimlar bo'yicha ham), solishtirishlar, eng uzun yoki so'nggi hodisalar, Telegram yetkazilishi va aniqlash ishlagani. Barcha raqamlar davr, kameralar va cheklovlar bilan Numenor hisobotlaridan olinadi. Boshqa mavzudagi savollarga javob bermayman va odamlarga baho bermayman."},
    "c_which_employee": {
        "en": "Several people match that name: {names}. Which one do you mean?",
        "ru": "Этому имени соответствуют несколько человек: {names}. Кого вы имеете в виду?",
        "uz": "Bu ismga bir nechta odam mos keladi: {names}. Qaysi birini nazarda tutyapsiz?"},
    "c_unknown_employee": {
        "en": "I can't find \u201c{names}\u201d among the people in the Numenor directory. Check the name, or ask without a person.",
        "ru": "Не нахожу \u00ab{names}\u00bb среди сотрудников в справочнике Numenor. Проверьте имя или задайте вопрос без сотрудника.",
        "uz": "Numenor ro'yxatida \u00ab{names}\u00bb topilmadi. Ismni tekshiring yoki savolni xodimsiz bering."},
    "denied_employee_filter": {
        "en": "Reports about named people are not available for your role, so I can't show usage for a specific person. I won't substitute everyone's total.",
        "ru": "Отчёты по конкретным сотрудникам недоступны для вашей роли, поэтому я не могу показать использование конкретного человека. Общий итог вместо этого не подставляется.",
        "uz": "Aniq xodimlar bo'yicha hisobotlar sizning rolingiz uchun mavjud emas, shuning uchun muayyan odamning foydalanishini ko'rsata olmayman. Uning o'rniga umumiy jami ko'rsatilmaydi."},
    "note_default_period": {
        "en": "No period was given, so today is shown.",
        "ru": "Период не указан, поэтому показан сегодняшний день.",
        "uz": "Davr ko'rsatilmagan, shuning uchun bugungi kun ko'rsatildi."},
    "note_dropped_invented": {
        "en": "A restriction that was not in your question was ignored; the report uses only what you asked for.",
        "ru": "Ограничение, которого не было в вашем вопросе, не применено: отчёт учитывает только то, о чём вы спросили.",
        "uz": "Savolingizda bo'lmagan cheklov qo'llanmadi: hisobot faqat so'raganingizni hisobga oladi."},
    "e_cancelled": {"en": "Cancelled.", "ru": "Отменено.", "uz": "Bekor qilindi."},
    "note_scope_carried": {
        "en": "Still using the earlier filters ({dims}). Say \"all cameras\" or \"everyone\" to widen, or name another value.",
        "ru": "Сохранены прежние фильтры ({dims}). Скажите «все камеры» или «все сотрудники», чтобы расширить, или назовите другое значение.",
        "uz": "Oldingi filtrlar saqlandi ({dims}). Kengaytirish uchun \"barcha kameralar\" yoki \"barcha xodimlar\" deng yoki boshqa qiymatni ayting."},
    "note_model_fallback": {
        "en": "The local AI could not answer in time, so Basic matching interpreted this question.",
        "ru": "Локальный ИИ не смог ответить вовремя, поэтому вопрос разобран базовым сопоставлением.",
        "uz": "Mahalliy AI o'z vaqtida javob bera olmadi, shuning uchun savol oddiy moslashtirish orqali tahlil qilindi."},
    "note_general_answer": {
        "en": "General answer from the local AI - not based on Numenor data.",
        "ru": "Общий ответ локального ИИ - не на основе данных Numenor.",
        "uz": "Mahalliy AI umumiy javobi - Numenor ma'lumotlariga asoslanmagan."},
    "dim_period": {"en": "period", "ru": "период", "uz": "davr"},
    "dim_cameras": {"en": "cameras", "ru": "камеры", "uz": "kameralar"},
    "dim_exclude_cameras": {"en": "excluded cameras", "ru": "исключённые камеры", "uz": "chiqarilgan kameralar"},
    "dim_employees": {"en": "person", "ru": "сотрудник", "uz": "xodim"},
    "dim_exclude_employees": {"en": "excluded person", "ru": "исключённый сотрудник", "uz": "chiqarilgan xodim"},
    "dim_review": {"en": "review filter", "ru": "фильтр проверки", "uz": "tekshiruv filtri"},
    "note_exclusion_unassigned": {
        "en": "The total counts only usage a reviewer assigned to other people. Unassigned usage is shown separately: it may include the excluded person, so it is not attributed to anyone.",
        "ru": "Итог учитывает только использование, назначенное проверяющим другим сотрудникам. Неназначенное использование показано отдельно: оно может включать исключённого сотрудника, поэтому никому не приписывается.",
        "uz": "Jami faqat tekshiruvchi boshqa xodimlarga biriktirgan foydalanishni hisoblaydi. Biriktirilmagan foydalanish alohida ko'rsatiladi: unda chiqarilgan xodim ham bo'lishi mumkin, shuning uchun hech kimga yozilmaydi."},
    "e_rate_limited": {
        "en": "Too many questions in a short time. Please wait a minute.",
        "ru": "Слишком много вопросов за короткое время. Подождите минуту.",
        "uz": "Qisqa vaqt ichida juda ko'p savol berildi. Bir daqiqa kuting."},
    "e_error": {
        "en": "Something went wrong while preparing this report. Detection and notifications are not affected.",
        "ru": "При подготовке отчёта произошла ошибка. На обнаружение и уведомления это не влияет.",
        "uz": "Hisobotni tayyorlashda xatolik yuz berdi. Bu aniqlash va bildirishnomalarga ta'sir qilmaydi."},
    "not_found": {"en": "I couldn’t find incident #{id}.", "ru": "Инцидент №{id} не найден.",
                  "uz": "{id}-hodisa topilmadi."},
}

LIMIT = {
    "unreviewed_included": {
        "en": "Includes model detections that no person has reviewed yet.",
        "ru": "Включены обнаружения модели, которые ещё никто не проверил.",
        "uz": "Hali hech kim ko'rib chiqmagan model aniqlashlari ham kiritilgan."},
    "missing_durations": {
        "en": "{n} older incident(s) have no recorded supported duration; they are counted as incidents without time.",
        "ru": "У старых инцидентов ({n}) нет записанной длительности подтверждённого использования: они учтены как инциденты без времени.",
        "uz": "{n} ta eski hodisada tasdiqlangan foydalanish davomiyligi yozilmagan: ular vaqtsiz hodisa sifatida hisoblangan."},
    "boundary_ambiguous": {
        "en": "{n} older incident(s) cross the period boundary and only have a total, so their time is left out rather than guessed.",
        "ru": "Старые инциденты ({n}) выходят за границу периода и имеют только итог, поэтому их время не учтено, а не угадано.",
        "uz": "{n} ta eski hodisa davr chegarasidan chiqadi va faqat jami qiymatga ega, shuning uchun ularning vaqti taxmin qilinmay, hisobga olinmagan."},
    "interrupted": {
        "en": "{n} incident(s) were interrupted by a restart; their time is known only up to the last saved checkpoint.",
        "ru": "Инциденты ({n}) прерваны перезапуском: их время известно только до последней сохранённой отметки.",
        "uz": "{n} ta hodisa qayta ishga tushirish sababli uzilgan: ularning vaqti faqat oxirgi saqlangan nuqtagacha ma'lum."},
    "live_in_progress": {
        "en": "{n} incident(s) are still in progress; their time is counted up to now.",
        "ru": "Инциденты ({n}) ещё продолжаются: их время учтено до текущего момента.",
        "uz": "{n} ta hodisa hali davom etmoqda: ularning vaqti hozirgacha hisoblangan."},
    "legacy_rules": {
        "en": "Some incidents were recorded under older detection rules.",
        "ru": "Часть инцидентов записана по старым правилам обнаружения.",
        "uz": "Ba'zi hodisalar eski aniqlash qoidalari bo'yicha yozilgan."},
    "partial_period": {
        "en": "The period is still running; figures are as of {t}.",
        "ru": "Период ещё не закончился: данные на {t}.",
        "uz": "Davr hali tugamagan: ma'lumotlar {t} holatiga ko'ra."},
    "camera_observed_person_time": {
        "en": "Totals are camera-observed person-time: two people for one minute count as two minutes, and one person seen by two cameras may be counted twice.",
        "ru": "Итоги — это человеко-время по камерам: два человека по минуте дают две минуты, а один человек в поле зрения двух камер может быть учтён дважды.",
        "uz": "Jami — kameralar bo'yicha kishi-vaqt: ikki kishi bir daqiqadan ikki daqiqa hisoblanadi, ikki kamerada ko'ringan bir kishi ikki marta hisoblanishi mumkin."},
    "no_identity_by_default": {
        "en": "People are temporary track numbers, not identities.",
        "ru": "Люди обозначены временными номерами треков, а не личностями.",
        "uz": "Odamlar shaxs emas, balki vaqtinchalik trek raqamlari bilan belgilangan."},
    "assignments_reviewed_only": {
        "en": "Employee totals use only incidents that a person reviewed and assigned; unassigned time is shown separately.",
        "ru": "Итоги по сотрудникам учитывают только проверенные и назначенные вручную инциденты; неназначенное время показано отдельно.",
        "uz": "Xodimlar bo'yicha jami faqat inson tekshirib biriktirgan hodisalardan olinadi; biriktirilmagan vaqt alohida ko'rsatilgan."},
    "employee_exclusion_assigned_only": {
        "en": "Everyone-except totals count only incidents assigned to other people; unassigned incidents are listed separately and never attributed.",
        "ru": "Итог «все, кроме» учитывает только инциденты, назначенные другим сотрудникам; неназначенные показаны отдельно и никому не приписываются.",
        "uz": "\"Hammadan tashqari\" jami faqat boshqa xodimlarga biriktirilgan hodisalarni hisoblaydi; biriktirilmaganlari alohida ko'rsatiladi va hech kimga yozilmaydi."},
    "employee_filter_assigned_only": {
        "en": "Only incidents that a reviewer assigned to this person are counted; unassigned usage is never attributed to anyone, and overlapping time of the same person on several cameras counts once.",
        "ru": "Учитываются только инциденты, которые проверяющий назначил этому сотруднику; неназначенное использование никому не приписывается, а одновременное время одного человека на нескольких камерах учитывается один раз.",
        "uz": "Faqat tekshiruvchi shu xodimga biriktirgan hodisalar hisoblanadi; biriktirilmagan foydalanish hech kimga yozilmaydi, bir kishining bir nechta kameradagi bir vaqtdagi vaqti bir marta hisoblanadi."},
    "trend_unallocated": {
        "en": "{n} older incident(s) could not be placed in a time bucket and are not in the chart.",
        "ru": "Старые инциденты ({n}) нельзя отнести к интервалу, поэтому их нет на графике.",
        "uz": "{n} ta eski hodisani vaqt oralig'iga joylab bo'lmadi, shuning uchun ular grafikda yo'q."},
    "coverage_unknown_before": {
        "en": "Detection uptime has been recorded only since {d}; earlier time shows as “no data”.",
        "ru": "Работа обнаружения записывается только с {d}; более раннее время показано как «нет данных».",
        "uz": "Aniqlash ishlashi faqat {d} dan beri yozilmoqda; oldingi vaqt «ma'lumot yo'q» deb ko'rsatiladi."},
    "delivery_independent_of_incidents": {
        "en": "Notification results do not change incident counts: suppressed or failed alerts are still incidents.",
        "ru": "Результаты уведомлений не меняют число инцидентов: подавленные или недоставленные оповещения остаются инцидентами.",
        "uz": "Bildirishnoma natijalari hodisalar sonini o'zgartirmaydi: bostirilgan yoki yetkazilmagan ogohlantirishlar ham hodisa hisoblanadi."},
    "track_not_identity": {
        "en": "Track numbers are temporary and are not identities.",
        "ru": "Номера треков временные и не являются личностями.",
        "uz": "Trek raqamlari vaqtinchalik va shaxsni bildirmaydi."},
    "coverage_unrecorded": {
        "en": "Detection uptime is not recorded for {p} of this period, so it is unknown whether phone use could have been detected then; a low or zero result is not proof of no phone use.",
        "ru": "Для {p} этого периода нет записей о работе обнаружения, поэтому неизвестно, могло ли использование телефона быть обнаружено; низкий или нулевой результат не доказывает отсутствие использования.",
        "uz": "Bu davrning {p} qismi uchun aniqlash ishlagani haqida yozuv yo'q, shuning uchun o'sha paytda telefon foydalanishi aniqlanishi mumkin bo'lganmi — noma'lum; past yoki nol natija foydalanish bo'lmaganini isbotlamaydi."},
    "zero_not_monitored": {
        "en": "Detection was running for only {p} of this period, so a low or zero result is not proof of no phone use.",
        "ru": "Обнаружение работало лишь {p} этого периода, поэтому низкий или нулевой результат не доказывает отсутствие использования.",
        "uz": "Bu davrning faqat {p} qismida aniqlash ishlagan, shuning uchun past yoki nol natija foydalanish bo'lmaganini isbotlamaydi."},
}

HELP = {
    "supported_use": {
        "en": "Supported phone use is the time between consecutive confirmed “phone in use” checks of the same person, with each gap counted for at most {ttl} s. Time after an uncertain or negative check is never counted, so pauses and interruptions are excluded. It is observed evidence, not an exact measurement of all phone use.",
        "ru": "Подтверждённое использование — это время между последовательными проверками одного человека, подтвердившими «телефон используется»; каждый промежуток учитывается не более чем на {ttl} с. Время после неуверенной или отрицательной проверки не учитывается, поэтому паузы и перерывы исключены. Это наблюдаемые данные, а не точное измерение всего использования телефона.",
        "uz": "Tasdiqlangan foydalanish — bir kishining «telefondan foydalanmoqda» deb tasdiqlangan ketma-ket tekshiruvlari orasidagi vaqt; har bir oraliq ko'pi bilan {ttl} soniya hisoblanadi. Noaniq yoki salbiy tekshiruvdan keyingi vaqt hisoblanmaydi, shuning uchun pauza va uzilishlar kirmaydi. Bu kuzatilgan dalil, barcha foydalanishning aniq o'lchovi emas."},
    "incident": {
        "en": "An incident starts when one person accumulates {usage} s of supported phone use; it then continues until no confirmation is seen for {end} s. Shorter candidates are never stored or counted.",
        "ru": "Инцидент начинается, когда у одного человека накопится {usage} с подтверждённого использования, и продолжается, пока подтверждений нет {end} с. Более короткие случаи не сохраняются и не учитываются.",
        "uz": "Hodisa bir kishida {usage} soniya tasdiqlangan foydalanish to'planganda boshlanadi va {end} soniya davomida tasdiq bo'lmaguncha davom etadi. Qisqaroq holatlar saqlanmaydi va hisoblanmaydi."},
    "elapsed_span": {
        "en": "Elapsed span is the time from the first to the last confirmation of an incident, including pauses. Reports use supported use instead, because the span also counts interruptions.",
        "ru": "Общая продолжительность — время от первого до последнего подтверждения инцидента вместе с паузами. В отчётах используется подтверждённое использование, так как продолжительность учитывает и перерывы.",
        "uz": "Umumiy davomiylik — hodisaning birinchi va oxirgi tasdig'i orasidagi vaqt, pauzalar bilan birga. Hisobotlarda tasdiqlangan foydalanish ishlatiladi, chunki davomiylik uzilishlarni ham o'z ichiga oladi."},
    "person_time": {
        "en": "Person-time adds up every person: two people using a phone for one minute each is two person-minutes. Without identities across cameras, one person seen by two cameras can be counted twice.",
        "ru": "Человеко-время суммирует каждого человека: два человека, пользовавшиеся телефоном по минуте, дают две человеко-минуты. Без сопоставления личностей между камерами один человек в поле зрения двух камер может быть учтён дважды.",
        "uz": "Kishi-vaqt har bir kishini qo'shib hisoblaydi: ikki kishi bir daqiqadan foydalansa, ikki kishi-daqiqa bo'ladi. Kameralar orasida shaxslar aniqlanmagani uchun ikki kamerada ko'ringan bir kishi ikki marta hisoblanishi mumkin."},
    "anyone_using": {
        "en": "“Time anyone was using a phone” counts each moment once, however many people were using a phone at that moment.",
        "ru": "«Время, когда кто-либо пользовался телефоном» учитывает каждый момент один раз, сколько бы людей ни пользовались телефоном одновременно.",
        "uz": "«Kimdir telefondan foydalangan vaqt» har bir lahzani bir marta hisoblaydi, o'sha paytda nechta odam foydalanganidan qat'i nazar."},
    "coverage": {
        "en": "Monitoring coverage is the share of time a camera delivered video AND the phone-use verifier was working. When it is low, zero incidents do not mean zero use.",
        "ru": "Покрытие мониторинга — доля времени, когда камера передавала видео И проверка использования телефона работала. Если покрытие низкое, ноль инцидентов не означает отсутствие использования.",
        "uz": "Kuzatuv qamrovi — kamera video uzatgan VA telefon foydalanishini tekshirish ishlagan vaqt ulushi. Qamrov past bo'lsa, nol hodisa foydalanish bo'lmaganini anglatmaydi."},
    "false_alarm": {
        "en": "A false alarm is an incident that a reviewer marked as wrong. False alarms are excluded from usage totals.",
        "ru": "Ложная тревога — инцидент, который проверяющий отметил как ошибочный. Ложные тревоги не входят в итоги использования.",
        "uz": "Yolg'on signal — tekshiruvchi xato deb belgilagan hodisa. Yolg'on signallar foydalanish jamiga kirmaydi."},
    "unreviewed": {
        "en": "Unreviewed incidents were confirmed by the model but not yet checked by a person. They are included by default and labelled.",
        "ru": "Непроверенные инциденты подтверждены моделью, но ещё не проверены человеком. По умолчанию они учитываются и помечаются.",
        "uz": "Ko'rib chiqilmagan hodisalar model tomonidan tasdiqlangan, lekin hali inson tekshirmagan. Ular sukut bo'yicha hisobga olinadi va belgilanadi."},
    "suppressed": {
        "en": "A suppressed alert was not sent because the hourly alert limit was reached. The incident itself is still recorded and counted.",
        "ru": "Подавленное оповещение не отправлено, потому что достигнут часовой лимит. Сам инцидент записан и учитывается.",
        "uz": "Bostirilgan ogohlantirish soatlik limitga yetilgani uchun yuborilmagan. Hodisaning o'zi yozilgan va hisobga olinadi."},
    "shadow": {
        "en": "Shadow detections come from a comparison detector that never sends alerts. They are never counted as incidents.",
        "ru": "Теневые обнаружения даёт сравнительный детектор, который не отправляет оповещений. Они никогда не считаются инцидентами.",
        "uz": "Soya aniqlashlari ogohlantirish yubormaydigan taqqoslash detektoridan olinadi. Ular hech qachon hodisa hisoblanmaydi."},
    "track": {
        "en": "Track numbers are temporary numbers the video tracker gives each person. They restart and are reused, so they are not identities.",
        "ru": "Номера треков — временные номера, которые видеотрекер присваивает людям. Они сбрасываются и используются повторно, поэтому не являются личностями.",
        "uz": "Trek raqamlari — video kuzatuvchi har bir odamga beradigan vaqtinchalik raqamlar. Ular qayta boshlanadi va qayta ishlatiladi, shuning uchun shaxsni bildirmaydi."},
}

HOW = {
    "metric": {
        "en": "Supported use counts only the seconds between consecutive confirmed checks of the same person (at most {ttl} s per gap).",
        "ru": "Подтверждённое использование учитывает только секунды между последовательными подтверждёнными проверками одного человека (не более {ttl} с на промежуток).",
        "uz": "Tasdiqlangan foydalanish faqat bir kishining ketma-ket tasdiqlangan tekshiruvlari orasidagi soniyalarni hisoblaydi (har bir oraliq uchun ko'pi bilan {ttl} soniya)."},
    "inclusion": {
        "en": "Included: incidents verified by the model ({rv}). Shadow detections and detector-only records are excluded.",
        "ru": "Учтены: инциденты, подтверждённые моделью ({rv}). Теневые обнаружения и записи только детектора исключены.",
        "uz": "Hisobga olingan: model tasdiqlagan hodisalar ({rv}). Soya aniqlashlari va faqat detektor yozuvlari chiqarilgan."},
    "counting": {
        "en": "Incidents are counted by their start time; supported time is counted when it happened, split at midnight and period boundaries.",
        "ru": "Инциденты считаются по времени начала; подтверждённое время — по моменту, когда оно было, с разбиением на границе суток и периода.",
        "uz": "Hodisalar boshlanish vaqti bo'yicha, tasdiqlangan vaqt esa sodir bo'lgan paytiga ko'ra, yarim tun va davr chegarasida bo'lingan holda hisoblanadi."},
    "contract": {"en": "Reporting contract v{v}.", "ru": "Правила отчётности v{v}.", "uz": "Hisobot qoidalari v{v}."},
}

SUGGESTIONS = {
    "usage_today": {"en": "How much phone usage was detected today?", "ru": "Сколько использования телефона обнаружено сегодня?",
                    "uz": "Bugun qancha telefon foydalanishi aniqlandi?"},
    "incidents_yesterday": {"en": "How many incidents happened yesterday?", "ru": "Сколько инцидентов было вчера?",
                            "uz": "Kecha nechta hodisa bo'ldi?"},
    "camera_most": {"en": "Which camera recorded the most usage today?", "ru": "Какая камера зафиксировала больше всего использования сегодня?",
                    "uz": "Bugun qaysi kamera eng ko'p foydalanishni qayd etdi?"},
    "longest_today": {"en": "Show the longest incidents today.", "ru": "Покажи самые длинные инциденты за сегодня.",
                      "uz": "Bugungi eng uzun hodisalarni ko'rsat."},
    "people_today": {"en": "Who used their phone most today?", "ru": "Кто больше всех пользовался телефоном сегодня?",
                     "uz": "Bugun kim telefondan eng ko'p foydalandi?"},
    "compare_morning": {"en": "Compare this morning with yesterday morning.", "ru": "Сравни сегодняшнее утро со вчерашним.",
                        "uz": "Bugungi ertalabni kechagi ertalab bilan solishtir."},
    "false_alarms": {"en": "Which incidents were marked false alarms?", "ru": "Какие инциденты отмечены как ложная тревога?",
                     "uz": "Qaysi hodisalar yolg'on signal deb belgilangan?"},
    "failed_alerts": {"en": "Which Telegram alerts failed?", "ru": "Какие оповещения в Telegram не доставлены?",
                      "uz": "Qaysi Telegram ogohlantirishlari yetkazilmadi?"},
    "coverage_today": {"en": "Was detection working throughout the day?", "ru": "Работало ли обнаружение весь день?",
                       "uz": "Aniqlash kun bo'yi ishladimi?"},
    "what_supported": {"en": "What does supported usage mean?", "ru": "Что означает «подтверждённое использование»?",
                       "uz": "«Tasdiqlangan foydalanish» nimani anglatadi?"},
}


EN_PLURAL = {'missing_durations': ('1 older incident has no recorded supported duration; it is counted as an incident without time.', '{n} older incidents have no recorded supported duration; they are counted as incidents without time.'),
              'boundary_ambiguous': ('1 older incident crosses the period boundary and only has a total, so its time is left out rather than guessed.', '{n} older incidents cross the period boundary and only have a total, so their time is left out rather than guessed.'),
              'interrupted': ('1 incident was interrupted by a restart; its time is known only up to the last saved checkpoint.', '{n} incidents were interrupted by a restart; their time is known only up to the last saved checkpoint.'),
              'live_in_progress': ('1 incident is still in progress; its time is counted up to now.', '{n} incidents are still in progress; their time is counted up to now.'),
              'trend_unallocated': ('1 older incident could not be placed in a time bucket and is not in the chart.', '{n} older incidents could not be placed in a time bucket and are not in the chart.')}


def t(table: dict, key: str, lang: str, **kw) -> str:
    s = table[key].get(lang) or table[key]["en"]
    return s.format(**kw) if kw else s


# ---------------------------------------------------------------- labels
def period_label(p: dict, lang: str, tz: str) -> str:
    w = W[lang]
    k = p["kind"]
    if k in ("today", "yesterday"):
        base = w[k]
        if k == "yesterday" and p.get("days"):
            base += f" ({fmt_date(p['days'][0], tz, lang)})"
    elif k == "date" or (k == "range" and len(p.get("days", [])) == 1):
        base = fmt_date(p["days"][0], tz, lang)
    elif k == "range":
        base = f"{fmt_date(p['days'][0], tz, lang)} – {fmt_date(p['days'][-1], tz, lang)}"
    elif k == "last_n_days":
        n = len(p.get("days", []))
        base = w["last_n_days"].format(n=n, days=_ru_plural(n, "день", "дня", "дней") if lang == "ru" else "")
    else:
        base = w[k]
    if p.get("part"):
        base += f", {w[p['part']]}"
    if p.get("windows") and len(p.get("days", [])) == 1:
        a, b = p["windows"][0][0], p["windows"][-1][1]
        end = "24:00" if fmt_hm(b, tz) == "00:00" and b > a else fmt_hm(b, tz)
        base += f" ({fmt_hm(a, tz)}–{end})"
    return base


def _chips(r: dict, lang: str) -> list[str]:
    w = W[lang]
    tz = r.get("timezone", "")
    out = []
    if r.get("period"):
        out.append(period_label(r["period"], lang, tz))
    if r.get("compare_period"):
        out.append(period_label(r["compare_period"], lang, tz))
    out.append(w["tz"].format(tz=tz))
    cams = r.get("cameras") or {}
    if cams.get("included"):
        out.append(w["cams"].format(c=", ".join(cams["included"])))
    if cams.get("excluded_view_only"):
        out.append(w["excluded"].format(c=", ".join(cams["excluded_view_only"])))
    f = r.get("filters") or {}
    if f.get("review") and r["report"] not in ("notification_summary", "monitoring_coverage"):
        out.append(w["rv_" + f["review"]])
    if f.get("include_detector_only") and r["report"] not in ("notification_summary", "monitoring_coverage"):
        out.append(w["detector"])
    return out


def _limitations(r: dict, lang: str) -> list[str]:
    comp = (r.get("result") or {}).get("completeness") or {}
    tz = r.get("timezone", "")
    out = []
    for code in r.get("limitations", []):
        if code not in LIMIT:
            continue
        kw = {}
        if code in ("missing_durations", "boundary_ambiguous", "interrupted", "live_in_progress"):
            kw["n"] = comp.get({"missing_durations": "missing", "boundary_ambiguous": "ambiguous",
                                "live_in_progress": "live"}.get(code, code), 0)
            if not kw["n"]:
                continue
        if code == "trend_unallocated":
            kw["n"] = r["result"].get("unallocated_incidents", 0)
        if code == "partial_period":
            kw["t"] = fmt_hm(r["as_of"], tz)
        if code == "coverage_unknown_before":
            since = (r.get("result") or {}).get("coverage_data_since") or \
                    ((r.get("result") or {}).get("coverage") or {}).get("coverage_data_since")
            if not since:
                kw["d"] = "—"
            else:
                kw["d"] = fmt_dt(since, tz, lang)
        if lang == "en" and code in EN_PLURAL:
            out.append(EN_PLURAL[code][0 if kw.get("n") == 1 else 1].format(**kw))
        else:
            out.append(t(LIMIT, code, lang, **kw) if kw else t(LIMIT, code, lang))
    cov = (r.get("result") or {}).get("coverage")
    if cov and cov.get("unknown_share", 0) > 0.05:
        # uptime simply was not recorded (before analytics existed, or the service was down): unknown, not "off"
        out.insert(0, t(LIMIT, "coverage_unrecorded", lang, p=pct(cov["unknown_share"], lang)))
    elif cov and cov.get("monitored_share", 1) < 0.95:
        out.insert(0, t(LIMIT, "zero_not_monitored", lang, p=pct(cov["monitored_share"], lang)))
    return out


def _how(r: dict, lang: str, rule: dict) -> list[str]:
    rv = W[lang]["rv_" + (r.get("filters") or {}).get("review", "default")]
    out = [t(HOW, "metric", lang, ttl=rule.get("pos_ttl_s", 1.2)), t(HOW, "inclusion", lang, rv=rv.lower()),
           t(HOW, "counting", lang)]
    if r["report"] in ("usage_summary", "compare_usage", "usage_ranking", "usage_trend"):
        out.append(t(LIMIT, "camera_observed_person_time", lang))
    out.append(t(HOW, "contract", lang, v=r.get("contract", "1.0")))
    return out


def _status(e: dict, lang: str) -> str:
    return W[lang].get("st_" + str(e.get("status")), "")


def _review(v, lang):
    return W[lang]["none" if v is None else v]


# ---------------------------------------------------------------- report renderers
def render(r: dict, lang: str, rule: dict) -> dict:
    lang = lang if lang in LANGS else "en"
    fn = {"usage_summary": _summary, "compare_usage": _compare, "usage_ranking": _ranking,
          "find_incidents": _incidents, "usage_trend": _trend, "notification_summary": _notifications,
          "monitoring_coverage": _coverage, "incident_details": _details,
          "sleep_summary": _sleep_summary, "zone_summary": _zone_summary, "shift_summary": _shift_summary}[r["report"]]
    out = {"kind": "report", "report": r["report"], "blocks": [], "notes": []}
    fn(r, lang, out)
    tz = r.get("timezone", "")
    out.setdefault("chips", _chips(r, lang) if r.get("period") else [])
    out["limitations"] = _limitations(r, lang)
    out["how"] = _how(r, lang, rule) if r["report"] not in ("notification_summary", "monitoring_coverage",
                                                            "incident_details") else [t(HOW, "contract", lang, v=r.get("contract", "1.0"))]
    out["as_of"] = W[lang]["as_of"].format(t=_dt(r["as_of"], tz).strftime("%H:%M:%S"), tz=tz) if tz else ""
    out["partial"] = bool((r.get("period") or {}).get("partial"))
    ev = r.get("evidence") or {}
    out["evidence"] = {"incident_ids": ev.get("incident_ids", []), "more": ev.get("more", 0), "link": ev.get("link")}
    out["contract"] = r.get("contract")
    return out


def _metrics(items):
    return {"type": "metrics", "items": [{"label": a, "value": b} for a, b in items]}


def _summary(r, lang, out):
    w, res = W[lang], r["result"]
    n, d = res["incidents"], fmt_dur(res["supported_s"], lang)
    cov = res.get("coverage") or {}
    if n == 0 and cov.get("monitored_share", 0) == 0:
        out["headline"] = {"en": "No incidents were recorded, but there is no record of detection running in this period, so this is not proof of zero use.",
                           "ru": "Инцидентов не зафиксировано, но нет данных о том, что обнаружение работало в этот период, поэтому это не доказывает отсутствие использования.",
                           "uz": "Hodisalar qayd etilmagan, biroq bu davrda aniqlash ishlagani haqida ma'lumot yo'q, shuning uchun bu foydalanish bo'lmaganini isbotlamaydi."}[lang]
    elif n == 0 and res["supported_s"] == 0:
        out["headline"] = {"en": "No qualifying phone-use incidents were recorded.",
                           "ru": "Подходящих инцидентов использования телефона не зафиксировано.",
                           "uz": "Talablarga mos telefon foydalanish hodisalari qayd etilmagan."}[lang]
    elif r.get("_focus") == "incidents":
        out["headline"] = {"en": f"{n_inc(n, 'en')[0].upper()}{n_inc(n, 'en')[1:]} recorded ({d} of supported phone use).",
                           "ru": f"Число инцидентов: {n} (подтверждённое использование — {d}).",
                           "uz": f"{n} ta hodisa qayd etildi (tasdiqlangan foydalanish — {d})."}[lang]
    else:
        out["headline"] = {"en": f"{d} of supported phone use recorded in {n_inc(n, 'en')}.",
                           "ru": f"Зафиксировано {d} подтверждённого использования телефона в {n_inc(n, 'ru', 'prep')}.",
                           "uz": f"{n} ta hodisada {d} tasdiqlangan telefon foydalanishi qayd etildi."}[lang]
    items = [(w["supported"], d), (w["incidents"], str(n)), (w["anyone"], fmt_dur(res.get("anyone_using_s"), lang))]
    if cov:
        items.append((w["monitored"], pct(cov.get("monitored_share", 0), lang)))
    if res.get("unassigned") is not None:
        # "everyone except X": the headline is time assigned to OTHER people; unassigned time is separate
        un = res["unassigned"]
        ex = ", ".join(res.get("excluded") or [])
        out["headline"] = {
            "en": f"Excluding {ex}: {d} of supported phone use assigned to other people ({n_inc(n, 'en')}). "
                  f"Another {fmt_dur(un['supported_s'], lang)} is unassigned and may include {ex}.",
            "ru": f"Без учёта {ex}: {d} подтверждённого использования, назначенного другим сотрудникам "
                  f"({n_inc(n, 'ru')}). Ещё {fmt_dur(un['supported_s'], lang)} не назначено и может включать {ex}.",
            "uz": f"{ex}siz: boshqa xodimlarga biriktirilgan {d} tasdiqlangan foydalanish ({n} ta hodisa). "
                  f"Yana {fmt_dur(un['supported_s'], lang)} biriktirilmagan va unda {ex} ham bo'lishi mumkin."}[lang]
        items.append((w["unassigned"], fmt_dur(un["supported_s"], lang)))
    out["blocks"].append(_metrics(items))
    per = res.get("per_camera") or {}
    if len(per) > 1:
        out["blocks"].append({"type": "table", "columns": [w["camera"], w["supported"], w["incidents"]],
                              "rows": [[c, fmt_dur(v["supported_s"], lang), str(v["incidents"])] for c, v in per.items()],
                              "row_links": [None] * len(per)})


def _compare(r, lang, out):
    w, res = W[lang], r["result"]
    tz = r["timezone"]
    la, lb = period_label(r["period"], lang, tz), period_label(r["compare_period"], lang, tz)
    a, b = res["a"], res["b"]
    out["headline"] = {"en": f"{la}: {fmt_dur(a['supported_s'], lang)} in {n_inc(a['incidents'], 'en')}. "
                             f"{lb}: {fmt_dur(b['supported_s'], lang)} in {n_inc(b['incidents'], 'en')}.",
                       "ru": f"{la}: {fmt_dur(a['supported_s'], lang)} в {n_inc(a['incidents'], 'ru', 'prep')}. "
                             f"{lb}: {fmt_dur(b['supported_s'], lang)} в {n_inc(b['incidents'], 'ru', 'prep')}.",
                       "uz": f"{la}: {a['incidents']} ta hodisada {fmt_dur(a['supported_s'], lang)}. "
                             f"{lb}: {b['incidents']} ta hodisada {fmt_dur(b['supported_s'], lang)}."}[lang]
    di = res["delta_incidents"]
    delta = {"en": "Difference", "ru": "Разница", "uz": "Farq"}[lang]
    out["blocks"].append(_metrics([(delta + " · " + w["supported"].lower(), fmt_signed_dur(res["delta_supported_s"], lang)),
                                   (delta + " · " + w["incidents"].lower(), f"{'+' if di > 0 else ''}{di}")]))
    out["blocks"].append({"type": "bars", "items": [
        {"label": la, "value": a["supported_s"], "display": fmt_dur(a["supported_s"], lang)},
        {"label": lb, "value": b["supported_s"], "display": fmt_dur(b["supported_s"], lang)}]})
    if r.get("same_elapsed"):
        out["notes"].append(w["same_elapsed"].format(b=lb.split(" (")[0], t=fmt_hm(r["as_of"], tz)))


def _incident_table(r, lang, rows):
    w, tz = W[lang], r.get("timezone", "")
    return {"type": "table", "columns": [w["incident"], w["camera"], w["started"], w["supported"], w["status"], w["review"]],
            "rows": [[f"#{x['key']}", x["camera"], fmt_dt(x["started_at"], tz, lang), fmt_dur(x["supported_s"], lang),
                      _status(x, lang), _review(x.get("review"), lang)] for x in rows],
            "row_links": [x["key"] for x in rows]}


def _ranking(r, lang, out):
    w, rows = W[lang], r.get("rows", [])
    g = r["ranking"]["group_by"]
    by_count = r["ranking"]["metric"] == "incident_count"
    if g == "camera":
        if not rows or (rows[0]["incidents"] if by_count else rows[0]["supported_s"]) == 0:
            out["headline"] = {"en": "No camera recorded qualifying phone use in this period.",
                               "ru": "Ни одна камера не зафиксировала подходящего использования телефона за этот период.",
                               "uz": "Bu davrda hech bir kamera talablarga mos telefon foydalanishini qayd etmadi."}[lang]
        else:
            top = rows[0]
            tied = [x["label"] for x in rows if (x["incidents"], x["supported_s"]) == (top["incidents"], top["supported_s"])
                    or (x["supported_s"] == top["supported_s"] and not by_count)
                    or (x["incidents"] == top["incidents"] and by_count)]
            val = str(top["incidents"]) if by_count else fmt_dur(top["supported_s"], lang)
            if len(tied) > 1:
                names = ", ".join(tied)
                out["headline"] = {"en": f"Cameras {names} are tied: {val} each.",
                                   "ru": f"У камер {names} одинаковый результат: {val}.",
                                   "uz": f"{names} kameralarida natija bir xil: {val}."}[lang]
            elif by_count:
                out["headline"] = {"en": f"The camera with the most incidents was {top['label']} ({val} incidents).",
                                   "ru": f"В офисе больше всего инцидентов зафиксировано на камере {top['label']} ({val}).",
                                   "uz": f"Ofisda eng ko'p hodisa qayd etilgan kamera — {top['label']} ({val} ta hodisa)."}[lang]
            else:
                out["headline"] = {"en": f"{top['label']} recorded the most supported phone use: {val}.",
                                   "ru": f"Больше всего телефон использовался на камере {top['label']} ({val}).",
                                   "uz": f"Eng ko'p telefon ishlatilgan kamera — {top['label']} ({val})."}[lang]
        out["blocks"].append({"type": "bars", "items": [
            {"label": x["label"], "value": x["incidents"] if by_count else x["supported_s"],
             "display": str(x["incidents"]) if by_count else fmt_dur(x["supported_s"], lang)} for x in rows]})
        out["blocks"].append({"type": "table", "columns": [w["camera"], w["supported"], w["incidents"]],
                              "rows": [[x["label"], fmt_dur(x["supported_s"], lang), str(x["incidents"])] for x in rows],
                              "row_links": [None] * len(rows)})
        return
    # employee
    if r.get("insufficient_identity"):
        out["headline"] = t(MSG, "no_identity", lang)
        return
    top = rows[0]
    val = str(top["incidents"]) if by_count else fmt_dur(top["supported_s"], lang)
    tied = [x["label"] for x in rows if (x["incidents"] if by_count else x["supported_s"]) ==
            (top["incidents"] if by_count else top["supported_s"])]
    if len(tied) > 1:
        out["headline"] = {"en": f"Tied for the most assigned supported phone use ({val}): " + ", ".join(tied) + ".",
                           "ru": f"Одинаково больше всего назначенного подтверждённого использования ({val}): " + ", ".join(tied) + ".",
                           "uz": f"Eng ko'p biriktirilgan tasdiqlangan foydalanish bir xil ({val}): " + ", ".join(tied) + "."}[lang]
    else:
        out["headline"] = {"en": f"Most assigned supported phone use: {top['label']}, {val}.",
                           "ru": f"Больше всего назначенного подтверждённого использования: {top['label']}, {val}.",
                           "uz": f"Eng ko'p biriktirilgan tasdiqlangan foydalanish: {top['label']}, {val}."}[lang]
    un = r.get("unassigned", {})
    out["blocks"].append({"type": "table", "columns": [w["person"], w["supported"], w["incidents"]],
                          "rows": [[x["label"], fmt_dur(x["supported_s"], lang), str(x["incidents"])] for x in rows]
                          + [[w["unassigned"], fmt_dur(un.get("supported_s", 0), lang), str(un.get("incidents", 0))]],
                          "row_links": [None] * (len(rows) + 1)})
    dd = [x for x in rows if x.get("deduplicated_s")]
    if dd:
        out["notes"].append({"en": "Overlapping evidence of the same person on different cameras is counted once.",
                             "ru": "Одновременные данные одного и того же человека с разных камер учтены один раз.",
                             "uz": "Bir kishining turli kameralardagi bir vaqtdagi dalillari bir marta hisoblangan."}[lang])


def _incidents(r, lang, out):
    rows, n = r.get("rows", []), r.get("total_rows", 0)
    rv = (r.get("filters") or {}).get("review")
    if not rows:
        out["headline"] = {"en": "No incidents match.", "ru": "Подходящих инцидентов нет.", "uz": "Mos hodisalar yo'q."}[lang]
        return
    tz = r.get("timezone", "")
    top = rows[0]
    t_str = fmt_hm(top["started_at"], tz)
    dur = fmt_dur(top["supported_s"], lang)
    cam = top["camera"]
    k = top["key"]
    
    if rv == "false_alarm":
        out["headline"] = {"en": f"{n_inc(n, 'en')[0].upper()}{n_inc(n, 'en')[1:]} marked as false alarm{'s' if n != 1 else ''}.",
                           "ru": f"Отмечено как ложная тревога: {n_inc(n, 'ru')}.",
                           "uz": f"Yolg'on signal deb belgilangan: {n} ta hodisa."}[lang]
    elif r.get("order") == "earliest":
        if len(rows) == 1:
            out["headline"] = {
                "en": f"Today in the office (camera {cam}), the first phone use started at {t_str} and lasted {dur} (incident #{k}).",
                "ru": f"Сегодня в офисе (камера {cam}) первое использование телефона началось в {t_str} и длилось {dur} (инцидент №{k}).",
                "uz": f"Bugun ofisda ({cam} kamerasida) birinchi telefon ishlatilishi soat {t_str} da boshlandi va {dur} davom etdi (#{k}-hodisa)."
            }[lang]
        else:
            out["headline"] = {
                "en": f"Today in the office, the first phone use started at {t_str} on {cam} (#{k}) and lasted {dur}. Earliest incidents are shown below:",
                "ru": f"Сегодня в офисе первое использование телефона началось в {t_str} на камере {cam} (№{k}) и длилось {dur}. Ниже список первых инцидентов:",
                "uz": f"Bugun ofisda birinchi telefon ishlatilishi soat {t_str} da ({cam} kamerasida) boshlandi va {dur} davom etdi (#{k}-hodisa). Dastlabki hodisalar quyidagi jadvalda:"
            }[lang]
    elif r.get("order") == "latest":
        if len(rows) == 1:
            out["headline"] = {
                "en": f"In the office (camera {cam}), the last phone use was recorded at {t_str} and lasted {dur} (incident #{k}).",
                "ru": f"В офисе (камера {cam}) последнее использование телефона зафиксировано в {t_str} и длилось {dur} (инцидент №{k}).",
                "uz": f"Ofisda ({cam} kamerasida) oxirgi telefon ishlatilishi soat {t_str} da qayd etildi va {dur} davom etdi (#{k}-hodisa)."
            }[lang]
        else:
            out["headline"] = {
                "en": f"In the office, the last phone use was recorded at {t_str} on {cam} (#{k}) and lasted {dur}. The most recent incidents are shown below:",
                "ru": f"В офисе последнее использование телефона зафиксировано в {t_str} на камере {cam} (№{k}) и длилось {dur}. Ниже последние инциденты:",
                "uz": f"Ofisda oxirgi telefon ishlatilishi soat {t_str} da ({cam} kamerasida, #{k}) qayd etildi va {dur} davom etdi. Quyida so'nggi hodisalar:"
            }[lang]
    else:  # longest
        out["headline"] = {
            "en": f"Longest incident: #{k} on {cam}, {dur}.",
            "ru": f"Самый длинный инцидент: №{k} на камере {cam}, {dur}.",
            "uz": f"Eng uzun hodisa: #{k}, {cam} kamerasida, {dur}."
        }[lang]
    out["blocks"].append(_incident_table(r, lang, rows))
    if n > len(rows):
        out["notes"].append(W[lang]["shown"].format(k=len(rows), n=n))

def _trend(r, lang, out):
    w, res = W[lang], r["result"]
    ser = res["series"]
    multi = len({str(x["bucket"])[:10] for x in ser}) > 1
    if res["bucket"] == "hour_of_day":
        lab = lambda b: f"{int(b):02d}:00"                                      # noqa: E731
    elif res["bucket"] == "hour":
        lab = (lambda b: f"{fmt_date(b[:10], r['timezone'], lang)} {b[11:]}") if multi else (lambda b: b[11:])  # noqa: E731
    else:
        lab = lambda b: fmt_date(b, r["timezone"], lang)                         # noqa: E731
    peak = max(ser, key=lambda x: (x["supported_s"], -ser.index(x))) if ser else None
    if not peak or peak["supported_s"] == 0:
        out["headline"] = {"en": "No supported phone use recorded in this period.",
                           "ru": "За этот период подтверждённого использования телефона не зафиксировано.",
                           "uz": "Bu davrda tasdiqlangan telefon foydalanishi qayd etilmagan."}[lang]
    else:
        out["headline"] = {"en": f"Peak: {lab(peak['bucket'])} with {fmt_dur(peak['supported_s'], lang)} of supported use.",
                           "ru": f"Пик: {lab(peak['bucket'])}, подтверждённое использование — {fmt_dur(peak['supported_s'], lang)}.",
                           "uz": f"Eng yuqori nuqta: {lab(peak['bucket'])}, tasdiqlangan foydalanish — {fmt_dur(peak['supported_s'], lang)}."}[lang]
    out["blocks"].append({"type": "bars", "items": [{"label": lab(x["bucket"]), "value": x["supported_s"],
                                                     "display": fmt_dur(x["supported_s"], lang)} for x in ser]})


def _notifications(r, lang, out):
    w, res = W[lang], r["result"]
    by, n = res["by_state"], res["alerts"]
    bad = by.get("failed", 0) + by.get("partial", 0)
    if n == 0:
        out["headline"] = {"en": "No alerts were sent in this period.", "ru": "За этот период оповещения не отправлялись.",
                           "uz": "Bu davrda ogohlantirishlar yuborilmagan."}[lang]
    elif bad:
        out["headline"] = {"en": f"{bad} alert{'s were' if bad != 1 else ' was'} not delivered to every recipient.",
                           "ru": f"Не всем получателям доставлены оповещения: {bad}.",
                           "uz": f"Barcha qabul qiluvchilarga yetkazilmagan ogohlantirishlar: {bad} ta."}[lang]
    else:
        out["headline"] = {"en": f"Every alert that was sent was delivered ({n}).",
                           "ru": f"Все отправленные оповещения доставлены ({n}).",
                           "uz": f"Yuborilgan barcha ogohlantirishlar yetkazildi ({n} ta)."}[lang]
    out["blocks"].append(_metrics([(w[k], str(by.get(k, 0))) for k in ("delivered", "partial", "failed", "pending", "suppressed")]))
    if res.get("failed_ids"):
        out["blocks"].append({"type": "incidents", "label": {"en": "Not fully delivered", "ru": "Доставлены не полностью",
                                                             "uz": "To'liq yetkazilmagan"}[lang], "ids": res["failed_ids"]})
    if res.get("suppressed_ids"):
        out["blocks"].append({"type": "incidents", "label": w["suppressed"], "ids": res["suppressed_ids"]})


def _coverage(r, lang, out):
    w, res = W[lang], r["result"]
    per = res["per_camera"]
    mon = {c: v for c, v in per.items() if v["phone_monitoring"]}
    if not mon:
        out["headline"] = {"en": "No camera in this selection monitors phone use.",
                           "ru": "Ни одна из выбранных камер не отслеживает использование телефона.",
                           "uz": "Tanlangan kameralarning hech biri telefon foydalanishini kuzatmaydi."}[lang]
    else:
        worst = min(mon.values(), key=lambda v: v["monitored_share"])["monitored_share"]
        if worst >= 0.99:
            out["headline"] = {"en": f"Yes. Detection was running for at least {pct(worst, lang)} of the period on every monitored camera.",
                               "ru": f"Да. Обнаружение работало не менее {pct(worst, lang)} периода на каждой камере с мониторингом.",
                               "uz": f"Ha. Aniqlash har bir kuzatiladigan kamerada davrning kamida {pct(worst, lang)} qismida ishladi."}[lang]
        else:
            parts = ", ".join(f"{c} {pct(v['monitored_share'], lang)}" for c, v in mon.items())
            out["headline"] = {"en": f"No, not throughout. Share of the period with detection running: {parts}.",
                               "ru": f"Нет, не всё время. Доля периода, когда обнаружение работало: {parts}.",
                               "uz": f"Yo'q, butun davr davomida emas. Aniqlash ishlagan vaqt ulushi: {parts}."}[lang]
    out["blocks"].append({"type": "table", "columns": [w["camera"], w["monitored"], w["video_down"], w["no_data"]],
                          "rows": [[c, fmt_dur(v["monitored_s"], lang) if v["phone_monitoring"] else "—",
                                    fmt_dur(v["video_down_s"], lang), fmt_dur(v["unknown_s"], lang)] for c, v in per.items()],
                          "row_links": [None] * len(per)})
    if res.get("restarts"):
        out["notes"].append({"en": f"The detection service started {res['restarts']} time(s) in this period.",
                             "ru": f"Служба обнаружения запускалась в этот период: {res['restarts']} раз(а).",
                             "uz": f"Bu davrda aniqlash xizmati {res['restarts']} marta ishga tushgan."}[lang])


def _details(r, lang, out):
    w = W[lang]
    if r.get("not_found"):
        out["headline"] = t(MSG, "not_found", lang, id=r["incident_id"])
        return
    e, tz = r["incident"], r["timezone"]
    d = fmt_dur(e["supported_s"], lang)
    out["headline"] = {"en": f"Incident #{e['id']} on {e['camera']}: {d} of supported phone use.",
                       "ru": f"Инцидент №{e['id']} ({e['camera']}): подтверждённое использование — {d}.",
                       "uz": f"{e['id']}-hodisa ({e['camera']}): tasdiqlangan foydalanish — {d}."}[lang]
    deliv = ", ".join(f"{w.get(k if k != 'sent' else 'delivered', k)}: {n}" for k, n in e["delivery"].items()) or "—"
    items = [(w["started"], fmt_dt(e["started_at"], tz, lang)),
             (w["ended"], fmt_dt(e["ended_at"], tz, lang) if e["ended_at"] else w["st_live" if e["status"] == "live" else "st_interrupted"]),
             (w["span"], fmt_dur(e["span_s"], lang)), (w["status"], _status(e, lang)),
             (w["review"], _review(e["review"], lang)), (w["notification"], deliv)]
    if "employee" in e:
        items.append((w["assigned"], e["employee"] or w["unassigned"]))
    out["blocks"].append(_metrics(items))
    out["chips"] = [W[lang]["tz"].format(tz=tz), w["cams"].format(c=e["camera"])]


def _sleep_summary(r, lang, out):
    w, res = W[lang], r["result"]
    n, d = res["incidents"], fmt_dur(res["supported_s"], lang)
    if n == 0:
        out["headline"] = {"en": "No sleeping posture events were recorded in this period.",
                           "ru": "Поз сна или неподвижности за этот период не зафиксировано.",
                           "uz": "Bu davrda uyqu yoki harakatsizlik holatlari qayd etilmadi."}[lang]
    else:
        out["headline"] = {"en": f"Recorded sleeping/posture events: {n} (total duration {d}).",
                           "ru": f"Зафиксировано поз сна/неподвижности: {n} (общее время {d}).",
                           "uz": f"Qayd etilgan uyqu/postura holatlari: {n} ta (jami {d})."}[lang]
    lbl_ev = {"en": "Sleep events", "ru": "События сна", "uz": "Uyqu holatlari"}[lang]
    lbl_dur = {"en": "Total duration", "ru": "Общая длительность", "uz": "Jami davomiylik"}[lang]
    out["blocks"].append(_metrics([(lbl_ev, str(n)), (lbl_dur, d)]))
    if res.get("by_camera"):
        rows = [[cam, str(cnt)] for cam, cnt in sorted(res["by_camera"].items(), key=lambda x: -x[1])]
        col_cam = "Kamera" if lang == "uz" else ("Камера" if lang == "ru" else "Camera")
        col_cnt = "Hodisalar" if lang == "uz" else ("События" if lang == "ru" else "Events")
        out["blocks"].append({"type": "table", "columns": [col_cam, col_cnt], "rows": rows, "row_links": [None] * len(rows)})


def _zone_summary(r, lang, out):
    w, res = W[lang], r["result"]
    v, d = res["visits"], fmt_dur(res["dwell_s"], lang)
    if v == 0:
        out["headline"] = {"en": "No zone presence recorded in this period.",
                           "ru": "Присутствия в зонах за этот период не зафиксировано.",
                           "uz": "Bu davrda zonalarda bo'lish holatlari qayd etilmadi."}[lang]
    else:
        out["headline"] = {"en": f"Total time in zones: {d} ({v} visits).",
                           "ru": f"Общее время в зонах: {d} ({v} посещений).",
                           "uz": f"Zonalarda umumiy bo'lish vaqti: {d} ({v} ta kirish)."}[lang]
    lbl_vis = {"en": "Zone visits", "ru": "Посещений зон", "uz": "Zonaga kirishlar"}[lang]
    lbl_dwell = {"en": "Total presence", "ru": "Время присутствия", "uz": "Bo'lish vaqti"}[lang]
    out["blocks"].append(_metrics([(lbl_vis, str(v)), (lbl_dwell, d)]))
    if res.get("by_zone"):
        rows = [[z, fmt_dur(sec, lang)] for z, sec in sorted(res["by_zone"].items(), key=lambda x: -x[1])]
        col_zone = "Zona / Ish o'rni" if lang == "uz" else ("Зона / Рабочее место" if lang == "ru" else "Zone / Workstation")
        out["blocks"].append({"type": "table", "columns": [col_zone, lbl_dwell], "rows": rows, "row_links": [None] * len(rows)})


def _shift_summary(r, lang, out):
    res = r["result"]
    sh_name = res.get("shift_name", "Shift")
    p_inc, p_dur = res["phone_incidents"], fmt_dur(res["phone_duration_s"], lang)
    s_inc, s_dur = res["sleep_incidents"], fmt_dur(res["sleep_duration_s"], lang)
    z_vis, z_dur = res["zone_visits"], fmt_dur(res["zone_dwell_s"], lang)
    out["headline"] = {"en": f"{sh_name} summary: {p_inc} phone uses ({p_dur}), {s_inc} sleep events ({s_dur}).",
                       "ru": f"Итоги ({sh_name}): {p_inc} исп. телефона ({p_dur}), {s_inc} поз сна ({s_dur}).",
                       "uz": f"{sh_name} xulosasi: {p_inc} ta telefon hodisasi ({p_dur}), {s_inc} ta uyqu holati ({s_dur})."}[lang]
    lbl_phone = "Telefon (hodisa/vaqt)" if lang == "uz" else ("Телефон" if lang == "ru" else "Phone")
    lbl_sleep = "Uyqu holatlari" if lang == "uz" else ("Сон / позы" if lang == "ru" else "Sleep events")
    lbl_zone = "Zonalarda bo'lish" if lang == "uz" else ("Присутствие в зонах" if lang == "ru" else "Zone presence")
    out["blocks"].append(_metrics([
        (lbl_phone, f"{p_inc} ({p_dur})"),
        (lbl_sleep, f"{s_inc} ({s_dur})"),
        (lbl_zone, f"{z_dur} ({z_vis} ta)")
    ]))


CAPABILITIES = {
    "base": {
        "en": "I can summarize recorded phone use for a period, compare periods, rank cameras, find the longest or "
              "latest incidents, and check alert delivery and whether detection was running. Totals are the time the "
              "system confirmed from camera views, not an exact measure of real phone use.",
        "ru": "Я могу подвести итог зафиксированного использования телефона за период, сравнить периоды, сравнить "
              "камеры, найти самые длинные или последние инциденты, проверить доставку уведомлений и работу "
              "обнаружения. Итоги - это время, подтверждённое системой по камерам, а не точная мера реального использования.",
        "uz": "Men davr bo'yicha qayd etilgan telefon foydalanishini jamlay olaman, davrlarni solishtira olaman, "
              "kameralarni taqqoslay olaman, eng uzun yoki so'nggi hodisalarni topa olaman, bildirishnomalar yetkazilishi "
              "va aniqlash ishlaganini tekshira olaman. Jami - tizim kameralar orqali tasdiqlagan vaqt, haqiqiy "
              "foydalanishning aniq o'lchovi emas."},
    "people": {
        "en": " Where a reviewer has assigned incidents to people, I can also show person-level reports.",
        "ru": " Если проверяющий закрепил инциденты за сотрудниками, я также могу показать отчёты по сотрудникам.",
        "uz": " Tekshiruvchi hodisalarni xodimlarga biriktirgan bo'lsa, xodimlar bo'yicha hisobotlarni ham ko'rsata olaman."},
    "try": {"en": "You could ask:", "ru": "Можно спросить:", "uz": "So'rashingiz mumkin:"},
}


def capabilities_answer(lang: str, employee_reports: bool) -> dict:
    """Server-owned, role-aware help: features the user can actually use + 4 validated suggested reports.
    No report runs, no names, no cameras."""
    lang = lang if lang in LANGS else "en"
    text = CAPABILITIES["base"][lang] + (CAPABILITIES["people"][lang] if employee_reports else "")
    keys = ["usage_today", "camera_most", "longest_today", "people_today" if employee_reports else "coverage_today"]
    return simple("capabilities", text, suggestions=[{"key": k, "text": SUGGESTIONS[k][lang]} for k in keys],
                  suggestions_label=CAPABILITIES["try"][lang])


WHO_ARE_YOU = {
    "en": "Hello! I am Numenor Vision AI Assistant. I help you track and analyze office phone-usage incidents, camera rankings, period comparisons, and monitoring status.",
    "ru": "Здравствуйте! Я ассистент Numenor Vision AI. Я помогаю анализировать зафиксированные данные использования телефонов: отчёты по камерам, сравнения периодов, длительность инцидентов и работу системы.",
    "uz": "Assalomu alaykum! Men Numenor Vision AI yordamchisiman. Telefon foydalanish monitoringi bo'yicha hisobotlar, kameralar bo'yicha tahlil, eng uzun hodisalar va tizim holati haqida ma'lumot beraman.",
}


def who_are_you_answer(lang: str) -> dict:
    """Friendly greeting and system introduction without boilerplate disclaimers."""
    lang = lang if lang in LANGS else "en"
    text = WHO_ARE_YOU[lang]
    keys = ["usage_today", "camera_most", "longest_today", "coverage_today"]
    return simple("capabilities", text, suggestions=[{"key": k, "text": SUGGESTIONS[k][lang]} for k in keys],
                  suggestions_label=CAPABILITIES["try"][lang])


def simple(kind: str, text: str, **extra) -> dict:
    return {"kind": kind, "headline": text, "blocks": [], "notes": [], "chips": [], "how": [], "limitations": [],
            "evidence": {"incident_ids": [], "more": 0, "link": None}, **extra}
