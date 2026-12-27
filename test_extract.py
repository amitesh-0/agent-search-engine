import asyncio

import httpx

from engine.contract import ALLOWED_WARNING_CODES
from engine.extract import _unique_id, inspect_page, inspect_pdf, order_slices_by_query, query_warnings
from engine.fetch import fetch_document, fetch_text, markdown_html


def make_pdf(text):
    escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    stream = f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(output)


def test_fetch_document_keeps_large_html_and_detects_pdf():
    large = "x" * 300_000

    def handler(request):
        if request.url.path == "/file":
            return httpx.Response(200, content=b"%PDF-1.4\nsmall", headers={"content-type": "application/octet-stream"})
        return httpx.Response(200, content=large.encode(), headers={"content-type": "text/html; charset=utf-8"})

    async def scenario():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            large_result = await fetch_document(client, "https://example.test/large")
            pdf_result = await fetch_document(client, "https://example.test/file")
            limited = await fetch_text(client, "https://example.test/large", max_bytes=1000)
        return large_result, pdf_result, limited

    large_result, pdf_result, limited = asyncio.run(scenario())
    assert large_result[0] == 200 and large_result[1] == "html"
    assert len(large_result[2]) == 300_000 and large_result[3] is False
    assert pdf_result[1] == "pdf" and pdf_result[2].startswith(b"%PDF-")
    assert limited[0] == 200 and len(limited[1]) == 1000 and limited[2] is True


def test_large_page_keeps_tail_fact():
    filler = " ".join(f"filler{index}" for index in range(50))
    html = "<main><h1>Long report</h1>" + f"<p>{filler}</p>" * 600 + "<h2>End</h2><p>tail-marker-fact</p></main>"
    assert len(html.encode()) > 200_000
    page = inspect_page(html)
    assert len(page["slices"]) > 10
    assert any("tail-marker-fact" in item["content"] for item in page["slices"])
    assert not any(warning["code"] == "partial" for warning in page["warnings"])


def test_short_nested_page_merges_sections_and_table_into_one_slice():
    html = """<main><section id="outer">
      <h1>I ran five job queues for a month</h1><p>Intro paragraph with context.</p>
      <h2>Test setup</h2><p>Setup used 10,000 jobs per day on one server.</p>
      <h2>Results</h2><table><thead><tr><th>Queue</th><th>Jobs/day</th></tr></thead>
        <tbody><tr><td>Alpha</td><td>11,500</td></tr></tbody></table>
      <h2>Conclusion</h2><p>Conclusion marker with the final recommendation.</p>
    </section></main>"""
    page = inspect_page(html)
    slices = page["slices"]
    assert len(slices) == 1
    assert slices[0]["meta"]["kind"] == "table"
    content = slices[0]["content"]
    assert "Intro paragraph" in content
    assert "Setup used 10,000" in content
    assert "Alpha | 11,500" in content
    assert "final recommendation" in content
    assert content.index("Intro paragraph") < content.index("Setup used 10,000") < content.index("Alpha | 11,500") < content.index("final recommendation")


def test_long_paragraph_and_table_split_with_order_and_repeated_header():
    long_text = " ".join(f"sentence{index}." for index in range(2400))
    rows = "".join(f"<tr><td>row{index}</td><td>{'data ' * 20}</td></tr>" for index in range(120))
    html = f"""<main><h1>Long content</h1><p>{long_text}</p>
      <h2>Data table</h2><table><thead><tr><th>Item</th><th>Value</th></tr></thead><tbody>{rows}</tbody></table></main>"""
    page = inspect_page(html)
    slices = page["slices"]
    paragraph_slices = [
        item for item in slices
        if "sentence0." in item["content"] or "sentence1000." in item["content"] or "sentence2399." in item["content"]
    ]
    assert len(paragraph_slices) >= 3
    joined = "\n".join(item["content"] for item in slices)
    assert joined.index("sentence0.") < joined.index("sentence1000.") < joined.index("sentence2399.")
    assert all(item["meta"]["tokens"] <= 1300 for item in slices)
    table_slices = [item for item in slices if item["meta"]["kind"] == "table"]
    assert len(table_slices) >= 2
    assert all(item["content"].splitlines()[1] == "Item | Value" for item in table_slices)
    assert "row0" in table_slices[0]["content"]
    assert "row119" in table_slices[-1]["content"]


