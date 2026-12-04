
import sys, os, django
sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()
from catalog.opds import get_dynamic_publisher_owned_shelf
from catalog.models import CatalogItem, FileLocation
from django.db.models import Q

d = get_dynamic_publisher_owned_shelf()
for label, id_list in [("PACKT_ONLY", d["packt_only_ids"]), ("SPRINGER_ONLY", d["springer_only_ids"])]:
    print(f"=== {label} ({len(id_list)}) ===")
    for cid in id_list:
        rec = d["by_item_id"].get(str(cid), {})
        isbn = rec.get("isbn") or ""
        title = rec.get("title") or ""
        is_vid = rec.get("is_video")
        # Check if any CatalogItem on NAS matches by ISBN or title now
        matches = list(CatalogItem.objects.filter(Q(isbn=isbn) | Q(title__iexact=title) | Q(title__icontains=title[:30])).values_list("id", "title", "isbn"))
        fls = []
        for mid, mtitle, misbn in matches:
            cnt = FileLocation.objects.filter(catalog_item_id=mid).count()
            if cnt > 0:
                fls.append((str(mid), mtitle, misbn, cnt))
        print(f"  [{ 'VIDEO' if is_vid else 'BOOK ' }] {isbn} | {title} -> NAS matches with files: {fls[:2]}")
