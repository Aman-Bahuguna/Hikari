import { describe, expect, it } from "vitest";
import { FakeMemoryCore } from "./devCore";
import { IMPORT_PROMPT, MAX_FACT, importedItems, parseProfileReply } from "./importProfile";
import { SHARED } from "./query";

describe("reading another app's reply", () => {
  it("sorts entries by heading, in the forms models write them", () => {
    const reply = [
      "```markdown",
      "Sure, here is what I know:",
      "## 1. Demographics",
      "* The user's name is **Riya**.",
      '    * Evidence: The user said "call me Riya". Date: [2026-03-01].',
      "* The user lives in Pune.",
      "**2. Interests and preferences**",
      "- The user loves ginger chai.",
      "3) Relationships:",
      "* The user's sister is Priya.",
      "## 4. Dated events, projects, and plans",
      "* Priya gets married on 11 December 2027.",
      "Import source: ChatGPT",
      "```",
    ].join("\n");
    expect(parseProfileReply(reply)).toEqual([
      { category: "about", text: "The user's name is Riya." },
      { category: "about", text: "The user lives in Pune." },
      { category: "interests", text: "The user loves ginger chai." },
      { category: "relationships", text: "The user's sister is Priya." },
      { category: "events", text: "Priya gets married on 11 December 2027." },
    ]);
  });

  it("joins wrapped lines and lists under an entry", () => {
    const reply = "## 2. Interests and preferences\n* The user works with:\n  - Rust\n  - Go\n* The user runs every Sunday\n  by the lake.\n* The user sings.";
    expect(parseProfileReply(reply).map((f) => f.text)).toEqual(["The user works with: Rust, Go", "The user runs every Sunday by the lake.", "The user sings."]);
  });

  it("joins a wrapped line without an indent, and nothing else", () => {
    const texts = (r: string) => parseProfileReply(r).map((f) => f.text);
    expect(texts("- The user lives in Pune\nand works remotely.\n- The user likes tea.")).toEqual(["The user lives in Pune and works remotely.", "The user likes tea."]);
    expect(texts("## 1. Demographics\n- The user lives in Pune\nand works remotely.")).toEqual(["The user lives in Pune and works remotely."]);
    expect(texts("- Likes tea\n\nHope this helps!")).toEqual(["Likes tea"]);
    expect(texts("- Likes tea\n**Hobbies**\nmany\n- Sings")).toEqual(["Likes tea", "Sings"]);
    expect(texts("- The user likes tea.\nHope this helps!")).toEqual(["The user likes tea."]);
  });

  it("reads a very long list under an entry, and cuts it", () => {
    const [fact] = parseProfileReply(`- The user works with:\n${"  - Rust\n".repeat(20_000)}`);
    expect(fact.text.startsWith("The user works with: Rust, Rust")).toBe(true);
    expect(fact.text.length).toBeLessThanOrEqual(MAX_FACT);
  });

  it("reads replies without headings, and drops repeats and empty text", () => {
    expect(parseProfileReply("Here you go\n- Likes tea.\n- likes tea.\n- उसे चाय पसंद है।").map((f) => f.text)).toEqual(["Likes tea.", "उसे चाय पसंद है।"]);
    expect(parseProfileReply("The user is Riya.\nThe user sings.")).toHaveLength(2);
    expect(parseProfileReply("  \n```\n```")).toEqual([]);
  });

  it("cuts very long entries", () => {
    expect(parseProfileReply(`- ${"word ".repeat(200)}`)[0].text.length).toBeLessThanOrEqual(MAX_FACT);
  });

  it("knows every heading its own prompt asks for", () => {
    const categories = [...IMPORT_PROMPT.matchAll(/^## .+$/gm)].map((h) => parseProfileReply(`${h[0]}\n* A fact.`)[0].category);
    expect(categories).toEqual(["about", "interests", "relationships", "events"]);
  });
});

describe("imported memories", () => {
  it("are shared, and importing twice doesn't double them", () => {
    const facts = parseProfileReply("## 1. Demographics\n* The user is Riya.\n## 4. Dated events, projects, and plans\n* A trip in May 2027.");
    const core = new FakeMemoryCore(Date.UTC(2027, 0, 1));
    const before = core.items.length;
    for (const now of [1, 2]) importedItems(facts, Date.UTC(2027, 0, now)).forEach((i) => core.handle("memory.upsert", i));
    expect(core.items.length).toBe(before + 2);
    expect(importedItems(facts, 0).map((i) => i.kind)).toEqual(["fact", "episode"]);
    for (const namespace of ["reze", "makima", SHARED]) expect(core.query({ namespace, q: "Riya" }).total).toBe(1);
  });
});
