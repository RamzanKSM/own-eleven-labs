# Лиман · студия голоса (`server/`)

Сайт `https://voice.rmzn.net`: вход по паролю или приглашению, голоса, быстрая озвучка, проекты из реплик с версиями и сборкой записи, словарь произношений, история, очередь, состояние домашнего ПК и ассистент на моделях OpenAI через подписку Codex. Синтез выполняет Windows-узел по [контракту](../docs/WORKER_CONTRACT.md).

## Устройство

```text
Браузер ──HTTPS──▶ Caddy ──▶ 127.0.0.1:8795  uvicorn + FastAPI (docker compose или systemd --user)
                                    ├─ SQLite (WAL): люди, голоса, проекты, очередь, история
                                    ├─ audio/: образцы, части, версии, сборки (WAV PCM16)
                                    └─ codex app-server (stdio, по запросу; останавливается после 10 мин простоя)
Windows-узел ──HTTPS──▶ /api/worker/v1  (опрос заданий, загрузка WAV)
```

| Модуль | Что в нём |
|---|---|
| `studio/core.py` | очередь, аренды, приём результатов, склейка частей, хранилище, чистка, резервные копии |
| `studio/routes_worker.py` | API для ПК: контракт v1 |
| `studio/routes_auth.py` | вход, приглашения, люди, токены ПК |
| `studio/routes_studio.py` | голоса, быстрая озвучка, история, версии, словарь |
| `studio/routes_projects.py` | проекты, реплики, сборка, доступ, ассистент |
| `studio/codex.py` | клиент `codex app-server` |
| `studio/presets.py` | готовые голоса по описанию |
| `studio/static/` | интерфейс: один HTML, JS без сборки, CSS |
| `tools/manage.py` | первый администратор, ссылки-приглашения, токены ПК |
| `tools/mock_worker.py` | имитация Windows-узла для проверки без ПК |

Правила, о которых стоит знать:

- **Длинный текст.** VPS режет его на части до 400 символов и после синтеза склеивает с паузой 220 мс. Все части одной записи получают один `seed`.
- **Новая версия реплики** получает случайный `seed` и автоматически становится выбранной. Вернуть прежнюю версию можно в один клик.
- **Подача и голос по описанию** передаются модели как свободный текст `instruct`: сначала описание голоса, затем подача.
- **Словарь** применяется к тексту до отправки на ПК. Сначала берутся записи проекта, затем личные записи. Замена идёт целыми словами, без учёта регистра.
- **Хранение.** Общий лимит 3 ГБ. Пробы и невыбранные версии реплик удаляются через 30 дней, если версия не отмечена звёздочкой. Готовые записи не удаляются.
- **Образцы голосов.** Главная копия лежит на VPS, ПК держит кэш по sha256. Запись с микрофона браузер сам кодирует в WAV, поэтому работает и без ffmpeg. Загрузка MP3/M4A и скачивание MP3 требуют ffmpeg (в Docker-образе он есть).
- **Голос по описанию** VoxCPM2 каждый раз сочиняет заново, поэтому при одинаковых настройках может выйти другой человек. Так бывает даже между частями одной длинной записи. Кнопка «Закрепить голос» под записью (от 3 секунд) делает из неё голос-образец с точной расшифровкой: дальше голос клонируется с этой записи и звучит одинаково. Если запись длинная, берётся её первая часть.
- **Готовые голоса.** При первом запуске студия создаёт 10 общих голосов по описанию: «Рассказчик», «Ведущая», «Шёпот» и другие. Их видят все, менять и удалять может только администратор. Удалённый готовый голос не возвращается после перезапуска.
- **Администратор** видит все голоса, проекты и записи. «История» у администратора по умолчанию показывает всех участников и сама подгружает новые записи, когда очередь меняется. Справа от заголовка можно выбрать «Мои записи» или одного человека, выбор запоминается. Чужие проекты открываются только для прослушивания и скачивания.
- **Защита простая.** Вход по паролю (от 6 символов), cookie сессии на 30 дней, ограничение частоты неудачных входов. ПК входит по своему токену.

