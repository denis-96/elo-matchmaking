# Система подсчёта рейтинга Эло и сезонного матчмейкинга (`elo-matchmaking`)

Реляционная база данных на **PostgreSQL 16** и прототип серверного приложения на **Python 3.12 / FastAPI / psycopg3** для управления рейтингами игроков по системе Эло, сезонным календарём, очередью подбора соперников (matchmaking) и неизменяемым журналом аудита рейтинговых начислений.

Полная пояснительная записка по проекту (описание предметной области, функциональные и нефункциональные требования, ER-диаграмма, формализация ФЗ/МЗ, нормализация до BCNF/4NF, DDL/DML, транзакции, приложение по работе с AI и разбор спорных архитектурных решений) приведена в файле **[`docs/report.md`](docs/report.md)**.

---

## Ключевые возможности архитектуры

- **Единый сезонный календарь и мультидисциплинарность**: поддержка нескольких игровых дисциплин (`games`) с индивидуальными параметрами формулы Эло (`default_rating`, `min_rating`, `k_factor_standard`, `k_factor_calibration`, `calibration_matches`, `allow_draws`) в рамках общего глобального расписания сезонов (`seasons`).
- **Масштабируемость от `1v1` к `NvN`**: модель участия в матче реализована через отношение `match_participants (match_id, player_id, side, outcome)` с проверкой квоты `team_size`, что исключает зашитые столбцы `player1_id / player2_id` и позволяет расширять систему на командные дисциплины без миграции схемы.
- **Конкурентный матчмейкинг без гонок**: подбор совместимых соперников в `matchmaking_queue` использует пессимистическую блокировку `SELECT ... FOR UPDATE SKIP LOCKED` и частичные индексы `WHERE status = 'waiting'`, исключая двойное назначение одного игрока в два матча при параллельных воркерах.
- **Защита от взаимных блокировок (Deadlock-free Match Completion)**: транзакция завершения матча блокирует карточки `player_ratings` участников строго в детерминированном порядке `ORDER BY player_id ASC FOR UPDATE`.
- **Строгий аудит, сквозная целостность и неизменяемость истории**: составные внешние ключи гарантируют сквозное совпадение `(game_id, season_id)` между матчем, очередью и историей; отложенный триггер-ограничение `trg_matches_completed_consistency` (`DEFERRABLE INITIALLY DEFERRED`) проверяет полноту составов `2 * team_size`, запрет ничьих (`allow_draws`) и симметрию исходов при завершении матча, а триггеры PostgreSQL защищают завершённые матчи (`matches`, `match_participants`) и журнал `rating_history` (`append-only`) от `UPDATE` и `DELETE`.
- **Динамическая ранговая классификация и защита аккаунтов**: ранговые дивизионы (`rank_tiers`: Bronze — Grandmaster) защищены PL/pgSQL-триггером от пересечения числовых диапазонов без внешних расширений СУБД и безопасно (`LEFT JOIN`) сопоставляются с игроками в представлении `v_season_leaderboard` с расчётом `DENSE_RANK()`; учётные записи игроков защищены регистронезависимыми уникальными индексами `LOWER(username)` и `LOWER(email)`.

---

## Структура репозитория

```text
elo-matchmaking/
├── sql/
│   ├── 01_schema.sql          # DDL: таблицы, ключи, CHECK, частичные индексы, PL/pgSQL-триггеры и VIEW
│   ├── 02_seed.sql            # Тестовое наполнение (игры, сезоны, ранги, 12 игроков, матчи, история, очередь)
│   └── 03_queries.sql         # DML: операционные CRUD-запросы и сложные аналитические выборки
├── app/
│   ├── __init__.py
│   ├── db.py                  # Подключение к PostgreSQL (psycopg3, управление транзакциями)
│   ├── elo.py                 # Чистая реализация формулы Эло (калибровка, ничьи, порог min_rating)
│   ├── service.py             # Бизнес-логика и транзакции (SKIP LOCKED, завершение матча, лидерборд)
│   ├── main.py                # REST API прототип на FastAPI
│   └── simulate.py            # CLI-симулятор серии матчей и матчмейкинга
├── tests/
│   └── test_elo_and_db.py     # Модульные, интеграционные и многопоточные тесты (pytest)
├── docs/
│   └── report.md              # Полный отчёт и пояснительная записка по проекту БД
├── scripts/
│   └── verify_local.ps1       # Скрипт воспроизводимой локальной проверки на Windows
├── docker-compose.yml         # Конфигурация контейнера PostgreSQL 16 с автоинициализацией SQL
├── requirements.txt           # Зависимости Python-окружения
└── README.md                  # Описание репозитория и инструкция по запуску
```

