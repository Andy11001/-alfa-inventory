# -*- coding: utf-8 -*-
"""
Wspólne helpery sklepów WordPress Stellantis (Opel, Citroën, Peugeot, DS)
=========================================================================

Rodzina sklep.*.pl: lista produktów z `/wp-json/wp/v2/product`
(title=VIN, class_list=atrybuty pa_*), raty przez scrapers/sfs_calculator.py.

Tu mieszka wyłącznie kod identyczny dla wszystkich czterech marek —
parsowanie atrybutów i budowa wierszy zostają w plikach marek, bo tam
realnie się różnią (mapy modeli, body style, paliwa).
"""
import csv
import json
import os
import time

import requests

try:
    from scrapers import scraper_utils
except ModuleNotFoundError:
    import scraper_utils

UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"


def fetch_wp_products(api_url, retries=3):
    """Pełna lista produktów z WP API (paginacja po 100 aż do HTTP 400).

    Koniec wyników WP sygnalizuje HTTP 400 (strona poza zakresem) albo pusta
    lista. Każdy inny błąd (timeout, 5xx, zły JSON) ponawiamy, a po
    wyczerpaniu prób rzucamy wyjątek: ucięta lista to ucięty feed, który
    zapisałby się jako pełny i wypchnął do Gista połowę aut.
    """
    all_products = []
    page = 1
    session = requests.Session()
    session.headers.update({"User-Agent": UA})
    while True:
        url = f"{api_url}?per_page=100&page={page}"
        for attempt in range(retries):
            try:
                r = session.get(url, timeout=30)
                if r.status_code == 400:
                    print(f"  Koniec wyników (HTTP 400 na stronie {page}).")
                    return all_products
                r.raise_for_status()
                data = r.json()
                break
            except Exception as e:
                if attempt == retries - 1:
                    msg = (f"WP API {api_url}: strona {page} niedostępna po "
                           f"{retries} próbach ({e}). Przerywam, żeby nie "
                           f"zapisać niepełnego feedu.")
                    scraper_utils.send_email_alert("WP API Error", msg)
                    raise RuntimeError(msg) from e
                wait = 3 * (2 ** attempt)
                print(f"  Błąd przy stronie {page}: {e}. Ponawiam za {wait}s...")
                time.sleep(wait)
        if not data:
            return all_products
        all_products.extend(data)
        print(f"  Strona {page} ({len(data)} aut, łącznie: {len(all_products)})")
        page += 1


def download_image(url, filepath):
    """Pobiera zdjęcie, jeśli nie ma go jeszcze w cache (data/images).

    Zapis przez plik .part i os.replace: przerwane pobieranie nie zostawia
    uciętego pliku, który przy następnym runie uchodziłby za gotowy.
    """
    if os.path.exists(filepath):
        return True
    part = filepath + ".part"
    try:
        r = requests.get(url, stream=True, timeout=30, headers={"User-Agent": UA})
        if r.status_code != 200:
            return False
        with open(part, "wb") as f:
            for chunk in r.iter_content(65536):
                f.write(chunk)
        if os.path.getsize(part) == 0:
            os.remove(part)
            return False
        os.replace(part, filepath)
        return True
    except Exception as e:
        print(f"  Nie pobrano zdjęcia {url}: {e}")
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass
        return False


def format_address_json(street, city, city_to_region, default_region="Mazowieckie"):
    """Adres w formacie JSON wymaganym przez feedy (null-safe)."""
    street, city = street or "", city or ""
    region = city_to_region.get(city, default_region)
    return json.dumps({
        "addr1": street.upper(),
        "city": city.upper(),
        "region": region.upper(),
        "country": "PL",
    }, ensure_ascii=False)


def resolve_dealer(raw_city, raw_name, locations, allow_unknown=True):
    """Miasto z dataLayer -> (city, street, lat, lon).

    Znane miasto -> dane salonu z `locations`. Nieznane (gdy allow_unknown):
    samo miasto jako adres i PUSTE współrzędne — lepsze niż sklejka
    "ulica z Warszawy + obce miasto" (adres, który nie istnieje); puste
    lat/lon są już w feedach Fiata/Jeepa, więc odbiorcy je akceptują.
    """
    if raw_city:
        cand = raw_city.strip()
        for known, data in locations.items():
            if known.upper() == cand.upper():
                return known, data["street"], data["lat"], data["lon"]
        if allow_unknown and len(cand) > 1:
            return cand.title(), cand.title(), "", ""
    if raw_name:
        up = raw_name.upper()
        for known, data in locations.items():
            if known.upper() in up:
                return known, data["street"], data["lat"], data["lon"]
    fallback = locations["Warszawa"]
    return "Warszawa", fallback["street"], fallback["lat"], fallback["lon"]


