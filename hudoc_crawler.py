#!/usr/bin/env python3
import argparse
import csv
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from html.parser import HTMLParser

API_BASE = 'https://hudoc.echr.coe.int/app/query/results'
PDF_URL_TEMPLATE = 'https://hudoc.echr.coe.int/app/conversion/pdf?library=ECHR&id={itemid}&filename={itemid}.pdf'
HTML_URL_TEMPLATE = 'https://hudoc.echr.coe.int/app/conversion/docx/html/body?library=ECHR&id={itemid}'
DEFAULT_DATA_DIR = 'data'
DEFAULT_ITEMIDS_PATH = os.path.join(DEFAULT_DATA_DIR, 'itemids.txt')
DEFAULT_METADATA_PATH = os.path.join(DEFAULT_DATA_DIR, 'metadata.jsonl')
DEFAULT_PDF_DIR = os.path.join(DEFAULT_DATA_DIR, 'pdfs')
DEFAULT_HTML_DIR = os.path.join(DEFAULT_DATA_DIR, 'html')
DEFAULT_HTML_PDF_DIR = os.path.join(DEFAULT_DATA_DIR, 'html-or-pdf')
DEFAULT_QUERY = '(contentsitename=ECHR) AND (documentcollectionid2=CHAMBER) AND (languageisocode=ENG) AND (typedescription="15")'
DEFAULT_SELECT = 'itemid'
METADATA_SELECT = (
    'itemid,applicability,appno,article,conclusion,decisiondate,docname,'
    'documentcollectionid,documentcollectionid2,doctype,externalsources,'
    'importance,introductiondate,issue,judgementdate,kpthesaurus,meetingnumber,'
    'originatingbody,publishedby,referencedate,kpdate,advopidentifier,advopstatus,'
    'reportdate,representedby,resolutiondate,resolutionnumber,respondent,rulesofcourt,'
    'separateopinion,scl,typedescription,ecli,casecitation,ECHRConcepts'
)
USER_AGENT = 'Mozilla/5.0 (compatible; HUDOC-crawler/1.0)'


def build_api_url(query, select, start, length):
    """Build a HUDOC API URL for the given query and paging parameters.

    Args:
        query: HUDOC search query string.
        select: Comma-separated list of metadata fields to return.
        start: Index of the first result to return.
        length: Number of results to return in this page.

    Returns:
        A full URL string for the HUDOC API request.
    """
    query_param = urllib.parse.quote(query, safe='')
    select_param = urllib.parse.quote(select, safe='')
    return f'{API_BASE}?query={query_param}&select={select_param}&sort=&start={start}&length={length}'


def http_get_json(url, retries=3, backoff=1.0):
    """Fetch JSON content from a URL with retry/backoff.

    Retries network requests on HTTP or URL errors and JSON decode failures.

    Args:
        url: The HTTP URL to fetch.
        retries: Maximum retry attempts.
        backoff: Initial backoff delay in seconds.

    Returns:
        Parsed JSON data from the response.

    Raises:
        The last exception encountered if all retries fail.
    """
    last_exc = None
    for attempt in range(1, retries + 1):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
            with urllib.request.urlopen(req, timeout=60) as response:
                body = response.read()
                return json.loads(body)
        except (urllib.error.HTTPError, urllib.error.URLError, json.JSONDecodeError) as exc:
            last_exc = exc
            if attempt == retries:
                raise
            time.sleep(backoff)
            backoff *= 2
    raise last_exc


def normalize_whitespace(text):
    """Normalize whitespace in extracted plain text.

    This removes carriage returns, collapses repeated whitespace, and trims
    excessive blank lines so the resulting text is easier to parse.

    Args:
        text: Raw extracted text containing HTML whitespace artifacts.

    Returns:
        A cleaned string with normalized newlines and spaces.
    """
    text = text.replace('\r', '')
    text = re.sub(r'[ \t\f\v]+', ' ', text)
    text = re.sub(r' *\n *', '\n', text)
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()


