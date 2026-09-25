// Interface language: English (source), Russian, Uzbek (Latin).
// Every screen renders English; this module translates rendered text, tooltips and accessible labels
// in place (including later updates, via a MutationObserver). Strings with numbers use patterns.
// The choice is a per-browser preference (localStorage "nm.lang"); nothing sensitive is stored.
export const LANGS = [['en', 'English'], ['ru', 'Русский'], ['uz', "O'zbekcha"]];

const D = {
  // [english, russian, uzbek]
  'Live': ['Онлайн', 'Jonli'], 'Incidents': ['Инциденты', 'Hodisalar'], 'System': ['Система', 'Tizim'], 'Settings': ['Настройки', 'Sozlamalar'],
  'Collapse': ['Свернуть', "Yig'ish"], 'Collapse sidebar': ['Свернуть панель', "Panelni yig'ish"], 'Expand sidebar': ['Развернуть панель', 'Panelni yoyish'],
  'Open navigation': ['Открыть меню', 'Menyuni ochish'], 'Primary': ['Основное меню', 'Asosiy menyu'], 'Skip to content': ['К содержимому', "Mazmunga o'tish"],
  'Monitoring console': ['Консоль мониторинга', 'Monitoring konsoli'], 'MONITORING CONSOLE': ['КОНСОЛЬ МОНИТОРИНГА', 'MONITORING KONSOLI'],
  'Local time': ['Местное время', 'Mahalliy vaqt'], 'System status': ['Состояние системы', 'Tizim holati'],
  'Sign out': ['Выйти', 'Chiqish'], 'Advanced tools': ['Расширенные инструменты', "Qo'shimcha vositalar"],
  'Administrator': ['Администратор', 'Administrator'], 'Super administrator': ['Суперадминистратор', 'Superadministrator'], 'Viewer': ['Наблюдатель', 'Kuzatuvchi'],
  'Language': ['Язык', 'Til'],
  // login
  'Sign in': ['Вход', 'Kirish'], 'Sign in · Numenor': ['Вход · Numenor', 'Kirish · Numenor'],
  'Use the account your administrator created for you.': ['Используйте учётную запись, созданную администратором.', 'Administrator yaratgan hisobdan foydalaning.'],
  'Username': ['Имя пользователя', 'Foydalanuvchi nomi'], 'Password': ['Пароль', 'Parol'],
  'Show password': ['Показать пароль', "Parolni ko'rsatish"], 'Hide password': ['Скрыть пароль', 'Parolni yashirish'],
  'Signing in…': ['Вход…', 'Kirilmoqda…'], 'Sign-in failed.': ['Не удалось войти.', 'Kirish amalga oshmadi.'],
  'Enter your username and password.': ['Введите имя пользователя и пароль.', 'Foydalanuvchi nomi va parolni kiriting.'],
  'Incorrect username or password.': ['Неверное имя пользователя или пароль.', "Foydalanuvchi nomi yoki parol noto'g'ri."],
  'Too many attempts. Try again later.': ['Слишком много попыток. Попробуйте позже.', "Urinishlar juda ko'p. Keyinroq urinib ko'ring."],
  'Cannot reach the server. Check the connection and try again.': ['Нет связи с сервером. Проверьте подключение и повторите.', "Serverga ulanib bo'lmadi. Ulanishni tekshirib, qayta urinib ko'ring."],
  'Access is limited to authorised staff and activity is logged. Forgotten your password? An administrator can reset it.':
    ['Доступ только для уполномоченных сотрудников, действия записываются. Забыли пароль? Администратор может его сбросить.',
     'Kirish faqat vakolatli xodimlar uchun, harakatlar qayd etiladi. Parolni unutdingizmi? Administrator uni tiklashi mumkin.'],
  'Live cameras, confirmed phone-use incidents and system health in one calm workspace.':
    ['Камеры онлайн, подтверждённые случаи использования телефона и состояние системы в одном спокойном рабочем пространстве.',
     'Jonli kameralar, tasdiqlangan telefon ishlatish hodisalari va tizim holati bitta qulay ish maydonida.'],
  'Camera monitoring': ['Мониторинг камер', 'Kamera monitoringi'], 'Verified': ['Проверено', 'Tasdiqlangan'],
  'Incidents, not guesses': ['Инциденты, а не догадки', 'Taxmin emas, hodisa'], 'Private': ['Приватно', 'Maxfiy'],
  'No recordings kept': ['Записи не хранятся', 'Yozuvlar saqlanmaydi'],
  'Set a new password': ['Задайте новый пароль', "Yangi parol o'rnating"], 'New password': ['Новый пароль', 'Yangi parol'],
  // live
  'Layout': ['Раскладка', 'Joylashuv'], 'Automatic': ['Автоматически', 'Avtomatik'], 'One per row': ['Одна в ряд', 'Qatorda bitta'],
  'Two per row': ['Две в ряд', 'Qatorda ikkita'], 'Three per row': ['Три в ряд', 'Qatorda uchta'], 'Overlays': ['Разметка', 'Belgilar'],
  'Activity': ['Активность', 'Faollik'], 'Cameras': ['Камеры', 'Kameralar'], 'Right now': ['Сейчас', 'Hozir'],
  'Recent incidents': ['Последние инциденты', "So'nggi hodisalar"], 'View all': ['Все', 'Barchasi'],
  'No one is being checked for phone use.': ['Никто не проверяется на использование телефона.', 'Hech kim telefon ishlatish bo‘yicha tekshirilmayapti.'],
  'No incidents yet.': ['Инцидентов пока нет.', "Hozircha hodisalar yo'q."], 'No incidents yet': ['Инцидентов пока нет', "Hozircha hodisalar yo'q"],
  'No cameras configured': ['Камеры не настроены', 'Kameralar sozlanmagan'],
  'Add cameras in the server configuration.': ['Добавьте камеры в конфигурации сервера.', "Kameralarni server sozlamalariga qo'shing."],
  'View only': ['Только просмотр', "Faqat ko'rish"], 'This camera is shown but never raises incidents': ['Камера показывается, но не создаёт инцидентов', "Kamera ko'rsatiladi, lekin hodisa yaratmaydi"],
  'People': ['Люди', 'Odamlar'], 'Phone use': ['Использование телефона', 'Telefon ishlatish'],
  'Video live': ['Видео в эфире', 'Video jonli'], 'Connecting': ['Подключение', 'Ulanmoqda'], 'Reconnecting': ['Переподключение', 'Qayta ulanmoqda'],
  'Video offline': ['Видео недоступно', "Video yo'q"], 'Paused': ['Пауза', "To'xtatilgan"], 'Standby': ['Ожидание', 'Kutish'],
  'Analysis active': ['Анализ работает', 'Tahlil ishlayapti'], 'Analysis stopped': ['Анализ остановлен', "Tahlil to'xtagan"],
  'Analysis starting': ['Анализ запускается', 'Tahlil boshlanmoqda'], 'Detection only': ['Только обнаружение', 'Faqat aniqlash'],
  'Verification unavailable': ['Проверка недоступна', 'Tekshiruv mavjud emas'], 'Analysis data stale': ['Данные анализа устарели', "Tahlil ma'lumotlari eskirgan"],
  'Connecting to video…': ['Подключение к видео…', 'Videoga ulanmoqda…'], 'Starting video…': ['Запуск видео…', 'Video ishga tushmoqda…'],
  'Video unavailable': ['Видео недоступно', 'Video mavjud emas'], 'Retry now': ['Повторить', 'Qayta urinish'],
  'Video starts when this page is visible.': ['Видео запустится, когда страница станет видимой.', "Sahifa ko'ringanda video boshlanadi."],
  'Video paused while this page is in the background.': ['Видео приостановлено, пока страница в фоне.', 'Sahifa orqa fonda ekan, video to‘xtatilgan.'],
  'Video paused while this camera is off screen.': ['Видео приостановлено, пока камера вне экрана.', 'Kamera ekranda ko‘rinmayotganda video to‘xtatilgan.'],
  'Video service unavailable': ['Видеосервис недоступен', 'Video xizmati mavjud emas'], 'Connection lost': ['Соединение потеряно', 'Ulanish uzildi'],
  'Connection interrupted': ['Соединение прервано', 'Ulanish uzilib qoldi'], 'No video received': ['Видео не поступает', 'Video kelmayapti'],
  'Playback stalled': ['Воспроизведение остановилось', "Ijro to'xtab qoldi"], 'Connection too slow': ['Соединение слишком медленное', 'Ulanish juda sekin'],
  'Sign in required': ['Требуется вход', 'Tizimga kirish talab qilinadi'], 'Video decode error': ['Ошибка декодирования видео', 'Videoni dekodlashda xatolik'],
  'Could not start video': ['Не удалось запустить видео', "Videoni ishga tushirib bo'lmadi"], 'No connection': ['Нет соединения', "Ulanish yo'q"],
  'retrying automatically': ['автоматический повтор', 'avtomatik qayta urinish'],
  'Focus (double-click video)': ['Во весь экран (двойной щелчок)', "To'liq ekran (ikki marta bosing)"], 'Esc to close': ['Esc — закрыть', 'Yopish — Esc'],
  'Close': ['Закрыть', 'Yopish'], 'Being checked': ['Проверяется', 'Tekshirilmoqda'],
  'Pilot coverage:': ['Пилотный охват:', 'Pilot qamrovi:'], 'screen use only': ['только работа с экраном', 'faqat ekrandan foydalanish'],
  '— phone calls are not detected. People are shown as temporary track numbers, not identities.':
    ['— телефонные звонки не распознаются. Люди показаны временными номерами трека, а не личностями.',
     "— telefon qo'ng'iroqlari aniqlanmaydi. Odamlar shaxs emas, vaqtinchalik trek raqamlari bilan ko'rsatiladi."],
  'Verification unavailable.': ['Проверка недоступна.', 'Tekshiruv mavjud emas.'],
  'People are still tracked, but phone use cannot be confirmed, so no incidents are raised or sent until it recovers.':
    ['Люди по-прежнему отслеживаются, но использование телефона не подтверждается, поэтому инциденты не создаются и не отправляются до восстановления.',
     "Odamlar kuzatilmoqda, lekin telefon ishlatish tasdiqlanmaydi, shuning uchun tiklanmaguncha hodisa yaratilmaydi va yuborilmaydi."],
  'Server unreachable.': ['Сервер недоступен.', 'Server bilan aloqa yo‘q.'], 'Server unreachable': ['Сервер недоступен', 'Server bilan aloqa yo‘q'],
  'Live status and incidents are not updating.': ['Статус и инциденты не обновляются.', 'Holat va hodisalar yangilanmayapti.'],
  // statuses / header
  'All systems normal': ['Все системы в норме', 'Barcha tizimlar joyida'], 'All systems normal.': ['Все системы в норме.', 'Barcha tizimlar joyida.'],
  'Checking status…': ['Проверка статуса…', 'Holat tekshirilmoqda…'], 'Checking…': ['Проверка…', 'Tekshirilmoqda…'],
  'No camera video': ['Нет видео с камер', "Kameralardan video yo'q"], 'Verification unavailable — alerts on hold': ['Проверка недоступна — оповещения приостановлены', "Tekshiruv yo'q — ogohlantirishlar to'xtatilgan"],
  'Verification off — detector-only decisions': ['Проверка выключена — решения только детектора', "Tekshiruv o'chirilgan — faqat detektor qarori"],
  'Notifications degraded': ['Уведомления работают с перебоями', 'Bildirishnomalarda uzilishlar'], 'Incident processing errors': ['Ошибки обработки инцидентов', 'Hodisalarni qayta ishlashda xatolar'],
  'Active': ['Активен', 'Faol'], 'Resolved': ['Завершён', 'Tugagan'], 'Ongoing': ['Продолжается', 'Davom etmoqda'],
  'Confirmed': ['Подтверждён', 'Tasdiqlangan'], 'False alarm': ['Ложная тревога', "Noto'g'ri signal"], 'Not reviewed': ['Не проверен', "Ko'rib chiqilmagan"],
  'Delivered': ['Доставлено', 'Yetkazildi'], 'Partly delivered': ['Доставлено частично', 'Qisman yetkazildi'], 'Sending': ['Отправляется', 'Yuborilmoqda'],
  'Failed': ['Ошибка', 'Xato'], 'Suppressed (limit)': ['Не отправлено (лимит)', 'Yuborilmadi (limit)'], 'Not sent': ['Не отправлялось', 'Yuborilmagan'],
  'Waiting to send': ['Ожидает отправки', 'Yuborishni kutmoqda'], 'Expired': ['Просрочено', "Muddati o'tgan"], 'Skipped': ['Пропущено', "O'tkazib yuborildi"],
  'Unverified': ['Не проверено', 'Tasdiqlanmagan'], 'Detector only, not verified': ['Только детектор, без проверки', 'Faqat detektor, tasdiqlanmagan'],
  'Detector only · not verified': ['Только детектор · без проверки', 'Faqat detektor · tasdiqlanmagan'],
  // incidents
  'Filter incidents': ['Фильтр инцидентов', 'Hodisalarni saralash'], 'Filters': ['Фильтры', 'Filtrlar'], 'From': ['С', 'Dan'], 'To': ['По', 'Gacha'],
  'Camera': ['Камера', 'Kamera'], 'All cameras': ['Все камеры', 'Barcha kameralar'], 'State': ['Состояние', 'Holat'], 'Any': ['Любое', 'Istalgan'],
  'Review': ['Проверка', "Ko'rib chiqish"], 'Notification': ['Уведомление', 'Bildirishnoma'], 'Clear': ['Сбросить', 'Tozalash'],
  'Snapshot': ['Снимок', 'Surat'], 'Started': ['Начало', 'Boshlangan'], 'Person': ['Человек', 'Shaxs'], 'Supported use': ['Подтверждённое время', 'Tasdiqlangan vaqt'],
  'Previous': ['Назад', 'Oldingi'], 'Next': ['Далее', 'Keyingi'], '0 incidents': ['0 инцидентов', '0 ta hodisa'],
  'No incidents match these filters': ['Нет инцидентов по этим фильтрам', "Bu filtrlarga mos hodisa yo'q"],
  'Try a wider date range or clear the filters.': ['Расширьте диапазон дат или сбросьте фильтры.', "Sana oralig'ini kengaytiring yoki filtrlarni tozalang."],
  'Verified phone-use incidents will appear here.': ['Здесь появятся подтверждённые случаи использования телефона.', 'Tasdiqlangan telefon ishlatish hodisalari shu yerda chiqadi.'],
  'Could not load incidents': ['Не удалось загрузить инциденты', "Hodisalarni yuklab bo'lmadi"], 'Try again': ['Повторить', 'Qayta urinish'],
  'Incident': ['Инцидент', 'Hodisa'], 'Incident not found': ['Инцидент не найден', 'Hodisa topilmadi'], 'Could not load incident': ['Не удалось загрузить инцидент', "Hodisani yuklab bo'lmadi"],
  'No snapshot stored': ['Снимок не сохранён', 'Surat saqlanmagan'], 'No snapshot was stored for this incident.': ['Для этого инцидента снимок не сохранён.', 'Bu hodisa uchun surat saqlanmagan.'],
  'Snapshot taken when phone use was confirmed': ['Снимок в момент подтверждения', 'Tasdiqlangan paytdagi surat'],
  'Track': ['Трек', 'Trek'], '· temporary tracking number, not an identity': ['· временный номер трека, не личность', '· vaqtinchalik trek raqami, shaxs emas'],
  'Use started': ['Начало использования', 'Foydalanish boshlandi'], 'Ended': ['Окончание', 'Tugadi'], 'Still active': ['Ещё активен', 'Hali faol'],
  'Time backed by consecutive positive checks': ['Время, подтверждённое последовательными проверками', "Ketma-ket ijobiy tekshiruvlar bilan tasdiqlangan vaqt"],
  'Elapsed': ['Прошло', "O'tgan vaqt"], 'First to last positive check, including pauses': ['От первой до последней положительной проверки, включая паузы', "Birinchi va oxirgi ijobiy tekshiruv orasi, pauzalar bilan"],
  'Reviewed by': ['Проверил', "Ko'rib chiqqan"], 'Reference': ['Номер', 'Raqam'], 'Recipient': ['Получатель', 'Qabul qiluvchi'], 'Alert': ['Оповещение', 'Ogohlantirish'],
  'Resolved message': ['Сообщение о завершении', 'Tugash xabari'], 'may have been delivered twice': ['возможно, доставлено дважды', 'ikki marta yetkazilgan bo‘lishi mumkin'],
  'This camera is view-only, so no notifications are sent.': ['Камера только для просмотра, уведомления не отправляются.', "Bu kamera faqat ko'rish uchun, bildirishnoma yuborilmaydi."],
  'Detector-only records are not sent as notifications.': ['Записи только детектора не отправляются.', 'Faqat detektor yozuvlari yuborilmaydi.'],
  'No notification records exist for this incident (sent before delivery tracking was introduced, or notifications were off).':
    ['Записей об уведомлениях нет (отправлено до учёта доставки или уведомления были выключены).',
     "Bildirishnoma yozuvlari yo'q (yetkazishni hisobga olishdan oldin yuborilgan yoki bildirishnomalar o'chirilgan)."],
  'Only a single snapshot is stored for each incident. Video recordings are not kept, and people are linked only through reviewed assignments.': ['Для каждого инцидента хранится только один снимок. Видеозаписи не сохраняются, а сотрудники связываются с инцидентами только через назначение после проверки.', "Har bir hodisa uchun faqat bitta surat saqlanadi. Video yozuvlar saqlanmaydi, xodimlar esa hodisalarga faqat tekshiruvdan keyingi biriktirish orqali bog'lanadi."],
  'Was this real phone use?': ['Это было реальное использование телефона?', 'Bu haqiqatan telefon ishlatishmi?'],
  'Correct': ['Верно', "To'g'ri"], 'Marked as correct.': ['Отмечено как верное.', "To'g'ri deb belgilandi."],
  'Marked as false alarm.': ['Отмечено как ложная тревога.', "Noto'g'ri signal deb belgilandi."], '(view only)': ['(только просмотр)', "(faqat ko'rish)"],
  // system
  'Video': ['Видео', 'Video'], 'Detection': ['Обнаружение', 'Aniqlash'], 'Verification': ['Проверка', 'Tekshiruv'], 'Incident processing': ['Обработка инцидентов', 'Hodisalarni qayta ishlash'],
  'Notifications': ['Уведомления', 'Bildirishnomalar'], 'All cameras live': ['Все камеры в эфире', 'Barcha kameralar jonli'], 'Running': ['Работает', 'Ishlayapti'],
  'Partial': ['Частично', 'Qisman'], 'Available': ['Доступна', 'Mavjud'], 'Unavailable': ['Недоступна', 'Mavjud emas'], 'Off': ['Выключено', "O'chiq"],
  'Errors': ['Ошибки', 'Xatolar'], 'Not configured': ['Не настроено', 'Sozlanmagan'], 'Degraded': ['С перебоями', 'Uzilishlar bilan'],
  'Some failed': ['Есть ошибки', 'Ba’zilari xato'], 'Delivering': ['Доставляются', 'Yetkazilmoqda'],
  'Frame age (median / p90)': ['Возраст кадра (медиана / p90)', 'Kadr yoshi (mediana / p90)'], 'Source restarts': ['Перезапуски источника', 'Manba qayta ishga tushishi'],
  'Processing per frame (median / p99)': ['Обработка кадра (медиана / p99)', 'Kadrni qayta ishlash (mediana / p99)'], 'People in view': ['Людей в кадре', "Kadrdagi odamlar"],
  'Phones detected now': ['Телефонов обнаружено сейчас', 'Hozir aniqlangan telefonlar'], 'Check round trip (median / p90)': ['Время проверки (медиана / p90)', 'Tekshiruv vaqti (mediana / p90)'],
  'Answer age when applied': ['Возраст ответа при применении', "Javob qo'llanilgandagi yoshi"], 'Checks sent / failed': ['Проверок отправлено / ошибок', 'Yuborilgan / xato tekshiruvlar'],
  'Waiting in queue': ['В очереди', 'Navbatda'], 'Stale crops dropped': ['Устаревших кадров отброшено', 'Tashlangan eskirgan kadrlar'],
  'Last successful answer': ['Последний успешный ответ', "So'nggi muvaffaqiyatli javob"], 'Last error': ['Последняя ошибка', "So'nggi xato"],
  'Being checked / active': ['Проверяются / активны', 'Tekshirilmoqda / faol'], 'Alerts since start': ['Оповещений с запуска', 'Ishga tushgandan beri ogohlantirishlar'],
  'Held (verification down)': ['Задержано (проверка недоступна)', "Ushlab turilgan (tekshiruv yo'q)"], 'Confirmation delay (median / p90)': ['Задержка подтверждения (медиана / p90)', 'Tasdiqlash kechikishi (mediana / p90)'],
  'Record + queue notification': ['Запись + постановка уведомления', 'Yozish + bildirishnomani navbatga qo‘yish'], 'Processing queue / errors': ['Очередь / ошибки', 'Navbat / xatolar'],
  'Recipients': ['Получатели', 'Qabul qiluvchilar'], 'Alerts delivered': ['Оповещений доставлено', 'Yetkazilgan ogohlantirishlar'], 'Waiting / failed': ['Ожидают / ошибки', 'Kutmoqda / xato'],
  'Suppressed by hourly limit': ['Не отправлено из-за часового лимита', 'Soatlik limit tufayli yuborilmagan'], 'Oldest waiting': ['Дольше всех ожидает', 'Eng uzoq kutayotgan'],
  'Delivery time (median / p90)': ['Время доставки (медиана / p90)', 'Yetkazish vaqti (mediana / p90)'], 'Possible duplicates': ['Возможные дубликаты', 'Ehtimoliy takrorlar'],
  'Raw diagnostics': ['Диагностика', 'Diagnostika'], 'for troubleshooting': ['для поиска неисправностей', 'nosozliklarni topish uchun'],
  'Reconnecting automatically.': ['Автоматическое переподключение.', 'Avtomatik qayta ulanmoqda.'],
  'Automatic restarts are being retried with increasing delay.': ['Автоматический перезапуск повторяется с растущей задержкой.', 'Avtomatik qayta ishga tushirish oshib boruvchi kechikish bilan takrorlanmoqda.'],
  'Detection only runs on cameras that deliver video.': ['Обнаружение работает только на камерах с видео.', 'Aniqlash faqat video beradigan kameralarda ishlaydi.'],
  'Decisions come from the detector rule alone (configured in Settings).': ['Решения принимает только правило детектора (задаётся в настройках).', 'Qarorlarni faqat detektor qoidasi qabul qiladi (sozlamalarda).'],
  'Some incidents may not have been recorded. Check the server log.': ['Некоторые инциденты могли не записаться. Проверьте журнал сервера.', 'Ba’zi hodisalar yozilmagan bo‘lishi mumkin. Server jurnalini tekshiring.'],
  'Incidents are recorded here but not sent to Telegram.': ['Инциденты записываются здесь, но не отправляются в Telegram.', 'Hodisalar shu yerda yoziladi, lekin Telegramga yuborilmaydi.'],
  // settings
  'Settings sections': ['Разделы настроек', "Sozlamalar bo'limlari"], 'Incident rules': ['Правила инцидентов', 'Hodisa qoidalari'], 'Training data': ['Данные для обучения', "O'qitish ma'lumotlari"],
  'Video pipeline': ['Видеоконвейер', 'Video konveyeri'], 'Advanced': ['Дополнительно', "Qo'shimcha"],
  'How people with a phone are checked before an incident is raised.': ['Как проверяются люди с телефоном перед созданием инцидента.', 'Hodisa yaratilishidan oldin telefonli odamlar qanday tekshiriladi.'],
  'When checked evidence becomes an incident, and when it ends.': ['Когда проверенные данные становятся инцидентом и когда он заканчивается.', 'Tekshirilgan dalillar qachon hodisaga aylanadi va qachon tugaydi.'],
  'Telegram messages for confirmed incidents.': ['Сообщения Telegram о подтверждённых инцидентах.', 'Tasdiqlangan hodisalar uchun Telegram xabarlari.'],
  'Snapshots kept for review and future model improvement.': ['Снимки для проверки и улучшения моделей.', "Ko'rib chiqish va modelni yaxshilash uchun suratlar."],
  'Frame rates and video handling. Changes need a restart.': ['Частота кадров и обработка видео. Нужен перезапуск.', 'Kadr tezligi va video. O‘zgarishlar qayta ishga tushirishni talab qiladi.'],
  'Restart required': ['Нужен перезапуск', 'Qayta ishga tushirish kerak'], 'Restart required.': ['Нужен перезапуск.', 'Qayta ishga tushirish kerak.'],
  'Reset to default': ['Сбросить к умолчанию', 'Standartga qaytarish'], 'Discard': ['Отменить', 'Bekor qilish'], 'Save changes': ['Сохранить', 'Saqlash'],
  'Saving…': ['Сохранение…', 'Saqlanmoqda…'], 'Unsaved changes': ['Несохранённые изменения', 'Saqlanmagan o‘zgarishlar'],
  'Saved. Changes are live.': ['Сохранено. Изменения применены.', "Saqlandi. O'zgarishlar kuchga kirdi."],
  'Saved. Some changes take effect after a restart.': ['Сохранено. Часть изменений вступит в силу после перезапуска.', "Saqlandi. Ba'zi o'zgarishlar qayta ishga tushirishdan keyin kuchga kiradi."],
  'Changes discarded.': ['Изменения отменены.', "O'zgarishlar bekor qilindi."], 'Reset to default.': ['Сброшено к умолчанию.', 'Standartga qaytarildi.'],
  'Reset to default?': ['Сбросить к умолчанию?', 'Standartga qaytarilsinmi?'], 'Reset': ['Сбросить', 'Qaytarish'], 'Cancel': ['Отмена', 'Bekor qilish'], 'Confirm': ['Подтвердить', 'Tasdiqlash'],
  'Restart…': ['Перезапуск…', 'Qayta ishga tushirish…'], 'Restart now': ['Перезапустить', 'Qayta ishga tushirish'],
  'Restart the pipeline': ['Перезапуск конвейера', 'Konveyerni qayta ishga tushirish'], 'Restart the pipeline?': ['Перезапустить конвейер?', 'Konveyer qayta ishga tushirilsinmi?'],
  'Test bench and label queue': ['Тестовый стенд и разметка', 'Test stendi va belgilash navbati'], 'Open tools': ['Открыть инструменты', 'Vositalarni ochish'],
  'Tools for tuning and data collection. Changes here affect production directly.': ['Инструменты настройки и сбора данных. Изменения сразу влияют на работу.', "Sozlash va ma'lumot yig'ish vositalari. O'zgarishlar darhol ishga ta'sir qiladi."],
  'This cannot be empty.': ['Поле не может быть пустым.', "Bo'sh bo'lishi mumkin emas."], 'Enter a number.': ['Введите число.', 'Son kiriting.'],
  'Enter a whole number.': ['Введите целое число.', 'Butun son kiriting.'], 'Could not load settings': ['Не удалось загрузить настройки', "Sozlamalarni yuklab bo'lmadi"],
  'You do not have permission to change settings.': ['У вас нет прав на изменение настроек.', "Sozlamalarni o'zgartirishga ruxsatingiz yo'q."],
  'Verifier (recommended)': ['Проверка (рекомендуется)', 'Tekshiruv (tavsiya etiladi)'], 'Detector rule only': ['Только правило детектора', 'Faqat detektor qoidasi'],
  'Hold alerts': ['Приостановить оповещения', "Ogohlantirishlarni to'xtatish"], 'Send unverified alerts': ['Отправлять непроверенные', 'Tasdiqlanmaganlarni yuborish'],
  'Yes / no': ['Да / нет', "Ha / yo'q"], 'Four categories': ['Четыре категории', "To'rt toifa"],
  'Your session has ended. Please sign in again.': ['Сеанс завершён. Войдите снова.', 'Seans tugadi. Qayta kiring.'],
  'Cannot reach the server.': ['Нет связи с сервером.', 'Server bilan aloqa yo‘q.'],
  'administrator role required': ['Нужны права суперадминистратора', 'Superadministrator huquqi kerak'],
  'Phone': ['Телефон', 'Telefon'],
  // advanced tools page
  "Verifier (VLM)": ["Проверка", "Tekshiruv"], "Episode rule": ["Правила инцидентов", "Hodisa qoidalari"],
  "Pipeline (restart)": ["Видеоконвейер (перезапуск)", "Video konveyeri (qayta ishga tushirish)"],
  "= changed from config.yaml.": ["= изменено относительно config.yaml.", "= config.yaml dan o'zgartirilgan."],
  "restart": ["перезапуск", "qayta ishga tushirish"],
  "Accuracy": ["Точность", "Aniqlik"],
  "All": ["Все", "Barchasi"],
  "Applied to live": ["Применено к рабочей системе", "Ishchi tizimga qo'llandi"],
  "Apply live": ["Применить", "Qo'llash"],
  "Apply this variant (prompt, margin, size, tokens) to the live system?": ["Применить этот вариант (вопрос, поле, размер, токены) к рабочей системе?", "Bu variant (savol, hoshiya, o'lcham, tokenlar) ishchi tizimga qo'llansinmi?"],
  "Back to console": ["Назад в консоль", "Konsolga qaytish"],
  "Bench items": ["Элементы стенда", "Stend elementlari"],
  "Both agree": ["Оба согласны", "Ikkalasi ham rozi"],
  "Configurator": ["Конфигуратор", "Konfigurator"],
  "Crop margin": ["Поле кадра", "Kadr hoshiyasi"],
  "FPI detector + wrist rule": ["Детектор телефона + правило запястья", "Telefon detektori + bilak qoidasi"],
  "False alarms": ["Ложные тревоги", "Noto'g'ri signallar"],
  "How to label": ["Как размечать", "Qanday belgilash kerak"],
  "Judge comparison appears once crops collected after the FPI switch are labelled.": ["Сравнение появится, когда будут размечены кадры, собранные после смены детектора.", "Taqqoslash detektor almashgandan keyin yig'ilgan kadrlar belgilanganda paydo bo'ladi."],
  "Keyboard:": ["Клавиатура:", "Klaviatura:"],
  "Label every item as": ["Отметьте каждый элемент как", "Har bir elementni belgilang:"],
  "Label queue": ["Очередь разметки", "Belgilash navbati"],
  "Labelled": ["Размечено", "Belgilangan"],
  "Labelled: no phone": ["Размечено: нет телефона", "Belgilangan: telefon yo'q"],
  "Labelled: phone": ["Размечено: телефон", "Belgilangan: telefon"],
  "Labelled: unclear": ["Размечено: неясно", "Belgilangan: noaniq"],
  "Live settings": ["Рабочие настройки", "Ishchi sozlamalar"],
  "Live settings apply immediately.": ["Рабочие настройки применяются сразу.", "Ishchi sozlamalar darhol qo'llanadi."],
  "Load more": ["Загрузить ещё", "Yana yuklash"],
  "Margin": ["Поле", "Hoshiya"],
  "Missed": ["Пропущено", "O'tkazib yuborilgan"],
  "Name": ["Название", "Nomi"],
  "New test run": ["Новый тест", "Yangi sinov"],
  "No phone": ["Нет телефона", "Telefon yo'q"],
  "No runs yet — label some items, then run a variant.": ["Тестов пока нет: разметьте элементы и запустите вариант.", "Hozircha sinov yo'q: elementlarni belgilang va variantni ishga tushiring."],
  "Nothing here yet - crops are collected automatically while the system runs.": ["Пока пусто: кадры собираются автоматически во время работы системы.", "Hozircha bo'sh: kadrlar tizim ishlayotganda avtomatik yig'iladi."],
  "Precision": ["Точность положительных", "Ijobiy aniqlik"],
  "Preset": ["Шаблон", "Andoza"],
  "Preview margin": ["Поле предпросмотра", "Oldindan ko'rish hoshiyasi"],
  "Prompt": ["Вопрос", "Savol"],
  "Recall": ["Полнота", "To'liqlik"],
  "Remove this item?": ["Удалить этот элемент?", "Bu element o'chirilsinmi?"],
  "Reset all to config.yaml": ["Сбросить всё к config.yaml", "Hammasini config.yaml ga qaytarish"],
  "Reset every setting to config.yaml?": ["Сбросить все настройки к config.yaml?", "Barcha sozlamalar config.yaml ga qaytarilsinmi?"],
  "Reset to config.yaml": ["Сбросить к config.yaml", "config.yaml ga qaytarish"],
  "Restart pipeline now": ["Перезапустить конвейер", "Konveyerni qayta ishga tushirish"],
  "Restart the pipeline? Detection and alerts pause for about 20-40 s. Type RESTART to confirm.": ["Перезапустить конвейер? Обнаружение и оповещения остановятся примерно на 20–40 с. Введите RESTART для подтверждения.", "Konveyer qayta ishga tushirilsinmi? Aniqlash va ogohlantirishlar taxminan 20–40 soniyaga to'xtaydi. Tasdiqlash uchun RESTART deb yozing."],
  "Restarting… back in ~20-40 s": ["Перезапуск… работа возобновится через ~20–40 с", "Qayta ishga tushirilmoqda… ~20–40 soniyadan keyin ishlaydi"],
  "Run on all bench items": ["Запустить на всех элементах", "Barcha elementlarda ishga tushirish"],
  "Runs — accuracy against your labels": ["Тесты — точность по вашей разметке", "Sinovlar — belgilaringizga nisbatan aniqlik"],
  "Signed out": ["Сеанс завершён", "Seans tugadi"],
  "TUNE · TEST · APPLY": ["НАСТРОЙКА · ТЕСТ · ПРИМЕНЕНИЕ", "SOZLASH · SINASH · QO'LLASH"],
  "Test bench": ["Тестовый стенд", "Test stendi"],
  "Unclear": ["Неясно", "Noaniq"],
  "Unknown": ["Неизвестно", "Noma'lum"],
  "Unlabelled": ["Не размечено", "Belgilanmagan"],
  "Unlabelled (most useful first)": ["Не размечено (сначала самое полезное)", "Belgilanmagan (eng foydalilari birinchi)"],
  "Runs share the verifier at the lowest priority: live checks are never paused.": ["Тесты используют проверку с низшим приоритетом: рабочие проверки не останавливаются.", "Sinovlar tekshiruvdan eng past ustuvorlikda foydalanadi: jonli tekshiruvlar to'xtamaydi."],
  "Wrong in selected run": ["Ошибки в выбранном тесте", "Tanlangan sinovdagi xatolar"],
  "any VLM answer": ["любой ответ проверки", "istalgan tekshiruv javobi"],
  "click a row to show its answers on the items": ["нажмите на строку, чтобы увидеть её ответы", "javoblarini ko'rish uchun qatorni bosing"],
  "from ✅/❌": ["из ✅/❌", "✅/❌ dan"],
  "e.g. P3 m50 756": ["например, P3 m50 756", "masalan, P3 m50 756"],
  "cannot tell": ["нельзя сказать", "aniqlab bo'lmaydi"],
  "remove from bench": ["убрать со стенда", "stenddan olib tashlash"],
  "use this prompt/margin/size live": ["применить этот вопрос/поле/размер", "bu savol/hoshiya/o'lchamni qo'llash"],
  "— choose a preset or write your own —": ["— выберите шаблон или напишите свой —", "— andozani tanlang yoki o'zingiz yozing —"],
  "— the scores below are computed against your labels. Click a picture to enlarge.": ["— оценки ниже считаются по вашей разметке. Нажмите на изображение, чтобы увеличить.", "— quyidagi baholar belgilaringiz bo'yicha hisoblanadi. Kattalashtirish uchun rasmni bosing."],
  "← Live dashboard": ["← Панель онлайн", "← Jonli panel"],
  "⬇ Export labelled dataset": ["⬇ Экспорт размеченных данных", "⬇ Belgilangan ma'lumotlarni eksport qilish"],
  "📱 Phone": ["📱 Телефон", "📱 Telefon"],
  "📸 Snapshot people now": ["📸 Снять людей сейчас", "📸 Hozir odamlarni suratga olish"],
  'Video, detection, verification, incident processing and notifications are working.':
    ['Видео, обнаружение, проверка, обработка инцидентов и уведомления работают.', 'Video, aniqlash, tekshiruv, hodisalarni qayta ishlash va bildirishnomalar ishlayapti.'],
  'Compare verification prompts on labelled snapshots, label collected training crops, export the dataset. Bench runs share the verifier at the lowest priority and never pause live checks.':
    ['Сравнение вопросов проверки на размеченных снимках, разметка собранных кадров, экспорт набора данных. Тесты используют проверку с низшим приоритетом и не останавливают работу.',
     "Belgilangan suratlarda tekshiruv savollarini solishtirish, yig'ilgan kadrlarni belgilash, ma'lumotlar to'plamini eksport qilish. Sinovlar tekshiruvdan eng past ustuvorlikda foydalanadi va jonli tekshiruvni to'xtatmaydi."],
  'Applies "restart required" settings. Detection and alerts pause for about 20–40 seconds; live video keeps playing.':
    ['Применяет настройки, которым нужен перезапуск. Обнаружение и оповещения останавливаются примерно на 20–40 секунд, видео продолжает идти.',
     "Qayta ishga tushirishni talab qiladigan sozlamalarni qo'llaydi. Aniqlash va ogohlantirishlar taxminan 20–40 soniyaga to'xtaydi, video davom etadi."],
  'Detection, verification and alerts stop for about 20–40 seconds. Live video keeps playing. Incidents in progress are not carried over: a person still using a phone may get one new alert afterwards.':
    ['Обнаружение, проверка и оповещения остановятся примерно на 20–40 секунд. Видео продолжит идти. Текущие инциденты не сохранятся: человек, который продолжает пользоваться телефоном, может получить одно новое оповещение.',
     "Aniqlash, tekshiruv va ogohlantirishlar taxminan 20–40 soniyaga to'xtaydi. Video davom etadi. Joriy hodisalar saqlanmaydi: telefonidan foydalanishda davom etayotgan odam uchun bitta yangi ogohlantirish kelishi mumkin."],
  'Type': ['Введите', 'Tasdiqlash uchun'], 'to confirm': ['для подтверждения', 'deb yozing'],
  'goes back to': ['вернётся к значению', 'standart qiymatga qaytadi:'],
  'Forbidden: bot was blocked by the user': ['Запрещено: пользователь заблокировал бота', 'Taqiqlangan: foydalanuvchi botni bloklagan'],
  'Bad Request: chat not found': ['Ошибка запроса: чат не найден', "So'rov xatosi: chat topilmadi"],
  'mock failure': ['тестовая ошибка', 'sinov xatosi'],
  // settings fields (labels + help from the server schema)
  "Who decides": ["Кто принимает решение", "Kim qaror qabul qiladi"],
  "vlm = verifier answers drive alerts, detector rule is a shadow; yolo = detector rule alone": ["Проверка: оповещения по ответам модели проверки, правило детектора работает в фоне. Только детектор: решает правило детектора.", "Tekshiruv: ogohlantirishlar tekshiruv modeli javoblariga asoslanadi, detektor qoidasi fonda ishlaydi. Faqat detektor: qarorni detektor qoidasi qabul qiladi."],
  "When the verifier is down": ["Если проверка недоступна", "Tekshiruv ishlamay qolsa"],
  "hold = no alerts, health shows it; unverified = detector-only alerts, clearly labelled UNVERIFIED": ["Приостановить: оповещений нет, это видно в состоянии системы. Непроверенные: оповещения только по детектору с пометкой «НЕ ПРОВЕРЕНО».", "To'xtatish: ogohlantirish yuborilmaydi, bu tizim holatida ko'rinadi. Tasdiqlanmagan: faqat detektor asosidagi ogohlantirishlar «TASDIQLANMAGAN» belgisi bilan yuboriladi."],
  "Question sent to the VLM": ["Вопрос для модели проверки", "Tekshiruv modeliga beriladigan savol"],
  "must make the model answer with ONE label; anything else counts as uncertain": ["Модель должна ответить ОДНИМ словом; любой другой ответ считается неопределённым.", "Model BITTA so'z bilan javob berishi kerak; boshqa har qanday javob noaniq hisoblanadi."],
  "Expected answer format": ["Формат ответа", "Javob formati"],
  "categories = screen_use / phone_call / not_using / uncertain; yesno = yes / no. Parsing is strict": ["Четыре категории: screen_use / phone_call / not_using / uncertain. Да / нет: yes / no. Ответ разбирается строго.", "To'rt toifa: screen_use / phone_call / not_using / uncertain. Ha / yo'q: yes / no. Javob qat'iy tekshiriladi."],
  "Max answer tokens": ["Максимальная длина ответа (токены)", "Javobning eng katta uzunligi (tokenlar)"],
  "Crop margin around person": ["Поле вокруг человека", "Odam atrofidagi hoshiya"],
  "0.3 = person box +30% on every side (hands and phone context, fewer neighbours)": ["0,3 = рамка человека +30% с каждой стороны (видны руки и телефон, меньше соседей).", "0,3 = odam ramkasi har tomondan +30% (qo'llar va telefon ko'rinadi, qo'shnilar kamroq)."],
  "Crop long side (px)": ["Длинная сторона кадра (пикс.)", "Kadrning uzun tomoni (piksel)"],
  "<=378 = one moondream tile (~160 ms); 756 = several tiles (~300 ms)": ["До 378 — один фрагмент (~160 мс); 756 — несколько фрагментов (~300 мс).", "378 gacha — bitta bo'lak (~160 ms); 756 — bir necha bo'lak (~300 ms)."],
  "Draw a box around the target person": ["Обводить проверяемого человека рамкой", "Tekshirilayotgan odamni ramkaga olish"],
  "only with a prompt that refers to the box": ["Только если вопрос упоминает рамку.", "Faqat savolda ramka tilga olinsa."],
  "Re-check a candidate every (s)": ["Повторная проверка кандидата каждые (с)", "Nomzodni har (s) da qayta tekshirish"],
  "people with an open episode; keep < episode.pos_ttl_s": ["Для людей с открытым эпизодом; должно быть меньше времени учёта положительного ответа.", "Ochiq epizodli odamlar uchun; ijobiy javob hisobga olinadigan vaqtdan kam bo'lishi kerak."],
  "Re-check people with a desk phone every (s)": ["Проверять людей с телефоном на столе каждые (с)", "Stolida telefoni bor odamlarni har (s) da tekshirish"],
  "Check people without a detected phone every (s)": ["Проверять людей без обнаруженного телефона каждые (с)", "Telefoni aniqlanmagan odamlarni har (s) da tekshirish"],
  "so detector misses never exclude anyone for good": ["Чтобы пропуски детектора никого не исключали навсегда.", "Detektor o'tkazib yuborgan odamlar butunlay chetda qolmasligi uchun."],
  "Discard crops older than (s) before sending": ["Отбрасывать кадры старше (с) перед отправкой", "Yuborishdan oldin (s) dan eski kadrlarni tashlash"],
  "Ignore answers older than (s)": ["Игнорировать ответы старше (с)", "(s) dan eski javoblarni e'tiborsiz qoldirish"],
  "age = answer arrival minus crop capture": ["Возраст = время получения ответа минус время съёмки кадра.", "Yosh = javob kelgan vaqt minus kadr olingan vaqt."],
  "Requests at a time": ["Одновременных запросов", "Bir vaqtdagi so‘rovlar"],
  "measure first: more requests only help if vlm-service batches them": ["Сначала измерьте: больше запросов помогает, только если сервис обрабатывает их пакетно.", "Avval o'lchang: ko'proq so'rov faqat xizmat ularni to'plab qayta ishlasa foyda beradi."],
  "Alert after verified use of (s)": ["Оповещать после подтверждённого использования (с)", "Tasdiqlangan foydalanishdan keyin ogohlantirish (s)"],
  "A positive answer counts for at most (s)": ["Положительный ответ учитывается не дольше (с)", "Ijobiy javob ko'pi bilan (s) hisobga olinadi"],
  "credit runs from a positive to the next answer, capped here": ["Время засчитывается от положительного ответа до следующего, но не больше этого значения.", "Vaqt ijobiy javobdan keyingi javobgacha hisoblanadi, lekin bu qiymatdan oshmaydi."],
  "Reset a candidate after no positive for (s)": ["Сбрасывать кандидата без положительных ответов (с)", "Ijobiy javob bo'lmasa nomzodni qayta boshlash (s)"],
  "unknown answers pause the clock up to this long": ["Неопределённые ответы приостанавливают отсчёт не дольше этого времени.", "Noaniq javoblar vaqt hisobini shu muddatgacha to'xtatadi."],
  "Reset a candidate after N negatives in a row": ["Сбрасывать кандидата после N отрицательных ответов подряд", "Ketma-ket N ta salbiy javobdan keyin nomzodni qayta boshlash"],
  "Isolated negatives tolerated per window": ["Допустимые единичные отрицательные ответы за окно", "Oynada ruxsat etilgan yakka salbiy javoblar"],
  "negative debounce: filters a single misread; never credited": ["Отсеивает единичную ошибку распознавания; это время не засчитывается.", "Yakka xato tanishni chiqarib tashlaydi; bu vaqt hisobga olinmaydi."],
  "...window (s)": ["...окно (с)", "...oyna (s)"],
  "more negatives than tolerated inside this window reset the candidate": ["Если отрицательных ответов в этом окне больше допустимого, кандидат сбрасывается.", "Bu oynada salbiy javoblar ruxsat etilgandan ko'p bo'lsa, nomzod qayta boshlanadi."],
  "Episode ends after no positive for (s)": ["Эпизод завершается без положительных ответов через (с)", "Ijobiy javob bo'lmasa epizod (s) dan keyin tugaydi"],
  "also the de-duplication window: shorter pauses stay one alert": ["Это же окно защиты от повторов: короткие паузы остаются одним оповещением.", "Bu takrorlanishdan himoya oynasi ham: qisqa pauzalar bitta ogohlantirish bo'lib qoladi."],
  "Ignore people smaller than (frame fraction)": ["Игнорировать людей меньше (доля кадра)", "(kadr ulushi) dan kichik odamlarni e'tiborsiz qoldirish"],
  "Phone 'in hand' within N shoulder-widths of a wrist": ["Телефон «в руке» — в пределах N ширин плеч от запястья", "Telefon «qo'lda» — bilakdan N yelka kengligi ichida"],
  "supporting evidence / detector rule": ["Дополнительный признак / правило детектора.", "Qo'shimcha belgi / detektor qoidasi."],
  "Send Telegram alerts": ["Отправлять оповещения в Telegram", "Telegramga ogohlantirish yuborish"],
  "off = still logged + shown in the UI": ["Если выключено, инциденты всё равно записываются и видны в интерфейсе.", "O'chirilgan bo'lsa ham hodisalar yoziladi va interfeysda ko'rinadi."],
  "Send 'resolved' message": ["Отправлять сообщение о завершении", "Tugash haqida xabar yuborish"],
  "Overload threshold (alerts per hour)": ["Порог перегрузки (оповещений в час)", "Ortiqcha yuklama chegarasi (soatiga ogohlantirishlar)"],
  "beyond it alerts are stored as 'suppressed' (visible), plus one notice per hour": ["Сверх порога оповещения сохраняются как «не отправленные» (видны в интерфейсе), и раз в час приходит одно уведомление.", "Chegaradan oshgan ogohlantirishlar «yuborilmagan» sifatida saqlanadi (interfeysda ko'rinadi) va soatiga bitta xabar yuboriladi."],
  "Collect VLM crops for training": ["Собирать кадры проверки для обучения", "O'qitish uchun tekshiruv kadrlarini yig'ish"],
  "every yes/unknown crop + a share of no; labelled in the Label queue tab": ["Все кадры с ответом «да» или «неизвестно» и часть кадров с ответом «нет»; размечаются в очереди разметки.", "«Ha» va «noma'lum» javobli barcha kadrlar hamda «yo'q» javoblilarning bir qismi; belgilash navbatida belgilanadi."],
  "Share of 'no' crops kept": ["Доля сохраняемых кадров с ответом «нет»", "Saqlanadigan «yo'q» javobli kadrlar ulushi"],
  "'no' is ~60% of checks; 0.08 keeps enough negatives without flooding the queue": ["Ответ «нет» составляет около 60% проверок; 0,08 даёт достаточно примеров, не переполняя очередь.", "«Yo'q» javobi tekshiruvlarning ~60% ini tashkil qiladi; 0,08 navbatni to'ldirmasdan yetarli misol beradi."],
  "At most one crop per person every (s)": ["Не больше одного кадра на человека каждые (с)", "Har bir odamdan har (s) da ko‘pi bilan bitta kadr"],
  "unless the verdict changed - neighbouring crops are near-duplicates": ["Если ответ не изменился: соседние кадры почти одинаковы.", "Javob o'zgarmagan bo'lsa: qo'shni kadrlar deyarli bir xil."],
  "Disk cap for UNLABELLED crops (GB)": ["Лимит диска для НЕРАЗМЕЧЕННЫХ кадров (ГБ)", "BELGILANMAGAN kadrlar uchun disk chegarasi (GB)"],
  "labelled crops are never deleted automatically": ["Размеченные кадры автоматически не удаляются.", "Belgilangan kadrlar avtomatik o'chirilmaydi."],
  "Delete unlabelled crops after (days)": ["Удалять неразмеченные кадры через (дней)", "Belgilanmagan kadrlarni (kun) dan keyin o'chirish"],
  "Keep every Nth camera frame": ["Брать каждый N-й кадр камеры", "Kameraning har N-kadrini olish"],
  "2 at a 20 fps camera = 10 fps tracking": ["2 при камере 20 к/с = отслеживание 10 к/с.", "20 kadr/s kamerada 2 = 10 kadr/s kuzatish."],
  "Run pose on every (N+1)th frame": ["Определять позу на каждом (N+1)-м кадре", "Holatni har (N+1)-kadrda aniqlash"],
  "1 = pose at half the tracking rate": ["1 = поза с половинной частотой отслеживания.", "1 = holat kuzatish tezligining yarmida."],
  "RTSP jitter buffer (ms)": ["Буфер джиттера RTSP (мс)", "RTSP jitter buferi (ms)"],
  "Re-encode annotated video on the GPU": ["Перекодировать видео с разметкой на GPU", "Belgilangan videoni GPU da qayta kodlash"],
  "off = UI plays the raw camera stream and draws boxes itself": ["Если выключено, интерфейс показывает исходный поток камеры и сам рисует рамки.", "O'chirilgan bo'lsa, interfeys kameraning asl oqimini ko'rsatadi va ramkalarni o'zi chizadi."],
  'Waiting for the first analysed frame': ['Ожидание первого проанализированного кадра', 'Birinchi tahlil qilingan kadr kutilmoqda'],
  'No frames are being analysed for this camera': ['Кадры с этой камеры не анализируются', 'Bu kameradan kadrlar tahlil qilinmayapti'],
  'People are tracked; this camera does not raise incidents': ['Люди отслеживаются, но эта камера не создаёт инцидентов', 'Odamlar kuzatiladi, lekin bu kamera hodisa yaratmaydi'],
  'Detections cannot be confirmed; alerts are on hold': ['Обнаружения нельзя подтвердить, оповещения приостановлены', "Aniqlashlarni tasdiqlab bo'lmaydi, ogohlantirishlar to'xtatilgan"],
  'Detection and verification running': ['Обнаружение и проверка работают', 'Aniqlash va tekshiruv ishlayapti'],
  'Pilot': ['Пилот', 'Pilot'],
  // ---- Assistant
  'An AI interpreter is configured but not approved or not reachable, so questions are matched with simple rules; all numbers come from Numenor reports.': ['ИИ-интерпретатор настроен, но не одобрен или недоступен, поэтому вопросы сопоставляются по простым правилам; все числа берутся из отчётов Numenor.', "Sun'iy intellekt talqinchisi sozlangan, lekin tasdiqlanmagan yoki mavjud emas, shuning uchun savollar oddiy qoidalar bo'yicha aniqlanadi; barcha raqamlar Numenor hisobotlaridan olinadi."],
  'Local AI': ['Локальный ИИ', "Mahalliy sun'iy intellekt"],
  'Questions are understood by a local AI model running on this server; all numbers come from Numenor reports.': ['Вопросы разбирает локальная модель ИИ на этом сервере; все числа берутся из отчётов Numenor.', "Savollarni shu serverdagi mahalliy sun'iy intellekt modeli tushunadi; barcha raqamlar Numenor hisobotlaridan olinadi."],
  'Understanding your question…': ['Разбираю вопрос…', 'Savolingiz tahlil qilinmoqda…'],
  'Retrieving reports…': ['Получаю отчёты…', 'Hisobotlar olinmoqda…'],
  'Preparing the answer…': ['Готовлю ответ…', 'Javob tayyorlanmoqda…'],
  'The conversational reply could not be verified against the report, so the standard report is shown.': ['Разговорный ответ не удалось сверить с отчётом, поэтому показан стандартный отчёт.', "Suhbat javobini hisobot bilan tekshirib bo'lmadi, shuning uchun standart hisobot ko'rsatildi."],
  'Excluded': ['Исключено', 'Chiqarilgan'], 'Person': ['Сотрудник', 'Xodim'], 'Excluded person': ['Исключённый сотрудник', 'Chiqarilgan xodim'],
  'Interrupted': ['Прерван', 'Uzilgan'], 'The service restarted before this incident ended': ['Служба перезапустилась до окончания этого инцидента', 'Bu hodisa tugashidan oldin xizmat qayta ishga tushdi'],
  'Suggested questions': ['Предложенные вопросы', 'Taklif etilgan savollar'],
  'Assistant': ['Ассистент', 'Yordamchi'], 'Conversations': ['Диалоги', 'Suhbatlar'], 'New': ['Новый', 'Yangi'],
  'Conversations are private to your account and deleted after 90 days.': ['Диалоги видны только вам и удаляются через 90 дней.', "Suhbatlar faqat sizga ko'rinadi va 90 kundan keyin o'chiriladi."],
  'History': ['История', 'Tarix'], 'People': ['Сотрудники', 'Xodimlar'],
  'Ask about phone-usage incidents': ['Вопрос об инцидентах использования телефона', 'Telefon foydalanish hodisalari haqida savol'],
  'Ask about phone use, incidents, notifications or monitoring…': ['Спросите об использовании телефона, инцидентах, уведомлениях или мониторинге…', "Telefon foydalanish, hodisalar, bildirishnomalar yoki kuzatuv haqida so'rang…"],
  'Cancel': ['Отмена', 'Bekor qilish'], 'Ask': ['Спросить', "So'rash"],
  'Questions are interpreted by a language model; all numbers come from Numenor reports.': ['Вопросы разбирает языковая модель; все числа берутся из отчётов Numenor.', 'Savollarni til modeli tahlil qiladi; barcha raqamlar Numenor hisobotlaridan olinadi.'],
  'AI interpretation': ['Разбор с помощью ИИ', "Sun'iy intellekt tahlili"],
  'No language model is configured. Questions are matched with simple rules; all numbers come from Numenor reports.': ['Языковая модель не подключена. Вопросы сопоставляются по простым правилам; все числа берутся из отчётов Numenor.', "Til modeli ulanmagan. Savollar oddiy qoidalar bo'yicha aniqlanadi; barcha raqamlar Numenor hisobotlaridan olinadi."],
  'Basic question matching (no AI model)': ['Простое сопоставление вопросов (без ИИ)', "Savollarni oddiy aniqlash (sun'iy intellektsiz)"],
  'New conversation': ['Новый диалог', 'Yangi suhbat'], 'Delete conversation': ['Удалить диалог', "Suhbatni o'chirish"],
  'No conversations yet.': ['Диалогов пока нет.', "Hozircha suhbatlar yo'q."],
  'Delete this conversation?': ['Удалить этот диалог?', "Bu suhbat o'chirilsinmi?"],
  'Its questions and answers are removed. This cannot be undone.': ['Вопросы и ответы будут удалены. Это действие нельзя отменить.', "Savol va javoblar o'chiriladi. Buni qaytarib bo'lmaydi."],
  'Delete': ['Удалить', "O'chirish"],
  'Ask about recorded phone use': ['Спросите о зафиксированном использовании телефона', "Qayd etilgan telefon foydalanishi haqida so'rang"],
  'Answers use Numenor’s recorded incidents only. Every number is calculated by Numenor, with its period, cameras and limitations shown.': ['Ответы основаны только на инцидентах, записанных Numenor. Все числа рассчитывает Numenor и показывает период, камеры и ограничения.', "Javoblar faqat Numenor qayd etgan hodisalarga asoslanadi. Barcha raqamlarni Numenor hisoblaydi va davr, kameralar hamda cheklovlarni ko'rsatadi."],
  'Suggested questions run a fixed report directly, without AI interpretation.': ['Предложенные вопросы сразу запускают готовый отчёт, без разбора с помощью ИИ.', "Taklif etilgan savollar tayyor hisobotni sun'iy intellekt tahlilisiz to'g'ridan-to'g'ri ishga tushiradi."],
  'Checking the recorded incidents…': ['Проверяю зафиксированные инциденты…', 'Qayd etilgan hodisalar tekshirilmoqda…'],
  'Checking today’s incidents…': ['Проверяю сегодняшние инциденты…', 'Bugungi hodisalar tekshirilmoqda…'],
  'Cancelled.': ['Отменено.', 'Bekor qilindi.'], 'Try again': ['Повторить', 'Qayta urinish'],
  'Period still running': ['Период ещё идёт', 'Davr hali tugamagan'], 'Suggested report': ['Готовый отчёт', 'Tayyor hisobot'],
  'Basic matching': ['Простое сопоставление', 'Oddiy aniqlash'], 'View incidents': ['Показать инциденты', "Hodisalarni ko'rish"],
  'How this was calculated': ['Как это посчитано', 'Qanday hisoblangan'], 'Limitations': ['Ограничения', 'Cheklovlar'],
  'Full name': ['Имя и фамилия', 'Ism va familiya'], 'Inactive': ['Неактивен', 'Faol emas'],
  'Deactivate': ['Деактивировать', 'Faolsizlantirish'], 'Reactivate': ['Активировать', 'Faollashtirish'],
  'No people added yet.': ['Сотрудники пока не добавлены.', "Hozircha xodimlar qo'shilmagan."],
  'People are only linked to an incident when someone reviews it and assigns them in the incident panel. Nothing is assigned automatically, and track numbers are never used as identities.': ['Сотрудник связывается с инцидентом, только если кто-то проверил инцидент и назначил его в карточке инцидента. Автоматически ничего не назначается, а номера треков никогда не считаются личностями.', "Xodim hodisaga faqat kimdir hodisani tekshirib, hodisa panelida biriktirganda bog'lanadi. Hech narsa avtomatik biriktirilmaydi, trek raqamlari hech qachon shaxs sifatida ishlatilmaydi."],
  'Add a person': ['Добавить сотрудника', "Xodim qo'shish"], 'Add': ['Добавить', "Qo'shish"],
  'The Assistant is not available for your role': ['Ассистент недоступен для вашей роли', 'Yordamchi sizning rolingiz uchun mavjud emas'],
  'Ask a super administrator for access.': ['Попросите доступ у главного администратора.', "Bosh administratordan ruxsat so'rang."],
  'Could not load the Assistant': ['Не удалось загрузить ассистента', "Yordamchini yuklab bo'lmadi"],
  'Show all incidents': ['Показать все инциденты', "Barcha hodisalarni ko'rsatish"],
  'Person (reviewed assignment)': ['Сотрудник (назначен после проверки)', 'Xodim (tekshiruvdan keyin biriktirilgan)'],
  'Assign only after reviewing the snapshot. This applies to this incident only; track numbers are never carried over to other incidents.': ['Назначайте только после просмотра снимка. Назначение действует только для этого инцидента; номера треков не переносятся на другие инциденты.', "Faqat suratni ko'rib chiqqandan keyin biriktiring. Bu faqat shu hodisaga tegishli; trek raqamlari boshqa hodisalarga o'tkazilmaydi."],
  'Not assigned': ['Не назначен', 'Biriktirilmagan'], 'Save': ['Сохранить', 'Saqlash'], 'Assignment saved.': ['Назначение сохранено.', 'Biriktirish saqlandi.'],
};