# Poniżej tego udziału dotychczasowego feedu przebieg uznajemy za niepełny
CARRY_OVER_BELOW = 0.95


def carry_over_rows(new_rows, output_file, live_links):
    """Niepełny przebieg nie wycina z feedu aut, które nadal stoją w sklepie.

    Gdy API rat padnie w trakcie (bezpiecznik w sfs_calculator przerywa
    liczenie), auta bez raty wypadają z feedu, choć sklep je sprzedaje —
    04.12.2026 feed Peugeota spadł tak z 2826 do 1961 aut przy 2838 w sklepie.
    Jeśli nowych wierszy jest mniej niż 95% dotychczasowego pliku, dokładamy
    z niego wiersze aut, których strona jest nadal na liście sklepu
    (z ratą z poprzedniego przebiegu). Auto zdjęte ze sklepu nie wraca.
    """
    if not os.path.exists(output_file):
        return new_rows
    try:
        with open(output_file, encoding="utf-8-sig", newline="") as f:
            old_rows = list(csv.DictReader(f))
    except Exception as e:
        print(f"  UWAGA: nie odczytano poprzedniego feedu {output_file}: {e}")
        return new_rows
    if not old_rows or len(new_rows) >= CARRY_OVER_BELOW * len(old_rows):
        return new_rows
    have = {r.get("vehicle_id") for r in new_rows}
    live = set(live_links)
    kept = [r for r in old_rows
            if r.get("link") in live and r.get("vehicle_id") not in have]
    if kept:
        msg = (f"{os.path.basename(output_file)}: przebieg niepełny "
               f"({len(new_rows)} aut wobec {len(old_rows)} poprzednio) — "
               f"zachowano {len(kept)} aut z poprzedniego feedu, "
               f"które nadal są w sklepie.")
        print(f"  UWAGA: {msg}")
        scraper_utils.logger.warning(msg)
    return new_rows + kept


# Kategoria-śmietnik sklepu: auto wystawione bez przypisanego modelu
# (/produkt/brak/<vin>/). Bez korekty feed dostawał model "Brak" i tytuł
# reklamy "Brak Active Furgon Xl".
UNKNOWN_MODEL_SLUGS = ("brak",)
VIN_PREFIX_LEN = 8  # WMI + opis pojazdu: ta sama rodzina, nadwozie i silnik


def _vin(product):
    title = (product.get("title") or {}).get("rendered") or ""
    return title.upper() if len(title) == 17 else ""


def resolve_unknown_models(products, get_slug, unknown=UNKNOWN_MODEL_SLUGS):
    """Auta z kategorii "brak" dostają model po początku VIN-u.

    Wzorcem są pozostałe auta z tego samego pobrania: model, który ma
    większość aut o tym samym początku VIN-u (te same 8 znaków = ta sama
    rodzina i nadwozie). Rozpoznany slug trafia do product["_model_slug"]
    (czyta go get_model_slug). Auto, którego nie da się rozpoznać, wypada
    z listy — reklama z modelem "Brak" jest gorsza niż brak reklamy.
    Zwraca (produkty, liczba_rozpoznanych, liczba_pominiętych).
    """
    votes = {}
    for p in products:
        slug, vin = get_slug(p), _vin(p)
        if slug and slug not in unknown and vin:
            by_slug = votes.setdefault(vin[:VIN_PREFIX_LEN], {})
            by_slug[slug] = by_slug.get(slug, 0) + 1

    out, fixed, dropped = [], 0, 0
    for p in products:
        if get_slug(p) not in unknown:
            out.append(p)
            continue
        by_slug = votes.get(_vin(p)[:VIN_PREFIX_LEN]) if _vin(p) else None
        if not by_slug:
            dropped += 1
            continue
        p["_model_slug"] = max(by_slug, key=by_slug.get)
        out.append(p)
        fixed += 1
    if fixed or dropped:
        print(f"  Kategoria 'brak': model z VIN-u dla {fixed} aut, "
              f"pominięto {dropped} bez wzorca.")
    return out, fixed, dropped


def get_model_slug(product, skip_slugs=("bez-kategorii",)):
    """Slug kategorii (modelu) z class_list; None dla produktów-duchów."""
    if product.get("_model_slug"):
        return product["_model_slug"]
    classes = product.get("class_list", {})
    class_values = classes.values() if isinstance(classes, dict) else classes
    for cls in class_values:
        if cls.startswith("product_cat-"):
            slug = cls.replace("product_cat-", "")
            if slug not in skip_slugs:
                return slug
    return None