class PlainTextHTMLParser(HTMLParser):
    """Convert HTML into readable plain text.

    This parser emits newlines for block-level elements and preserves the text
    content of inline nodes. It is designed for extraction from HUDOC HTML.
    """

    def __init__(self):
        super().__init__()
        self.parts = []
        self.last_was_newline = False

    def _append_newline(self):
        if not self.last_was_newline:
            self.parts.append('\n')
            self.last_was_newline = True

    def handle_starttag(self, tag, attrs):
        if tag in {
            'p', 'div', 'li', 'ul', 'ol', 'table', 'tr', 'th', 'td',
            'section', 'article', 'header', 'footer', 'aside',
            'h1', 'h2', 'h3', 'h4', 'h5', 'h6'
        }:
            self._append_newline()
        if tag == 'br':
            self._append_newline()

    def handle_endtag(self, tag):
        if tag in {
            'p', 'div', 'li', 'ul', 'ol', 'table', 'tr', 'th', 'td',
            'section', 'article', 'header', 'footer', 'aside',
            'h1', 'h2', 'h3', 'h4', 'h5', 'h6'
        }:
            self._append_newline()

    def handle_data(self, data):
        if data and data.strip():
            self.parts.append(data)
            self.last_was_newline = False


def html_to_plain_text(html_text):
    """Convert HTML content to cleaned plain text.

    Args:
        html_text: Raw HTML markup string.

    Returns:
        Extracted text with normalized whitespace, suitable for section parsing.
    """
    parser = PlainTextHTMLParser()
    parser.feed(html_text)
    parser.close()
    text = ''.join(parser.parts)
    text = html.unescape(text)
    return normalize_whitespace(text)


def extract_html_sections(html_text):
    """Extract judgment sections from HUDOC HTML text.

    Searches for the key HUDOC headings and returns the text following each one.
    The function looks for:
      - THE FACTS
      - RELEVANT LEGAL FRAMEWORK or LEGAL FRAMEWORK
      - THE LAW

    Args:
        html_text: Raw HUDOC HTML content.

    Returns:
        A dict with keys 'facts', 'relevant_legal_framework', 'legal_reasoning'.
        If a heading is missing, its value remains an empty string.
    """
    text = html_to_plain_text(html_text)
    section_patterns = {
        'facts': re.compile(r'^\s*THE FACTS(?: AND PROCEDURE)?\.?\s*$', re.MULTILINE | re.IGNORECASE),
        'relevant_legal_framework': re.compile(r'^\s*(?:RELEVANT\s+LEGAL\s+FRAMEWORK|LEGAL\s+FRAMEWORK)(?:\s+AND\s+[A-Z ]+)?\.?\s*$', re.MULTILINE | re.IGNORECASE),
        'legal_reasoning': re.compile(r'^\s*THE LAW\.?\s*$', re.MULTILINE | re.IGNORECASE),
    }

    headings = []
    for name, pattern in section_patterns.items():
        match = pattern.search(text)
        if match:
            headings.append((match.start(), match.end(), name))
    headings.sort()

    sections = {
        'facts': '',
        'relevant_legal_framework': '',
        'legal_reasoning': '',
    }

    # Slice the text between successive headings. This assumes the document order.
    for index, (_, end, name) in enumerate(headings):
        next_start = headings[index + 1][0] if index + 1 < len(headings) else len(text)
        section_text = text[end:next_start].strip()
        section_text = re.sub(r'\n{2,}', '\n\n', section_text)
        sections[name] = section_text
    return sections


def normalize_article_reference(article, protocol=None):
    """Format an article reference as a normalized label.

    Args:
        article: The article number or identifier, e.g. '8' or '8-1'.
        protocol: Optional protocol number, e.g. '1' for Protocol No.1.

    Returns:
        A normalized label such as 'Article 8' or 'P1-8'.
    """
    if protocol:
        return f'P{protocol}-{article}'
    return f'Article {article}'


def _expand_article_group(article_group):
    """Split a compound article group into individual article labels.

    Supports comma-separated, "and"-joined, plus-linked and ranged references.
    Examples:
        '2, 3 and 4' -> ['2', '3', '4']
        '2+3' -> ['2', '3']
        '2 to 4' -> ['2', '3', '4']

    Args:
        article_group: Text containing a group of article numbers.

    Returns:
        A list of normalized article identifiers extracted from the group.
    """
    articles = []
    for item in re.split(r'\s*(?:,|and|&|AND|\+)\s*', article_group, flags=re.IGNORECASE):
        item = item.strip()
        if not item:
            continue
        if '+' in item:
            for plus_item in item.split('+'):
                plus_item = plus_item.strip()
                if plus_item:
                    articles.extend(_expand_article_group(plus_item))
            continue
        range_match = re.match(r'^(\d+)\s*(?:to|TO|-)\s*(\d+)$', item)
        if range_match:
            start = int(range_match.group(1))
            end = int(range_match.group(2))
            step = 1 if end >= start else -1
            for num in range(start, end + step, step):
                articles.append(str(num))
            continue
        number_match = re.match(r'^(\d+)(?:[-][\w]+)*$', item)
        if number_match:
            # Preserve suffixes like '8-1' while normalizing plain digits.
            articles.append(item if '-' in item or '+' in item else number_match.group(1))
            continue
        fallback_match = re.search(r'(\d+)', item)
        if fallback_match:
            articles.append(fallback_match.group(1))
    return articles


