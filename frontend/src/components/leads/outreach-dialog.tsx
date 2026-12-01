"use client";

import { BookmarkPlus, Check, Copy, ExternalLink, Send, Sparkles } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { SelectField } from "@/components/ui/controls";
import { Field, Input, Textarea } from "@/components/ui/field";
import { Modal } from "@/components/ui/overlay";
import { useToast } from "@/components/ui/toast";
import {
  TemplateForm,
  canSave,
  draftFrom,
  toInput,
  type TemplateDraft,
} from "@/components/leads/template-editor";
import { Link } from "@/i18n/navigation";
import { DEFAULT_LOCALE, LOCALES, LOCALE_META, isAppLocale } from "@/i18n/routing";
import { useTimeAgo } from "@/lib/format";
import { OUTREACH_CHANNELS, availableChannels, defaultChannel } from "@/lib/outreach";
import { cn } from "@/lib/utils";
import {
  useCreateTemplate,
  useGenerateOutreach,
  useRecordSentOutreach,
  useTemplates,
  useTemplatize,
} from "@/services/hooks";
import type {
  Lead,
  OutreachChannel,
  OutreachLanguage,
  OutreachMessage,
  OutreachText,
  OutreachTone,
} from "@/services/types";

const TONES: OutreachTone[] = ["warm", "direct", "formal"];

/** On LinkedIn a stranger can only be sent a connection request with a short note. */
type LinkedInForm = "message" | "invite";
type Stage = "edit" | "confirm" | "template";

/** The template select's value for "no template: the AI writes the message". */
const AI_DRAFT = "ai";

/**
 * Personalised outreach (spec §1, step 11): draft, send, record.
 *
 * Sending happens in the user's own account. No network lets an app open a
 * conversation for someone, so the dialog does the rest: it copies the text,
 * opens the chat (ig.me, m.me) or the profile, and then asks whether the message
 * went out - which is the moment the lead becomes *contacted*.
 *
 * The draft is written in one of the interface's languages - the one the app is
 * open in, until the user picks another. Picking another translates the text
 * the user has now, edits included, rather than writing a new message.
 *
 * Or it is one of the team's templates, filled in for this lead: the team's own
 * words, with the name, place and a sentence about the person put in. The
 * default template is the one the dialog opens with. A message that worked can
 * be saved as a template - with this lead's details turned into placeholders,
 * which the user checks before it goes to everybody.
 */
