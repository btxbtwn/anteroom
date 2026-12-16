import { createContext, useContext } from "react";

/** Whether the nearest kept page is on screen. True outside a kept page. */
export const PageActiveContext = createContext(true);

export function usePageActive(): boolean {
  return useContext(PageActiveContext);
}
