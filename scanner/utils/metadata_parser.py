import re
import os
import hashlib
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime
from urllib.parse import unquote
import warnings
import logging

# Suppress spammy pypdf warnings and logs to keep the log file clean and fast
warnings.filterwarnings("ignore", category=UserWarning, module="pypdf")
warnings.filterwarnings("ignore", message=".*wrong pointing object.*")
logging.getLogger("pypdf").setLevel(logging.ERROR)

# Namespaces for EPUB metadata
NAMESPACES = {
    'container': 'urn:oasis:names:tc:opendocument:xmlns:container',
    'opf': 'http://www.idpf.org/2007/opf',
    'dc': 'http://purl.org/dc/elements/1.1/'
}


def _apply_epubmeta_fallbacks(filepath, meta):
    """Enrich missing ISBN/ASIN, title, or Unknown Author using epubmeta's filename parser and ISBN validator."""
    try:
        import re
        from epubmeta.filename_parser import parse_filename, clean_book_title
        from epubmeta.authors import extract_inline_author_and_clean_title
        from epubmeta.isbn.validator import normalize_isbn

        raw_isbn = meta.get('isbn')
        if raw_isbn:
            m_asin = re.search(r"^(?:urn:asin:|asin:|amazon:)?(B[0-9A-Z]{9})$", str(raw_isbn).strip(), re.IGNORECASE)
            if m_asin:
                meta['asin'] = m_asin.group(1).upper()
                meta['isbn'] = ""
            else:
                i13, i10 = normalize_isbn(raw_isbn)
                if i13 or i10:
                    meta['isbn'] = i13 or i10

        clues = parse_filename(os.path.basename(filepath))
        if not meta.get('isbn') and clues.get('isbn'):
            meta['isbn'] = clues['isbn']
        if (not meta.get('authors') or meta.get('authors') in ('Unknown', 'Unknown Author')) and clues.get('authors'):
            meta['authors'] = ", ".join(clues['authors'])
        stem = os.path.splitext(os.path.basename(filepath))[0]
        if (not meta.get('title') or meta.get('title') == stem) and clues.get('title'):
            meta['title'] = clues['title']
        elif meta.get('title'):
            in_t, in_a = extract_inline_author_and_clean_title(
                meta['title'],
                raw_authors=None if meta.get('authors') in (None, '', 'Unknown', 'Unknown Author') else meta.get('authors'),
                file_name=os.path.basename(filepath),
            )
            if in_t and in_a:
                cleaned_emb_t = in_t
                if not meta.get('authors') or meta.get('authors') in ('Unknown', 'Unknown Author'):
                    meta['authors'] = ", ".join(in_a)
            else:
                cleaned_emb_t = clean_book_title(meta['title']) or meta['title']
            clue_t = clues.get('title') or ''
            if clue_t:
                emb_nums = re.findall(r'\b(?:level|book|vol(?:ume)?|part|grade)\s*(\d+)\b', cleaned_emb_t, re.I)
                fn_nums = re.findall(r'\b(?:level|book|vol(?:ume)?|part|grade)\s*(\d+)\b', clue_t, re.I)
                if emb_nums and fn_nums and emb_nums != fn_nums:
                    cleaned_emb_t = clue_t
            meta['title'] = cleaned_emb_t
    except Exception:
        pass
    return meta


def get_file_hash(filepath):
    """Generate SHA-256 hash of a file for change tracking."""
    hasher = hashlib.sha256()
    try:
        with open(filepath, 'rb') as f:
            for chunk in iter(lambda: f.read(65536), b''):
                hasher.update(chunk)
        return hasher.hexdigest()
    except Exception:
        return ""


def get_file_hash_for_dir(filepath):
    """Generate a stable SHA-256 hash for a directory based only on its path string."""
    hasher = hashlib.sha256()
    try:
        hasher.update(os.path.abspath(filepath).encode('utf-8'))
        return hasher.hexdigest()
    except Exception:
        return ""


