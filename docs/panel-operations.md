# SwimTab Panel — защищённое развёртывание и эксплуатация

Адрес: **`panel.swimtab.ru`** — поддомен существующего `swimtab.ru`.
Система работает рядом с публичным SwimTab, не вместо него.

## Контур

- `panel-web`: Nginx отдаёт собранный Vue-интерфейс и пересылает `/api/`
  только на `panel-api` внутри внутренней Docker-сети. Контейнер **не монтирует
  ни публичные файлы соревнований, ни базу пользователей**.
- `panel-api`: FastAPI, SQLite (WAL), журнал и API, доступен только из сети
  `panel-internal`; каталог монтируется **только для чтения**, а FTP-дерево
  доступно для атомарной генерации файла `athletes.html` в каждой публикации.
  Для записи нужны права UID 10001 на директории; подробности в
  [руководстве «Мой старт»](athletes-page.md). Обычные протоколы Splash не переписываются.
- `private/panel-state/panel.sqlite3`: постоянная база (вне `data/`,
  `nginx/`, каталога FTP, образов и Git). Бэкап `private/panel-backups/`.
- `ftp`: прежний FTP-логин `FTP_USER`/`FTP_PASSWORD` из `.env` остаётся
  **без ограничений по операциям и путям в корне публикаций**, как и прежде.
  Новые FTP-пользователи работают по управляемым правилам ACL; их вход
  требует FTPS и включён только при наличии сертификата TLS.
- Конфигурация всех сервисов живёт в **одном `docker-compose.yml`**.

Обращение клиента: `https://panel.swimtab.ru` → Traefik (TLS) → Nginx →
FastAPI. Публичный `swimtab.ru` и `origin.swimtab.ru` остаются независимыми.
Адрес `panel.swimtab.ru` должен указывать на VPS `80.93.61.83`, где работает
Traefik. При смене VPS поменять запись (либо CNAME на `origin.swimtab.ru`).

## Предварительная проверка

1. Проверьте владельца DNS-зоны, резервные копии опубликованных данных, место
   на сервере и исправность старого FTP (`docker compose ps`).
2. Все локальные проверки должны пройти: frontend `npm run build`, frontend
   Playwright, backend pytest, FTP integration pytest, системные тесты
   пользователей и прав, CLI-проверка SQLite backup.
3. Проверьте `docker compose config --quiet` **без публикации секретов в логах**.
4. Создайте `private/panel-state` с правами `0700` и владельцем `10001:10001`
   (непривилегированный пользователь контейнера FastAPI). В SQLite **не хранятся
   открытые пароли**. Настройте резервное копирование до первого рабочего
   использования.
5. Логин и пароль основного администратора берутся **из уже существующих
   `FTP_USER` и `FTP_PASSWORD` в `.env`**. При старте backend сохраняет в
   SQLite только Argon2id-хеш. Дополнительного пароля или второго главного
   администратора не создаём. Саму `.env` не публикуем и не выводим в логи.
   Если эти общие FTP-реквизиты меняются, пересоздайте контейнеры
   `docker compose up -d --no-deps --force-recreate ftp panel-api` — обычный
   `docker compose restart` **не обновляет переменные окружения**.
   Предварительно убедитесь, что Splash использует новые значения.

## Запуск панели отдельно от FTP

```bash
cd /root/file-share-traefik
install -d -m 700 private/panel-state private/panel-backups
chown 10001:10001 private/panel-state
docker compose build panel-api panel-web
docker compose up -d --no-deps panel-api panel-web
docker compose ps
```

Отдельный маршрутизатор Traefik запрашивает сертификат на `panel.swimtab.ru`;
DNS-запись должна уже быть в публичном DNS. HTTP перенаправляется на HTTPS.
Не открывайте хостовый TCP/8000. При проблемах с Let’s Encrypt первым делом
проверяйте DNS, порт 443 и логи Traefik, а не ослабляйте авторизацию.

Проверять без раскрытия данных: `/api/health` должен отвечать на HTTPS,
неавторизованные `/api/users`, `/api/rules`, `/api/audit`, `/api/files` —
возвращать 401/403. HTTP не выдаёт защищённый API, а выполняет redirect.
Пароль и авторизационная cookie не должны попадать в HTML-страницы, JS-исходники
или HTTP-логи. Проверить cookie `Secure`, `HttpOnly`, `SameSite` и наличие
CSRF-проверки для POST/PATCH/DELETE.

## Включение управляемых FTP-аккаунтов (отдельный этап)

**Не делать одновременно с первым запуском панели.** Перед обновлением FTP
проверить новую учётную запись в отдельном тестовом корне и все пять
операций (`create`, `replace`, `mkdir`, `delete`, `rename`), запрет чужой серии,
серии «любой год», все серии, повторную передачу, отзыв доступа в процессе
загрузки и rollback. В том числе Splash `CWD`/`STOR` с отсутствующими папками.

```bash
cd /root/file-share-traefik
docker compose up -d --build --no-deps ftp
```

Сертификат для FTPS должен находиться в приватной папке `private/ftp-tls`.
Для managed users в `.env` требуется `FTP_TLS_CERTFILE=/tls/fullchain.pem`
и `FTP_TLS_KEYFILE=/tls/privkey.pem` (при отсутствии сертификата managed
логины закрыты, но старый FTP-логин продолжает работать).

