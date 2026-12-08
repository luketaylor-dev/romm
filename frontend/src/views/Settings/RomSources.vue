<script setup lang="ts">
// Admin page for ROM sources: archive.org items tied to a platform, whose
// files users can search and download from the gallery.
import { storeToRefs } from "pinia";
import { computed, ref } from "vue";
import { useI18n } from "vue-i18n";
import SettingsSection from "@/components/Settings/SettingsSection.vue";
import PlatformSelect from "@/components/shared/PlatformSelect.vue";
import { useConfirm } from "@/composables/useConfirm";
import { useFetchState } from "@/composables/useFetchState";
import { useRomSourcesAvailability } from "@/composables/useRomSourcesAvailability";
import { useSnackbar } from "@/composables/useSnackbar";
import {
  RAlert,
  RButton,
  REmptyState,
  RForm,
  RSpinner,
  RTag,
  RTextField,
} from "@/lib";
import romSourcesApi, {
  type RomSource,
  type RomSources,
} from "@/services/api/romSources";
import storePlatforms from "@/stores/platforms";

const { t } = useI18n();
const snackbar = useSnackbar();
const confirm = useConfirm();
const { refresh: refreshAvailability } = useRomSourcesAvailability();
const { allPlatforms } = storeToRefs(storePlatforms());

const { state, isLoading, execute } = useFetchState<RomSources | null>(
  async () => (await romSourcesApi.getSources()).data,
  null,
);

const platformId = ref<number | null>(null);
const link = ref("");
const fileFilter = ref("");
const adding = ref(false);

const canAdd = computed(
  () => platformId.value != null && link.value.trim().length > 0,
);

function errorText(e: unknown): string {
  const detail = (e as { response?: { data?: { detail?: unknown } } })?.response
    ?.data?.detail;
  return typeof detail === "string"
    ? detail
    : String((e as Error)?.message ?? e);
}

async function add() {
  if (!canAdd.value || platformId.value == null) return;
  adding.value = true;
  try {
    const { data } = await romSourcesApi.addSource({
      platform_id: platformId.value,
      link: link.value.trim(),
      file_filter: fileFilter.value.trim(),
    });
    snackbar.success(
      t("romSources.added-source", {
        item: data.source.item_id,
        count: data.file_count,
      }),
    );
    link.value = "";
    fileFilter.value = "";
    await execute();
    void refreshAvailability();
  } catch (e) {
    snackbar.error(errorText(e));
  } finally {
    adding.value = false;
  }
}

async function remove(source: RomSource) {
  const ok = await confirm({
    title: t("romSources.delete-source"),
    body: t("romSources.remove-confirm", { item: source.item_id }),
    confirmText: t("romSources.delete-source"),
    tone: "danger",
  });
  if (!ok) return;
  try {
    await romSourcesApi.deleteSource(source.id);
    await execute();
    void refreshAvailability();
  } catch (e) {
    snackbar.error(errorText(e));
  }
}
</script>

<template>
  <div class="r-section-stack">
    <RAlert v-if="state" :type="state.ia_login_configured ? 'info' : 'warning'">
      {{
        state.ia_login_configured
          ? t("romSources.ia-login-configured")
          : t("romSources.ia-login-missing")
      }}
    </RAlert>

    <SettingsSection :title="t('romSources.add-source')" icon="mdi-plus">
      <p class="r-rs__desc">{{ t("romSources.add-source-desc") }}</p>
      <RForm class="r-rs__form" @submit="add">
        <PlatformSelect
          v-model="platformId"
          :items="allPlatforms"
          :label="t('common.platform')"
          :placeholder="t('common.platform')"
          prefix-label="stacked"
        />
        <RTextField
          v-model="link"
          :placeholder="'https://archive.org/details/...'"
          prefix-label="stacked"
        >
          <template #prefix-label>{{ t("romSources.ia-link") }}</template>
        </RTextField>
        <RTextField
          v-model="fileFilter"
          :placeholder="t('romSources.file-filter-placeholder')"
          prefix-label="stacked"
        >
          <template #prefix-label>{{ t("romSources.file-filter") }}</template>
        </RTextField>
        <div class="r-rs__submit">
          <RButton
            variant="flat"
            color="primary"
            type="submit"
            prepend-icon="mdi-plus"
            :loading="adding"
            :disabled="!canAdd || adding"
          >
            {{ t("common.add") }}
          </RButton>
        </div>
      </RForm>
    </SettingsSection>

    <SettingsSection
      :title="t('romSources.rom-sources')"
      icon="mdi-cloud-download-outline"
    >
      <div v-if="isLoading && !state" class="r-rs__loading"><RSpinner /></div>
      <REmptyState
        v-else-if="!state?.sources.length"
        icon="mdi-cloud-off-outline"
        :title="t('romSources.no-sources-configured')"
      />
      <ul v-else class="r-rs__list">
        <li v-for="source in state.sources" :key="source.id" class="r-rs__row">
          <div class="r-rs__info">
            <a
              class="r-rs__item"
              :href="source.url"
              target="_blank"
              rel="noopener noreferrer"
            >
              {{ source.item_id }}
            </a>
            <div class="r-rs__tags">
              <RTag
                size="x-small"
                :tone="source.platform_id ? 'neutral' : 'danger'"
                :text="source.platform_name ?? source.platform_fs_slug"
              />
              <RTag
                v-if="source.archive"
                size="x-small"
                tone="plain"
                prepend-icon="mdi-folder-zip-outline"
                :text="source.archive.split('/').pop() ?? source.archive"
              />
              <RTag
                v-if="source.file_filter"
                size="x-small"
                tone="plain"
                prepend-icon="mdi-filter-outline"
                :text="source.file_filter"
              />
            </div>
          </div>
          <RButton
            variant="text"
            icon="mdi-delete-outline"
            :tooltip="t('romSources.delete-source')"
            :aria-label="t('romSources.delete-source')"
            @click="remove(source)"
          />
        </li>
      </ul>
    </SettingsSection>
  </div>
</template>

<style scoped>
.r-rs__desc {
  margin: 0;
  padding: 16px 16px 0;
  line-height: 1.5;
  color: var(--r-color-fg-muted);
  font-size: var(--r-font-size-sm);
}

.r-rs__form {
  padding: 16px;
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
  gap: var(--r-space-3);
  align-items: end;
}

.r-rs__submit {
  display: flex;
  justify-content: flex-end;
}

.r-rs__loading {
  display: flex;
  justify-content: center;
  padding: var(--r-space-6);
}

.r-rs__list {
  display: flex;
  flex-direction: column;
  gap: 2px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.r-rs__row {
  display: flex;
  gap: var(--r-space-3);
  align-items: center;
  padding: 10px 12px;
  border-radius: var(--r-radius-md);
  background: var(--r-color-surface);
}

.r-rs__info {
  display: flex;
  flex: 1;
  flex-direction: column;
  gap: 4px;
  min-width: 0;
}

.r-rs__item {
  color: var(--r-color-fg);
  font-weight: 600;
  text-decoration: none;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.r-rs__item:hover {
  text-decoration: underline;
}

.r-rs__tags {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}
</style>
