import { keepPreviousData, useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { api } from "../../api/client";
import type { SellerEmailPreferences, SellerEmailPreviewInput, SellerPushPreferences } from "../../api/contract.gen";
import { useWorkspaceRuntime } from "../../app/runtime";
import { Button } from "../ui/button";
import { Switch } from "../ui/switch";
import { SettingsNote, SettingsRow, SettingsSection, SettingsSelect } from "./SettingsLayout";

type EmailExample = NonNullable<SellerEmailPreviewInput["example"]>;
type Mode = NonNullable<SellerEmailPreferences["kinds"]>[string];

const categories = [
  { value: "item_sold", label: "Item sold" },
  { value: "still_listed", label: "Sold item still listed" },
  { value: "expired_session", label: "Marketplace needs to reconnect" },
  { value: "relist_gap", label: "Auto-Relist needs attention" },
  { value: "scheduled_waiting", label: "Scheduled listing waiting for Chrome" },
  { value: "daily_digest", label: "Daily listing summary" },
  { value: "weekly_review", label: "Weekly business review" },
] as const;

const deliveryModes = [
  { value: "off", label: "Off" },
  { value: "instant", label: "Instant" },
  { value: "daily", label: "Daily digest" },
] as const;
const summaryModes = deliveryModes.filter(({ value }) => value !== "instant");
const weeklyModes = [{ value: "off", label: "Off" }, { value: "weekly", label: "Weekly" }] as const;
const formats = [{ value: "html", label: "HTML" }, { value: "plain", label: "Plain text" }] as const;
const content = [
  { key: "include_sku", label: "SKU and bin" },
  { key: "include_prices", label: "Prices and estimated profit" },
  { key: "include_marketplace_status", label: "Marketplace status" },
] as const;
const hourFormat = new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit", timeZone: "UTC" });
const localTimezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
const digestHours = Array.from({ length: 24 }, (_, hour) => ({
  value: String(hour), label: hourFormat.format(new Date(Date.UTC(2026, 0, 1, hour))),
}));
const weekdayOptions = [
  "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
].map((label, value) => ({ value: String(value), label }));

const pushCategories = [
  { value: "item_sold", label: "Item sold and post-sale result" },
  { value: "still_listed", label: "Sold item still listed" },
  { value: "expired_session", label: "Marketplace needs to reconnect" },
  { value: "relist_gap", label: "Auto-Relist needs attention" },
  { value: "failed_job", label: "Failed listing job" },
  { value: "pending_approval", label: "Approval waiting" },
  { value: "price_floor_hit", label: "Listing at offer floor" },
  { value: "return_review", label: "Return needs restock" },
  { value: "buyer_offer", label: "New buyer offer" },
  { value: "buyer_message", label: "New buyer message" },
] as const;


export function NotificationsSettings({ hosted }: { hosted: boolean }) {
  const { account } = useWorkspaceRuntime();
  const cache = useQueryClient();
  const key = ["seller-email-settings", account?.id];
  const [draft, setDraft] = useState<SellerEmailPreferences | null>(null);
  const [example, setExample] = useState<EmailExample>("item_sold");
  const settings = useQuery({
    queryKey: key, queryFn: ({ signal }) => api.sellerEmail.settings(signal), enabled: hosted,
  });
  const values = draft ?? settings.data?.preferences ?? {};
  const appearance = {
    format: values.format,
    include_sku: values.include_sku,
    include_prices: values.include_prices,
    include_marketplace_status: values.include_marketplace_status,
  };
  const body = { preferences: appearance, example };
  const preview = useQuery({
    queryKey: ["seller-email-preview", account?.id, body],
    queryFn: ({ signal }) => api.sellerEmail.preview(body, signal),
    enabled: hosted && Boolean(settings.data),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const save = useMutation({
    mutationFn: api.sellerEmail.save,
    onSuccess: (result, submitted) => {
      cache.setQueryData(key, result);
      setDraft((current) => current === submitted ? null : current);
    },
  });
  const send = useMutation({ mutationFn: api.sellerEmail.sendTest });
  const update = (patch: Partial<SellerEmailPreferences>) =>
    setDraft({ ...values, timezone: values.timezone ?? localTimezone, ...patch });
  const pushKey = ["seller-push-settings", account?.id];
  const [pushDraft, setPushDraft] = useState<SellerPushPreferences | null>(null);
  const pushSettings = useQuery({
    queryKey: pushKey, queryFn: ({ signal }) => api.sellerPush.settings(signal), enabled: hosted,
  });
  const pushValues = pushDraft ?? pushSettings.data?.preferences ?? {};
  const savePush = useMutation({
    mutationFn: api.sellerPush.save,
    onSuccess: (result, submitted) => {
      cache.setQueryData(pushKey, result);
      setPushDraft((current) => current === submitted ? null : current);
    },
  });
  const testPush = useMutation({ mutationFn: () => api.sellerPush.sendTest() });
  const updatePush = (patch: Partial<SellerPushPreferences>) =>
    setPushDraft({ ...pushValues, ...patch });

  if (!hosted) return (
    <>
      <SettingsSection id="seller-email-alerts" title="Seller email alerts">
        <SettingsRow title="Email alerts are available for hosted accounts." />
      </SettingsSection>
      <SettingsSection id="seller-push-notifications" title="iPhone push notifications">
        <SettingsRow title="Push notifications are available for hosted accounts." />
      </SettingsSection>
    </>
  );
  if (!settings.data) return (
    <SettingsSection id="seller-email-alerts" title="Seller email alerts">
      <SettingsRow title="Email preferences" status={
        <SettingsNote tone={settings.error ? "error" : "muted"}>{settings.error?.message ?? "Reading email preferences…"}</SettingsNote>
      } />
    </SettingsSection>
  );

  return (
    <>
      <SettingsSection id="seller-email-alerts" title="Seller email alerts">
        <SettingsRow
          title="Email alerts"
          description={settings.data.recipient ? `Emails go to ${settings.data.recipient}.` : "Verify your account email to receive alerts."}
          inlineControl
          control={<Switch size="sm" aria-label="Email alerts" checked={values.enabled ?? false}
            onCheckedChange={(enabled) => update({ enabled })} />}
        />
        {categories.map(({ value, label }) => (
          <SettingsRow key={value} title={label} control={
            <SettingsSelect<Mode> aria-label={`${label} delivery`} value={values.kinds?.[value] ?? "off"}
              options={value === "daily_digest" ? summaryModes : value === "weekly_review" ? weeklyModes : deliveryModes}
              onChange={(mode) => update({ kinds: { ...values.kinds, [value]: mode } })} />
          } />
        ))}
        {values.kinds?.weekly_review === "weekly" ? (
          <SettingsRow title="Weekly review day" description="Uses the digest time and timezone below." control={
            <SettingsSelect aria-label="Weekly review day" value={String(values.weekly_review_day ?? 0)} options={weekdayOptions}
              onChange={(day) => update({ weekly_review_day: Number(day) })} />
          } />
        ) : null}
        <SettingsRow title="Digest time" description={values.timezone ?? localTimezone} control={
          <SettingsSelect aria-label="Digest time" value={String(values.digest_hour ?? 8)} options={digestHours}
            onChange={(hour) => update({ digest_hour: Number(hour) })} />
        } />
      </SettingsSection>

      <SettingsSection title="Email appearance">
        <SettingsRow title="Format" control={
          <SettingsSelect aria-label="Email format" value={values.format ?? "html"} options={formats}
            onChange={(format) => update({ format })} />
        } />
        {content.map(({ key: field, label }) => (
          <SettingsRow key={field} title={label} inlineControl control={
            <Switch size="sm" aria-label={label} checked={values[field] ?? false}
              onCheckedChange={(include) => update({ [field]: include })} />
          } />
        ))}
        <div className="flex min-h-12 items-center justify-end gap-3 px-3 py-3 sm:px-4">
          {save.error ? <SettingsNote tone="error" className="mr-auto">{save.error.message}</SettingsNote>
            : save.isSuccess && !draft ? <SettingsNote tone="success" role="status" className="mr-auto">Preferences saved.</SettingsNote> : null}
          <Button size="sm" disabled={!draft || save.isPending} onClick={() => draft && save.mutate(draft)}>
            {save.isPending ? "Saving…" : "Save preferences"}
          </Button>
        </div>
      </SettingsSection>

      <SettingsSection title="Email preview">
        <SettingsRow title="Example email" control={
          <SettingsSelect<EmailExample> aria-label="Example email" value={example} options={categories} onChange={setExample} />
        }>
          <div aria-busy={preview.isFetching} className="overflow-hidden rounded-lg border border-border">
            {preview.data?.html ? (
              <iframe title="Email preview" srcDoc={preview.data.html} sandbox="" tabIndex={-1}
                className="h-128 w-full pointer-events-none" />
            ) : preview.data ? (
              <pre className="whitespace-pre-wrap p-4 text-xs text-foreground">{preview.data.text}</pre>
            ) : null}
          </div>
          {preview.error ? <SettingsNote tone="error">{preview.error.message}</SettingsNote>
            : preview.isFetching ? <SettingsNote role="status">Updating preview…</SettingsNote> : null}
        </SettingsRow>
        <SettingsRow title="Test email" description="Send this example to your verified account email." control={
          <Button size="sm" variant="outline" disabled={!settings.data.sending_available || send.isPending}
            onClick={() => send.mutate(body)}>
            {send.isPending ? "Sending…" : "Send test email"}
          </Button>
        } status={send.error ? <SettingsNote tone="error">{send.error.message}</SettingsNote>
          : send.isSuccess ? <SettingsNote tone="success" role="status">Test email sent.</SettingsNote>
            : !settings.data.sending_available ? <SettingsNote>Sending is unavailable for this account.</SettingsNote> : null} />
      </SettingsSection>
      {!pushSettings.data ? (
        <SettingsSection id="seller-push-notifications" title="iPhone push notifications">
          <SettingsRow title="Push preferences" status={
            <SettingsNote tone={pushSettings.error ? "error" : "muted"}>
              {pushSettings.error?.message ?? "Reading push preferences…"}
            </SettingsNote>
          } />
        </SettingsSection>
      ) : (
        <>
          <SettingsSection id="seller-push-notifications" title="iPhone push notifications">
            <SettingsRow
              title="Push notifications"
              description={pushSettings.data.device_count > 0
                ? `${pushSettings.data.device_count} registered iPhone${pushSettings.data.device_count === 1 ? "" : "s"}.`
                : "Enable push, then open Anteroom on your iPhone and allow notifications to register it."}
              inlineControl
              control={<Switch size="sm" aria-label="Push notifications" checked={pushValues.enabled ?? false}
                onCheckedChange={(enabled) => updatePush({ enabled })} />}
            />
            {pushCategories.map(({ value, label }) => (
              <SettingsRow key={value} title={label} inlineControl control={
                <Switch size="sm" aria-label={label} checked={pushValues.kinds?.[value] ?? false}
                  onCheckedChange={(checked) => updatePush({ kinds: { ...pushValues.kinds, [value]: checked } })} />
              } />
            ))}
            <div className="flex min-h-12 items-center justify-end gap-3 px-3 py-3 sm:px-4">
              {savePush.error ? (
                <SettingsNote tone="error" className="mr-auto">{savePush.error.message}</SettingsNote>
              ) : savePush.isSuccess && !pushDraft ? (
                <SettingsNote tone="success" role="status" className="mr-auto">Push preferences saved.</SettingsNote>
              ) : null}
              <Button size="sm" disabled={!pushDraft || savePush.isPending}
                onClick={() => pushDraft && savePush.mutate(pushDraft)}>
                {savePush.isPending ? "Saving…" : "Save push preferences"}
              </Button>
            </div>
          </SettingsSection>
          <SettingsSection title="Push test">
            <SettingsRow
              title="Test notification"
              description={pushSettings.data.device_count > 0
                ? "Send a test push to your registered iPhone."
                : "Register an iPhone in the app before sending a test."}
              control={
                <Button size="sm" variant="outline"
                  disabled={!pushSettings.data.sending_available || pushSettings.data.device_count === 0 || testPush.isPending}
                  onClick={() => testPush.mutate()}>
                  {testPush.isPending ? "Sending…" : "Send test push"}
                </Button>
              }
              status={testPush.error ? <SettingsNote tone="error">{testPush.error.message}</SettingsNote>
                : testPush.isSuccess ? <SettingsNote tone="success" role="status">Test push accepted by Apple.</SettingsNote>
                  : !pushSettings.data.sending_available ? (
                    <SettingsNote>Push sending is unavailable for this account.</SettingsNote>
                  ) : null}
            />
          </SettingsSection>
        </>
      )}
    </>
  );
}