def _extract_epub_cover_from_zip(epub, opf_root, opf_dir, namelist_set):
    """Extract cover image bytes from an already-open EPUB ZipFile and parsed OPF root."""
    try:
        cover_id = None
        metadata = opf_root.find('.//opf:metadata', NAMESPACES)
        if metadata is not None:
            for meta in metadata.findall('.//opf:meta', NAMESPACES):
                if meta.attrib.get('name') == 'cover':
                    cover_id = meta.attrib.get('content')
                    break

        manifest = opf_root.find('.//opf:manifest', NAMESPACES)
        cover_href = None
        if manifest is not None:
            if cover_id:
                for item in manifest.findall('.//opf:item', NAMESPACES):
                    if item.attrib.get('id') == cover_id:
                        cover_href = item.attrib.get('href')
                        break
            if not cover_href:
                for item in manifest.findall('.//opf:item', NAMESPACES):
                    properties = item.attrib.get('properties', '')
                    item_id = item.attrib.get('id', '')
                    if 'cover-image' in properties or item_id in ('cover', 'cover-image'):
                        cover_href = item.attrib.get('href')
                        break
            if not cover_href:
                for item in manifest.findall('.//opf:item', NAMESPACES):
                    media_type = item.attrib.get('media-type', '')
                    href = item.attrib.get('href', '').lower()
                    if 'image' in media_type and 'cover' in href:
                        cover_href = item.attrib.get('href')
                        break

        if cover_href:
            rel_path = unquote(cover_href)
            if opf_dir:
                full_img_path = os.path.normpath(os.path.join(opf_dir, rel_path)).replace('\\', '/')
            else:
                full_img_path = rel_path

            for path_cand in (full_img_path, full_img_path.lstrip('/'), rel_path):
                if path_cand in namelist_set:
                    return epub.read(path_cand)
    except Exception:
        pass
    return None


def parse_epub(filepath, include_cover=False):
    """Extract metadata (and optionally cover bytes in the same zip open) from an EPUB file."""
    has_drm = False
    is_invalid = False
    cover_bytes = None

    try:
        if not zipfile.is_zipfile(filepath):
            res = {'is_invalid': True, 'has_drm': False}
            return (res, None) if include_cover else res

        with zipfile.ZipFile(filepath, 'r') as epub:
            namelist = epub.namelist()
            namelist_set = set(namelist)
            drm_indicators = {
                'META-INF/rights.xml',
                'META-INF/encryption.xml',
                'META-INF/license.lcpl'
            }
            if any(indicator in namelist_set for indicator in drm_indicators):
                has_drm = True

            try:
                container_data = epub.read('META-INF/container.xml')
                root = ET.fromstring(container_data)
                rootfile = root.find('.//container:rootfile', NAMESPACES)
                if rootfile is None:
                    res = {'is_invalid': True, 'has_drm': has_drm}
                    return (res, None) if include_cover else res

                opf_path = rootfile.attrib.get('full-path')
                if not opf_path:
                    res = {'is_invalid': True, 'has_drm': has_drm}
                    return (res, None) if include_cover else res

                opf_dir = os.path.dirname(opf_path)
                opf_data = epub.read(opf_path)
                opf_root = ET.fromstring(opf_data)

                metadata = opf_root.find('.//opf:metadata', NAMESPACES)
                if metadata is None:
                    res = {'is_invalid': True, 'has_drm': has_drm}
                    return (res, None) if include_cover else res

                def get_meta_field(name):
                    elements = metadata.findall(f'.//dc:{name}', NAMESPACES)
                    return ", ".join([el.text.strip() for el in elements if el.text and el.text.strip()]) if elements else ""

                title = get_meta_field('title').strip()
                authors = get_meta_field('creator').strip()
                publisher = get_meta_field('publisher').strip()
                description = get_meta_field('description').strip()
                pub_date = get_meta_field('date').strip()
                isbn = ""
                asin = ""
                import re

                identifiers = metadata.findall('.//dc:identifier', NAMESPACES)
                for idx in identifiers:
                    scheme = idx.attrib.get('{http://www.idpf.org/2007/opf}scheme', '').lower()
                    txt = (idx.text or '').strip()
                    if not txt:
                        continue
                    m_asin = re.search(r'(?:urn:asin:|asin:|amazon:)?\b(B[0-9A-Z]{9})\b', txt, re.IGNORECASE)
                    if m_asin and not asin:
                        asin = m_asin.group(1).upper()
                    elif scheme in ('amazon', 'asin', 'mobi-asin') and re.match(r'^[A-Z0-9]{10}$', txt, re.IGNORECASE):
                        asin = txt.upper()
                    elif ('isbn' in scheme or (txt.replace('-', '').isdigit() and len(txt.replace('-', '')) in (10, 13))) and not isbn:
                        isbn = txt

                if not asin:
                    for el in metadata.iter():
                        scheme = (
                            el.attrib.get('{http://www.idpf.org/2007/opf}scheme')
                            or el.attrib.get('scheme')
                            or el.attrib.get('name')
                            or el.attrib.get('property')
                            or ''
                        ).lower()
                        if scheme in ('amazon', 'asin', 'mobi-asin') or 'asin' in scheme:
                            val = (el.text or el.attrib.get('content') or '').strip().upper()
                            if re.match(r'^[A-Z0-9]{10}$', val):
                                asin = val
                                break
                    if not asin and opf_data:
                        raw_opf_str = opf_data.decode('utf-8', errors='ignore') if isinstance(opf_data, bytes) else str(opf_data)
                        m_meta_asin = re.search(
                            r'(?:name=["\'](?:MOBI-ASIN|asin)["\'][^>]*content=["\']([A-Z0-9]{10})["\']|content=["\']([A-Z0-9]{10})["\'][^>]*name=["\'](?:MOBI-ASIN|asin)["\'])',
                            raw_opf_str,
                            re.IGNORECASE,
                        )
                        if m_meta_asin:
                            asin = (m_meta_asin.group(1) or m_meta_asin.group(2)).upper()

                if include_cover:
                    cover_bytes = _extract_epub_cover_from_zip(epub, opf_root, opf_dir, namelist_set)

                res = _apply_epubmeta_fallbacks(filepath, {
                    'title': title or os.path.splitext(os.path.basename(filepath))[0],
                    'authors': authors or 'Unknown Author',
                    'publisher': publisher,
                    'description': description,
                    'pub_date': pub_date[:10] if pub_date else None,
                    'isbn': isbn,
                    'asin': asin or None,
                    'has_drm': has_drm,
                    'is_invalid': False
                })
                return (res, cover_bytes) if include_cover else res
            except Exception:
                res = {
                    'title': os.path.splitext(os.path.basename(filepath))[0],
                    'authors': 'Unknown Author',
                    'has_drm': has_drm,
                    'is_invalid': True
                }
                return (res, None) if include_cover else res
    except Exception as e:
        print(f"Error parsing EPUB {filepath}: {e}")
        res = {'is_invalid': True, 'has_drm': False}
        return (res, None) if include_cover else res


