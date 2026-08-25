import os
import json
import re
import time
import pandas as pd

from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup
from typing import Optional, List
from pydantic import BaseModel
from google import genai
from google.genai import types

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError


# =========================
# 1. СЮДА ВСТАВЛЯЕШЬ ССЫЛКИ
# =========================

URLS = [
    "https://bazis.kz/our-projects/in-construction",   #BAZIS-A
    "https://kapster.kz/company/bi.group/",            #BI-GROUP
    "https://bi.group/ru/landing/dreamcity-family?srsltid=AfmBOooIyvFHASykJhnbJQpuWdOkg7x6hsSfGwtgrfvMsYeJQhXGq9Qk",  #BI-GROUP
    "https://sensata.kz", #SENSATA GROUP
    "https://kapster.kz/company/qazaq.stroy/", #QAZAQSTROY
    "https://korter.kz/qazaq-stroy", #QAZAQSTROY
    "https://krisha.kz/zastroyshik/satnstoo/" #SAT-NS
]


TARGET_YEAR = 2027
MODEL = "gemini-2.5-flash"

# Если ссылка в URLS — это страница-СПИСОК ЖК (например, страница застройщика
# на krisha.kz/korter.kz), сама она обычно не содержит num_flats/max_rooms —
# эти цифры есть только на странице каждого конкретного ЖК. Поэтому скрипт
# сам находит ссылки на такие страницы и заходит на каждую.
CRAWL_LINKED_PAGES = True
MAX_LINKS_PER_PAGE = 30       # защита от случайного обхода всего сайта
REQUEST_DELAY_SECONDS = 1.0  # пауза между запросами, чтобы не долбить сайт


# =========================
# 2. ТВОЙ КАЛЬКУЛЯТОР (без изменений)
# =========================

def calculateSanfayansUnits(num_flats, max_rooms):
    units = {1: 2, 2: 2, 3: 2.3, 4: 3}
    distribution = {1: 0.42, 2: 0.24, 3: 0.24, 4: 0.1}

    if max_rooms < 1 or max_rooms > 4:
        raise ValueError("max_rooms должен быть от 1 до 4")

    selected_rooms = range(1, max_rooms + 1)
    selected_distribution_sum = sum(distribution[rooms] for rooms in selected_rooms)

    total = 0
    for rooms in selected_rooms:
        adjusted_share = distribution[rooms] / selected_distribution_sum
        flats_of_this_type = num_flats * adjusted_share
        total += flats_of_this_type * units[rooms]

    return total


# =========================
# 3. СТРУКТУРА ОТВЕТА ОТ GEMINI
#    Список зданий — одна страница может содержать несколько ЖК.
# =========================

class BuildingData(BaseModel):
    name: Optional[str]
    city: Optional[str]
    company: Optional[str]
    num_flats: Optional[int]
    max_rooms: Optional[int]
    delivery: Optional[str]
    is_residential: bool
    enough_data: bool
    notes: Optional[str]


class ExtractionResult(BaseModel):
    buildings: List[BuildingData]


# =========================
# 4. СКАЧИВАЕМ СТРАНИЦУ ЧЕРЕЗ НАСТОЯЩИЙ БРАУЗЕР (Playwright)
#    Обычный requests.get() видит только сырой HTML с сервера — если сайт
#    подгружает таблицы с цифрами через JavaScript ПОСЛЕ загрузки (а так
#    делает большинство современных сайтов недвижимости), requests их
#    просто не увидит. Playwright реально открывает страницу в headless
#    Chromium, ждёт, пока JS отработает, и только потом читает готовый HTML.
# =========================

