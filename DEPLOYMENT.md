# Подключение Pro к Vercel

Код подготовлен для Python 3.12, FastAPI + отдельной Node.js-функции Blob.
Локально остаётся JSON и ручная загрузка до 500 МиБ. На сайте — Postgres,
приватный Blob, Dropbox и лимит 400 МиБ. Все записи ограничены 10 минутами.

## 1. Подключить GitHub

1. В Vercel нажмите Add New → Project → Import Git Repository.
2. Выберите `kuraginilia/meeting-analyzer`, подтвердите доступ GitHub App.
3. Root Directory оставьте корнем репозитория (не родительская папка lite).
4. Выберите FastAPI. Ветка `main` — Production, `feature/cloud-import` — Preview.
5. В Settings → Functions включите Fluid Compute. Код задаёт maxDuration=300.
6. Первый автоматический деплой без БД может завершиться ошибкой миграции.
   После следующих шагов создайте новый Preview для feature/cloud-import.

## 2. Подключить Neon

1. В проекте откройте Storage → Create Database / Marketplace → Neon.
2. Выберите Free, если доступен, и регион рядом с функциями Vercel.
3. Подключите базу к Production и Preview.
4. Включите Create database branch for deployment → Preview.
5. Проверьте, что интеграция добавила `DATABASE_URL` (pooled) и
   `DATABASE_URL_UNPOOLED` (direct). Значения никому не отправляйте.

Миграция `001_initial.sql` идемпотентна и выполняется build-командой для конкретной
БД окружения. Preview должен использовать свою ветку Neon. Существующие локальные
JSON автоматически в облачную базу не переносятся и остаются на вашем компьютере.

## 3. Подключить Blob

1. Storage → Create Database / Store → Blob.
2. Выберите **Private**, подключите к проекту для Preview и Production.
3. Проверьте наличие `BLOB_READ_WRITE_TOKEN` в переменных соответствующих окружений.
4. Для Preview и Production предпочтительны отдельные хранилища/токены:
   очистка одной среды не должна затрагивать файлы другой.

Файл идёт из браузера прямо в Blob. Небольшая Node.js-функция выдаёт ограниченный
токен только после проверки Python-сессии и конкретной задачи. Python подтверждает
наличие объекта самостоятельно. Callback Blob никогда не запускает AI.

## 4. Добавить переменные

В Settings → Environment Variables, отдельно Preview и Production:

| Переменная | Значение |
|---|---|
| `OPENAI_API_KEY` | Ваш серверный ключ OpenAI |
| `APP_ACCESS_CODE` | Непустой код доступа; рекомендуется случайный код 24+ символа |
| `DAILY_ANALYSIS_LIMIT` | `10` (можно от 1 до 100) |
| `CRON_SECRET` | Другой случайный секрет, минимум 24 символа |
| `DATABASE_URL`, `DATABASE_URL_UNPOOLED` | Установлены интеграцией Neon |
| `BLOB_READ_WRITE_TOKEN` | Установлен интеграцией Blob |

`VERCEL` и адреса деплоя Vercel выставляет автоматически. Не добавляйте `VERCEL=1`
в локальный `.env`: локально вход не требуется и используется JSON.
Код доступа отправляется только на сервер, выдаётся HttpOnly/Secure/SameSite cookie
на 12 часов. Смена кода немедленно делает старые cookie недействительными.
Пользователи с общим кодом видят одну общую историю встреч.

Если Preview закрыт Deployment Protection, серверный запрос Node → Python также
должен пройти защиту. В Settings → Deployment Protection → Protection Bypass for
Automation создайте секрет для Preview; используйте `VERCEL_AUTOMATION_BYPASS_SECRET`.
В браузер этот секрет не передаётся. Для проверяющего выдайте штатный доступ к
Preview либо проверяйте после публикации Production с нашим APP_ACCESS_CODE.

## 5. Preview и приёмка

1. Запустите новый Preview для последнего коммита `feature/cloud-import`.
2. В Build Logs проверьте сборку браузерного Blob-модуля и миграцию Postgres.
3. Откройте `/api/health`, затем сайт и введите код доступа.
4. Проверьте маленькую ручную загрузку и файл больше 4,5 МБ; должны работать
   Node-маршрут `/api/blob-token`, приватный Blob и Python `/run`.
5. Импортируйте предоставленную контрольную Dropbox-ссылку. Секреты и временные
   адреса скачивания в логи не копируйте. Проверьте ffmpeg и длительность.
6. Повторите ссылку с другими `st`/`dl`: готовый результат предлагается без
   скачивания. «Проверить обновление» скачивает и сравнивает SHA-256.
7. Проверьте закрытую ссылку, папку, неверный файл, состояния, обновление страницы.
8. На отдельной тестовой ветке БД установите дневной лимит 1 и убедитесь, что
   вторая новая запись не вызывает OpenAI, а готовая встреча остаётся доступной.
9. Проверьте удаление Blob после успеха/ошибки; в Production ежедневный cron
   `/api/cleanup` убирает просроченные незавершённые загрузки. В Preview cron
   автоматически не запускается: очистку проверяем авторизованным серверным запросом.

Дневной лимит считается по UTC, атомарно в БД, непосредственно перед первым
AI-запросом. Неудачная попытка после резервирования тоже расходует лимит, поскольку
списание у провайдера может уже произойти. Дубли и отклонённые медиа лимит не расходуют.
У задачи общий бюджет 270 секунд, загрузка ограничена 90 секундами. Если вкладка
закрыта, автоматическое продолжение не гарантируется. Платных автоповторов нет.

## GitHub и выпуск

PR из `feature/cloud-import` в `main`, без force push. В Settings → Branches /
Rulesets защитите main: Require pull request, Require status checks to pass,
запрет force push. Выберите CI-проверки Python, Postgres и Blob после первого запуска.
Сначала зелёный CI и проверенный Preview, затем разрешённый merge и Production smoke.
До завершения Preview-приёмки PR остаётся Draft, main продолжает содержать сданный Lite.

Документация: [Dropbox shared links](https://help.dropbox.com/share/force-download),
[Vercel limits](https://vercel.com/docs/functions/limitations),
[Neon integration](https://neon.com/docs/guides/vercel-managed-integration),
[Blob client uploads](https://vercel.com/docs/vercel-blob/client-upload).