def test_sec_style_bold_headings_produce_semantic_titles():
    html = """<main>
      <div style="text-align:center"><span style="font-weight:700">ACME CORPORATION</span></div>
      <div style="text-align:center"><span style="font-weight:700">CONSOLIDATED BALANCE SHEETS</span></div>
      <div style="text-align:center"><span style="font-weight:700">(amounts in millions)</span></div>
      <div><table><thead><tr><th>Item</th><th>2025</th></tr></thead>
        <tbody><tr><td>Assets</td><td>100</td></tr><tr><td>Liabilities</td><td>40</td></tr></tbody></table></div>
      <div><span style="font-weight:700">CONSOLIDATED STATEMENTS OF OPERATIONS</span></div>
      <div><p>Revenues were 500 million.</p></div>
    </main>"""
    page = inspect_page(html)
    slices = page["slices"]
    assert len(slices) == 1
    title = slices[0]["meta"]["title"]
    assert "Consolidated Balance Sheets" in title
    assert "Consolidated Statements of Operations" in slices[0]["content"]
    assert all(len(item["content"].split()) > 2 for item in slices)
    balance = next(item for item in slices if item["meta"]["kind"] == "table")
    assert "Assets | 100" in balance["content"]
    assert "(amounts in millions)" in balance["content"]


def test_scraped_markdown_merges_leading_headings_into_content_slice():
    html = markdown_html("# Brown v. Board of Education | 347 U.S. 483 (1954)\n\n## U.S. Supreme Court\n\nThe Court held that segregated schools are unconstitutional.\n")
    page = inspect_page(html)
    assert len(page["slices"]) == 1
    item = page["slices"][0]
    assert "unconstitutional" in item["content"]
    assert "Brown v. Board" in item["meta"]["title"]
    assert "U.S. Supreme Court" in item["meta"]["title"]


def test_pdf_extracts_text_and_warns_on_invalid_pdf():
    text = "The quarterly report confirms that mobile kitchen grants total forty two units for the region this year and supplies are ready now."
    page = inspect_pdf(make_pdf(text))
    assert [item["meta"]["slice_id"] for item in page["slices"]] == ["page-1"]
    assert "mobile kitchen grants" in page["slices"][0]["content"]
    assert page["warnings"] == []

    broken = inspect_pdf(b"not a pdf")
    assert broken["slices"] == []
    assert any(warning["code"] == "partial" for warning in broken["warnings"])


def test_table_expands_rowspan_and_colspan():
    html = """<main><h1>Medal table</h1><table>
      <thead><tr><th>Country</th><th>Medal</th><th>Count</th></tr></thead>
      <tbody>
        <tr><td rowspan="2">France</td><td>Silver</td><td>2</td></tr>
        <tr><td>Bronze</td><td>3</td></tr>
        <tr><td colspan="2">Total</td><td>5</td></tr>
      </tbody></table></main>"""
    slices = inspect_page(html)["slices"]
    content = "\n".join(item["content"] for item in slices if item["meta"]["kind"] == "table")
    assert "France | Silver | 2" in content
    assert "France | Bronze | 3" in content
    assert "Total | 5" in content


def test_markdown_pipe_tables_become_real_table_slices():
    markdown = """# Queue benchmark

| Queue | Lost jobs | Memory (MB) |
| --- | ---: | ---: |
| Windlass | 30 | 240 |
| Millrace | 0 | 110 |

Millrace used the least memory.
"""
    page = inspect_page(markdown_html(markdown))
    slices = page["slices"]
    assert any(item["meta"]["kind"] == "table" for item in slices)
    content = "\n".join(item["content"] for item in slices)
    assert "Queue | Lost jobs | Memory (MB)" in content
    assert "Windlass | 30 | 240" in content
    assert "Millrace | 0 | 110" in content


def test_unique_ids_never_collide_with_derived_suffixes():
    used = set()
    ids = [_unique_id("same-title", used) for _ in range(4)]
    assert ids == ["same-title", "same-title-2", "same-title-3", "same-title-4"]
    extra = _unique_id("same-title-2", used)
    assert extra == "same-title-2-2"
    assert len(used) == 5


def make_pdf_pages(texts):
    streams = []
    for text in texts:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        streams.append(f"BT /F1 12 Tf 72 720 Td ({escaped}) Tj ET".encode("ascii"))
    page_ids = [4 + 2 * index for index in range(len(texts))]
    kids = " ".join(f"{page_id} 0 R" for page_id in page_ids)
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count {len(texts)} >>".encode("ascii"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    for page_id, stream in zip(page_ids, streams):
        objects.append(
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {page_id + 1} 0 R >>".encode("ascii")
        )
        objects.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(output)


