import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import { settingsUiQuery } from "../../api/pageQueries";
import { Switch } from "../ui/switch";
import { SettingsNote, SettingsRow, SettingsSection } from "./SettingsLayout";

export function ExperimentalSettings() {
  const client = useQueryClient();
  const prefs = useQuery(settingsUiQuery);
  const save = useMutation({
    mutationFn: api.settings.setUi,
    onSuccess: (result) => {
      client.setQueryData(["settings-ui"], result);
    },
  });

  return (
    <SettingsSection id="experimental" title="Experimental">
      <SettingsRow
        id="jev-field-review"
        title="Check draft fields with Jev"
        description="After generation, Jev checks selected garment details against the photo notes and corrects clear mistakes. Uses managed AI or your connected OpenRouter account."
        control={
          <Switch
            aria-label="Check draft fields with Jev"
            checked={prefs.data?.jev_field_review ?? false}
            disabled={prefs.isPending || prefs.isError || save.isPending}
            onCheckedChange={value => save.mutate({ jev_field_review: value })}
          />
        }
      >
        {prefs.error || (save.error && save.variables?.jev_field_review !== undefined) ? <SettingsNote tone="error">{prefs.error?.message || save.error?.message}</SettingsNote> : null}
      </SettingsRow>
    </SettingsSection>
  );
}
