import re
from datetime import datetime, timezone

from snowballstemmer import stemmer
from stopwordsiso import stopwords

STOP_WORDS = stopwords("en")
STEMMER = stemmer("english")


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
