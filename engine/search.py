import json
import math
import re
from datetime import date
from urllib.parse import parse_qsl, unquote, urlencode, urljoin, urlsplit, urlunsplit

import httpx
from cachetools import LRUCache

from .config import EngineError
from .extract import is_injection, soup_of, visible_text
from .fetch import fetch_text, make_client
from .text import STOP_WORDS, age_days, normalize_term, relation_hints, words

search_cache = LRUCache(maxsize=50)

ID_RE = re.compile(r"\b[A-Za-z]{1,6}[-_]?\d{2,}\b|\b\d{1,3}(?:,\d{3})+\b")
WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[,_-][A-Za-z0-9]+)*")
FRAMING_RE = re.compile(r"^\s*(?:what\s+(?:is|are)|which|find(?:\s+me)?|tell\s+me\s+about|give\s+me|show\s+me)\s+", re.I)
TEST_FRAMING_RE = re.compile(r",?\s*\bbased\s+on\s+a\s+real\s+test\b.*$", re.I)
LEADING_ARTICLE_RE = re.compile(r"^(?:a|an|the)\s+", re.I)
PASSAGE_TITLE_RE = re.compile(r"^Passage\b", re.I)
TEMPLATE_TITLE_RE = re.compile(r"^(?:Chunk|Snippet|Result|Item)\s+[\d#:._-]+", re.I)
PRIMARY_RE = re.compile(r"\b(register|statute|ordinance|notice|gazette|gov|policy|documentation|docs|release notes|changelog|spec|specification|regulation|official|recall|bulletin)\b", re.I)
UPDATE_RE = re.compile(r"\b(update|updated|supersedes|replaces|amended|corrected|revoked|v2)\b", re.I)
LISTICLE_RE = re.compile(r"\b(best|top\s*\d+|top|buyers?\s+guide|guide|guidance|weekly|reviews?|compared|ranked|pros\s+and\s+cons|advisor|radar|picks|digest)\b", re.I)
AFFILIATE_HOST_RE = re.compile(r"(?:^|[-.])(?:guide|guidance|reviews?|best|tips|advisor|radar|picks)(?:[-.]|$)", re.I)
EMP_VERB_RE = re.compile(r"\b(benchmarked?|measured|tested|i\s+ran|we\s+ran|experiment(?:ed)?|p9[59]|throughput|latency|req/s|jobs?/day|ops/sec)\b", re.I)
EMP_UNIT_RE = re.compile(r"\b\d[\d,.]*\s*(?:ms|s|sec(?:onds?)?|req/s|jobs?/day|ops/sec|%|x|mb|gb)\b|\bp9[59]\b", re.I)
FIRST_PERSON_RE = re.compile(r"\b(i|we)\s+(ran|tested|measured|benchmarked|tried)\b", re.I)
SEC_QUERY_RE = re.compile(r"\b(10[- ]?[kq]|annual report|form 10|consolidated (?:balance sheets?|statements? (?:of )?(?:financial position|operations|cash flows))|financial statements?|balance sheet|inventor(?:y|ies)|total current assets|total assets|deferred tax|net property|property, plant)\b", re.I)
LEGAL_QUERY_RE = re.compile(r"\b(case|supreme court|opinion|ruling|held|court|amendment|constitution|v\.)\b", re.I)
MULTIHOP_RE = re.compile(r"\b(who|born|biography|namesake|laureate|founder|architect|designer|prize|first|history)\b", re.I)
MULTIHOP_CHAIN_RE = re.compile(
    r"\b(?:namesake|gave (?:his|her|its) name to|"
    r"longest\b[^.?!]{0,60}\bwithin|"
    r"named after|named for|after whom|namesake of|"
    r"the (?:engineer|architect|designer|sculptor|scientist|physicist|chemist|astronomer|inventor|"
    r"founder|author|writer|composer|artist|painter|president|ceo|leader|company|museum|city|"
    r"building|tower|bridge|statue|telescope|mission|ship|university|school)\b[^.?!]{0,120}"
    r"\b(?:who|that|which|named|designed|built|founded|created|painted|sculpted|discovered|invented|"
    r"located|housed|born|headquartered)\b|"
    r"(?:same|both)\b[^.?!]{0,100}\b(?:engineer|architect|designer|person|company|city|country|"
    r"museum|tower|bridge|statue|telescope|prize|award|born|designed|built|founded|created|painted|"
    r"sculpted|discovered|invented)\b|"
    r"\b(?:common|connection|relationship) between\b|"
    r"\b(?:birth(?: year| date|day)?|born|biography)\b[^.?!]{0,100}\b(?:engineer|architect|designer|"
    r"sculptor|founder|author|person|man|woman|named for|named after|who)\b|"
    r"\bwho\s+(?:designed|built|founded|created|wrote|painted|sculpted|discovered|invented|composed)\b"
    r"[^.?!]{0,100}\b(?:and|also|but|whose|which)\b|"
    r"(?:and|also)\s+(?:where|when|who|what)\b[^.?!]{0,80}\b(?:born|died|designed|built|founded|"
    r"created|painted|discovered|invented|located|housed)\b)",
    re.I,
)
BRIDGE_RELATION_RE = re.compile(
    r"\b(?:named after|named for|designed by|built by|founded by|created by|painted by|sculpted by|"
    r"discovered by|invented by|composed by|written by|born in|located in|housed in|headquartered in|"
    r"won by|capital of|home to|member of|associated with|known for)\s+"
    r"((?:[A-Z][\w'’-]*)(?:\s+(?:[A-Z][\w'’-]*|of|the|de|du|la|le|van|von)){0,4})",
)
AUTHORITY_DOMAINS = (
    (re.compile(r"\bdjango\b", re.I), ("docs.djangoproject.com",)),
    (re.compile(r"\b(?:golang|go\s+(?:language|programming|feature|release|version|first|latest|previous|newest))\b|\bgo\s+1\.\d+\b", re.I), ("go.dev",)),
    (re.compile(r"\bruby\b", re.I), ("ruby-lang.org",)),
    (re.compile(r"\bsqlite\b", re.I), ("sqlite.org",)),
    (re.compile(r"\b(acl|aclanthology|association for computational linguistics)\b", re.I), ("aclanthology.org",)),
    (re.compile(r"\bpython\b", re.I), ("docs.python.org", "peps.python.org")),
    (re.compile(r"\bcloudflare\b", re.I), ("developers.cloudflare.com",)),
    (re.compile(r"\b(aws|lambda)\b", re.I), ("docs.aws.amazon.com",)),
    (re.compile(r"\b(google cloud|cloud run)\b", re.I), ("cloud.google.com",)),
    (re.compile(r"\bnobel\b", re.I), ("nobelprize.org",)),
)
ROLE_EXPANSIONS = (
    (re.compile(r"\b(disaster|relief|emergency|crisis|humanitarian|rescue)\b", re.I), "crisis management emergency teams temporary foodservice"),
    (re.compile(r"\b(festival|event|concert|open[- ]air|planner|organizer)\b", re.I), "open-air festivals events crowds"),
    (re.compile(r"\b(community|course|training|workshop|class|official|school)\b", re.I), "community development culinary training"),
    (re.compile(r"\b(health|inspect\w*|regulat\w*|permit|compliance|safety)\b", re.I), "health requirements regulation inspection"),
    (re.compile(r"\b(finance|financial|account\w*|billing|budget|procurement|purchas\w*|cfo|treasur\w*)\b", re.I), "pricing cost billing paid plan enterprise budgets"),
    (re.compile(r"\b(engineer\w*|developer|devops|platform|architect\w*|technical|backend|software)\b", re.I), "documentation docs limits quotas runtime cpu memory architecture implementation"),
    (re.compile(r"\b(security|compliance|risk|audit|privacy|infosec|governance|legal)\b", re.I), "security compliance soc2 soc 2 iam encryption isolation data protection policy"),
)
ROLE_CORE = (
    (re.compile(r"\b(finance|financial|account\w*|billing|budget|procurement|purchas\w*|cfo|treasur\w*)\b", re.I),
     ("pricing", "billing", "cost")),
    (re.compile(r"\b(engineer\w*|developer|devops|platform|architect\w*|technical|backend|software)\b", re.I),
     ("limits", "quotas", "memory")),
    (re.compile(r"\b(security|compliance|risk|audit|privacy|infosec|governance|legal)\b", re.I),
     ("security", "isolation", "encryption")),
)
ROLE_SOURCE_HINTS = (
    (re.compile(r"\b(finance|financial|account\w*|billing|budget|procurement|purchas\w*|cfo|treasur\w*)\b", re.I),
     re.compile(r"pricing|plans?|billing|costs?|calculator|tco|budget|enterprise|fees?|charges?|free[- ]tier|paid", re.I)),
    (re.compile(r"\b(engineer\w*|developer|devops|platform|architect\w*|technical|backend|software)\b", re.I),
     re.compile(r"limits?|quotas?|runtime|concurrency|architecture|cpu|memory|deployment", re.I)),
    (re.compile(r"\b(security|compliance|risk|audit|privacy|infosec|governance|legal)\b", re.I),
     re.compile(r"security|compliance|trust|privacy|iam|encryption|isolation|shared[- ]responsibility|soc ?2|data protection|gdpr|hipaa|pci|fedramp|access control|key management|confidential", re.I)),
)