## Docker compose (основной способ)

Из корня репозитория:

```sh
cp .env.example .env        # адрес сайта, логин и пароль первого администратора
docker compose up -d --build
docker compose ps           # статус healthy через ~15 с
curl -s http://127.0.0.1:8795/healthz
```

- Образ `server/Dockerfile`: Python 3.12, ffmpeg и Codex CLI 0.174.0 с github.com/openai/codex (sha256 сверяется при сборке; только x86_64).
- Порт публикуется на `127.0.0.1:8795` (`STUDIO_BIND`, `STUDIO_PORT` в `.env`). HTTPS даёт обратный прокси хоста, например блок из `deploy/Caddyfile.voice`.
- Данные в именованных томах: `studio-data` (база, голоса, записи, 7 ежедневных копий базы) и `codex-home` (вход Codex).
- Первый запуск создаёт администратора из `STUDIO_ADMIN_LOGIN` / `STUDIO_ADMIN_PASSWORD`, если в базе ещё нет людей. Потом эти переменные ни на что не влияют.

Обычные действия:

```sh
git pull && docker compose up -d --build                      # обновление
docker compose logs -f --tail 100 studio                      # журнал
docker compose exec -it studio codex login --device-auth      # вход в Codex, один раз
docker compose exec studio python -m tools.manage worker --name home-pc   # токен ПК (или в интерфейсе «ПК»)
docker compose exec studio python -m tools.manage backup      # внеочередная копия базы
docker compose down                                           # остановить; тома остаются
```

Резервная копия томов на хост:

```sh
docker run --rm -v own-eleven-labs_studio-data:/data -v "$PWD":/out alpine tar czf /out/studio-data.tgz -C /data .
```

## Без Docker: systemd --user

Запасной вариант. До 2026-12-08 студия так работала на `rmzn.net`, теперь там `docker compose`. Не запускайте оба сразу: они занимают один порт 8795.

| Путь | Что |
|---|---|
| `~/.local/share/own-eleven-labs/app` | рабочая копия репозитория, из неё работает сервис |
| `~/.local/share/own-eleven-labs/venv` | Python 3.12 и зависимости |
| `~/.local/share/own-eleven-labs/data` | `studio.db`, `audio/`, `backups/` (7 ежедневных копий базы) |
| `~/.local/share/own-eleven-labs/codex-home` | вход Codex (`auth.json`) и `config.toml`, доступ 700 |
| `~/.local/share/own-eleven-labs/bin/codex` | Codex CLI 0.174.0 с github.com/openai/codex (sha256 сверен) |
| `~/.config/own-eleven-labs/env` | настройки, см. `deploy/env.example` |
| `~/.config/systemd/user/own-eleven-labs.service` | копия `deploy/own-eleven-labs.service` |

Запуск, остановка, обновление:

```sh
systemctl --user status own-eleven-labs
systemctl --user restart own-eleven-labs
systemctl --user stop own-eleven-labs
journalctl --user -u own-eleven-labs -n 100 --no-pager
curl -s http://127.0.0.1:8795/healthz
~/.local/share/own-eleven-labs/app/server/deploy/deploy.sh   # git pull + зависимости + перезапуск + проверка
```

Первая установка:

```sh
python3 -m venv ~/.local/share/own-eleven-labs/venv
~/.local/share/own-eleven-labs/venv/bin/pip install -r server/requirements.txt
git clone git@github.com:RamzanKSM/own-eleven-labs.git ~/.local/share/own-eleven-labs/app
install -D -m 600 server/deploy/env.example ~/.config/own-eleven-labs/env
install -D -m 644 server/deploy/own-eleven-labs.service ~/.config/systemd/user/own-eleven-labs.service
systemctl --user daemon-reload && systemctl --user enable --now own-eleven-labs
```

