import re
from datetime import datetime, timezone

from snowballstemmer import stemmer
from stopwordsiso import stopwords

STOP_WORDS = stopwords("en") - {"microsoft"}
STEMMER = stemmer("english")
RELATION_PATTERNS = (
    (re.compile(r"\bbirth(?: year| date|day)?\b|\bborn\b|\bbiograph\w*\b", re.I), "date", ("born", "birth", "date of birth", "birth year", "biography")),
    (re.compile(r"\b(?:namesake|named after|named for)\b", re.I), "person", ("named after", "namesake", "after whom", "named for")),
    (re.compile(r"\bfound(?:ed|er|ing)\b|\bestablish(?:ed|ment)?\b", re.I), "date", ("founded", "founder", "founded by", "established")),
    (re.compile(r"\b(?:opened|opening|inaugurated|dedicated|dedication)\b", re.I), "date", ("opened", "opening", "dedicated", "inaugurated", "completed")),
    (re.compile(r"\b(?:launched|launch|first flight|maiden flight)\b", re.I), "date", ("launched", "launch date", "first flight", "maiden flight")),
    (re.compile(r"\b(?:architect|designed by|designer)\b", re.I), "person", ("architect", "designed by", "designer")),
    (re.compile(r"\b(?:prize|award|laureate|nobel)\b", re.I), "prize", ("Nobel Prize", "laureate", "awarded", "prize")),
    (re.compile(r"\b(?:holding|held|ruled|opinion)\b", re.I), "holding", ("the Court held", "holding", "ruled", "concluded")),
)


def relation_hints(query):
    text = str(query or "")
    answer_type = ""
    terms = []
    for pattern, kind, synonyms in RELATION_PATTERNS:
        if pattern.search(text):
            if not answer_type:
                answer_type = kind
            for term in synonyms:
                if term not in terms:
                    terms.append(term)
    return answer_type, terms


def words(text):
    return [word for word in re.findall(r"[a-z0-9]+", str(text).lower()) if word not in STOP_WORDS]


def normalize_term(value):
    return STEMMER.stemWord(value.lower())


def age_days(date):
    try:
        then = datetime.fromisoformat(date).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
    return (datetime.now(timezone.utc) - then).days
