import { useSyncExternalStore } from "react";

/** A value that lives outside the screens, so it survives switching between them. */
export function createStore<T>(value: T) {
  const listeners = new Set<() => void>();
  const store = {
    get: () => value,
    set: (next: T | ((v: T) => T)) => {
      value = typeof next === "function" ? (next as (v: T) => T)(value) : next;
      listeners.forEach((l) => l());
    },
    use: () => useSyncExternalStore((l) => { listeners.add(l); return () => listeners.delete(l); }, store.get),
  };
  return store;
}

/** A store kept in localStorage. */
export function createSavedStore<T>(key: string, initial: T) {
  let start = initial;
  try { start = JSON.parse(localStorage.getItem(key) ?? "") as T; } catch { /* first use */ }
  const store = createStore(start);
  return {
    ...store,
    set: (next: T | ((v: T) => T)) => {
      store.set(next);
      localStorage.setItem(key, JSON.stringify(store.get()));
    },
  };
}
