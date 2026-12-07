<script setup lang="ts">
// Offers a search of the ROM sources for the gallery's current search term,
// on the platforms that have sources.
import type { Emitter } from "mitt";
import { storeToRefs } from "pinia";
import { computed, inject } from "vue";
import { useI18n } from "vue-i18n";
import { useCan } from "@/composables/useCan";
import { useRomSourcesAvailability } from "@/composables/useRomSourcesAvailability";
import { RButton } from "@/lib";
import storeGalleryFilter from "@/stores/galleryFilter";
import storeGalleryRoms from "@/stores/galleryRoms";
import type { Events } from "@/types/emitter";

interface Props {
  variant?: "toolbar" | "empty";
}

const props = withDefaults(defineProps<Props>(), { variant: "toolbar" });

const { t } = useI18n();
const emitter = inject<Emitter<Events>>("emitter");
const canUpload = useCan("rom.upload");
const { platformIds } = useRomSourcesAvailability();
const galleryFilter = storeGalleryFilter();
const galleryRoms = storeGalleryRoms();
const { searchTerm } = storeToRefs(galleryFilter);
const { currentPlatform, currentSearch } = storeToRefs(galleryRoms);

const query = computed(() => (searchTerm.value ?? "").trim());

const visible = computed(() => {
  if (!canUpload.value || query.value.length < 2) return false;
  if (currentPlatform.value) {
    return platformIds.value.includes(currentPlatform.value.id);
  }
  return currentSearch.value && platformIds.value.length > 0;
});

function open() {
  emitter?.emit("showSearchSourcesDialog", {
    query: query.value,
    platformId: currentPlatform.value?.id ?? null,
  });
}
</script>

<template>
  <RButton
    v-if="visible && props.variant === 'toolbar'"
    variant="text"
    size="small"
    prepend-icon="mdi-cloud-search-outline"
    :tooltip="t('romSources.not-what-you-want')"
    @click="open"
  >
    {{ t("romSources.search-sources") }}
  </RButton>
  <RButton
    v-else-if="visible"
    variant="flat"
    color="primary"
    prepend-icon="mdi-cloud-search-outline"
    @click="open"
  >
    {{ t("romSources.not-what-you-want") }} {{ t("romSources.search-sources") }}
  </RButton>
</template>
