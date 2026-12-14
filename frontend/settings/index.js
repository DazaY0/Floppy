import './settings-card.css';
import '../ui/controls.css';
import '../ui/alphabet.css';
import '../ui/media-card.css';
import '../ui/global-search.css';
import '../ui/sidebar.css';
import '../ui/modal-forms.css';
import '../ui/detail-modal.css';
import '../ui/statistics-fallback.css';
import '../ui/people-parity.css';
import './island-reveal.css';
import '../providers/provider-page.css';
import React from 'react';
import { setIconRenderer } from '../ui/Icon';
import { watchDevicePose } from './pose.web';
import { Icon as WebIcon } from '../ui/IconRenderer.web.jsx';
import { installDetailModalInterceptor } from '../ui/detailModalNav.web';
// Statically bundle the always-present shell and library-page islands so Safari
// never stalls behind a 4-wave dynamic ES module waterfall on category loads.
import * as alphabetRenderer from '../ui/mountAlphabet.jsx';
import * as bulkActionsRenderer from '../ui/mountBulkActions.jsx';
import * as bulkToolbarRenderer from '../ui/mountBulkToolbar.jsx';
import * as filterBarRenderer from '../ui/mountFilterBar.jsx';
import * as globalSearchRenderer from '../ui/mountGlobalSearch.jsx';
import * as libraryPageRenderer from '../ui/mountLibraryPage.jsx';
import * as mediaCardRenderer from '../ui/mountMediaCard.jsx';
import * as mediaTableRenderer from '../ui/mountMediaTable.jsx';
import * as modalHostRenderer from '../ui/mountModalHost.jsx';
import * as settingsMenuRenderer from '../ui/mountSettingsMenu.jsx';
import * as shellRenderer from '../ui/mountShell.jsx';
import * as sidebarRenderer from '../ui/mountSidebar.jsx';
import * as spinnerRenderer from '../ui/mountSpinner.jsx';

// Shared components render icons through this adapter, so universal files do
// not import a browser-only SVG implementation.
setIconRenderer((spec, options) => React.createElement(WebIcon, { spec, ...options }));
watchDevicePose();
installDetailModalInterceptor();

