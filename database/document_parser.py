import re
import gc
import requests
import logging
import time
import random
import torch
from datetime import datetime
from urllib.parse import urljoin
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry
from io import BytesIO
from bs4 import BeautifulSoup
from docling.datamodel.base_models import DocumentStream
from docling_core.types.doc import DocItemLabel, TableItem, TextItem
from data.utils import get_content_hash

logging.getLogger("docling_ibm_models").setLevel(logging.ERROR)

worker_converter = None
worker_chunker = None
worker_session = None

headers = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
}

# Case-insensitive boilerplate section titles common in NIST publications
BOILERPLATE_HEADINGS = {
    # Duplicate metadata & navigation
    "abstract",
    "table of contents",
    "contents",
    "list of figures",
    "list of tables",
    "list of appendices",
    # Editorial & legal front matter
    "foreword",
    "preface",
    "acknowledgements",
    "authority",
    "patent disclosure notice",
    "notice",
    "trademarks",
    "notes to reviewers",
    # Low-signal back matter
    "errata",
    "document change log",
    "change log",
    "revision history",
    "colophon",
    "references",
    "bibliography",
}


TOC_DOTS_RE = re.compile(r"(\.{4,}|(\.\s){3,})")
# Matches genuine major sections or Appendices (used to safely exit a boilerplate block)
MAJOR_SECTION_RE = re.compile(
    r"^("
    r"appendix\s+[a-z0-9]+"  # Appendix A, Appendix B1
    r"|(chapter|section)\s+(\d+|one|two|three|four|five|six|seven|eight|nine|ten|[ivx]+)\b"  # Chapter 1, Section II
    r"|(\d+(\.\d+)?|[ivx]+)[\.:\-\s]+[a-z]"  # 1. Intro, 1.0 Purpose, II. Scope
    r"|(introduction|purpose|overview|background|scope|executive summary)$"  # Unnumbered major headers
    r")",
    re.IGNORECASE,
)


