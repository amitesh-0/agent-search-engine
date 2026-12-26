import asyncio

import httpx

from engine.extract import _unique_id, inspect_page, inspect_pdf, order_slices_by_query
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
    assert inspect_page(jsonld)["date"] == "2024-05-06"
    visible = """<main><h1>SQLite Release 3.49.1</h1><p>Released February 6, 2025. This release adds improvements.</p>
      <p>More details are listed here for readers of the release notes.</p></main>"""
    assert inspect_page(visible)["date"] == "2025-02-06"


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
