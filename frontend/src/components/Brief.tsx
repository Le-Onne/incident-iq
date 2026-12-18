import { useState } from "react";

/** Splits on sentence ends followed by a capital letter, so "13:48:00" and "4.5 s" stay whole. */
export function sentences(text: string): string[] {
  return text.trim().split(/(?<=[.!?])\s+(?=[A-Z"'(])/).filter(Boolean);
}

/** Shows the first few sentences of a long text, with the rest one click away. */
export function Brief({ text, sentences: keep = 2, className }: { text: string; sentences?: number; className?: string }) {
  const [open, setOpen] = useState(false);
  const all = sentences(text);
  const long = all.length > keep;
  return (
    <p className={className}>
      {open || !long ? text : all.slice(0, keep).join(" ")}
      {long && (
        <>
          {" "}
          <button type="button" className="more" onClick={() => setOpen(!open)} aria-expanded={open}>
            {open ? "Show less" : "Show more"}
          </button>
        </>
      )}
    </p>
  );
}