def test_small_pdf_merges_pages_and_uses_semantic_titles():
    data = make_pdf_pages([
        "CONDENSED CONSOLIDATED STATEMENTS OF OPERATIONS\nRevenues were 500 million this quarter from product sales.",
        "CONDENSED CONSOLIDATED BALANCE SHEETS\nCash and cash equivalents 34,704. Short-term investments 76,558.",
    ])
    page = inspect_pdf(data)
    assert len(page["slices"]) == 1
    item = page["slices"][0]
    assert item["meta"]["slice_id"] == "page-1"
    assert "Balance Sheets" in item["content"]
    assert "76,558" in item["content"]
    assert "Revenues were 500 million" in item["content"]


def test_table_preserves_empty_cells_multirow_headers_context_and_facts():
    html = """<main>
      <h1>Acme Corporation</h1>
      <div style="font-weight:700">(dollars in millions)</div>
      <table>
        <thead>
          <tr><th rowspan="2">Item</th><th colspan="2">Fiscal year</th></tr>
          <tr><th>2023</th><th>2022</th></tr>
        </thead>
        <tbody>
          <tr><td>Cash and cash equivalents</td><td></td><td>34,704</td></tr>
          <tr><td>Short-term investments</td><td>76,558</td><td>90,826</td></tr>
        </tbody>
      </table>
    </main>"""
    slices = inspect_page(html)["slices"]
    content = "\n".join(item["content"] for item in slices if item["meta"]["kind"] == "table")
    assert "Item | Fiscal year 2023 | Fiscal year 2022" in content
    assert "(dollars in millions)" in content
    assert "Cash and cash equivalents |  | 34,704" in content
    assert "Cash and cash equivalents — Fiscal year 2022: 34,704" in content
    assert "Fiscal year 2023: 76,558; Fiscal year 2022: 90,826" in content


def test_split_text_adds_sentence_overlap_between_adjacent_slices():
    sentences = " ".join(f"marker{index:03d} fact sentence number {index}." for index in range(400))
    page = inspect_page(f"<main><h1>Long narrative</h1><p>{sentences}</p></main>")
    slices = page["slices"]
    assert len(slices) >= 2
    repeated = any(
        f"marker{index:03d} fact sentence number {index}." in slices[0]["content"]
        and f"marker{index:03d} fact sentence number {index}." in slices[1]["content"]
        for index in range(400)
    )
    assert repeated


def test_page_date_reads_jsonld_and_visible_release_lines():
    jsonld = """<html><head><script type="application/ld+json">
      {"@type": "Article", "datePublished": "2024-05-06T10:00:00Z"}
    </script></head><body><main><h1>Release notes</h1><p>Content here.</p></main></body></html>"""
    page = inspect_page(jsonld)
    assert page["date"] == "2024-05-06"
    assert page["dates"]["published"] == "2024-05-06"
    visible = """<main><h1>SQLite Release 3.49.1</h1><p>Released February 6, 2025. This release adds improvements.</p>
      <p>More details are listed here for readers of the release notes.</p></main>"""
    assert inspect_page(visible)["date"] == "2025-02-06"


def test_query_warnings_stay_within_the_contract_codes():
    future_html = """<html><head><script type="application/ld+json">
      {"@type": "Article", "datePublished": "2026-10-01"}
    </script></head><body><main><h1>SQLite Release 3.54.1</h1>
      <p>This release adds improvements for readers of the release notes.</p></main></body></html>"""
    page = inspect_page(future_html, query="SQLite release history as of June 1 2025")
    assert {warning["code"] for warning in page["warnings"]} <= ALLOWED_WARNING_CODES
    assert any(warning["code"] == "other" for warning in page["warnings"])

    version_html = """<main><h1>PostgreSQL 19 Documentation: Numeric Types</h1>
      <p>Double precision uses 8 bytes and 15 decimal digits of precision.</p></main>"""
    page = inspect_page(version_html, query="PostgreSQL 18 numeric types double precision decimal digits")
    assert {warning["code"] for warning in page["warnings"]} <= ALLOWED_WARNING_CODES
    assert not any(warning["code"] == "version_mismatch" for warning in page["warnings"])

    period_html = """<main><h1>FY2024 Q4 Balance Sheets</h1>
      <p>Cash and short-term investments for the fiscal year ended June 30, 2024.</p></main>"""
    page = inspect_page(period_html, query="Microsoft FY2023 annual report balance sheet cash")
    assert {warning["code"] for warning in page["warnings"]} <= ALLOWED_WARNING_CODES
    assert any(warning["code"] == "other" for warning in page["warnings"])


