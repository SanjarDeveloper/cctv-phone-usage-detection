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
  'Verified awareness of': ['Проверенная картина того,', 'Ish joyida'], 'what happens': ['что происходит', 'nima bo‘layotganini'],
  'on the floor.': ['в офисе.', 'tasdiqlangan holda biling.'],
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
  'Only a single snapshot is stored for each incident. Video recordings and identities are not kept by this system.':
    ['Для каждого инцидента хранится только один снимок. Видеозаписи и личности система не хранит.',
     'Har bir hodisa uchun faqat bitta surat saqlanadi. Tizim video yozuvlar va shaxslarni saqlamaydi.'],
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
};

const P = [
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
  const key = String(s).trim();
  if (!key) return s;
  const hit = D[key];
  if (hit) return String(s).replace(key, hit[IDX[lang]]);
  for (const [re, ru, uz] of P) {
    const m = key.match(re);
    if (m) return String(s).replace(key, (lang === 'ru' ? ru : uz)(m));
  }
  return s;
}

const ATTRS = ['title', 'aria-label', 'placeholder', 'alt'];
function translateNode(n) {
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
