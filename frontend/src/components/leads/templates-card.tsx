"use client";

import { Pencil, Plus, Star, Trash2 } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { useState } from "react";
import {
  TemplateForm,
  canSave,
  draftFrom,
  emptyDraft,
  toInput,
  type TemplateDraft,
} from "@/components/leads/template-editor";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardBody, CardHeader } from "@/components/ui/card";
import { Modal } from "@/components/ui/overlay";
import { useToast } from "@/components/ui/toast";
import { DEFAULT_LOCALE, LOCALE_META, isAppLocale } from "@/i18n/routing";
import { toDisplay } from "@/lib/placeholders";
import {
  useCreateTemplate,
  useDeleteTemplate,
  useTemplates,
  useUpdateTemplate,
} from "@/services/hooks";
import type { OutreachTemplate } from "@/services/types";

/** Who is being edited: a new template, or one that exists. */
type Editing = { id: string | null; draft: TemplateDraft };

/**
 * The team's message templates (Settings). The same templates the outreach
 * dialog offers - written here from scratch, or saved there from a message.
 */
export function TemplatesCard() {
  const t = useTranslations("templates");
  const common = useTranslations("common");
  const locale = useLocale();
  const appLocale = isAppLocale(locale) ? locale : DEFAULT_LOCALE;
  const { toast } = useToast();

  const templates = useTemplates();
  const create = useCreateTemplate();
  const update = useUpdateTemplate();
  const remove = useDeleteTemplate();

  const [editing, setEditing] = useState<Editing | null>(null);
  const [deleting, setDeleting] = useState<string | null>(null);
  const saving = create.isPending || update.isPending;

  const save = () => {
    if (!editing || !canSave(editing.draft)) return;
    const input = toInput(editing.draft);
    const done = {
      onSuccess: () => {
        toast({ title: t("saved"), tone: "good" as const });
        setEditing(null);
      },
      onError: () => toast({ title: t("saveFailed"), tone: "warn" as const }),
    };
    if (editing.id) update.mutate({ id: editing.id, input }, done);
    else create.mutate(input, done);
  };

  const makeDefault = (template: OutreachTemplate) =>
    update.mutate(
      { id: template.id, input: { isDefault: !template.isDefault } },
      { onError: () => toast({ title: t("saveFailed"), tone: "warn" }) },
    );

  const confirmDelete = (template: OutreachTemplate) =>
    remove.mutate(template.id, {
      onSuccess: () => {
        toast({ title: t("deleted"), tone: "good" });
        setDeleting(null);
      },
      onError: () => toast({ title: t("deleteFailed"), tone: "warn" }),
    });

  const list = templates.data ?? [];

  return (
    <Card>
      <div id="templates" className="scroll-mt-20" />
      <CardHeader
        title={t("title")}
        hint={t("hint")}
        action={
          <Button
            size="sm"
            onClick={() => setEditing({ id: null, draft: emptyDraft(appLocale) })}
          >
            <Plus />
            {t("new")}
          </Button>
        }
      />
      <CardBody className="flex flex-col divide-y divide-line py-0">
        {templates.isLoading ? (
          <p className="py-4 text-sm text-fg-faint">{common("loading")}</p>
        ) : list.length === 0 ? (
          <p className="py-4 text-sm text-fg-muted">{t("empty")}</p>
        ) : (
          list.map((template) => (
            <div key={template.id} className="flex items-start gap-4 py-3.5">
              <div className="min-w-0 flex-1">
                <div className="flex flex-wrap items-center gap-2">
                  <span className="text-sm font-medium">{template.name}</span>
                  <Badge tone="neutral">{LOCALE_META[template.language].name}</Badge>
                  {template.isDefault ? <Badge tone="accent">{t("default")}</Badge> : null}
                </div>
                <p className="mt-1 line-clamp-2 text-sm whitespace-pre-line text-fg-muted">
                  {toDisplay(template.body, appLocale)}
                </p>
              </div>
              {deleting === template.id ? (
                <div className="flex shrink-0 items-center gap-1">
                  <span className="mr-1 text-xs text-fg-muted">{t("confirmDelete")}</span>
                  <Button size="sm" variant="ghost" onClick={() => setDeleting(null)}>
                    {common("cancel")}
                  </Button>
                  <Button
                    size="sm"
                    variant="danger"
                    disabled={remove.isPending}
                    onClick={() => confirmDelete(template)}
                  >
                    {t("delete")}
                  </Button>
                </div>
              ) : (
                <div className="flex shrink-0 items-center gap-0.5">
                  <IconButton
                    label={template.isDefault ? t("unsetDefault") : t("makeDefault")}
                    onClick={() => makeDefault(template)}
                  >
                    <Star className={template.isDefault ? "fill-current text-accent" : undefined} />
                  </IconButton>
                  <IconButton
                    label={t("edit")}
                    onClick={() =>
                      setEditing({ id: template.id, draft: draftFrom(template, appLocale) })
                    }
                  >
                    <Pencil />
                  </IconButton>
                  <IconButton label={t("delete")} onClick={() => setDeleting(template.id)}>
                    <Trash2 />
                  </IconButton>
                </div>
              )}
            </div>
          ))
        )}
      </CardBody>

      <Modal
        open={editing !== null}
        onOpenChange={(open) => {
          if (!open) setEditing(null);
        }}
        width="max-w-2xl"
        title={editing?.id ? t("editTitle") : t("newTitle")}
        description={t("hint")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setEditing(null)} disabled={saving}>
              {common("cancel")}
            </Button>
            <Button
              variant="primary"
              onClick={save}
              disabled={!editing || !canSave(editing.draft) || saving}
            >
              {saving ? t("saving") : t("save")}
            </Button>
          </>
        }
      >
        {editing ? (
          <TemplateForm
            value={editing.draft}
            onChange={(draft) => setEditing({ ...editing, draft })}
          />
        ) : null}
      </Modal>
    </Card>
  );
}

function IconButton({
  label,
  onClick,
  children,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <Button variant="ghost" size="icon" aria-label={label} title={label} onClick={onClick}>
      {children}
    </Button>
  );
}
