import streamlit as st
import sqlite3
import json
import requests
import time
import random
import re
from duckduckgo_search import DDGS
from bs4 import BeautifulSoup
import cloudscraper


# ============================================================
# БАЗА ДАННЫХ
# ============================================================
def init_db():
    """Инициализация БД с миграцией (на случай старой схемы)."""
    conn = sqlite3.connect('suppliers.db')
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS suppliers
                 (id INTEGER PRIMARY KEY, name TEXT, category TEXT, region TEXT, 
                  min_order TEXT, price TEXT, contacts TEXT, certificates TEXT, 
                  website TEXT, source_url TEXT, notes TEXT, full_description TEXT)''')

    # Миграция: добавляем недостающие колонки, если их нет
    c.execute("PRAGMA table_info(suppliers)")
    existing_columns = [col[1] for col in c.fetchall()]

    new_columns = {
        'website': 'TEXT',
        'source_url': 'TEXT',
        'notes': 'TEXT',
        'full_description': 'TEXT'
    }

    for col_name, col_type in new_columns.items():
        if col_name not in existing_columns:
            c.execute(f"ALTER TABLE suppliers ADD COLUMN {col_name} {col_type}")

    conn.commit()
    return conn


# ============================================================
# AI (OLLAMA)
# ============================================================
def ask_ollama(prompt, use_json=False):
    """Универсальная функция для работы с локальной LLM через Ollama."""
    try:
        payload = {
            "model": "qwen2.5",
            "prompt": prompt,
            "stream": False
        }
        if use_json:
            payload["format"] = "json"

        response = requests.post('http://localhost:11434/api/generate',
                                 json=payload, timeout=180)
        response.raise_for_status()
        result = response.json()

        if use_json:
            parsed = json.loads(result['response'])
            # Проверяем, что результат — словарь, а не булево значение
            if isinstance(parsed, dict):
                return parsed
            return None
        return result['response']
    except json.JSONDecodeError:
        st.error("AI вернул невалидный JSON. Попробуйте ещё раз.")
        return None
    except Exception as e:
        st.error(f"Ошибка Ollama: {e}. Убедитесь, что Ollama запущен (`ollama run qwen2.5`).")
        return None


# ============================================================
# ПОИСК В ИНТЕРНЕТЕ
# ============================================================
def search_internet(query, max_results=10):
    """Поиск в интернете через DuckDuckGo."""
    try:
        with DDGS() as ddgs:
            results = list(ddgs.text(query, region="ru-ru", max_results=max_results))
        return results
    except Exception as e:
        st.error(f"Ошибка поиска: {e}")
        return []


# ============================================================
# ПАРСИНГ САЙТОВ (с обходом защиты через cloudscraper)
# ============================================================
def scrape_website(url):
    """Усиленный парсинг сайтов с обходом Cloudflare и базовых антиботов."""
    try:
        # Создаём scraper, имитирующий реальный браузер
        scraper = cloudscraper.create_scraper(
            browser={
                'browser': 'chrome',
                'platform': 'windows',
                'desktop': True
            }
        )

        resp = scraper.get(url, timeout=15)
        resp.raise_for_status()

        # Проверяем, не вернулась ли страница капчи/блокировки
        lower_text = resp.text.lower()
        if "captcha" in lower_text or "robot" in lower_text or "доступ запрещён" in lower_text:
            return None

        soup = BeautifulSoup(resp.text, 'lxml')

        # Убираем мусорные элементы
        for tag in soup(['script', 'style', 'nav', 'footer', 'header',
                         'aside', 'iframe', 'noscript', 'svg', 'form']):
            tag.decompose()

        # Извлекаем текст
        text = soup.get_text(separator=' ', strip=True)
        text = re.sub(r'\s+', ' ', text)

        return text[:5000]  # Ограничиваем до 5000 символов для AI

    except requests.exceptions.HTTPError as e:
        if e.response.status_code == 403:
            st.warning(f"⚠️ Сайт {url} заблокировал доступ (403)")
        return None
    except Exception as e:
        return None


# ============================================================
# AI-ФУНКЦИИ
# ============================================================
def ai_extract_suppliers(search_results, scraped_data, user_query):
    """AI анализирует результаты поиска + парсинг и извлекает поставщиков."""

    context = ""

    # Результаты поиска
    for i, r in enumerate(search_results):
        context += f"\n--- Результат поиска {i + 1} ---\n"
        context += f"Заголовок: {r.get('title', 'N/A')}\n"
        context += f"URL: {r.get('href', 'N/A')}\n"
        context += f"Описание: {r.get('body', 'N/A')}\n"

    # Данные с парсинга
    if scraped_data:
        context += "\n\n=== ДАННЫЕ С САЙТОВ (глубокий парсинг) ===\n"
        for url, text in scraped_data.items():
            context += f"\n--- Сайт: {url} ---\n"
            context += text[:2000] + "...\n"

    prompt = f"""
    Ты - AI-ассистент по поиску поставщиков продуктов питания в России.

    Запрос пользователя: "{user_query}"

    Вот результаты поиска из интернета и данные с сайтов поставщиков:
    {context}

    Твоя задача:
    1. Проанализируй ВСЕ данные (и сниппеты поиска, и тексты с сайтов).
    2. Выбери 3-4 наиболее релевантных поставщика (реальные компании).
    3. Извлеки МАКСИМУМ информации из текстов.
    4. Если информации нет — пиши "Не указано", но НЕ выдумывай данные.
    5. Приоритет: данные с сайтов важнее, чем сниппеты поиска.

    Верни СТРОГО валидный JSON в формате:
    {{
      "search_summary": "Краткое резюме поиска (2-3 предложения)",
      "suppliers": [
        {{
          "name": "Название компании",
          "category": "Категория товаров (конкретно, например: мука пшеничная)",
          "region": "Город/регион (если указан)",
          "min_order": "Минимальный заказ (если указан)",
          "price": "Примерная цена (если указана, с единицей измерения)",
          "contacts": "Телефон, email (если указаны)",
          "certificates": "Сертификаты, документы (ГОСТ, Халяль, ISO и т.д.)",
          "website": "Сайт компании",
          "source_url": "URL откуда взята основная информация",
          "notes": "Дополнительные заметки: условия доставки, оплаты, особенности",
          "full_description": "Краткое описание компании (2-3 предложения)"
        }}
      ]
    }}

    ВАЖНО: 
    - Верни максимум 4 поставщика
    - Только реальные данные из текста
    - Не выдумывай
    """
    return ask_ollama(prompt, use_json=True)


def ai_audit_supplier(supplier):
    """AI-аудит карточки поставщика."""
    prompt = f"""
    Проанализируй карточку поставщика:
    - Название: {supplier[1]}
    - Категория: {supplier[2]}
    - Регион: {supplier[3]}
    - Мин. заказ: {supplier[4]}
    - Цена: {supplier[5]}
    - Контакты: {supplier[6]}
    - Сертификаты: {supplier[7]}
    - Сайт: {supplier[8]}
    - Заметки: {supplier[10]}
    - Описание: {supplier[11]}

    Верни СТРОГО валидный JSON-объект (не булево значение, не текст):
    {{
      "completeness_score": число от 1 до 10,
      "missing_info": ["чего не хватает для принятия решения"],
      "questions_to_ask": ["3-5 важных вопросов поставщику"],
      "risk_notes": ["возможные риски или на что обратить внимание"],
      "recommendation": "Краткая рекомендация: подходит ли этот поставщик и для каких задач"
    }}

    ВАЖНО: Верни именно JSON-объект, начинающийся с {{ и заканчивающийся }}
    """
    return ask_ollama(prompt, use_json=True)


# ============================================================
# ИНТЕРФЕЙС STREAMLIT
# ============================================================
st.set_page_config(page_title="FoodSupplier AI Scout", layout="wide", page_icon="🍏")
st.title("🍏 FoodSupplier AI Scout")
st.markdown("AI-сервис для поиска поставщиков продуктов питания **в интернете** с глубоким парсингом сайтов.")

conn = init_db()

# ===== ГЛАВНАЯ ФУНКЦИЯ: ПОИСК В ИНТЕРНЕТЕ =====
st.header("🌐 Поиск поставщиков в интернете")
st.caption("AI найдёт реальных поставщиков, проанализирует их сайты и сохранит 3-4 лучших варианта в базу.")

search_query = st.text_input(
    "Что ищем?",
    placeholder="Например: поставщик муки оптом Москва, поставщик молочной продукции Краснодарский край",
    key="main_search"
)

col_s1, col_s2 = st.columns([1, 4])
with col_s1:
    search_btn = st.button("🔍 Искать в интернете", type="primary", use_container_width=True)

if search_btn and search_query:
    progress = st.progress(0, text="Ищу в интернете...")

    # Шаг 1: Поиск в DuckDuckGo
    raw_results = search_internet(search_query + " поставщик продуктов питания оптом")
    progress.progress(20, text=f"Найдено {len(raw_results)} результатов. Парсю сайты...")

    if raw_results:
        # Показываем сырые результаты (сворачиваем)
        with st.expander(f"📄 Сырые результаты поиска ({len(raw_results)} шт.)"):
            for r in raw_results:
                st.markdown(f"- [{r.get('title', 'N/A')}]({r.get('href', '#')})")
                st.caption(r.get('body', '')[:200])

        # Шаг 2: Глубокий парсинг топ-5 сайтов
        scraped_data = {}
        urls_to_scrape = [r.get('href') for r in raw_results[:5] if r.get('href')]

        for i, url in enumerate(urls_to_scrape):
            progress.progress(20 + (i * 10), text=f"Парсю сайт {i + 1}/{len(urls_to_scrape)}...")
            text = scrape_website(url)
            if text:
                scraped_data[url] = text
            # Анти-рейт-лимит: задержка между запросами
            time.sleep(random.uniform(1.5, 3.0))

        progress.progress(70, text=f"Спарсено {len(scraped_data)} сайтов. AI анализирует...")

        # Шаг 3: AI извлекает и структурирует
        ai_result = ai_extract_suppliers(raw_results, scraped_data, search_query)
        progress.progress(90, text="Сохраняю в базу...")

        if ai_result and ai_result.get('suppliers'):
            # Шаг 4: Сохраняем в БД
            c = conn.cursor()
            for sup in ai_result['suppliers']:
                c.execute('''INSERT INTO suppliers 
                    (name, category, region, min_order, price, contacts, certificates, 
                     website, source_url, notes, full_description) 
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)''',
                          (sup.get('name'), sup.get('category'), sup.get('region'),
                           sup.get('min_order'), sup.get('price'), sup.get('contacts'),
                           sup.get('certificates'), sup.get('website'), sup.get('source_url'),
                           sup.get('notes'), sup.get('full_description')))
            conn.commit()

            progress.progress(100, text="Готово!")
            st.success(f"✅ Найдено и сохранено {len(ai_result['suppliers'])} поставщиков!")
            st.info(f"📊 {ai_result.get('search_summary', '')}")

            # Показываем найденных
            for sup in ai_result['suppliers']:
                with st.container(border=True):
                    st.subheader(f"🏢 {sup.get('name', 'Неизвестно')}")
                    if sup.get('full_description'):
                        st.caption(sup['full_description'])

                    col_a, col_b = st.columns(2)
                    with col_a:
                        st.write(f"**📂 Категория:** {sup.get('category', '—')}")
                        st.write(f"**📍 Регион:** {sup.get('region', '—')}")
                        st.write(f"**📦 Мин. заказ:** {sup.get('min_order', '—')}")
                        st.write(f"**💰 Цена:** {sup.get('price', '—')}")
                    with col_b:
                        st.write(f"**📞 Контакты:** {sup.get('contacts', '—')}")
                        st.write(f"**📜 Сертификаты:** {sup.get('certificates', '—')}")
                        st.write(f"**🌐 Сайт:** {sup.get('website', '—')}")
                        st.write(f"**📝 Заметки:** {sup.get('notes', '—')}")
                    if sup.get('source_url'):
                        st.markdown(f"[🔗 Источник]({sup['source_url']})")
        else:
            st.warning("AI не смог извлечь данные поставщиков. Попробуйте переформулировать запрос.")
    else:
        st.error("Не удалось получить результаты поиска. Проверьте интернет-соединение.")

st.divider()

# ===== БАЗА ДАННЫХ =====
st.header("📋 Сохранённые поставщики")

col1, col2 = st.columns(2)
with col1:
    filter_region = st.text_input("Фильтр по региону:", key="fr")
with col2:
    filter_category = st.text_input("Фильтр по категории:", key="fc")

query = "SELECT * FROM suppliers WHERE 1=1"
params = []
if filter_region:
    query += " AND region LIKE ?"
    params.append(f"%{filter_region}%")
if filter_category:
    query += " AND category LIKE ?"
    params.append(f"%{filter_category}%")

c = conn.cursor()
c.execute(query, params)
suppliers = c.fetchall()

if suppliers:
    st.caption(f"В базе: {len(suppliers)} поставщиков")
    for s in suppliers:
        with st.container(border=True):
            st.subheader(f"🏢 {s[1]}")
            if s[11]:
                st.caption(s[11])

            col_a, col_b = st.columns(2)
            with col_a:
                st.write(f"**📂** {s[2]}")
                st.write(f"**📍** {s[3]}")
                st.write(f"**📦 Мин. заказ:** {s[4]}")
                st.write(f"**💰 Цена:** {s[5]}")
            with col_b:
                st.write(f"**📞** {s[6]}")
                st.write(f"**📜** {s[7]}")
                if s[8]:
                    st.markdown(f"**🌐** [{s[8]}]({s[8]})")
                st.write(f"**📝** {s[10]}")
            if s[9]:
                st.markdown(f"[🔗 Источник]({s[9]})")

            # AI-аудит
            if st.button("🧠 AI-аудит", key=f"audit_{s[0]}"):
                with st.spinner("AI анализирует..."):
                    audit = ai_audit_supplier(s)
                    if audit and isinstance(audit, dict):
                        st.session_state[f"audit_{s[0]}"] = audit
                    else:
                        st.warning("AI вернул некорректный результат. Попробуйте ещё раз.")

            if f"audit_{s[0]}" in st.session_state:
                a = st.session_state[f"audit_{s[0]}"]
                if isinstance(a, dict):
                    with st.expander(f"🧠 Аудит (полнота: {a.get('completeness_score', 'N/A')}/10)"):
                        st.markdown("**❌ Не хватает:**")
                        for x in a.get('missing_info', []):
                            st.write(f"• {x}")
                        st.markdown("**💬 Вопросы поставщику:**")
                        for x in a.get('questions_to_ask', []):
                            st.write(f"• {x}")
                        if a.get('risk_notes'):
                            st.markdown("**⚠️ Риски:**")
                            for x in a.get('risk_notes', []):
                                st.write(f"• {x}")
                        if a.get('recommendation'):
                            st.markdown(f"**💡 Рекомендация:** {a.get('recommendation')}")
                else:
                    st.warning("Данные аудита повреждены. Нажмите кнопку ещё раз.")
                    del st.session_state[f"audit_{s[0]}"]
else:
    st.info("📭 База пуста. Используйте поиск выше, чтобы найти поставщиков в интернете.")

# --- Футер ---
st.divider()
st.caption("🤖 Ollama (Qwen2.5) + DuckDuckGo + cloudscraper + BeautifulSoup • Данные хранятся локально")

# Закрываем соединение с БД
conn.close()