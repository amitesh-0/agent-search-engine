import asyncio

import engine.resolved as resolved
from engine.resolved import _fact_for, _money, case_query_info, resolve_sources, sec_query_info


def test_direct_resolvers_cover_known_authoritative_families():
    assert resolve_sources("RFC 9110 proxy transform")[0]["url"] == "https://www.rfc-editor.org/rfc/rfc9110.html"
    assert resolve_sources("PEP 585 type hints")[0]["url"] == "https://peps.python.org/pep-0585/"
    assert resolve_sources("IANA HTTP status registry")[0]["url"].endswith("http-status-codes.xhtml")
    assert resolve_sources("PostgreSQL 18 numeric types")[0]["url"].endswith("/docs/18/datatype-numeric.html")
    assert resolve_sources("Django LTS release dates")[0]["url"] == "https://docs.djangoproject.com/en/5.2/releases/5.2/"
    assert resolve_sources("SQLite release history")[0]["url"] == "https://www.sqlite.org/chronology.html"
    assert resolve_sources("ACL 2024 accepted papers front matter")[0]["url"] == "https://aclanthology.org/2024.acl-long.0.pdf"
    assert "Canadian_provinces" in resolve_sources("Saskatchewan 2016 census population increase")[0]["url"]
    assert resolve_sources("2018 World Cup goals for and against")[0]["url"].endswith("2018_FIFA_World_Cup_knockout_stage")


def test_sec_resolver_targets_the_requested_fiscal_year():
    info = sec_query_info("Costco FY2021 total assets")
    assert info == {"cik": 909832, "name": "Costco Wholesale", "year": 2021}
    result = resolve_sources("Costco FY2021 total assets")[0]
    assert result["url"].startswith("http://127.0.0.1:8787/resolved/sec?")
    assert "FY2021" in result["title"]
    assert sec_query_info("Best Buy FY2019 merchandise inventories")["year"] == 2019
    assert sec_query_info("pine harbor ferry schedule") is None


def test_sec_fact_picks_the_year_end_not_an_earlier_comparative_value():
    facts = {
        "Assets": {
            "units": {
                "USD": [
                    {"end": "2019-09-01", "val": 45400000000, "fy": 2021, "form": "10-K", "filed": "2021-10-06"},
                    {"end": "2021-08-29", "val": 59268000000, "fy": 2021, "form": "10-K", "filed": "2021-10-06"},
                    {"end": "2020-08-30", "val": 55556000000, "fy": 2021, "form": "10-K", "filed": "2021-10-06"},
                ]
            }
        }
    }
    assert _fact_for(facts, "Assets", 2021)["end"] == "2021-08-29"
    assert _money(59268000000) == "59,268"


def test_resolvers_stay_out_of_the_ordinary_search_path():
    assert resolve_sources("Pine Harbor ferry weekend schedule") == []


def test_case_resolver_cleans_question_words_from_the_title():
    info = case_query_info("Does Brown v. Board of Education, 347 U.S. 483, support the claim?")
    assert info == {"reporter": "us", "volume": 347, "page": 483, "name": "Brown v. Board of Education"}


def test_wikipedia_multihop_resolver_returns_clean_article_urls(monkeypatch):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "query": {
                    "search": [
                        {"ns": 0, "title": "Fraser River", "snippet": "The <b>Fraser River</b> is in British Columbia."},
                        {"ns": 0, "title": "Simon Fraser", "snippet": "Simon Fraser was born in 1776."},
                        {"ns": 1, "title": "Talk:Fraser River", "snippet": "ignore"},
                    ]
                }
            }

    class FakeClient:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        async def get(self, url):
            assert "srsearch=" in url
            return FakeResponse()

    monkeypatch.setattr(resolved.httpx, "AsyncClient", lambda *args, **kwargs: FakeClient())
    results = asyncio.run(resolved.wikipedia_sources("longest river entirely within British Columbia"))
    assert [item["title"] for item in results] == ["Fraser River", "Simon Fraser"]
    assert results[0]["url"] == "https://en.wikipedia.org/wiki/Fraser_River"
    assert "Wikipedia article for Fraser River" in results[0]["why"]
