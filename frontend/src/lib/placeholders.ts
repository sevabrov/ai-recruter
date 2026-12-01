/**
 * The placeholders of a message template, as people see and type them.
 *
 * The backend keeps them in one canonical spelling - `{name}`, `{city}`,
 * `{country}`, `{company}`, `{about}` - whatever language they were typed in.
 * The editor shows them in the interface's language (`{имя}`, `{ім'я}`) and turns
 * them back before saving; the backend accepts every spelling anyway.
 */

import type { AppLocale } from "@/i18n/routing";
import type { Lead } from "@/services/types";

export const PLACEHOLDERS = ["name", "city", "country", "company", "about"] as const;
export type Placeholder = (typeof PLACEHOLDERS)[number];

const LABELS: Record<AppLocale, Record<Placeholder, string>> = {
  ru: { name: "имя", city: "город", country: "страна", company: "компания", about: "о_человеке" },
  uk: { name: "ім'я", city: "місто", country: "країна", company: "компанія", about: "про_людину" },
  en: { name: "name", city: "city", country: "country", company: "company", about: "about" },
};

/** Every spelling the backend understands, mapped to the placeholder it means. */
const ALIASES: Record<string, Placeholder> = {
  ...Object.fromEntries(
    Object.values(LABELS).flatMap((labels) =>
      PLACEHOLDERS.map((placeholder) => [labels[placeholder], placeholder]),
    ),
  ),
  first_name: "name",
  firstname: "name",
  brand: "company",
  "імʼя": "name",
  "ім’я": "name",
  "імя": "name",
  "о человеке": "about",
  "про людину": "about",
};

const PATTERN = /\{\s*([^{}\n]{1,40}?)\s*\}/g;

function canonical(name: string): Placeholder | undefined {
  return ALIASES[name.trim().toLowerCase()];
}

/** How a placeholder is written in the editor, in the interface's language. */
export function token(placeholder: Placeholder, locale: AppLocale): string {
  return `{${LABELS[locale][placeholder]}}`;
}

/** Stored text → the editor: placeholders in the interface's language. */
export function toDisplay(text: string | null | undefined, locale: AppLocale): string {
  return (text ?? "").replace(PATTERN, (whole, name: string) => {
    const placeholder = canonical(name);
    return placeholder ? token(placeholder, locale) : whole;
  });
}

/** The editor → storage: placeholders in their canonical spelling. */
export function toCanonical(text: string): string {
  return text.replace(PATTERN, (whole, name: string) => {
    const placeholder = canonical(name);
    return placeholder ? `{${placeholder}}` : whole;
  });
}

/** What is in braces but is not a placeholder - it would be sent as typed. */
export function unknownPlaceholders(text: string): string[] {
  return [...text.matchAll(PATTERN)]
    .filter((match) => !canonical(match[1]))
    .map((match) => match[0]);
}

/**
 * The lead's own name or city still written out in a template: sent to the next
 * person, it would greet them by somebody else's name. Found by stem, so the
 * "Олено" of a Ukrainian greeting counts as "Олена".
 */
export function leftoverFacts(text: string, lead: Lead): string[] {
  const firstName = lead.name.trim().split(/\s+/)[0] ?? "";
  const facts = [firstName, lead.location?.city ?? ""].filter((fact) => fact.length >= 3);
  const found: string[] = [];
  for (const fact of facts) {
    const stem = fact.length > 3 ? fact.slice(0, Math.max(3, fact.length - 2)) : fact;
    const pattern = new RegExp(`(?<![\\p{L}\\p{N}])${escape(stem)}[\\p{L}]{0,4}(?![\\p{L}\\p{N}])`, "iu");
    if (pattern.test(text)) found.push(fact);
  }
  return found;
}

function escape(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}
