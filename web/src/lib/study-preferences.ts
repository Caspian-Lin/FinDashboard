import { useState } from "react";

export type Shortcut = "pinned" | "recent";
const prefix = "finboard:workbench:v1:";
const validTopic = (value: string | null) => value && /^RT-[A-Za-z0-9_-]{1,80}$/.test(value) ? value : null;

function read(key: string) {
  try { return localStorage.getItem(prefix + key); } catch { return null; }
}
function store(key: string, value: string | null) {
  try {
    if (value === null) localStorage.removeItem(prefix + key);
    else localStorage.setItem(prefix + key, value);
    return true;
  } catch { return false; }
}

export function readShortcut(kind: Shortcut) { return validTopic(read(kind)); }
export function saveShortcut(kind: Shortcut, value: string | null) {
  if (value !== null && !validTopic(value)) return false;
  return store(kind, value);
}

export function useGuidePreference() {
  const [hidden, setHidden] = useState(() => read("guide") === "hidden");
  const [saved, setSaved] = useState(true);
  return {
    hidden, saved,
    change: (next: boolean) => {
      setHidden(next);
      setSaved(store("guide", next ? "hidden" : null));
    },
  };
}