// One loader on every page; core shell/library islands are pre-resolved while
// heavy specialized pages (statistics, calendar, providers, settings) stay lazy.
const roots = new Map();
const pendingCards = new Set();
const renderers = {
  alphabet: alphabetRenderer,
  bulkActions: bulkActionsRenderer,
  bulkToolbar: bulkToolbarRenderer,
  filterBar: filterBarRenderer,
  globalSearch: globalSearchRenderer,
  libraryPage: libraryPageRenderer,
  mediaCard: mediaCardRenderer,
  mediaTable: mediaTableRenderer,
  modalHost: modalHostRenderer,
  settingsMenu: settingsMenuRenderer,
  shell: shellRenderer,
  sidebar: sidebarRenderer,
  spinner: spinnerRenderer,
};
const selector = '[data-integration-panels-root], [data-track-split-root], [data-detail-activity-subtitle-root], [data-detail-backdrop-root], [data-collection-entry-group-root], [data-collection-context-root], [data-podcast-episode-manager-root], [data-library-page-root], [data-lists-page-root], [data-list-detail-page-root], [data-settings-view-root], [data-error-recovery-root], [data-copy-field-root], [data-cache-status-root], [data-device-connect-root], [data-device-approval-root], [data-stremio-config-root], [data-episode-ordering-root], [data-tv-provider-switch-root], [data-metadata-match-results-root], [data-progress-detail-root], [data-progress-page-root], [data-bulk-episode-form-root], [data-detail-children-root], [data-detail-related-root], [data-artwork-picker-root], [data-edition-picker-root], [data-playback-card-root], [data-checkin-state-root], [data-media-table-root], [data-media-column-menu-root], [data-filter-bar-root], [data-settings-menu-root], [data-collection-browser-root], [data-rails-row-root], [data-discover-feedback-root], [data-discover-hidden-root], [data-discover-preview-root], [data-discover-row-root], [data-discover-state-root], [data-tag-preview-root], [data-collection-field-inputs-root], [data-collection-fields-root], [data-collection-copy-fields-root], [data-detail-sidebar-card-root], [data-people-hero-root], [data-people-cast-root], [data-people-extras-root], [data-advanced-settings-root], [data-server-port-root], [data-about-card-root], [data-tag-index-root], [data-tag-assignment-root], [data-tag-media-filter-root], [data-users-management-root], [data-history-feed-root], [data-modal-host-root], [data-spinner-root], [data-badge-root], [data-button-root], [data-progress-changer-root], [data-progress-breakdown-root], [data-date-time-picker-root], [data-filter-chips-root], [data-shell-root], [data-sidebar-root], [data-global-search-root], [data-search-results-root], [data-parent-picker-root], [data-bulk-actions-root], [data-bulk-toolbar-root], [data-home-root], [data-track-form-root], [data-statistics-sections-root], [data-statistics-summary-root], [data-statistics-toolbar-root], [data-statistics-preferences-root], [data-statistics-charts-root], [data-media-card-root], [data-rating-stars-root], [data-rating-chip-root], [data-alphabet-root], [data-settings-card-root], [data-provider-root], [data-provider-credentials-root], [data-setup-guide-root], [data-settings-form-root], [data-provider-directory-root], [data-tooltip-root], [data-import-preferences-root], [data-link-chip-root], [data-account-connection-root], [data-account-import-action-root], [data-file-import-root], [data-backup-status-root], [data-release-calendar-root], [data-calendar-links-root], [data-detail-composition-root], [data-music-relations-root], [data-music-albums-root], [data-rating-scale-editor-root]';
const hostsWithin = (element) => [
  ...(element.matches?.(selector) ? [element] : []),
  ...element.querySelectorAll?.(selector) || [],
].filter(host => (!host.matches('[data-spinner-root], [data-badge-root], [data-button-root], [data-progress-changer-root]') || !host.parentElement.closest(selector) || Boolean(host.closest('[data-settings-page-content]'))) &&
  (host.matches('[data-provider-root]') || !host.closest('[data-provider-root]')) &&
  (host.matches('[data-import-preferences-root]') || !host.closest('[data-import-preferences-root]')) &&
  (host.matches('[data-account-connection-root]') || !host.closest('[data-account-connection-root]')) &&
  (host.matches('[data-search-results-root]') || !host.closest('[data-search-results-root]')) &&
  (host.matches('[data-parent-picker-root]') || !host.closest('[data-parent-picker-root]')) &&
  (host.matches('[data-history-feed-root]') || !host.closest('[data-history-feed-root]')) &&
  (host.matches('[data-music-relations-root]') || !host.closest('[data-music-relations-root]')) &&
  (host.matches('[data-music-albums-root]') || !host.closest('[data-music-albums-root]')) &&
  (host.matches('[data-collection-field-inputs-root], [data-collection-fields-root], [data-collection-copy-fields-root]') || !host.closest('[data-collection-field-inputs-root], [data-collection-fields-root], [data-collection-copy-fields-root]')) &&
  (host.matches('[data-statistics-sections-root]') || !host.closest('[data-statistics-sections-root]')) &&
  (host.matches('[data-tag-preview-root]') || !host.closest('[data-tag-preview-root]')) &&
  (host.matches('[data-track-form-root]') || !host.closest('[data-track-form-root]')) &&
  (host.matches('[data-discover-feedback-root], [data-discover-hidden-root], [data-discover-preview-root], [data-discover-row-root], [data-discover-state-root]') || !host.closest('[data-discover-feedback-root], [data-discover-hidden-root], [data-discover-preview-root], [data-discover-row-root], [data-discover-state-root]')) &&
  (host.matches('[data-error-recovery-root], [data-copy-field-root], [data-cache-status-root]') || !host.closest('[data-error-recovery-root], [data-copy-field-root], [data-cache-status-root]')) &&
  (host.matches('[data-device-connect-root], [data-device-approval-root], [data-stremio-config-root]') || !host.closest('[data-device-connect-root], [data-device-approval-root], [data-stremio-config-root]')) &&
  (host.matches('[data-episode-ordering-root], [data-tv-provider-switch-root], [data-metadata-match-results-root]') || !host.closest('[data-episode-ordering-root], [data-tv-provider-switch-root], [data-metadata-match-results-root]')) &&
  (host.matches('[data-progress-detail-root]') || !host.closest('[data-progress-detail-root]')) &&
  (host.matches('[data-bulk-episode-form-root]') || !host.closest('[data-bulk-episode-form-root]')) &&
  (host.matches('[data-detail-children-root]') || !host.closest('[data-detail-children-root]')) &&
  (host.matches('[data-detail-related-root]') || !host.closest('[data-detail-related-root]')) &&
  (host.matches('[data-artwork-picker-root], [data-edition-picker-root]') || !host.closest('[data-artwork-picker-root], [data-edition-picker-root]')) &&
  (host.matches('[data-playback-card-root], [data-checkin-state-root]') || !host.closest('[data-playback-card-root], [data-checkin-state-root]')) &&
  (host.matches('[data-media-table-root]') || !host.closest('[data-media-table-root]')) &&
  (host.matches('[data-filter-bar-root]') || !host.closest('[data-filter-bar-root]')) &&
  (host.matches('[data-rails-row-root], [data-media-card-root]') || !host.closest('[data-rails-row-root]')) &&
  (host.matches('[data-home-root]') || !host.closest('[data-home-root]')) &&
  (host.matches('[data-people-hero-root], [data-people-cast-root], [data-people-extras-root]') || !host.closest('[data-people-hero-root], [data-people-cast-root], [data-people-extras-root]')) &&
  (host.matches('[data-collection-browser-root]') || !host.closest('[data-collection-browser-root]')) &&
  (host.matches('[data-tag-index-root], [data-tag-assignment-root], [data-tag-media-filter-root]') || !host.closest('[data-tag-index-root], [data-tag-assignment-root], [data-tag-media-filter-root]')) &&
  (host.matches('[data-advanced-settings-root], [data-server-port-root], [data-about-card-root]') || !host.closest('[data-advanced-settings-root], [data-server-port-root], [data-about-card-root]')));

