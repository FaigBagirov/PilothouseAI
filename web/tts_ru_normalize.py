"""Text normalizer for Russian TTS voices (pure functions, stdlib only).

normalize_for_tts(text) turns digits and Latin words into Cyrillic words so a Russian
voice can pronounce them.  Run `python tts_ru_normalize.py` to print the self-test list.
"""
import re

# ---------------------------------------------------------------- numbers ----
_ONES = {
    "m": ["ноль", "один", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
    "f": ["ноль", "одна", "две", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
    "n": ["ноль", "одно", "два", "три", "четыре", "пять", "шесть", "семь", "восемь", "девять"],
}
_TEENS = ["десять", "одиннадцать", "двенадцать", "тринадцать", "четырнадцать", "пятнадцать",
          "шестнадцать", "семнадцать", "восемнадцать", "девятнадцать"]
_TENS = ["", "", "двадцать", "тридцать", "сорок", "пятьдесят", "шестьдесят", "семьдесят",
         "восемьдесят", "девяносто"]
_HUNDREDS = ["", "сто", "двести", "триста", "четыреста", "пятьсот", "шестьсот", "семьсот",
             "восемьсот", "девятьсот"]
_SCALES = [("тысяча", "тысячи", "тысяч", "f"), ("миллион", "миллиона", "миллионов", "m"),
           ("миллиард", "миллиарда", "миллиардов", "m"), ("триллион", "триллиона", "триллионов", "m")]


def _plural(n, f1, f2, f5):
    n = abs(n)
    if 11 <= n % 100 <= 19:
        return f5
    r = n % 10
    return f1 if r == 1 else f2 if 2 <= r <= 4 else f5


def _triplet(n, gender):
    out = []
    if n >= 100:
        out.append(_HUNDREDS[n // 100])
        n %= 100
    if n >= 20:
        out.append(_TENS[n // 10])
        n %= 10
        if n:
            out.append(_ONES[gender][n])
    elif n >= 10:
        out.append(_TEENS[n - 10])
    elif n:
        out.append(_ONES[gender][n])
    return out


def cardinal(n, gender="m"):
    """Integer (any sign) to Russian words. Above 10**15 falls back to digit reading."""
    if n < 0:
        return "минус " + cardinal(-n, gender)
    if n == 0:
        return "ноль"
    if n >= 10 ** 15:
        return " ".join(_ONES["m"][int(d)] for d in str(n))
    groups = []
    while n:
        groups.append(n % 1000)
        n //= 1000
    words = []
    for i in range(len(groups) - 1, -1, -1):
        g = groups[i]
        if not g:
            continue
        if i == 0:
            words += _triplet(g, gender)
        else:
            f1, f2, f5, gen = _SCALES[i - 1]
            words += _triplet(g, gen)
            words.append(_plural(g, f1, f2, f5))
    return " ".join(words)


_ORD_UNITS = ["", "первый", "второй", "третий", "четвёртый", "пятый", "шестой", "седьмой", "восьмой", "девятый"]
_ORD_TEENS = ["десятый", "одиннадцатый", "двенадцатый", "тринадцатый", "четырнадцатый", "пятнадцатый",
              "шестнадцатый", "семнадцатый", "восемнадцатый", "девятнадцатый"]
_ORD_TENS = ["", "", "двадцатый", "тридцатый", "сороковой", "пятидесятый", "шестидесятый", "семидесятый",
             "восьмидесятый", "девяностый"]
_ORD_HUND = ["", "сотый", "двухсотый", "трёхсотый", "четырёхсотый", "пятисотый", "шестисотый",
             "семисотый", "восьмисотый", "девятисотый"]
_THOU_PREFIX = {2: "двух", 3: "трёх", 4: "четырёх", 5: "пяти", 6: "шести", 7: "семи", 8: "восьми",
                9: "девяти", 10: "десяти"}


def _inflect(word, case):
    """Masc. nominative ordinal -> f (fem), n (neuter), g (masc/neuter genitive), m (as is)."""
    if case == "m":
        return word
    stem, end = word[:-2], word[-2:]
    soft = end == "ий"
    table = {"f": ("ья" if soft else "ая"), "n": ("ье" if soft else "ое"), "g": ("ьего" if soft else "ого")}
    return stem + table[case]


def ordinal(n, case="m"):
    if n <= 0:
        return cardinal(n)
    if n % 1000 == 0 and n < 10 ** 6:
        k = n // 1000
        pre = "" if k == 1 else _THOU_PREFIX.get(k)
        if pre is None:
            return cardinal(n)
        return _inflect(pre + "тысячный", case)
    r = n % 100
    if r == 0:
        last = n % 1000
    elif r < 20:
        last = r
    elif r % 10 == 0:
        last = r
    else:
        last = r % 10
    prefix = n - last
    if last >= 100:
        w = _ORD_HUND[last // 100]
    elif last >= 20:
        w = _ORD_TENS[last // 10]
    elif last >= 10:
        w = _ORD_TEENS[last - 10]
    else:
        w = _ORD_UNITS[last]
    return ((cardinal(prefix) + " ") if prefix else "") + _inflect(w, case)


_MONTHS = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля", "августа", "сентября",
           "октября", "ноября", "декабря"]


def _digits(s):
    return " ".join(_ONES["m"][int(c)] for c in s if c.isdigit())


def _int_words(s, gender="m"):
    """Digit string to words; leading zeros (or huge strings) are read digit by digit."""
    if len(s) > 1 and s[0] == "0":
        return _digits(s)
    return cardinal(int(s), gender)


_FRAC_NAMES = {1: ("десятая", "десятых"), 2: ("сотая", "сотых"), 3: ("тысячная", "тысячных")}


def _decimal(neg, whole, frac):
    head = ("минус " if neg else "")
    w = int(whole)
    if len(frac) > 3:
        return head + _int_words(whole) + " точка " + _digits(frac)
    f = int(frac)
    one, many = _FRAC_NAMES[len(frac)]
    whole_w = cardinal(w, "f")
    whole_label = "целая" if w % 10 == 1 and w % 100 != 11 else "целых"
    if f % 10 == 1 and f % 100 != 11:
        frac_w = cardinal(f, "f") + " " + one
    else:
        frac_w = cardinal(f, "f") + " " + many
    return head + whole_w + " " + whole_label + " " + frac_w


# ------------------------------------------------------------ Latin words ----
_LETTERS = {"a": "эй", "b": "би", "c": "си", "d": "ди", "e": "и", "f": "эф", "g": "джи", "h": "эйч",
            "i": "ай", "j": "джей", "k": "кей", "l": "эл", "m": "эм", "n": "эн", "o": "оу", "p": "пи",
            "q": "кью", "r": "ар", "s": "эс", "t": "ти", "u": "ю", "v": "ви", "w": "дабл-ю", "x": "экс",
            "y": "уай", "z": "зед"}

_DICT = {
    "claude": "клод", "server": "сервер", "servers": "серверы", "github": "гитхаб", "gitlab": "гитлаб",
    "git": "гит", "litellm": "лайт-эл-эл-эм", "openai": "оупен-эй-ай", "anthropic": "антропик",
    "google": "гугл", "python": "пайтон", "javascript": "джаваскрипт", "typescript": "тайпскрипт",
    "java": "джава", "linux": "линукс", "windows": "виндоус", "android": "андроид", "iphone": "айфон",
    "ios": "ай-о-эс", "macos": "мак-о-эс", "docker": "докер", "ollama": "олама", "gpt": "джи-пи-ти",
    "json": "джейсон", "yaml": "ямл", "html": "эйч-ти-эм-эл", "css": "си-эс-эс", "sql": "эс-кью-эл",
    "ui": "ю-ай", "gui": "гуи", "api": "эй-пи-ай", "url": "ю-ар-эл", "cpu": "си-пи-ю", "gpu": "джи-пи-ю",
    "ssh": "эс-эс-эйч", "http": "эйч-ти-ти-пи", "https": "эйч-ти-ти-пи-эс", "wifi": "вай-фай",
    "ok": "окей", "okay": "окей", "web": "веб", "site": "сайт", "website": "вебсайт", "email": "имейл",
    "internet": "интернет", "online": "онлайн", "offline": "офлайн", "chat": "чат", "bot": "бот",
    "code": "код", "coder": "кодер", "file": "файл", "files": "файлы", "folder": "фолдер", "branch": "бранч",
    "commit": "коммит", "merge": "мёрдж", "master": "мастер", "main": "мейн", "bug": "баг", "bugs": "баги",
    "fix": "фикс", "build": "билд", "deploy": "деплой", "debug": "дебаг", "test": "тест", "tests": "тесты",
    "prod": "прод", "dev": "дев", "token": "токен", "tokens": "токены", "prompt": "промпт", "model": "модель",
    "models": "модели", "agent": "агент", "agents": "агенты", "session": "сессия", "sessions": "сессии",
    "stream": "стрим", "voice": "войс", "text": "текст", "video": "видео", "audio": "аудио",
    "browser": "браузер", "chrome": "хром", "firefox": "файерфокс", "telegram": "телеграм",
    "whatsapp": "вотсап", "youtube": "ютуб", "twitter": "твиттер", "facebook": "фейсбук",
    "microsoft": "майкрософт", "apple": "эппл", "amazon": "амазон", "nvidia": "энвидиа", "intel": "интел",
    "amd": "эй-эм-ди", "pc": "пи-си", "ai": "эй-ай", "ml": "эм-эл", "llm": "эл-эл-эм", "tts": "ти-ти-эс",
    "stt": "эс-ти-ти", "pdf": "пи-ди-эф", "csv": "си-эс-ви", "usb": "ю-эс-би", "ram": "рам", "ssd": "эс-эс-ди",
    "mp": "эм-пи", "py": "пи-вай", "js": "джей-эс", "ts": "ти-эс", "md": "эм-ди", "txt": "ти-экс-ти", "mp3": "эм-пи-три",
    "exe": "экзе", "cmd": "си-эм-ди", "png": "пи-эн-джи", "jpg": "джей-пег", "toml": "томл", "yml": "ямл",
    "the": "зе", "and": "энд", "or": "ор", "of": "оф", "to": "ту", "in": "ин", "is": "из", "for": "фор",
    "with": "виз", "a": "эй", "i": "ай", "you": "ю", "your": "ёр", "this": "зис", "that": "зэт",
    "hello": "хеллоу", "world": "ворлд", "yes": "ес", "no": "ноу", "not": "нот", "error": "эррор",
    "warning": "ворнинг", "default": "дефолт", "settings": "сеттингс", "login": "логин", "password": "пароль",
    "get": "гет", "give": "гив", "have": "хэв", "one": "ван", "two": "ту", "new": "нью", "app": "апп",
    "apps": "аппы", "bridge": "бридж", "relay": "релей", "console": "консоль", "plugin": "плагин",
    "plugins": "плагины", "mcp": "эм-си-пи", "cli": "си-эл-ай", "ide": "ай-ди-и", "ux": "ю-экс",
    "lan": "лан", "vpn": "ви-пи-эн", "dns": "ди-эн-эс", "ip": "ай-пи", "tcp": "ти-си-пи", "ok.": "окей",
    "free": "фри", "local": "локал", "silero": "силеро", "opencode": "оупенкод", "opus": "опус",
    "sonnet": "соннет", "haiku": "хайку", "gemini": "джемини", "qwen": "квен", "llama": "лама",
    "mistral": "мистраль", "deepseek": "дипсик", "uvicorn": "ювикорн", "fable": "фэйбл", "nemotron": "немотрон", "openrouter": "опенроутер",
    "tailscale": "тейлскейл", "grok": "грок", "gemma": "джемма", "kimi": "кими", "glm": "джи-эл-эм",
    "codex": "кодекс", "copilot": "копайлот", "cursor": "курсор", "perplexity": "перплексити",
    "huggingface": "хагингфейс", "pytorch": "пайторч", "langchain": "лэнгчейн", "xai": "икс-эй-ай",
    "openhands": "оупенхэндс", "litellm": "лайт-эл-эл-эм", "fastapi": "фастэйпиай",
}

_VOWELS = set("aeiouy")
_VOICELESS = set("pkstfxc")
_CONS = {"b": "б", "d": "д", "f": "ф", "h": "х", "k": "к", "l": "л", "m": "м", "n": "н", "p": "п",
         "r": "р", "s": "с", "t": "т", "v": "в", "w": "в", "z": "з", "j": "дж", "q": "к", "x": "кс"}
_LONG = {"a": "эй", "i": "ай", "o": "оу", "u": "ю", "e": "и", "y": "ай"}
# Digraphs / trigraphs, tried before single letters (order matters: longest first).
_MULTI = [
    ("tch", "ч"), ("igh", "ай"), ("ough", "оу"), ("sch", "ск"), ("dge", "дж"),
    ("tion", "шн"), ("sion", "жн"), ("ture", "чер"),
    ("sh", "ш"), ("ch", "ч"), ("th", "с"), ("ph", "ф"), ("ck", "к"), ("qu", "кв"), ("ng", "нг"),
    ("gh", ""), ("oo", "у"), ("ee", "и"), ("ea", "и"), ("ai", "эй"), ("ay", "эй"), ("oa", "оу"),
    ("ou", "ау"), ("ow", "ау"), ("oi", "ой"), ("oy", "ой"), ("au", "о"), ("aw", "о"), ("ew", "ю"),
    ("ie", "и"), ("ei", "эй"), ("ey", "и"), ("ue", "ю"), ("ss", "с"), ("ll", "лл"), ("ar", "ар"),
    ("or", "ор"), ("er", "ер"), ("ir", "ёр"), ("ur", "ёр"),
]


def _translit_word(w):
    """Rule-based English -> Russian phonetic approximation for one lowercase Latin word."""
    n = len(w)
    out = []
    i = 0
    # a + consonant + "le" (fable, table, cable, stable, maple): long "a"
    mle = re.fullmatch(r"([^aeiouy]*)a([^aeiouy])le", w)
    if mle:
        pre = _translit_word(mle.group(1)) if mle.group(1) else ""
        return pre + "эй" + _CONS.get(mle.group(2), mle.group(2)) + "л"
    # word-level prefixes
    if w.startswith("kn"):
        out.append("н"); i = 2
    elif w.startswith("wr"):
        out.append("р"); i = 2
    elif w.startswith("wh"):
        out.append("в"); i = 2
    # suffix handling
    end_map = ""
    body_end = n
    if n > 4 and w.endswith("ing"):
        end_map = "инг"; body_end = n - 3
    elif n > 3 and w.endswith("ed") and w[-3] not in _VOWELS:
        end_map = "ид" if w[-3] in "td" else ("т" if w[-3] in _VOICELESS else "д"); body_end = n - 2
    elif n > 3 and w.endswith("ly"):
        end_map = "ли"; body_end = n - 2
    elif n > 3 and w.endswith("le") and w[-3] not in _VOWELS:
        end_map = "л"; body_end = n - 2
    elif n > 3 and w.endswith("s") and not w.endswith("ss") and w[-2] not in "uiy":
        end_map = "с" if w[-2] in _VOICELESS else "з"; body_end = n - 1
    w_body = w[:body_end]
    m = len(w_body)
    while i < m:
        c = w_body[i]
        # magic e: vowel + one consonant + final e
        if c in "aiou" and i + 2 == m - 1 + 1 - 0 and False:
            pass
        if c in _VOWELS and i + 2 < m + 1 and i + 2 == m - 0 and False:
            pass
        if (c in "aiouey" and i + 2 == m - 1 and w_body[i + 1] not in _VOWELS and w_body[i + 2] == "e"
                and c != "y" and not end_map):
            out.append(_LONG[c]); out.append(_CONS.get(w_body[i + 1], w_body[i + 1])); i = m; break
        matched = False
        for pat, rep in _MULTI:
            if w_body.startswith(pat, i):
                if pat in ("gh",) and i == 0:
                    continue
                out.append(rep); i += len(pat); matched = True
                break
        if matched:
            continue
        nxt = w_body[i + 1] if i + 1 < m else ""
        if c == "e" and i == m - 1 and i > 0 and not end_map and any(ch in _VOWELS for ch in w_body[:i]):
            i += 1  # silent final e
            continue
        if c == "a":
            out.append("а" if nxt not in "" else "а")
        elif c == "e":
            out.append("э" if i == 0 else "е")
        elif c == "i":
            out.append("и")
        elif c == "o":
            out.append("о")
        elif c == "u":
            closed = i + 1 < m and nxt not in _VOWELS
            out.append("а" if closed and i > 0 else ("ю" if nxt in _VOWELS or i == m - 1 else "а" if closed else "у"))
        elif c == "y":
            out.append("й" if i == 0 and nxt in _VOWELS else "и")
        elif c == "c":
            out.append("с" if nxt in "eiy" and nxt else "к")
        elif c == "g":
            out.append("дж" if nxt in "eiy" and nxt else "г")
        elif c == "s":
            prev = w_body[i - 1] if i else ""
            out.append("з" if prev in _VOWELS and nxt in _VOWELS else "с")
        elif c == "x":
            out.append("кс")
        elif c in _CONS:
            out.append(_CONS[c])
        else:
            out.append(c)
        i += 1
    return "".join(out) + end_map


def latin_word(tok):
    """One Latin token (maybe camelCase / ALLCAPS / with apostrophe) to Cyrillic."""
    low = tok.lower().replace("’", "'")
    if low in _DICT:
        return _DICT[low]
    if "'" in low:
        a, b = low.split("'", 1)
        suf = {"s": "с", "t": "т", "re": "р", "ll": "л", "ve": "в", "d": "д", "m": "м"}.get(b, "")
        return latin_word(a) + suf
    parts = re.findall(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+", tok)
    if len(parts) > 1:
        return " ".join(latin_word(p) for p in parts)
    if len(tok) == 1:
        return _LETTERS.get(low, tok)
    if tok.isupper():
        return "-".join(_LETTERS[c] for c in low if c in _LETTERS)
    return _translit_word(low)


# --------------------------------------------------------------- pipeline ----
_URL = re.compile(r"(?:https?://|www\.)[^\s<>()\"']+", re.I)
_WINPATH = re.compile(r"\b[A-Za-z]:[\\/][^\s<>\"'|?*]+")
_UNIXPATH = re.compile(r"(?<![\w/])(?:~|\.{1,2})?(?:/[\w.\-@]+){2,}/?")
_FILE = re.compile(r"\b([\w\-]+)\.(py|js|ts|json|md|html|css|txt|mp3|exe|cmd|yml|yaml|toml|png|jpg|pdf)\b", re.I)

_TOKEN = re.compile(
    r"(?P<iso>(?<![\d.])(\d{4})-(\d{2})-(\d{2})(?![\d]))"
    r"|(?P<date>(?<![\d.])(\d{1,2})\.(\d{1,2})\.(\d{4})(?![\d.]))"
    r"|(?P<time>(?<![\d:.])(\d{1,2}):(\d{2})(?::(\d{2}))?(?![\d:]))"
    r"|(?P<ver>(?<![\w.])([vV]?)(\d+(?:\.\d+){2,})(?![\d]))"
    r"|(?P<pct>(?<![\w.,])([-−]?)(\d+(?:[.,]\d+)?)\s?%)"
    r"|(?P<ord>(?<![\w.,])(\d+)-(?P<osuf>ый|ой|ий|й|ая|я|ое|е|ого|го)(?![\w]))"
    r"|(?P<rng>(?<![\w.,])(\d+)[-–](\d+)(?![\d.,]\d))"
    r"|(?P<thou>(?<![\d.,])([-−]?)([1-9]\d{0,2}(?:(?:,\d{3})+|(?: \d{3})+))(?![\d]))"
    r"|(?P<dec>(?<![\w.,])([-−]?)(\d+)[.,](\d+)(?![\d]|[.,]\d))"
    r"|(?P<int>(?<![\w])([-−]?)(\d+)|(\d+))"
    r"|(?P<lat>[A-Za-z]+(?:['’][A-Za-z]+)?)")


def _sub(m):
    k = m.lastgroup
    g = m.group
    if g("iso"):
        y, mo, d = int(g(2)), int(g(3)), int(g(4))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return "%s %s %s года" % (ordinal(d, "n"), _MONTHS[mo - 1], ordinal(y, "g"))
        return _digits(g("iso"))
    if g("date"):
        d, mo, y = int(g(6)), int(g(7)), int(g(8))
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return "%s %s %s года" % (ordinal(d, "n"), _MONTHS[mo - 1], ordinal(y, "g"))
        return " точка ".join(_int_words(x) for x in g("date").split("."))
    if g("time"):
        h, mi, s = g(10), g(11), g(12)
        parts = [cardinal(int(h)), ("ноль " + cardinal(int(mi))) if mi[0] == "0" and mi != "00" else
                 ("ровно" if mi == "00" else cardinal(int(mi)))]
        if s:
            parts.append(cardinal(int(s)))
        return " ".join(parts)
    if g("ver"):
        pre = "версия " if g(14) else ""
        return pre + " точка ".join(_int_words(x) for x in g(15).split("."))
    if g("pct"):
        neg, num = bool(g(17)), g(18).replace(",", ".")
        if "." in num:
            a, b = num.split(".")
            return _decimal(neg, a, b) + " процента"
        n = int(num)
        return ("минус " if neg else "") + _int_words(num) + " " + _plural(n, "процент", "процента", "процентов")
    if g("ord"):
        n = int(g(20))
        case = {"й": "m", "ый": "m", "ой": "m", "ий": "m", "я": "f", "ая": "f", "е": "n", "ое": "n",
                "го": "g", "ого": "g"}[g("osuf")]
        return ordinal(n, case)
    if g("rng"):
        return _int_words(g(23)) + "-" + _int_words(g(24))
    if g("thou"):
        neg, num = bool(g(26)), re.sub(r"[, ]", "", g(27))
        return ("минус " if neg else "") + cardinal(int(num))
    if g("dec"):
        return _decimal(bool(g(29)), g(30), g(31))
    if g("int"):
        if g(34) is not None and g(33) is None:
            return _int_words(g(34))
        return ("минус " if g(33) else "") + _int_words(g(34) or g(35))
    return latin_word(g("lat"))


def normalize_for_tts(text):
    """Convert digits and Latin words to Russian words; drop code, URLs and paths."""
    if not text:
        return text
    t = re.sub(r"```.*?```", " блок кода. ", text, flags=re.S)
    t = re.sub(r"```.*", " блок кода. ", t, flags=re.S)  # unclosed fence
    t = _URL.sub(" ссылка ", t)
    t = _WINPATH.sub(" путь ", t)
    t = _UNIXPATH.sub(" путь ", t)
    t = _FILE.sub(lambda m: m.group(1) + " точка " + m.group(2).lower(), t)
    t = t.replace("`", "")
    t = re.sub(r"[*#_~|]+", " ", t)
    t = t.replace("&", " и ")
    t = _TOKEN.sub(lambda m: " " + _sub(m) + " ", t)
    t = re.sub(r"[ \t\u00a0]+", " ", t)
    t = re.sub(r" +([,.;:!?])", r"\1", t)
    return t.strip()


def is_russian_voice(voice=None, lang=None):
    """False only when the voice or lang clearly selects English."""
    for v in (voice, lang):
        if v and re.match(r"(?i)^(en|eng|english)([-_ ]|$)", str(v)):
            return False
    return True


def normalize_for_voice(text, voice=None, lang=None):
    return normalize_for_tts(text) if is_russian_voice(voice, lang) else text


_SELF_TEST = [
    "Claude server", "GitHub и LiteLLM", "API, GPU и TTS", "У меня 42 файла", "Цена -15 рублей",
    "Всего 1,234,567 строк", "1 000 000 пользователей", "Версия 2.1.302 вышла", "v3.0.1 релиз",
    "Температура 3.5 градуса", "Ровно 0,25 секунды", "Скидка 20%", "Рост на 3,5%", "1-й этап, 2-я часть",
    "Встреча в 10:30", "Будильник на 07:05", "Ровно в 9:00", "Дата 17.10.2026", "С 2026-01-03 по сегодня",
    "Диапазон 5-10 штук", "Я купил 21 яблоко и 1001 орех", "Около 2000 слов", "GPT4 и mp3", "Open the file",
    "Photo of a cat running", "Nation, station, thinking", "Look at this: 100 bugs fixed", "Hello, world!",
    "```python\nprint(1)\n```Готово", "Открой https://github.com/a/b сейчас", "Файл C:\\Users\\me\\a.txt лежит там",
    "См. /etc/nginx/nginx.conf", "Запусти server.py", "iPhone и Android", "It's done, I can't", "Python 3.12 и Windows 11",
    "Ваш код 007", "Уровень -3 градуса", "Три тысячи: 3000", "12 млрд и 1000000000000",
]

if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
    for s in _SELF_TEST:
        print(repr(s), "->", repr(normalize_for_tts(s)))
