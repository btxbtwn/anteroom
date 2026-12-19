import type { ListingPhoto, PhotoUploadResult } from "./api/types";
import type { PhotoFolderGroup } from "./photoDrop";
import { listingTitleForFolder } from "./photoDrop";
import { joinLabels, splitLabels } from "./components/itemLabels";
import { notesWithMeasurements, typedMeasurements, type Garment } from "./components/garmentMeasurements";
import { mapWithConcurrency } from "./lib/concurrency";

export interface BulkUploadDefaults {
  cog: string;
  labels: string;
}

/** Clockwise, as the rotate route takes it; -90 turns the photo left. */
export type PhotoRotation = 90 | -90 | 180;

/** Quarter turns clockwise, as the bulk upload window counts them, to what the server rotates by. */
export function rotationForTurns(turns: number): PhotoRotation | null {
  const quarter = ((turns % 4) + 4) % 4;
  if (quarter === 1) return 90;
  if (quarter === 2) return 180;
  if (quarter === 3) return -90;
  return null;
}

/** One folder's photos plus what the seller typed for that item alone. */
export interface BulkUploadItem extends PhotoFolderGroup {
  /** Photos turned in the bulk upload window; applied once each one is saved. */
  rotations?: Map<File, PhotoRotation>;
  sku?: string;
  /**
   * The clothing size on the item's tag, typed or read from its photos. Saved as Item
   * Details `size`, which generation keeps as General Size. Not the shipping package size.
   */
  size?: string;
  garment?: Garment;
  measurements?: Record<string, string>;
  /**
   * Optional per-item label override. When defined (including ""), replaces
   * `defaults.labels` for this draft. When undefined, inherits `defaults.labels`.
   */
  labels?: string;
}

interface BulkUploadApi {
  create: (body: { title: string; notes?: string }) => Promise<{ id: string }>;
  uploadPhotos: (convId: string, files: File[]) => Promise<PhotoUploadResult>;
  rotatePhoto: (convId: string, photoId: string, degrees: PhotoRotation) => Promise<ListingPhoto>;
  photos: (convId: string) => Promise<ListingPhoto[]>;
}

export interface BulkListingUploadResult {
  /** Null when the folder's draft could not be created; its error says so. */
  convId: string | null;
  folder: string | null;
  count: number;
  errors: string[];
}

/** Build the same Item Details note fields used by an individually edited draft. */
export function bulkListingNotes(defaults: BulkUploadDefaults, item: Omit<BulkUploadItem, "files" | "folder"> = {}): string | undefined {
  const cog = defaults.cog.trim();
  const rawLabels = item.labels !== undefined ? item.labels : defaults.labels;
  const vendooLabels = joinLabels(splitLabels(rawLabels));
  const sku = item.sku?.trim();
  const size = item.size?.trim();
  const notes = {
    ...(cog || vendooLabels ? { cog, vendooLabels } : {}),
    ...(sku ? { sku } : {}),
    // "0" is a size; only a blank Size is left out.
    ...(size ? { size } : {}),
  };
  const shared = Object.keys(notes).length ? JSON.stringify(notes) : undefined;
  const { garment, measurements = {} } = item;
  if (!garment || !Object.keys(typedMeasurements(garment, measurements)).length) return shared;
  return notesWithMeasurements(shared, garment, measurements);
}

export interface BulkUploadOptions {
  /** Called once a folder's draft/photos/rotations are done, before slower folders finish. */
  onListing?: (listing: BulkListingUploadResult) => void;
}

/** Create each draft with its details already attached, then add its photos. */
export async function createBulkPhotoListings(
  items: BulkUploadItem[],
  defaults: BulkUploadDefaults,
  conversations: BulkUploadApi,
  options: BulkUploadOptions = {},
): Promise<BulkListingUploadResult[]> {
  const finish = (result: BulkListingUploadResult) => {
    options.onListing?.(result);
    return result;
  };
  return mapWithConcurrency(items, 4, async (item) => {
    const notes = bulkListingNotes(defaults, item);
    let conv: { id: string };
    try {
      conv = await conversations.create({
        title: listingTitleForFolder(item.folder),
        ...(notes ? { notes } : {}),
      });
    } catch (err) {
      // Like a refused upload below, one failed create must not abandon the
      // drafts already started or the folders after it.
      // The draft may exist anyway when only the reply was lost, so ask the
      // seller to check before adding the folder again.
      const message = (err instanceof Error ? err.message : "Create failed").replace(/\.+$/, "");
      return finish({
        convId: null,
        folder: item.folder,
        count: 0,
        errors: [`${item.folder || "New Listing"}: ${message}. Its draft may not have been started; check your drafts before adding that folder again.`],
      });
    }
    let result: PhotoUploadResult;
    try {
      result = await conversations.uploadPhotos(conv.id, item.files);
    } catch (err) {
      // One refused folder (over 20 photos, or every file unreadable) must not
      // stop the folders after it or hide the drafts already started. Hosted
      // uploads can still have saved some photos before the failure.
      const message = err instanceof Error ? err.message : "Upload failed";
      const saved = await conversations.photos(conv.id).then((photos) => photos.length, () => null);
      // An unreadable draft may still hold photos: say so rather than call it empty.
      const unknown = saved === null ? " Anteroom couldn't check which of its photos were saved; open the draft to check." : "";
      return finish({ convId: conv.id, folder: item.folder, count: saved ?? 0, errors: [`${item.folder || "New Listing"}: ${message}${unknown}`] });
    }
    const errors = result.errors || [];
    // A file that failed to upload is missing from the result, so match by name.
    const sourceFiles = new Map(item.files.map(file => [file.name, file] as const));
    for (const file of item.files) {
      if (file.webkitRelativePath) sourceFiles.set(file.webkitRelativePath, file);
    }
    const rotations = result.photos.flatMap((photo) => {
      // Directory uploads can retain their relative path in the multipart
      // filename. Each item is one folder; match its File.name basenames.
      const name = photo.original_filename.split(/[\\/]/).pop() || photo.original_filename;
      const source = sourceFiles.get(photo.original_filename) ?? sourceFiles.get(name);
      const degrees = source && item.rotations?.get(source);
      return degrees ? [{ photo, degrees }] : [];
    });
    const rotationErrors = await mapWithConcurrency(rotations, 4, async ({ photo, degrees }) => {
      try {
        await conversations.rotatePhoto(conv.id, photo.id, degrees);
        return null;
      } catch (err) {
        return `${photo.original_filename}: ${err instanceof Error ? err.message : "Rotate failed"}`;
      }
    });
    for (const error of rotationErrors) if (error) errors.push(error);
    return finish({
      convId: conv.id,
      folder: item.folder,
      count: result.count,
      errors,
    });
  });
}
