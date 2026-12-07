import { useCallback, useEffect, useState } from "react";

export function readWorkbenchState(key: string): string | null {
  try {
    return sessionStorage.getItem("finboard-workbench:" + key);
  } catch {
    return null;
  }
}

export function writeWorkbenchState(key: string, value: string | null): void {
  try {
    if (value === null) sessionStorage.removeItem("finboard-workbench:" + key);
    else sessionStorage.setItem("finboard-workbench:" + key, value);
  } catch {
    // The workbench also works with browser storage disabled.
  }
}

export function useWorkbenchState(key: string, fallback: string): [string, (value: string | null) => void];
export function useWorkbenchState(key: string, fallback?: null): [string | null, (value: string | null) => void];
export function useWorkbenchState(key: string, fallback: string | null = null) {
  const [value, setValue] = useState(() => readWorkbenchState(key) ?? fallback);
  const update = useCallback((next: string | null) => {
    setValue(next ?? fallback);
    writeWorkbenchState(key, next);
  }, [key, fallback]);
  return [value, update];
}

export function useWorkbenchSelection(key: string, linkedId: string | null) {
  const [lastId, remember] = useWorkbenchState(key);
  useEffect(() => {
    if (linkedId !== null) remember(linkedId);
  }, [linkedId, remember]);
  return [linkedId ?? lastId, remember] as const;
}
