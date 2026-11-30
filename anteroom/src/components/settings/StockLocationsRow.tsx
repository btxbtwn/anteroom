import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { StockLocation, StockLocations } from "../../api/types";
import { Button } from "../ui/button";
import { Input } from "../ui/input";
import { Spinner } from "../ui/spinner";
import { SettingsNote, SettingsRow } from "./SettingsLayout";

export const STOCK_LOCATIONS_QUERY_KEY = ["stock-locations"];

const validZip = (zip: string) => /^\d{5}$/.test(zip);

function LocationFields({
  label, name, zip, onName, onZip,
}: { label: string; name: string; zip: string; onName: (value: string) => void; onZip: (value: string) => void }) {
  return (
    <>
      <Input
        size="sm"
        className="w-40"
        maxLength={80}
        placeholder="Name"
        aria-label={`${label} name`}
        value={name}
        onChange={(event) => onName(event.target.value)}
      />
      <Input
        size="sm"
        className="w-24"
        inputMode="numeric"
        maxLength={5}
        placeholder="ZIP"
        aria-label={`${label} ZIP`}
        aria-invalid={zip !== "" && !validZip(zip) ? true : undefined}
        value={zip}
        onChange={(event) => onZip(event.target.value.trim())}
      />
    </>
  );
}

function SavedLocation({ location, busy, onSave, onRemove }: {
  location: StockLocation;
  busy: boolean;
  onSave: (body: { name: string; postal_code: string }) => void;
  onRemove: () => void;
}) {
  const [name, setName] = useState(location.name);
  const [zip, setZip] = useState(location.postal_code);
  const changed = name.trim() !== location.name || zip !== location.postal_code;
  return (
    <li className="flex flex-wrap items-center gap-2">
      <LocationFields label={location.name} name={name} zip={zip} onName={setName} onZip={setZip} />
      <span className="text-xs text-muted-foreground">{location.items === 1 ? "1 item" : `${location.items} items`}</span>
      {changed ? (
        <Button size="sm" disabled={busy || !name.trim() || !validZip(zip)} onClick={() => onSave({ name: name.trim(), postal_code: zip })}>
          Save
        </Button>
      ) : null}
      <Button size="sm" variant="ghost" disabled={busy} aria-label={`Remove ${location.name}`} onClick={onRemove}>
        Remove
      </Button>
    </li>
  );
}

/** Where the seller keeps stock. An item's location decides its ship-from over the saved ZIP. */
export function StockLocationsRow() {
  const queryClient = useQueryClient();
  const { data, error, isPending } = useQuery({ queryKey: STOCK_LOCATIONS_QUERY_KEY, queryFn: api.stockLocations.list });
  const [name, setName] = useState("");
  const [zip, setZip] = useState("");
  const store = (payload: StockLocations) => {
    queryClient.setQueryData(STOCK_LOCATIONS_QUERY_KEY, payload);
    void queryClient.invalidateQueries({ queryKey: ["conversation"] });
  };
  const add = useMutation({
    mutationFn: () => api.stockLocations.create({ name: name.trim(), postal_code: zip }),
    onSuccess: (payload) => {
      store(payload);
      setName("");
      setZip("");
    },
  });
  const save = useMutation({
    mutationFn: ({ id, body }: { id: string; body: { name: string; postal_code: string } }) => api.stockLocations.update(id, body),
    onSuccess: store,
  });
  const remove = useMutation({ mutationFn: (id: string) => api.stockLocations.remove(id), onSuccess: store });
  const failure = add.error || save.error || remove.error;
  const locations = data?.locations ?? [];
  const busy = add.isPending || save.isPending || remove.isPending;

  return (
    <SettingsRow
      id="stock-locations"
      title="Stock locations"
      description="Places you keep stock. An item with a location ships from that ZIP instead of the one above. With two or more, each item needs a location before it can be listed."
    >
      {isPending ? (
        <SettingsNote className="flex items-center gap-1.5"><Spinner size="xs" tone="muted" />Loading locations</SettingsNote>
      ) : error ? (
        <SettingsNote tone="error">{(error as Error).message || "Could not load the locations"}</SettingsNote>
      ) : (
        <div className="flex flex-col gap-2">
          {locations.length ? (
            <ul className="flex flex-col gap-2">
              {locations.map((location) => (
                <SavedLocation
                  key={`${location.id}:${location.name}:${location.postal_code}`}
                  location={location}
                  busy={busy}
                  onSave={(body) => save.mutate({ id: location.id, body })}
                  onRemove={() => remove.mutate(location.id)}
                />
              ))}
            </ul>
          ) : null}
          <div className="flex flex-wrap items-center gap-2">
            <LocationFields label="New location" name={name} zip={zip} onName={setName} onZip={setZip} />
            <Button size="sm" disabled={busy || !name.trim() || !validZip(zip)} onClick={() => add.mutate()}>
              {add.isPending ? <Spinner /> : null}
              Add location
            </Button>
          </div>
        </div>
      )}
      {failure ? <SettingsNote tone="error">{(failure as Error).message}</SettingsNote> : null}
    </SettingsRow>
  );
}
