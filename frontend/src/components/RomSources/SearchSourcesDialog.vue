<script setup lang="ts">
// Searches the ROM sources by title and starts downloads into the library,
// showing each download's progress live.
import { storeToRefs } from "pinia";
import { computed, ref, watch } from "vue";
import { useI18n } from "vue-i18n";
import PlatformSelect from "@/components/shared/PlatformSelect.vue";
import { useBreakpoint } from "@/composables/useBreakpoint";
import { useEmitterEvent } from "@/composables/useEmitterEvent";
import { useRomSourcesAvailability } from "@/composables/useRomSourcesAvailability";
import { useSnackbar } from "@/composables/useSnackbar";
import { useSocketEvent } from "@/composables/useSocketEvent";
import {
  RButton,
  RDialog,
  REmptyState,
  RForm,
  RIcon,
  RProgressLinear,
  RSelect,
  RSpinner,
  RTag,
  RTextField,
} from "@/lib";
import romSourcesApi, {
  ACTIVE_DOWNLOAD_STATUSES,
  DOWNLOAD_SOCKET_EVENT,
  type SourceDownload,
  type SourceResult,
} from "@/services/api/romSources";
import storePlatforms from "@/stores/platforms";
import { formatBytes } from "@/utils";

defineOptions({ inheritAttrs: false });

const { t } = useI18n();
const { mdAndUp } = useBreakpoint();
const snackbar = useSnackbar();
const { platformIds } = useRomSourcesAvailability();
const { allPlatforms } = storeToRefs(storePlatforms());

const show = ref(false);
const query = ref("");
const platformId = ref<number | null>(null);
const searching = ref(false);
const searched = ref(false);
const results = ref<SourceResult[]>([]);
const failedSources = ref(0);
const downloads = ref<Record<string, SourceDownload>>({});
const starting = ref<string | null>(null);

const regionFilter = ref<string[]>([]);
const languageFilter = ref<string[]>([]);

const distinct = (values: string[]) =>
  [...new Set(values)].sort((a, b) => a.localeCompare(b));
const regionOptions = computed(() =>
  distinct(results.value.flatMap((r) => r.regions)),
);
const languageOptions = computed(() =>
  distinct(results.value.flatMap((r) => r.languages)),
);
const hasFilters = computed(
  () => regionFilter.value.length > 0 || languageFilter.value.length > 0,
);

const visibleResults = computed(() =>
  results.value.filter(
    (r) =>
      (!regionFilter.value.length ||
        r.regions.some((v) => regionFilter.value.includes(v))) &&
      (!languageFilter.value.length ||
        r.languages.some((v) => languageFilter.value.includes(v))),
  ),
);

function clearFilters() {
  regionFilter.value = [];
  languageFilter.value = [];
}

const sourcePlatforms = computed(() =>
  allPlatforms.value.filter((p) => platformIds.value.includes(p.id)),
);

const downloadKey = (sourceId: string, path: string) => `${sourceId}/${path}`;

function track(download: SourceDownload) {
  const key = downloadKey(download.source_id, download.path);
  const current = downloads.value[key];
  // Keep the newest attempt at a file, so a retry replaces a failed one.
  if (
    !current ||
    current.id === download.id ||
    current.created_at <= download.created_at
  ) {
    downloads.value = { ...downloads.value, [key]: download };
  }
}

useSocketEvent<SourceDownload>(DOWNLOAD_SOCKET_EVENT, (download) => {
  if (show.value) track(download);
});

async function loadDownloads() {
  try {
    const { data } = await romSourcesApi.getDownloads();
    downloads.value = {};
    [...data].reverse().forEach(track);
  } catch {
    // The list only adds progress for downloads started earlier.
  }
}

async function search() {
  const q = query.value.trim();
  if (q.length < 2) return;
  searching.value = true;
  try {
    const { data } = await romSourcesApi.search(q, platformId.value);
    results.value = data.results;
    failedSources.value = data.failed_sources.length;
    searched.value = true;
  } catch (e) {
    snackbar.error(String((e as Error)?.message ?? e));
  } finally {
    searching.value = false;
  }
}

useEmitterEvent("showSearchSourcesDialog", ({ query: q, platformId: pid }) => {
  query.value = q;
  platformId.value = pid;
  results.value = [];
  searched.value = false;
  clearFilters();
  show.value = true;
  void loadDownloads();
  void search();
});

