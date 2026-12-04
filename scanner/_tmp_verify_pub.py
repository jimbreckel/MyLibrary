
import sys, os, django
sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()
from catalog.opds import get_dynamic_publisher_owned_shelf, _PUBLISHER_OWNED_SHELF_CACHE
from catalog.models import CatalogItem, FileLocation
from catalog.views import perform_search

_PUBLISHER_OWNED_SHELF_CACHE["expires_at"] = 0.0
d = get_dynamic_publisher_owned_shelf()
print("Counts after repair:", d["counts"])
po = d["packt_only_ids"]
so = d["springer_only_ids"]
qs_base = perform_search("", {"vx_unlocked": False})
print("Packt only len:", len(po), "DB count:", CatalogItem.objects.filter(id__in=po).count(), "perform_search count:", qs_base.filter(id__in=po).count())
print("Springer only len:", len(so), "DB count:", CatalogItem.objects.filter(id__in=so).count(), "perform_search count:", qs_base.filter(id__in=so).count())

print("\n--- Remaining Packt Only Items ---")
for cid in po:
    rec = d["by_item_id"].get(str(cid), {})
    print(f"  [{'VIDEO' if rec.get('is_video') else 'BOOK '}] {rec.get('isbn')} | {rec.get('title')}")

print("\n--- Remaining Springer Only Items ---")
for cid in so:
    rec = d["by_item_id"].get(str(cid), {})
    print(f"  [BOOK ] {rec.get('isbn')} | {rec.get('title')}")
