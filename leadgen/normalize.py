"""Нормализация: ФИО, транслитерация, генерация корпоративных email-паттернов."""
from __future__ import annotations

import re
from urllib.parse import urlparse

_TRANSLIT = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "sch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

_CYR_NAME = re.compile(r"\b[А-ЯЁ][а-яё]{1,20}(?:-[А-ЯЁ]?[а-яё]{1,20})?\b")
_LAT_NAME = re.compile(r"\b[A-Z][a-z]{1,20}(?:-[A-Z]?[a-z]{1,20})?\b")


def translit(text: str) -> str:
    out = []
    for ch in text.lower():
        out.append(_TRANSLIT.get(ch, ch))
    return "".join(out)


def clean_spaces(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "")).strip()


def strip_edges(text: str) -> str:
    return (text or "").strip(" \t\n\r.,;:—–-«»\"'()[]")


def normalize_person_name(raw: str) -> str:
    """Приводит '  иван   ПЕТРОВ ' к 'Иван Петров'."""
    parts = [p for p in clean_spaces(raw).split(" ") if p]
    fixed = []
    for p in parts:
        if len(p) <= 1:
            fixed.append(p.upper())
            continue
        fixed.append(p[0].upper() + p[1:].lower() if p.isupper() or p.islower() else p)
    return " ".join(fixed)


_PATRONYMIC = re.compile(r"(ович|евич|ьич|овна|евна|ична|инична)$", re.IGNORECASE)
_SURNAME_ENDINGS = (
    "ов", "ев", "ёв", "ова", "ева", "ёва", "ин", "ина", "ын", "ына",
    "ский", "цкий", "ская", "цкая", "ой", "ая",
    "ко", "ук", "юк", "енко", "ян", "дзе", "швили", "ых", "их",
)


def _looks_like_surname(token: str) -> bool:
    low = token.lower()
    return any(low.endswith(ending) for ending in _SURNAME_ENDINGS)


def split_fio(full_name: str) -> tuple[str, str, str]:
    """Возвращает (имя, фамилия, отчество).

    Порядок в источниках разный: ЕГРЮЛ даёт «Фамилия Имя Отчество»,
    сайты — «Имя Фамилия». Отчество на конце однозначно указывает на первый случай.
    """
    parts = [p for p in clean_spaces(full_name).split(" ") if p]
    if len(parts) >= 3:
        if _PATRONYMIC.search(parts[2]):
            return parts[1], parts[0], parts[2]
        return parts[0], parts[1], parts[2]
    if len(parts) == 2:
        first, second = parts
        # «Олег Александрович»: на странице команды фамилию часто не пишут.
        # Из имени и отчества адрес собрать нельзя, и любая догадка будет
        # неверной по построению, поэтому фамилия возвращается пустой.
        if _PATRONYMIC.search(second) and not _PATRONYMIC.search(first):
            return first, "", second
        # Словарь имен точнее окончаний. «Петрова Нина» и «Нина Петрова»
        # оканчиваются на фамильный суффикс в обоих случаях, и по суффиксу их
        # не различить, а по имени в словаре различить можно. Ошибка здесь
        # стоила дорого: для женщин адрес собирался задом наперед, то есть
        # уверенная догадка была неверной по построению.
        first_name = first.lower() in _FIRST_NAMES
        second_name = second.lower() in _FIRST_NAMES
        if second_name and not first_name:
            return second, first, ""
        if first_name and not second_name:
            return first, second, ""
        if _looks_like_surname(second) and not _looks_like_surname(first):
            return first, second, ""
        if _looks_like_surname(first) and not _looks_like_surname(second):
            return second, first, ""
        return first, second, ""
    if len(parts) == 1:
        return parts[0], "", ""
    return "", "", ""


def _slug(text: str) -> str:
    return re.sub(r"[^a-z]", "", translit(text))


def email_patterns(full_name: str, domain: str) -> list[str]:
    """Кандидаты корпоративной почты. Порядок — от самого частого к редкому."""
    if not domain:
        return []
    first, last, _middle = split_fio(full_name)
    f, l = _slug(first), _slug(last)
    if not f or not l:
        return []
    patterns = [
        f"{f}.{l}",
        f"{f}{l}",
        f"{f[0]}{l}",
        f"{f}_{l}",
        f"{l}",
        f"{l}.{f}",
        f"{f[0]}.{l}",
    ]
    seen: list[str] = []
    for p in patterns:
        addr = f"{p}@{domain}"
        if addr not in seen:
            seen.append(addr)
    return seen