def test_undated_sec_tables_do_not_emit_noisy_period_or_date_warnings():
    cases = [
        ("Costco Wholesale Corporation FY2021 Form 10-K Consolidated Balance Sheets total assets", "Costco Wholesale", "Aug. 29, 2021", "Aug. 30, 2020", "TOTAL ASSETS"),
        ("Best Buy FY2019 Form 10-K Consolidated Balance Sheets merchandise inventories total current assets February 2 2019", "Best Buy", "Feb. 2, 2019", "Feb. 3, 2018", "Merchandise inventories"),
        ("The Boeing Company FY2018 Form 10-K Consolidated Statements of Financial Position property plant and equipment net December 31 2018", "Boeing", "Dec. 31, 2018", "Dec. 31, 2017", "Property and equipment, net"),
        ("Intel Corporation FY2022 Form 10-K Consolidated Balance Sheets Total current assets December 31 2022", "Intel", "Dec. 31, 2022", "Dec. 25, 2021", "Total current assets"),
        ("IBM 2023 annual report Consolidated Balance Sheet asset Deferred taxes December 31 2023", "IBM", "Dec. 31, 2023", "Dec. 31, 2022", "Deferred taxes"),
        ("Apple FY2023 Form 10-K Consolidated Balance Sheets total assets September 30 2023", "Apple", "Sep. 30, 2023", "Sep. 24, 2022", "Total assets"),
    ]
    for query, company, current, prior, row in cases:
        html = f"""<main><h1>IDEA: XBRL DOCUMENT</h1>
          <table><thead><tr><th>{row}</th><th>{current}</th><th>{prior}</th></tr></thead>
          <tbody><tr><td>{row}</td><td>1,234</td><td>1,111</td></tr>
          <tr><td>Total current assets</td><td>500</td><td>450</td></tr></tbody></table>
          <p>{company} Consolidated Balance Sheets - USD ($) $ in Millions</p></main>"""
        page = inspect_page(html, query=query)
        codes = {warning["code"] for warning in page["warnings"]}
        assert "date_unknown" not in codes
        assert "period_mismatch" not in codes
        url = "https://www.sec.gov/Archives/edgar/data/1/000000000000000001/R4.htm"
        api_codes = {warning["code"] for warning in query_warnings(page, query, url=url)}
        assert "date_unknown" not in api_codes
        assert "period_mismatch" not in api_codes


def test_explicit_wrong_sec_period_still_warns():
    html = """<main><h1>IDEA: XBRL DOCUMENT</h1>
      <table><thead><tr><th>Item</th><th>Dec. 31, 2022</th><th>Dec. 31, 2021</th></tr></thead>
      <tbody><tr><td>Deferred taxes</td><td>100</td><td>90</td></tr></tbody></table></main>"""
    query = "IBM 2023 annual report Consolidated Balance Sheet asset Deferred taxes December 31 2023"
    page = inspect_page(html, query=query)
    assert any(warning["code"] == "other" for warning in page["warnings"])
    url = "https://www.sec.gov/Archives/edgar/data/51143/000005114324000012/R5.htm"
    assert any(warning["code"] == "other" for warning in query_warnings(page, query, url=url))


