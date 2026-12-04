import os, django, sqlite3, traceback
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')
django.setup()
from catalog.models import CatalogItem
from catalog.opds import enrich_catalog_item_on_demand, _get_scanner_db_path

db_path = _get_scanner_db_path()
print('DB PATH:', db_path)

items = list(CatalogItem.objects.filter(title__icontains='Salesforce Apex with ChatGPT'))
for it in items:
    files = [(str(f.id), f.file_format, f.file_path) for f in it.files.all()]
    print('ITEM:', it.id, it.item_type, it.title, '| FILES:', files)
    if files:
        res = enrich_catalog_item_on_demand(it, force=True)
        print('ENRICH RES:', res)
