import { useEffect, useMemo, useRef, useState } from "react";
import { CATEGORY_LABEL, IMPORT_PROMPT, parseProfileReply, type ProfileFact } from "./importProfile";

/** Two steps: copy a prompt into another AI app, then paste its reply and choose what Hikari should remember. */
export function ImportSheet({ onClose, onImport }: { onClose: () => void; onImport: (facts: ProfileFact[]) => void }) {
  const [reply, setReply] = useState("");
  const [skipped, setSkipped] = useState<ReadonlySet<string>>(new Set());
  const [copied, setCopied] = useState<"no" | "yes" | "failed">("no");
  const prompt = useRef<HTMLTextAreaElement>(null);
  const sheet = useRef<HTMLDivElement>(null);
  const facts = useMemo(() => parseProfileReply(reply), [reply]);
  const chosen = facts.filter((f) => !skipped.has(f.text));

  useEffect(() => {
    const before = document.activeElement as HTMLElement | null;
    sheet.current?.querySelector("button")?.focus();
    return () => before?.focus();
  }, []);

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(IMPORT_PROMPT);
      setCopied("yes");
    } catch {
      prompt.current?.select(); // ⌘C still works
      setCopied("failed");
    }
  };

  const toggle = (text: string) =>
    setSkipped((s) => {
      const n = new Set(s);
      if (!n.delete(text)) n.add(text);
      return n;
    });

  const trap = (e: React.KeyboardEvent) => {
    e.stopPropagation(); // the window's own shortcuts (⌘A, ⌫) stay out of the sheet
    if (e.key === "Escape") return onClose();
    if (e.key !== "Tab") return;
    const stops = [...sheet.current!.querySelectorAll<HTMLElement>("button:not(:disabled), textarea, input")];
    const edge = e.shiftKey ? stops[0] : stops[stops.length - 1];
    if (document.activeElement !== edge) return;
    e.preventDefault();
    (e.shiftKey ? stops[stops.length - 1] : stops[0]).focus();
  };

  return (
    <div className="st-sheet-backdrop mm-import-backdrop">
      <div className="st-sheet mm-import" role="dialog" aria-modal="true" aria-labelledby="mm-import-title" ref={sheet} onKeyDown={trap}>
        <h2 id="mm-import-title">Import from another AI app</h2>
        <p>Bring what ChatGPT, Claude, Gemini or another assistant knows about you. Every character will know it.</p>

        <div className="mm-step">
          <div className="mm-step-head">
            <h3>1. Paste this prompt into the other app</h3>
            <button className="st-btn" onClick={copy}>{copied === "yes" ? "Copied" : "Copy Prompt"}</button>
          </div>
          <textarea ref={prompt} readOnly rows={3} value={IMPORT_PROMPT} aria-label="Prompt for the other app" />
          <span className="mm-fine" role="status">{copied === "failed" ? "Couldn't copy. The prompt is selected: press ⌘C." : ""}</span>
        </div>

        <div className="mm-step">
          <h3>2. Paste its reply here</h3>
          <textarea rows={5} value={reply} spellCheck={false} placeholder="* The user's name is…" aria-label="Reply from the other app" onChange={(e) => setReply(e.target.value)} />
        </div>

        {reply.trim() && !facts.length && <p role="status">No facts found in that text. Paste the whole reply.</p>}
        {facts.length > 0 && (
          <div className="mm-step">
            <h3>3. Choose what to remember</h3>
            <ul className="mm-import-facts">
              {facts.map((f) => (
                <li key={f.text}>
                  <label>
                    <input type="checkbox" checked={!skipped.has(f.text)} onChange={() => toggle(f.text)} />
                    <span>{f.text}</span>
                    <span className="mm-tag">{CATEGORY_LABEL[f.category]}</span>
                  </label>
                </li>
              ))}
            </ul>
          </div>
        )}

        <div className="st-sheet-actions">
          <button className="st-btn" onClick={onClose}>Cancel</button>
          <button className="st-btn st-btn-primary" disabled={!chosen.length} onClick={() => onImport(chosen)}>
            {chosen.length ? `Remember ${chosen.length}` : "Remember"}
          </button>
        </div>
      </div>
    </div>
  );
}