// whole sentences whose word order differs between languages (rendered as HTML, highlight kept)
export const HTML = {
  'login-h2': {ru: 'Достоверная картина <span>того, что происходит</span> в офисе.',
               uz: 'Ish joyida <span>nima sodir bo‘layotgani</span> haqida tasdiqlangan ma’lumot.'},
};

const P = [
  [/^Showing the (\d+) incidents behind an Assistant answer\.$/, m => `Показаны инциденты из ответа ассистента: ${m[1]}.`, m => `Yordamchi javobidagi hodisalar ko'rsatilmoqda: ${m[1]} ta.`],
  [/^Last change by (.+), (.+) · (\d+) change\(s\) recorded$/, m => `Последнее изменение: ${m[1]}, ${m[2]} · всего изменений: ${m[3]}`, m => `Oxirgi o'zgarish: ${m[1]}, ${m[2]} · jami o'zgarishlar: ${m[3]}`],
  [/^Limitations: (\d+)$/, m => `Ограничения: ${m[1]}`, m => `Cheklovlar: ${m[1]}`],
  [/^(\d+) active incidents?$/, m => `Активных инцидентов: ${m[1]}`, m => `Faol hodisalar: ${m[1]}`],
  [/^System status: (.+)\. Open system page\.$/, m => `Состояние системы: ${t(m[1])}. Открыть страницу «Система».`,
                                                   m => `Tizim holati: ${t(m[1])}. «Tizim» sahifasini ochish.`],
  [/^Camera (.+)$/, m => `Камера ${m[1]}`, m => `Kamera ${m[1]}`],
  [/^Live video, (.+)$/, m => `Видео онлайн, ${m[1]}`, m => `Jonli video, ${m[1]}`],
  [/^Focus (.+)$/, m => `Во весь экран: ${m[1]}`, m => `To'liq ekran: ${m[1]}`],
  [/^Focused camera (.+)$/, m => `Камера во весь экран: ${m[1]}`, m => `To'liq ekrandagi kamera: ${m[1]}`],
  [/^Incident (\d+), person (\d+), (.+)$/, m => `Инцидент ${m[1]}, человек ${m[2]}, ${m[3]}`, m => `Hodisa ${m[1]}, shaxs ${m[2]}, ${m[3]}`],
  [/^Recipient (••\S+)$/, m => `Получатель ${m[1]}`, m => `Qabul qiluvchi ${m[1]}`],
  [/^(\d+) attempts$/, m => `Попыток: ${m[1]}`, m => `${m[1]} ta urinish`],
  [/^Reconnecting… (.+)$/, m => `Переподключение… ${t(m[1])}`, m => `Qayta ulanmoqda… ${t(m[1])}`],
  [/^(.+) · retrying automatically$/, m => `${t(m[1])} · автоматический повтор`, m => `${t(m[1])} · avtomatik qayta urinish`],
  [/^Changed from default \((.+)\)( ·)?$/, m => `Изменено (по умолчанию: ${m[1]})${m[2] || ''}`, m => `O'zgartirilgan (standart: ${m[1]})${m[2] || ''}`],
  [/^(\d+) settings? needs? attention$/, m => `Требуют внимания: ${m[1]}`, m => `E'tibor talab qiladi: ${m[1]}`],
  [/^Must be at least (.+)\.$/, m => `Не меньше ${m[1]}.`, m => `Kamida ${m[1]}.`],
  [/^Must be at most (.+)\.$/, m => `Не больше ${m[1]}.`, m => `Ko'pi bilan ${m[1]}.`],
  [/^Not saved: (.+)$/, m => `Не сохранено: ${t(m[1])}`, m => `Saqlanmadi: ${t(m[1])}`],
  [/^No frames from (.+): nobody on (this camera|these cameras) is analysed\.$/, m => `Нет кадров с ${m[1]}: люди на этих камерах не анализируются.`,
                                                                                  m => `${m[1]} dan kadr yo'q: bu kameralardagi odamlar tahlil qilinmayapti.`],
  [/^no frames for (.+)$/, m => `нет кадров ${m[1]}`, m => `${m[1]} davomida kadr yo'q`],
  [/^never connected$/, () => 'ни разу не подключалась', () => 'hech ulanmagan'],
  [/^live · ([\d.]+) fps$/, m => `онлайн · ${m[1]} к/с`, m => `jonli · ${m[1]} kadr/s`],
  [/^Video · ([\d. /]+) fps$/, m => `Видео · ${m[1]} к/с`, m => `Video · ${m[1]} kadr/s`],
  [/^(.+) ago$/, m => `${m[1]} назад`, m => `${m[1]} oldin`],
  // [regex, ru(fn), uz(fn)]
  [/^(\d+) cameras?$/, m => `Камер: ${m[1]}`, m => `${m[1]} ta kamera`],
  [/^Person (\d+)$/, m => `Человек ${m[1]}`, m => `Shaxs ${m[1]}`],
  [/^Person (\d+) · (.+)$/, m => `Человек ${m[1]} · ${m[2]}`, m => `Shaxs ${m[1]} · ${m[2]}`],
  [/^Track (.+)$/, m => `Трек ${m[1]}`, m => `Trek ${m[1]}`],
  [/^(\d+) being checked$/, m => `${m[1]} на проверке`, m => `${m[1]} tekshirilmoqda`],
  [/^(\d+)–(\d+) of (\d+)$/, m => `${m[1]}–${m[2]} из ${m[3]}`, m => `${m[3]} tadan ${m[1]}–${m[2]}`],
  [/^(\d+) min ago$/, m => `${m[1]} мин назад`, m => `${m[1]} daqiqa oldin`],
  [/^(\d+) h ago$/, m => `${m[1]} ч назад`, m => `${m[1]} soat oldin`],
  [/^just now$/, () => 'только что', () => 'hozirgina'],
  [/^Phone use · (.+)$/, m => `Телефон · ${m[1].replace(/Person/g, 'Человек')}`, m => `Telefon · ${m[1].replace(/Person/g, 'Shaxs')}`],
  [/^(\d+) unsaved changes?(.*)$/, m => `Несохранённых изменений: ${m[1]}${m[2] ? ' · часть требует перезапуска' : ''}`,
                                    m => `Saqlanmagan o'zgarishlar: ${m[1]}${m[2] ? " · ba'zilari qayta ishga tushirishni talab qiladi" : ''}`],
  [/^(\d+) problems? affects? monitoring\.$/, m => `Проблем, влияющих на мониторинг: ${m[1]}.`, m => `Monitoringga ta'sir qiluvchi muammolar: ${m[1]}.`],
  [/^(\d+) of (\d+) offline$/, m => `${m[1]} из ${m[2]} недоступны`, m => `${m[2]} tadan ${m[1]} tasi ishlamayapti`],
  [/^(\d+) cameras? offline$/, m => `Камер недоступно: ${m[1]}`, m => `${m[1]} ta kamera ishlamayapti`],
  [/^(\d+) notifications? failed$/, m => `Ошибок уведомлений: ${m[1]}`, m => `${m[1]} ta bildirishnoma xato`],
  [/^Telegram · (\d+) sent(.*)$/, m => `Telegram · отправлено ${m[1]}${m[2]}`, m => `Telegram · ${m[1]} ta yuborildi${m[2]}`],
  [/^Too many attempts\. Try again in (\d+) min\.$/, m => `Слишком много попыток. Повторите через ${m[1]} мин.`, m => `Urinishlar juda ko'p. ${m[1]} daqiqadan so'ng urinib ko'ring.`],
  [/^Person (\d+) · phone use (\d+) s$/, m => `Человек ${m[1]} · телефон ${m[2]} с`, m => `Shaxs ${m[1]} · telefon ${m[2]} s`],
  [/^Person (\d+) · checking ([\d.]+) s$/, m => `Человек ${m[1]} · проверка ${m[2]} с`, m => `Shaxs ${m[1]} · tekshiruv ${m[2]} s`],
  [/^Phone use confirmed · (.+)$/, m => `Телефон подтверждён · ${m[1]}`, m => `Telefon tasdiqlandi · ${m[1]}`],
];