DEFAULT_WEIGHTS = {
    "bm25": 1.0,
    "exact_id": 2.5,
    "phrase_title": 1.2,
    "phrase_snippet": 0.6,
    "entity_host": 1.5,
    "entity_title_prefix": 0.8,
    "primary_source": 1.0,
    "update": 0.8,
    "empirical": 0.5,
    "listicle": -1.5,
    "role": 3.5,
    "role_source": 1.6,
    "recency": 1.25,
    "authority": 1.0,
    "official_ir": 2.2,
    "version_match": 1.5,
    "version_conflict": -1.2,
    "future": -2.5,
    "lts_match": 1.8,
    "aggregator": -1.2,
    "entity_coverage": 1.2,
}
YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
FY_RE = re.compile(r"\bFY\s?['’]?(\d{2}|\d{4})\b", re.I)
VERSION_QUERY_RE = re.compile(
    r"\b(?:postgresql|postgres|python|django|ruby|sqlite|golang|go|node(?:\.js)?|java|react|kubernetes|k8s|mysql|php|laravel|rails|numpy|pandas)\s+v?(\d+(?:\.\d+)*)\b",
    re.I,
)
DOTTED_VERSION_RE = re.compile(r"(?<![\d.])(\d+\.\d+(?:\.\d+)*)(?![\d.])")
AS_OF_RE = re.compile(r"\bas of\s+(?:([A-Za-z]+)\s+(\d{1,2}),?\s+(\d{4})|(\d{4})-(\d{2})-(\d{2}))", re.I)
MONTHS = {name: index for index, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december"), 1
)}
AGGREGATOR_HOSTS = (
    "scribd.com", "studocu.com", "coursehero.com", "quizlet.com", "slideshare.net", "issuu.com", "yumpu.com", "dokumen.pub",
    "capterra.com", "g2.com", "trustradius.com", "getapp.com", "softwareadvice.com",
)
ENTITY_SKIP = {
    "a", "an", "the", "this", "that", "these", "those", "i", "we", "you", "it", "my", "our", "your",
    "what", "which", "who", "whom", "whose", "how", "why", "when", "where", "is", "are", "was", "were",
    "do", "does", "did", "can", "could", "would", "should", "will", "find", "tell", "show", "give", "me",
    "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "first", "second", "third",
    "latest", "newest", "previous", "most", "recent", "next", "last",
}
INTENT_WEIGHTS = {
    "recall_notice": {
        "exact_id": 3.5,
        "entity_host": 2.5,
        "entity_title_prefix": 1.2,
        "primary_source": 2.0,
        "update": 1.6,
    },
    "official_rule": {
        "phrase_title": 1.5,
        "phrase_snippet": 0.8,
        "entity_host": 2.5,
        "entity_title_prefix": 1.2,
        "primary_source": 2.0,
        "update": 1.6,
        "listicle": -2.0,
    },
    "empirical_test": {
        "empirical": 2.2,
        "listicle": -2.5,
        "primary_source": 0.0,
    },
    "definition_role": {
        "listicle": 0.0,
        "role": 1.5,
    },
}


