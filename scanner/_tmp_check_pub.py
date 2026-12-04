
import sys, os, django
sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()
from catalog.opds import get_dynamic_publisher_owned_shelf
from catalog.models import CatalogItem, FileLocation
from catalog.views import perform_search

d = get_dynamic_publisher_owned_shelf()
print("Counts:", d["counts"])
po = d["packt_only_ids"]
so = d["springer_only_ids"]
print("Packt only len:", len(po), "CatalogItem count:", CatalogItem.objects.filter(id__in=po).count())
print("Springer only len:", len(so), "CatalogItem count:", CatalogItem.objects.filter(id__in=so).count())

qs_base = perform_search("", {"vx_unlocked": False})
print("perform_search match packt_only:", qs_base.filter(id__in=po).count())
print("perform_search match springer_only:", qs_base.filter(id__in=so).count())

print("\n--- Packt Only Items ---")
for cid in po:
    rec = d["by_item_id"].get(str(cid), {})
    ci = CatalogItem.objects.filter(id=cid).first()
    fl_cnt = FileLocation.objects.filter(catalog_item_id=cid).count() if ci else -1
    print(f"  cid={cid} | rec_title={rec.get('title')} | is_video={rec.get('is_video')} | isbn={rec.get('isbn')} | ci_exists={bool(ci)} | fl_cnt={fl_cnt}")

print("\n--- Springer Only Items ---")
for cid in so:
    rec = d["by_item_id"].get(str(cid), {})
    ci = CatalogItem.objects.filter(id=cid).first()
    fl_cnt = FileLocation.objects.filter(catalog_item_id=cid).count() if ci else -1
    print(f"  cid={cid} | rec_title={rec.get('title')} | isbn={rec.get('isbn')} | ci_exists={bool(ci)} | fl_cnt={fl_cnt}")