def parse_article_references(text):
    """Extract normalized article references from a text block.

    The function recognizes references like "Article 8", "Articles 2 and 3",
    "Article 14 taken in conjunction with Articles 2 and 3", and protocol-based
    references such as "Protocol 1 Article 3".

    Args:
        text: Input text containing article references.

    Returns:
        A list of normalized article labels in document order.
    """
    if not text:
        return []
    refs = []
    seen = set()
    article_pattern = re.compile(
        r'ARTICLES?\s+((?:\d+)(?:\s*(?:,|and|&|AND|to|TO|-)\s*\d+)*)'
        r'(?:\s*§\s*\d+)?(?:\s*OF\s+PROTOCOL\s+NO\.?\s*(\d+))?',
        re.IGNORECASE,
    )
    protocol_article_pattern = re.compile(
        r'PROTOCOL\s+(\d+)(?:\s+NO\.?\s*)?\s+ARTICLE\s+(\d+)',
        re.IGNORECASE,
    )
    for match in article_pattern.finditer(text):
        article_group = match.group(1)
        protocol = match.group(2)
        for article in _expand_article_group(article_group):
            label = normalize_article_reference(article, protocol)
            if label not in seen:
                seen.add(label)
                refs.append(label)
    for match in protocol_article_pattern.finditer(text):
        protocol = match.group(1)
        article = match.group(2)
        label = normalize_article_reference(article, protocol)
        if label not in seen:
            seen.add(label)
            refs.append(label)
    return refs


def parse_case_name_parties(docname):
    """Extract applicant and defendant party names from a case title.

    Args:
        docname: HUDOC case title, typically "CASE OF X v. Y".

    Returns:
        A tuple of (applicants, defendants), each a list of strings.
    """
    if not docname:
        return [], []
    cleaned = re.sub(r'^(CASE|APPLICATION) OF\s+', '', docname.strip(), flags=re.IGNORECASE)
    parts = re.split(r'\s+v\.?\s+', cleaned, flags=re.IGNORECASE)
    if len(parts) == 2:
        applicants = [part.strip() for part in re.split(r'\s*(?:,|;|\band\b)\s*', parts[0], flags=re.IGNORECASE) if part.strip()]
        defendants = [part.strip() for part in re.split(r'\s*(?:,|;|\band\b)\s*', parts[1], flags=re.IGNORECASE) if part.strip()]
    else:
        applicants = [cleaned.strip()]
        defendants = []
    return applicants, defendants


def normalize_judgement_date(date_text):
    """Normalize HUDOC judgement date strings to YYYY-MM-DD.

    The function tries several common HUDOC date formats and falls back to basic
    date extraction if needed.

    Args:
        date_text: Raw date string from metadata.

    Returns:
        A normalized ISO date string or empty string if parsing fails.
    """
    if not date_text:
        return ''
    date_text = date_text.strip()
    candidates = [
        '%d/%m/%Y %H:%M:%S',
        '%d/%m/%Y',
        '%Y-%m-%dT%H:%M:%S',
        '%Y-%m-%d',
        '%d.%m.%Y',
        '%Y.%m.%d',
    ]
    for fmt in candidates:
        try:
            return datetime.strptime(date_text, fmt).strftime('%Y-%m-%d')
        except ValueError:
            continue
    slash_match = re.match(r'^(\d{1,2})/(\d{1,2})/(\d{4})', date_text)
    if slash_match:
        day, month, year = slash_match.groups()
        try:
            return datetime(int(year), int(month), int(day)).strftime('%Y-%m-%d')
        except ValueError:
            pass
    iso_match = re.match(r'^(\d{4})-(\d{2})-(\d{2})', date_text)
    if iso_match:
        return f'{iso_match.group(1)}-{iso_match.group(2)}-{iso_match.group(3)}'
    return ''


