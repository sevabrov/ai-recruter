/**
 * Which channels a lead can be written to, and which one to offer first.
 *
 * A message goes out on the network the lead was found on: a person discovered
 * through their Instagram is written to on Instagram. The app does not send it -
 * none of the networks lets an app start a conversation for someone - so a
 * channel is only "available" when there is somewhere to open: a profile on that
 * network, or an email address.
 */

import type { Lead, OutreachChannel, Platform } from "@/services/types";

export const OUTREACH_CHANNELS: OutreachChannel[] = [
  "instagram_dm",
  "facebook_dm",
  "linkedin_dm",
  "email",
];

const CHANNEL_PLATFORM: Record<Exclude<OutreachChannel, "email">, Platform> = {
  instagram_dm: "instagram",
  facebook_dm: "facebook",
  linkedin_dm: "linkedin",
};

export function channelPlatform(channel: OutreachChannel): Platform | null {
  return channel === "email" ? null : CHANNEL_PLATFORM[channel];
}

function platformChannel(platform: Platform): OutreachChannel | null {
  const entry = Object.entries(CHANNEL_PLATFORM).find(([, value]) => value === platform);
  return entry ? (entry[0] as OutreachChannel) : null;
}

/** Channels with a profile or an address behind them, in the fixed order. */
export function availableChannels(lead: Lead): OutreachChannel[] {
  const platforms = new Set(lead.platforms.map((entry) => entry.platform));
  return OUTREACH_CHANNELS.filter((channel) => {
    const platform = channelPlatform(channel);
    return platform ? platforms.has(platform) : Boolean(lead.contacts.email);
  });
}

/**
 * The network the lead came from, if they can be written to there; otherwise
 * the first network they are on; otherwise email.
 */
export function defaultChannel(lead: Lead): OutreachChannel {
  const available = availableChannels(lead);
  const foundOn = [...lead.sources.map((s) => s.platform), ...lead.platforms.map((p) => p.platform)];
  for (const platform of foundOn) {
    const channel = platformChannel(platform);
    if (channel && available.includes(channel)) return channel;
  }
  return available[0] ?? "instagram_dm";
}