def init_worker(max_workers: int = 4, cpu_count: int = 4):
    """Runs once per worker process when the pool starts"""
    global worker_converter, worker_chunker, worker_session
    import logging
    import os
    import warnings

    # Calculate optimal threads per worker (minimum 1) and set BEFORE importing ML libraries
    threads_per_worker = str(max(1, cpu_count // max_workers))
    os.environ["OMP_NUM_THREADS"] = threads_per_worker
    os.environ["MKL_NUM_THREADS"] = threads_per_worker
    os.environ["OPENBLAS_NUM_THREADS"] = threads_per_worker
    os.environ["TOKENIZERS_PARALLELISM"] = "false"

    # Silence Python UserWarnings from docling_core's HybridChunker
    warnings.filterwarnings("ignore", category=UserWarning, module="docling_core")

    # Disable Hugging Face / tqdm progress bars & token length warnings
    os.environ["HF_HUB_DISABLE_PROGRESS_BARS"] = "1"
    os.environ["TQDM_DISABLE"] = "1"

    from transformers.utils import logging as hf_logging
    hf_logging.set_verbosity_error()
    hf_logging.disable_progress_bar()

    logging.getLogger("docling").setLevel(logging.ERROR)

    from docling.chunking import HybridChunker
    from docling.datamodel.base_models import InputFormat
    from docling.datamodel.pipeline_options import PdfPipelineOptions
    from docling.document_converter import DocumentConverter, PdfFormatOption

    pipeline_options = PdfPipelineOptions()
    pipeline_options.do_ocr = False
    pipeline_options.do_table_structure = True

    worker_converter = DocumentConverter(
        format_options={
            InputFormat.PDF: PdfFormatOption(pipeline_options=pipeline_options)
        }
    )
    worker_chunker = HybridChunker(merge_peers=True)
    worker_session = create_nist_session()

    mpp_logger = logging.getLogger("MatchingPostProcessor")
    mpp_logger.setLevel(logging.ERROR)
    mpp_logger.propagate = False
    mpp_logger.handlers.clear()
    mpp_logger.addHandler(logging.NullHandler())

    time.sleep(random.uniform(0.2, 1.5))

def create_nist_session() -> requests.Session:
  session = requests.Session()
  retry = Retry(
      total=5,
      backoff_factor=2.0,  # Waits 2s, 4s, 8s, 16s, 32s on 503/429
      status_forcelist=[429, 500, 502, 503, 504],
      allowed_methods=["GET"],
      raise_on_status=False,
  )
  adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
  session.mount("https://", adapter)
  session.mount("http://", adapter)
  session.headers.update(headers)
  return session

def process_publication(link):
    return extract_publication_data(link, worker_converter, worker_chunker, worker_session)


# --------------------------------------------------------------------------------------------------------------------

def normalize_nist_date(raw_history: str) -> datetime | None:
  """Extracts the Final publication date from CSRC history and converts MM/DD/YY -> YYYY-MM-DD."""
  match = re.search(r"(\d{2}/\d{2}/\d{2}):[^(]*\(Final\)", raw_history)
  if not match:
    return None
  try:
    return datetime.strptime(match.group(1), "%m/%d/%y")
  except ValueError:
    return match.group(1)

def is_boilerplate_heading(text: str) -> bool:
    cleaned = re.sub(
        r"^(section\s+|appendix\s+[a-z0-9]+[\.:]?\s*|\d+(\.\d+)*[\.:]?\s*)",
        "",
        text.strip().lower(),
    )
    cleaned = re.sub(r"[:\.\-\s]+$", "", cleaned)
    return cleaned in BOILERPLATE_HEADINGS


def _collect_excluded_refs(doc, skip_front_matter: bool) -> tuple[set, bool]:
  """Single-pass helper that walks doc.iterate_items() and tracks boilerplate state.

    Returns (excluded_refs, reached_body).
    """
  excluded_refs = set()
  in_body = not skip_front_matter
  in_boilerplate = False

  for item, _level in doc.iterate_items():
    label = getattr(item, "label", None)

    if label in {DocItemLabel.PAGE_HEADER, DocItemLabel.PAGE_FOOTER}:
      excluded_refs.add(item.self_ref)
      continue

    if isinstance(item, TextItem):
      text = item.text.strip()

      if label == DocItemLabel.SECTION_HEADER:
        if TOC_DOTS_RE.search(text) or len(text) > 250:
          item.label = DocItemLabel.TEXT
          excluded_refs.add(item.self_ref)
          continue

        if not in_body:
          if MAJOR_SECTION_RE.match(text) and not is_boilerplate_heading(text):
            in_body = True
            in_boilerplate = False
          else:
            excluded_refs.add(item.self_ref)
            continue
        else:
          if is_boilerplate_heading(text):
            in_boilerplate = True
            excluded_refs.add(item.self_ref)
            continue
          elif in_boilerplate and MAJOR_SECTION_RE.match(text):
            in_boilerplate = False

      if not in_body or in_boilerplate or TOC_DOTS_RE.search(text):
        excluded_refs.add(item.self_ref)

    elif isinstance(item, TableItem):
      if not in_body or in_boilerplate:
        excluded_refs.add(item.self_ref)

  return excluded_refs, in_body


def clean_nist_document(doc) -> set:
    skip_front_matter = len(doc.pages) > 3
    excluded_refs, reached_body = _collect_excluded_refs(doc, skip_front_matter)

    if not reached_body:
        excluded_refs, _ = _collect_excluded_refs(doc, skip_front_matter=False)

    return excluded_refs


def fetch_csrc_publications_links():
    csrc_publications_links = set()

    BASE_URL = (
        "https://csrc.nist.gov"
    )

    #SEARCH_URL = f"{BASE_URL}/publications/search"
    SEARCH_URL = f"{BASE_URL}/publications/search?sortBy-lg=relevance&viewMode-lg=brief&ipp-lg=50&status-lg=Final&series-lg=FIPS%2CSP%2CIR%2CCSWP%2CTN%2CVTS%2CAI%2CGCR%2CProject+Description%2CITL+Bulletin%2CJournal+Article%2CConference+Paper%2CBook%2CBook+Section%2COther&topicsMatch-lg=ANY&controlsMatch-lg=ANY"

    params = {
        "sortBy-lg": "releasedate DESC",
        "viewMode-lg": "brief",
        "ipp-lg": 100,  # 100 items per page -> ~17 requests total for 1,644 docs
        "page": 1,
    }

    with requests.Session() as session:
        while True:
            response = session.get(SEARCH_URL, params=params, timeout=30)
            response.raise_for_status()

            soup = BeautifulSoup(response.content, "html.parser")
            anchors = soup.select('#publications-results-table a[href^="/pubs/"]')

            if not anchors:
                break

            new_links = set()
            for a in anchors:
                new_links.add(urljoin(BASE_URL, a["href"]))

            if new_links <= csrc_publications_links:
                break
            else:
                csrc_publications_links.update(new_links)

            params["page"] += 1
            time.sleep(0.01)

    return list(csrc_publications_links)


def build_structured_document(result, chunker, doc_key) -> dict:

    if result is None or result.document is None:
        return {}

    doc = result.document
    excluded_refs = clean_nist_document(doc)

    valid_tables = {}
    for idx, table in enumerate(doc.tables):
        if table.self_ref in excluded_refs:
            continue
        page_no = next(iter(table.prov)).page_no if table.prov else None
        table_id = f"{doc_key}_table_{idx}"
        valid_tables[table.self_ref] = {
            "table_id": table_id,
            "doc_key": doc_key,
            "table_index": idx,
            "page_no": page_no,
            "markdown": table.export_to_markdown(doc=doc),
            "headings": []
        }

    sections = []
    section_idx = 0

    for chunk in chunker.chunk(doc):
        chunk_items = chunk.meta.doc_items if chunk.meta.doc_items else []
        chunk_refs = {item.self_ref for item in chunk_items}

        if chunk_refs and chunk_refs.issubset(excluded_refs):
            continue

        headings = chunk.meta.headings if chunk.meta.headings else []
        if any(is_boilerplate_heading(h) for h in headings):
            continue

        chunk_table_ids = []
        for item in chunk_items:
            if isinstance(item, TableItem) and item.self_ref in valid_tables:
                t_rec = valid_tables[item.self_ref]
                chunk_table_ids.append(t_rec["table_id"])
                if not t_rec["headings"]:
                    t_rec["headings"] = headings

        page_numbers = sorted({
            prov.page_no
            for item in chunk.meta.doc_items
            if getattr(item, "prov", None)
            for prov in item.prov
        })

        contextualized_text = chunker.contextualize(chunk=chunk)

        sections.append({
            "section_index": section_idx,
            "headings": headings if headings else ["Body"],
            "text": contextualized_text,
            "raw_text": chunk.text,
            "has_table": bool(chunk_table_ids),
            "table_ids": sorted(set(chunk_table_ids)),
            "page_numbers": page_numbers,
        })
        section_idx += 1

    cleaned_body_text = "\n\n".join(s["text"] for s in sections)

    return {
        #"full_markdown": markdown,
        "sections": sections,
        "tables": list(valid_tables.values()),
        "hash": get_content_hash(cleaned_body_text),
        "stats": {
            "page_count": len(doc.pages),
            "word_count": len(cleaned_body_text.split()),
            "section_count": len(sections),
            "table_count": len(valid_tables)
        }
    }


def extract_publication_data(url, converter, chunker, session):
    try:
        # Polite jitter prevents 3 workers from hitting csrc.nist.gov in lockstep
        time.sleep(random.uniform(0.5, 1.5))

        response = session.get(url, headers=headers, timeout=(10, 45))
        response.raise_for_status()

        soup = BeautifulSoup(response.text, "html.parser")

        doc_key = soup.find(id='pub-header-full-display')
        title = soup.find(id='pub-title')
        authors = soup.find(id='pub-authors-container') or soup.find(id='pub-editors-container')
        abstract = soup.find(id='pub-detail-abstract-all') or soup.find(id='pub-detail-abstract-info-full')
        publication_history = soup.find(id='pub-history-container')
        download_link_element = (
                soup.find(id="pub-local-download-link")
                or soup.find(id="pub-doi-link")
                or soup.find("a", href=re.compile(r"\.pdf($|\?)", re.IGNORECASE))
        )

        doc_key = doc_key.get_text(strip=True)
        title = title.get_text(strip=True) if title else ''
        authors = authors.get_text(strip=True).split(',') if authors else []
        abstract = abstract.get_text(strip=True).replace('Hide full abstract', '') if abstract else ''
        publication_history = publication_history.get_text(strip=True) if publication_history else ''
        publication_href = download_link_element.get('href') if download_link_element else ''
        publication_download_link = urljoin(url, publication_href) if publication_href else ''

        publication_date = normalize_nist_date(publication_history)

        result = None

        if publication_download_link:
            try:
                pdf_file = session.get(
                    publication_download_link, headers=headers, timeout=(10, 60), allow_redirects=True
                )
                pdf_file.raise_for_status()

                content_type = pdf_file.headers.get("Content-Type", "").lower()
                if "application/pdf" not in content_type and not pdf_file.content.startswith(b"%PDF"):
                    print(f"Skipping {doc_key}: Download URL returned non-PDF ({content_type})")
                else:
                    pdf_stream = DocumentStream(
                        name=f"{doc_key}.pdf", stream=BytesIO(pdf_file.content)
                    )
                    result = converter.convert(pdf_stream)
                    del pdf_stream

                del pdf_file

            except Exception as e:
                print(f'Failed to convert {doc_key}: {e}')

        else:
            print(f"Skipping '{doc_key}': No valid link to download document ...")

        structured_document = build_structured_document(result, chunker, doc_key)
        del result
        gc.collect()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

        pub_doc = {
            "doc_key": doc_key,
            "title": title,
            "authors": authors,
            "abstract": abstract,
            "publication_date": publication_date,
            "nist_page_url": url,
            "pdf_download_link": publication_download_link,
            "parser": "docling",
            "content_hash": structured_document.get("hash"),
            "stats": structured_document.get("stats", {})
        }

        chunks_docs = [
            {
                "doc_key": doc_key,
                "title": title,
                "publication_date": publication_date,
                "nist_page_url": url,
                **section
            }
            for section in structured_document.get("sections", [])
        ]

        table_docs = [
            {
                "title": title,
                "publication_date": publication_date,
                "nist_page_url": url,
                **table
            }
            for table in structured_document.get("tables", [])
        ]

        return pub_doc, chunks_docs, table_docs

    except Exception as e:
        print(f"Problem processing {url}: {e}")
        return None, None