Проверить отдельные FTP-логины и прежний общий логин, убедиться, что таблица
событий фиксирует разрешённые и запрещённые операции. Никаких тайных временных
«админских» логинов и глобального разрешения записи пользователям без правил.

Для рабочего FTPS используется сертификат **`panel.swimtab.ru`** из
`/opt/traefik/acme.json`. Новые FTPS-клиенты должны обращаться именно к
`panel.swimtab.ru` (порт 21, явный TLS/Explicit FTP over TLS, защищённый
канал данных `PROT P`), чтобы совпало имя в сертификате. Это не меняет
адрес веб-панели. Старый клиент Splash по-прежнему может использовать
незашифрованный FTP с главной учётной записью из `.env`.

Для первичной синхронизации:

```bash
cd /root/file-share-traefik
python3 scripts/sync-ftp-tls.py --acme /opt/traefik/acme.json \
  --domain panel.swimtab.ru --destination private/ftp-tls
# Убедиться, что FTP_TLS_CERTFILE и FTP_TLS_KEYFILE указаны в .env:
docker compose up -d --no-deps --force-recreate ftp
```

Скрипт проверяет срок (не менее семи дней), имя в SAN и соответствие
приватного ключа сертификату; файлы `0600`, каталог `0700`. Для последующих
обновлений предусмотрен ночной таймер в 04:20 по времени VPS:

```bash
sudo install -m 644 systemd/spaceweb-panel-ftps-renew.service /etc/systemd/system/
sudo install -m 644 systemd/spaceweb-panel-ftps-renew.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now spaceweb-panel-ftps-renew.timer
sudo systemctl start spaceweb-panel-ftps-renew.service
sudo systemctl status spaceweb-panel-ftps-renew.timer --no-pager
```

Если сертификат не изменился, FTP **не перезапускается**. Если изменился,
скрипт перезапускает **только FTP** для загрузки обновлённого ключа.
Текущие передачи при этом могут прерваться, поэтому окно выбрано ночным.
Пропущенная ночная проверка не запускается немедленно после дневной перезагрузки
сервера — следующая плановая проверка произойдёт ночью.
При ошибке получения/проверки сертификата старые файлы сохраняются и
перезапуск не выполняется; проверяйте журнал службы и состояние timer.

Проверка реального managed-аккаунта и ACL с удалением тестовых файлов:

```bash
docker cp scripts/panel-managed-ftps-smoke.py file-share-ftp:/tmp/panel-managed-ftps-smoke.py
docker exec file-share-ftp python /tmp/panel-managed-ftps-smoke.py
```

Скрипт временно создаёт изолированного FTP-пользователя и две уникальные
тестовые серии, проверяет TLS, операции, отрицательные ACL, отзыв прав и
wildcard-правила. Удаляет только созданные им аккаунт и каталоги; не
выводит пароли, cookie и закрытые ключи.

## Ежедневный бэкап SQLite

```bash
cd /root/file-share-traefik
python3 scripts/panel-backup.py \
  --database private/panel-state/panel.sqlite3 \
  --destination private/panel-backups \
  --retain-days 14
```

Используется SQLite backup API, а не `cp` открытого `.sqlite3`: WAL-транзакции
не теряются. Скрипт проверяет `PRAGMA quick_check`, пишет приватный
`0600` snapshot и удаляет **только собственные** бэкапы старше 14 суток.
Внешняя копия резервной папки нужна отдельно — локальный бэкап не спасает
от отказа диска VPS. Готовый `systemd/spaceweb-panel-backup.timer`
запускается ежедневно в 04:50 по времени VPS. После установки проверить
`systemctl list-timers spaceweb-panel-backup.timer` и `Result=success`
у `spaceweb-panel-backup.service`.

## Восстановление

1. Остановить `panel-api` и управляемую интеграцию FTP, исключить одновременную
   запись в БД. Публичный Nginx/Catalog могут работать независимо.
2. Сделать аварийную копию текущих `.sqlite3`, `.sqlite3-wal`, `.sqlite3-shm`;
   не смешивать snapshot с прежним WAL.
3. Восстановить проверенный `panel-YYYYMMDDTHHMMSSZ.sqlite3` как
   `private/panel-state/panel.sqlite3`, убедиться в закрытых разрешениях.
4. Запустить panel-api; проверить login/me, список пользователей и права.
   Затем при необходимости включить управляемый FTP.

## Принципы безопасного отката

- Публичный SwimTab не зависит от того, запущена ли админка. Чтобы остановить
  только панель, используйте `docker compose ... stop panel-api panel-web`.
- Настройки панели и FTP находятся в `docker-compose.yml`, но обновление FTP
  запускается отдельной командой только после проверки. Основную пару
  `FTP_USER`/`FTP_PASSWORD` нельзя удалять или случайно изменять через панель.
- Нельзя добавлять `/state`, приватную БД и журналы в корень опубликованных
  HTML. Пробрасывать наружу только статический Vue и API через Nginx.
- Все права на запись проверяются сервером перед фактической операцией.
  Клиентский Vue (и его демонстрационные данные) никогда не считается
  источником разрешений.