# Шаблоны адреса, от самого частого к редкому. Ключ уходит в карточку и в
# примечание, поэтому он короткий и без пробелов.
EMAIL_TEMPLATES = {
    "first.last": lambda f, l: f"{f}.{l}",
    "firstlast": lambda f, l: f"{f}{l}",
    "flast": lambda f, l: f"{f[0]}{l}",
    "first_last": lambda f, l: f"{f}_{l}",
    "last": lambda f, l: l,
    "last.first": lambda f, l: f"{l}.{f}",
    "f.last": lambda f, l: f"{f[0]}.{l}",
}


def match_email_template(local: str, full_name: str) -> str:
    """Какой шаблон объясняет этот адрес для этого человека. Пусто — никакой."""
    first, last, _middle = split_fio(full_name)
    f, l = _slug(first), _slug(last)
    if not f or not l:
        return ""
    probe = (local or "").strip().lower()
    for name, build in EMAIL_TEMPLATES.items():
        if build(f, l) == probe:
            return name
    return ""


def infer_email_pattern(
    domain: str, emails: list[str] | None, names: list[str] | None
) -> dict:
    """Учит шаблон адреса по адресам, которые уже опубликованы на этом домене.

    Смысл в том, чтобы не придумывать шесть вариантов на человека, а найти
    один настоящий шаблон компании. Если ни один опубликованный адрес не
    объясняется именем сотрудника, шаблон считается невыведенным: продукт
    обязан сказать это прямо, а не выдать догадку за факт.
    """
    domain = (domain or "").lower().lstrip("@")
    votes: dict[str, int] = {}
    checked = 0
    for address in emails or []:
        address = (address or "").strip().lower()
        if "@" not in address:
            continue
        local, host = address.split("@", 1)
        if host != domain:
            continue
        checked += 1
        for name in names or []:
            template = match_email_template(local, name)
            if template:
                votes[template] = votes.get(template, 0) + 1
                break
    if not votes:
        return {
            "template": "first.last",
            "confidence": 0.25,
            "votes": 0,
            "checked": checked,
            "known": False,
        }
    template, count = max(votes.items(), key=lambda item: item[1])
    return {
        "template": template,
        "confidence": round(min(0.95, 0.4 + 0.2 * count), 2),
        "votes": count,
        "checked": checked,
        "known": True,
    }


def email_candidate(full_name: str, domain: str, pattern: dict | None = None) -> str:
    """Один адрес по выученному шаблону. Пустая строка — собрать нечего."""
    if not domain:
        return ""
    first, last, _middle = split_fio(full_name)
    f, l = _slug(first), _slug(last)
    if not f or not l:
        return ""
    template = (pattern or {}).get("template") or "first.last"
    build = EMAIL_TEMPLATES.get(template) or EMAIL_TEMPLATES["first.last"]
    return f"{build(f, l)}@{domain}"


def domain_from_url(url: str) -> str:
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    return host


# Характерные окончания русских фамилий. Нужны, чтобы отсечь пары
# навигационных слов, которые иначе проходят как ФИО.
_SURNAME = re.compile(
    r"(ов|ев|ёв|ин|ын|ский|цкий|ская|цкая|ой|ий|ко|ук|юк|ич|ян|дзе|швили"
    r"|енко|чук|ых|их|ова|ева|ёва|ина|ына|овский|евский)$"
)

# Словарь имён — самый точный признак из доступных бесплатно.
# Одного фамильного суффикса мало: «Один», «Магазин», «Генеральный» дают
# ложные срабатывания десятками. Имя + фамилия — уже почти не ошибается.
_FIRST_NAMES = {
    "александр", "алексей", "анатолий", "андрей", "антон", "аркадий", "арсений",
    "артём", "артем", "богдан", "борис", "вадим", "валентин", "валерий", "василий",
    "виктор", "виталий", "владимир", "владислав", "всеволод", "вячеслав",
    "геннадий", "георгий", "герман", "глеб", "григорий", "даниил", "денис",
    "дмитрий", "евгений", "егор", "иван", "игнат", "игорь", "илья", "кирилл",
    "константин", "лев", "леонид", "максим", "марат", "марк", "матвей", "михаил",
    "никита", "николай", "олег", "павел", "пётр", "петр", "платон", "роман",
    "руслан", "рустам", "савелий", "семён", "семен", "сергей", "станислав",
    "степан", "тимур", "фёдор", "федор", "филипп", "эдуард", "юрий", "яков",
    "ярослав", "шамиль", "рамиль", "ильдар", "айдар", "дамир", "ринат", "артур",
    "александра", "алина", "алла", "анастасия", "ангелина", "анна", "антонина",
    "валентина", "валерия", "варвара", "вера", "вероника", "виктория", "галина",
    "дарья", "диана", "ева", "евгения", "екатерина", "елена", "елизавета",
    "жанна", "зинаида", "зоя", "инна", "ирина", "карина", "кира", "клавдия",
    "кристина", "ксения", "лариса", "лидия", "любовь", "людмила", "маргарита",
    "марина", "мария", "милана", "надежда", "наталья", "наталия", "нина",
    "оксана", "ольга", "полина", "раиса", "регина", "римма", "светлана",
    "снежана", "софья", "софия", "таисия", "тамара", "татьяна", "ульяна",
    "эльвира", "эмилия", "юлия", "яна",
}