watch(platformId, () => {
  if (show.value && searched.value) void search();
});

function downloadOf(result: SourceResult): SourceDownload | undefined {
  return downloads.value[downloadKey(result.source_id, result.path)];
}

function isActive(download: SourceDownload | undefined): boolean {
  return !!download && ACTIVE_DOWNLOAD_STATUSES.includes(download.status);
}

async function start(result: SourceResult) {
  starting.value = downloadKey(result.source_id, result.path);
  try {
    const { data } = await romSourcesApi.startDownload(
      result.source_id,
      result.path,
    );
    track(data);
    snackbar.info(t("romSources.download-started", { title: result.title }));
  } catch (e) {
    snackbar.error(String((e as Error)?.message ?? e));
  } finally {
    starting.value = null;
  }
}

async function cancel(download: SourceDownload) {
  try {
    await romSourcesApi.cancelDownload(download.id);
  } catch (e) {
    snackbar.error(String((e as Error)?.message ?? e));
  }
}

function percent(download: SourceDownload): number {
  return download.size
    ? Math.min(100, (download.downloaded / download.size) * 100)
    : 0;
}

function statusText(download: SourceDownload): string {
  switch (download.status) {
    case "queued":
      return t("romSources.download-queued");
    case "downloading":
      return download.speed
        ? `${formatBytes(download.downloaded, 1)} / ${formatBytes(download.size, 1)} (${formatBytes(download.speed, 1)}/s)`
        : `${formatBytes(download.downloaded, 1)} / ${formatBytes(download.size, 1)}`;
    case "verifying":
      return t("romSources.download-verifying");
    case "moving":
      return t("romSources.download-moving");
    case "done":
      return t("romSources.download-done");
    case "cancelled":
      return t("romSources.download-cancelled");
    default:
      return download.error ?? t("romSources.download-failed");
  }
}
</script>