def parse_pdf(filepath, include_cover=False):
    """Extract metadata (and optionally cover bytes in the same PDF open) from a PDF file."""
    has_drm = False
    is_invalid = False
    cover_bytes = None

    # Fast, hang-proof path via PyMuPDF (fitz) — avoids pypdf 63.8M-pixel XObject decompression bombs
    try:
        import pymupdf
        doc = pymupdf.open(filepath)
        try:
            needs_pass = bool(getattr(doc, 'needs_pass', False))
            if doc.is_encrypted or needs_pass:
                has_drm = True
            meta = doc.metadata or {}
            title = str(meta.get('title') or '').strip()
            author = str(meta.get('author') or '').strip()
            publisher = str(meta.get('producer') or meta.get('creator') or '').strip()
            description = str(meta.get('subject') or '').strip()
            keywords = str(meta.get('keywords') or '').strip()

            if not title:
                title = os.path.splitext(os.path.basename(filepath))[0]
            if not author:
                author = 'Unknown Author'

            isbn = ''
            try:
                from epubmeta.isbn.extractor import extract_isbns_from_text
                corpus = f"{keywords} {description} {title}"
                if not needs_pass and len(doc) > 0:
                    for p_idx in range(min(4, len(doc))):
                        corpus += ' ' + (doc[p_idx].get_text() or '')[:4000]
                found_isbns = extract_isbns_from_text(corpus)
                if found_isbns:
                    isbn = found_isbns[0][0]
            except Exception:
                pass

            if include_cover and not needs_pass and len(doc) > 0:
                try:
                    pix = doc[0].get_pixmap(dpi=72)
                    cover_bytes = pix.tobytes('jpeg')
                except Exception:
                    pass

            res = _apply_epubmeta_fallbacks(filepath, {
                'title': title,
                'authors': author,
                'publisher': publisher,
                'description': description,
                'isbn': isbn,
                'pub_date': None,
                'has_drm': has_drm,
                'is_invalid': False,
            })
            return (res, cover_bytes) if include_cover else res
        finally:
            doc.close()
    except ImportError:
        pass
    except Exception as fitz_err:
        err_low = str(fitz_err).lower()
        if 'encrypted' in err_low or 'password' in err_low:
            res = {
                'title': os.path.splitext(os.path.basename(filepath))[0],
                'authors': 'Unknown Author',
                'has_drm': True,
                'is_invalid': False,
            }
            return (res, None) if include_cover else res

    try:
        import pypdf
        with open(filepath, 'rb') as f:
            reader = pypdf.PdfReader(f)

            if reader.is_encrypted:
                has_drm = True
                try:
                    info = reader.metadata
                except Exception:
                    res = {
                        'title': os.path.splitext(os.path.basename(filepath))[0],
                        'authors': 'Unknown Author',
                        'has_drm': True,
                        'is_invalid': False
                    }
                    return (res, None) if include_cover else res
            else:
                info = reader.metadata

            title = str(info.title or "").strip() if info and getattr(info, 'title', None) else ""
            author = str(info.author or "").strip() if info and getattr(info, 'author', None) else ""
            publisher = str(info.get('/Publisher', '') or "").strip() if info else ''
            description = str(info.get('/Subject', '') or "").strip() if info else ''
            keywords = str(info.get('/Keywords', '') or "").strip() if info else ''

            if not title or not title.strip():
                title = os.path.splitext(os.path.basename(filepath))[0]
            if not author or not author.strip():
                author = "Unknown Author"

            isbn = ""
            try:
                from epubmeta.isbn.extractor import extract_isbns_from_text
                corpus = f"{keywords} {description} {title}"
                found_isbns = extract_isbns_from_text(corpus)
                if found_isbns:
                    isbn = found_isbns[0][0]
            except Exception:
                pass

            res = _apply_epubmeta_fallbacks(filepath, {
                'title': title,
                'authors': author,
                'publisher': publisher,
                'description': description,
                'isbn': isbn,
                'pub_date': None,
                'has_drm': has_drm,
                'is_invalid': False
            })
            return (res, cover_bytes) if include_cover else res
    except Exception as e:
        print(f"Error parsing PDF {filepath}: {e}")
        error_msg = str(e).lower()
        if "encrypted" in error_msg or "password" in error_msg or "cryptography" in error_msg or "aes" in error_msg:
            has_drm = True
            is_invalid = False
        else:
            is_invalid = True

        res = {
            'title': os.path.splitext(os.path.basename(filepath))[0],
            'authors': 'Unknown Author',
            'has_drm': has_drm,
            'is_invalid': is_invalid
        }
        return (res, None) if include_cover else res