export function OutreachDialog({ lead }: { lead: Lead }) {
  const t = useTranslations("outreach");
  const templates_ = useTranslations("templates");
  const common = useTranslations("common");
  const timeAgo = useTimeAgo();
  const { toast } = useToast();

  const available = availableChannels(lead);
  const channels = available.length ? available : OUTREACH_CHANNELS;

  const [open, setOpen] = useState(false);
  const [channel, setChannel] = useState<OutreachChannel>(() => defaultChannel(lead));
  const [tone, setTone] = useState<OutreachTone>("warm");
  const locale = useLocale();
  const appLocale = isAppLocale(locale) ? locale : DEFAULT_LOCALE;
  const [language, setLanguage] = useState<OutreachLanguage>(appLocale);
  const [templateId, setTemplateId] = useState<string | null>(null);
  const [templateDraft, setTemplateDraft] = useState<TemplateDraft | null>(null);
  const [form, setForm] = useState<LinkedInForm>("message");
  const [stage, setStage] = useState<Stage>("edit");
  // The words as the user leaves them: the draft is a starting point.
  const [subject, setSubject] = useState("");
  const [body, setBody] = useState("");
  const [inviteNote, setInviteNote] = useState("");

  const generate = useGenerateOutreach(lead.id);
  const record = useRecordSentOutreach(lead.id);
  const templates = useTemplates();
  const templatize = useTemplatize(lead.id);
  const createTemplate = useCreateTemplate();
  const draft = generate.data;

  const isInvite = channel === "linkedin_dm" && form === "invite";
  const text = isInvite ? inviteNote : body;
  const limit = isInvite ? draft?.inviteNoteMaxLength : draft?.maxLength;
  const tooLong = limit != null && text.length > limit;
  const recipient = draft?.recipient ?? null;
  const target = recipient?.chatUrl ?? recipient?.profileUrl ?? null;
  const lastSent = lead.outreach.at(-1);

  type Choice = {
    channel?: OutreachChannel;
    tone?: OutreachTone;
    language?: OutreachLanguage;
    /** null: no template, the AI writes the message. */
    templateId?: string | null;
  };

  const run = (next: Choice, translate?: OutreachText) => {
    setStage("edit");
    generate.mutate(
      { channel, tone, language, templateId, ...next, translate: translate ?? null },
      { onSuccess: (message: OutreachMessage) => fill(message) },
    );
  };

  const fill = (message: OutreachMessage) => {
    setSubject(message.subject ?? "");
    setBody(message.body);
    setInviteNote(message.inviteNote ?? "");
    // A template is filled in its own language; without the AI it stays in it.
    if (isAppLocale(message.language)) setLanguage(message.language);
  };

  const openDialog = () => {
    setOpen(true);
    // A draft is the point of opening this - do not make the user ask for it.
    if (draft) return;
    const initial = templateId ?? templates.data?.find((entry) => entry.isDefault)?.id ?? null;
    setTemplateId(initial);
    run({ templateId: initial });
  };

  const change = (next: Choice) => {
    if (next.channel) setChannel(next.channel);
    if (next.tone) setTone(next.tone);
    if (next.language) setLanguage(next.language);
    if (next.templateId !== undefined) setTemplateId(next.templateId);
    // A new language keeps the message: what is in the box now is translated.
    const current =
      next.language && draft && body.trim()
        ? { subject: subject || null, body, inviteNote: inviteNote || null }
        : undefined;
    run(next, current);
  };

  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      return true;
    } catch {
      toast({ title: t("copyFailed"), description: t("copyFailedBody"), tone: "warn" });
      return false;
    }
  };

  const send = async () => {
    if (!text.trim()) return;
    if (channel === "email" && recipient) {
      const query = new URLSearchParams({ subject, body }).toString().replace(/\+/g, "%20");
      window.location.href = `mailto:${recipient.address}?${query}`;
      setStage("confirm");
      return;
    }
    // The clipboard write starts while this page still has focus; the new tab
    // opens in the same click, so the browser does not treat it as a pop-up.
    const copied = copy(text);
    if (target) window.open(target, "_blank", "noopener,noreferrer");
    if (await copied) {
      toast({ title: t("copied"), description: target ? t("pasteHint") : undefined, tone: "good" });
    }
    setStage("confirm");
  };

  const markSent = () => {
    record.mutate(
      {
        channel,
        tone,
        language,
        subject: channel === "email" ? subject : null,
        body: text,
        recipient: recipient?.address ?? null,
        templateId: draft?.templateId ?? null,
      },
      {
        onSuccess: () => {
          toast({ title: t("recorded"), description: t("recordedBody"), tone: "good" });
          setOpen(false);
          setStage("edit");
        },
        onError: () => toast({ title: t("recordFailed"), tone: "warn" }),
      },
    );
  };

  const startTemplate = () => {
    setStage("template");
    setTemplateDraft(null);
    const current = {
      language,
      body,
      subject: channel === "email" ? subject || null : null,
      inviteNote: channel === "linkedin_dm" ? inviteNote || null : null,
    };
    templatize.mutate(current, {
      onSuccess: (text) => setTemplateDraft(draftFrom(text, appLocale)),
      // Without the suggestion the user can still make the template by hand;
      // the editor points out the lead's name if it is left in.
      onError: () => setTemplateDraft(draftFrom(current, appLocale)),
    });
  };

  const saveTemplate = () => {
    if (!templateDraft || !canSave(templateDraft)) return;
    createTemplate.mutate(toInput(templateDraft), {
      onSuccess: (saved) => {
        toast({ title: templates_("saved"), description: templates_("savedBody"), tone: "good" });
        setTemplateId(saved.id);
        setStage("edit");
      },
      onError: () => toast({ title: templates_("saveFailed"), tone: "warn" }),
    });
  };

  const templateOptions = [
    { value: AI_DRAFT, label: t("aiDraft") },
    ...(templates.data ?? []).map((entry) => ({
      value: entry.id,
      label: entry.isDefault ? `${entry.name} ★` : entry.name,
    })),
  ];

  const sendLabel = !recipient
    ? t("copyText")
    : channel === "email"
      ? t("send.email")
      : recipient.chatUrl
        ? t(`send.${channel}`)
        : t("send.profile");

  return (
    <>
      <Button variant="secondary" onClick={openDialog}>
        <Sparkles />
        {t("draft")}
      </Button>

      <Modal
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          if (!next) setStage("edit");
        }}
        width="max-w-2xl"
        title={t("modalTitle", { name: lead.name.split(" ")[0] })}
        description={t("modalDescription")}
        footer={
          stage === "template" ? (
            <>
              <Button
                variant="ghost"
                onClick={() => setStage("edit")}
                disabled={createTemplate.isPending}
              >
                {common("back")}
              </Button>
              <Button
                variant="primary"
                onClick={saveTemplate}
                disabled={!templateDraft || !canSave(templateDraft) || createTemplate.isPending}
              >
                <BookmarkPlus />
                {createTemplate.isPending ? templates_("saving") : templates_("save")}
              </Button>
            </>
          ) : stage === "confirm" ? (
            <>
              <Button variant="ghost" onClick={() => setStage("edit")} disabled={record.isPending}>
                {t("notYet")}
              </Button>
              <Button variant="primary" onClick={markSent} disabled={record.isPending}>
                <Check />
                {record.isPending ? t("recording") : t("yesSent")}
              </Button>
            </>
          ) : (
            <>
              <Button variant="ghost" onClick={() => setOpen(false)}>
                {common("close")}
              </Button>
              <Button variant="secondary" onClick={() => run({})} disabled={generate.isPending}>
                <Sparkles />
                {generate.isPending
                  ? t("writing")
                  : templateId
                    ? t("refill")
                    : draft
                      ? t("regenerate")
                      : t("generate")}
              </Button>
              <Button
                variant="primary"
                onClick={send}
                disabled={!draft || generate.isPending || !text.trim() || tooLong}
              >
                {recipient ? <Send /> : <Copy />}
                {sendLabel}
              </Button>
            </>
          )
        }
      >
        <div className="flex flex-col gap-4">
          {lastSent ? (
            <p className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-fg-muted">
              {t("alreadySent", {
                when: timeAgo(lastSent.sentAt),
                channel: t(`channels.${lastSent.channel}`),
                count: lead.outreach.length,
              })}
            </p>
          ) : null}

          {stage === "template" ? null : (
            <Field
              label={t("templateField")}
              hint={
                <Link href="/settings#templates" className="hover:text-accent hover:underline">
                  {templates_("manage")}
                </Link>
              }
            >
              <SelectField
                ariaLabel={t("templateField")}
                value={templateId ?? AI_DRAFT}
                onValueChange={(value) => change({ templateId: value === AI_DRAFT ? null : value })}
                options={templateOptions}
                className="w-full"
              />
            </Field>
          )}

          <div className={cn("grid gap-4 sm:grid-cols-3", stage === "template" && "hidden")}>
            <Field label={t("channel")}>
              <SelectField
                ariaLabel={t("channel")}
                value={channel}
                onValueChange={(value) => change({ channel: value as OutreachChannel })}
                options={channels.map((value) => ({ value, label: t(`channels.${value}`) }))}
                className="w-full"
              />
            </Field>
            <Field label={t("tone")} hint={templateId ? t("toneFromTemplate") : undefined}>
              <SelectField
                ariaLabel={t("tone")}
                disabled={Boolean(templateId)}
                value={tone}
                onValueChange={(value) => change({ tone: value as OutreachTone })}
                options={TONES.map((value) => ({ value, label: t(`tones.${value}`) }))}
                className="w-full"
              />
            </Field>
            <Field label={t("language")}>
              <SelectField
                ariaLabel={t("language")}
                value={language}
                onValueChange={(value) => change({ language: value as OutreachLanguage })}
                options={LOCALES.map((value) => ({ value, label: LOCALE_META[value].name }))}
                className="w-full"
              />
            </Field>
          </div>

          {stage === "template" ? (
            templateDraft ? (
              <div className="flex flex-col gap-4">
                <p className="rounded-card border border-line bg-surface-2 px-3.5 py-2.5 text-sm text-fg-muted">
                  {templates_("fromDraftHint")}
                </p>
                <TemplateForm value={templateDraft} onChange={setTemplateDraft} lead={lead} />
              </div>
            ) : (
              <p className="rounded-card border border-dashed border-line px-4 py-8 text-center text-sm text-fg-faint">
                {templates_("preparing")}
              </p>
            )
          ) : stage === "confirm" ? (
            <div className="rounded-card border border-line bg-surface-2 px-4 py-5 text-center">
              <p className="text-sm font-medium">
                {t("confirmTitle", { address: recipient?.address ?? lead.name })}
              </p>
              <p className="mt-1 text-sm text-fg-muted">{t("confirmBody")}</p>
              {target && channel !== "email" ? (
                <Button
                  variant="ghost"
                  size="sm"
                  className="mt-3"
                  onClick={() => window.open(target, "_blank", "noopener,noreferrer")}
                >
                  <ExternalLink />
                  {t("openAgain")}
                </Button>
              ) : null}
            </div>
          ) : draft ? (
            <div className="flex flex-col gap-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <Recipient draft={draft} channel={channel} />
                {draft.writer === "template" ? (
                  <span title={draft.templateId ? t("templatePlainHint") : t("templateHint")}>
                    <Badge tone="neutral">{t("template")}</Badge>
                  </span>
                ) : null}
              </div>

              {channel === "linkedin_dm" ? (
                <div className="flex gap-1 rounded-ctl border border-line p-1 text-sm">
                  {(["message", "invite"] as const).map((value) => (
                    <button
                      key={value}
                      type="button"
                      onClick={() => setForm(value)}
                      className={cn(
                        "flex-1 rounded-ctl px-3 py-1.5 transition-colors",
                        form === value
                          ? "bg-surface-2 font-medium text-fg"
                          : "text-fg-muted hover:text-fg",
                      )}
                    >
                      {t(`linkedinForm.${value}`)}
                    </button>
                  ))}
                </div>
              ) : null}

              {channel === "email" ? (
                <Field label={t("subject")}>
                  <Input value={subject} onChange={(event) => setSubject(event.target.value)} />
                </Field>
              ) : null}

              <Textarea
                aria-label={t("message")}
                value={text}
                onChange={(event) =>
                  isInvite ? setInviteNote(event.target.value) : setBody(event.target.value)
                }
                rows={isInvite ? 4 : 9}
              />
              <div className="flex items-center justify-between gap-3 text-xs">
                <span className="text-fg-faint">{t(hintKey(channel, form, draft))}</span>
                {limit != null ? (
                  <span className={cn("num shrink-0", tooLong ? "text-warn" : "text-fg-faint")}>
                    {text.length} / {limit}
                  </span>
                ) : null}
              </div>
              {tooLong ? <p className="text-xs text-warn">{t("tooLong", { limit })}</p> : null}
              <div>
                <Button
                  variant="ghost"
                  size="sm"
                  className="-ml-2"
                  onClick={startTemplate}
                  disabled={!body.trim() || generate.isPending}
                >
                  <BookmarkPlus />
                  {t("saveAsTemplate")}
                </Button>
              </div>
            </div>
          ) : (
            <p className="rounded-card border border-dashed border-line px-4 py-8 text-center text-sm text-fg-faint">
              {generate.isPending ? t("writing") : t("noDraft")}
            </p>
          )}
        </div>
      </Modal>
    </>
  );
}