let domObserver = null;

function mountResolvedHost(host, kind, renderer) {
  if (!host.isConnected || roots.has(host)) return;
  const script = document.getElementById(host.dataset.propsId);
  if (kind !== 'detailActivitySubtitle' && !host.matches('[data-statistics-toolbar-root], [data-statistics-preferences-root]') && (!script || !host.parentElement.contains(script))) return;
  const props = script ? JSON.parse(script.textContent) : null;
  const mountFn = (kind === 'detailTrackSplit' ? renderer.mountDetailTrackSplit : kind === 'collectionEntryGroup' ? renderer.mountCollectionEntryGroup : kind === 'collectionContext' ? renderer.mountCollectionContext : kind === 'podcastEpisodeManager' ? renderer.mountPodcastEpisodeManager : kind === 'libraryPage' ? renderer.mountLibraryPage : kind === 'listsPage' ? renderer.mountListsPage : kind === 'detailActivitySubtitle' ? renderer.mountDetailActivitySubtitle : kind === 'detailBackdrop' ? renderer.mountDetailBackdrop : kind === 'listDetailPage' ? renderer.mountListDetailPage : kind === 'settingsView' ? renderer.mountSettingsView : kind === 'errorRecovery' ? renderer.mountErrorRecovery : kind === 'copyField' ? renderer.mountCopyField : kind === 'integrationPanels' ? renderer.mountIntegrationPanels : kind === 'cacheStatus' ? renderer.mountCacheStatus : kind === 'deviceConnect' ? renderer.mountDeviceConnect : kind === 'deviceApproval' ? renderer.mountDeviceApproval : kind === 'stremioConfig' ? renderer.mountStremioConfig : kind === 'episodeOrdering' ? renderer.mountEpisodeOrdering : kind === 'tvProviderSwitch' ? renderer.mountTvProviderSwitch : kind === 'metadataMatchResults' ? renderer.mountMetadataMatchResults : kind === 'progressDetail' ? renderer.mountProgressDetail : kind === 'progressPage' ? renderer.mountProgressPage : kind === 'bulkEpisodeForm' ? renderer.mountBulkEpisodeForm : kind === 'detailChildren' ? renderer.mountDetailChildren : kind === 'advanced' ? renderer.mountAdvanced : kind === 'serverPort' ? renderer.mountServerPort : kind === 'aboutCard' ? renderer.mountAboutCard : kind === 'tagIndex' ? renderer.mountTagIndex : kind === 'tagAssignment' ? renderer.mountTagAssignment : kind === 'tagMediaFilter' ? renderer.mountTagMediaFilter : kind === 'tagPreview' ? renderer.mountTagPreview : kind === 'detailRelated' ? renderer.mountDetailRelated : kind === 'artworkPicker' ? renderer.mountArtworkPicker : kind === 'editionPicker' ? renderer.mountEditionPicker : kind === 'playbackCard' ? renderer.mountPlaybackCard : kind === 'checkInState' ? renderer.mountCheckInState : kind === 'mediaTable' ? renderer.mountMediaTable : kind === 'filterBar' ? renderer.mountFilterBar : kind === 'settingsMenu' ? renderer.mountSettingsMenu : kind === 'rails' ? renderer.mountRails : kind === 'discoverFeedback' ? renderer.mountDiscoverFeedback : kind === 'discoverRow' ? renderer.mountDiscoverRow : kind === 'discoverHidden' ? renderer.mountDiscoverHidden : kind === 'discoverState' ? renderer.mountDiscoverState : kind === 'discoverPreview' ? renderer.mountDiscoverPreview : kind === 'home' ? renderer.mountHome : kind === 'trackForm' ? renderer.mountTrackForm : kind === 'statisticsSections' ? renderer.mountStatisticsSections : kind === 'collectionFieldValues' || kind === 'collectionFields' ? renderer.mountCollectionFields : kind === 'collectionCopyFields' ? renderer.mountCollectionCopyFields : kind === 'detailSidebarCard' ? renderer.mountDetailSidebarCard : kind === 'collectionBrowser' ? renderer.mountCollectionBrowser : kind === 'peopleHero' ? renderer.mountPeople : kind === 'musicRelations' ? renderer.mountMusicRelations : kind === 'musicAlbums' ? renderer.mountMusicAlbums : kind === 'statisticsSummary' ? renderer.mountStatisticsSummary : kind === 'statisticsCharts' ? renderer.mountStatisticsCharts : kind === 'usersManagement' ? renderer.mountUsersManagement : kind === 'historyFeed' ? renderer.mountHistoryFeed : kind === 'detailComposition' ? renderer.mountDetailComposition : kind === 'dateTimePicker' ? renderer.mountDateTimePicker : kind === 'releaseCalendar' ? renderer.mountReleaseCalendar : kind === 'calendarLinks' ? renderer.mountCalendarLinks : kind === 'modalHost' ? renderer.mountModalHost : kind === 'spinner' ? renderer.mountSpinner : kind === 'badge' ? renderer.mountBadge : kind === 'button' ? renderer.mountButton : kind === 'progressChanger' ? renderer.mountProgressChanger : kind === 'progressBreakdown' ? renderer.mountProgressBreakdown : kind === 'filterChips' ? renderer.mountFilterChips : kind === 'shell' ? renderer.mountShell : kind === 'sidebar' ? renderer.mountSidebar : kind === 'globalSearch' ? renderer.mountGlobalSearch : kind === 'searchResults' ? renderer.mountSearchResults : kind === 'parentPicker' ? renderer.mountParentPicker : kind === 'mediaCard' ? renderer.mountMediaCard : kind === 'bulkToolbar' ? renderer.mountBulkToolbar : kind === 'bulkActions' ? renderer.mountBulkActions : kind === 'ratingStars' ? renderer.mountRatingStars : kind === 'ratingScaleEditor' ? renderer.mountRatingScaleEditor : kind === 'ratingChip' ? renderer.mountRatingChip : kind === 'alphabet' ? renderer.mountAlphabet : kind === 'backupStatus' ? renderer.mountBackupStatus : kind === 'fileImport' ? renderer.mountFileImport : kind === 'accountImportAction' ? renderer.mountAccountImportAction : kind === 'accountConnection' ? renderer.mountAccountConnection : kind === 'linkChip' ? renderer.mountLinkChip : kind === 'importPreferences' ? renderer.mountImportPreferences : kind === 'directory' ? renderer.mountDirectory : kind === 'settingsForm' ? renderer.mountSettingsForm : kind === 'guide' ? renderer.mountSetupGuide : kind === 'credentials' ? renderer.mountCredentials : kind === 'provider' ? renderer.mountProvider : kind === 'tooltip' ? renderer.mountTooltip : renderer.mountCard);
  try {
    roots.set(host, mountFn(host, props));
  } finally {
    // Discard synchronous mutations produced by React mounting this host so
    // the document MutationObserver does not re-scan every newly inserted node.
    domObserver?.takeRecords();
  }
}