def parse_mobi(filepath):
    """Extract metadata from a MOBI/AZW3 file using fast header-only MobiReader."""
    has_drm = False
    is_invalid = False

    try:
        from pathlib import Path
        from epubmeta.readers.mobi import MobiReader
        reader = MobiReader(Path(filepath))
        mmeta = reader.read_metadata()
        title = (mmeta.title or '').strip() or os.path.splitext(os.path.basename(filepath))[0]
        author = ', '.join(mmeta.authors) if mmeta.authors else 'Unknown Author'
        return _apply_epubmeta_fallbacks(filepath, {
            'title': title,
            'authors': author,
            'publisher': mmeta.publisher or '',
            'description': mmeta.description or '',
            'isbn': mmeta.isbn13 or mmeta.isbn10 or '',
            'asin': mmeta.asin or None,
            'pub_date': (mmeta.published_date or '')[:10] if mmeta.published_date else None,
            'has_drm': False,
            'is_invalid': False,
        })
    except Exception as e:
        error_msg = str(e).lower()
        if "encrypted" in error_msg or "drm" in error_msg or "cipher" in error_msg:
            has_drm = True
            is_invalid = False
        else:
            is_invalid = False
        return _apply_epubmeta_fallbacks(filepath, {
            'title': os.path.splitext(os.path.basename(filepath))[0],
            'authors': 'Unknown Author',
            'has_drm': has_drm,
            'is_invalid': is_invalid
        })


