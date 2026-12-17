from django.urls import path, re_path
from . import views
from . import api
from . import opds

app_name = 'catalog'

urlpatterns = [
    # Web views
    path('', views.DashboardView.as_view(), name='dashboard'),
    path('status/', views.StatusDashboardView.as_view(), name='status_dashboard'),
    path('unenrichedstatus/', views.UnenrichedStatusDashboardView.as_view(), name='unenriched_status'),
    path('duplicates/', views.DuplicatesDashboardView.as_view(), name='duplicates_dashboard'),
    path('ai-usage/', views.AIUsageDashboardView.as_view(), name='ai_usage_dashboard'),
    path('backups/', views.BackupActivityDashboardView.as_view(), name='backup_activity_dashboard'),
    path('login/', views.WebLoginView.as_view(), name='login'),
    path('logout/', views.WebLogoutView.as_view(), name='logout'),
    
    # Sync API endpoints
    path('api/duplicates/', views.DuplicatesAPIView.as_view(), name='api_duplicates'),
    path('api/sync/file/', api.FileSyncAPIView.as_view(), name='api_sync_file'),
    path('api/sync/cache/', api.CatalogCacheAPIView.as_view(), name='api_sync_cache'),
    path('api/sync/media/', api.MediaSyncAPIView.as_view(), name='api_sync_media'),
    path('api/sync/amazon/', api.AmazonBatchSyncAPIView.as_view(), name='api_sync_amazon'),
    path('api/sync/ku-history/', api.KUBorrowedHistoryAPIView.as_view(), name='api_sync_ku_history'),
    path('api/kindle-pc/', api.KindlePCControlAPIView.as_view(), name='api_kindle_pc'),
    path('api/sync/owned/', api.PublisherOwnedBatchSyncAPIView.as_view(), name='api_sync_owned'),
    path('api/sync/cleanup/', api.FileCleanupAPIView.as_view(), name='api_sync_cleanup'),
    path('api/calibre/add/', api.CalibreAddAPIView.as_view(), name='api_calibre_add'),
    path('api/enrich/', views.OnDemandEnrichAPIView.as_view(), name='api_enrich_on_demand'),
    path('api/revert-enrich/', views.RevertEnrichAPIView.as_view(), name='api_revert_enrich'),
    path('api/split-item/', views.SplitCatalogItemAPIView.as_view(), name='api_split_item'),
    path('api/move-to-mag/', views.MoveToMagAPIView.as_view(), name='api_move_to_mag'),
    path('api/move-to-book/', views.MoveToBookAPIView.as_view(), name='api_move_to_book'),
    path('api/undo-to-mag/', views.UndoMoveToMagAPIView.as_view(), name='api_undo_to_mag'),
    path('api/retag-folder/', views.RetagFolderAPIView.as_view(), name='api_retag_folder'),
    path('api/vx-toggle/', views.VxToggleAPIView.as_view(), name='api_vx_toggle'),
    path('api/cover-search/', views.CoverSearchAPIView.as_view(), name='api_cover_search'),
    path('api/cover-apply/', views.CoverApplyAPIView.as_view(), name='api_cover_apply'),
    path('api/cover-generate/', views.CoverGenerateAPIView.as_view(), name='api_cover_generate'),
    path('api/cover-telemetry/', views.CoverTelemetryAPIView.as_view(), name='api_cover_telemetry'),
    path('api/ai-description/', views.AiDescriptionGenerateAPIView.as_view(), name='api_ai_description'),
    path('api/ai-title-author/', views.AiTitleAuthorGenerateAPIView.as_view(), name='api_ai_title_author'),
    path('api/interesting/', views.ToggleInterestingAPIView.as_view(), name='api_toggle_interesting'),
    path('api/bad-metadata/', views.ToggleBadMetadataAPIView.as_view(), name='api_toggle_bad_metadata'),
    path('api/quarantined-missing/', views.QuarantinedMissingShelfAPIView.as_view(), name='api_quarantined_missing'),
    path('api/needs-cover/', views.ToggleNeedsCoverAPIView.as_view(), name='api_toggle_needs_cover'),
    path('api/book-preview/', views.BookPreviewAPIView.as_view(), name='api_book_preview'),
    path('api/book-preview/raw/', views.BookRawStreamView.as_view(), name='api_book_preview_raw'),
    path('api/audiobook/', views.AudiobookPlayerAPIView.as_view(), name='api_audiobook_player'),
    path('api/audiobook/stream/', views.AudiobookStreamView.as_view(), name='api_audiobook_stream'),
    
    # UI Autocomplete suggestions & Status Dashboard live API
    path('api/suggest/', views.SuggestAPIView.as_view(), name='api_suggest'),
    path('api/status/', views.StatusDashboardAPIView.as_view(), name='api_status_dashboard'),
    path('api/unenriched-status/', views.UnenrichedStatusAPIView.as_view(), name='api_unenriched_status'),
    path('api/ai-usage/', views.AIUsageAPIView.as_view(), name='api_ai_usage'),
    path('api/backups/', views.BackupActivityAPIView.as_view(), name='api_backup_activity'),
    path('api/status/items/', views.ConversionItemsAPIView.as_view(), name='api_status_items'),
    path('api/status/history/', views.ConversionHistoryAPIView.as_view(), name='api_status_history'),
    path('api/logs/', views.ScannerLogsAPIView.as_view(), name='api_scanner_logs'),

    # Programmatic Catalog Search & Item Detail API (used by CLI, MCP, and external integrations)
    path('api/catalog/', views.CatalogSearchAPIView.as_view(), name='api_catalog_search'),
    path('api/catalog/<path:identifier>/', views.CatalogItemDetailAPIView.as_view(), name='api_catalog_detail'),
    path('api/calibre/check-enriched/', views.CalibreCheckEnrichedAPIView.as_view(), name='api_calibre_check_enriched'),
    path('api/wishlist/check/', views.WishlistCheckAPIView.as_view(), name='api_wishlist_check'),

    # OPDS 1.2 & Calibre Content Server Emulation (Moon+ Reader, KOReader, Calibre Sync, PocketBook)
    path('opds', opds.OPDSRootView.as_view(), name='opds_root_no_slash'),
    path('opds/', opds.OPDSRootView.as_view(), name='opds_root'),
    path('opds/opensearch.xml', opds.OPDSOpenSearchView.as_view(), name='opds_opensearch'),
    path('opds/search/', opds.OPDSSearchView.as_view(), name='opds_search'),
    path('opds/interesting/', opds.OPDSInterestingFeedView.as_view(), name='opds_interesting'),
    path('opds/packt/', opds.OPDSPacktFeedView.as_view(), name='opds_packt'),
    path('opds/bad-metadata/', opds.OPDSBadMetadataFeedView.as_view(), name='opds_bad_metadata'),
    path('opds/missing-covers/', opds.OPDSMissingCoverFeedView.as_view(), name='opds_missing_covers'),
    path('opds/flag-bad-meta/<str:item_id>/', opds.OPDSFlagBadMetadataView.as_view(), name='opds_flag_bad_meta'),
    path('opds/bookmarked/', opds.OPDSBookmarkedFeedView.as_view(), name='opds_bookmarked'),
    path('opds/amazon/', opds.OPDSAmazonFeedView.as_view(), name='opds_amazon'),
    path('opds/tags/', opds.OPDSTagsView.as_view(), name='opds_tags'),
    path('opds/enriched/', opds.OPDSEnrichedFeedView.as_view(), name='opds_enriched'),
    path('opds/magazines/', opds.OPDSMagazinesFeedView.as_view(), name='opds_magazines'),
    path('opds/recent/', opds.OPDSRecentFeedView.as_view(), name='opds_recent'),
    path('opds/all/', opds.OPDSAllFeedView.as_view(), name='opds_all'),
    path('opds/authors/', opds.OPDSAuthorsIndexView.as_view(), name='opds_authors'),
    path('opds/formats/', opds.OPDSFormatsView.as_view(), name='opds_formats'),
    path('opds/cover/<str:item_id>.jpg', opds.OPDSCoverView.as_view(), name='opds_cover'),
    path('opds/download/<str:file_id>/', opds.OPDSDownloadFileView.as_view(), name='opds_download_short'),
    path('opds/download/<str:file_id>/<path:filename>', opds.OPDSDownloadFileView.as_view(), name='opds_download'),
    path('opds/get/<str:fmt>/<str:file_id>', opds.OPDSDownloadFileView.as_view(), name='calibre_get'),
    path('opds/ajax/books', opds.CalibreAjaxBooksView.as_view(), name='calibre_ajax_books'),
    path('opds/ajax/search', opds.CalibreAjaxBooksView.as_view(), name='calibre_ajax_search'),
    path('opds/ajax/book/<str:item_id>', opds.CalibreAjaxBooksView.as_view(), name='calibre_ajax_book_detail'),

    # Redirect URLs where query parameters were typed after /mylibrary/ without a leading '?' (e.g. /mylibrary/enrich_status=needs_enriching)
    re_path(r'^(?P<malformed_query>[a-zA-Z_][a-zA-Z0-9_]*=.*)$', views.MalformedQueryRedirectView.as_view(), name='malformed_query_redirect'),
]