def clean_query(query):
    text = re.sub(r"\s+", " ", str(query)).strip()
    text = TEST_FRAMING_RE.sub("", text)
    text = FRAMING_RE.sub("", text)
    text = LEADING_ARTICLE_RE.sub("", text.strip(" ?"))
    return text.strip() or str(query).strip()


def core_query(query):
    tokens = [token for token in WORD_RE.findall(clean_query(query)) if token.lower() not in STOP_WORDS]
    return " ".join(tokens) or clean_query(query)


def entity_phrases(query):
    text = clean_query(query)
    phrases = []
    for match in re.finditer(r"\b[A-Z][\w'’-]*(?:\s+[A-Z][\w'’-]*)*\b", text):
        phrase = match.group(0).strip()
        parts = phrase.split()
        while parts and parts[0].lower() in ENTITY_SKIP:
            parts = parts[1:]
        phrase = " ".join(parts)
        if phrase and phrase not in phrases:
            phrases.append(phrase)
    return phrases


def role_expansion(role):
    if not role:
        return ""
    terms = []
    for pattern, expansion in ROLE_EXPANSIONS:
        if pattern.search(role):
            for term in expansion.split():
                if term not in terms:
                    terms.append(term)
    return " ".join(terms)


def role_core_terms(role):
    if not role:
        return set()
    for pattern, terms in ROLE_CORE:
        if pattern.search(role):
            return {normalize_term(term) for term in terms}
    return set()


def authority_targets(query):
    targets = []
    if SEC_QUERY_RE.search(query):
        targets.append("sec.gov")
    if LEGAL_QUERY_RE.search(query):
        targets.extend(["supreme.justia.com", "courtlistener.com", "law.cornell.edu", "supremecourt.gov", "loc.gov"])
    for pattern, hosts in AUTHORITY_DOMAINS:
        if pattern.search(query):
            targets.extend(hosts)
    if MULTIHOP_RE.search(query):
        targets.append("en.wikipedia.org")
    return list(dict.fromkeys(targets))


def _detect_form(text):
    value = (text or "").lower()
    if re.search(r"(?:^|[^a-z0-9])10[-\s]?k(?:[^a-z0-9]|$)", value) or re.search(r"10k(?=\.|_|-|$)", value):
        return "10-K"
    if re.search(r"(?:^|[^a-z0-9])10[-\s]?q(?:[^a-z0-9]|$)", value) or re.search(r"10q(?=\.|_|-|$)", value):
        return "10-Q"
    if re.search(r"(?:^|[^a-z0-9])8[-\s]?k(?:[^a-z0-9]|$)", value):
        return "8-K"
    if re.search(r"(?:^|[^a-z0-9])20[-\s]?f(?:[^a-z0-9]|$)", value):
        return "20-F"
    if re.search(r"\bdef\s*14a\b", value):
        return "DEF 14A"
    return None


def _query_form(query):
    form = _detect_form(query)
    if form:
        return form
    if re.search(r"\bannual report\b", query, re.I):
        return "10-K"
    if SEC_QUERY_RE.search(query):
        if re.search(r"\b(?:fiscal year|full[- ]year|fy\s?(?:19|20)\d{2})\b", query, re.I):
            return "10-K"
        if re.search(r"\bquarterly\b", query, re.I):
            return "10-Q"
    return None


def _years(text):
    value = str(text)
    years = {int(match.group(0)) for match in YEAR_RE.finditer(value)}
    for match in FY_RE.finditer(value):
        raw = match.group(1)
        years.add(int(raw) if len(raw) == 4 else 2000 + int(raw))
    return years


def _is_sec_match(query):
    return bool(SEC_QUERY_RE.search(query))


def aggregator_score(item):
    host = (urlsplit(item["url"]).hostname or "").lower()
    return 1.0 if any(host == name or host.endswith("." + name) for name in AGGREGATOR_HOSTS) else 0.0


def official_ir_score(item, query):
    financial = _is_sec_match(query) or re.search(r"\b(?:investor relations|annual report|earnings|financial results|balance sheet|cash flows?)\b", query, re.I)
    if not financial:
        return 0.0
    parts = urlsplit(item["url"])
    host = (parts.hostname or "").lower()
    if host.endswith("sec.gov") or host.endswith(".gov") or aggregator_score(item):
        return 0.0
    path = unquote(parts.path).lower()
    title = (item.get("title") or "").lower()
    if not re.search(r"investor|earnings|annual[-_]?report|balance[-_]?sheet|financial[-_ ](?:statements?|results?)|10-[kq]|sec[-_ ]filings?", f"{path} {title}"):
        return 0.0
    host_score, title_prefix = entity_features(item, entity_phrases(query))
    if not (host_score >= 0.5 or title_prefix >= 1 or host.startswith(("investors.", "ir."))):
        return 0.0
    years = _years(query)
    hay_years = _years(f"{path} {title}")
    if years:
        if hay_years and not (years & hay_years):
            return 0.0
        if not hay_years:
            return 0.4
    form = _query_form(query)
    hay_form = _detect_form(f"{path} {title}")
    if form and hay_form and hay_form != form:
        return 0.15
    return 1.0


def query_versions(query):
    versions = []
    for match in VERSION_QUERY_RE.finditer(query):
        version = match.group(1)
        if version not in versions:
            versions.append(version)
    for match in DOTTED_VERSION_RE.finditer(query):
        version = match.group(1)
        if version not in versions:
            versions.append(version)
    return versions


def as_of_date(query):
    match = AS_OF_RE.search(query)
    if not match:
        return None
    try:
        if match.group(4):
            return date(int(match.group(4)), int(match.group(5)), int(match.group(6)))
        month = MONTHS.get(match.group(1).lower())
        if month:
            return date(int(match.group(3)), month, int(match.group(2)))
    except ValueError:
        return None
    return None


def _version_present(hay, version):
    return bool(re.search(rf"(?<![\d.]){re.escape(version)}(?:\.\d+)*(?![\d.])", hay))


