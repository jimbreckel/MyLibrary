import datetime
import re
from typing import Any, Dict, List, Optional, Tuple
from django.db.models import Case, F, IntegerField, Q, Value, When
from django.db.models.expressions import RawSQL
from .models import CatalogItem, FileLocation, exclude_vx_restricted_queryset


def build_top_folder_q_filter(folders: List[str], vx_unlocked: bool = False) -> Q:
    """
    Build an indexed Q filter on `CatalogItem` matching one or more virtual top-level folders
    using PostgreSQL's `idx_filelocation_top_folder_lower` functional index.
    """
    clean_folders = [
        str(f).strip().lower()
        for f in (folders or [])
        if str(f or '').strip() and (vx_unlocked or str(f).strip().lower() != 'archive-x')
    ]
    if not clean_folders:
        return Q()
    placeholders = ', '.join(['%s'] * len(clean_folders))
    return Q(
        id__in=RawSQL(
            f"SELECT catalog_item_id FROM catalog_filelocation WHERE LOWER(catalog_top_folder(file_path)) IN ({placeholders})",
            clean_folders,
        )
    )


def build_periodical_series_q_filter(series_names: List[str]) -> Q:
    """
    Build an indexed Q filter on `CatalogItem` matching one or more periodical series/publications
    using PostgreSQL's `idx_filelocation_periodical_series` functional index + `authors` index,
    automatically expanding 'The X' <-> 'X' and CamelCase variants (e.g. 'TheWallStreetJournal').
    """
    clean_series = [str(s).strip() for s in (series_names or []) if str(s or '').strip()]
    if not clean_series:
        return Q()
    expanded: List[str] = []
    for s in clean_series:
        spaced = re.sub(r'(?<=[a-z])(?=[A-Z])', ' ', s).strip()
        base_variants = [s, spaced]
        for bv in list(base_variants):
            if bv.lower().startswith('the ') and len(bv) > 4:
                base_variants.append(bv[4:].strip())
            else:
                base_variants.append(f"The {bv}")
        for bv in list(base_variants):
            no_space = re.sub(r'\s+', '', bv)
            for cand in (bv, no_space):
                if cand and cand not in expanded:
                    expanded.append(cand)
    placeholders = ', '.join(['%s'] * len(expanded))
    return (
        Q(
            id__in=RawSQL(
                f"SELECT catalog_item_id FROM catalog_filelocation WHERE catalog_periodical_series(file_path) IN ({placeholders})",
                expanded,
            )
        )
        | Q(item_type='MAGAZINE', authors__in=expanded)
    )


def build_periodical_toc_q_filter(term: str, field_scope: str = 'all') -> Q:
    """
    Build an indexed Q filter on `CatalogItem` matching `catalog_periodical_toc` rows
    (article/story titles, contributor authors like in Asimov's Science Fiction, summaries, or sections).
    Ensures `catalog_periodical_toc` exists before building the subquery.
    """
    clean_t = str(term or '').strip()
    if not clean_t:
        return Q()
    try:
        from .opds import _ensure_periodical_toc_table
        _ensure_periodical_toc_table()
    except Exception:
        pass
    like_pat = f"%{clean_t}%"
    if field_scope == 'author':
        tokens = [w.strip('.,') for w in re.split(r'\s+', clean_t) if len(w.strip('.,')) >= 2]
        if len(tokens) >= 2:
            where_sql = " AND ".join(["article_authors ILIKE %s"] * len(tokens))
            params = [f"%{t}%" for t in tokens]
            return Q(
                id__in=RawSQL(
                    f"SELECT catalog_item_id FROM catalog_periodical_toc WHERE {where_sql}",
                    params,
                )
            )
        return Q(
            id__in=RawSQL(
                "SELECT catalog_item_id FROM catalog_periodical_toc WHERE article_authors ILIKE %s",
                [like_pat],
            )
        )
    if field_scope == 'title':
        return Q(
            id__in=RawSQL(
                "SELECT catalog_item_id FROM catalog_periodical_toc WHERE article_title ILIKE %s",
                [like_pat],
            )
        )
    return Q(
        id__in=RawSQL(
            """
            SELECT catalog_item_id
            FROM catalog_periodical_toc
            WHERE article_title ILIKE %s
               OR article_authors ILIKE %s
               OR summary ILIKE %s
               OR section ILIKE %s
            """,
            [like_pat, like_pat, like_pat, like_pat],
        )
    )