// Off-screen media cards already paint their server poster + title shell and
// open in the Detail Modal on click. Hydrate them once near the viewport so
// big library pages only pay React mount cost for visible cards first.
const cardObserver = typeof IntersectionObserver === 'function'
  ? new IntersectionObserver((entries) => {
    for (const entry of entries) {
      if (!entry.isIntersecting) continue;
      const host = entry.target;
      cardObserver.unobserve(host);
      pendingCards.delete(host);
      if (!host.isConnected || roots.has(host)) continue;
      try {
        mountResolvedHost(host, 'mediaCard', mediaCardRenderer);
      } catch (error) {
        console.error('Settings component could not mount', error);
      }
    }
  }, { rootMargin: '400px 0px' })
  : null;

async function mountWithin(element) {
  const hosts = hostsWithin(element);
  if (!hosts.length) return;
  const asyncMounts = [];
  for (const host of hosts) {
    if (!host.isConnected || roots.has(host)) continue;
    const kind = host.matches('[data-track-split-root]') ? 'detailTrackSplit' : host.matches('[data-detail-activity-subtitle-root]') ? 'detailActivitySubtitle' : host.matches('[data-detail-backdrop-root]') ? 'detailBackdrop' : host.matches('[data-collection-entry-group-root]') ? 'collectionEntryGroup' : host.matches('[data-collection-context-root]') ? 'collectionContext' : host.matches('[data-podcast-episode-manager-root]') ? 'podcastEpisodeManager' : host.matches('[data-library-page-root]') ? 'libraryPage' : host.matches('[data-lists-page-root]') ? 'listsPage' : host.matches('[data-list-detail-page-root]') ? 'listDetailPage' : host.matches('[data-settings-view-root]') ? 'settingsView' : host.matches('[data-error-recovery-root]') ? 'errorRecovery' : host.matches('[data-copy-field-root]') ? 'copyField' : host.matches('[data-integration-panels-root]') ? 'integrationPanels' : host.matches('[data-cache-status-root]') ? 'cacheStatus' : host.matches('[data-device-connect-root]') ? 'deviceConnect' : host.matches('[data-device-approval-root]') ? 'deviceApproval' : host.matches('[data-stremio-config-root]') ? 'stremioConfig' : host.matches('[data-episode-ordering-root]') ? 'episodeOrdering' : host.matches('[data-tv-provider-switch-root]') ? 'tvProviderSwitch' : host.matches('[data-metadata-match-results-root]') ? 'metadataMatchResults' : host.matches('[data-progress-detail-root]') ? 'progressDetail' : host.matches('[data-progress-page-root]') ? 'progressPage' : host.matches('[data-bulk-episode-form-root]') ? 'bulkEpisodeForm' : host.matches('[data-detail-children-root]') ? 'detailChildren' : host.matches('[data-advanced-settings-root]') ? 'advanced' : host.matches('[data-server-port-root]') ? 'serverPort' : host.matches('[data-about-card-root]') ? 'aboutCard' : host.matches('[data-tag-preview-root]') ? 'tagPreview' : host.matches('[data-tag-index-root]') ? 'tagIndex' : host.matches('[data-tag-assignment-root]') ? 'tagAssignment' : host.matches('[data-tag-media-filter-root]') ? 'tagMediaFilter' : host.matches('[data-detail-related-root]') ? 'detailRelated' : host.matches('[data-artwork-picker-root]') ? 'artworkPicker' : host.matches('[data-edition-picker-root]') ? 'editionPicker' : host.matches('[data-playback-card-root]') ? 'playbackCard' : host.matches('[data-checkin-state-root]') ? 'checkInState' : host.matches('[data-media-table-root], [data-media-column-menu-root]') ? 'mediaTable' : host.matches('[data-filter-bar-root]') ? 'filterBar' : host.matches('[data-settings-menu-root]') ? 'settingsMenu' : host.matches('[data-rails-row-root]') ? 'rails' : host.matches('[data-discover-feedback-root]') ? 'discoverFeedback' : host.matches('[data-discover-row-root]') ? 'discoverRow' : host.matches('[data-discover-hidden-root]') ? 'discoverHidden' : host.matches('[data-discover-state-root]') ? 'discoverState' : host.matches('[data-discover-preview-root]') ? 'discoverPreview' : host.matches('[data-home-root]') ? 'home' : host.matches('[data-track-form-root]') ? 'trackForm' : host.matches('[data-statistics-sections-root]') ? 'statisticsSections' : host.matches('[data-collection-field-inputs-root]') ? 'collectionFieldValues' : host.matches('[data-collection-fields-root]') ? 'collectionFields' : host.matches('[data-collection-copy-fields-root]') ? 'collectionCopyFields' : host.matches('[data-detail-sidebar-card-root]') ? 'detailSidebarCard' : host.matches('[data-collection-browser-root]') ? 'collectionBrowser' : host.matches('[data-people-hero-root], [data-people-cast-root], [data-people-extras-root]') ? 'peopleHero' : host.matches('[data-music-relations-root]') ? 'musicRelations' : host.matches('[data-music-albums-root]') ? 'musicAlbums' : host.matches('[data-statistics-summary-root], [data-statistics-toolbar-root], [data-statistics-preferences-root]') ? 'statisticsSummary' : host.matches('[data-statistics-charts-root]') ? 'statisticsCharts' : host.matches('[data-users-management-root]') ? 'usersManagement' : host.matches('[data-history-feed-root]') ? 'historyFeed' : host.matches('[data-detail-composition-root]') ? 'detailComposition' : host.matches('[data-date-time-picker-root]') ? 'dateTimePicker' : host.matches('[data-release-calendar-root]') ? 'releaseCalendar' : host.matches('[data-calendar-links-root]') ? 'calendarLinks' : host.matches('[data-modal-host-root]') ? 'modalHost' : host.matches('[data-spinner-root]') ? 'spinner' : host.matches('[data-badge-root]') ? 'badge' : host.matches('[data-button-root]') ? 'button' : host.matches('[data-progress-changer-root]') ? 'progressChanger' : host.matches('[data-progress-breakdown-root]') ? 'progressBreakdown' : host.matches('[data-filter-chips-root]') ? 'filterChips' : host.matches('[data-shell-root]') ? 'shell' : host.matches('[data-sidebar-root]') ? 'sidebar' : host.matches('[data-global-search-root]') ? 'globalSearch' : host.matches('[data-search-results-root]') ? 'searchResults' : host.matches('[data-parent-picker-root]') ? 'parentPicker' : host.matches('[data-media-card-root]') ? 'mediaCard' : host.matches('[data-bulk-toolbar-root]') ? 'bulkToolbar' : host.matches('[data-bulk-actions-root]') ? 'bulkActions' : host.matches('[data-rating-stars-root]') ? 'ratingStars' : host.matches('[data-rating-scale-editor-root]') ? 'ratingScaleEditor' : host.matches('[data-rating-chip-root]') ? 'ratingChip' : host.matches('[data-alphabet-root]') ? 'alphabet' : host.matches('[data-backup-status-root]') ? 'backupStatus' : host.matches('[data-file-import-root]') ? 'fileImport' : host.matches('[data-account-import-action-root]') ? 'accountImportAction' : host.matches('[data-account-connection-root]') ? 'accountConnection' : host.matches('[data-link-chip-root]') ? 'linkChip' : host.matches('[data-import-preferences-root]') ? 'importPreferences' : host.matches('[data-tooltip-root]') ? 'tooltip' : host.matches('[data-provider-directory-root]') ? 'directory' : host.matches('[data-settings-form-root]') ? 'settingsForm' : host.matches('[data-setup-guide-root]') ? 'guide' : host.matches('[data-provider-credentials-root]') ? 'credentials' : host.matches('[data-provider-root]') ? 'provider' : 'card';

    if (kind === 'mediaCard' && cardObserver) {
      if (!pendingCards.has(host)) {
        pendingCards.add(host);
        cardObserver.observe(host);
      }
      continue;
    }

    const ready = renderers[kind];
    if (ready && typeof ready.then !== 'function') {
      try {
        mountResolvedHost(host, kind, ready);
      } catch (error) {
        console.error('Settings component could not mount', error);
      }
      continue;
    }

    asyncMounts.push((async () => {
      try {
        renderers[kind] ??= (kind === 'detailTrackSplit' ? import('../ui/mountDetailTrackSplit.jsx') : kind === 'detailActivitySubtitle' ? import('../ui/mountDetailActivitySubtitle.jsx') : kind === 'detailBackdrop' ? import('../ui/mountDetailBackdrop.jsx') : kind === 'collectionEntryGroup' ? import('../ui/mountCollectionCopyFields.jsx') : kind === 'collectionContext' ? import('../ui/mountCollectionCopyFields.jsx') : kind === 'podcastEpisodeManager' ? import('../ui/mountPodcastEpisodeManager.jsx') : kind === 'listsPage' ? import('../ui/mountListsPage.jsx') : kind === 'listDetailPage' ? import('../ui/mountListDetailPage.jsx') : kind === 'settingsView' ? import('./mountSettingsView.jsx') : kind === 'advanced' ? import('./mountAdvanced.jsx') : kind === 'serverPort' ? import('./mountAdvanced.jsx') : kind === 'aboutCard' ? import('./mountAbout.jsx') : kind === 'tagPreview' ? import('../ui/mountTags.jsx') : kind === 'tagIndex' ? import('../ui/mountTags.jsx') : kind === 'tagAssignment' ? import('../ui/mountTags.jsx') : kind === 'tagMediaFilter' ? import('../ui/mountTags.jsx') : kind === 'errorRecovery' ? import('../errors/mountErrorRecovery.jsx') : kind === 'copyField' ? import('../ui/mountCopyField.jsx') : kind === 'integrationPanels' ? import('../ui/mountIntegrationPanels.jsx') : kind === 'cacheStatus' ? import('../ui/mountCacheStatus.jsx') : kind === 'deviceConnect' ? import('../ui/mountDeviceConnect.jsx') : kind === 'deviceApproval' ? import('../ui/mountDeviceApproval.jsx') : kind === 'stremioConfig' ? import('../ui/mountStremioConfig.jsx') : kind === 'episodeOrdering' || kind === 'tvProviderSwitch' || kind === 'metadataMatchResults' ? import('../ui/mountMetadataReview.jsx') : kind === 'progressDetail' ? import('../ui/mountProgressDetail.jsx') : kind === 'progressPage' ? import('../ui/mountProgressPage.jsx') : kind === 'bulkEpisodeForm' ? import('../ui/mountBulkEpisodeForm.jsx') : kind === 'detailChildren' ? import('../ui/mountDetailChildren.jsx') : kind === 'detailRelated' ? import('../ui/mountDetailRelated.jsx') : kind === 'artworkPicker' ? import('../ui/mountArtworkPicker.jsx') : kind === 'editionPicker' ? import('../ui/mountEditionPicker.jsx') : kind === 'playbackCard' ? import('../ui/mountPlaybackCard.jsx') : kind === 'checkInState' ? import('../ui/mountCheckInState.jsx') : kind === 'rails' ? import('../ui/mountRails.jsx') : kind === 'discoverFeedback' || kind === 'discoverRow' || kind === 'discoverHidden' || kind === 'discoverState' || kind === 'discoverPreview' ? import('../discover/mountDiscover.jsx') : kind === 'home' ? import('../ui/mountHome.jsx') : kind === 'trackForm' ? import('../ui/mountTrackForm.jsx') : kind === 'statisticsSections' ? import('../ui/mountStatisticsSections.jsx') : kind === 'collectionFieldValues' || kind === 'collectionFields' ? import('../ui/mountCollectionFields.jsx') : kind === 'collectionCopyFields' ? import('../ui/mountCollectionCopyFields.jsx') : kind === 'detailSidebarCard' ? import('../ui/mountDetailSidebarCard.jsx') : kind === 'collectionBrowser' ? import('../ui/mountCollectionBrowser.jsx') : kind === 'peopleHero' ? import('../ui/mountPeople.jsx') : kind === 'musicRelations' ? import('../ui/mountMusicRelations.jsx') : kind === 'musicAlbums' ? import('../ui/mountMusicAlbums.jsx') : kind === 'statisticsSummary' ? import('../ui/mountStatisticsSummary.jsx') : kind === 'statisticsCharts' ? import('../ui/mountStatisticsCharts.jsx') : kind === 'usersManagement' ? import('./mount.jsx') : kind === 'historyFeed' ? import('../ui/mountHistoryFeed.jsx') : kind === 'detailComposition' ? import('../ui/mountDetailComposition.jsx') : kind === 'dateTimePicker' ? import('../ui/mountDateTimePicker.jsx') : kind === 'releaseCalendar' ? import('../ui/mountReleaseCalendar.jsx') : kind === 'calendarLinks' ? import('../ui/mountCalendarLinks.jsx') : kind === 'badge' ? import('../ui/mountBadge.jsx') : kind === 'button' ? import('../ui/mountButton.jsx') : kind === 'progressChanger' ? import('../ui/mountProgressChanger.jsx') : kind === 'progressBreakdown' ? import('../ui/mountProgressBreakdown.jsx') : kind === 'filterChips' ? import('../ui/mountFilterChips.jsx') : kind === 'searchResults' ? import('../ui/mountSearchResults.jsx') : kind === 'parentPicker' ? import('../ui/mountParentPicker.jsx') : kind === 'ratingStars' ? import('../ui/mountRatingStars.jsx') : kind === 'ratingScaleEditor' ? import('../ui/mountRatingScaleEditor.jsx') : kind === 'ratingChip' ? import('../ui/mountRatingChip.jsx') : kind === 'backupStatus' ? import('./mountBackupStatus.jsx') : kind === 'fileImport' ? import('../providers/mountFileImport.jsx') : kind === 'accountConnection' ? import('../providers/mountAccountConnection.jsx') : kind === 'accountImportAction' ? import('../providers/mountAccountImportAction.jsx') : kind === 'importPreferences' ? import('../providers/mountImportPreferences.jsx') : kind === 'directory' ? import('../providers/mountDirectory.jsx') : kind === 'settingsForm' ? import('../providers/mountSettingsForm.jsx') : kind === 'guide' ? import('../providers/mountSetupGuide.jsx') : kind === 'credentials' ? import('../providers/mountCredentials.jsx') : kind === 'provider' ? import('../providers/mount.jsx') : import('./mount.jsx'))
          .catch(error => { delete renderers[kind]; throw error; });
        const renderer = await renderers[kind];
        renderers[kind] = renderer;
        mountResolvedHost(host, kind, renderer);
      } catch (error) {
        // Retain the server-rendered fallback and allow unrelated islands to mount.
        console.error('Settings component could not mount', error);
      }
    })());
  }
  if (asyncMounts.length) await Promise.all(asyncMounts);
}