def date_match_features(item, query):
    hay = f"{item.get('title', '')} {item.get('url', '')} {item.get('snippet', '')}"
    versions = query_versions(query)
    years = _years(query)
    cutoff = as_of_date(query)
    version_match = 0.0
    version_conflict = 0.0
    future = 0.0
    if versions:
        if any(_version_present(hay, version) for version in versions):
            version_match = 1.0
        elif DOTTED_VERSION_RE.search(hay) or re.search(r"/v?\d{1,2}(?:\.\d+)?/", hay):
            version_conflict = 1.0
    if years:
        hay_years = _years(hay)
        if hay_years & years:
            version_match = 1.0
        elif hay_years:
            version_conflict = 1.0
    if cutoff is not None:
        item_date = item.get("date")
        if item_date:
            try:
                if date.fromisoformat(item_date) > cutoff:
                    future = 1.0
            except (TypeError, ValueError):
                pass
        if not future:
            hay_years = _years(hay)
            if hay_years and min(hay_years) > cutoff.year and not (years and hay_years & years):
                future = 1.0
    lts_match = 1.0 if "lts" in query.lower() and "lts" in hay.lower() else 0.0
    return version_match, version_conflict, future, lts_match


def authority_score(item, query):
    targets = authority_targets(query)
    if not targets:
        return 0.0
    parts = urlsplit(item["url"])
    host = (parts.hostname or "").lower()
    path = unquote(parts.path).lower()
    for target in targets:
        if host == target or host.endswith("." + target):
            if target == "sec.gov":
                if "/archives/edgar/" not in path:
                    return 0.6
                hay = f"{item.get('url', '')} {item.get('title', '')} {item.get('snippet', '')}"
                score = 1.0
                form = _query_form(query)
                if form:
                    found = _detect_form(hay)
                    if found and found != form:
                        return 0.15
                    if not found:
                        score = min(score, 0.5)
                years = _years(query)
                hay_years = _years(hay)
                if years:
                    if not (years & hay_years):
                        score = min(score, 0.3 if hay_years else 0.5)
                return score
            if target == "en.wikipedia.org":
                return 0.7
            return 1.0
    if host.endswith(".gov") or host.startswith("docs."):
        return 0.4
    return 0.0


def extra_queries(query, role=None):
    cleaned = clean_query(query)
    targets = authority_targets(query)
    search_text = f"{cleaned} {role_expansion(role) or role}" if role else cleaned
    extras = []
    domain = next((target for target in targets if target != "en.wikipedia.org"), None)
    if domain:
        value = f"{search_text} site:{domain}"
        if domain == "sec.gov" and "10-k" not in search_text.lower():
            value += " 10-K"
        extras.append(value)
    if "en.wikipedia.org" in targets:
        extras.append(f"{search_text} site:en.wikipedia.org")
    existing = {item.lower() for item in query_variants(query, role)}
    unique = []
    for value in extras:
        if value.lower() not in existing and value.lower() not in {item.lower() for item in unique}:
            unique.append(value)
    return unique[:2]


def _constraint_terms(query):
    terms = []

    def add(value):
        value = re.sub(r"\s+", " ", str(value)).strip()
        if value and value.lower() not in {item.lower() for item in terms}:
            terms.append(value)

    for match in AS_OF_RE.finditer(query):
        add(match.group(0))
    for match in FY_RE.finditer(query):
        add(match.group(0))
    for match in YEAR_RE.finditer(query):
        if str(match.group(0)) not in " ".join(terms):
            add(match.group(0))
    for match in VERSION_QUERY_RE.finditer(query):
        add(match.group(1))
    for match in DOTTED_VERSION_RE.finditer(query):
        if match.group(1) not in " ".join(terms):
            add(match.group(1))
    return terms


def query_variants(query, role=None):
    cleaned = clean_query(query)
    core = core_query(cleaned)
    constraints = _constraint_terms(query)
    entities = entity_phrases(query)
    if entities:
        broad = " ".join(entities)
    else:
        content = [token for token in WORD_RE.findall(cleaned) if token.lower() not in STOP_WORDS and not ID_RE.fullmatch(token)]
        broad = " ".join(content[:2]) if content else cleaned
    values = [cleaned, core, broad]
    _, hints = relation_hints(query)
    additions = []
    cleaned_lower = cleaned.lower()
    for term in hints:
        if term.lower() not in cleaned_lower and term not in additions:
            additions.append(term)
        if len(additions) >= 2:
            break
    if additions:
        values.insert(0, f"{cleaned} {' '.join(additions)}")
    if "go.dev" in authority_targets(query) and "golang" not in cleaned.lower():
        values.insert(0, re.sub(r"\bgo\b", "golang", cleaned, count=1, flags=re.I))
    if role:
        values.insert(0, f"{cleaned} {role_expansion(role) or role}")
    variants = []
    for value in values:
        value = re.sub(r"\s+", " ", value).strip()
        if value:
            missing = [term for term in constraints if term.lower() not in value.lower()]
            if missing:
                value = f"{value} {' '.join(missing)}"
            if value.lower() not in {item.lower() for item in variants}:
                variants.append(value)
    return variants


def detect_intent(query, role=None):
    text = query.lower()
    if re.search(r"\b(recall|notice|alert|safety|withdraw|supersedes?|lots?|lot\s+code)\b", text):
        return "recall_notice"
    if re.search(r"\b(register|ordinance|statute|regulation|law|legal|section|act|deposit|limit|rule|policy|county)\b", text):
        return "official_rule"
    if re.search(r"\b(based\s+on\s+a\s+real\s+test|real\s+test|benchmark|measured|tested|experiment)\b", text) or re.search(r"\bwhich\b.*\b(best|queue|tool|library|database|server)\b", text):
        return "empirical_test"
    if re.match(r"^(what\s+is|what\s+are|define|explain)\b", text.strip()):
        return "definition_role"
    return "general"


def weights_for(intent, max_age):
    weights = dict(DEFAULT_WEIGHTS)
    weights.update(INTENT_WEIGHTS.get(intent, {}))
    if max_age is not None:
        weights["recency"] = 1.5
    return weights


