
import sys, os, django
sys.path.insert(0, "/app")
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")
django.setup()
from catalog.models import CatalogItem, FileLocation

for q in [
    "RESTful Web API Design with Node.js",
    "Object-Oriented JavaScript",
    "Web Application Development with R Using Shiny",
    "Python Network Programming Cookbook",
    "Data Analytics",
    "Algorithms on Trees and Graphs",
]:
    print(f"=== Query: {q} ===")
    for ci in CatalogItem.objects.filter(title__icontains=q):
        fls = list(FileLocation.objects.filter(catalog_item_id=ci.id).values_list("file_path", flat=True))
        if fls:
            print(f"  {ci.id} | isbn={ci.isbn} | title={ci.title} | authors={ci.authors} | files={len(fls)} ({fls[0]})")