function unmountWithin(element) {
  if (cardObserver && pendingCards.size) {
    for (const host of [...pendingCards]) {
      if (host === element || element.contains?.(host)) {
        cardObserver.unobserve(host);
        pendingCards.delete(host);
      }
    }
  }
  // Dispose nested roots before their owner: the settings page keeps its server
  // body as a child slot, so disposing the outer root first would detach hosts
  // that still own a React root.
  const depth = host => {
    let value = 0;
    for (let node = host; node; node = node.parentElement) value += 1;
    return value;
  };
  const pending = [...roots].filter(([host]) => host === element || element.contains?.(host))
    .sort(([left], [right]) => depth(right) - depth(left));
  try {
    for (const [host, dispose] of pending) {
      dispose();
      roots.delete(host);
    }
  } finally {
    domObserver?.takeRecords();
  }
}

// Alpine x-html previews, teleported popups and other late DOM inserts can add
// an island after the initial sweep without an htmx:load event. Batch added
// subtrees into one microtask and discard our own synchronous mount/unmount DOM
// work so React hydration never triggers a MutationObserver selector storm.
const queuedNodes = new Set();
let flushQueued = false;
function flushQueuedNodes() {
  flushQueued = false;
  const batch = [...queuedNodes];
  queuedNodes.clear();
  for (const node of batch) {
    if (!node.isConnected) continue;
    if (node.matches?.(selector) || (node.childElementCount > 0 && node.querySelector?.(selector))) {
      mountWithin(node);
    }
  }
}

domObserver = new MutationObserver(records => {
  let added = false;
  for (const record of records) {
    for (const node of record.addedNodes) {
      if (node.nodeType !== 1) continue;
      if (roots.has(node) || pendingCards.has(node)) continue;
      queuedNodes.add(node);
      added = true;
    }
  }
  if (added && !flushQueued) {
    flushQueued = true;
    queueMicrotask(flushQueuedNodes);
  }
});
domObserver.observe(document.body, { childList: true, subtree: true });
document.addEventListener('htmx:beforeCleanupElement', (event) => unmountWithin(event.detail.elt));
document.addEventListener('htmx:load', (event) => mountWithin(event.detail.elt));
// Full-document unload (!event.persisted) destroys the document and JS heap
// natively; do not waste ~350ms unmounting roots on a dying page. HTMX swaps
// still dispose cleanly via htmx:beforeCleanupElement, and bfcache returns
// re-check via pageshow.
window.addEventListener('pageshow', () => mountWithin(document));
mountWithin(document);