def canonical_url(url):
    try:
        parts = urlsplit(url)
    except Exception:
        return url
    query = []
    for key, value in parse_qsl(parts.query, keep_blank_values=True):
        low = key.lower()
        if low.startswith("utm_") or low in ("ref", "gclid", "fbclid"):
            continue
        if low in ("url", "u", "target") and value.startswith(("http://", "https://")):
            return canonical_url(value)
        query.append((key, value))
    path = parts.path.rstrip("/") or "/"
    netloc = parts.netloc.lower()
    if netloc == "docs.cloud.google.cn":
        netloc = "docs.cloud.google.com"
    return urlunsplit((parts.scheme.lower(), netloc, path, urlencode(sorted(query)), ""))


def _valid_url(base_url, href):
    try:
        url = canonical_url(urljoin(base_url, href))
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return None
        return url
    except Exception:
        return None


def _date_from(node):
    time_tag = node.find("time", attrs={"datetime": True})
    if not time_tag:
        return None
    match = re.match(r"^\d{4}-\d{2}-\d{2}", time_tag.get("datetime") or "")
    return match.group(0) if match else None


def _result_from_node(node, base_url):
    link = node.find("a", href=True)
    if not link or link.find_parent(["nav", "header", "footer"]):
        return None
    href = (link.get("href") or "").strip()
    if not href or href.startswith(("#", "javascript:", "mailto:")):
        return None
    url = _valid_url(base_url, href)
    if not url:
        return None
    title = visible_text(link)
    if not title:
        return None
    paragraph = node.find("p")
    snippet = visible_text(paragraph) if paragraph else ""
    if not snippet:
        snippet = visible_text(node).replace(title, "", 1).strip()
    return {"url": url, "title": title, "date": _date_from(node), "snippet": snippet[:600]}


def _parse_semantic(soup, base_url):
    results = []
    seen = set()
    for node in soup.select("main ol > li, ol > li, article, [role='listitem']"):
        item = _result_from_node(node, base_url)
        if item and item["url"] not in seen:
            seen.add(item["url"])
            results.append(item)
    return results


def _parse_links(soup, base_url):
    results = []
    seen = set()
    root = soup.find("main") or soup.body or soup
    for link in root.find_all("a", href=True):
        if link.find_parent(["nav", "header", "footer"]):
            continue
        href = (link.get("href") or "").strip()
        if not href or href.startswith(("#", "javascript:", "mailto:")):
            continue
        url = _valid_url(base_url, href)
        if not url or url in seen:
            continue
        title = visible_text(link)
        if len(title.split()) < 2 and urlsplit(url).path.count("/") < 2:
            continue
        parent = link.parent or link
        snippet = visible_text(parent).replace(title, "", 1).strip()
        results.append({"url": url, "title": title, "date": _date_from(parent), "snippet": snippet[:600]})
        seen.add(url)
    return results


def _collect_json_results(node, base_url, results, seen):
    if isinstance(node, dict):
        url = node.get("url") or node.get("href") or node.get("link")
        title = node.get("name") or node.get("title") or node.get("headline")
        if isinstance(url, str) and isinstance(title, str):
            resolved = _valid_url(base_url, url)
            if resolved and resolved not in seen:
                seen.add(resolved)
                results.append({
                    "url": resolved,
                    "title": title,
                    "date": None,
                    "snippet": str(node.get("description") or node.get("snippet") or "")[:600],
                })
        for value in node.values():
            _collect_json_results(value, base_url, results, seen)
    elif isinstance(node, list):
        for item in node:
            _collect_json_results(item, base_url, results, seen)


def _parse_embedded_json(html, base_url):
    results = []
    seen = set()
    for script in soup_of(html).find_all("script"):
        raw = script.string or script.get_text() or ""
        kind = (script.get("type") or "").lower()
        if not raw.strip() or ("json" not in kind and script.get("id") != "__NEXT_DATA__"):
            continue
        try:
            data = json.loads(raw)
        except Exception:
            continue
        _collect_json_results(data, base_url, results, seen)
    return results


def parse_search_results(html, base_url):
    soup = soup_of(html)
    results = _parse_semantic(soup, base_url)
    if not results:
        results = _parse_links(soup, base_url)
    if not results:
        results = _parse_embedded_json(html, base_url)
    return results


def query_url(search_url, query):
    return str(httpx.URL(search_url).copy_merge_params({"q": query}))


async def search_source(search_url, query):
    try:
        key = query_url(search_url, query)
        url = httpx.URL(key)
        if url.scheme not in ("http", "https") or not url.host:
            return []
    except Exception:
        return []
    if key in search_cache:
        return search_cache[key]
    try:
        async with make_client() as client:
            status, text, _ = await fetch_text(client, key, max_bytes=256 * 1024)
    except EngineError:
        return []
    if not (200 <= status < 300):
        return []
    results = parse_search_results(text, key)
    search_cache[key] = results
    return results


def _stem_set(text):
    return {normalize_term(word) for word in words(text)}


def _id_pattern(token):
    parts = re.split(r"([-_\s]+)", token)
    pattern = "".join(re.escape(part) if index % 2 == 0 else r"[-_\s]*" for index, part in enumerate(parts))
    return re.compile(rf"(?<![A-Za-z0-9]){pattern}(?![A-Za-z0-9])", re.I)


def query_phrases(query):
    cleaned = clean_query(query)
    phrases = []

    def add(value):
        value = re.sub(r"\s+", " ", value).strip(" ?").lower()
        if len(value) >= 4 and value not in phrases:
            phrases.append(value)

    add(cleaned)
    for entity in entity_phrases(query):
        add(entity)
    tokens = [token for token in WORD_RE.findall(cleaned) if token.lower() not in STOP_WORDS]
    for index in range(len(tokens) - 1):
        add(f"{tokens[index]} {tokens[index + 1]}")
    return phrases


