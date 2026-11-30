"use client";

import { Mail } from "lucide-react";
import { useTranslations } from "next-intl";
import { PlatformIcon } from "@/components/ui/misc";
import { useTimeAgo } from "@/lib/format";
import { channelPlatform } from "@/lib/outreach";
import type { SentOutreach } from "@/services/types";

/** What was sent to this person, newest first - the words as they went out. */
export function OutreachHistory({ messages }: { messages: SentOutreach[] }) {
  const t = useTranslations("outreach");
  const timeAgo = useTimeAgo();

  if (!messages.length) {
    return <p className="px-5 py-4 text-sm text-fg-faint">{t("historyEmpty")}</p>;
  }

  return (
    <ul className="divide-y divide-line">
      {[...messages].reverse().map((message) => {
        const platform = channelPlatform(message.channel);
        return (
          <li key={message.id} className="px-5 py-3.5">
            <p className="flex items-center gap-2 text-xs text-fg-muted">
              {platform ? (
                <PlatformIcon platform={platform} className="text-fg-faint" />
              ) : (
                <Mail className="size-3.5 text-fg-faint" />
              )}
              <span>{t(`channels.${message.channel}`)}</span>
              {message.recipient ? (
                <span className="truncate text-fg-faint">· {message.recipient}</span>
              ) : null}
              <span className="ml-auto shrink-0 text-fg-faint">{timeAgo(message.sentAt)}</span>
            </p>
            {message.subject ? (
              <p className="mt-1.5 text-sm font-medium">{message.subject}</p>
            ) : null}
            <p className="mt-1.5 line-clamp-4 text-sm leading-relaxed whitespace-pre-wrap text-fg-muted">
              {message.body}
            </p>
          </li>
        );
      })}
    </ul>
  );
}