def make_pdf_textops(operations):
    commands = ["BT /F1 12 Tf"]
    for x, y, text in operations:
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        commands.append(f"1 0 0 1 {x} {y} Tm ({escaped}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    output = bytearray(b"%PDF-1.4\n")
    offsets = []
    for index, body in enumerate(objects, 1):
        offsets.append(len(output))
        output += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(output)
    output += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    for offset in offsets:
        output += f"{offset:010d} 00000 n \n".encode()
    output += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(output)


def test_pdf_coordinate_reconstruction_preserves_table_columns_and_facts():
    data = make_pdf_textops([
        (72, 760, "CONSOLIDATED BALANCE SHEETS"),
        (72, 730, "Item"), (250, 730, "2023"), (350, 730, "2022"),
        (72, 710, "Cash and cash equivalents"), (250, 710, "34,704"), (350, 710, "13,931"),
        (72, 690, "Short-term investments"), (250, 690, "76,558"), (350, 690, "90,826"),
    ])
    page = inspect_pdf(data)
    content = "\n".join(item["content"] for item in page["slices"])
    assert "Item | 2023 | 2022" in content
    assert "Cash and cash equivalents | 34,704 | 13,931" in content
    assert "Cash and cash equivalents — 2023: 34,704; 2022: 13,931" in content


def test_query_aware_ordering_uses_relation_hints_and_dates():
    filler = " ".join(f"filler{index} background sentence." for index in range(300))
    html = f"""<main>
      <h2>History</h2><p>{filler}</p>
      <h2>Namesake</h2><p>The landmark is named after engineer Example Person, who was born on March 14, 1832 in Dijon.</p>
      <h2>Other</h2><p>{filler}</p>
    </main>"""
    query = "Eiffel Tower namesake engineer birth year"
    slices = inspect_page(html)["slices"]
    assert len(slices) >= 2
    ordered = order_slices_by_query(slices, query)
    assert "Namesake" in ordered[0]["meta"]["title"]
    assert "1832" in ordered[0]["content"]


def test_claim_evidence_prefers_majority_holding_and_adds_key_evidence():
    html = """<main>
      <h2>Syllabus</h2><p>The syllabus describes the procedural history and the claims raised by the parties.</p>
      <h2>Dissent</h2><p>The dissent argues that the majority reaches the wrong result on the claim.</p>
      <h2>Majority Opinion</h2><p>The Court held that racially segregated public schools are unconstitutional and violate equal protection.</p>
    </main>"""
    query = "Does Brown v. Board of Education back the claim that segregated schools are unconstitutional?"
    slices = inspect_page(html)["slices"]
    ordered = order_slices_by_query(slices, query)
    content = ordered[0]["content"]
    assert "Key evidence:" in content
    assert "unconstitutional" in content
    assert "Dissent" not in ordered[0]["meta"]["title"]


def test_legal_evidence_skips_argument_and_statute_for_the_holding():
    html = """<main>
      <h2>Question</h2><p>We come then to the question presented: does segregation deprive plaintiffs of equal protection?</p>
      <h2>Argument</h2><p>Plaintiffs contend that segregated public schools deprive them of equal protection.</p>
      <h2>Statute</h2><p>Whereas the legislature directed the Board to prescribe the courses of study for the public schools.</p>
      <h2>Majority Opinion</h2><p>Separate educational facilities are inherently unequal.</p>
    </main>"""
    query = "Does Brown v. Board of Education back the claim that segregated schools are unconstitutional?"
    ordered = order_slices_by_query(inspect_page(html)["slices"], query)
    content = ordered[0]["content"]
    assert "Separate educational facilities are inherently unequal." in content
    assert "Plaintiffs contend" not in content
    assert "courses of study" not in content


def test_table_evidence_selects_matching_rows_for_multi_entity_query():
    html = """<main><h1>HTTP status registry</h1>
      <table><thead><tr><th>Code</th><th>Name</th></tr></thead><tbody>
        <tr><td>421</td><td>Misdirected Request</td></tr>
        <tr><td>422</td><td>Unprocessable Content</td></tr>
        <tr><td>425</td><td>Too Early</td></tr>
        <tr><td>404</td><td>Not Found</td></tr>
      </tbody></table></main>"""
    slices = inspect_page(html)["slices"]
    ordered = order_slices_by_query(slices, "IANA three easily confused HTTP errors 421 422 425")
    content = ordered[0]["content"]
    assert "Relevant table rows:" in content
    excerpt = content.split("Relevant table rows:\n", 1)[1].split("HTTP status registry", 1)[0]
    assert "421 — Name: Misdirected Request" in excerpt
    assert "425 — Name: Too Early" in excerpt
    assert "404" not in excerpt


def test_timeline_evidence_selects_two_newest_series():
    html = """<main><h1>Django release notes</h1>
      <p>Django 5.2 was released on April 2, 2025.</p>
      <p>Django 5.1 was released on August 7, 2024.</p>
      <p>Django 6.0 was released on December 3, 2025.</p>
    </main>"""
    slices = inspect_page(html)["slices"]
    ordered = order_slices_by_query(slices, "Release dates of the two newest Django series")
    content = ordered[0]["content"]
    timeline_line = next(line for line in content.splitlines() if line.startswith("Release timeline:"))
    assert "Django 6.0" in timeline_line
    assert "Django 5.2" in timeline_line
    assert "Django 5.1" not in timeline_line


def _balance_sheet_html(periods, rows):
    headers = "".join(f"<th>{cell}</th>" for cell in ["Item", *periods])
    body = "".join(
        "<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f"<main><h1>Consolidated Balance Sheets - USD ($) $ in Millions</h1><table><thead><tr>{headers}</tr></thead><tbody>{body}</tbody></table></main>"


def test_sec_balance_sheet_facts_extract_requested_concepts_and_periods():
    cases = [
        (
            "Costco Wholesale Corporation FY2021 Form 10-K Consolidated Balance Sheets total assets August 29 2021",
            ["Aug. 29, 2021", "Aug. 30, 2020"],
            [("TOTAL ASSETS", "$ 59,268", "$ 55,556")],
            ["Total assets — Aug. 29, 2021: $ 59,268"],
        ),
        (
            "Best Buy FY2019 Form 10-K Consolidated Balance Sheets merchandise inventories total current assets February 2 2019 February 3 2018",
            ["Feb. 2, 2019", "Feb. 3, 2018"],
            [
                ("Merchandise inventories", "5,174", "5,209"),
                ("Total current assets", "8,399", "9,196"),
            ],
            [
                "Inventories — Feb. 2, 2019: 5,174; Feb. 3, 2018: 5,209",
                "Total current assets — Feb. 2, 2019: 8,399; Feb. 3, 2018: 9,196",
            ],
        ),
        (
            "The Boeing Company FY2018 Form 10-K Consolidated Statements of Financial Position property plant and equipment net December 31 2018",
            ["Dec. 31, 2018", "Dec. 31, 2017"],
            [("Property and Equipment, net", "13,000", "12,000")],
            ["Property and Equipment, net — Dec. 31, 2018: 13,000"],
        ),
        (
            "Intel Corporation FY2022 Form 10-K Consolidated Balance Sheets Total current assets as of December 31, 2022",
            ["Dec. 31, 2022", "Dec. 25, 2021"],
            [("Total current assets", "50,000", "48,000")],
            ["Total current assets — Dec. 31, 2022: 50,000"],
        ),
        (
            "IBM 2023 annual report Consolidated Balance Sheet asset Deferred taxes December 31 2023",
            ["Dec. 31, 2023", "Dec. 31, 2022"],
            [("Deferred taxes", "6,000", "5,000")],
            ["Deferred tax assets — Dec. 31, 2023: 6,000"],
        ),
        (
            "Apple FY2023 Form 10-K Consolidated Balance Sheets total assets September 30 2023",
            ["Sep. 30, 2023", "Sep. 24, 2022"],
            [("Total assets", "352,583", "352,755")],
            ["Total assets — Sep. 30, 2023: 352,583"],
        ),
        (
            "Starbucks Corporation FY2023 Form 10-K Consolidated Balance Sheets Inventories Total current assets October 1, 2023 October 2, 2022",
            ["Oct. 1, 2023", "Oct. 2, 2022"],
            [
                ("Inventories", "1,806", "2,177"),
                ("Total current assets", "7,300", "7,600"),
            ],
            [
                "Inventories — Oct. 1, 2023: 1,806; Oct. 2, 2022: 2,177",
                "Total current assets — Oct. 1, 2023: 7,300; Oct. 2, 2022: 7,600",
            ],
        ),
        (
            "Microsoft FY2023 annual report Balance Sheets Cash and cash equivalents Short-term investments 2023 2022",
            ["Jun. 30, 2023", "Jun. 30, 2022"],
            [
                ("Cash and cash equivalents", "34,704", "13,931"),
                ("Short-term investments", "76,558", "90,826"),
            ],
            [
                "Cash and cash equivalents — Jun. 30, 2023: 34,704; Jun. 30, 2022: 13,931",
                "Short-term investments — Jun. 30, 2023: 76,558; Jun. 30, 2022: 90,826",
            ],
        ),
    ]
    for query, periods, rows, expected in cases:
        slices = inspect_page(_balance_sheet_html(periods, rows))["slices"]
        content = order_slices_by_query(slices, query)[0]["content"]
        assert "Relevant table rows:" in content, query
        assert f"Item | {periods[0]} | {periods[1]}" in content, query
        for fact in expected:
            assert fact in content, (query, fact)


def test_table_evidence_rejects_rows_from_wrong_year():
    html = _balance_sheet_html(
        ["Dec. 31, 2022", "Dec. 31, 2021"],
        [("Deferred taxes", "5,000", "4,000"), ("Total assets", "100,000", "95,000")],
    )
    slices = inspect_page(html)["slices"]
    ordered = order_slices_by_query(slices, "IBM 2023 annual report Consolidated Balance Sheet total assets December 31 2023")
    assert all("Relevant table rows:" not in item["content"] for item in ordered)


def test_pdf_table_uses_same_canonical_fact_path_as_html():
    data = make_pdf_textops([
        (72, 760, "CONSOLIDATED BALANCE SHEETS"),
        (72, 730, "Item"), (250, 730, "2023"), (350, 730, "2022"),
        (72, 710, "Cash and cash equivalents"), (250, 710, "34,704"), (350, 710, "13,931"),
        (72, 690, "Short-term investments"), (250, 690, "76,558"), (350, 690, "90,826"),
    ])
    slices = inspect_pdf(data)["slices"]
    content = order_slices_by_query(
        slices, "Microsoft FY2023 annual report Balance Sheets Cash and cash equivalents Short-term investments 2023 2022"
    )[0]["content"]
    assert "Relevant table rows:" in content
    assert "Cash and cash equivalents — 2023: 34,704; 2022: 13,931" in content
    assert "Short-term investments — 2023: 76,558; 2022: 90,826" in content


def _timeline_line(html, query):
    slices = inspect_page(html)["slices"]
    content = order_slices_by_query(slices, query)[0]["content"]
    return next(line for line in content.splitlines() if line.startswith("Release timeline:"))


def test_timeline_go_series_respects_as_of_and_initial_release():
    html = """<main><h1>Go Release History</h1>
      <p>go1.26.0 released 2026-02-10.</p>
      <p>go1.25.0 released 2025-08-12.</p>
      <p>go1.24.1 released 2025-03-04.</p>
      <p>go1.24.0 released 2025-02-11.</p>
      <p>go1.23.0 released 2024-08-13.</p>
    </main>"""
    newest = _timeline_line(html, "newest Go first stable feature series release as of March 1 2025 official Go blog")
    assert "Go 1.24.0 — February 11, 2025" in newest
    assert "1.25" not in newest and "1.26" not in newest
    previous = _timeline_line(html, "previous to newest Go feature series release as of March 1 2025")
    assert "Go 1.24.0 — February 11, 2025" in previous
    assert "Go 1.23.0 — August 13, 2024" in previous
    assert "1.24.1" not in previous


def test_timeline_django_lts_as_of_and_previous_lts():
    html = """<main><h1>Django release notes</h1>
      <p>Django 6.0 was released on December 3, 2025.</p>
      <p>Django 5.2 LTS was released on April 2, 2025.</p>
      <p>Django 5.2.1 was released on July 2, 2025.</p>
      <p>Django 5.1 was released on August 7, 2024.</p>
      <p>Django 4.2 LTS was released on April 3, 2023.</p>
    </main>"""
    latest = _timeline_line(html, "Django latest LTS series as of December 31, 2025 official release notes original release date")
    assert "Django 5.2 LTS — April 2, 2025" in latest
    assert "6.0" not in latest and "5.1" not in latest
    previous = _timeline_line(html, "Django previous to latest LTS series as of December 31, 2025 original release date")
    assert "Django 5.2 LTS — April 2, 2025" in previous
    assert "Django 4.2 LTS — April 3, 2023" in previous
    assert "6.0" not in previous and "5.1" not in previous


def test_timeline_ruby_sqlite_major_constraint_and_initial_series_release():
    ruby = """<main><h1>Ruby release announcements</h1>
      <p>Ruby 3.5.0 released November 20, 2025.</p>
      <p>Ruby 3.4.1 released March 10, 2025.</p>
      <p>Ruby 3.4.0 released December 25, 2024.</p>
      <p>Ruby 3.3.0 released December 25, 2023.</p>
      <p>Ruby 2.7.0 released December 25, 2019.</p>
    </main>"""
    newest = _timeline_line(ruby, "newest Ruby 3.x initial stable series release as of January 31 2025 ruby-lang.org announcement")
    assert "Ruby 3.4.0 — December 25, 2024" in newest
    assert "3.5" not in newest and "2.7" not in newest
    previous = _timeline_line(ruby, "previous to newest Ruby 3.x series release as of January 31 2025")
    assert "Ruby 3.4.0 — December 25, 2024" in previous
    assert "Ruby 3.3.0 — December 25, 2023" in previous

    sqlite = """<main><h1>SQLite Release Log</h1>
      <p>2025-08-01 (3.50.0) adds features.</p>
      <p>2025-02-18 (3.49.1) fixes bugs.</p>
      <p>2025-01-29 (3.49.0) initial release.</p>
      <p>2025-01-14 (3.48.0) initial release.</p>
    </main>"""
    newest = _timeline_line(sqlite, "newest SQLite 3.x minor series initial release as of June 1 2025 official SQLite release log")
    assert "SQLite 3.49.0 — January 29, 2025" in newest
    assert "3.50" not in newest and "3.48" not in newest
    previous = _timeline_line(sqlite, "previous to newest SQLite 3.x minor series release as of June 1 2025")
    assert "SQLite 3.49.0 — January 29, 2025" in previous
    assert "SQLite 3.48.0 — January 14, 2025" in previous


def test_timeline_acl_editions_and_accepted_paper_counts():
    html = """<main><h1>ACL Anthology</h1>
      <p>ACL 2025 main conference: 1,234 papers were accepted from 3,000 submissions.</p>
      <p>ACL 2024 main conference accepted 1,111 papers.</p>
      <p>ACL 2023 main conference accepted 987 papers.</p>
    </main>"""
    newest = _timeline_line(html, "most recent ACL main conference proceedings front matter: papers accepted at the main conference")
    assert "ACL 2025 — 1,234 accepted papers" in newest
    assert "ACL 2024" not in newest
    previous = _timeline_line(html, "ACL main conference edition before most recent accepted papers")
    assert "ACL 2025 — 1,234 accepted papers" in previous
    assert "ACL 2024 — 1,111 accepted papers" in previous


def _key_evidence_line(html, query):
    slices = inspect_page(html)["slices"]
    content = order_slices_by_query(slices, query)[0]["content"]
    return next(line for line in content.splitlines() if line.startswith("Key evidence:"))


def test_claim_evidence_legal_holdings_prefer_majority_and_ignore_dissent_syllabus():
    cases = [
        (
            "Does West Virginia State Board of Education v. Barnette back the claim that students may be compelled to salute the flag?",
            "The Court held that the First Amendment protects students from being compelled to salute the flag or recite the pledge.",
            "First Amendment protects students",
        ),
        (
            "Does Phillips v. Martin Marietta Corp. back the claim that Title VII bars refusing to hire women with young children?",
            "The Court held that Title VII prohibits an employer from refusing to hire women with young children while hiring men with young children.",
            "Title VII prohibits",
        ),
        (
            "Does Gideon v. Wainwright back the claim that indigent criminal defendants have a right to appointed counsel?",
            "The Court held that the Sixth Amendment guarantees the right to appointed counsel for indigent criminal defendants.",
            "appointed counsel for indigent criminal defendants",
        ),
        (
            "Does Miranda v. Arizona back the claim that police must warn suspects of their rights before interrogation?",
            "The Court held that police must inform suspects of their right to remain silent and right to counsel before custodial interrogation.",
            "before custodial interrogation",
        ),
    ]
    for query, holding, expected in cases:
        html = f"""<main>
          <h2>Syllabus</h2><p>The syllabus summarizes the procedural history and the claims raised by the parties on appeal.</p>
          <h2>Dissent</h2><p>The dissent argues that the majority reaches the wrong result and misreads the claim.</p>
          <h2>Majority Opinion</h2><p>{holding}</p>
        </main>"""
        evidence = _key_evidence_line(html, query)
        assert expected in evidence, (query, evidence)
        assert "dissent" not in evidence.lower()
        assert "syllabus" not in evidence.lower()


def test_claim_evidence_python_pep_runtime_alias_and_removal_profiles():
    cases = [
        (
            """<main><h2>Abstract</h2>
              <p>Built-in collection types such as list and dict are generic and can be subscripted at runtime rather than only in type annotations.</p>
              <h2>Specification</h2><p>The implementation exposes __class_getitem__ on these types.</p>
            </main>""",
            "What does PEP 585 say about built-in collection generic annotations at runtime versus static type checking?",
            "subscripted at runtime rather than only in type annotations",
        ),
        (
            """<main><h2>Abstract</h2>
              <p>Type aliases defined with the type statement are lazily evaluated and create instances of TypeAliasType at runtime.</p>
              <h2>Specification</h2><p>This avoids evaluating the aliased value eagerly.</p>
            </main>""",
            "What does PEP 695 say about type alias runtime behavior?",
            "Type aliases defined with the type statement are lazily evaluated",
        ),
        (
            """<main><h2>Abstract</h2>
              <p>This PEP proposes the retirement of several legacy modules from the Python standard library.</p>
              <h2>Backwards Compatibility</h2>
              <p>The deprecated modules listed in this PEP were removed from the standard library in Python 3.13 and are no longer available.</p>
            </main>""",
            "Which Python standard library modules are removed according to the retirement PEP?",
            "removed from the standard library in Python 3.13",
        ),
    ]
    for html, query, expected in cases:
        evidence = _key_evidence_line(html, query)
        assert expected in evidence, (query, evidence)
        assert "PEP:" not in evidence
        assert "Status:" not in evidence


def test_rfc_preformatted_text_splits_on_numbered_sections():
    body = "\n".join([
        "Internet Engineering Task Force",
        "1.  Introduction",
        "   Proxies are intermediaries.",
        "2.  Transformations",
        "   A proxy can transform the message.",
        "2.1.  Proxy-Transform",
        "   The proxy-transform header lists transformations.",
        "3.  Security Considerations",
        "   This section discusses security.",
    ])
    page = inspect_page(f"<main><pre>{body}</pre></main>")
    titles = [item["meta"]["title"] for item in page["slices"]]
    assert any("2.1. Proxy-Transform" in title for title in titles)