def entity_features(item, entities):
    if not entities:
        return 0.0, 0.0
    host = re.sub(r"[^a-z0-9]", "", (urlsplit(item["url"]).hostname or "").lower())
    entity_words = []
    for entity in entities:
        for word in words(entity):
            if word not in entity_words:
                entity_words.append(word)
    host_hits = sum(1 for word in entity_words if len(word) >= 3 and word in host)
    host_score = host_hits / max(len(entity_words), 1)
    title = (item.get("title") or "").strip().lower()
    prefix = 1.0 if any(title.startswith(entity.lower()) or (entity.split() and title.startswith(entity.split()[0].lower())) for entity in entities) else 0.0
    return host_score, prefix


def entity_coverage_score(item, entities):
    if not entities:
        return 0.0
    terms = []
    for entity in entities:
        for word in re.findall(r"[a-z0-9]+", entity.lower()):
            if len(word) >= 3 and word not in terms:
                terms.append(word)
    if not terms:
        return 0.0
    hay = " ".join((item.get("title") or "", item.get("snippet") or "", item.get("url") or "")).lower()
    return sum(1 for term in terms if term in hay) / len(terms)


def primary_source_score(item):
    parts = urlsplit(item["url"])
    hay = f"{parts.hostname or ''} {unquote(parts.path)} {item.get('title') or ''}"
    return 1.0 if PRIMARY_RE.search(hay) else 0.0


def authority_feature(item, query):
    return authority_score(item, query)


def update_score(item):
    return 1.0 if UPDATE_RE.search(item.get("title") or "") else 0.0


def listicle_score(item):
    title = item.get("title") or ""
    host = (urlsplit(item["url"]).hostname or "").lower()
    return 1.0 if LISTICLE_RE.search(title) or AFFILIATE_HOST_RE.search(host) else 0.0


def empirical_score(item, listicle):
    hay = f"{item.get('title', '')} {item.get('snippet', '')}"
    if not EMP_VERB_RE.search(hay):
        return 0.0
    if EMP_UNIT_RE.search(hay):
        return 1.0
    if FIRST_PERSON_RE.search(hay) and not listicle:
        return 1.0
    return 0.0


def role_score(item, role_terms):
    if not role_terms:
        return 0.0
    parts = urlsplit(item["url"])
    title = item.get("title") or ""
    snippet = item.get("snippet") or ""
    path = unquote(parts.path)
    text_terms = _stem_set(f"{title} {snippet} {path}")
    hits = [term for term in role_terms if term in text_terms]
    if not hits:
        return 0.0
    score = len(hits) / len(role_terms)
    title_terms = _stem_set(title)
    title_hits = sum(1 for term in hits if term in title_terms)
    if title_hits:
        score = max(score, 0.5 + 0.5 * title_hits / len(role_terms))
    return min(1.0, score)


def role_source_score(item, role):
    if not role:
        return 0.0
    parts = urlsplit(item["url"])
    hay = f"{parts.hostname or ''} {unquote(parts.path)} {item.get('title', '')} {item.get('snippet', '')}"
    scores = [
        1.0 if source_pattern.search(hay) else 0.0
        for role_pattern, source_pattern in ROLE_SOURCE_HINTS
        if role_pattern.search(role)
    ]
    return max(scores) if scores else 0.0


def is_multihop_query(query):
    text = str(query or "")
    if not text:
        return False
    if MULTIHOP_CHAIN_RE.search(text):
        return True
    multi_entities = [phrase for phrase in entity_phrases(text) if len(phrase.split()) >= 2]
    if len(multi_entities) >= 2 and re.search(
        r"\b(?:who|born|birth|biography|designed|built|founded|created|named|prize|award|history|"
        r"connection|common|same|both|engineer|architect|designer|located|housed|invented|discovered)\b",
        text,
        re.I,
    ):
        return True
    return False


def _clean_bridge_phrase(phrase):
    value = re.sub(r"\s+", " ", str(phrase or "")).strip(" .,:;|-–—\"'()")
    parts = value.split()
    while parts and parts[0].lower() in ENTITY_SKIP:
        parts = parts[1:]
    return " ".join(parts)


def bridge_entities(results, query, limit=2):
    query_norm = {normalize_term(word) for word in words(query)}
    candidates = {}
    order = 0
    for result_index, item in enumerate(results[:6]):
        title = item.get("title") or ""
        snippet = item.get("snippet") or ""
        text = f"{title} {snippet}"
        relation_phrases = {
            _clean_bridge_phrase(match.group(1)).lower()
            for match in BRIDGE_RELATION_RE.finditer(text)
        }
        phrases = list(entity_phrases(text)) + [
            match.group(1) for match in BRIDGE_RELATION_RE.finditer(text)
        ]
        for raw_phrase in phrases:
            phrase = _clean_bridge_phrase(raw_phrase)
            phrase_words = words(phrase)
            if len(phrase_words) < 2:
                continue
            normalized = {normalize_term(word) for word in phrase_words}
            if not normalized or all(word in query_norm for word in normalized):
                continue
            low = phrase.lower()
            score = 0.0
            if low in relation_phrases:
                score += 2.5
            if low in title.lower():
                score += 0.75
            else:
                score += 0.25
            score += max(0.0, 1.0 - 0.2 * result_index)
            score += min(len(phrase_words), 3) * 0.1
            previous = candidates.get(low)
            if previous is None:
                candidates[low] = (score, order, phrase)
                order += 1
            elif score > previous[0]:
                candidates[low] = (score, previous[1], phrase)
    ranked = sorted(candidates.values(), key=lambda item: (-item[0], item[1]))
    return [phrase for _score, _order, phrase in ranked[:limit]]


def second_hop_query(bridge, query, limit=12):
    focus = [
        token for token in WORD_RE.findall(clean_query(query))
        if token.lower() not in STOP_WORDS
    ]
    focus = focus[:limit]
    tail = " ".join(focus) if focus else clean_query(query)
    return f"{bridge} {tail}".strip()


def recency_score(age):
    if age is None:
        return 0.0
    return max(-0.8, min(0.8, 0.8 - 0.4 * math.log1p(max(age, 0) / 30.0)))