let lang = 'en';
try { lang = localStorage.getItem('nm.lang') || ''; } catch {}
if (!LANGS.some(l => l[0] === lang)) lang = /^ru/i.test(navigator.language) ? 'ru' : /^uz/i.test(navigator.language) ? 'uz' : 'en';
export const current = () => lang;
export function setLang(l) {
  try { localStorage.setItem('nm.lang', l); } catch {}
  location.reload();
}

const IDX = {ru: 0, uz: 1};
export function t(s) {
  if (lang === 'en' || s == null) return s;
  const raw = String(s).trim();
  if (!raw) return s;
  const key = raw.replace(/\s+/g, ' ');                   // templates wrap long texts over several lines
  const hit = D[key];
  if (hit) return String(s).replace(raw, hit[IDX[lang]]);
  for (const [re, ru, uz] of P) {
    const m = key.match(re);
    if (m) return String(s).replace(raw, (lang === 'ru' ? ru : uz)(m));
  }
  return s;
}

const ATTRS = ['title', 'aria-label', 'placeholder', 'alt'];
// answers already localized by the server, and anything the user typed, carry translate="no"
const skipped = n => { const el = n.nodeType === 1 ? n : n.parentElement; return !!(el && el.closest && el.closest('[translate="no"]')); };
function translateNode(n) {
  if (skipped(n)) return;
  if (n.nodeType === 3) {
    const v = t(n.nodeValue);
    if (v !== n.nodeValue) n.nodeValue = v;
    return;
  }
  if (n.nodeType !== 1 || n.tagName === 'SCRIPT' || n.tagName === 'STYLE' || n.tagName === 'PRE' || n.isContentEditable) return;
  if (n.tagName === 'TEXTAREA' || (n.tagName === 'INPUT' && n.type !== 'button')) { /* never touch user values */ }
  for (const a of ATTRS) if (n.hasAttribute && n.hasAttribute(a)) { const v = t(n.getAttribute(a)); if (v !== n.getAttribute(a)) n.setAttribute(a, v); }
  if (n.tagName === 'OPTION' || n.tagName === 'SELECT' || n.tagName === 'TEXTAREA') {
    if (n.tagName === 'OPTION') { const v = t(n.textContent); if (v !== n.textContent) n.textContent = v; }
    if (n.tagName !== 'OPTION') for (const c of n.children) translateNode(c);
    return;
  }
  for (const c of n.childNodes) translateNode(c);
}