def normalize_article_token(article_text):
    """Normalize a raw article token to a top-level article label.

    Keeps only the root article number and preserves protocol/article forms.
    Examples:
      '5-4' -> '5'
      '6-3-b' -> '6'
      'P1-1-2' -> 'P1-1'
      '14+8' -> handled by parse_article_list splitting logic.
    """
    if not article_text:
        return ''
    token = article_text.strip()
    token = token.replace(' ', '')
    # Protocol-style tokens: keep protocol and first article number only.
    protocol_match = re.match(r'^(?:P)(\d+)(?:-(\d+))(?:-.*)?$', token, re.IGNORECASE)
    if protocol_match:
        article = protocol_match.group(1)
        sub_article = protocol_match.group(2)
        return f'P{article}-{sub_article}'
    # Numeric tokens with suffixes: keep only the leading article number.
    number_match = re.match(r'^(\d+)(?:-.*)?$', token)
    if number_match:
        return number_match.group(1)
    return token


def parse_article_list(article_text):
    """Convert a HUDOC metadata article string into normalized top-level articles.

    Args:
        article_text: HUDOC metadata field containing articles like "8;8-1" or
            "14+8;P1-1".

    Returns:
        A deduplicated list of normalized top-level article labels.
    """
    if not article_text:
        return []

    raw_tokens = re.split(r'\s*(?:;|\+|,|and|&|AND)\s*', article_text)
    articles = []
    seen = set()
    for raw in raw_tokens:
        if not raw:
            continue
        normalized = normalize_article_token(raw)
        if not normalized:
            continue
        if normalized not in seen:
            seen.add(normalized)
            articles.append(normalized)
    return articles


def parse_violation_articles(conclusion_text):
    """Extract violated article labels from a conclusion string.

    The function identifies positive "Violation of Article" phrases and ignores
    negated forms such as "No violation of Article...".

    Args:
        conclusion_text: The metadata conclusion field.

    Returns:
        A list of normalized violated article labels.
    """
    if not conclusion_text:
        return []
    violations = []
    seen = set()
    pattern = re.compile(
        r'(?<!\bno\s)Violation of Articles?\s+([0-9]+(?:[-][\w]+)*(?:\+\d+(?:[-][\w]+)*)*(?:\s*(?:,|and|&|AND)\s*[0-9]+(?:[-][\w]+)*(?:\+\d+(?:[-][\w]+)*)*)*)',
        re.IGNORECASE,
    )
    for match in pattern.finditer(conclusion_text):
        article_group = match.group(1)
        for item in re.split(r'\s*(?:,|and|&|AND)\s*', article_group, flags=re.IGNORECASE):
            item = item.strip()
            if not item:
                continue
            if '+' in item:
                for plus_item in item.split('+'):
                    plus_item = plus_item.strip()
                    if plus_item:
                        base_match = re.match(r'^(\d+)', plus_item)
                        if base_match:
                            label = normalize_article_reference(base_match.group(1))
                            if label not in seen:
                                seen.add(label)
                                violations.append(label)
                continue
            base_match = re.match(r'^(\d+)', item)
            if base_match:
                label = normalize_article_reference(base_match.group(1))
                if label not in seen:
                    seen.add(label)
                    violations.append(label)
    return violations


def read_jsonl(path):
    with open(path, 'r', encoding='utf-8') as fd:
        for line in fd:
            line = line.strip()
            if line:
                yield json.loads(line)


def build_dataset_record(metadata, sections):
    """Merge metadata and extracted sections into one dataset record.

    Args:
        metadata: A dict of HUDOC metadata values for one item.
        sections: A dict of extracted HTML sections for the same item.

    Returns:
        A combined record suitable for JSONL output.
    """
    applicants, defendants = parse_case_name_parties(metadata.get('docname', '') or '')
    return {
        'itemid': metadata.get('itemid', ''),
        'name': metadata.get('docname', ''),
        'applicants': applicants,
        'defendants': defendants,
        'judgementdate': normalize_judgement_date(metadata.get('judgementdate', '') or metadata.get('decisiondate', '')),
        'articles': parse_article_list(metadata.get('article', '')),
        'conclusion': metadata.get('conclusion', ''),
        'violations': parse_violation_articles(metadata.get('conclusion', '')),
        'importance': metadata.get('importance', ''),
        'separateopinion': str(metadata.get('separateopinion', '')).strip().upper() == 'TRUE',
        'facts': sections.get('facts', ''),
        'relevant_legal_framework': sections.get('relevant_legal_framework', ''),
        'legal_reasoning': sections.get('legal_reasoning', ''),
        'legal_reasoning_structure': sections.get('legal_reasoning_structure', []),
    }