def spam_score(item, duplicate_snippets=None):
    host = (urlsplit(item["url"]).hostname or "").lower()
    title = item.get("title") or ""
    score = 0.0
    if host.startswith("iir-"):
        score += 0.75
    if PASSAGE_TITLE_RE.match(title):
        score += 0.75
    elif TEMPLATE_TITLE_RE.match(title):
        score += 3.0
    if duplicate_snippets:
        key = " ".join(words(item.get("snippet") or ""))
        if len(key) >= 20 and duplicate_snippets.get(key, 0) > 1:
            score += 1.5
    return score


def bm25f_scores(items, query):
    query_terms = list(dict.fromkeys(normalize_term(word) for word in words(query)))
    if not items or not query_terms:
        return [0.0] * len(items)
    docs = []
    for item in items:
        parts = urlsplit(item["url"])
        path = unquote(parts.path)
        host = parts.hostname or ""
        title_terms = [normalize_term(word) for word in words(item.get("title") or "")]
        path_terms = [normalize_term(word) for word in words(f"{host} {path}")]
        snippet_terms = [normalize_term(word) for word in words(item.get("snippet") or "")]
        docs.append((title_terms, path_terms, snippet_terms))
    total = len(docs)
    avgdl = sum(3 * len(title) + 2 * len(path) + len(snippet) for title, path, snippet in docs) / max(total, 1) or 1.0
    k1, b = 1.5, 0.75
    doc_freq = {}
    for term in query_terms:
        doc_freq[term] = sum(1 for title, path, snippet in docs if term in title or term in path or term in snippet)
    raw = []
    for title, path, snippet in docs:
        dl = 3 * len(title) + 2 * len(path) + len(snippet)
        score = 0.0
        for term in query_terms:
            tf = 3 * title.count(term) + 2 * path.count(term) + snippet.count(term)
            if not tf:
                continue
            norm = 1 - b + b * dl / avgdl
            if total < 5:
                score += tf / (tf + k1 * norm)
            else:
                idf = math.log(1 + (total - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                score += idf * tf * (k1 + 1) / (tf + k1 * norm)
        raw.append(score)
    high = max(raw) if raw else 0.0
    return [4.0 * value / high if high else 0.0 for value in raw]


def _trust_from_features(features, spam):
    value = (
        0.45
        + 0.25 * features["primary_source"]
        + 0.12 * features["entity_host"]
        + 0.08 * features["update"]
        + 0.10 * features["empirical"]
        + 0.08 * features["authority"]
        + 0.10 * features["official_ir"]
        + 0.05 * features["version_match"]
        + 0.06 * features["role_source"]
        + 0.08 * features["entity_coverage"]
        - 0.15 * features["aggregator"]
        - 0.10 * features["future"]
        - 0.20 * features["listicle"]
        - (0.25 if spam else 0.0)
    )
    return round(min(0.95, max(0.05, value)) * 100) / 100


def _snippet_grams(snippet):
    tokens = words(snippet)
    if len(tokens) < 3:
        return set()
    return {tuple(tokens[index:index + 3]) for index in range(len(tokens) - 2)}


def _jaccard(first, second):
    return len(first & second) / len(first | second) if first and second else 0.0


def rank_candidates(items, query, role, max_age):
    unique = {}
    for raw in items:
        if not isinstance(raw, dict):
            continue
        url = canonical_url(str(raw.get("url") or ""))
        try:
            parts = urlsplit(url)
            if parts.scheme not in ("http", "https") or not parts.netloc:
                continue
        except Exception:
            continue
        title = str(raw.get("title") or "").strip()
        snippet = str(raw.get("snippet") or "").strip()
        if not title:
            continue
        item = {"url": url, "title": title, "date": raw.get("date"), "snippet": snippet}
        previous = unique.get(url)
        if previous is None:
            unique[url] = item
        elif len(snippet) > len(previous["snippet"]):
            previous["snippet"] = snippet
            previous["date"] = previous["date"] or item["date"]

    candidates = []
    for item in unique.values():
        age = age_days(item.get("date"))
        if max_age is not None and age is not None and age > max_age:
            continue
        item["age"] = age
        candidates.append(item)
    if not candidates:
        return []

    query_terms = {normalize_term(word) for word in words(query)}
    role_terms = role_core_terms(role) or {normalize_term(word) for word in words(role_expansion(role) or role or "")}
    exact_ids = list(dict.fromkeys(match.group(0) for match in ID_RE.finditer(query)))
    phrases = query_phrases(query)
    entities = entity_phrases(query)
    intent = detect_intent(query, role)
    weights = weights_for(intent, max_age)
    bm25_values = bm25f_scores(candidates, query)

    snippet_counts = {}
    for item in candidates:
        key = " ".join(words(item["snippet"]))
        if len(key) >= 20:
            snippet_counts[key] = snippet_counts.get(key, 0) + 1

    scored = []
    for item, bm25 in zip(candidates, bm25_values):
        title = item["title"]
        snippet = item["snippet"]
        parts = urlsplit(item["url"])
        path = unquote(parts.path)
        host = (parts.hostname or "").lower()
        title_terms = _stem_set(title)
        body_terms = _stem_set(f"{snippet} {path} {host}")
        hits = sum(1 for term in query_terms if term in title_terms or term in body_terms)
        coverage = entity_coverage_score(item, entities)
        if query_terms and not hits and not exact_ids and not entities:
            continue
        if entities and coverage == 0.0 and hits < 2:
            continue

        hay = f"{title} {item['url']} {snippet}"
        title_lower = title.lower()
        snippet_lower = snippet.lower()
        if exact_ids:
            found = sum(1 for token in exact_ids if _id_pattern(token).search(hay))
            exact_id = found / len(exact_ids)
        else:
            exact_id = 0.0
        phrase_title = sum(1 for phrase in phrases if phrase in title_lower) / len(phrases) if phrases else 0.0
        phrase_snippet = sum(1 for phrase in phrases if phrase in snippet_lower) / len(phrases) if phrases else 0.0
        entity_host, entity_title_prefix = entity_features(item, entities)
        primary = primary_source_score(item)
        authority = authority_feature(item, query)
        official_ir = official_ir_score(item, query)
        aggregator = aggregator_score(item)
        version_match, version_conflict, future, lts_match = date_match_features(item, query)
        update = update_score(item)
        listicle = listicle_score(item)
        empirical = empirical_score(item, listicle)
        role_match = role_score(item, role_terms)
        role_source = role_source_score(item, role)
        recency = recency_score(item["age"])
        spam = spam_score(item, snippet_counts)
        is_spam = spam >= 2.0

        features = {
            "bm25": bm25,
            "exact_id": exact_id,
            "phrase_title": phrase_title,
            "phrase_snippet": phrase_snippet,
            "entity_host": entity_host,
            "entity_title_prefix": entity_title_prefix,
            "primary_source": primary,
            "authority": authority,
            "official_ir": official_ir,
            "aggregator": aggregator,
            "version_match": version_match,
            "version_conflict": version_conflict,
            "future": future,
            "lts_match": lts_match,
            "update": update,
            "empirical": empirical,
            "listicle": listicle,
            "role": role_match,
            "role_source": role_source,
            "recency": recency,
            "entity_coverage": coverage,
        }
        score = sum(weights[name] * value for name, value in features.items())
        if is_spam:
            score -= 3.0
        scored.append({
            **item,
            "hits": hits,
            "trust": _trust_from_features(features, is_spam),
            "score": score,
            "features": features,
            "spam": is_spam,
            "spam_score": spam,
            "intent": intent,
        })

    non_spam = [item for item in scored if not item["spam"]]
    if len(non_spam) >= 2:
        scored = non_spam
    scored.sort(key=lambda item: (-item["score"], -item["trust"]))

    selected = []
    seen_snippets = []
    for item in scored:
        grams = _snippet_grams(item["snippet"])
        if grams and any(_jaccard(grams, other) > 0.75 for other in seen_snippets):
            continue
        if grams:
            seen_snippets.append(grams)
        selected.append(item)

    hosts = {(urlsplit(item["url"]).hostname or "").lower() for item in selected}
    if len(hosts) > 1:
        limited = []
        deferred = []
        host_counts = {}
        for item in selected:
            host = (urlsplit(item["url"]).hostname or "").lower()
            if len(limited) < 5 and host_counts.get(host, 0) >= 2:
                deferred.append(item)
                continue
            limited.append(item)
            host_counts[host] = host_counts.get(host, 0) + 1
        selected = limited + deferred
    return selected


def _why_excerpt(item, query, limit=90):
    text = " ".join(str(item.get("snippet") or item.get("title") or "").split())
    if not text or is_injection(text):
        return ""
    if len(text) <= limit:
        return text
    raw_terms = [word for word in re.findall(r"[A-Za-z0-9]+", query.lower()) if len(word) >= 3]
    low = text.lower()
    position = -1
    for term in raw_terms:
        position = low.find(term)
        if position >= 0:
            break
    start = 0 if position < 0 else max(0, position - 30)
    excerpt = text[start:start + limit].strip()
    if start > 0:
        excerpt = "…" + excerpt
    if start + limit < len(text):
        excerpt = excerpt + "…"
    return excerpt


def format_results(scored, limit=3, query=""):
    results = []
    for item in scored[:limit]:
        features = item["features"]
        signals = []
        if features["exact_id"] >= 1:
            signals.append("exact ID/number")
        elif features["exact_id"] > 0:
            signals.append("partial ID/number")
        if features["authority"] >= 1:
            signals.append("official domain")
        if features["official_ir"] >= 1:
            signals.append("official company source")
        if features["aggregator"] >= 1:
            signals.append("secondary document")
        if features["version_match"] >= 1:
            signals.append("version/date match")
        if features["version_conflict"] >= 1:
            signals.append("version/date mismatch")
        if features["future"] >= 1:
            signals.append("future release")
        if features["lts_match"] >= 1:
            signals.append("LTS release")
        if features["primary_source"] >= 1:
            signals.append("primary source")
        if features["entity_host"] >= 0.5 or features["entity_title_prefix"] >= 1:
            signals.append("entity source")
        if features["update"] >= 1:
            signals.append("updated/superseding")
        if features["empirical"] >= 1:
            signals.append("measured test")
        if features["role"] >= 0.5:
            signals.append("role match")
        if features.get("role_source", 0) >= 1:
            signals.append("role source match")
        if features["listicle"] >= 1:
            signals.append("listicle/affiliate")
        if item["spam"]:
            signals.append("spam-demoted")
        if not signals:
            signals.append("lexical match")
        label = "authoritative or measured source" if item["trust"] >= 0.65 else "low-trust or secondary source" if item["trust"] <= 0.35 else "relevant source"
        age_note = f" ({item['age']} days old)" if item["date"] and item["age"] is not None and item["age"] > 180 else ""
        date_note = f"dated {item['date']}{age_note}" if item["date"] else "no date found"
        plural = "" if item["hits"] == 1 else "s"
        why = f"Matches {item['hits']} query term{plural}; {', '.join(signals)}; {date_note}; {label}; trust {item['trust']}."
        excerpt = _why_excerpt(item, query)
        if excerpt:
            available = 300 - len(why) - len(' Excerpt: ""')
            if available >= 20:
                if len(excerpt) > available:
                    excerpt = excerpt[: available - 1].rstrip() + "…"
                why = why + f' Excerpt: "{excerpt}"'
        results.append({
            "url": item["url"],
            "title": item["title"],
            "date": item["date"],
            "trust": item["trust"],
            "why": why[:300],
        })
    return results


def rank_source_results(items, query, role=None, max_age=None):
    return format_results(rank_candidates(items, query, role, max_age), query=query)


async def find_source_results(search_url, query, role, max_age):
    variants = query_variants(query, role)
    collected = []
    seen = set()

    async def add_variant(variant):
        items = await search_source(search_url, variant)
        for item in items:
            key = canonical_url(item["url"])
            if key not in seen:
                seen.add(key)
                collected.append(item)

    for variant in variants[:2]:
        await add_variant(variant)
    scored = rank_candidates(collected, query, role, max_age)
    if not any(not item["spam"] for item in scored):
        for variant in variants[2:]:
            await add_variant(variant)
            scored = rank_candidates(collected, query, role, max_age)
            if any(not item["spam"] for item in scored):
                break
    return format_results(scored, query=query)