Шаги с правами root (их выполняет владелец):

- DNS-запись `voice.rmzn.net` → `5.231.118.126`;
- блок из `deploy/Caddyfile.voice` в Caddyfile;
- `apt-get install ffmpeg`.

Люди и ПК из командной строки (из `~/.local/share/own-eleven-labs/app/server` с переменными из `~/.config/own-eleven-labs/env`):

```sh
set -a; . ~/.config/own-eleven-labs/env; set +a
PY=~/.local/share/own-eleven-labs/venv/bin/python
$PY -m tools.manage create-admin --login ramzan --name "Рамзан"   # печатает одноразовую ссылку на 7 дней
$PY -m tools.manage invite --login ramzan                         # новая ссылка, она же сброс пароля
$PY -m tools.manage worker --name home-pc                         # токен для Windows-узла
```

## Люди и ПК в интерфейсе

- «Люди» → «Добавить человека»: логин, имя и пароль. Если пароль не задан, студия даст ссылку-приглашение на 7 дней.
- «Задать пароль» меняет пароль человеку сразу. «Ссылка для сброса пароля» даёт новую ссылку.
- «ПК» — токены для Windows-узла. Токен показывается один раз.

## Codex

Вход в подписку выполняется один раз:

```sh
docker compose exec -it studio codex login --device-auth      # в Docker
CODEX_HOME=~/.local/share/own-eleven-labs/codex-home ~/.local/share/own-eleven-labs/bin/codex login --device-auth   # без Docker
```

Откройте показанную ссылку, введите код и подтвердите вход нужным аккаунтом ChatGPT. Перезапуск сервиса не нужен.

Как работает модель:

- Модель и уровень размышлений выбирает только администратор, выбор действует для всех. Выбрать можно в панели «Ассистент» любого проекта или на странице «Люди и сервер». Остальные видят выбранную модель подписью. Пока администратор ничего не выбрал, берётся `STUDIO_CODEX_MODEL` / `STUDIO_CODEX_EFFORT` из `.env`, а если их нет — модель Codex по умолчанию.
- Модель видит только то, что студия передаёт в сообщении: реплики, голоса и словарь проекта.
- Песочница read-only, сеть и файлы закрыты профилем `studio` в `config.toml`. Запросы на действия клиент отклоняет.
- Ответ — JSON со списком предложенных правок. Изменения вносятся, только когда человек их применит.

Владелец принял риск: OpenAI не разрешает встроенный вход App Server для сервисов, размещённых в сети. Проект некоммерческий.

## Диагностика

| Признак | Где смотреть |
|---|---|
| «ПК выключен», хотя ПК включён | «ПК» → «Последняя связь». Журнал Windows-узла. Отозван ли токен |
| Задание висит «в работе» | Аренда истекает через 60 с без heartbeat, задание возвращается в очередь; после трёх попыток оно неудачное |
| `ffmpeg не установлен` | `which ffmpeg`. Без него работают WAV-образцы и запись с микрофона, но не MP3 |
| Ассистент «недоступен» | `docker compose exec studio codex login status` (без Docker: `CODEX_HOME=… codex login status`), журнал (`studio.codex`) |
| Хранилище заполнено | «Люди и сервер» → «Хранилище» → «Очистить сейчас», затем удалить старые записи |

## Разработка и тесты

```sh
cd server
~/.local/share/own-eleven-labs/venv/bin/pip install -r requirements-dev.txt
~/.local/share/own-eleven-labs/venv/bin/python -m pytest
```

Локальный экземпляр с отдельными данными:

```sh
STUDIO_DATA_DIR=/tmp/oel STUDIO_COOKIE_SECURE=false STUDIO_BASE_URL=http://127.0.0.1:8796 \
  ~/.local/share/own-eleven-labs/venv/bin/uvicorn studio.app:app_factory --factory --port 8796
STUDIO_WORKER_TOKEN=… python -m tools.mock_worker --base-url http://127.0.0.1:8796
```
