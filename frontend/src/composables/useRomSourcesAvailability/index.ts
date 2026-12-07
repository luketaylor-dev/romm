// Which platforms have ROM sources, fetched once per session and shared.
import { ref } from "vue";
import romSourcesApi from "@/services/api/romSources";

const platformIds = ref<number[]>([]);
let loaded: Promise<void> | null = null;

function refresh(): Promise<void> {
  loaded = romSourcesApi
    .getAvailablePlatforms()
    .then(({ data }) => {
      platformIds.value = data;
    })
    .catch(() => {
      // No permission or no backend support: the button stays hidden.
      platformIds.value = [];
    });
  return loaded;
}

export function useRomSourcesAvailability() {
  if (!loaded) void refresh();
  return { platformIds, refresh };
}