---

## Быстрый старт

### Вариант 1. Запуск СУБД через Docker Compose (рекомендуемый)

1. Поднимите контейнер PostgreSQL 16 (скрипты `01_schema.sql` и `02_seed.sql` автоматически выполнятся при инициализации кластера из `/docker-entrypoint-initdb.d/`):
   ```bash
   docker compose up -d
   ```
2. Проверьте выполнение демонстрационных операционных и аналитических запросов:
   ```bash
   docker exec -i $(docker compose ps -q) psql -U postgres -d elo_matchmaking -v ON_ERROR_STOP=1 < sql/03_queries.sql
   ```
3. Установите зависимости Python 3.12 и задайте строку подключения:
   ```bash
   python -m venv .venv
   # Windows PowerShell:
   .\.venv\Scripts\Activate.ps1
   # Linux / macOS:
   # source .venv/bin/activate

   pip install -r requirements.txt
   # По умолчанию используется postgresql://postgres:postgres@127.0.0.1:5432/elo_matchmaking
   ```

### Вариант 2. Локальный запуск на Windows без Docker

Если используется локальный экземпляр PostgreSQL 16, выполните последовательно инициализацию схемы и наполнения через `psql`, либо воспользуйтесь готовым скриптом проверки:

```powershell
psql -h 127.0.0.1 -p 5432 -U postgres -c "CREATE DATABASE elo_matchmaking;"
psql -h 127.0.0.1 -p 5432 -U postgres -d elo_matchmaking -v ON_ERROR_STOP=1 -f sql/01_schema.sql
psql -h 127.0.0.1 -p 5432 -U postgres -d elo_matchmaking -v ON_ERROR_STOP=1 -f sql/02_seed.sql
psql -h 127.0.0.1 -p 5432 -U postgres -d elo_matchmaking -v ON_ERROR_STOP=1 -f sql/03_queries.sql
```

Для полностью автоматизированного локального прогона (пересоздание БД на PostgreSQL 16 + выполнение всех 3 SQL-скриптов с `ON_ERROR_STOP=1` + `pytest -v` + CLI-симуляция) предусмотрен скрипт [`scripts/verify_local.ps1`](scripts/verify_local.ps1):

```powershell
powershell -ExecutionPolicy Bypass -File scripts/verify_local.ps1
```

> **Статус живой верификации (PostgreSQL 16.8 + Python 3.12.10)**: все скрипты `sql/01_schema.sql`, `sql/02_seed.sql` и `sql/03_queries.sql` выполняются с кодом `0`; автоматический тестовый набор `pytest -v` проходит полностью (**`10 passed`**); симулятор `python -m app.simulate` успешно проводит 20 соревновательных матчей `1v1` в активном сезоне `'Season 2 - Rise'` с верификацией лидербордов.

---

## Запуск прототипа API, симулятора и тестов

### 1. Прогон автоматических тестов (`pytest`)

Тестовый набор проверяет математику Эло (калибровочный и стандартный K-фактор, ничьи, нижний порог рейтинга), атомарность транзакций, срабатывание триггеров неизменяемости, частичные уникальные индексы и многопоточный конкурентный матчмейкинг (`ThreadPoolExecutor` + `SKIP LOCKED`):

```bash
pytest -v
```

### 2. CLI-симуляция игрового сезона

Скрипт создаёт/использует игроков, проводит серию подборов в очереди и завершений 1v1-матчей в различных дисциплинах и выводит актуальный сезонный лидерборд:

```bash
python -m app.simulate
```

### 3. Запуск REST API сервера (`FastAPI`)

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

Интерактивная документация OpenAPI (Swagger UI) доступна по адресу `http://127.0.0.1:8000/docs`. Основные эндпоинты прототипа:

| Метод и маршрут | Назначение |
| :--- | :--- |
| `GET /health` | Проверка работоспособности сервиса и соединения с PostgreSQL |
| `POST /players` | Регистрация нового игрока |
| `POST /queue` | Постановка игрока в очередь матчмейкинга активного сезона |
| `POST /matchmaking/run` | Атомарный запуск воркера подбора пары (`FOR UPDATE SKIP LOCKED`) |
| `POST /matches/manual` | Регистрация кастомного/турнирного матча доверенным сервисом |
| `POST /matches/{match_id}/complete` | Завершение матча, пересчёт Эло и запись в `rating_history` |
| `GET /leaderboard/{game_code}` | Получение сезонной таблицы лидеров с рангами (`v_season_leaderboard`) |
