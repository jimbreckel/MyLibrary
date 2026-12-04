import os, time, json, django
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'core.settings')
django.setup()

from django.db import connection
from django.test import RequestFactory
from catalog.models import CatalogItem, FileLocation
from catalog.opds import (
    enrich_periodical_file_location_on_demand,
    move_file_location_to_tomags,
    _rebuild_virtual_folders_cache,
    get_virtual_folders_summary,
)
from catalog.views import DashboardView, get_conversion_and_import_status

with connection.cursor() as cur:
    cur.execute('ALTER DATABASE "BookDB" SET jit = off;')
    print("Database JIT disabled!")

# Enrich & organize all files currently in /toMags/
tomags_locs = list(FileLocation.objects.select_related('catalog_item').filter(file_path__startswith='/toMags/'))
print(f"Found {len(tomags_locs)} FileLocations in /toMags/")
for fl in tomags_locs:
    try:
        res = enrich_periodical_file_location_on_demand(fl, force_cover=False)
        print("Enriched toMags item:", fl.file_name, "->", res.get('status'), res.get('title'), "by", res.get('authors'), "dest:", res.get('dest_path') or fl.file_path, "cover:", bool(res.get('cover_url')))
    except Exception as e:
        print("Error enriching toMags item:", fl.file_name, e)

# Also check the 3 screenshot files ('Smartphone & Pocket PC', 'Layers', 'Animation')
for pat in ('Smartphone & Pocket PC - 2008-06', 'Layers - 2008-07_08', 'Animation - 2008 - 11'):
    for fl in FileLocation.objects.select_related('catalog_item').filter(file_path__icontains=pat):
        it = fl.catalog_item
        print("Check item:", fl.file_path, "title:", it.title if it else None, "authors:", it.authors if it else None, "cover:", bool(it and (it.cover_thumbnail or it.cover_image_url)))
        if fl.file_path.startswith('/books/'):
            r2 = move_file_location_to_tomags(fl)
            print("Moved & enriched from /books/:", r2)
        elif not (it and (it.cover_thumbnail or it.cover_image_url)):
            r2 = enrich_periodical_file_location_on_demand(fl, force_cover=True)
            print("Enriched periodical:", r2)

# Warm virtual folders cache
t0 = time.perf_counter()
_rebuild_virtual_folders_cache()
flds = get_virtual_folders_summary(False)
print(f"Warmed virtual folders cache in {(time.perf_counter()-t0)*1000:.1f}ms ({len(flds)} std folders)")

# Trigger get_conversion_and_import_status() to clean stale lock & auto-heal scanner
st = get_conversion_and_import_status(vx_unlocked=False)
sc = st.get('scanner', {})
print("Scanner status:", json.dumps({
    'is_scanning': sc.get('is_scanning'),
    'daemon_active': sc.get('daemon_active'),
    'current_activity': sc.get('current_activity'),
    'next_scan_at': sc.get('next_scan_at'),
    'next_scan_countdown': sc.get('next_scan_countdown'),
    'cycle_counts': sc.get('cycle_counts'),
}, indent=2))

# Benchmark Needs Enriching page loads
rf = RequestFactory()
for url in (
    '/mylibrary/?shelf=needs_enriching',
    '/mylibrary/?folder=Computer+Mags+%26+FAQ&enrich_status=needs_enriching',
):
    for pass_num in (1, 2):
        req = rf.get(url)
        req.session = {}
        t_start = time.perf_counter()
        resp = DashboardView.as_view()(req)
        resp.render()
        t_ms = (time.perf_counter() - t_start) * 1000.0
        print(f"Pass {pass_num} | {url} -> {resp.status_code} in {t_ms:.1f} ms")