export function startTranslation() {
  document.documentElement.lang = lang === 'uz' ? 'uz-Latn' : lang;
  if (lang === 'en') return;
  for (const [id, v] of Object.entries(HTML)) { const el = document.getElementById(id); if (el && v[lang]) el.innerHTML = v[lang]; }
  translateNode(document.body);
  document.title = t(document.title.split(' · ')[0]) + (document.title.includes(' · ') ? ' · Numenor' : '');
  new MutationObserver(ms => {
    for (const m of ms) {
      if (m.type === 'characterData') translateNode(m.target);
      else if (m.type === 'attributes') translateNode(m.target.nodeType === 1 ? m.target : m.target.parentNode);
      else m.addedNodes.forEach(translateNode);
    }
  }).observe(document.body, {subtree: true, childList: true, characterData: true, attributes: true, attributeFilter: ATTRS});
  const ot = Object.getOwnPropertyDescriptor(Document.prototype, 'title');
  if (ot) Object.defineProperty(document, 'title', {configurable: true, get: () => ot.get.call(document),
    set: v => { const [a, ...b] = String(v).split(' · '); ot.set.call(document, [t(a), ...b].join(' · ')); }});
}

/** A small language picker (<select>) for the login page and the account menu. */
export function languagePicker(id = 'lang') {
  return `<label class="sr-only" for="${id}">Language</label><select class="input sm" id="${id}" style="width:auto">
    ${LANGS.map(([k, n]) => `<option value="${k}" ${k === lang ? 'selected' : ''} lang="${k}">${n}</option>`).join('')}</select>`;
}
