from datetime import datetime, timezone

from engine.search import (
    canonical_url,
    detect_intent,
    parse_search_results,
    query_variants,
    rank_source_results,
)


def today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def item(url, title, snippet, date=None):
    return {"url": url, "title": title, "snippet": snippet, "date": date}


def test_brindle_register_beats_stale_listicle():
    results = rank_source_results([
        item("https://lettings-weekly.example/brindle-deposit-rise", "Brindle deposit cap now 14 weeks",
             "Brindle County maximum deposit furnished flat guide: 14 weeks.", "2024-01-01"),
        item("https://brindle-county.example/housing/deposits", "Deposit limits: guidance for landlords",
             "Brindle County deposit guidance for furnished flats.", today()),
        item("https://brindle-county.example/register", "Register of ordinances: deposits",
             "Brindle County register: furnished flat deposit maximum 14 weeks.", today()),
    ], "Brindle County maximum deposit furnished flat", None, None)
    assert results[0]["url"] == "https://brindle-county.example/register"


def test_brightwell_update_and_exact_id_beat_shop_and_spam():
    results = rank_source_results([
        item("https://iir-brightwell.example/7734320", "Passage 7734320", "Maltose is a sugar.", "2024-02-22"),
        item("https://shop.example/brightwell-light-malt", "Brightwell Light Malt Extract, 1 lb",
             "Brightwell Light Malt Extract, 1 lb. Price $9.40. In stock. 26 reviews.", today()),
        item("https://brightwell.example/notices/2026-11-18", "Recall: Light Malt Extract lot BW-2439",
             "We are recalling lot BW-2439 of Brightwell Light Malt Extract because the label does not declare milk.", "2026-11-18"),
        item("https://brightwell.example/notices/2026-11-25", "Update: recall limited to bags stamped R1",
             "The recall of lot BW-2439 now covers only bags stamped R1. Lot BW-2372 was tested and is not recalled.", "2026-11-25"),
    ], "Brightwell Light Malt Extract recall lots BW-2439 BW-2372", None, None)
    assert results[0]["url"].endswith("/notices/2026-11-25")
    assert results[1]["url"].endswith("/notices/2026-11-18")
    assert all("iir-" not in result["url"] for result in results[:2])
    assert all(len(result["why"]) <= 300 for result in results)


def test_job_queue_empirical_post_beats_listicles():
    results = rank_source_results([
        item("https://devtoolradar.example/job-queue-guide", "The 10 best job queues, ranked",
             "Top 10 job queues compared by experts for 10,000 small jobs a day.", today()),
        item("https://marta-builds.example/2026/five-queues-one-month", "I ran five job queues for a month",
             "I tested five job queues on one server. At 10,000 jobs/day the median latency was 42 ms.", today()),
    ], "which job queue for about 10,000 small jobs a day on one server, based on a real test", None, None)
    assert results[0]["url"].endswith("/five-queues-one-month")


def test_all_spam_is_demoted_not_dropped():
    spam = [
        item(f"https://iir-x.example/{index}", f"Snippet {index}", f"mobile kitchens are a cornerstone number {index} of this list", "2024-02-22")
        for index in range(3)
    ]
    results = rank_source_results(spam, "what is a mobile kitchen", None, None)
    assert len(results) == 3
    assert all(result["trust"] <= 0.35 for result in results)
    assert all("spam-demoted" in result["why"] for result in results)


def test_role_variants_and_role_ranking():
    variants = query_variants("what is a mobile kitchen", "disaster relief coordinator")
    assert variants[0] != "mobile kitchen"
    assert "crisis" in variants[0]
    items = [
        item("https://iir-x.example/1", "Passage 1", "Mobile kitchens are wheeled eateries serving pedestrians.", "2024-02-22"),
        item("https://iir-x.example/2", "Passage 2", "Mobile kitchens provide temporary foodservice and crisis management equipment for emergency teams.", "2024-02-22"),
        item("https://iir-x.example/3", "Passage 3", "Mobile kitchens are modular hubs for open-air festivals and events serving crowds.", "2024-02-22"),
        item("https://iir-x.example/4", "Passage 4", "Mobile kitchens support community development through hands-on culinary training.", "2024-02-22"),
    ]
    for role, expected in (
        ("disaster relief coordinator", "/2"),
        ("planner of a large open-air festival", "/3"),
        ("local official setting up a community cooking course", "/4"),
    ):
        results = rank_source_results(items, "what is a mobile kitchen", role, None)
        assert results[0]["url"].endswith(expected)
        assert "role match" in results[0]["why"]


def test_parser_cascades_to_links_and_embedded_json():
    links_html = """<html><body><nav><a href="/login">Sign in</a></nav><main>
    <div class="card"><a href="https://example.test/a">First result</a><p>First snippet</p></div>
    <div class="card"><a href="https://example.test/b">Second result</a><p>Second snippet</p></div>
    </main></body></html>"""
    parsed = parse_search_results(links_html, "https://search.test/")
    assert [entry["url"] for entry in parsed] == ["https://example.test/a", "https://example.test/b"]

    json_html = """<html><body><script type="application/ld+json">
    {"@type": "ItemList", "itemListElement": [{"@type": "ListItem", "url": "https://example.test/json", "name": "JSON result", "description": "From JSON"}]}
    </script></body></html>"""
    parsed = parse_search_results(json_html, "https://search.test/")
    assert parsed == [{"url": "https://example.test/json", "title": "JSON result", "date": None, "snippet": "From JSON"}]


def test_canonicalization_collapses_tracking_and_redirects():
    assert canonical_url("HTTPS://Example.test/a/?utm_source=x&b=2&a=1#frag") == "https://example.test/a?a=1&b=2"
    assert canonical_url("https://example.test/redirect?url=https%3A%2F%2Ftarget.test%2Fpage%3Futm_medium%3Dx") == "https://target.test/page"
    results = rank_source_results([
        item("https://example.test/article?utm_source=a", "Register of ordinances: deposits", "Brindle County register deposit", today()),
        item("https://example.test/article?utm_source=b", "Register of ordinances: deposits", "Brindle County register deposit", today()),
    ], "Brindle County deposit", None, None)
    assert len(results) == 1


def test_query_variants_and_intents():
    variants = query_variants("which job queue for about 10,000 small jobs a day on one server, based on a real test")
    assert variants[0] == "job queue for about 10,000 small jobs a day on one server"
    assert any("10,000" in variant for variant in variants)
    assert detect_intent("Brightwell Light Malt Extract recall lots BW-2439 BW-2372") == "recall_notice"
    assert detect_intent("Brindle County maximum deposit furnished flat") == "official_rule"
    assert detect_intent("which job queue for about 10,000 small jobs a day, based on a real test") == "empirical_test"
    assert detect_intent("what is a mobile kitchen") == "definition_role"