_NON_NAME_WORDS = {
    "вакансии", "вакансия", "компания", "отдел", "команда", "команды", "проект",
    "проекты", "услуги", "решения", "кейсы", "блог", "контакты", "карьера",
    "работа", "новости", "клиенты", "продукты", "продукт", "партнёры", "партнеры",
    "главная", "офис", "портфолио", "отзывы", "тарифы", "сотрудники", "руководство",
    "менеджмент", "дежурный", "стажировка", "практика",
}

# На сайтах агентств города идут парами в блоках про офисы и дают ложные ФИО.
_GEO_WORDS = {
    "москва", "петербург", "петербурге", "новосибирск", "екатеринбург", "казань",
    "новгород", "самара", "омск", "челябинск", "ростов", "уфа", "красноярск",
    "воронеж", "пермь", "волгоград", "краснодар", "саратов", "тюмень", "тольятти",
    "ижевск", "барнаул", "ульяновск", "иркутск", "хабаровск", "ярославль",
    "владивосток", "махачкала", "томск", "оренбург", "кемерово", "новокузнецк",
    "рязань", "астрахань", "пенза", "липецк", "киров", "чебоксары", "тула",
    "калининград", "курск", "сочи", "ставрополь", "белгород", "сургут",
    "владимир", "архангельск", "смоленск", "курган", "орёл", "череповец",
    "вологда", "мурманск", "якутск", "саранск", "тамбов", "грозный", "офисы",
    "филиалы", "представительства", "россия", "рф", "санкт-петербург",
    "удаленно", "удалённо", "гибрид", "занятость", "график", "полная", "частичная",
}


def is_probable_person_name(text: str) -> bool:
    """Эвристика: 2–3 слова с заглавной, без цифр, служебных и географических слов.

    Дополнительно требуем хотя бы одну фамилию: слово с характерным окончанием.
    Без этого правила «Наши Оценка» и «Вакансии Дежурный» проходят как ФИО —
    на реальных сайтах таких пар десятки.
    """
    text = strip_edges(text)
    if not text or len(text) > 60:
        return False
    if any(ch.isdigit() for ch in text):
        return False
    words = text.split(" ")
    if not (2 <= len(words) <= 3):
        return False
    for w in words:
        if not (_CYR_NAME.fullmatch(w) or _LAT_NAME.fullmatch(w)):
            return False
        low = w.lower()
        if low in _NON_NAME_WORDS or low in _GEO_WORDS:
            return False

    lows = [w.lower() for w in words]
    first_tokens = [w for w in lows if w in _FIRST_NAMES]
    if not first_tokens:
        return False

    # Три слова без отчества — почти всегда склейка должности с именем
    # («Наставник Макарова Анна», «Генеральный Машиностроительное Валентин»).
    # Настоящее ФИО из трёх слов отчество содержит.
    if len(words) == 3:
        has_patronymic = any(_PATRONYMIC.search(w) for w in lows)
        if not has_patronymic:
            return False
        # Прямой порядок: Имя Отчество Фамилия.
        if lows[0] in _FIRST_NAMES:
            return True
        # Обратный порядок из ЕГРЮЛ: Фамилия Имя Отчество.
        # Отчество фамилией не считается, иначе «... Валентинович» проходит
        # как фамилия, а «Машиностроительное» приклеивается спереди.
        return bool(_SURNAME.search(lows[0])) and lows[0] not in _FIRST_NAMES

    # Фамилия должна быть отдельным словом: «Валентин» сам кончается на -ин
    # и иначе засчитывается как фамилия.
    return any(_SURNAME.search(w) and w not in _FIRST_NAMES for w in lows)


def find_name_candidates(text: str) -> list[str]:
    """Вытаскивает из строки последовательности 2–3 слов с заглавной."""
    found: list[str] = []
    for pattern in (_CYR_NAME, _LAT_NAME):
        tokens = pattern.findall(text)
        for i in range(len(tokens) - 1):
            candidate = f"{tokens[i]} {tokens[i + 1]}"
            if is_probable_person_name(candidate):
                found.append(normalize_person_name(candidate))
            if i + 2 < len(tokens):
                candidate3 = f"{tokens[i]} {tokens[i + 1]} {tokens[i + 2]}"
                if is_probable_person_name(candidate3):
                    found.append(normalize_person_name(candidate3))
    # убираем дубли, сохраняя порядок
    out: list[str] = []
    for f in found:
        if f not in out:
            out.append(f)
    return out