function Recipient({ draft, channel }: { draft: OutreachMessage; channel: OutreachChannel }) {
  const t = useTranslations("outreach");
  const recipient = draft.recipient;
  if (!recipient) {
    return (
      <Badge tone="warn" className="self-start">
        {t("noRecipient", { channel: t(`channels.${channel}`) })}
      </Badge>
    );
  }
  const shown = channel === "email" || channel === "linkedin_dm" ? recipient.address : `@${recipient.address}`;
  return (
    <p className="text-sm text-fg-muted">
      {t("to")}{" "}
      {recipient.profileUrl ? (
        <a
          href={recipient.profileUrl}
          target="_blank"
          rel="noreferrer noopener"
          className="font-medium text-fg hover:text-accent hover:underline"
        >
          {shown}
        </a>
      ) : (
        <span className="font-medium text-fg">{shown}</span>
      )}
    </p>
  );
}

/** How the message gets from here to the person, for the channel at hand. */
function hintKey(channel: OutreachChannel, form: LinkedInForm, draft: OutreachMessage): string {
  if (!draft.recipient) return "hint.noRecipient";
  if (channel === "email") return "hint.email";
  if (channel === "linkedin_dm") return form === "invite" ? "hint.linkedinInvite" : "hint.linkedin";
  if (!draft.recipient.chatUrl) return "hint.profile";
  return channel === "facebook_dm" ? "hint.facebook" : "hint.instagram";
}
