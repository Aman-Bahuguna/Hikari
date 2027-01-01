import type { MemoryItem } from "@hikari/protocol";
import { SHARED } from "./query";

/**
 * Bring what another AI app knows about you into Hikari: you paste a prompt into that app, and its reply back here.
 *
 * Adapted from Project AIRI, packages/chat-importers/src/profile.ts (https://github.com/moeru-ai/airi).
 * MIT License, Copyright (c) 2024-PRESENT Neko Ayaka. Full notice: docs/LICENSES.md.
 */
export type ProfileCategory = "about" | "interests" | "relationships" | "events" | "other";

export interface ProfileFact {
  category: ProfileCategory;
  text: string;
}

const HEADINGS: Record<Exclude<ProfileCategory, "other">, string> = {
  about: "Demographics",
  interests: "Interests and preferences",
  relationships: "Relationships",
  events: "Dated events, projects, and plans",
};
export const CATEGORY_LABEL: Record<ProfileCategory, string> = {
  about: "About you",
  interests: "Interests",
  relationships: "People",
  events: "Events and plans",
  other: "Other",
};

export const IMPORT_PROMPT = `Help me move the context of one AI assistant to another AI assistant. Go through our past chats and your memory, and sum up what you know about me.

Call me "the user". Keep my words where you can. Do not invent facts. Leave out passwords, codes, and account or ID numbers.

Sections, in this order, each with its heading exactly as written:

## 1. ${HEADINGS.about}
The preferred name, the work, the education, and the place where the user lives.

## 2. ${HEADINGS.interests}
What the user cares about for a long time, and how the user likes things done.

## 3. ${HEADINGS.relationships}
People and pets in the user's life, with their names.

## 4. ${HEADINGS.events}
Recent events, projects, and plans that matter, with real dates.

Write each entry as one short, complete sentence that a reader understands without the other entries, as a "*" list item. Do not put a list under an entry. Output only this information, with no opening and no closing sentence.`;

/** Longer entries are cut: recalled memories go into every prompt, and a local model's context is small. */
export const MAX_FACT = 300;
export const MAX_FACTS = 200;

const MARKER = /^\s*(?:[-*•]|\d+[.)])\s+/;
const OPENS_LIST = /:[*_\s]*$/;
const SENTENCE_END = /[.!?।][")*_]*$/;
/** An unknown heading without `#`, such as `**Hobbies**`. */
const BOLD_LINE = /^\s*(\*\*|__).+\1:?\s*$/;
/** Lines some apps add under an entry although the prompt doesn't ask for them. */
const ASIDE = /^[*_]*(?:evidence|date|source|import source)[*_]*\s*:/i;
const bySection = new Map(Object.entries(HEADINGS).map(([c, h]) => [h.toLowerCase(), c as ProfileCategory]));

/** `## 1. Demographics`, `**Demographics**` and `1) Demographics:` all start the same section. */
function sectionOf(line: string): ProfileCategory | undefined {
  const title = line.trim().replace(/^[#*\s]+/, "").replace(/^\d+[.)]\s*/, "").replace(/^[*_\s]+/, "").replace(/[*_:\s]+$/, "");
  return bySection.get(title.toLowerCase());
}

const clean = (s: string) => s.replace(/\*\*|__/g, "").replace(/\s+/g, " ").trim();
const cut = (s: string) => (s.length > MAX_FACT ? `${s.slice(0, MAX_FACT - 1).trimEnd()}…` : s);

/**
 * The facts in a reply. Loose output is fine: unknown headings, a code block around it, wrapped lines, or no headings
 * at all (then each list line, or each line when there is no list, is a fact).
 */
export function parseProfileReply(reply: string): ProfileFact[] {
  const lines = reply.split(/\r?\n/).filter((l) => !l.trim().startsWith("```"));
  const structured = lines.some((l) => sectionOf(l) || MARKER.test(l));
  const facts: ProfileFact[] = [];
  let section: ProfileCategory = "other";
  let indent = 0;
  let list: { empty: boolean; nested: boolean } | undefined;
  let last: ProfileFact | undefined;
  /** The last entry is a list item that stopped mid-sentence, so the next line may continue it without an indent. */
  let wraps = false;

  for (const line of lines) {
    if (!line.trim()) {
      wraps = false;
      continue;
    }
    const heading = sectionOf(line);
    if (heading || /^\s*#/.test(line)) {
      section = heading ?? "other";
      list = last = undefined;
      wraps = false;
      continue;
    }
    const listed = MARKER.test(line);
    const text = clean(line.replace(MARKER, ""));
    const depth = line.length - line.trimStart().length;
    if (!text) continue;
    if (ASIDE.test(text)) {
      list = last = undefined;
      wraps = false;
      continue;
    }
    // Some models list items at the entry's own depth. Once a deeper item was seen, that depth is the next entry.
    if (last && list && (depth > indent || (!list.nested && listed && !SENTENCE_END.test(text) && !OPENS_LIST.test(text)))) {
      last.text += `${list.empty ? "" : ","} ${text}`;
      list.empty = false;
      list.nested ||= depth > indent;
      wraps = false;
      continue;
    }
    list = undefined;
    if (last && (depth > indent || (wraps && !listed && !BOLD_LINE.test(line) && !OPENS_LIST.test(text)))) {
      // A wrapped line continues the entry. A list under a whole sentence is an entry's detail, so it joins too.
      last.text += ` ${text}`;
      wraps &&= !SENTENCE_END.test(text);
      continue;
    }
    wraps = listed && !SENTENCE_END.test(text);
    if (structured && !listed && section === "other") continue; // "Sure, here's what I know:"
    last = { category: section, text };
    facts.push(last);
    indent = depth;
    if (OPENS_LIST.test(text)) list = { empty: true, nested: false };
  }

  const seen = new Set<string>();
  return facts
    .map((f) => ({ ...f, text: cut(f.text) }))
    .filter((f) => !/<name>/i.test(f.text) && !seen.has(f.text.toLowerCase()) && seen.add(f.text.toLowerCase()))
    .slice(0, MAX_FACTS);
}

/** A stable id per sentence, so importing the same reply twice updates the memories instead of doubling them. */
function importId(text: string): string {
  let a = 0xdeadbeef;
  let b = 0x41c6ce57;
  for (const ch of text.toLowerCase()) {
    const c = ch.codePointAt(0)!;
    a = Math.imul(a ^ c, 2654435761);
    b = Math.imul(b ^ c, 1597334677);
  }
  return `import-${(a >>> 0).toString(16).padStart(8, "0")}${(b >>> 0).toString(16).padStart(8, "0")}`;
}

/** The memories to save. They are shared: you told them to your assistant, not to one character. */
export function importedItems(facts: ProfileFact[], now: number): MemoryItem[] {
  return facts.map((f) => ({
    id: importId(f.text),
    kind: f.category === "events" ? "episode" : "fact",
    text: f.text,
    namespace: SHARED,
    // 0.9 and up is recalled with every message (core store.recall): left for what she learns herself.
    importance: f.category === "about" ? 0.8 : 0.6,
    createdAt: now,
    updatedAt: now,
  }));
}
