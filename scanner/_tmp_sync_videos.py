
import sys, os, re, hashlib, django
from pathlib import Path
sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()
from catalog.opds import get_dynamic_publisher_owned_shelf, _PUBLISHER_OWNED_SHELF_CACHE
from catalog.models import CatalogItem, FileLocation

_PUBLISHER_OWNED_SHELF_CACHE["expires_at"] = 0.0
d = get_dynamic_publisher_owned_shelf()
print("Counts after video sync:", d["counts"])
print("Packt only:", len(d["packt_only_ids"]), "Springer only:", len(d["springer_only_ids"]))
for cid in d["packt_only_ids"]:
    print("  Still missing Packt:", cid, d["by_item_id"].get(str(cid), {}).get("title"))