# Structured reference of all supported search keywords & operators for UI hints and autocomplete
SEARCH_KEYWORDS_SPEC: List[Dict[str, Any]] = [
    # Field Scopes
    {
        'keyword': '"word"',
        'aliases': ['word:', 'w:', 'exact:'],
        'category': 'Field',
        'insert': 'word:',
        'is_prefix': True,
        'example': '"AI" or word:Go',
        'label': 'Whole Word Match',
        'desc': 'Wrap in quotes ("AI", "Go") or use word:Go (w:Go) to match whole words only',
    },
    {
        'keyword': 'title:',
        'aliases': ['t:'],
        'category': 'Field',
        'insert': 'title:',
        'is_prefix': True,
        'example': 'title:"Dune Messiah"',
        'label': 'Title Match',
        'desc': 'Limit search to book title only (use quotes for multi-word titles)',
    },
    {
        'keyword': 'author:',
        'aliases': ['a:'],
        'category': 'Field',
        'insert': 'author:',
        'is_prefix': True,
        'example': 'author:"Brandon Sanderson"',
        'label': 'Author Match',
        'desc': 'Limit search to author name only',
    },
    {
        'keyword': 'pub:',
        'aliases': ['publisher:'],
        'category': 'Field',
        'insert': 'pub:',
        'is_prefix': True,
        'example': 'pub:"O\'Reilly"',
        'label': 'Publisher Match',
        'desc': 'Limit search to publisher name (e.g. pub:Packt, pub:Apress, pub:Tor)',
    },
    {
        'keyword': 'isbn:',
        'aliases': [],
        'category': 'Field',
        'insert': 'isbn:',
        'is_prefix': True,
        'example': 'isbn:9780593135204',
        'label': 'ISBN Match',
        'desc': 'Exact or prefix ISBN-10 / ISBN-13 lookup',
    },
    {
        'keyword': 'asin:',
        'aliases': [],
        'category': 'Field',
        'insert': 'asin:',
        'is_prefix': True,
        'example': 'asin:B08F685349',
        'label': 'ASIN Match',
        'desc': 'Amazon Kindle / Audible ASIN lookup',
    },
    {
        'keyword': 'desc:',
        'aliases': ['synopsis:', 'summary:'],
        'category': 'Field',
        'insert': 'desc:',
        'is_prefix': True,
        'example': 'desc:cyberpunk',
        'label': 'Synopsis / Description',
        'desc': 'Search inside book synopsis / description text',
    },
    {
        'keyword': 'toc:',
        'aliases': ['article:', 'contents:', 'story:', 'paper:'],
        'category': 'Field',
        'insert': 'toc:',
        'is_prefix': True,
        'example': 'toc:"Connie Willis" or toc:"Ontology"',
        'label': 'Table of Contents (Magazines & Proceedings)',
        'desc': 'Search extracted Table of Contents articles, short stories, conference papers, and contributor authors across periodicals and conference/collection books',
    },
    {
        'keyword': 'cat:',
        'aliases': ['category:', 'folder:', 'dir:'],
        'category': 'Field',
        'insert': 'cat:',
        'is_prefix': True,
        'example': 'cat:"Science Fiction"',
        'label': 'Category Directory',
        'desc': 'Limit to top-level category directory (Fiction, Science Fiction, Political, Recipes, etc.)',
    },
    {
        'keyword': 'tag:',
        'aliases': ['subject:'],
        'category': 'Field',
        'insert': 'tag:',
        'is_prefix': True,
        'example': 'tag:History',
        'label': 'Enriched Subject Tag',
        'desc': 'Limit to books with a matching enriched subject / genre tag',
    },
    {
        'keyword': 'file:',
        'aliases': ['filename:'],
        'category': 'Field',
        'insert': 'file:',
        'is_prefix': True,
        'example': 'file:retail',
        'label': 'Filename Match',
        'desc': 'Search physical file names on disk',
    },
    {
        'keyword': 'fletter:',
        'aliases': ['fname_char:', 'firstchar:'],
        'category': 'Field',
        'insert': 'fletter:',
        'is_prefix': True,
        'example': 'fletter:A or fletter:0 or fletter:#',
        'label': 'First Filename Character',
        'desc': 'Filter by 1st character of physical filename (A-Z, 0-9, or # for symbols/punctuation)',
    },
    # Format, Type & Year
    {
        'keyword': 'format:epub',
        'aliases': ['fmt:epub', 'ext:epub', 'format:pdf', 'format:mobi', 'format:azw3'],
        'category': 'Format & Date',
        'insert': 'format:epub',
        'is_prefix': False,
        'example': 'format:epub',
        'label': 'Format (EPUB/PDF/MOBI)',
        'desc': 'Limit by file format (format:epub, format:pdf, format:mobi, format:azw3, -format:pdf)',
    },
    {
        'keyword': 'type:book',
        'aliases': ['type:magazine', 'type:mag', 'type:kindle', 'type:audible', 'type:audiobook'],
        'category': 'Format & Date',
        'insert': 'type:book',
        'is_prefix': False,
        'example': 'type:book',
        'label': 'Media Type',
        'desc': 'Limit by catalog item type (book, magazine, kindle, audible, audiobook)',
    },
    {
        'keyword': 'yyyy..zzzz',
        'aliases': ['@yyyy@', 'year:', 'published:', 'after:', 'before:'],
        'category': 'Format & Date',
        'insert': '1990..2000',
        'is_prefix': False,
        'example': '1990..2000 or 2000..1990 or @2026@',
        'label': 'Publication Year / Directional Range (yyyy..zzzz)',
        'desc': 'Type 1990..2000 (sorts 1990→2000 ascending), 2000..1990 (sorts 2000→1990 descending), @yyyy@, or year:>=2024',
    },
    # Status & Virtual Shelves
    {
        'keyword': 'is:enriched',
        'aliases': ['+enriched'],
        'category': 'Shelf & Status',
        'insert': 'is:enriched',
        'is_prefix': False,
        'example': 'is:enriched python',
        'label': 'Enriched Books Only',
        'desc': 'Only include books already enriched by epubmeta',
    },
    {
        'keyword': 'is:unenriched',
        'aliases': ['-is:enriched', 'is:needs_enriching'],
        'category': 'Shelf & Status',
        'insert': 'is:unenriched',
        'is_prefix': False,
        'example': 'is:unenriched',
        'label': 'Needs Enriching Only',
        'desc': 'Only include books that have not been enriched yet',
    },
    {
        'keyword': 'is:review',
        'aliases': ['is:needs_review'],
        'category': 'Shelf & Status',
        'insert': 'is:review',
        'is_prefix': False,
        'example': 'is:review',
        'label': 'In Review Queue',
        'desc': 'Books flagged for metadata review in scanner_state.db',
    },
    {
        'keyword': 'is:interesting',
        'aliases': ['is:starred'],
        'category': 'Shelf & Status',
        'insert': 'is:interesting',
        'is_prefix': False,
        'example': 'is:interesting',
        'label': 'Interesting Shelf',
        'desc': 'Books marked ⭐ Interesting to read/download next',
    },
    {
        'keyword': 'is:badmeta',
        'aliases': ['is:bad', 'is:flagged'],
        'category': 'Shelf & Status',
        'insert': 'is:badmeta',
        'is_prefix': False,
        'example': 'is:badmeta',
        'label': 'Bad Metadata Shelf',
        'desc': 'Books flagged as having bad metadata from Moon+ Reader or Web UI',
    },
    {
        'keyword': 'is:quarantined',
        'aliases': ['is:quarantine'],
        'category': 'Shelf & Status',
        'insert': 'is:quarantined',
        'is_prefix': False,
        'example': 'is:quarantined',
        'label': 'Quarantined (Missing Copy)',
        'desc': 'Quarantined corrupt/empty books that have no valid replacement copy in your library',
    },
    {
        'keyword': 'is:reading',
        'aliases': ['is:bookmarked', 'is:unread', 'is:read', 'has:notes'],
        'category': 'Shelf & Status',
        'insert': 'is:reading',
        'is_prefix': False,
        'example': 'is:reading',
        'label': 'Reading / Bookmarked',
        'desc': 'Filter by Moon+ / Kindle reading state (is:reading, is:unread, is:read, is:bookmarked, has:notes)',
    },
    {
        'keyword': 'is:amazon',
        'aliases': ['is:kindle', 'is:kindleplus', 'is:audible'],
        'category': 'Shelf & Status',
        'insert': 'is:amazon',
        'is_prefix': False,
        'example': 'is:kindle',
        'label': 'Amazon / Kindle / Audible',
        'desc': 'Limit to books in your Amazon Kindle, Kindle+, or Audible library',
    },
    # Completeness, Exclusion & Sort
    {
        'keyword': 'missing:desc',
        'aliases': ['missing:description', 'missing:synopsis', 'missing:summary', 'is:nodesc', 'has:desc', 'has:description', '-missing:desc'],
        'category': 'Completeness & Sort',
        'insert': 'missing:desc',
        'is_prefix': False,
        'example': 'missing:desc',
        'label': 'No Description Available',
        'desc': 'Find items with no description / summary ("No description available…"); use has:desc for items with a summary',
    },
    {
        'keyword': 'missing:cover',
        'aliases': ['has:cover', 'missing:isbn', 'has:isbn', 'missing:author', '-missing:author', 'missing:year', 'has:year'],
        'category': 'Completeness & Sort',
        'insert': 'missing:cover',
        'is_prefix': False,
        'example': 'missing:cover or missing:author',
        'label': 'Has / Missing Metadata',
        'desc': 'Find books with or missing cover, isbn, author (-missing:author for known author), or year',
    },
    {
        'keyword': '-term',
        'aliases': ['-author:', '-format:pdf'],
        'category': 'Completeness & Sort',
        'insert': '-',
        'is_prefix': True,
        'example': 'python -beginner',
        'label': 'Exclude (-)',
        'desc': 'Prefix any word or keyword with - to exclude matches (e.g. -format:pdf, -author:Unknown)',
    },
    {
        'keyword': 'sort:newest',
        'aliases': ['sort:oldest', 'sort:added', 'sort:title', 'sort:author'],
        'category': 'Completeness & Sort',
        'insert': 'sort:newest',
        'is_prefix': False,
        'example': 'author:Asimov sort:newest',
        'label': 'Sort Order',
        'desc': 'Order results directly from search (sort:newest, sort:oldest, sort:added, sort:title, sort:author)',
    },
    {
        'keyword': '+enrich',
        'aliases': ['!enrich', '+badmeta'],
        'category': 'Actions',
        'insert': '+enrich',
        'is_prefix': False,
        'example': 'Helidon +enrich',
        'label': 'On-Demand Action',
        'desc': 'Append +enrich to enrich top unenriched search results on the fly (or +badmeta in OPDS)',
    },
]


_TOKEN_RE = re.compile(
    r'(-?[A-Za-z_+!]+:"[^"]*"|-?[A-Za-z_+!]+:\'[^\']*\'|-?"[^"]+"|-?\'[^\']+\'|\S+)'
)


def normalize_title(title):
    """Normalize a title by removing subtitles, parentheticals, bracketed notes, and trailing ISBN/release junk."""
    if not title:
        return ""
    title = re.sub(r'\.(?:epub|pdf|mobi|azw3?|chm|djvu)$', '', str(title), flags=re.I)
    title = re.sub(r'\(.*?\)', '', title)
    title = re.sub(r'\[.*?\]', '', title)
    title = re.sub(
        r'(?<=[\w\)\]])(?:\s*[-–—_]+\s*|\s+)(?:isbn[:\s\-]*)?(?:97[89][-\s]?(?:\d[-\s]?){9}\d|\d{9}[\dXx])(?:[\s_\-]*(?:web|ebook|retail|book|print|pdf|epub|mobi|azw3?|chm))*\s*$',
        '',
        title,
        flags=re.I,
    )
    title = re.sub(r'(?:[-_]+|\s+-\s*)WEB\s*$', '', title, flags=re.I)

    for sep in (':', ' - '):
        if sep in title:
            parts = title.split(sep)
            if len(parts[0].strip()) >= 3:
                title = parts[0]

    title = re.sub(r'[^\w\s]', '', title)
    title = re.sub(r'\s+', ' ', title)
    return title.strip().lower()


def normalize_author(author):
    """Normalize author string by converting to lowercase and removing spaces and punctuation."""
    if not author:
        return ""
    author = author.lower()
    author = re.sub(r'[^a-z0-9]', '', author)
    return author


def _is_garbage_or_placeholder_title(title: str) -> bool:
    if not title:
        return True
    s = str(title).strip()
    if len(s) < 2:
        return True
    return bool(
        re.search(
            r'^(?:'
            r'untitled\b|'
            r'.*\.(?:indd|qxd|qxp|pmd|pm6|p65|fm|mif|doc|docx|pdf|ps|eps|dvi|tex|rtf|tmp)$|'
            r'\d{2,4}[_\-\s].*(?:ffirs|ftoc|fbetw|flast|fpref|c01|ch01|cover|front|final|title)|'
            r'0\d\s+cover\b|'
            r'cover\s+final|'
            r'\d{3}_[A-Za-z0-9_]+$|'
            r'microsoft\s+word\s*-|'
            r'slide\s+\d+$'
            r')',
            s,
            re.IGNORECASE,
        )
    )


def _is_garbage_or_placeholder_author(authors: str) -> bool:
    if not authors:
        return True
    s = str(authors).strip()
    low = s.lower()
    if low in (
        '', 'unknown', 'unknown author', '..', '.', 'admin', 'administrator',
        'user', 'owner', 'default', 'root', 'guest', 'author', 'yyepg', 'asura01',
        'fk', 'jess', 'bartdevries', 'ncargill', 'jturner', 'ldilk',
    ):
        return True
    # Single lowercase token with no spaces (e.g. 'fk', 'ncargill', 'jturner', 'ldilk')
    if ' ' not in s and re.match(r'^[a-z][a-z0-9_.-]{0,14}$', s):
        return True
    return False