<template>
  <RDialog
    v-model="show"
    icon="mdi-cloud-search-outline"
    :width="mdAndUp ? 760 : '95vw'"
    @close="show = false"
  >
    <template #header>
      <span>{{ t("romSources.search-sources") }}</span>
    </template>

    <template #content>
      <div class="r-rss">
        <RForm class="r-rss__form" @submit="search">
          <RTextField
            v-model="query"
            class="r-rss__query"
            :placeholder="t('romSources.search-placeholder')"
            prepend-inner-icon="mdi-magnify"
            hide-details
          />
          <PlatformSelect
            v-model="platformId"
            class="r-rss__platform"
            :items="sourcePlatforms"
            :placeholder="t('common.platform')"
            clearable
            hide-details
          />
          <RButton
            variant="flat"
            color="primary"
            type="submit"
            :loading="searching"
            :disabled="query.trim().length < 2"
          >
            {{ t("common.search") }}
          </RButton>
        </RForm>

        <p v-if="failedSources" class="r-rss__warning">
          <RIcon icon="mdi-alert-outline" size="16" />
          {{ t("romSources.sources-unavailable", { count: failedSources }) }}
        </p>

        <div v-if="searching && !results.length" class="r-rss__loading">
          <RSpinner />
        </div>

        <REmptyState
          v-else-if="searched && !results.length"
          icon="mdi-cloud-off-outline"
          :title="t('romSources.no-results', { query })"
        />

        <template v-else>
          <div
            v-if="regionOptions.length > 1 || languageOptions.length > 1"
            class="r-rss__filters"
          >
            <RSelect
              v-if="regionOptions.length > 1"
              v-model="regionFilter"
              class="r-rss__filter"
              :items="regionOptions"
              :placeholder="t('romSources.filter-regions')"
              prepend-inner-icon="mdi-earth"
              multiple
              clearable
              hide-details
              density="compact"
            />
            <RSelect
              v-if="languageOptions.length > 1"
              v-model="languageFilter"
              class="r-rss__filter"
              :items="languageOptions"
              :placeholder="t('romSources.filter-languages')"
              prepend-inner-icon="mdi-translate"
              multiple
              clearable
              hide-details
              density="compact"
            />
          </div>

          <REmptyState
            v-if="hasFilters && !visibleResults.length"
            icon="mdi-filter-off-outline"
            :title="t('romSources.no-filtered-results')"
          >
            <template #actions>
              <RButton variant="text" @click="clearFilters">
                {{ t("romSources.clear-filters") }}
              </RButton>
            </template>
          </REmptyState>

          <ul v-else class="r-rss__results">
            <li
              v-for="r in visibleResults"
              :key="downloadKey(r.source_id, r.path)"
              class="r-rss__row"
            >
              <div class="r-rss__info">
                <span class="r-rss__title">{{ r.title }}</span>
                <span class="r-rss__file">{{ r.file_name }}</span>
                <div class="r-rss__tags">
                  <RTag size="x-small" :text="r.platform_name" />
                  <RTag
                    v-for="region in r.regions"
                    :key="region"
                    size="x-small"
                    tone="info"
                    :text="region"
                  />
                  <RTag
                    v-for="language in r.languages"
                    :key="language"
                    size="x-small"
                    tone="neutral"
                    prepend-icon="mdi-translate"
                    :text="language"
                  />
                  <RTag
                    size="x-small"
                    tone="plain"
                    :text="formatBytes(r.size, 1)"
                  />
                  <RTag
                    v-if="r.restricted"
                    size="x-small"
                    tone="warning"
                    prepend-icon="mdi-lock-outline"
                    :text="t('romSources.login-required')"
                  />
                  <RTag
                    v-if="r.in_library"
                    size="x-small"
                    tone="success"
                    prepend-icon="mdi-check"
                    :text="t('romSources.already-in-library')"
                  />
                </div>
                <template v-if="downloadOf(r)">
                  <RProgressLinear
                    v-if="isActive(downloadOf(r))"
                    class="r-rss__progress"
                    :model-value="percent(downloadOf(r)!)"
                    :indeterminate="downloadOf(r)!.status !== 'downloading'"
                  />
                  <span
                    class="r-rss__status"
                    :data-status="downloadOf(r)!.status"
                  >
                    {{ statusText(downloadOf(r)!) }}
                  </span>
                </template>
              </div>
              <div class="r-rss__actions">
                <RButton
                  v-if="isActive(downloadOf(r))"
                  variant="text"
                  icon="mdi-close"
                  :tooltip="t('romSources.cancel-download')"
                  :aria-label="t('romSources.cancel-download')"
                  @click="cancel(downloadOf(r)!)"
                />
                <RButton
                  v-else
                  variant="outlined"
                  prepend-icon="mdi-download"
                  :disabled="r.in_library || downloadOf(r)?.status === 'done'"
                  :loading="starting === downloadKey(r.source_id, r.path)"
                  @click="start(r)"
                >
                  {{ t("romSources.download") }}
                </RButton>
              </div>
            </li>
          </ul>
        </template>
      </div>
    </template>
  </RDialog>
</template>

<style scoped>
.r-rss {
  display: flex;
  flex-direction: column;
  gap: var(--r-space-3, 12px);
  min-height: 240px;
}

.r-rss__form {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2, 8px);
  align-items: center;
}

.r-rss__query {
  flex: 2 1 240px;
}

.r-rss__platform {
  flex: 1 1 180px;
}

.r-rss__filters {
  display: flex;
  flex-wrap: wrap;
  gap: var(--r-space-2, 8px);
}

.r-rss__filter {
  flex: 1 1 220px;
}

.r-rss__warning {
  display: flex;
  gap: 6px;
  align-items: center;
  margin: 0;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-rss__loading {
  display: flex;
  justify-content: center;
  padding: var(--r-space-6, 24px);
}

.r-rss__results {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
  max-height: 60vh;
  overflow-y: auto;
}

.r-rss__row {
  display: flex;
  gap: var(--r-space-3, 12px);
  align-items: center;
  padding: 10px 12px;
  border-radius: var(--r-radius-md, 8px);
  background: var(--r-color-surface);
}

.r-rss__info {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.r-rss__title {
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-rss__file {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-xs, 12px);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-rss__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.r-rss__progress {
  margin-top: 4px;
}

.r-rss__status {
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-xs, 12px);
}

.r-rss__status[data-status="failed"] {
  color: var(--r-color-danger);
}

.r-rss__status[data-status="done"] {
  color: var(--r-color-success);
}

.r-rss__actions {
  flex: none;
}
</style>