def split_legal_reasoning(legal_reasoning_text):
    """Split the legal reasoning section into article-based segments.

    The function detects HUDOC-style subsection headings starting with
    "ALLEGED VIOLATION..." and creates a segment for each heading.

    Args:
        legal_reasoning_text: Extracted text from the "THE LAW" section.

    Returns:
        A list of segment dicts with keys 'heading', 'articles', and 'text'.
    """
    text = legal_reasoning_text.strip()
    if not text:
        return []

    heading_re = re.compile(
        r'^(?:[IVX]+\.|[A-Z]\.\s*)?\s*(ALLEGED\s+VIOLATION(?:S)?\s+OF\b.*)$',
        re.IGNORECASE,
    )
    lines = text.splitlines()
    positions = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        match = heading_re.match(stripped)
        if match:
            positions.append((index, match.group(1).strip(), stripped))

    if not positions:
        # If no specific headings were found, treat the entire reasoning as one segment.
        return [
            {
                'heading': '',
                'articles': parse_article_references(text),
                'text': normalize_whitespace(text),
            }
        ]

    segments = []
    for idx, (start_index, heading, _) in enumerate(positions):
        end_index = positions[idx + 1][0] if idx + 1 < len(positions) else len(lines)
        segment_lines = lines[start_index + 1:end_index]
        segment_text = '\n'.join(segment_lines).strip()
        segments.append(
            {
                'heading': heading,
                'articles': parse_article_references(heading) or parse_article_references('\n'.join(lines[start_index:end_index])),
                'text': normalize_whitespace(segment_text),
            }
        )
    return segments


def extract_sections_from_html_file(path):
    with open(path, 'r', encoding='utf-8', errors='ignore') as fd:
        return extract_html_sections(fd.read())


# HUDOC stops serving results past this offset: for any query matching more
# documents, pages at start >= 10000 come back empty even though resultcount
# is higher. Without windowing, a large crawl silently truncates at 10K items
# while looking like a normal completion.
HUDOC_PAGINATION_CAP = 10000
# The Court delivered its first judgment in 1960.
EARLIEST_JUDGMENT_YEAR = 1959


def get_result_count(query):
    """Return the total number of HUDOC results matching a query."""
    url = build_api_url(query, DEFAULT_SELECT, 0, 1)
    payload = http_get_json(url)
    return int(payload.get('resultcount', 0) or 0)


def add_date_window(query, date_from, date_to):
    """Append a kpdate range filter to a HUDOC query.

    Args:
        query: Base HUDOC query string.
        date_from: Inclusive start date, YYYY-MM-DD.
        date_to: Inclusive end date, YYYY-MM-DD.

    Returns:
        The query string with the kpdate window ANDed on.
    """
    return f'{query} AND (kpdate>="{date_from}" AND kpdate<="{date_to}")'


def _iter_window(query, batch_size):
    """Yield item ids for a query assumed to fit under the pagination cap."""
    start = 0
    while True:
        url = build_api_url(query, DEFAULT_SELECT, start, batch_size)
        payload = http_get_json(url)
        results = payload.get('results', [])
        if not results:
            return
        for row in results:
            item = row.get('columns', {}).get('itemid')
            if item:
                yield item
        if len(results) < batch_size:
            return
        start += batch_size


def _month_windows(year):
    for month in range(1, 13):
        next_month_year, next_month = (year, month + 1) if month < 12 else (year + 1, 1)
        last_day = (datetime(next_month_year, next_month, 1) - timedelta(days=1)).day
        yield (f'{year}-{month:02d}-01', f'{year}-{month:02d}-{last_day:02d}')


def iter_item_ids(query, batch_size=1000, max_items=None):
    """Yield item ids for a HUDOC query, working around the pagination cap.

    HUDOC refuses to page past HUDOC_PAGINATION_CAP results. When the query
    matches more documents than that, this function sweeps the corpus in
    per-year kpdate windows (splitting a year into months if a single year
    ever exceeds the cap) so that every window stays fully pageable. Ids are
    deduplicated across windows.
    """
    count = 0
    total = get_result_count(query)
    if total <= HUDOC_PAGINATION_CAP:
        for item in _iter_window(query, batch_size):
            yield item
            count += 1
            if max_items and count >= max_items:
                return
        return

    print(
        f'Query matches {total} documents, above the HUDOC pagination cap of '
        f'{HUDOC_PAGINATION_CAP}; sweeping in per-year kpdate windows.',
        file=sys.stderr,
    )
    seen = set()
    current_year = datetime.now().year
    for year in range(EARLIEST_JUDGMENT_YEAR, current_year + 1):
        year_query = add_date_window(query, f'{year}-01-01', f'{year}-12-31')
        year_total = get_result_count(year_query)
        if year_total == 0:
            continue
        if year_total > HUDOC_PAGINATION_CAP:
            windows = [
                add_date_window(query, date_from, date_to)
                for date_from, date_to in _month_windows(year)
            ]
        else:
            windows = [year_query]
        for window_query in windows:
            for item in _iter_window(window_query, batch_size):
                if item in seen:
                    continue
                seen.add(item)
                yield item
                count += 1
                if max_items and count >= max_items:
                    return
    if not max_items and len(seen) < total:
        print(
            f'Warning: collected {len(seen)} of {total} matching documents; '
            f'the remainder may lack a kpdate value.',
            file=sys.stderr,
        )