def find_similar_item(title, authors, isbn=None, asin=None, threshold=0.6):
    """
    Finds an existing CatalogItem that matches the metadata using indexed identifiers,
    exact B-tree lookups, or targeted similarity matching.
    Never merges items that have garbage DTP production titles (`.indd`, `.qxd`, `ffirs`)
    or different book titles that merely share a publisher/series tag or a bad ISBN.
    """
    if _is_garbage_or_placeholder_title(title):
        return None

    norm_title = normalize_title(title)
    norm_author = normalize_author(authors) if not _is_garbage_or_placeholder_author(authors) else ""

    if isbn:
        item = CatalogItem.objects.filter(isbn=isbn).first()
        if item and not _is_garbage_or_placeholder_title(item.title):
            cand_norm_title = normalize_title(item.title)
            if not norm_title or not cand_norm_title or (
                norm_title == cand_norm_title
                or norm_title in cand_norm_title
                or cand_norm_title in norm_title
            ):
                return item

    if asin:
        item = CatalogItem.objects.filter(asin=asin).first()
        if item and not _is_garbage_or_placeholder_title(item.title):
            return item

    if _is_garbage_or_placeholder_author(authors):
        return None

    item = CatalogItem.objects.filter(title=title, authors=authors).first()
    if item:
        return item

    if norm_title and norm_author:
        same_author_items = list(CatalogItem.objects.filter(authors=authors)[:50])
        for candidate in same_author_items:
            if not _is_garbage_or_placeholder_title(candidate.title) and normalize_title(candidate.title) == norm_title:
                return candidate

        same_title_items = list(CatalogItem.objects.filter(title=title)[:20])
        for candidate in same_title_items:
            if not _is_garbage_or_placeholder_author(candidate.authors) and normalize_author(candidate.authors) == norm_author:
                return candidate

        try:
            from .opds import _authors_refer_to_same_work, _canonical_work_title_info
            _, clean_base, norm_base, item_ed = _canonical_work_title_info(title)
            if clean_base and len(clean_base) >= 4 and norm_base:
                cands = list(
                    CatalogItem.objects.filter(title__istartswith=clean_base.strip())
                    .order_by()[:40]
                )
                for candidate in cands:
                    if _is_garbage_or_placeholder_title(candidate.title) or _is_garbage_or_placeholder_author(candidate.authors):
                        continue
                    if not _authors_refer_to_same_work(candidate.authors or '', authors):
                        continue
                    _, _, cand_base, cand_ed = _canonical_work_title_info(candidate.title or '')
                    if cand_base == norm_base and (not item_ed or not cand_ed or item_ed == cand_ed):
                        return candidate
        except Exception:
            pass

    return None


def _build_whole_word_q(field_name: str, term: str) -> Q:
    """
    Build a fast PostgreSQL whole-word Q filter on `field_name`:
    combines `__icontains` (to leverage the GIN trigram index) with `__iregex`
    word-boundary matching so substrings inside longer words are excluded.
    """
    clean = (term or '').strip()
    if not clean:
        return Q()
    pattern = rf'(^|[^[:alnum:]_]){re.escape(clean)}($|[^[:alnum:]_])'
    return Q(**{f'{field_name}__icontains': clean}) & Q(**{f'{field_name}__iregex': pattern})


