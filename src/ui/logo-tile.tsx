import type { LucideIcon } from "lucide-react";
import { cx } from "./primitives";

/** A brand's logo on white in both modes, because some logos have dark parts; or a plain icon where there is no logo. */
export function LogoTile({ logo, icon: Icon, accent }: { logo?: string; icon: LucideIcon; accent?: boolean }) {
  return (
    <span aria-hidden className={cx("grid size-9 shrink-0 place-items-center rounded-lg", logo ? "border bg-logo" : accent ? "bg-accent text-on-accent" : "border bg-sunken text-muted")}>
      {logo ? <img src={logo} alt="" draggable={false} className="size-6 object-contain" /> : <Icon className="size-4" />}
    </span>
  );
}