def fetch_metadata(itemid):
    query = f'(contentsitename=ECHR) AND (itemid="{itemid}")'
    url = build_api_url(query, METADATA_SELECT, 0, 1)
    payload = http_get_json(url)
    results = payload.get('results', [])
    if not results:
        return None
    return results[0].get('columns', {})


def download_pdf(itemid, output_dir):
    os.makedirs(output_dir, exist_ok=True)
    url = PDF_URL_TEMPLATE.format(itemid=itemid)
    filename = os.path.join(output_dir, f'{itemid}.pdf')
    if os.path.exists(filename):
        return filename
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as response:
        content_type = (response.getheader('Content-Type') or '').lower()
        data = response.read()
        if 'application/pdf' not in content_type and not data.lstrip().startswith(b'%PDF'):
            raise ValueError(f'Unexpected content type for PDF {itemid}: {content_type}')
    with open(filename, 'wb') as fd:
        fd.write(data)
    return filename


def download_html(itemid, output_dir):
    os.makedirs(output_dir, exist_ok=True)
    filename = os.path.join(output_dir, f'{itemid}.html')
    if os.path.exists(filename):
        return filename
    url = HTML_URL_TEMPLATE.format(itemid=itemid)
    req = urllib.request.Request(url, headers={'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=120) as response:
        content_type = (response.getheader('Content-Type') or '').lower()
        data = response.read()
        html_bytes = data.lstrip()
        if html_bytes.startswith(b'\xef\xbb\xbf'):
            html_bytes = html_bytes[3:]
        if response.status == 204 or (not html_bytes.startswith(b'<') and 'html' not in content_type):
            raise ValueError(f'Unexpected content type for HTML {itemid}: {content_type}')
    with open(filename, 'wb') as fd:
        fd.write(data)
    return filename


def download_html_with_fallback(itemid, html_output_dir, fallback_output_dir=None):
    try:
        return download_html(itemid, html_output_dir)
    except Exception as exc:
        fallback_dir = fallback_output_dir or html_output_dir
        print(f'  html unavailable for {itemid}: {exc}. Falling back to PDF', file=sys.stderr)
        return download_pdf(itemid, fallback_dir)


def ensure_parent_dir(path):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)


def ensure_dir(path):
    os.makedirs(path, exist_ok=True)


def write_item_ids(output_path, item_ids):
    ensure_parent_dir(output_path)
    with open(output_path, 'w', encoding='utf-8') as fd:
        for itemid in item_ids:
            fd.write(itemid + '\n')


def read_item_ids(input_path):
    with open(input_path, 'r', encoding='utf-8') as fd:
        for line in fd:
            itemid = line.strip()
            if itemid:
                yield itemid


def save_jsonl(output_path, records):
    ensure_parent_dir(output_path)
    with open(output_path, 'w', encoding='utf-8') as fd:
        for record in records:
            fd.write(json.dumps(record, ensure_ascii=False) + '\n')


def write_status_csv(status_path, rows):
    ensure_parent_dir(status_path)
    with open(status_path, 'w', encoding='utf-8', newline='') as fd:
        writer = csv.DictWriter(fd, fieldnames=['itemid', 'downloaded_format', 'path', 'error'])
        writer.writeheader()
        writer.writerows(rows)


def command_list_itemids(args):
    query = args.query or DEFAULT_QUERY
    item_ids = list(iter_item_ids(query, batch_size=args.batch_size, max_items=args.max))
    write_item_ids(args.output, item_ids)
    print(f'Wrote {len(item_ids)} item ids to {args.output}')


def command_fetch_metadata(args):
    records = []
    for itemid in read_item_ids(args.itemids):
        print(f'Fetching metadata for {itemid}')
        record = fetch_metadata(itemid)
        if record is None:
            print(f'  warning: metadata not found for {itemid}', file=sys.stderr)
            continue
        records.append(record)
    save_jsonl(args.output, records)
    print(f'Wrote metadata for {len(records)} items to {args.output}')


def command_download_pdfs(args):
    failures = []
    for itemid in read_item_ids(args.itemids):
        print(f'Downloading PDF for {itemid}')
        try:
            path = download_pdf(itemid, args.output_dir)
            print(f'  saved {path}')
        except Exception as exc:
            print(f'  failed {itemid}: {exc}', file=sys.stderr)
            failures.append(itemid)
    if failures:
        print(f'Failed downloads for {len(failures)} items', file=sys.stderr)
        return 1
    return 0


def command_download_html(args):
    failures = []
    rows = []
    for itemid in read_item_ids(args.itemids):
        print(f'Downloading HTML for {itemid}')
        try:
            path = download_html_with_fallback(itemid, args.output_dir, args.fallback_dir)
            downloaded_format = 'html' if path.endswith('.html') else 'pdf'
            rows.append({'itemid': itemid, 'downloaded_format': downloaded_format, 'path': path, 'error': ''})
            print(f'  saved {path}')
        except Exception as exc:
            print(f'  failed {itemid}: {exc}', file=sys.stderr)
            rows.append({'itemid': itemid, 'downloaded_format': 'failed', 'path': '', 'error': str(exc)})
            failures.append(itemid)
    if args.status_file:
        write_status_csv(args.status_file, rows)
        print(f'Wrote download status to {args.status_file}')
    if failures:
        print(f'Failed HTML downloads for {len(failures)} items', file=sys.stderr)
        return 1
    return 0


def command_extract_sections(args):
    item_ids = []
    if args.itemids:
        item_ids = list(read_item_ids(args.itemids))
    else:
        item_ids = [
            os.path.splitext(name)[0]
            for name in sorted(os.listdir(args.html_dir))
            if name.lower().endswith('.html')
        ]
    rows = []
    for itemid in item_ids:
        html_path = os.path.join(args.html_dir, f'{itemid}.html')
        if not os.path.exists(html_path):
            print(f'  warning: html not found for {itemid}', file=sys.stderr)
            continue
        print(f'Parsing {itemid}')
        sections = extract_sections_from_html_file(html_path)
        sections['legal_reasoning_structure'] = split_legal_reasoning(sections.get('legal_reasoning', ''))
        rows.append({'itemid': itemid, **sections})
    save_jsonl(args.output, rows)
    print(f'Wrote {len(rows)} section records to {args.output}')
    return 0


def command_split_legal_reasoning(args):
    sections_by_item = {}
    if args.sections_file and os.path.exists(args.sections_file):
        with open(args.sections_file, 'r', encoding='utf-8') as fd:
            for line in fd:
                record = json.loads(line)
                sections_by_item[record['itemid']] = record

    rows = []
    for itemid in read_item_ids(args.itemids):
        print(f'Splitting legal reasoning for {itemid}')
        sections = sections_by_item.get(itemid)
        if sections is None:
            html_path = os.path.join(args.html_dir, f'{itemid}.html')
            if not os.path.exists(html_path):
                print(f'  warning: html not found for {itemid}, skipping', file=sys.stderr)
                continue
            sections = extract_sections_from_html_file(html_path)
        segments = split_legal_reasoning(sections.get('legal_reasoning', ''))
        for segment in segments:
            rows.append({
                'itemid': itemid,
                'heading': segment['heading'],
                'articles': segment['articles'],
                'text': segment['text'],
            })
    save_jsonl(args.output, rows)
    print(f'Wrote {len(rows)} legal reasoning segments to {args.output}')
    return 0


def command_build_dataset(args):
    sections_by_item = {}
    if args.sections_file and os.path.exists(args.sections_file):
        for record in read_jsonl(args.sections_file):
            sections_by_item[record['itemid']] = record

    metadata_by_item = {record['itemid']: record for record in read_jsonl(args.metadata_file)}
    rows = []
    for itemid in read_item_ids(args.itemids):
        metadata = metadata_by_item.get(itemid)
        if metadata is None:
            print(f'  warning: metadata not found for {itemid}', file=sys.stderr)
            continue
        sections = sections_by_item.get(itemid, {})
        row = build_dataset_record(metadata, sections)
        rows.append(row)
    save_jsonl(args.output, rows)
    print(f'Wrote {len(rows)} dataset records to {args.output}')
    return 0


def main():
    parser = argparse.ArgumentParser(description='HUDOC ECtHR crawler for English Chamber judgments')
    subparsers = parser.add_subparsers(dest='command', required=True)

    parser_list = subparsers.add_parser('list-itemids', help='Collect item ids from HUDOC via the API')
    parser_list.add_argument('--output', default='itemids.txt', help='Output file for item ids')
    parser_list.add_argument('--batch-size', type=int, default=1000, help='Batch size for HUDOC API pages')
    parser_list.add_argument('--max', type=int, default=None, help='Stop after collecting this many item ids')
    parser_list.add_argument('--query', default=None, help='Override the HUDOC search query')
    parser_list.set_defaults(func=command_list_itemids)

    parser_meta = subparsers.add_parser('fetch-metadata', help='Fetch metadata for a list of item ids')
    parser_meta.add_argument('--itemids', required=True, help='File containing item ids, one per line')
    parser_meta.add_argument('--output', default=DEFAULT_METADATA_PATH, help='Output JSONL metadata file')
    parser_meta.set_defaults(func=command_fetch_metadata)

    parser_pdf = subparsers.add_parser('download-pdfs', help='Download judgment PDFs for a list of item ids')
    parser_pdf.add_argument('--itemids', required=True, help='File containing item ids, one per line')
    parser_pdf.add_argument('--output-dir', default=DEFAULT_PDF_DIR, help='Directory to save downloaded PDFs')
    parser_pdf.set_defaults(func=command_download_pdfs)

    parser_html = subparsers.add_parser('download-html', help='Download judgment HTML for a list of item ids, falling back to PDF when HTML is unavailable')
    parser_html.add_argument('--itemids', required=True, help='File containing item ids, one per line')
    parser_html.add_argument('--output-dir', default=DEFAULT_HTML_PDF_DIR, help='Directory to save downloaded HTML files and fallback PDFs')
    parser_html.add_argument('--fallback-dir', default=None, help='Directory to save fallback PDF files when HTML is unavailable')
    parser_html.add_argument('--status-file', default=os.path.join(DEFAULT_HTML_PDF_DIR, 'status.csv'), help='CSV status file for downloaded items')
    parser_html.set_defaults(func=command_download_html)

    parser_extract = subparsers.add_parser('extract-sections', help='Extract plain-text judgment sections from downloaded HTML')
    parser_extract.add_argument('--html-dir', default=DEFAULT_HTML_PDF_DIR, help='Directory containing downloaded HTML files')
    parser_extract.add_argument('--itemids', default=None, help='Optional file containing item ids to parse')
    parser_extract.add_argument('--output', default=os.path.join(DEFAULT_DATA_DIR, 'sections.jsonl'), help='Output JSONL file')
    parser_extract.set_defaults(func=command_extract_sections)

    parser_split = subparsers.add_parser('split-legal-reasoning', help='Split legal reasoning into article-based segments')
    parser_split.add_argument('--itemids', required=True, help='File containing item ids, one per line')
    parser_split.add_argument('--html-dir', default=DEFAULT_HTML_PDF_DIR, help='Directory containing downloaded HTML files')
    parser_split.add_argument('--sections-file', default=os.path.join(DEFAULT_DATA_DIR, 'sections.jsonl'), help='Optional pre-extracted sections JSONL file')
    parser_split.add_argument('--output', default=os.path.join(DEFAULT_DATA_DIR, 'legal_reasoning_segments.jsonl'), help='Output JSONL file')
    parser_split.set_defaults(func=command_split_legal_reasoning)

    parser_dataset = subparsers.add_parser('build-dataset', help='Combine metadata and sections into unified dataset records')
    parser_dataset.add_argument('--itemids', required=True, help='File containing item ids, one per line')
    parser_dataset.add_argument('--metadata-file', default=DEFAULT_METADATA_PATH, help='Metadata JSONL file')
    parser_dataset.add_argument('--sections-file', default=os.path.join(DEFAULT_DATA_DIR, 'sections.jsonl'), help='Sections JSONL file')
    parser_dataset.add_argument('--output', default=os.path.join(DEFAULT_DATA_DIR, 'dataset.jsonl'), help='Output JSONL file')
    parser_dataset.set_defaults(func=command_build_dataset)

    args = parser.parse_args()
    result = args.func(args)
    if isinstance(result, int) and result != 0:
        sys.exit(result)


if __name__ == '__main__':
    main()