def get_epub_cover(filepath):
    """Extract cover image bytes from an EPUB file."""
    if not zipfile.is_zipfile(filepath):
        return None
    try:
        with zipfile.ZipFile(filepath, 'r') as epub:
            namelist_set = set(epub.namelist())
            container_data = epub.read('META-INF/container.xml')
            root = ET.fromstring(container_data)
            rootfile = root.find('.//container:rootfile', NAMESPACES)
            if rootfile is None:
                return None
            opf_path = rootfile.attrib.get('full-path')
            if not opf_path:
                return None
            opf_dir = os.path.dirname(opf_path)
            opf_data = epub.read(opf_path)
            opf_root = ET.fromstring(opf_data)
            return _extract_epub_cover_from_zip(epub, opf_root, opf_dir, namelist_set)
    except Exception as e:
        print(f"Error extracting EPUB cover for {filepath}: {e}")
    return None


def get_pdf_cover(filepath):
    """Extract cover image bytes from Page 1 of a PDF (extracting embedded portrait covers on hybrid/blank-margin pages, or rendering full Page 1)."""
    try:
        import pymupdf
        doc = pymupdf.open(filepath)
        try:
            if (not doc.needs_pass or doc.authenticate("")) and len(doc) > 0:
                try:
                    from epubmeta.readers.pdf import extract_pdf_page0_cover_bytes
                    cov = extract_pdf_page0_cover_bytes(doc)
                    if cov:
                        return cov
                except Exception:
                    pass
                p0 = doc[0]
                pix = p0.get_pixmap(dpi=150)
                return pix.tobytes("png")
        finally:
            doc.close()
    except Exception:
        pass
    try:
        import pypdf
        with open(filepath, 'rb') as f:
            reader = pypdf.PdfReader(f)
            if reader.pages:
                first_page = reader.pages[0]
                if first_page.images:
                    return first_page.images[0].data
    except Exception as e:
        print(f"Error extracting PDF cover for {filepath}: {e}")
    return None


def generate_thumbnail(image_bytes, max_size=(360, 540)):
    """Generate a base64 encoded JPEG thumbnail from raw image bytes."""
    if not image_bytes or len(image_bytes) > 8 * 1024 * 1024:
        return None
    try:
        import io
        from PIL import Image
        import base64

        warnings.filterwarnings("ignore", category=Image.DecompressionBombWarning)
        Image.MAX_IMAGE_PIXELS = 30_000_000
        with Image.open(io.BytesIO(image_bytes)) as img:
            if (img.width or 0) * (img.height or 0) > 25_000_000:
                return None
            img.thumbnail(max_size)
            if img.mode not in ('RGB', 'L'):
                img = img.convert('RGB')

            out_buf = io.BytesIO()
            img.save(out_buf, format='JPEG', quality=80)
            base64_str = base64.b64encode(out_buf.getvalue()).decode('utf-8')
            return f"data:image/jpeg;base64,{base64_str}"
    except Exception:
        pass
    return None


