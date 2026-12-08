import api from "@/services/api";

export interface RomSource {
  id: string;
  platform_fs_slug: string;
  platform_id: number | null;
  platform_name: string | null;
  item_id: string;
  file_filter: string;
  archive: string;
  url: string;
}

export interface RomSources {
  sources: RomSource[];
  ia_login_configured: boolean;
}

export interface AddRomSourceResponse {
  source: RomSource;
  file_count: number;
}

export interface SourceResult {
  source_id: string;
  platform_id: number;
  platform_name: string;
  item_id: string;
  path: string;
  file_name: string;
  title: string;
  size: number;
  restricted: boolean;
  regions: string[];
  languages: string[];
  tags: string[];
  score: number;
  in_library: boolean;
}

export interface SourceSearch {
  results: SourceResult[];
  failed_sources: string[];
  has_sources: boolean;
}

export type DownloadStatus =
  | "queued"
  | "downloading"
  | "verifying"
  | "moving"
  | "done"
  | "failed"
  | "cancelled";

export interface SourceDownload {
  id: string;
  platform_id: number;
  source_id: string;
  item_id: string;
  path: string;
  file_name: string;
  title: string;
  size: number;
  downloaded: number;
  speed: number;
  status: DownloadStatus;
  error: string | null;
  scan_queued: boolean;
  created_at: string;
}

export const ACTIVE_DOWNLOAD_STATUSES: readonly DownloadStatus[] = [
  "queued",
  "downloading",
  "verifying",
  "moving",
];

export const DOWNLOAD_SOCKET_EVENT = "rom_sources:download";

async function getSources() {
  return api.get<RomSources>("/rom-sources");
}

async function addSource(payload: {
  platform_id: number;
  link: string;
  file_filter: string;
}) {
  return api.post<AddRomSourceResponse>("/rom-sources", payload);
}

async function deleteSource(sourceId: string) {
  return api.delete(`/rom-sources/${sourceId}`);
}

async function getAvailablePlatforms() {
  return api.get<number[]>("/rom-sources/available");
}

async function search(q: string, platformId: number | null) {
  return api.get<SourceSearch>("/rom-sources/search", {
    params: { q, platform_id: platformId ?? undefined },
  });
}

async function startDownload(sourceId: string, path: string) {
  return api.post<SourceDownload>("/rom-sources/downloads", {
    source_id: sourceId,
    path,
  });
}

async function getDownloads() {
  return api.get<SourceDownload[]>("/rom-sources/downloads");
}

async function cancelDownload(downloadId: string) {
  return api.delete(`/rom-sources/downloads/${downloadId}`);
}

export default {
  getSources,
  addSource,
  deleteSource,
  getAvailablePlatforms,
  search,
  startDownload,
  getDownloads,
  cancelDownload,
};