def fetch_page(page, url: str):
    """Возвращает (чистый_текст, сырой_html) страницы после выполнения JS."""
    try:
        page.goto(url, timeout=30000, wait_until="domcontentloaded")
    except PlaywrightTimeoutError:
        pass  # продолжаем с тем, что успело загрузиться за 30 сек

    # даём JS-таблицам время дорисоваться (многие сайты тянут данные
    # отдельным запросом уже ПОСЛЕ domcontentloaded)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except PlaywrightTimeoutError:
        pass  # у некоторых сайтов соединения никогда не "затихают" (аналитика,
        # чаты и т.п.) — не страшно, просто берём то, что уже отрисовалось

    raw_html = page.content()

    soup = BeautifulSoup(raw_html, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()

    text = soup.get_text(separator="\n")
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    clean_text = "\n".join(lines)

    # страницы-списки ЖК длиннее, чем страницы одного объекта —
    # увеличила лимит, чтобы не обрезать хвост списка
    return clean_text[:50000], raw_html


# Куски адреса, которые почти наверняка НЕ ведут на страницу конкретного ЖК
# (навигация, личный кабинет, соцсети и т.п.) — такие ссылки пропускаем.
_LINK_SKIP_MARKERS = [
    "login", "signin", "signup", "cabinet", "profile", "account",
    "contacts", "about", "terms", "policy", "privacy", "app", "download",
    "search", "favorites", "compare", "mailto:", "tel:", "javascript:",
    "facebook.com", "instagram.com", "whatsapp.com", "vk.com", "youtube.com",
]


def discover_detail_links(raw_html: str, base_url: str, limit: int = MAX_LINKS_PER_PAGE) -> List[str]:
    """Находит на странице-списке ссылки, похожие на страницы конкретных ЖК,
    и возвращает не более `limit` уникальных абсолютных URL того же домена."""
    soup = BeautifulSoup(raw_html, "html.parser")
    base_domain = urlparse(base_url).netloc

    seen = set()
    links = []

    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href == "#":
            continue
        if any(marker in href.lower() for marker in _LINK_SKIP_MARKERS):
            continue

        full_url = urljoin(base_url, href).split("#")[0]
        parsed = urlparse(full_url)

        if parsed.netloc != base_domain:
            continue
        if full_url == base_url or full_url in seen:
            continue

        seen.add(full_url)
        links.append(full_url)

        if len(links) >= limit:
            break

    return links


# =========================
# 5. ОТПРАВЛЯЕМ ТЕКСТ В GEMINI
# =========================

def extract_buildings(client, url: str, page_text: str) -> List[BuildingData]:
    prompt = f"""
Ты извлекаешь данные о жилых строительных проектах в Казахстане со страницы сайта.

На странице может быть ОДИН жилой комплекс (ЖК) или список из НЕСКОЛЬКИХ ЖК —
извлеки КАЖДЫЙ жилой объект, который найдёшь на странице, отдельной записью.

СТРОГИЙ ФИЛЬТР НА ВКЛЮЧЕНИЕ — включай объект в список, ТОЛЬКО если ОДНОВРЕМЕННО:
1) это жильё (ЖК, жилой дом, квартиры) — НЕ школа, НЕ больница, НЕ детский сад,
   НЕ административное или социальное здание;
2) срок сдачи относится ИМЕННО к {TARGET_YEAR} году (любой квартал этого года).

Если хотя бы одно из этих двух условий не выполняется — ПРОСТО НЕ ВКЛЮЧАЙ этот
объект в список вообще, ни с null, ни с пометкой. Он не должен появиться в
ответе. Это касается любых зданий других годов сдачи (хоть 2020, хоть 2030) и
любых нежилых объектов — их просто не должно быть в твоём ответе.

А вот num_flats и max_rooms — это ОТДЕЛЬНЫЙ вопрос, НЕ влияющий на включение:
объект, прошедший фильтр выше (жильё + {TARGET_YEAR} год), включай В ЛЮБОМ
СЛУЧАЕ, даже если одно из этих чисел или оба не указаны на странице.

Числа на странице могут быть написаны сокращённо или в разных формулировках —
например "Кол-во квартир", "к-во квартир", "количество квартир", "число квартир",
"квартир: 203", "203 квартиры" — всё это одно и то же поле num_flats.
Аналогично "Количество комнат: от 1 до 5", "1-5 комн.", "1,2,3,4,5-комнатные" —
это про max_rooms (в этом примере max_rooms = 5, бери именно верхнюю границу
диапазона). Не придумывай числа, но и не игнорируй их только из-за необычной
формулировки или сокращения — ищи по смыслу, а не по точному совпадению слов.

Для каждого объекта, прошедшего фильтр (жильё + {TARGET_YEAR} год), укажи:
- name: название ЖК / дома
- city: город
- company: застройщик, если указан
- num_flats: точное количество квартир, если указано, иначе null
- max_rooms: максимальное количество комнат в квартире, если указано, иначе null
- delivery: срок сдачи как написано в источнике
- is_residential: true
- enough_data: true, если указаны И num_flats, И max_rooms; иначе false
- notes: если enough_data = false, коротко укажи, каких данных не хватает
  (например: "не указано количество квартир" / "не указана комнатность" /
  "не указаны оба параметра"); если enough_data = true, оставь null

Текст страницы:
{page_text}
"""

    response = client.models.generate_content(
        model=MODEL,
        contents=prompt,
        config=types.GenerateContentConfig(
            response_mime_type="application/json",
            response_schema=ExtractionResult,
        ),
    )

    data = json.loads(response.text)
    result = ExtractionResult(**data)
    return result.buildings


# =========================
# 5.5 ДЕДУПЛИКАЦИЯ
#     Один и тот же ЖК может встретиться на нескольких сайтах.
# =========================

def normalize_key(text: Optional[str]) -> str:
    if not text:
        return ""
    text = text.lower()
    for word in ["жк", "жилой комплекс", "жилой дом", "residential complex"]:
        text = text.replace(word, "")
    text = re.sub(r"[^a-zа-я0-9]", "", text)
    return text


def dedupe_results(results: List[dict]) -> List[dict]:
    grouped = {}

    for row in results:
        key = (normalize_key(row.get("name")), normalize_key(row.get("city")))

        if key not in grouped:
            row["source_url"] = [row["source_url"]]
            grouped[key] = row
            continue

        existing = grouped[key]

        if row["source_url"] not in existing["source_url"]:
            existing["source_url"].append(row["source_url"])

        existing_has_number = isinstance(existing.get("sanfayans_units"), (int, float))
        row_has_number = isinstance(row.get("sanfayans_units"), (int, float))

        if row_has_number and not existing_has_number:
            row["source_url"] = existing["source_url"]
            grouped[key] = row

    deduped = []
    for row in grouped.values():
        row["source_url"] = "; ".join(row["source_url"])
        deduped.append(row)

    return deduped


# =========================
# 6. ГЛАВНЫЙ WORKFLOW
# =========================

class QuotaExhaustedError(Exception):
    """Поднимается, когда дневная квота Gemini API реально исчерпана и
    повторные попытки не помогли — сигнал остановить весь скрипт."""
    pass


def _parse_retry_delay(error_text: str, default: float = 30.0) -> float:
    match = re.search(r"retry in (\d+(?:\.\d+)?)s", error_text)
    if match:
        return float(match.group(1)) + 1
    return default


def call_gemini_with_retry(client, url: str, page_text: str, max_retries: int = 3) -> List[BuildingData]:
    """Обёртка над extract_buildings с повтором при временных ошибках:
    429 (превышение квоты) и 503 (сервер Gemini временно перегружен)."""
    for attempt in range(max_retries + 1):
        try:
            return extract_buildings(client, url, page_text)
        except Exception as e:
            error_text = str(e)
            is_quota = "429" in error_text or "RESOURCE_EXHAUSTED" in error_text
            is_overloaded = "503" in error_text or "UNAVAILABLE" in error_text

            if not (is_quota or is_overloaded):
                raise  # это какая-то другая ошибка — пробрасываем как есть

            if attempt >= max_retries:
                if is_quota:
                    raise QuotaExhaustedError(
                        "Дневная квота Gemini API исчерпана. Подожди сброса лимита "
                        "(полночь по Pacific Time) или включи оплату в Google AI Studio."
                    )
                # 503 после всех попыток — не фатально для всего скрипта,
                # просто сдаёмся по этой конкретной странице
                raise

            if is_quota:
                wait_seconds = _parse_retry_delay(error_text)
                print(f"  ⏳ Превышена квота (429). Жду {wait_seconds:.0f} сек. и пробую снова "
                      f"(попытка {attempt + 1} из {max_retries})...")
            else:
                wait_seconds = 10 * (attempt + 1)  # 10с, 20с, 30с — постепенно дольше
                print(f"  ⏳ Сервер Gemini перегружен (503). Жду {wait_seconds} сек. и пробую снова "
                      f"(попытка {attempt + 1} из {max_retries})...")

            time.sleep(wait_seconds)


def process_page(client, page, url: str, results: list) -> Optional[str]:
    """Скачивает страницу (через headless-браузер), извлекает здания,
    добавляет их в results. Возвращает сырой HTML (для поиска ссылок),
    либо None, если страницу не удалось обработать."""
    try:
        page_text, raw_html = fetch_page(page, url)

        if len(page_text) < 200:
            print("  ⚠️ На странице почти нет текста даже после рендера JS. "
                  "Возможно, сайт требует авторизацию или блокирует автоматический доступ.")
            return None

        buildings = call_gemini_with_retry(client, url, page_text)

        if not buildings:
            print(f"  — жилых объектов со сдачей в {TARGET_YEAR} на этой странице не найдено.")
            return raw_html

        for building in buildings:
            if not building.is_residential:
                continue

            row = building.model_dump()
            row["source_url"] = url

            missing = []
            if building.num_flats is None:
                missing.append("num_flats")
            if building.max_rooms is None:
                missing.append("max_rooms")

            if missing:
                row["sanfayans_units"] = "не найдено: " + " и ".join(missing)
                results.append(row)
                print(f"  ⚠️ {building.company or '?'} — {building.name}: "
                      f"не хватает {', '.join(missing)}. Записано в отчёт без расчёта.")
            else:
                units = calculateSanfayansUnits(building.num_flats, building.max_rooms)
                row["sanfayans_units"] = round(units, 1)
                results.append(row)
                print(f"  ✅ {building.company or '?'} — {building.name}: "
                      f"{building.num_flats} квартир, макс. {building.max_rooms} комн. "
                      f"→ {round(units, 1)} ед. сантехфаянса")

        return raw_html

    except QuotaExhaustedError:
        raise

    except Exception as e:
        print(f"  ❌ Ошибка при обработке ссылки: {e}")
        return None


def validate_urls(urls: List[str]) -> bool:
    """Ловит частую ошибку: пропущенная запятая между строками в списке URLS
    заставляет Python склеить несколько ссылок в одну гигантскую строку."""
    ok = True
    for url in urls:
        occurrences = url.lower().count("http://") + url.lower().count("https://")
        if occurrences > 1:
            print(f"❌ Похоже, несколько ссылок склеились в одну (пропущена запятая в URLS):")
            print(f"   {url}")
            ok = False
    return ok


def main():
    api_key = os.environ.get("GEMINI_API_KEY")

    if not api_key:
        print("Ошибка: переменная окружения GEMINI_API_KEY не задана.")
        print('В терминале напиши: export GEMINI_API_KEY="твой_ключ"')
        return

    if not URLS:
        print("Ошибка: список URLS пустой. Вставь ссылки в список URLS в начале файла.")
        return

    if not validate_urls(URLS):
        print("\nПроверь запятые между ссылками в списке URLS и запусти скрипт заново.")
        return

    client = genai.Client(api_key=api_key)

    results = []
    visited = set()
    quota_hit = False

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36"
        )

        try:
            for start_url in URLS:
                if start_url in visited:
                    continue
                visited.add(start_url)

                print(f"\nОбрабатываю страницу-источник: {start_url}")
                raw_html = process_page(client, page, start_url, results)
                time.sleep(REQUEST_DELAY_SECONDS)

                if not (CRAWL_LINKED_PAGES and raw_html):
                    continue

                detail_links = discover_detail_links(raw_html, start_url)
                new_links = [link for link in detail_links if link not in visited]

                if not new_links:
                    continue

                print(f"  → найдено {len(new_links)} возможных страниц отдельных ЖК, захожу на каждую...")

                for link in new_links:
                    visited.add(link)
                    print(f"\n  Обрабатываю страницу ЖК: {link}")
                    process_page(client, page, link, results)
                    time.sleep(REQUEST_DELAY_SECONDS)

        except QuotaExhaustedError as e:
            quota_hit = True
            print(f"\n🛑 {e}")
            print("Останавливаюсь и сохраняю то, что уже успела найти до этого момента...")

        finally:
            browser.close()

    if not results:
        print(f"\nНичего не найдено: ни одного жилого объекта со сдачей в {TARGET_YEAR} "
              "не обнаружено ни по одной ссылке.")
        return

    before_count = len(results)
    results = dedupe_results(results)
    merged_count = before_count - len(results)

    df = pd.DataFrame(results)

    df.to_excel("sanfayans_extracted_report.xlsx", index=False)
    df.to_csv("sanfayans_extracted_report.csv", index=False, encoding="utf-8-sig")

    print("\nГотово.")
    print(f"Всего найдено объектов: {len(results)}")
    if merged_count:
        print(f"Объединено дубликатов (один ЖК с нескольких сайтов): {merged_count}")
    print("Файлы сохранены:")
    print("- sanfayans_extracted_report.xlsx")
    print("- sanfayans_extracted_report.csv")
    if quota_hit:
        print("\n⚠️ Обработаны не все ссылки — квота закончилась раньше. "
              "Запусти скрипт снова позже (те же URLS можно оставить).")


if __name__ == "__main__":
    main()