def extract_metadata(filepath, item_type=None):
    """Main routing function to extract metadata based on file extension or directory."""
    if os.path.isdir(filepath):
        try:
            stat = os.stat(filepath)
            file_info = {
                'file_name': os.path.basename(filepath),
                'file_path': os.path.abspath(filepath),
                'file_size': 0,
                'file_created_at': datetime.fromtimestamp(stat.st_ctime).isoformat(),
                'file_modified_at': datetime.fromtimestamp(stat.st_mtime).isoformat(),
                'file_format': 'DIR',
                'file_hash': get_file_hash_for_dir(filepath)
            }
            _d_base = os.path.basename(filepath).strip()
            _d_clean = re.sub(r':\s+s\b', "'s", _d_base.replace('_', ': '))
            _d_title, _d_auth = _d_clean, 'Unknown Author'
            if '-' in _d_clean:
                _dp, _da = _d_clean.rsplit('-', 1)
                if _dp.strip() and _da.strip() and not re.match(r'^\d+$', _da.strip()):
                    _d_title, _d_auth = _dp.strip(), _da.strip()
            meta = {
                'title': _d_title,
                'authors': _d_auth,
                'has_drm': False,
                'is_invalid': False
            }
            return {**file_info, **meta}
        except Exception as e:
            print(f"Error parsing directory {filepath}: {e}")
            return {
                'file_name': os.path.basename(filepath),
                'file_path': os.path.abspath(filepath),
                'file_size': 0,
                'file_format': 'DIR',
                'file_hash': '',
                'title': os.path.basename(filepath),
                'authors': 'Unknown Author',
                'is_invalid': True,
                'has_drm': False
            }

    ext = os.path.splitext(filepath)[1].lower()

    try:
        stat = os.stat(filepath)
        file_info = {
            'file_name': os.path.basename(filepath),
            'file_path': os.path.abspath(filepath),
            'file_size': stat.st_size,
            'file_created_at': datetime.fromtimestamp(stat.st_ctime).isoformat(),
            'file_modified_at': datetime.fromtimestamp(stat.st_mtime).isoformat(),
            'file_format': ext[1:].upper() if ext else 'UNKNOWN',
            'file_hash': get_file_hash(filepath)
        }
    except Exception:
        return {
            'file_name': os.path.basename(filepath),
            'file_path': os.path.abspath(filepath),
            'file_size': 0,
            'file_format': ext[1:].upper() if ext else 'UNKNOWN',
            'file_hash': '',
            'title': os.path.splitext(os.path.basename(filepath))[0],
            'authors': 'Unknown Author',
            'is_invalid': True,
            'has_drm': False
        }

    meta = {}
    cover_bytes = None
    if ext == '.epub':
        meta, cover_bytes = parse_epub(filepath, include_cover=True)
    elif ext == '.pdf':
        meta, cover_bytes = parse_pdf(filepath, include_cover=True)
    elif ext in ('.mobi', '.azw', '.azw3', '.prc', '.pdb'):
        meta = parse_mobi(filepath)
        try:
            from pathlib import Path as _MobiPath
            from epubmeta.readers.mobi import MobiReader
            cover_bytes = MobiReader(_MobiPath(filepath)).extract_cover_bytes()
        except Exception:
            pass
    else:
        meta = {
            'title': os.path.splitext(os.path.basename(filepath))[0],
            'authors': 'Unknown Author',
            'has_drm': False,
            'is_invalid': False
        }

    norm_fp = filepath.replace('\\', '/')
    is_periodical = (
        item_type == 'MAGAZINE'
        or norm_fp.startswith('/periodicals/')
        or norm_fp.startswith('/xAdult/')
        or '/Periodicals/' in norm_fp
        or '/xAdult/' in norm_fp
    )
    if is_periodical:
        try:
            from pathlib import Path as _Path
            from orgperiodicals.organizer import identify_and_organize_periodical
            info = identify_and_organize_periodical(_Path(filepath), move_file=False)
            series_title = info.get('series_title')
            year = info.get('year')
            bucket = info.get('bucket')
            if not cover_bytes and info.get('cover_bytes'):
                cover_bytes = info['cover_bytes']
            if series_title and series_title not in ('Unorganized', 'Unknown'):
                meta['authors'] = series_title
                meta['publisher'] = series_title
                stem = os.path.splitext(os.path.basename(filepath))[0].replace('_', ' ').replace('.', ' ').strip()
                if not meta.get('title') or meta['title'].lower() in ('unknown', 'untitled') or len(meta['title']) < 3:
                    meta['title'] = f"{series_title} ({year})" if year else series_title
                elif series_title.lower() not in meta['title'].lower():
                    meta['title'] = f"{series_title} - {stem}"
            if year and not meta.get('published_date'):
                meta['published_date'] = f"{year}-01-01"
            subj_list = []
            if bucket and bucket != "Adult Periodicals":
                subj_list.append(bucket)
            if series_title and series_title not in ('Unorganized', 'Unknown') and series_title not in subj_list:
                subj_list.append(series_title)
            if subj_list:
                meta['subjects'] = subj_list
        except Exception as per_err:
            pass

    res = {**file_info, **meta}
    if cover_bytes:
        thumbnail = generate_thumbnail(cover_bytes)
        if thumbnail:
            res['cover_thumbnail'] = thumbnail

    return res