def parse_search_query(query_string: str) -> Dict[str, Any]:
    """
    Parse a search query string into structured keyword filters, status flags,
    date bounds, sort overrides, action triggers, and free-text terms.
    """
    raw = (query_string or '').replace('\x00', '').strip()
    parsed: Dict[str, Any] = {
        'raw_query': raw,
        'free_terms': [],           # List[str]
        'whole_word_terms': [],     # List[str] (quoted terms or \bterm\b)
        'neg_free_terms': [],       # List[str]
        'neg_whole_word_terms': [], # List[str] (negated quoted terms -"word")
        'field_filters': [],        # List[Tuple[str, str, bool]] -> (canonical_field, value, negated)
        'year_filters': [],         # List[Tuple[str, int, Optional[int], bool]] -> (op, y1, y2, negated)
        'status_flags': [],         # List[Tuple[str, bool]] -> (canonical_flag, negated)
        'sort_override': '',        # str
        'enrich_on_search': False,
        'flag_bad_on_search': False,
        'active_badges': [],        # List[Dict[str, str]] for UI display & removal
    }
    if not raw:
        return parsed

    # Recognize the literal UI card placeholder ("No description available. Sync or edit this catalog item to add a summary."
    # or "no description available") and treat it directly as `missing:desc` instead of a literal text match!
    _no_desc_phrase_re = re.compile(
        r'["\']?\bno\s+description\s+available(?:\.\s*sync\s+or\s+edit\s+this\s+catalog\s+item\s+to\s+add\s+a\s+summary\.?|\s+for\s+this\s+item\.?|\.)?["\']?',
        re.IGNORECASE,
    )
    _m_nd = _no_desc_phrase_re.search(raw)
    if _m_nd:
        matched_nd = _m_nd.group(0).strip()
        parsed['status_flags'].append(('has_desc', True))
        parsed['active_badges'].append({
            'raw': matched_nd,
            'label': 'No Description Available (missing:desc)',
            'kind': 'meta',
        })
        raw = _no_desc_phrase_re.sub(' ', raw).strip()
        if not raw:
            for b in parsed['active_badges']:
                b.setdefault('token', b.get('raw', ''))
                b.setdefault('type', b.get('kind', 'meta'))
            return parsed

    tokens = _TOKEN_RE.findall(raw)
    field_alias_map = {
        'word': 'word',
        'w': 'word',
        'exact': 'word',
        'title': 'title',
        't': 'title',
        'author': 'author',
        'authors': 'author',
        'a': 'author',
        'pub': 'publisher',
        'publisher': 'publisher',
        'isbn': 'isbn',
        'asin': 'asin',
        'desc': 'description',
        'description': 'description',
        'synopsis': 'description',
        'summary': 'description',
        'toc': 'toc',
        'article': 'toc',
        'contents': 'toc',
        'story': 'toc',
        'series': 'series',
        'file': 'file',
        'filename': 'file',
        'fletter': 'fletter',
        'firstletter': 'fletter',
        'fileletter': 'fletter',
        'path': 'path',
        'cat': 'category',
        'category': 'category',
        'folder': 'category',
        'dir': 'category',
        'tag': 'tag',
        'tags': 'tag',
        'subject': 'tag',
        'format': 'format',
        'fmt': 'format',
        'ext': 'format',
        'type': 'type',
    }

    explicit_sort = False
    for tok in tokens:
        t_low = tok.lower()
        # Action triggers (+enrich, !enrich, +badmeta, !badmeta)
        if t_low in ('+enrich', '!enrich'):
            parsed['enrich_on_search'] = True
            parsed['active_badges'].append({'raw': tok, 'label': '✨ +enrich (On-Demand)', 'kind': 'action'})
            continue
        if t_low in ('+bad', '!bad', '+badmeta', '!badmeta', '+badmetadata', '!badmetadata', '+fixmeta', '!fixmeta'):
            parsed['flag_bad_on_search'] = True
            parsed['active_badges'].append({'raw': tok, 'label': '🚩 +badmeta (Flag Result)', 'kind': 'action'})
            continue
        if t_low in ('+enriched',):
            parsed['status_flags'].append(('enriched', False))
            parsed['active_badges'].append({'raw': tok, 'label': 'Status: Enriched', 'kind': 'status'})
            continue
        if t_low in ('-enriched',):
            parsed['status_flags'].append(('enriched', True))
            parsed['active_badges'].append({'raw': tok, 'label': 'Status: Not Enriched', 'kind': 'status'})
            continue

        negated = False
        work = tok
        if work.startswith('-') and len(work) > 1:
            negated = True
            work = work[1:]

        # Bare directional year range `yyyy..zzzz` (e.g. `1990..2000` -> 1990 first; `2000..1990` / `9999..0000` -> newest first)
        m_bare_rng = re.match(r'^(\d{4})\.\.(\d{4})$', work)
        if m_bare_rng:
            raw_y1, raw_y2 = int(m_bare_rng.group(1)), int(m_bare_rng.group(2))
            y_min, y_max = (raw_y1, raw_y2) if raw_y1 <= raw_y2 else (raw_y2, raw_y1)
            dir_sort = 'pubdate_asc' if raw_y1 <= raw_y2 else 'pubdate_desc'
            if y_max < datetime.MINYEAR or y_min > datetime.MAXYEAR:
                parsed['year_filters'].append(('impossible', raw_y1, raw_y2, negated))
                parsed['active_badges'].append({
                    'raw': tok,
                    'label': f"Year Out of Range ({raw_y1}..{raw_y2}; valid: 0001–9999)",
                    'kind': 'exclude',
                })
            else:
                c_min = max(datetime.MINYEAR, y_min)
                c_max = min(datetime.MAXYEAR, y_max)
                disp_y1 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y1))
                disp_y2 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y2))
                parsed['year_filters'].append(('range', c_min, c_max, negated))
                parsed['active_badges'].append({
                    'raw': tok,
                    'label': (
                        f"Not Published: {c_min}–{c_max}"
                        if negated
                        else f"Published: {disp_y1}→{disp_y2} ({disp_y1} First)"
                    ),
                    'kind': 'date',
                })
                if not negated and not explicit_sort:
                    parsed['sort_override'] = dir_sort
            continue

        # Shorthand `@yyyy@` (or `@yyyy..zzzz@`) -> filter by publication year (directional sort for ranges, newest first for single year)
        m_at_yr = re.match(r'^@(\d{1,6})(?:(?:\.\.|-)(\d{1,6}))?@$', work)
        if m_at_yr:
            raw_y1 = int(m_at_yr.group(1))
            raw_y2 = int(m_at_yr.group(2)) if m_at_yr.group(2) is not None else None
            if raw_y2 is not None:
                y_min, y_max = (raw_y1, raw_y2) if raw_y1 <= raw_y2 else (raw_y2, raw_y1)
                dir_sort = 'pubdate_asc' if raw_y1 <= raw_y2 else 'pubdate_desc'
                if y_max < datetime.MINYEAR or y_min > datetime.MAXYEAR:
                    parsed['year_filters'].append(('impossible', raw_y1, raw_y2, negated))
                    parsed['active_badges'].append({
                        'raw': tok,
                        'label': f"Year Out of Range ({raw_y1}..{raw_y2}; valid: 0001–9999)",
                        'kind': 'exclude',
                    })
                else:
                    c_min = max(datetime.MINYEAR, y_min)
                    c_max = min(datetime.MAXYEAR, y_max)
                    disp_y1 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y1))
                    disp_y2 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y2))
                    parsed['year_filters'].append(('range', c_min, c_max, negated))
                    parsed['active_badges'].append({
                        'raw': tok,
                        'label': (
                            f"Not Published: {c_min}–{c_max}"
                            if negated
                            else f"Published: {disp_y1}→{disp_y2} ({disp_y1} First)"
                        ),
                        'kind': 'date',
                    })
                    if not negated and not explicit_sort:
                        parsed['sort_override'] = dir_sort
            else:
                if raw_y1 < datetime.MINYEAR or raw_y1 > datetime.MAXYEAR:
                    parsed['year_filters'].append(('impossible', raw_y1, None, negated))
                    parsed['active_badges'].append({
                        'raw': tok,
                        'label': f"Year Out of Range ({raw_y1}; valid: 0001–9999)",
                        'kind': 'exclude',
                    })
                else:
                    parsed['year_filters'].append(('exact', raw_y1, None, negated))
                    parsed['active_badges'].append({
                        'raw': tok,
                        'label': f"{'Not ' if negated else ''}Published: {raw_y1} (Newest First)",
                        'kind': 'date',
                    })
                    if not negated and not explicit_sort and not parsed['sort_override']:
                        parsed['sort_override'] = 'pubdate_desc'
            continue

        if ':' in work:
            k_raw, v_raw = work.split(':', 1)
            k = k_raw.lower().strip()
            v = v_raw.strip()
            if (v.startswith('"') and v.endswith('"')) or (v.startswith("'") and v.endswith("'")):
                v = v[1:-1].strip()
            if not v:
                continue

            # 1. Year / Date operators (`year:`, `published:`, `after:`, `since:`, `before:`)
            if k in ('year', 'published', 'pubyear', 'after', 'since', 'before'):
                v_clean = v.strip()
                if k in ('after', 'since'):
                    m_yr = re.match(r'^(\d{1,6})', v_clean)
                    if m_yr:
                        yr = int(m_yr.group(1))
                        parsed['year_filters'].append(('gte', yr, None, negated))
                        parsed['active_badges'].append({'raw': tok, 'label': f"{'Not ' if negated else ''}Published ≥ {max(1, yr)}", 'kind': 'date'})
                        continue
                elif k == 'before':
                    m_yr = re.match(r'^(\d{1,6})', v_clean)
                    if m_yr:
                        yr = int(m_yr.group(1))
                        parsed['year_filters'].append(('lte', yr, None, negated))
                        parsed['active_badges'].append({'raw': tok, 'label': f"{'Not ' if negated else ''}Published ≤ {yr}", 'kind': 'date'})
                        continue
                else:
                    m_rng = re.match(r'^(\d{1,6})\s*(?:\.\.|-)\s*(\d{1,6})$', v_clean)
                    m_cmp = re.match(r'^(>=|<=|>|<)\s*(\d{1,6})$', v_clean)
                    m_exact = re.match(r'^(\d{1,6})$', v_clean)
                    if m_rng:
                        raw_y1, raw_y2 = int(m_rng.group(1)), int(m_rng.group(2))
                        y_min, y_max = (raw_y1, raw_y2) if raw_y1 <= raw_y2 else (raw_y2, raw_y1)
                        dir_sort = 'pubdate_asc' if raw_y1 <= raw_y2 else 'pubdate_desc'
                        if y_max < datetime.MINYEAR or y_min > datetime.MAXYEAR:
                            parsed['year_filters'].append(('impossible', raw_y1, raw_y2, negated))
                            parsed['active_badges'].append({
                                'raw': tok,
                                'label': f"Year Out of Range ({raw_y1}..{raw_y2}; valid: 0001–9999)",
                                'kind': 'exclude',
                            })
                        else:
                            c_min = max(datetime.MINYEAR, y_min)
                            c_max = min(datetime.MAXYEAR, y_max)
                            disp_y1 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y1))
                            disp_y2 = max(datetime.MINYEAR, min(datetime.MAXYEAR, raw_y2))
                            parsed['year_filters'].append(('range', c_min, c_max, negated))
                            parsed['active_badges'].append({
                                'raw': tok,
                                'label': (
                                    f"Not Year: {c_min}–{c_max}"
                                    if negated
                                    else f"Year: {disp_y1}→{disp_y2} ({disp_y1} First)"
                                ),
                                'kind': 'date',
                            })
                            if not negated and not explicit_sort:
                                parsed['sort_override'] = dir_sort
                        continue
                    elif m_cmp:
                        op_sym, yr = m_cmp.group(1), int(m_cmp.group(2))
                        op_code = {'<=': 'lte', '>=': 'gte', '<': 'lt', '>': 'gt'}[op_sym]
                        parsed['year_filters'].append((op_code, yr, None, negated))
                        parsed['active_badges'].append({'raw': tok, 'label': f"{'Not ' if negated else ''}Year {op_sym} {yr}", 'kind': 'date'})
                        continue
                    elif m_exact:
                        yr = int(m_exact.group(1))
                        if yr < datetime.MINYEAR or yr > datetime.MAXYEAR:
                            parsed['year_filters'].append(('impossible', yr, None, negated))
                            parsed['active_badges'].append({
                                'raw': tok,
                                'label': f"Year Out of Range ({yr}; valid: 0001–9999)",
                                'kind': 'exclude',
                            })
                        else:
                            parsed['year_filters'].append(('exact', yr, None, negated))
                            parsed['active_badges'].append({'raw': tok, 'label': f"{'Not ' if negated else ''}Year: {yr}", 'kind': 'date'})
                        continue

            # 2. Status / Shelf / Completeness (`is:`, `has:`, `missing:`)
            if k in ('is', 'has', 'missing'):
                v_low = v.lower().replace('-', '_')
                is_neg = bool(negated) ^ (k == 'missing')
                if k in ('has', 'missing') or v_low in ('cover', 'isbn', 'asin', 'year', 'pubdate', 'pub_date', 'desc', 'description', 'synopsis', 'summary', 'toc', 'contents', 'articles', 'author', 'notes', 'highlights', 'annotations', 'bookmark', 'bookmarks', 'drm', 'encrypted'):
                    if v_low in ('year', 'pubdate', 'pub_date'):
                        parsed['status_flags'].append(('has_year', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Missing Pub Year' if is_neg else 'Has Pub Year', 'kind': 'date'})
                        continue
                    if v_low in ('drm', 'encrypted'):
                        parsed['status_flags'].append(('has_drm', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'No DRM' if is_neg else 'Has DRM / Encryption', 'kind': 'status'})
                        continue
                    if v_low in ('cover', 'thumbnail', 'art'):
                        parsed['status_flags'].append(('has_cover', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Missing Cover' if is_neg else 'Has Cover', 'kind': 'meta'})
                        continue
                    if v_low == 'isbn':
                        parsed['status_flags'].append(('has_isbn', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Missing ISBN' if is_neg else 'Has ISBN', 'kind': 'meta'})
                        continue
                    if v_low == 'asin':
                        parsed['status_flags'].append(('has_asin', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Missing ASIN' if is_neg else 'Has ASIN', 'kind': 'meta'})
                        continue
                    if v_low in ('desc', 'description', 'synopsis', 'summary'):
                        parsed['status_flags'].append(('has_desc', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'No Description Available' if is_neg else 'Has Description / Synopsis', 'kind': 'meta'})
                        continue
                    if v_low in ('toc', 'contents', 'articles'):
                        parsed['status_flags'].append(('has_toc', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Missing Magazine TOC' if is_neg else 'Has Magazine TOC', 'kind': 'meta'})
                        continue
                    if v_low in ('author', 'authors'):
                        parsed['status_flags'].append(('has_author', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': 'Unknown Author' if is_neg else 'Has Known Author', 'kind': 'meta'})
                        continue
                    if v_low in ('notes', 'note', 'highlights', 'highlight', 'annotations', 'an'):
                        parsed['status_flags'].append(('annotations', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': f"{'No ' if is_neg else ''}Highlights/Notes (.an)", 'kind': 'status'})
                        continue
                    if v_low in ('bookmark', 'bookmarks', 'bm'):
                        parsed['status_flags'].append(('bookmarked', is_neg))
                        parsed['active_badges'].append({'raw': tok, 'label': f"{'Not ' if is_neg else ''}Bookmarked", 'kind': 'status'})
                        continue

                status_map = {
                    'enriched': ('enriched', False, 'Enriched'),
                    'unenriched': ('enriched', True, 'Needs Enriching'),
                    'needs_enriching': ('enriched', True, 'Needs Enriching'),
                    'unprocessed': ('enriched', True, 'Needs Enriching'),
                    'review': ('needs_review', False, 'In Review Queue'),
                    'needs_review': ('needs_review', False, 'In Review Queue'),
                    'in_review': ('needs_review', False, 'In Review Queue'),
                    'interesting': ('interesting', False, '⭐ Interesting'),
                    'starred': ('interesting', False, '⭐ Interesting'),
                    'saved': ('interesting', False, '⭐ Interesting'),
                    'bad': ('bad_metadata', False, '🚩 Bad Metadata'),
                    'badmeta': ('bad_metadata', False, '🚩 Bad Metadata'),
                    'bad_metadata': ('bad_metadata', False, '🚩 Bad Metadata'),
                    'flagged': ('bad_metadata', False, '🚩 Bad Metadata'),
                    'bookmarked': ('bookmarked', False, 'Bookmarked'),
                    'bm': ('bookmarked', False, 'Bookmarked'),
                    'reading': ('reading', False, 'Reading (1–99%)'),
                    'inprogress': ('reading', False, 'Reading (1–99%)'),
                    'in_progress': ('reading', False, 'Reading (1–99%)'),
                    'read': ('read', False, '100% Read'),
                    'finished': ('read', False, '100% Read'),
                    'completed': ('read', False, '100% Read'),
                    'unread': ('unread', False, 'Unread (<100%)'),
                    'annotated': ('annotations', False, 'Highlights & Notes (.an)'),
                    'amazon': ('amazon', False, 'Amazon Library'),
                    'kindle': ('kindle', False, 'Amazon Kindle'),
                    'kindleplus': ('kindle_plus', False, 'Kindle+'),
                    'kindle_plus': ('kindle_plus', False, 'Kindle+'),
                    'audible': ('audible', False, 'Audible'),
                    'tomags': ('tomags', False, 'Moved to toMags'),
                    'tomag': ('tomags', False, 'Moved to toMags'),
                    'to_mags': ('tomags', False, 'Moved to toMags'),
                    'quarantined': ('quarantined', False, '☢️ Quarantined (Missing Copy)'),
                    'quarantine': ('quarantined', False, '☢️ Quarantined (Missing Copy)'),
                    'nodesc': ('has_desc', True, 'No Description Available'),
                    'no_desc': ('has_desc', True, 'No Description Available'),
                    'nodescription': ('has_desc', True, 'No Description Available'),
                    'no_description': ('has_desc', True, 'No Description Available'),
                    'missing_desc': ('has_desc', True, 'No Description Available'),
                    'missing_description': ('has_desc', True, 'No Description Available'),
                    'nosynopsis': ('has_desc', True, 'No Description Available'),
                    'no_synopsis': ('has_desc', True, 'No Description Available'),
                    'nosummary': ('has_desc', True, 'No Description Available'),
                    'no_summary': ('has_desc', True, 'No Description Available'),
                }
                if v_low in status_map:
                    canon_st, default_neg, st_label = status_map[v_low]
                    final_neg = default_neg ^ negated
                    parsed['status_flags'].append((canon_st, final_neg))
                    parsed['active_badges'].append({
                        'raw': tok,
                        'label': f"Not {st_label}" if (negated and not default_neg) else st_label,
                        'kind': 'status',
                    })
                    continue

            # 3. Sort override (`sort:`, `order:`)
            if k in ('sort', 'order'):
                s_low = v.lower().replace('-', '_')
                sort_map = {
                    'newest': ('pubdate_desc', 'Newest Published'),
                    'pubdate': ('pubdate_desc', 'Newest Published'),
                    'pubdate_desc': ('pubdate_desc', 'Newest Published'),
                    'oldest': ('pubdate_asc', 'Oldest Published'),
                    'pubdate_asc': ('pubdate_asc', 'Oldest Published'),
                    'added': ('added_desc', 'Recently Added'),
                    'recent': ('added_desc', 'Recently Added'),
                    'filedate': ('added_desc', 'Recently Added'),
                    'updated': ('updated_desc', 'Recently Updated'),
                    'title': ('title_asc', 'Title (A→Z)'),
                    'title_asc': ('title_asc', 'Title (A→Z)'),
                    'title_desc': ('title_desc', 'Title (Z→A)'),
                    'author': ('author_asc', 'Author (A→Z)'),
                    'author_asc': ('author_asc', 'Author (A→Z)'),
                    'author_desc': ('author_desc', 'Author (Z→A)'),
                }
                if s_low in sort_map:
                    explicit_sort = True
                    parsed['sort_override'] = sort_map[s_low][0]
                    parsed['active_badges'].append({'raw': tok, 'label': f"Sort: {sort_map[s_low][1]}", 'kind': 'sort'})
                    continue

            # 4. Field filters (`word:`, `title:`, `author:`, `pub:`, `isbn:`, `asin:`, `desc:`, `cat:`, `tag:`, `file:`, `format:`, `type:`)
            if k in field_alias_map:
                canon_field = field_alias_map[k]
                was_quoted_val = (
                    (v_raw.strip().startswith('"') and v_raw.strip().endswith('"'))
                    or (v_raw.strip().startswith("'") and v_raw.strip().endswith("'"))
                )
                if canon_field in ('title', 'description', 'publisher') and was_quoted_val:
                    parsed['field_filters'].append((f'{canon_field}_word', v, negated))
                else:
                    parsed['field_filters'].append((canon_field, v, negated))
                nice_field = {
                    'word': 'Whole Word',
                    'title': 'Title',
                    'author': 'Author',
                    'publisher': 'Publisher',
                    'isbn': 'ISBN',
                    'asin': 'ASIN',
                    'description': 'Synopsis',
                    'toc': 'Magazine TOC',
                    'series': 'Series',
                    'file': 'File',
                    'fletter': 'Filename 1st Char',
                    'path': 'Path',
                    'category': 'Category',
                    'tag': 'Tag',
                    'format': 'Format',
                    'type': 'Type',
                }.get(canon_field, canon_field.title())
                parsed['active_badges'].append({
                    'raw': tok,
                    'label': f"{'Not ' if negated else ''}{nice_field}: {v}",
                    'kind': 'field',
                })
                continue

        # Free-text term or quoted whole-word/phrase (positive or negated)
        clean_term = work
        is_whole_word = False
        if (clean_term.startswith('"') and clean_term.endswith('"')) or (clean_term.startswith("'") and clean_term.endswith("'")):
            clean_term = clean_term[1:-1].strip()
            is_whole_word = True
        elif clean_term.startswith(r'\b') and clean_term.endswith(r'\b') and len(clean_term) > 4:
            clean_term = clean_term[2:-2].strip()
            is_whole_word = True
        elif clean_term.startswith(r'\m') and clean_term.endswith(r'\M') and len(clean_term) > 4:
            clean_term = clean_term[2:-2].strip()
            is_whole_word = True
        if not clean_term:
            continue
        if negated:
            if is_whole_word:
                parsed['neg_whole_word_terms'].append(clean_term)
                parsed['active_badges'].append({'raw': tok, 'label': f'Exclude Word: "{clean_term}"', 'kind': 'exclude'})
            else:
                parsed['neg_free_terms'].append(clean_term)
                parsed['active_badges'].append({'raw': tok, 'label': f"Exclude: {clean_term}", 'kind': 'exclude'})
        else:
            if is_whole_word:
                parsed['whole_word_terms'].append(clean_term)
                parsed['active_badges'].append({'raw': tok, 'label': f'Whole Word: "{clean_term}"', 'kind': 'field'})
            else:
                parsed['free_terms'].append(clean_term)

    for b in parsed['active_badges']:
        if 'token' not in b and 'raw' in b:
            b['token'] = b['raw']
        if 'type' not in b and 'kind' in b:
            b['type'] = b['kind']

    return parsed


def get_keyword_autocomplete_suggestions(query_string: str) -> List[Dict[str, str]]:
    """
    Return contextual search keyword hints for the autocomplete dropdown when the user
    is typing a keyword prefix (e.g. `author:`, `is:`, `format:`, `cat:`, `tag:`, `year:`, `sort:`)
    or starts a token with `+` or `-`.
    """
    raw = (query_string or '')
    if not raw.strip():
        return []

    # If the user just typed a space, don't flood with keyword hints unless they typed a trailing operator
    if raw.endswith(' '):
        return []

    tokens = _TOKEN_RE.findall(raw.strip())
    if not tokens:
        return []

    last_tok = tokens[-1]
    prefix_before_last = raw[: raw.rfind(last_tok)]
    low_tok = last_tok.lower()
    neg_prefix = '-' if low_tok.startswith('-') else ''
    clean_low = low_tok[1:] if neg_prefix else low_tok

    hints: List[Dict[str, str]] = []

    # Case 0: `@yyyy@` shorthand year autocomplete when user types `@` or `@20...`
    if clean_low.startswith('@'):
        yr_part = clean_low.strip('@')
        cur_yr = datetime.date.today().year
        cand_years = [str(y) for y in range(cur_yr, cur_yr - 15, -1)]
        for y_str in cand_years:
            if not yr_part or y_str.startswith(yr_part):
                rep_tok = f"{neg_prefix}@{y_str}@"
                hints.append({
                    'kind': 'keyword',
                    'keyword': rep_tok,
                    'full_query': f"{prefix_before_last}{rep_tok} ",
                    'label': f"Books published in {y_str} — sorted Newest Book First",
                    'category': 'YEAR',
                    'submit_immediately': False,
                })
                if len(hints) >= 6:
                    break
        return hints

    # Case 0b: Bare `yyyy..` or `year:yyyy..` directional year-range autocomplete
    m_yr_dots = re.match(r'^(?:year:|published:)?(\d{4})\.\.(\d{0,4})$', clean_low)
    if m_yr_dots:
        y_start = int(m_yr_dots.group(1))
        y_tail = m_yr_dots.group(2)
        cur_yr = datetime.date.today().year
        kw_pref = 'year:' if clean_low.startswith('year:') else ('published:' if clean_low.startswith('published:') else '')
        cand_ends: List[int] = []
        if y_start + 10 <= cur_yr:
            cand_ends.append(y_start + 10)
        if y_start < cur_yr and cur_yr not in cand_ends:
            cand_ends.append(cur_yr)
        if y_start - 10 >= 1800:
            cand_ends.append(y_start - 10)
        if y_tail and len(y_tail) == 4 and int(y_tail) not in cand_ends:
            cand_ends.insert(0, int(y_tail))
        for y_end in cand_ends:
            if y_tail and not str(y_end).startswith(y_tail):
                continue
            rep_tok = f"{neg_prefix}{kw_pref}{y_start}..{y_end}"
            dir_desc = f"sorted ascending ({y_start} first)" if y_start <= y_end else f"sorted descending ({y_start} first)"
            hints.append({
                'kind': 'keyword',
                'keyword': rep_tok,
                'full_query': f"{prefix_before_last}{rep_tok} ",
                'label': f"Books published {min(y_start, y_end)}–{max(y_start, y_end)} — {dir_desc}",
                'category': 'YEAR RANGE',
                'submit_immediately': False,
            })
        if hints:
            return hints[:6]

    # Case 1: Dynamic Category completion (`cat:`, `category:`, `folder:`)
    if clean_low.startswith(('cat:', 'category:', 'folder:', 'dir:')):
        k_part, val_part = last_tok.split(':', 1)
        val_clean = val_part.strip('"\'').lower()
        try:
            from .opds import get_virtual_folders_summary
            f_counts = get_virtual_folders_summary(vx_unlocked=False)
        except Exception:
            f_counts = []
        if not f_counts:
            f_counts = [
                ('Computer Mags & FAQ', 0), ('Fiction', 0), ('Science Fiction', 0),
                ('Political', 0), ('Recipes', 0), ('Computer Hardware', 0),
                ('Role Playing Games', 0), ('Chess Library', 0), ('Religon related texts', 0),
                ('Chinese-China', 0), ('Japan', 0), ('Electronic Schematics', 0),
            ]
        for fld_name, cnt in f_counts:
            if not val_clean or val_clean in fld_name.lower():
                formatted_val = f'"{fld_name}"' if ' ' in fld_name else fld_name
                rep_tok = f"{neg_prefix}cat:{formatted_val}"
                hints.append({
                    'kind': 'keyword',
                    'keyword': rep_tok,
                    'full_query': f"{prefix_before_last}{rep_tok} ",
                    'label': f"Category: {fld_name}" + (f" ({cnt:,} enriched)" if cnt else ""),
                    'category': 'CATEGORY',
                    'submit_immediately': False,
                })
                if len(hints) >= 6:
                    break
        return hints

    # Case 2: Dynamic Tag completion (`tag:`, `subject:`)
    if clean_low.startswith(('tag:', 'tags:', 'subject:')):
        k_part, val_part = last_tok.split(':', 1)
        val_clean = val_part.strip('"\'').lower()
        try:
            from .opds import get_enriched_tags_and_folders_index
            t_counts = get_enriched_tags_and_folders_index().get('tag_counts') or []
        except Exception:
            t_counts = []
        for tag_name, cnt in t_counts:
            if not val_clean or val_clean in tag_name.lower():
                formatted_val = f'"{tag_name}"' if ' ' in tag_name else tag_name
                rep_tok = f"{neg_prefix}tag:{formatted_val}"
                hints.append({
                    'kind': 'keyword',
                    'keyword': rep_tok,
                    'full_query': f"{prefix_before_last}{rep_tok} ",
                    'label': f"Tag: {tag_name} ({cnt:,} books)",
                    'category': 'TAG',
                    'submit_immediately': False,
                })
                if len(hints) >= 6:
                    break
        return hints

    # Case 3: Specific value completions for `is:`, `has:`, `missing:`, `format:`, `type:`, `sort:`
    value_Menus = {
        'is:': [
            ('is:enriched', 'Only books enriched by epubmeta'),
            ('is:unenriched', 'Only books needing enrichment'),
            ('is:review', 'Books in the Needs Review queue'),
            ('is:reading', 'Books currently in progress (1–99% read)'),
            ('is:unread', 'Bookmarked books < 100% read'),
            ('is:read', 'Bookmarked books 100% finished'),
            ('is:bookmarked', 'All Moon+ or Kindle bookmarked books'),
            ('is:interesting', 'Books marked ⭐ Interesting'),
            ('is:badmeta', 'Books flagged as 🚩 Bad Metadata'),
            ('is:nodesc', 'Items with no description / summary available'),
            ('is:amazon', 'Books in your Amazon Kindle / Audible library'),
            ('is:kindle', 'Amazon Kindle purchased books'),
            ('is:audible', 'Amazon Audible audiobooks'),
        ],
        'has:': [
            ('has:cover', 'Books that have cover artwork'),
            ('has:isbn', 'Books that have an ISBN'),
            ('has:desc', 'Books that have a synopsis / description'),
            ('has:notes', 'Books with Moon+ Reader highlights/notes (.an)'),
            ('has:author', 'Books with a known author'),
        ],
        'missing:': [
            ('missing:desc', 'Items with no description / summary available'),
            ('missing:description', 'Items with no description / summary available'),
            ('missing:cover', 'Books missing cover artwork'),
            ('missing:isbn', 'Books missing an ISBN'),
            ('missing:author', 'Books with Unknown Author'),
            ('missing:year', 'Books missing publication year'),
        ],
        'format:': [
            ('format:epub', 'EPUB eBooks only'),
            ('format:pdf', 'PDF documents only'),
            ('format:mobi', 'MOBI eBooks only'),
            ('format:azw3', 'AZW3 Kindle eBooks only'),
            ('format:mp3', 'MP3 Audiobooks only'),
            ('format:m4b', 'M4B Audiobooks only'),
        ],
        'fmt:': [
            ('format:epub', 'EPUB eBooks only'),
            ('format:pdf', 'PDF documents only'),
            ('format:mobi', 'MOBI eBooks only'),
            ('format:azw3', 'AZW3 Kindle eBooks only'),
        ],
        'type:': [
            ('type:book', 'Physical Books'),
            ('type:magazine', 'Magazines & Periodicals'),
            ('type:kindle', 'Amazon Kindle Titles'),
            ('type:audible', 'Amazon Audible Titles'),
            ('type:audiobook', 'Local Audiobooks'),
        ],
        'sort:': [
            ('sort:newest', 'Sort by newest publication date first'),
            ('sort:oldest', 'Sort by oldest publication date first'),
            ('sort:added', 'Sort by most recently added to catalog'),
            ('sort:title', 'Sort alphabetically by title (A→Z)'),
            ('sort:author', 'Sort alphabetically by author (A→Z)'),
        ],
    }
    for prefix_key, options in value_Menus.items():
        if clean_low.startswith(prefix_key):
            for opt_kw, opt_desc in options:
                if clean_low in opt_kw.lower():
                    rep_tok = f"{neg_prefix}{opt_kw}"
                    hints.append({
                        'kind': 'keyword',
                        'keyword': rep_tok,
                        'full_query': f"{prefix_before_last}{rep_tok} ",
                        'label': opt_desc,
                        'category': prefix_key.rstrip(':').upper(),
                        'submit_immediately': False,
                    })
            return hints[:6]

    # Case 4: User is typing the start of a keyword operator (e.g. `auth`, `tit`, `pub`, `year`, `is`, `miss`, `+enr`)
    if ':' not in clean_low and len(clean_low) >= 2:
        for spec in SEARCH_KEYWORDS_SPEC:
            cand_keys = [spec['keyword']] + list(spec.get('aliases') or [])
            matched_k = next((ck for ck in cand_keys if ck.lower().startswith(clean_low) or ck.lower().lstrip('+!-').startswith(clean_low)), None)
            if matched_k:
                insert_val = spec['insert']
                if neg_prefix and not insert_val.startswith(('-', '+', '!')):
                    insert_val = f"-{insert_val}"
                trailing = '' if spec.get('is_prefix') else ' '
                hints.append({
                    'kind': 'keyword',
                    'keyword': f"{insert_val} (e.g. {spec['example']})",
                    'full_query': f"{prefix_before_last}{insert_val}{trailing}",
                    'label': f"{spec['label']} — {spec['desc']}",
                    'category': 'KEYWORD',
                    'submit_immediately': False,
                })
                if len(hints) >= 5:
                    break

    return hints


def perform_search(query_string, filters=None):
    """
    Executes a high-performance search with keyword operator filtering on CatalogItem (1.15M+ rows)
    without expensive unindexed cross-table tsvector/trigram joins.
    """
    vx_unlocked = bool((filters or {}).get('vx_unlocked', False))
    explicit_folders = list((filters or {}).get('folders') or [])
    has_non_vx_folder_filter = bool(
        explicit_folders
        and all(str(f).strip().lower() != 'archive-x' for f in explicit_folders if str(f or '').strip())
    )
    queryset = exclude_vx_restricted_queryset(
        CatalogItem.objects.prefetch_related('files'),
        vx_unlocked=(vx_unlocked or has_non_vx_folder_filter),
    )

    # Apply explicit form/API type, format, folder & series filters
    item_types = list((filters or {}).get('item_type') or [])
    file_formats = list((filters or {}).get('file_format') or [])
    explicit_series = list((filters or {}).get('series') or [])
    neg_file_formats: List[str] = []

    if explicit_folders:
        f_q = build_top_folder_q_filter(explicit_folders, vx_unlocked=vx_unlocked)
        if f_q:
            queryset = queryset.filter(f_q)
    if explicit_series:
        s_q = build_periodical_series_q_filter(explicit_series)
        if s_q:
            queryset = queryset.filter(s_q)

    parsed = parse_search_query(query_string or '')

    # 1. Process field-specific filters extracted from search keywords
    for canon_field, val, negated in parsed['field_filters']:
        if canon_field == 'type':
            t_map = {
                'book': 'BOOK',
                'books': 'BOOK',
                'mag': 'MAGAZINE',
                'mags': 'MAGAZINE',
                'magazine': 'MAGAZINE',
                'magazines': 'MAGAZINE',
                'kindle': 'KINDLE',
                'audible': 'AUDIBLE',
                'audiobook': 'AUDIOBOOK',
                'audiobooks': 'AUDIOBOOK',
            }
            mapped_t = t_map.get(val.lower(), val.upper())
            if negated:
                queryset = queryset.exclude(item_type=mapped_t)
            else:
                item_types.append(mapped_t)
        elif canon_field == 'format':
            fmt_val = val.upper().lstrip('.')
            if negated:
                neg_file_formats.append(fmt_val)
            else:
                file_formats.append(fmt_val)
        elif canon_field == 'word':
            q_cond = _build_whole_word_q('title', val) | _build_whole_word_q('authors', val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'title':
            q_cond = Q(title__icontains=val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'title_word':
            q_cond = _build_whole_word_q('title', val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'author':
            from .models import build_author_q_filter
            q_cond = build_author_q_filter(val) | build_periodical_toc_q_filter(val, field_scope='author')
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'toc':
            q_cond = build_periodical_toc_q_filter(val, field_scope='all')
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'publisher':
            q_cond = Q(publisher__icontains=val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'publisher_word':
            q_cond = _build_whole_word_q('publisher', val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'isbn':
            clean_i = re.sub(r'[^0-9Xx]', '', val)
            q_cond = Q(isbn__icontains=clean_i or val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'asin':
            q_cond = Q(asin__icontains=val.strip())
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field in ('description', 'series'):
            q_cond = Q(description__icontains=val) | Q(title__icontains=val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'description_word':
            q_cond = _build_whole_word_q('description', val) | _build_whole_word_q('title', val)
            queryset = queryset.exclude(q_cond) if negated else queryset.filter(q_cond)
        elif canon_field == 'fletter':
            v_up = val.strip().upper()
            if v_up in ('0-9', '0..9', 'DIGIT', 'DIGITS', 'NUM', 'NUMBER'):
                fl_cond = Q(id__in=RawSQL(
                    "SELECT catalog_item_id FROM catalog_filelocation WHERE upper(left(btrim((file_name)::text), 1)) BETWEEN '0' AND '9'",
                    [],
                ))
            elif v_up in ('SYM', 'SYMBOL', 'SYMBOLS', 'OTHER', 'PUNCT'):
                fl_cond = Q(id__in=RawSQL(
                    "SELECT catalog_item_id FROM catalog_filelocation WHERE btrim((file_name)::text) <> '' "
                    "AND upper(left(btrim((file_name)::text), 1)) NOT BETWEEN 'A' AND 'Z' "
                    "AND upper(left(btrim((file_name)::text), 1)) NOT BETWEEN '0' AND '9'",
                    [],
                ))
            elif len(v_up) >= 1:
                ch1 = v_up[0]
                fl_cond = Q(id__in=RawSQL(
                    "SELECT catalog_item_id FROM catalog_filelocation WHERE upper(left(btrim((file_name)::text), 1)) = %s",
                    [ch1],
                ))
            else:
                continue
            queryset = queryset.exclude(fl_cond) if negated else queryset.filter(fl_cond)
        elif canon_field in ('file', 'path'):
            loc_ids = list(
                FileLocation.objects.filter(file_name__icontains=val)
                .order_by()
                .values_list('catalog_item_id', flat=True)[:600]
            )
            queryset = queryset.exclude(id__in=loc_ids) if negated else queryset.filter(id__in=loc_ids)
        elif canon_field == 'tag':
            try:
                from .opds import get_enriched_tags_and_folders_index
                tags_idx = get_enriched_tags_and_folders_index(need_paths=True)
                tag_to_titles = tags_idx.get('tag_to_titles') or {}
                matched_titles: set = set()
                val_low = val.lower()
                for t_name, t_list in tag_to_titles.items():
                    if t_name.lower() == val_low or val_low in t_name.lower():
                        matched_titles.update(t_list)
                if matched_titles:
                    t_Cond = Q(title__in=list(matched_titles)[:3500])
                    queryset = queryset.exclude(t_Cond) if negated else queryset.filter(t_Cond)
                else:
                    tag_to_paths = tags_idx.get('tag_to_paths') or {}
                    matched_paths: List[str] = []
                    for t_name, p_list in tag_to_paths.items():
                        if t_name.lower() == val_low or val_low in t_name.lower():
                            matched_paths.extend(p_list)
                    if matched_paths:
                        p_cond = Q(files__file_path__in=matched_paths[:2000])
                        queryset = (queryset.exclude(p_cond) if negated else queryset.filter(p_cond)).distinct()
                    elif not negated:
                        queryset = queryset.none()
            except Exception:
                pass
        elif canon_field == 'category':
            f_q = build_top_folder_q_filter([val], vx_unlocked=vx_unlocked)
            if f_q:
                queryset = queryset.exclude(f_q) if negated else queryset.filter(f_q)
            elif not negated:
                queryset = queryset.none()

    if item_types:
        queryset = queryset.filter(item_type__in=item_types)
    if file_formats:
        fmt_vals = list(dict.fromkeys(
            v_variant
            for f in file_formats if str(f).strip()
            for v_variant in (str(f).strip().upper(), str(f).strip().lower(), str(f).strip())
        ))
        if fmt_vals:
            ph_f = ', '.join(['%s'] * len(fmt_vals))
            queryset = queryset.filter(
                id__in=RawSQL(
                    f"SELECT catalog_item_id FROM catalog_filelocation WHERE file_format IN ({ph_f})",
                    fmt_vals,
                )
            )
    if neg_file_formats:
        nfmt_vals = list(dict.fromkeys(
            v_variant
            for f in neg_file_formats if str(f).strip()
            for v_variant in (str(f).strip().upper(), str(f).strip().lower(), str(f).strip())
        ))
        if nfmt_vals:
            ph_nf = ', '.join(['%s'] * len(nfmt_vals))
            queryset = queryset.exclude(
                id__in=RawSQL(
                    f"SELECT catalog_item_id FROM catalog_filelocation WHERE file_format IN ({ph_nf})",
                    nfmt_vals,
                )
            )

    # 2. Apply publication year / date range filters (`year:`, `after:`, `before:`, `@yyyy@`, `yyyy..zzzz`)
    for op_code, y1, y2, negated in parsed['year_filters']:
        try:
            if op_code == 'impossible':
                if not negated:
                    queryset = queryset.none()
                continue
            if op_code == 'exact':
                if y1 < datetime.MINYEAR or y1 > datetime.MAXYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                d_start = datetime.date(y1, 1, 1)
                d_end = datetime.date(y1, 12, 31)
                y_cond = Q(pub_date__gte=d_start, pub_date__lte=d_end)
            elif op_code == 'range' and y2 is not None:
                lo, hi = (y1, y2) if y1 <= y2 else (y2, y1)
                if hi < datetime.MINYEAR or lo > datetime.MAXYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                d_start = datetime.date(max(datetime.MINYEAR, lo), 1, 1)
                d_end = datetime.date(min(datetime.MAXYEAR, hi), 12, 31)
                y_cond = Q(pub_date__gte=d_start, pub_date__lte=d_end)
            elif op_code == 'gte':
                if y1 > datetime.MAXYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                y_cond = Q(pub_date__gte=datetime.date(max(datetime.MINYEAR, y1), 1, 1))
            elif op_code == 'gt':
                if y1 >= datetime.MAXYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                if y1 < datetime.MINYEAR:
                    y_cond = Q(pub_date__gte=datetime.date(datetime.MINYEAR, 1, 1))
                else:
                    y_cond = Q(pub_date__gt=datetime.date(y1, 12, 31))
            elif op_code == 'lte':
                if y1 < datetime.MINYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                y_cond = Q(pub_date__lte=datetime.date(min(datetime.MAXYEAR, y1), 12, 31))
            elif op_code == 'lt':
                if y1 <= datetime.MINYEAR:
                    if not negated:
                        queryset = queryset.none()
                    continue
                if y1 > datetime.MAXYEAR:
                    y_cond = Q(pub_date__lte=datetime.date(datetime.MAXYEAR, 12, 31))
                else:
                    y_cond = Q(pub_date__lt=datetime.date(y1, 1, 1))
            else:
                continue
            queryset = queryset.exclude(y_cond) if negated else queryset.filter(y_cond)
        except (ValueError, OverflowError, TypeError):
            if not negated:
                queryset = queryset.none()

    # 3. Apply status & completeness flags (`is:...`, `has:...`, `missing:...`)
    fast_exclude_ids_set = None
    for flag, negated in parsed['status_flags']:
        if flag == 'has_cover':
            cov_cond = (Q(cover_thumbnail__isnull=False) & ~Q(cover_thumbnail='')) | (Q(cover_image_url__isnull=False) & ~Q(cover_image_url=''))
            queryset = queryset.exclude(cov_cond) if negated else queryset.filter(cov_cond)
        elif flag == 'has_isbn':
            isbn_cond = Q(isbn__isnull=False) & ~Q(isbn='')
            queryset = queryset.exclude(isbn_cond) if negated else queryset.filter(isbn_cond)
        elif flag == 'has_asin':
            asin_cond = Q(asin__isnull=False) & ~Q(asin='')
            queryset = queryset.exclude(asin_cond) if negated else queryset.filter(asin_cond)
        elif flag == 'has_year':
            yr_cond = Q(pub_date__isnull=False)
            queryset = queryset.exclude(yr_cond) if negated else queryset.filter(yr_cond)
        elif flag == 'has_desc':
            # Heap-only NULL / empty-string check avoids de-TOASTing multi-KB description blobs across 1.15M+ rows
            desc_cond = Q(description__isnull=False) & ~Q(description='')
            queryset = queryset.exclude(desc_cond) if negated else queryset.filter(desc_cond)
        elif flag == 'has_toc':
            try:
                from .opds import _ensure_periodical_toc_table
                _ensure_periodical_toc_table()
            except Exception:
                pass
            toc_cond = Q(id__in=RawSQL("SELECT DISTINCT catalog_item_id FROM catalog_periodical_toc", []))
            queryset = queryset.exclude(toc_cond) if negated else queryset.filter(toc_cond)
        elif flag == 'has_author':
            unk_cond = (
                Q(authors__isnull=True)
                | Q(authors='')
                | Q(authors__in=['Unknown Author', 'unknown author', 'UNKNOWN AUTHOR', 'Unknown', 'unknown', 'UNKNOWN'])
            )
            queryset = queryset.filter(unk_cond) if negated else queryset.exclude(unk_cond)
        elif flag == 'has_drm':
            drm_ids = list(
                FileLocation.objects.filter(has_drm=True)
                .order_by()
                .values_list('catalog_item_id', flat=True)[:3500]
            )
            queryset = queryset.exclude(id__in=drm_ids) if negated else queryset.filter(id__in=drm_ids)
        elif flag in ('enriched', 'needs_review'):
            try:
                from .opds import get_enriched_item_ids_index
                enr_idx = get_enriched_item_ids_index()
                if flag == 'enriched':
                    target_ids = enr_idx.get('enriched_ids') or []
                    if negated:
                        fast_exclude_ids_set = enr_idx.get('excluded_from_needs_enriching_ids_set') or set(enr_idx.get('excluded_from_needs_enriching_ids') or target_ids)
                    else:
                        queryset = queryset.filter(id__in=target_ids)
                else:
                    target_ids = enr_idx.get('needs_review_ids') or []
                    queryset = queryset.exclude(id__in=target_ids) if negated else queryset.filter(id__in=target_ids)
            except Exception:
                pass
        elif flag == 'interesting':
            try:
                from .opds import get_interesting_item_ids
                int_ids = get_interesting_item_ids()
                queryset = queryset.exclude(id__in=int_ids) if negated else queryset.filter(id__in=int_ids)
            except Exception:
                pass
        elif flag == 'bad_metadata':
            try:
                from .opds import get_bad_metadata_item_ids
                bad_ids = get_bad_metadata_item_ids()
                queryset = queryset.exclude(id__in=bad_ids) if negated else queryset.filter(id__in=bad_ids)
            except Exception:
                pass
        elif flag == 'tomags':
            try:
                from .opds import get_tomags_item_ids
                tm_ids = get_tomags_item_ids(sync_disk=True)
                queryset = queryset.exclude(id__in=tm_ids) if negated else queryset.filter(id__in=tm_ids)
            except Exception:
                pass
        elif flag in ('bookmarked', 'reading', 'read', 'unread', 'annotations'):
            try:
                from .opds import get_dynamic_amazon_shelf, get_dynamic_bookmarked_shelf
                bm_data = get_dynamic_bookmarked_shelf()
                if flag == 'annotations':
                    bm_ids = [it.id for it, meta in bm_data.get('items_with_meta', []) if meta.get('has_an')]
                elif flag == 'bookmarked':
                    amz_bm = get_dynamic_amazon_shelf().get('kindle_bookmarked_ids', [])
                    bm_ids = list(dict.fromkeys(list(bm_data.get('item_ids', [])) + list(amz_bm)))
                else:
                    moon_meta = bm_data.get('moon_meta_by_id', {})
                    amz_data = get_dynamic_amazon_shelf()
                    amz_by_id = amz_data.get('by_item_id', {})
                    cand_ids = list(dict.fromkeys(
                        [str(x) for x in bm_data.get('item_ids', [])]
                        + [str(x) for x in amz_data.get('kindle_bookmarked_ids', [])]
                    ))
                    bm_ids = []
                    for cid in cand_ids:
                        m_pct = float((moon_meta.get(cid) or {}).get('pct_val', 0.0) or 0.0)
                        a_pct = float((amz_by_id.get(cid) or {}).get('percentage_read', 0) or 0.0)
                        pct = max(m_pct, a_pct)
                        if flag == 'read' and pct >= 99.0:
                            bm_ids.append(cid)
                        elif flag == 'unread' and pct < 99.0:
                            bm_ids.append(cid)
                        elif flag == 'reading' and 0.0 < pct < 99.0:
                            bm_ids.append(cid)
                queryset = queryset.exclude(id__in=bm_ids) if negated else queryset.filter(id__in=bm_ids)
            except Exception:
                pass
        elif flag in ('amazon', 'kindle', 'kindle_plus', 'audible'):
            try:
                from .opds import get_dynamic_amazon_shelf
                amz_data = get_dynamic_amazon_shelf()
                key_map = {
                    'amazon': 'all_ids',
                    'kindle': 'kindle_purchased_ids',
                    'kindle_plus': 'kindle_plus_ids',
                    'audible': 'audible_ids',
                }
                amz_ids = amz_data.get(key_map[flag], [])
                queryset = queryset.exclude(id__in=amz_ids) if negated else queryset.filter(id__in=amz_ids)
            except Exception:
                pass

    def _ret(qs_out):
        if fast_exclude_ids_set is not None:
            qs_out._fast_exclude_ids_set = fast_exclude_ids_set
        return qs_out

    # 4. Apply negated free-text and whole-word exclusions (`-term`, `-"word"`)
    for neg_term in parsed['neg_free_terms']:
        queryset = queryset.exclude(
            Q(title__icontains=neg_term) | Q(authors__icontains=neg_term)
        )
    for neg_word in parsed.get('neg_whole_word_terms', []):
        queryset = queryset.exclude(
            _build_whole_word_q('title', neg_word) | _build_whole_word_q('authors', neg_word)
        )

    # 5. Apply positive whole-word terms (`"word"`, `\bword\b`) and free-text terms
    for ww_term in parsed.get('whole_word_terms', []):
        queryset = queryset.filter(
            _build_whole_word_q('title', ww_term) | _build_whole_word_q('authors', ww_term)
        )

    free_q = ' '.join(parsed['free_terms'] + parsed.get('whole_word_terms', [])).strip()
    if parsed['free_terms']:
        raw_free_only = ' '.join(parsed['free_terms']).strip()
        clean_q = raw_free_only.replace('-', '').replace(' ', '')
        if (clean_q.isdigit() and len(clean_q) in (10, 13)) or (
            len(clean_q) == 10 and clean_q.upper().startswith('B0')
        ):
            c_cands = list({clean_q, clean_q.upper(), clean_q.lower()})
            exact_qs = queryset.filter(Q(isbn__in=c_cands) | Q(asin__in=c_cands))
            if exact_qs.exists():
                return _ret(exact_qs)

        if raw_free_only.lower().endswith(('.epub', '.pdf', '.mobi', '.azw3', '.mp3', '.m4b')):
            loc_item_ids = list(
                FileLocation.objects.filter(file_name__icontains=raw_free_only)
                .order_by()
                .values_list('catalog_item_id', flat=True)[:250]
            )
            return _ret(queryset.filter(id__in=loc_item_ids).order_by('title'))

        for term in parsed['free_terms']:
            q_term = Q(title__icontains=term) | Q(authors__icontains=term) | build_periodical_toc_q_filter(term, field_scope='all')
            if any(ch.isdigit() for ch in term):
                q_term |= Q(isbn__icontains=term) | Q(asin__icontains=term)
            queryset = queryset.filter(q_term)

    # 6. Apply sort override from `sort:` keyword or relevance ranking
    sort_by = parsed['sort_override']
    if sort_by == 'pubdate_desc':
        return _ret(queryset.order_by(F('pub_date').desc(nulls_last=True), F('created_at').desc(nulls_last=True), 'title'))
    if sort_by == 'pubdate_asc':
        return _ret(queryset.order_by(F('pub_date').asc(nulls_last=True), F('created_at').asc(nulls_last=True), 'title'))
    if sort_by == 'added_desc':
        return _ret(queryset.order_by(F('created_at').desc(nulls_last=True), 'title'))
    if sort_by == 'updated_desc':
        return _ret(queryset.order_by('-updated_at', 'title'))
    if sort_by == 'title_asc':
        return _ret(queryset.order_by('title'))
    if sort_by == 'title_desc':
        return _ret(queryset.order_by('-title'))
    if sort_by == 'author_asc':
        return _ret(queryset.order_by('authors', 'title'))
    if sort_by == 'author_desc':
        return _ret(queryset.order_by('-authors', 'title'))

    if not free_q:
        return _ret(queryset)

    relevance_rank = Case(
        When(title__iexact=free_q, then=Value(0)),
        When(title__istartswith=f"{free_q} ", then=Value(1)),
        When(title__istartswith=f"{free_q}:", then=Value(1)),
        When(title__istartswith=f"{free_q} -", then=Value(1)),
        When(title__istartswith=free_q, then=Value(2)),
        When(authors__iexact=free_q, then=Value(3)),
        When(authors__istartswith=free_q, then=Value(4)),
        When(title__icontains=f" {free_q} ", then=Value(5)),
        When(title__icontains=f" {free_q}", then=Value(6)),
        When(title__icontains=free_q, then=Value(7)),
        default=Value(8),
        output_field=IntegerField(),
    )

    return _ret(queryset.annotate(_search_rank=relevance_rank).order_by('_search_rank', 'title'))
