"use client";

import { AlertTriangle, Plus } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useRef } from "react";
import { CheckboxField, SelectField } from "@/components/ui/controls";
import { Field, Input, Textarea } from "@/components/ui/field";
import { DEFAULT_LOCALE, LOCALES, LOCALE_META, isAppLocale, type AppLocale } from "@/i18n/routing";
import {
  PLACEHOLDERS,
  leftoverFacts,
  toCanonical,
  toDisplay,
  token,
  unknownPlaceholders,
  type Placeholder,
} from "@/lib/placeholders";
import type {
  Lead,
  OutreachLanguage,
  OutreachTemplate,
  TemplateInput,
  TemplateText,
} from "@/services/types";

/** A template as it is being edited: placeholders in the interface's language. */
export interface TemplateDraft {
  name: string;
  language: OutreachLanguage;
  body: string;
  subject: string;
  inviteNote: string;
  isDefault: boolean;
}

export function emptyDraft(language: OutreachLanguage): TemplateDraft {
  return { name: "", language, body: "", subject: "", inviteNote: "", isDefault: false };
}

export function draftFrom(
  source: OutreachTemplate | TemplateText,
  locale: AppLocale,
): TemplateDraft {
  return {
    name: "name" in source ? source.name : "",
    language: source.language,
    body: toDisplay(source.body, locale),
    subject: toDisplay(source.subject, locale),
    inviteNote: toDisplay(source.inviteNote, locale),
    isDefault: "isDefault" in source ? source.isDefault : false,
  };
}

export function toInput(draft: TemplateDraft): TemplateInput {
  const optional = (value: string) => (value.trim() ? toCanonical(value.trim()) : null);
  return {
    name: draft.name.trim(),
    language: draft.language,
    body: toCanonical(draft.body.trim()),
    subject: optional(draft.subject),
    inviteNote: optional(draft.inviteNote),
    isDefault: draft.isDefault,
  };
}

/** Typos in braces: they would be sent to people as typed, so they block saving. */
export function unknownIn(draft: TemplateDraft): string[] {
  return [
    ...new Set([draft.body, draft.subject, draft.inviteNote].flatMap(unknownPlaceholders)),
  ];
}

export function canSave(draft: TemplateDraft): boolean {
  return Boolean(draft.name.trim() && draft.body.trim() && unknownIn(draft).length === 0);
}

function useAppLocale(): AppLocale {
  const locale = useLocale();
  return isAppLocale(locale) ? locale : DEFAULT_LOCALE;
}

/**
 * The fields of a template, with buttons that put a placeholder where the
 * cursor is. `lead` is the person the text was first written to: their name or
 * city left in it would greet the next person by somebody else's name.
 */
export function TemplateForm({
  value,
  onChange,
  lead,
}: {
  value: TemplateDraft;
  onChange: (next: TemplateDraft) => void;
  lead?: Lead;
}) {
  const t = useTranslations("templates");
  const locale = useAppLocale();
  const bodyRef = useRef<HTMLTextAreaElement>(null);

  const set = (patch: Partial<TemplateDraft>) => onChange({ ...value, ...patch });

  const insert = (placeholder: Placeholder) => {
    const text = token(placeholder, locale);
    const area = bodyRef.current;
    const start = area?.selectionStart ?? value.body.length;
    const end = area?.selectionEnd ?? value.body.length;
    set({ body: value.body.slice(0, start) + text + value.body.slice(end) });
    requestAnimationFrame(() => {
      area?.focus();
      area?.setSelectionRange(start + text.length, start + text.length);
    });
  };

  const unknown = unknownIn(value);
  const leftovers = lead
    ? leftoverFacts([value.body, value.subject, value.inviteNote].join("\n"), lead)
    : [];

  return (
    <div className="flex flex-col gap-4">
      <div className="grid gap-4 sm:grid-cols-[1fr_12rem]">
        <Field label={t("name")}>
          <Input
            value={value.name}
            placeholder={t("namePlaceholder")}
            maxLength={120}
            onChange={(event) => set({ name: event.target.value })}
          />
        </Field>
        <Field label={t("language")}>
          <SelectField
            ariaLabel={t("language")}
            value={value.language}
            onValueChange={(language) => set({ language: language as OutreachLanguage })}
            options={LOCALES.map((code) => ({ value: code, label: LOCALE_META[code].name }))}
            className="w-full"
          />
        </Field>
      </div>

      <Field label={t("body")} hint={t("placeholdersHint")}>
        <Textarea
          ref={bodyRef}
          aria-label={t("body")}
          value={value.body}
          rows={9}
          onChange={(event) => set({ body: event.target.value })}
        />
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="text-xs text-fg-faint">{t("insert")}</span>
          {PLACEHOLDERS.map((placeholder) => (
            <button
              key={placeholder}
              type="button"
              onClick={() => insert(placeholder)}
              title={token(placeholder, locale)}
              className="inline-flex items-center gap-1 rounded-full border border-line px-2.5 py-0.5 text-xs text-fg-muted transition-colors hover:border-accent hover:text-accent"
            >
              <Plus className="size-3" />
              {t(`placeholders.${placeholder}`)}
            </button>
          ))}
        </div>
      </Field>

      {unknown.length ? (
        <Warning>
          {t("unknown", {
            list: unknown.join(", "),
            available: PLACEHOLDERS.map((p) => token(p, locale)).join(" "),
          })}
        </Warning>
      ) : null}
      {leftovers.map((fact) => (
        <Warning key={fact}>{t("leftover", { fact })}</Warning>
      ))}

      <details className="group rounded-card border border-line px-3.5 py-2.5">
        <summary className="cursor-pointer text-sm text-fg-muted select-none">{t("more")}</summary>
        <div className="mt-3 flex flex-col gap-4">
          <Field label={t("subject")} hint={t("subjectHint")} optional>
            <Input
              value={value.subject}
              maxLength={300}
              onChange={(event) => set({ subject: event.target.value })}
            />
          </Field>
          <Field label={t("inviteNote")} hint={t("inviteNoteHint")} optional>
            <Textarea
              value={value.inviteNote}
              rows={3}
              maxLength={1000}
              onChange={(event) => set({ inviteNote: event.target.value })}
            />
          </Field>
        </div>
      </details>

      <CheckboxField
        className="-ml-2"
        checked={value.isDefault}
        onCheckedChange={(isDefault) => set({ isDefault })}
        label={t("isDefault")}
        hint={t("isDefaultHint")}
      />
    </div>
  );
}

function Warning({ children }: { children: React.ReactNode }) {
  return (
    <p className="flex items-start gap-2 rounded-card border border-warn/40 bg-warn-soft px-3 py-2 text-xs text-warn">
      <AlertTriangle className="mt-px size-3.5 shrink-0" />
      <span>{children}</span>
    </p>
  );
}
